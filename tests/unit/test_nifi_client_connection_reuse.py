"""Regression tests for NiFiClient httpx client lifecycle.

Before the fix, every NiFi API call went through ``_get_client()``, which closed
the shared httpx client and built a new one. Any request still in flight on the
old client (e.g. a slow /controller-services call while another tool call ran)
died with ``httpx.ReadError('')``. Concurrent first calls also stampeded
/access/token.
"""

import asyncio

import httpx

from nifi_mcp_server.nifi_client import NiFiClient


def _client(**kw) -> NiFiClient:
    c = NiFiClient(base_url="https://nifi.example/nifi-api", server_id="s", **kw)
    c._token = "tok"
    return c


def test_get_client_reuses_same_open_client():
    async def run():
        c = _client()
        a = await c._get_client()
        b = await c._get_client()
        assert a is b
        assert not a.is_closed
        await c.close()
        assert a.is_closed

    asyncio.run(run())


def test_token_change_rebuilds_client_without_closing_in_flight_one():
    async def run():
        c = _client()
        old = await c._get_client()
        c._token = "new-token"
        new = await c._get_client()
        assert new is not old
        assert not old.is_closed, "in-flight requests on the old client must not be killed"
        assert new.headers["Authorization"] == "Bearer new-token"
        await c.close()
        assert old.is_closed and new.is_closed

    asyncio.run(run())


def test_slow_in_flight_request_survives_concurrent_call():
    """Real sockets: a slow request must not be torn down by another concurrent call.

    Reproduces the ReadError('') seen in production logs (old code closed the shared
    httpx client on every _get_client() call).
    """

    async def run():
        async def handle(reader, writer):
            head = await reader.readuntil(b"\r\n\r\n")
            path = head.split(b" ", 2)[1]
            if path.endswith(b"/flow/process-groups/root"):
                await asyncio.sleep(0.5)
                body = b'{"processGroupFlow": {"id": "root-id"}}'
            else:
                body = b'{"processors": []}'
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
            )
            await writer.drain()
            try:
                while await reader.read(65536):  # keep-alive until client closes
                    pass
            finally:
                writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        c = NiFiClient(base_url=f"http://127.0.0.1:{port}/nifi-api", server_id="s")
        c._token = "tok"
        real_get_client = c._get_client

        async def no_proxy_client():
            cl = await real_get_client()
            cl._mounts = {}  # ignore HTTP(S)_PROXY from the environment
            return cl

        c._get_client = no_proxy_client
        try:
            slow = asyncio.create_task(c.get_root_process_group_id())
            await asyncio.sleep(0.1)
            await c.list_processors("root-id")
            assert await slow == "root-id"
        finally:
            await c.close()
            server.close()

    asyncio.run(run())


def test_connection_limits_and_timeout_are_applied():
    async def run():
        c = _client(timeout_seconds=45, max_concurrent_requests=3)
        cl = await c._get_client()
        pool = cl._transport._pool
        assert pool._max_connections == 3
        assert cl.timeout.read == 45
        assert cl.timeout.pool is None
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
