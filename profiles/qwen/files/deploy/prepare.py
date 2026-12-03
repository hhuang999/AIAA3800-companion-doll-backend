"""Prepare a mounted Linux deployment without overwriting private device data."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

from deploy.ota_service import validate_ws_url

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM_CONFIG = ROOT / "vendor/xiaozhi-esp32-server/main/xiaozhi-server/data/.config.yaml"
SAVED_CONFIG = ROOT / "data/xiaozhi-server-config.yaml"


def run(*args: str) -> None:
    subprocess.run([sys.executable, *args], cwd=ROOT, check=True)


def main() -> None:
    websocket_url = validate_ws_url(os.environ["COMPANION_PUBLIC_WSS_URL"])
    if SAVED_CONFIG.is_file() and not UPSTREAM_CONFIG.is_file():
        UPSTREAM_CONFIG.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SAVED_CONFIG, UPSTREAM_CONFIG)
    run("xiaozhi_patch/configure.py")
    config = yaml.safe_load(UPSTREAM_CONFIG.read_text(encoding="utf-8"))
    config["server"].update(ip="0.0.0.0", port=8000, http_port=8003, websocket=websocket_url)
    UPSTREAM_CONFIG.write_text(
        yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    SAVED_CONFIG.write_text(UPSTREAM_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    run("-m", "companion.tools.upgrade_config", "data/xiaozhi-config")
    run(
        "-m",
        "companion.tools.prepare_audio",
        "--env-file",
        "/dev/null",
        "--config-dir",
        "data/xiaozhi-config",
        "--output",
        "data/fixed_audio",
        "--bind-config",
    )
    print("Qwen voice configuration and fixed audio are ready.")


if __name__ == "__main__":
    main()
