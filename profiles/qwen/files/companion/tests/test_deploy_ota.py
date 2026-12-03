import json
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from companion.adapters.xiaozhi.auth import AccessDenied

from deploy.ota_service import Handler, ota_config, validate_ws_url

WS_URL = "wss://voice.example.com/xiaozhi/v1/"
DEVICE_ID = "synthetic-client"
TOKEN = "a" * 40


@pytest.fixture
def registry(tmp_path):
    path = tmp_path / "data/device-access.json"
    path.parent.mkdir()
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "devices": {
                    DEVICE_ID: {"user_key": "synthetic-user", "token": TOKEN, "enabled": True}
                },
            }
        ),
        encoding="utf-8",
    )
    return tmp_path


def test_config_requires_the_device_token_and_does_not_return_it(registry):
    headers = {"device-id": DEVICE_ID, "authorization": f"Bearer {TOKEN}"}
    payload = ota_config(headers, WS_URL, str(registry))
    assert payload == {"websocket": {"url": WS_URL, "version": 1}}
    assert TOKEN not in json.dumps(payload)
    with pytest.raises(AccessDenied):
        ota_config({**headers, "authorization": "Bearer wrong"}, WS_URL, str(registry))


def test_public_url_requires_encrypted_device_transport():
    for url in ("ws://voice.example.com/xiaozhi/v1/", "wss://voice.example.com/other"):
        with pytest.raises(ValueError):
            validate_ws_url(url)


def test_http_endpoint_rejects_unregistered_requests(registry):
    class TestHandler(Handler):
        websocket_url = WS_URL
        project_root = str(registry)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), TestHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/xiaozhi/ota/"
    try:
        request = Request(url, data=b"{}", headers={"Device-Id": DEVICE_ID}, method="POST")
        with pytest.raises(HTTPError) as error:
            urlopen(request, timeout=2)
        assert error.value.code == 401

        request.add_header("Authorization", f"Bearer {TOKEN}")
        with urlopen(request, timeout=2) as response:
            assert response.status == 200
            assert json.load(response) == {"websocket": {"url": WS_URL, "version": 1}}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
