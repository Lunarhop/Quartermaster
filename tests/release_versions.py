"""The CardputerZero build under test and the Pi downloads the guides should link to."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = json.loads((ROOT / "app-builder.json").read_text(encoding="utf-8"))["version"]
STABLE_VERSION = "1.5.6"  # Published CardputerZero download; a local preview does not change it.
PI_VERSION = "1.5.6"  # Published DIY download; local preview packages may be newer.
