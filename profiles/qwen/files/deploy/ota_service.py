"""Authenticated OTA configuration endpoint for Xiaozhi clients.

Firmware updates are deliberately not offered here. The device only receives the
WebSocket location and protocol version; its bearer token stays on the device.
"""

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from companion.adapters.xiaozhi.auth import AccessDenied, authenticate


def validate_ws_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme != "wss" or not parts.netloc or parts.path != "/xiaozhi/v1/":
        raise ValueError("COMPANION_PUBLIC_WSS_URL must be wss://<domain>/xiaozhi/v1/")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError(
            "COMPANION_PUBLIC_WSS_URL must not contain credentials or query parameters"
        )
    return value


def ota_config(headers: dict[str, str], websocket_url: str, project_root: str) -> dict:
    authenticate({"project_root": project_root}, headers)
    return {"websocket": {"url": validate_ws_url(websocket_url), "version": 1}}


class Handler(BaseHTTPRequestHandler):
    websocket_url = ""
    project_root = ""

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self._send(200, {"status": "ok"})
        else:
            self._send(404, {"error": "not_found"})

    def do_POST(self) -> None:
        if self.path != "/xiaozhi/ota/":
            self._send(404, {"error": "not_found"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size < 0 or size > 65536:
                self._send(413, {"error": "request_too_large"})
                return
            self.rfile.read(size)
            headers = {key.lower(): value for key, value in self.headers.items()}
            payload = ota_config(headers, self.websocket_url, self.project_root)
        except (AccessDenied, FileNotFoundError):
            self._send(401, {"error": "unauthorized"})
            return
        except (ValueError, json.JSONDecodeError):
            self._send(400, {"error": "invalid_request"})
            return
        self._send(200, payload)

    def log_message(self, format: str, *args) -> None:
        # The standard handler logs paths only; never log Authorization headers.
        super().log_message(format, *args)


def main() -> None:
    Handler.websocket_url = validate_ws_url(os.environ["COMPANION_PUBLIC_WSS_URL"])
    Handler.project_root = os.environ.get("COMPANION_PROJECT_ROOT", "/app")
    port = int(os.environ.get("COMPANION_OTA_PORT", "8004"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
