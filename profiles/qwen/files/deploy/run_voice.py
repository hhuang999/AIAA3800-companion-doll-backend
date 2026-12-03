"""Restore the prepared server configuration and launch the pinned voice server."""

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data/xiaozhi-server-config.yaml"
TARGET = ROOT / "vendor/xiaozhi-esp32-server/main/xiaozhi-server/data/.config.yaml"


def main() -> None:
    if not SOURCE.is_file() or not (ROOT / "data/fixed_audio/manifest.json").is_file():
        raise SystemExit("Run the one-time prepare service before starting voice")
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SOURCE, TARGET)
    os.execv(sys.executable, [sys.executable, str(ROOT / "scripts/run_xiaozhi.py")])


if __name__ == "__main__":
    main()
