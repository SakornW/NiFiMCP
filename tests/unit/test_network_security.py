"""REST bridge / chat UI must not be reachable from arbitrary browser origins."""

from fastapi.testclient import TestClient

from config.network_security import bind_host, is_allowed_origin


def test_default_bind_is_loopback(monkeypatch):
    monkeypatch.delenv("NIFIMCP_BIND_HOST", raising=False)
    assert bind_host() == "127.0.0.1"


def test_origin_checks(monkeypatch):
    monkeypatch.delenv("NIFIMCP_ALLOWED_ORIGIN_REGEX", raising=False)
    assert is_allowed_origin(None)
    assert is_allowed_origin("http://localhost:3000")
    assert is_allowed_origin("http://127.0.0.1:8000")
    assert not is_allowed_origin("https://evil.example")
    assert not is_allowed_origin("http://localhost.evil.example")


def test_rest_bridge_cors_rejects_foreign_origin():
    from nifi_mcp_server.server import app

    client = TestClient(app)
    preflight = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "x-nifi-server-id,content-type"}
    bad = client.options("/tools/list_nifi_objects", headers={"Origin": "https://evil.example", **preflight})
    assert "access-control-allow-origin" not in bad.headers
    good = client.options("/tools/list_nifi_objects", headers={"Origin": "http://localhost:3000", **preflight})
    assert good.headers.get("access-control-allow-origin") == "http://localhost:3000"


def test_chat_ui_websocket_rejects_foreign_origin():
    import pytest
    from starlette.websockets import WebSocketDisconnect

    from api.main import app

    client = TestClient(app)
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect("/ws", headers={"Origin": "https://evil.example"}) as ws:
            ws.receive_text()
    assert e.value.code == 1008
