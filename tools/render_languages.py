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


def render(out, codes):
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
                finally:
                    app.shutdown()
                    language.set_language("en")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--language", action="append", choices=language.CODES)
    args = parser.parse_args()
    render(args.out, args.language or language.CODES)
    print("Language review images: %s" % args.out)
