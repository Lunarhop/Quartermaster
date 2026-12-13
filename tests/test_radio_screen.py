"""Radio on the menu: its tile where Uploads was, its list, and the aircraft viewer it opens."""

from quartermaster.aircraft import adsb
from quartermaster.ui import gfx, radio_screens, screens, sky_screens
from tests.fakes import SkyHardware, plane
from tests.test_sky_ui import with_viewer
from tests.test_ui import hear, press, screen_text, sky_app


def test_radio_is_on_the_menu_where_uploads_was(tmp_path, drawn):
    assert screens.Home.TILES[3] == ("A", "Radio", "tower") and "U" not in {key for key, _, _ in screens.Home.TILES}
    app = with_viewer(sky_app(tmp_path, hw=SkyHardware(sdr=False)), tmp_path)
    text = screen_text(app, drawn).split("\n")
    assert "Radio" in text and "No SDR" in text
    press(app, "A")
    assert isinstance(app.screen, radio_screens.RadioMenu) and app.screen.hints(app) == [("OK", "Open"),
                                                                                         ("Esc", "Back")]
    text = screen_text(app, drawn).split("\n")
    assert "RADIO" in text and "Aircraft" in text and "No stick" in text and radio_screens.HELP["aircraft"] in text
    press(app, "ESC")
    assert isinstance(app.screen, screens.Home)


def test_aircraft_opens_only_when_the_stick_can_listen_and_says_why_not(tmp_path, drawn):
    for name, hw, why, says, tile in (
            ("gone", SkyHardware(sdr=False), "No RTL-SDR stick is plugged in", ("No stick", gfx.MUTED),
             ("No SDR", gfx.MUTED)),
            ("bare", SkyHardware(decoder=False), "rtl-sdr is missing. Reinstall Quartermaster",
             ("Unavailable", gfx.AMBER), ("SDR unavailable", gfx.AMBER)),
            ("busy", SkyHardware(sky_use=adsb.BUSY), "In use by another program", ("Unavailable", gfx.AMBER),
             ("SDR unavailable", gfx.AMBER))):
        blocked = with_viewer(sky_app(tmp_path / name, hw=hw), tmp_path / name)
        assert radio_screens.tile(blocked) == tile, "the menu and the Radio list say the same thing"
        press(blocked, "A")
        assert radio_screens.stick(blocked) == says
        press(blocked, "ENTER")
        assert isinstance(blocked.screen, radio_screens.RadioMenu) and blocked.toast_text == why
        assert blocked.sky is None and blocked.view_rtl.started == []
    ready = with_viewer(sky_app(tmp_path / "ready"), tmp_path / "ready")
    assert radio_screens.tile(ready) == ("SDR ready", gfx.MUTED)
    press(ready, "A")
    assert radio_screens.stick(ready) == ("Ready", gfx.GOLD) and "Ready" in screen_text(ready, drawn).split("\n")
    press(ready, "ENTER")
    assert isinstance(ready.screen, sky_screens.AircraftList) and ready.sky is not None
    assert radio_screens.stick(ready) == ("Listening", gfx.GREEN)
    press(ready, "ESC")
    assert isinstance(ready.screen, radio_screens.RadioMenu) and ready.sky is None
    ready.view_rtl.close()
    ready.rtl.close()


def test_during_a_wardrive_radio_counts_the_aircraft_it_hears(tmp_path, drawn):
    app = with_viewer(sky_app(tmp_path, adsb=True), tmp_path)
    press(app, "W")
    hear(app, plane("a1b2c3", flight="QTM412"))
    assert radio_screens.tile(app) == ("1 aircraft", gfx.GREEN)
    assert radio_screens.stick(app) == ("1 heard", gfx.GREEN)
    press(app, "ESC", "A")
    assert "1 heard" in screen_text(app, drawn).split("\n")
    press(app, "ENTER")
    assert isinstance(app.screen, sky_screens.AircraftList), "the viewer reads what the wardrive hears"
    press(app, "ESC", "ESC")
    live = app.drive.aircraft
    for state, says, tile in ((adsb.FAILED, ("Restarting", gfx.AMBER), ("SDR restarting", gfx.AMBER)),
                              (adsb.BUSY, ("Unavailable", gfx.AMBER), ("SDR unavailable", gfx.AMBER)),
                              (adsb.NO_DONGLE, ("No stick", gfx.MUTED), ("No SDR", gfx.MUTED))):
        live.status = lambda state=state: {"state": state, "aircraft": 0}
        assert radio_screens.stick(app) == says and radio_screens.tile(app) == tile, state
    del live.status
    app.stop_wardrive()
    off = with_viewer(sky_app(tmp_path / "off", adsb=False, adsb_set=True), tmp_path / "off")
    press(off, "W", "ESC")
    assert off.wardriving and radio_screens.stick(off) == ("Off in this wardrive", gfx.MUTED)
    press(off, "A", "ENTER")
    assert isinstance(off.screen, radio_screens.RadioMenu)
    assert off.toast_text == "This wardrive does not listen for aircraft"
    off.stop_wardrive()
    for made in (app, off):
        made.home()
        made.view_rtl.close()
        made.rtl.close()
