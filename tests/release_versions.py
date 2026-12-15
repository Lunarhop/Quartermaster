"""The CardputerZero build under test and the Pi downloads the guides should link to."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = json.loads((ROOT / "app-builder.json").read_text(encoding="utf-8"))["version"]
# The 1.5.5 preview is CardputerZero only. Stable releases still require matching Pi downloads.
PI_VERSION = "1.5.4" if VERSION in ("1.5.5~rc1", "1.5.5~rc2", "1.5.5~rc3", "1.5.5~rc4", "1.5.5~rc5", "1.5.5~rc6") else VERSION
