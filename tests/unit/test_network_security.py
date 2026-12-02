"""REST bridge / chat UI must not be drivable from other sites (CORS, CSRF, DNS rebinding)."""

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from config.network_security import bind_host, is_allowed_origin

LOCAL = "http://localhost"
PREFLIGHT = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "x-nifi-server-id,content-type"}


@pytest.fixture(autouse=True)
def _default_policy(monkeypatch):
    for var in ("NIFIMCP_BIND_HOST", "NIFIMCP_ALLOWED_HOSTS", "NIFIMCP_ALLOWED_ORIGIN_REGEX"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(scope="module")
def bridge():
    from nifi_mcp_server.server import app
    return TestClient(app, base_url=LOCAL)


@pytest.fixture(scope="module")
def chat_ui():
    from api.main import app
    return TestClient(app, base_url=LOCAL)


def test_default_bind_is_loopback():
    assert bind_host() == "127.0.0.1"


@pytest.mark.parametrize("origin,allowed", [
    (None, True),
    ("http://localhost:3000", True),
    ("http://127.0.0.1:8000", True),
    ("https://evil.example", False),
    ("http://localhost.evil.example", False),
    ("http://localhost:3000\n", False),
])
def test_origin_checks(origin, allowed):
    assert is_allowed_origin(origin) is allowed


def test_cors_preflight_only_for_local_origins(bridge):
    bad = bridge.options("/tools/list_nifi_objects", headers={"Origin": "https://evil.example", **PREFLIGHT})
    assert "access-control-allow-origin" not in bad.headers
    good = bridge.options("/tools/list_nifi_objects", headers={"Origin": "http://localhost:3000", **PREFLIGHT})
    assert good.headers.get("access-control-allow-origin") == "http://localhost:3000"


def test_cross_site_simple_post_is_rejected(chat_ui):
    """CSRF: a 'simple' cross-site POST is not blocked by CORS; the middleware must stop it."""
    r = chat_ui.post("/api/chat/", content=b'{"content": "x"}', headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = chat_ui.post("/api/chat/", content=b'{"content": "x"}', headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403


def test_dns_rebinding_host_is_rejected(bridge):
    r = bridge.get("/config/nifi-servers", headers={"Host": "rebind.attacker.example:8000"})
    assert r.status_code == 403


def test_local_requests_pass(bridge):
    assert bridge.get("/config/nifi-servers").status_code == 200


def test_chat_ui_websocket_rejects_foreign_origin(chat_ui):
    with pytest.raises(WebSocketDisconnect) as e:
        with chat_ui.websocket_connect("/ws", headers={"Origin": "https://evil.example"}) as ws:
            ws.receive_text()
    assert e.value.code == 1008
