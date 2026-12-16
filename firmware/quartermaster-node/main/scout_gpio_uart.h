#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

enum { SCOUT_UART_IDLE, SCOUT_UART_COMMAND, SCOUT_UART_CLOSED };

/* Experimental single-host bench link. These functions are task-context only. */
void scout_gpio_uart_init(void);
bool scout_gpio_uart_enqueue(const char *line, size_t length, uint32_t serialized_ms);
int scout_gpio_uart_poll(uint32_t now, char *command, size_t capacity, size_t *length);
/* False means the caller must retry before allowing another host to dispatch. */
bool scout_gpio_uart_abort(void);
