from functools import partial
import socket
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest

from quartermaster.ui import hat
from quartermaster.ui.keys import Key


@pytest.fixture
def panel_drivers(monkeypatch):
    gpio, bus, serial, small, large = (Mock() for _ in range(5))
    small.return_value.size, large.return_value.size = (128, 128), (240, 240)
    hooks = []

    def controller(calls):
        class LCD:
            def __init__(self, *args, **kwargs):
                hooks.append(lambda: self.cleanup())
                panel = calls(*args, **kwargs)
                self.size, self.display, self.backlight = panel.size, panel.display, panel.backlight

            def cleanup(self):
                pytest.fail("Luma tried to access the released display at interpreter shutdown")
        return LCD

    for name, module in {
        "RPi": SimpleNamespace(GPIO=gpio),
        "RPi.GPIO": gpio,
        "spidev": SimpleNamespace(SpiDev=lambda: bus),
        "luma.core.interface.serial": SimpleNamespace(spi=serial),
        "luma.lcd.device": SimpleNamespace(st7735=controller(small), st7789=controller(large)),
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    return gpio, bus, serial, small, large, hooks


@pytest.mark.parametrize("profile,side", [("st7735-128", 128), ("st7789-240", 240)])
def test_waveshare_uses_its_native_frame_and_only_releases_display_pins(panel_drivers, profile, side):
    gpio, bus, serial, small, large, hooks = panel_drivers
    display = hat.HatDisplay(profile)
    assert display.profile == profile
    assert (display.width, display.height) == (side, side)
    spi_pins = serial.call_args.kwargs
    assert [spi_pins[k] for k in ("port", "device", "gpio_DC", "gpio_RST")] == [0, 0, 25, 27]
    driver = small if side == 128 else large
    options = driver.call_args.kwargs
    assert options["gpio_LIGHT"] == 24 and options["active_low"] is False
    if side == 128:
        assert (options["h_offset"], options["v_offset"], options["bgr"]) == (1, 2, True)
    frame = Image.new("RGB", (side, side), "red")
    display.show(frame)
    driver.return_value.display.assert_called_once_with(frame)
    with pytest.raises(ValueError):
        display.show(Image.new("RGB", (320, 170)))
    display.close()
    display.close()
    hooks[0]()
    driver.return_value.backlight.assert_called_once_with(False)
    bus.close.assert_called_once()
    gpio.cleanup.assert_called_once_with([25, 27, 24])


def test_failed_display_releases_the_bus_and_pins(panel_drivers):
    gpio, bus, serial, _, _, _ = panel_drivers
    serial.side_effect = OSError("SPI disabled")
    with pytest.raises(OSError, match="SPI disabled"):
        hat.HatDisplay("st7735-128")
    bus.close.assert_called_once()
    gpio.cleanup.assert_called_once_with([25, 27, 24])


@pytest.mark.parametrize("profile,side", [("st7735-128", 128), ("st7789-240", 240)])
@pytest.mark.parametrize("angle,corner", [(0, (0, 0)), (90, (1, 0)), (180, (1, 1)), (270, (0, 1))])
def test_rotation_keeps_every_pixel_and_invalidates_cached_frame(panel_drivers, profile, side, angle, corner):
    _, _, _, small, large, _ = panel_drivers
    panel = (small if side == 128 else large).return_value
    display = hat.HatDisplay(profile)
    original = Image.new("RGB", (side, side), "black")
    original.putpixel((0, 0), (255, 0, 0))
    original.putpixel((1, 2), (0, 255, 0))
    display.show(original)
    display.set_rotation(angle)
    display.show(original)
    shown = panel.display.call_args.args[0]
    assert shown.size == original.size
    assert shown.getpixel(tuple(v * (side - 1) for v in corner)) == (255, 0, 0)
    assert sorted(shown.getdata()) == sorted(original.getdata())
    assert original.getpixel((0, 0)) == (255, 0, 0)
    display.show(original.copy())
    assert panel.display.call_count == 2
    display.close()


def test_failed_controller_cannot_touch_released_pins_at_shutdown(panel_drivers):
    gpio, bus, _, small, _, hooks = panel_drivers
    small.side_effect = OSError("panel initialization failed")
    with pytest.raises(OSError, match="panel initialization failed"):
        hat.HatDisplay("st7735-128")
    hooks[0]()
    bus.close.assert_called_once()
    gpio.cleanup.assert_called_once_with([25, 27, 24])


@pytest.mark.parametrize("profile,side", [("st7735-128", 128), ("st7789-240", 240)])
def test_a_frame_the_panel_shows_already_is_not_sent_again(panel_drivers, profile, side):
    _, _, _, small, large, _ = panel_drivers
    panel = (small if side == 128 else large).return_value
    display = hat.HatDisplay(profile)
    red, blue = Image.new("RGB", (side, side), "red"), Image.new("RGB", (side, side), "blue")
    display.show(red)
    display.show(red.copy())
    display.show(red.convert("RGBA"))
    assert panel.display.call_count == 1
    display.show(blue)
    display.show(red)
    assert panel.display.call_count == 3
    panel.display.side_effect = OSError("SPI write failed")
    with pytest.raises(OSError):
        display.show(blue)
    panel.display.side_effect = None
    display.show(red)
    display.show(blue)
    assert panel.display.call_count == 6
    display.close()


def test_hat_buttons_share_input_with_a_usb_keyboard(monkeypatch):
    pins, held, plain = {}, {}, set()

    def button(pin, pull_up, bounce_time, **hold):
        assert pull_up and bounce_time > 0
        pins[pin], held[pin] = Mock(spec=["close", "when_activated", "when_deactivated", "when_held"]), hold
        return pins[pin]

    def device(pin, pull_up, bounce_time):
        plain.add(pin)
        return button(pin, pull_up, bounce_time)

    monkeypatch.setitem(sys.modules, "gpiozero", SimpleNamespace(Button=button, DigitalInputDevice=device))
    keyboard = Mock()
    monkeypatch.setattr(hat, "EvdevInput", lambda: keyboard)
    read, write = socket.socketpair()
    with read, write:
        keyboard.devices = {read: False}
        keyboard.poll.side_effect = lambda _: [Key(read.recv(1).decode())]
        inputs = hat.HatInput()
        try:
            for pin in (6, 19, 5, 26, 13, 21, 20, 16):
                pins[pin].when_activated()
            pins[16].when_deactivated()
            write.sendall(b"A")
            assert inputs.poll(0) == ["UP", "DOWN", "LEFT", "RIGHT", "ENTER", "ENTER", "ESC", "HAT_HOME", "A"]
            pins[16].when_activated()
            assert inputs.poll(0) == []
            pins[16].when_held()
            pins[16].when_deactivated()
            assert inputs.poll(0) == ["TAB"]
            pins[16].when_activated()
            pins[16].when_deactivated()
            pins[16].when_held()
            assert inputs.poll(0) == ["HAT_HOME"]
            stick = {6: "UP", 19: "DOWN", 5: "LEFT", 26: "RIGHT"}
            assert {pin for pin, hold in held.items() if hold} == set(stick) | {16}
            assert held[16] == {"hold_time": 0.6, "hold_repeat": False}
            assert all(held[pin] == {"hold_time": 0.4, "hold_repeat": True} for pin in stick)
            assert plain == {13, 21, 20}
            for pin in plain:
                assert not isinstance(pins[pin].when_held, partial)
            for pin in stick:
                pins[pin].when_activated()
                pins[pin].when_held()
                pins[pin].when_held()
            keys = inputs.poll(0)
            assert [(key.name, key.repeat) for key in keys] == [
                (name, repeat) for name in stick.values() for repeat in (False, True, True)]
            inputs.set_rotation(90)
            pins[26].when_activated()  # Physical right is the picture's up at 90 degrees clockwise.
            pins[26].when_held()
            keyboard.poll.side_effect = lambda _: [Key("UP") if read.recv(1) == b"U" else Key("A")]
            write.sendall(b"U")
            assert [(key.name, key.repeat) for key in inputs.poll(0)] == [
                ("UP", False), ("UP", True), ("UP", False)]
            pins[13].when_activated()
            inputs.flush()
            keyboard.flush.assert_called_once()
            assert inputs.poll(0) == []
        finally:
            inputs.close()
            inputs.close()
    keyboard.close.assert_called_once()
    for pin in pins.values():
        pin.close.assert_called_once()
