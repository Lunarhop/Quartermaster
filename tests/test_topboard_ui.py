"""Settings changes cannot switch active connector ownership during a session."""

from quartermaster.lora import sx1262
from quartermaster.system import config
from quartermaster.ui import screens
from quartermaster.ui.keys import Key
from quartermaster.ui.screens.topboard import TopBoardStatus
from tests.test_topboard import board_files
from tests.test_ui import make_app, press, screen_text


def test_selection_is_saved_for_next_launch_without_switching_live_resources(tmp_path):
    app = make_app(tmp_path, top_usb=True, top_port="node")
    app.change("top_board", "babelfin")
    assert config.load(tmp_path / "config.json")["top_board"] == "babelfin"
    assert not app.top_board.active
    assert not app.top_usb.reserved
    assert app.cfg["top_usb"] is True and app.cfg["top_port"] == "node"
    assert "next launch" in app.toast_text
    assert screens.Settings.value(app, "top_board") == "BabelFin *"


def test_failed_save_does_not_claim_pending_selection(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    monkeypatch.setattr(app, "save", lambda: False)
    app.change("top_board", "babelfin")
    assert app.cfg["top_board"] == "standard"


def test_active_profile_reserves_cap_uart_and_usb_without_erasing_preferences(tmp_path):
    app = make_app(tmp_path, top_board="babelfin", top_usb=True, top_port="node", gps_source="/dev/ttyS0")
    assert app.top_board.active and app.cap.reserved
    assert app.cap.cap.state == sx1262.ABSENT
    assert app.top_usb.reserved and not app.gps.allow_uart and not app.nodes.top_on
    for key, value in (("top_usb", False), ("top_port", "gps"), ("gps_source", "/dev/ttyS0")):
        before = app.cfg.copy()
        app.change(key, value)
        assert app.cfg == before
        assert screens.Settings.value(app, key) == "Paused"
    app.change("gps_source", "/dev/ttyACM0")
    assert app.gps.mode == "/dev/ttyACM0" and not app.nodes.top_on
    app.change("top_board", "standard")
    assert app.top_board.active and app.top_usb.reserved  # No live handover to the cap or USB.


def test_selection_and_power_refused_while_recording(tmp_path, monkeypatch):
    app = make_app(tmp_path, top_board="babelfin")
    board = board_files(tmp_path)
    app.top_board = board
    assert board.prepare()
    monkeypatch.setattr(type(app), "wardriving", property(lambda _: True))
    app.change("top_board", "standard")
    app.top_board_power(True)
    assert app.cfg["top_board"] == "babelfin"
    assert board.status()["power"] == "Off"


def test_status_is_accessible_and_power_requires_confirmation(tmp_path, drawn):
    app = make_app(tmp_path, top_board="babelfin")
    app.top_board = board_files(tmp_path)
    assert app.top_board.prepare()
    app.push(screens.Settings())
    app.screen.index = next(i for i, item in enumerate(app.screen.items) if item[0] == "top_board_status")
    press(app, "ENTER")
    assert isinstance(app.screen, TopBoardStatus)
    text = screen_text(app, drawn)
    assert "Active: BabelFin" in text and "Module data: not enabled" in text
    press(app, "P")
    assert isinstance(app.screen, screens.Confirm)
    assert app.top_board.status()["power"] == "Off"
    press(app, "ESC")
    assert app.top_board.status()["power"] == "Off"
    app.top_board_power(True)
    assert app.top_board.status()["power"] == "On"
    press(app, "P")
    assert app.top_board.status()["power"] == "Off"


def test_status_reports_control_failure_and_retries_with_power_off(tmp_path, drawn):
    app = make_app(tmp_path, top_board="babelfin")
    app.top_board = board_files(tmp_path)
    app.top_board.switch.unlink()
    assert not app.top_board.prepare()
    app.push(TopBoardStatus())
    assert "Cannot select GPIO routing" in screen_text(app, drawn)
    app.top_board.switch.write_text("255")
    app.screen.handle(Key("R"), app)
    assert app.top_board.ready and app.top_board.status()["power"] == "Off"


def test_diy_does_not_offer_top_board_controls():
    keys = {item[0] for item in screens.Settings(diy=True).items}
    assert not keys & {"top_board", "top_board_status", "top_usb", "top_port", "top_module"}


def test_c5_module_has_its_own_uart_profile_and_does_not_follow_saved_stamp_choice(tmp_path, drawn):
    app = make_app(tmp_path, top_board="babelfin", top_module="c5-node", top_port="gps")
    assert app.nodes.top_on and not app.nodes.top_reserved
    assert app.nodes.top_baud == 921600 and not app.nodes.top_power
    assert app.cap.reserved and not app.gps.allow_uart
    app.change("gps_source", "/dev/ttyACM0")
    assert app.nodes.top_on
    app.change("top_module", "none")
    assert app.top_board.node_enabled  # Next launch, not a live transport change.
    app.push(TopBoardStatus())
    assert "C5 Node 921600:" in screen_text(app, drawn)


def test_shutdown_turns_adapter_power_off_even_if_other_cleanup_fails(tmp_path, monkeypatch):
    app = make_app(tmp_path, top_board="babelfin")
    app.top_board = board_files(tmp_path)
    assert app.top_board.prepare() and app.top_board.set_power(True)

    def failed():
        raise OSError("cleanup failed")
    monkeypatch.setattr(app, "_shutdown", failed)
    import pytest
    with pytest.raises(OSError):
        app.shutdown()
    assert app.top_board.status()["power"] == "Off"
