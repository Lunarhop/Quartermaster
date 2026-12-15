"""The CardputerZero build under test and the Pi downloads the guides should link to."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = json.loads((ROOT / "app-builder.json").read_text(encoding="utf-8"))["version"]
PI_VERSION = VERSION
