"""Regression tests for NiFiClient httpx client lifecycle.

Before the fix, every NiFi API call went through ``_get_client()``, which closed
the shared httpx client and built a new one. Any request still in flight on the
old client (e.g. a slow /controller-services call while another tool call ran)
died with ``httpx.ReadError('')``. Concurrent first calls also stampeded
/access/token.
"""

import asyncio

import httpx
import pytest

from nifi_mcp_server.nifi_client import NiFiAuthenticationError, NiFiClient


def test_get_client_reuses_same_open_client(make_nifi_client):
    async def run():
        c = make_nifi_client()
        a = await c._get_client()
        assert a is await c._get_client()
        await c.close()
        assert a.is_closed

    asyncio.run(run())


def test_token_change_updates_auth_header_in_place(make_nifi_client):
    async def run():
        c = make_nifi_client(token="old")
        cl = await c._get_client()
        assert cl.headers["Authorization"] == "Bearer old"
        c._token = "new"
        assert await c._get_client() is cl, "no rebuild: keep pooled connections"
        assert cl.headers["Authorization"] == "Bearer new"
        c._token = None
        await c._get_client()
        assert "Authorization" not in cl.headers
        await c.close()

    asyncio.run(run())


@pytest.mark.usefixtures("no_env_proxy")
def test_slow_in_flight_request_survives_concurrent_call(make_nifi_client):
    """Real sockets: a slow request must not be torn down by another concurrent call.

    Reproduces the ReadError('') seen in production logs.
    """

    async def run():
        release = asyncio.Event()
        slow_received = asyncio.Event()

        async def handle(reader, writer):
            # Minimal HTTP/1.1 server: answers every request on a keep-alive connection.
            try:
                while True:
                    head = await reader.readuntil(b"\r\n\r\n")
                    if head.split(b" ", 2)[1].endswith(b"/flow/process-groups/root"):
                        slow_received.set()
                        await release.wait()
                        body = b'{"processGroupFlow": {"id": "root-id"}}'
                    else:
                        body = b'{"processors": []}'
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                                 b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
                    await writer.drain()
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            finally:
                writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        c = make_nifi_client(base_url=f"http://127.0.0.1:{port}/nifi-api")
        try:
            slow = asyncio.create_task(c.get_root_process_group_id())
            await asyncio.wait_for(slow_received.wait(), 5)  # slow request is in flight
            await c.list_processors("root-id")
            c._token = "rotated"            # token rotation mid-flight must not hurt either
            await c.list_processors("root-id")
            release.set()
            assert await slow == "root-id"
        finally:
            await c.close()
            server.close()

    asyncio.run(run())


def test_limits_and_bounded_pool_wait(make_nifi_client):
    async def run():
        c = make_nifi_client(timeout_seconds=45, max_concurrent_requests=3)
        cl = await c._get_client()
        assert cl._transport._pool._max_connections == 3  # httpx internals: limit really applied
        assert cl.timeout.read == 45
        assert cl.timeout.pool is not None and cl.timeout.pool >= 45, "pool wait must be bounded"
        await c.close()

    asyncio.run(run())


def test_concurrent_calls_authenticate_once():
    async def run():
        c = NiFiClient(base_url="https://nifi.example/nifi-api", server_id="s")
        calls = []

        async def fake_auth(server_id=None):
            calls.append(server_id)
            await asyncio.sleep(0.05)
            c._token = "tok"

        c.authenticate = fake_auth
        await asyncio.gather(*[c._ensure_authenticated() for _ in range(20)])
        assert calls == ["s"]

    asyncio.run(run())


def test_stale_401_does_not_clear_fresh_token(make_nifi_client):
    """A 401 for a request sent with an old token must not discard a newer token."""

    def handler(request):
        return httpx.Response(401, text="Session Expired", request=request)

    async def run():
        c = make_nifi_client(token="old", transport=httpx.MockTransport(handler))
        request = httpx.Request("GET", "https://nifi.example/nifi-api/x", headers={"Authorization": "Bearer old"})
        err = httpx.HTTPStatusError("401", request=request, response=httpx.Response(401, text="Session Expired", request=request))
        c._token = "new"  # a sibling call already re-authenticated
        with pytest.raises(NiFiAuthenticationError):
            await c._handle_http_status_error(err, "test")
        assert c._token == "new"
        c._token = "old"
        with pytest.raises(NiFiAuthenticationError):
            await c._handle_http_status_error(err, "test")
        assert c._token is None
        await c.close()

    asyncio.run(run())


def test_reconfigure_drains_old_client_and_applies_tuning(make_nifi_client):
    async def run():
        c = make_nifi_client(timeout_seconds=30, max_concurrent_requests=8)
        old = await c._get_client()
        c.reconfigure(base_url="https://other/nifi-api", username="u", password="p", tls_verify=False,
                      credential_callback=None, server_id="other", timeout_seconds=60, max_concurrent_requests=2)
        assert not old.is_closed, "in-flight calls on the old server must finish"
        assert c._token is None and c._server_id == "other"
        new = await c._get_client()
        assert new is not old and str(new.base_url).startswith("https://other")
        assert new.timeout.read == 60 and new._transport._pool._max_connections == 2
        await c.close()
        assert old.is_closed and new.is_closed

    asyncio.run(run())
