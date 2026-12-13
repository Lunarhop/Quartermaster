"""The report of a saved log on the screen: its five pages, its keys and when it is read."""

from quartermaster.ui import gfx, screens
from tests.test_ui import make_app, press, screen_text


def read_report(app, screen=None):
    """Let the report of the screen on top be read, as the screen thread would see it happen."""
    screen = screen or app.screen
    assert isinstance(screen, screens.LogReport)
    assert screen.notice(app) is None or screen.worker is not None
    if screen.worker is not None:
        screen.worker.join(5)
    app.step(0)
    assert screen.report is not None and screen.worker is None
    return screen


def test_a_saved_wardrive_has_a_report_with_a_grade_on_five_pages(tmp_path, drawn):
    app = make_app(tmp_path)
    press(app, "W", "ESC", "SPACE", "ENTER", "ESC", "L", "ENTER")
    assert isinstance(app.screen, screens.LogDetail) and app.screen.hints(app)[0] == ("R", "Report")
    press(app, "R")
    text = screen_text(app, drawn)
    assert "REPORT" in text and "Reading the log…" in text and app.screen.hints(app) == [("Esc", "Back")]
    screen = read_report(app)
    found = screen.report
    assert found["wifi"] == 412 and found["grade"][0] in "ABCDF"
    text = screen_text(app, drawn).split("\n")
    assert all(name in text for name in ("Overview", "Security", "Signal", "Drive", "Findings"))
    assert "WI-FI SECURITY" in text and found["grade"][0] in text and "%d of 100" % found["score"] in text
    assert "412" in text and "BLUETOOTH" in text and "0" in text and "DISTANCE" in text and "TIME" in text
    assert found["grade"][1] in " ".join(text)
    press(app, "RIGHT")
    text = screen_text(app, drawn).split("\n")
    assert all(name in text for name in ("Open", "WEP", "WPA", "WPA2", "WPA2/WPA3", "WPA3", "Enhanced Open",
                                         "Enterprise"))
    assert sum(found["security"].values()) == 412 and "{:,}".format(found["security"]["WPA2"]) in text
    assert any(line.startswith("WPS on ") and " · Hidden " in line for line in text)
    press(app, "RIGHT")
    text = screen_text(app, drawn).split("\n")
    assert "BANDS" in text and "2.4 GHz" in text and "6 GHz" in text and "Under -90" in text
    assert any(line.startswith("Mostly channel ") for line in text)
    press(app, "RIGHT")
    text = screen_text(app, drawn).split("\n")
    assert "Started" in text and "Time" in text and "Rows in the log" in text and "412" in text
    assert "Distance" not in text, "the sample drive never moved, so there is no distance or speed to give"
    press(app, "RIGHT")
    assert screen.page == screens.report.FINDINGS and ("F/X", "Scroll") in screen.hints(app)
    text = screen_text(app, drawn).replace("\n", " ")
    assert "have no password." in text and "offer WPA3 or Enhanced Open." in text
    press(app, "RIGHT")
    assert screen.page == 0
    press(app, "LEFT")
    assert screen.page == screens.report.FINDINGS
    press(app, "ESC")
    assert isinstance(app.screen, screens.LogDetail) and screen.gone


def test_the_keys_of_a_log_and_of_its_report_fit_under_the_screen(tmp_path):
    app = make_app(tmp_path)
    press(app, "W", "ESC", "SPACE", "ENTER", "ESC", "L", "ENTER", "R")
    report = read_report(app)
    detail = app.stack[-2]
    report.page = screens.report.FINDINGS
    canvas = gfx.Canvas()
    logs = app.stack[-3]
    assert isinstance(logs, screens.Logs) and ("S", "Sites") in logs.hints(app)
    for hints in (logs.hints(app), detail.hints(app), report.hints(app), screens.Uploads().hints(app)):
        x = 4
        assert hints[-1] == ("Esc", "Back")
        for key, label in hints:
            assert x <= gfx.W - 36
            x += canvas.keycap(x, 0, key, label)
        assert x - 8 <= gfx.W - 4


def test_a_report_read_once_opens_at_once_the_next_time_and_is_read_again_when_the_log_changed(tmp_path):
    app = make_app(tmp_path)
    press(app, "W", "ESC", "SPACE", "ENTER", "ESC", "L", "ENTER", "R")
    first = read_report(app)
    press(app, "ESC", "R")
    again = app.screen
    assert again is not first and again.notice(app) is None and again.worker is None
    assert again.report is first.report
    path = again.entry["path"]
    with open(path, "a", encoding="utf-8") as out:
        out.write("aa:bb:cc:dd:ee:ff,New,[ESS],2026-11-18 11:06:40,6,2437,-50,25.1234567,-77.7654321,1.0,4.0,,,WIFI\n")
    press(app, "ESC", "R")
    assert app.screen.report is None and read_report(app).report["wifi"] == 413


def test_the_report_waits_for_a_running_wardrive_and_is_not_offered_for_aircraft_or_mesh_logs(tmp_path, drawn):
    app = make_app(tmp_path, log_rows="track")      # the log being recorded is on the card from the start
    press(app, "W", "ESC", "SPACE", "ENTER", "ESC")
    saved = app.log_files(refresh=True)[0]
    press(app, "W", "ESC")
    assert app.wardriving
    recording = next(entry for entry in app.log_files(refresh=True) if entry["active"])
    app.push(screens.LogDetail(recording))
    press(app, "R")
    assert isinstance(app.screen, screens.LogDetail) and "Still recording." in app.toast_text
    press(app, "ESC")
    screen = screens.LogReport(saved)
    app.push(screen)
    text = screen_text(app, drawn).replace("\n", " ")
    assert "The scan comes first" in text and "when no wardrive is running" in text and screen.worker is None
    assert screen.rows(app)[0][1] == "The scan comes first"
    app.stop_wardrive()
    assert not app.wardriving
    assert read_report(app, screen).report["wifi"] == 412
    for kind in ("aircraft", "mesh"):
        other = screens.LogDetail(dict(saved, **{kind: True}))
        assert ("R", "Report") not in other.hints(app)
        app.push(other)
        press(app, "R")
        assert app.screen is other
        press(app, "ESC")


def test_a_log_that_cannot_be_read_says_so_and_a_square_screen_gets_the_report_as_one_list(tmp_path, drawn):
    app = make_app(tmp_path)
    press(app, "W", "ESC", "SPACE", "ENTER", "ESC")
    saved = app.log_files(refresh=True)[0]
    app.push(screens.LogReport(dict(saved, path=saved["path"].with_name("gone.wigle.csv"))))
    assert "This log could not be read" in screen_text(app, drawn) and app.screen.worker is None
    press(app, "ESC")
    app.push(screens.LogReport(saved))
    screen = read_report(app)
    rows = screen.rows(app)
    names = [name for name, *_ in rows]
    assert names[:2] == ["Grade", ""] and rows[0][1] == "%s, %d of 100" % (screen.report["grade"][0],
                                                                         screen.report["score"])
    assert ("Wi-Fi", "412", gfx.GOLD) in rows and ("Bluetooth", "0", gfx.CYAN) in rows
    assert "Time" in names and "Rows in the log" in names and "WPA2" in names and "2.4 GHz" in names
    assert any(not name and text.endswith("no password.") for name, text, *_ in rows)
