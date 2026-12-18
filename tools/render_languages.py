#!/usr/bin/env python3
"""Render language review screens with synthetic data and no connected radios."""

import argparse
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from quartermaster.alerts import tones
from quartermaster.system import language
from quartermaster.system.language import message as ui_message
from quartermaster.ui import screens
from tools import render_screens


def advanced_pages(app, home, shot):
    """Use the ordinary screenshot fixtures without connecting to any hardware."""
    app.home()
    app.open("Logs")
    render_screens.press(app, "ENTER", "R")
    report = app.screen
    report.notice(app)
    if report.worker is not None:
        report.worker.join(10)
    render_screens.press(app)
    shot("report")
    for name in ("report-security", "report-signal", "report-drive", "report-findings"):
        render_screens.press(app, "RIGHT")
        shot(name)
    app.home()
    app.open("Settings")
    render_screens.performance_screens(app, shot)
    app.home()
    render_screens.stats_pages(app, shot)
    app.home()
    render_screens.radio_assignment_screens(app, shot)
    app.home()
    app.open("Radio")
    shot("radio")
    for pages in (render_screens.spectrum_pages, render_screens.listen_page, render_screens.stick_page):
        app.home()
        app.open("Radio")
        pages(app, shot)
    if app.cardputer:
        app.home()
        app.open("Radio")
        render_screens.lora_pages(app, shot)
        app.home()
        render_screens.scout_status_pages(app, shot)
        app.home()
        render_screens.scout_managed_pages(app, shot)
    app.home()
    render_screens.node_modes(app, shot)
    app.home()
    app.open("Recon")
    shot("recon-ready")
    render_screens.press(app, "T")
    shot("watch-list")
    render_screens.press(app, "ESC", "SPACE")
    render_screens.flagged(app)
    render_screens.press(app)
    shot("recon")
    render_screens.press(app, "ENTER")
    shot("recon-detail")
    render_screens.press(app, "T")
    shot("recon-finder")
    app.stop_recon()
    app.home()
    render_screens.fly(app, home, shot)
    render_screens.sky(app, home, shot)


def render(out, codes, advanced=False):
    tones.find_player = lambda: None
    with tempfile.TemporaryDirectory(prefix="quartermaster-language-review-") as temporary:
        for code in codes:
            for profile, size in (("cardputer", 320), *render_screens.HATS):
                home = Path(temporary) / code / profile
                home.mkdir(parents=True)
                render_screens.old_logs(home)
                display = None if profile == "cardputer" else render_screens.Hat(profile, size)
                app = render_screens.build(home, display)
                folder = out / code / profile
                folder.mkdir(parents=True, exist_ok=True)
                try:
                    app.cfg["language"] = code
                    language.set_language(code)

                    def shot(name):
                        app.toast_until = 0
                        app.compose().save(folder / (name + ".png"))

                    shot("home")
                    app.open("Settings")
                    app.screen.index = next(i for i, item in enumerate(app.screen.items) if item[0] == "language")
                    shot("settings-language")
                    app.screen.choose_language(app)
                    shot("language-picker")
                    app.pop()
                    app.screen.index = next(i for i, item in enumerate(app.screen.items) if item[0] == "deep_scan")
                    shot("settings-monitor")
                    app.open("Hardware")
                    shot("hardware")
                    app.open("Logs")
                    shot("logs")
                    app.push(screens.Confirm(ui_message("Stop the wardrive?"),
                                            ui_message("The scan stops and its log is saved."),
                                            ui_message("Stop + save"), lambda: None,
                                            extra=(ui_message("Stop, don't save"), lambda: None,
                                                   ui_message("The wardrive stops and is thrown away. You are asked once more first."))))
                    shot("stop-save")
                    if advanced:
                        advanced_pages(app, home, shot)
                finally:
                    app.shutdown()
                    language.set_language("en")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--language", action="append", choices=language.CODES)
    parser.add_argument("--advanced", action="store_true", help="Include Scout, node, Recon and radio fixtures")
    args = parser.parse_args()
    render(args.out, args.language or language.CODES, args.advanced)
    print("Language review images: %s" % args.out)
