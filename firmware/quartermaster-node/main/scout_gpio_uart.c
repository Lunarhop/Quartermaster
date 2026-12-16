/* Experimental, host-polled Scout link; never included in normal profiles. */
#include "scout_gpio_uart.h"
#include "scout_poll.h"

#include "driver/gpio.h"
#include "driver/uart.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "esp_timer.h"

#define SCOUT_PORT UART_NUM_1
#define SCOUT_RX 6
#define SCOUT_TX 7
#define SCOUT_BAUD 115200
#define SCOUT_RX_BYTES 512
#define SCOUT_TX_BYTES 256
#define SCOUT_TX_WAIT_MS 50

_Static_assert(QM_SP_WIRE_BYTES == 24 && QM_SP_WIRE_BYTES < 31, "One reply must fit the firmware UART ring");

static SemaphoreHandle_t mutex;
static bool ready, attached;

static bool lock(void)
{
    return mutex && xSemaphoreTake(mutex, pdMS_TO_TICKS(10)) == pdTRUE;
}

static bool quiet(void)
{
    /* Reset detaches the UART output matrix before selecting input mode. No
     * host GPS or display pins are touched. Physical release may add one noisy
     * byte; this is only allowed at the explicit end-of-session boundary. */
    bool ok = gpio_reset_pin(SCOUT_TX) == ESP_OK;
    ok = (gpio_set_direction(SCOUT_TX, GPIO_MODE_INPUT) == ESP_OK) && ok;
    ok = (gpio_set_pull_mode(SCOUT_TX, GPIO_FLOATING) == ESP_OK) && ok;
    attached = false;
    return ok;
}

static int failed(void)
{
    qm_sp_abort();
    /* A partial write or timeout may leave an ambiguous reply. Disable this
     * adapter until reboot; do not answer another request or run its command. */
    ready = false;
    quiet();
    return SCOUT_UART_CLOSED;
}

void scout_gpio_uart_init(void)
{
    if (mutex) {
        return;
    }
    mutex = xSemaphoreCreateMutex();
    if (!mutex) {
        return;
    }
    qm_sp_init();
    if (!quiet()) {
        return;
    }
    uart_config_t config = {
        .baud_rate = SCOUT_BAUD,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };
    if (uart_driver_install(SCOUT_PORT, SCOUT_RX_BYTES, SCOUT_TX_BYTES, 0, NULL, 0) != ESP_OK) {
        return;
    }
    if (uart_param_config(SCOUT_PORT, &config) != ESP_OK ||
        uart_set_pin(SCOUT_PORT, UART_PIN_NO_CHANGE, SCOUT_RX, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE) != ESP_OK) {
        uart_driver_delete(SCOUT_PORT);
        quiet();
        return;
    }
    ready = true;
}

bool scout_gpio_uart_enqueue(const char *line, size_t length, uint32_t serialized_ms)
{
    if (!lock()) {
        return false;
    }
    /* No session means no GPIO consumer, including ordinary detached USB use.
     * Do not count those deliberate non-deliveries as dropped observations. */
    /* HELLO needs ACK + identity + HELLO; STOP needs one ACK. Background
     * observations/status cannot consume these four slots. One logical host
     * command at a time is required; repeated control floods still fail. */
    bool control = line && length >= 3 && line[0] == '@' && line[2] == ',' &&
                   (line[1] == 'A' || line[1] == 'H' || line[1] == 'I');
    uint32_t now = (uint32_t)(esp_timer_get_time() / 1000);
    bool ok = !ready || !qm_sp_active() ||
              qm_sp_enqueue_reserved((const uint8_t *)line, length, serialized_ms, now, control ? 0 : 4);
    xSemaphoreGive(mutex);
    return ok;
}

static int result(qm_sp_result response)
{
    if (response.release_tx) {
        if (attached && uart_wait_tx_done(SCOUT_PORT, pdMS_TO_TICKS(SCOUT_TX_WAIT_MS)) != ESP_OK) {
            return failed();
        }
        if (!quiet()) {
            return failed();
        }
        return SCOUT_UART_CLOSED;
    }
    if (!response.emit) {
        return SCOUT_UART_IDLE;
    }
    if (response.length != QM_SP_WIRE_BYTES) {
        return failed();
    }
    if (!attached) {
        /* This branch is reachable only after the transport validated a bounded
         * host request. TX is never attached by boot, enqueue or idle polling. */
        if (uart_set_pin(SCOUT_PORT, SCOUT_TX, SCOUT_RX, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE) != ESP_OK) {
            return failed();
        }
        attached = true;
    }
    if (uart_write_bytes(SCOUT_PORT, response.wire, response.length) != (int)response.length ||
        uart_wait_tx_done(SCOUT_PORT, pdMS_TO_TICKS(SCOUT_TX_WAIT_MS)) != ESP_OK) {
        return failed();
    }
    /* Keep TX attached during the bounded lease. Detaching after each frame
     * can inject a release byte between replies on this physical path. */
    return SCOUT_UART_IDLE;
}

int scout_gpio_uart_poll(uint32_t now, char *command, size_t capacity, size_t *length)
{
    if (!command || !length || !lock()) {
        return SCOUT_UART_IDLE;
    }
    *length = 0;
    int state = SCOUT_UART_IDLE;
    if (!ready) {
        goto done;
    }
    state = result(qm_sp_tick(now));
    if (state == SCOUT_UART_CLOSED) {
        goto done;
    }
    /* One bounded wire frame per call. The host must wait for its entire reply
     * before sending another request; pipelining or blind retries are invalid. */
    for (size_t i = 0; i < QM_SP_WIRE_BYTES; ++i) {
        char byte;
        int got = uart_read_bytes(SCOUT_PORT, &byte, 1, 0);
        if (got < 0) {
            state = failed();
            break;
        }
        if (!got) {
            break;
        }
        qm_sp_result response = qm_sp_feed(byte, now);
        state = result(response);
        if (state == SCOUT_UART_CLOSED) {
            break;
        }
        if (response.emit) {
            if (qm_sp_take_command((uint8_t *)command, capacity, length)) {
                state = SCOUT_UART_COMMAND;
            }
            break;
        }
    }
done:
    xSemaphoreGive(mutex);
    return state;
}

bool scout_gpio_uart_abort(void)
{
    if (!mutex) {
        return true; /* Initialization never armed this GPIO adapter. */
    }
    if (!lock()) {
        return false;
    }
    result(qm_sp_abort());
    xSemaphoreGive(mutex);
    return true;
}
