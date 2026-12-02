"""The access-log hook must not buffer response bodies (streamed reads stay bounded)."""

import asyncio

import httpx

from nifi_mcp_server.nifi_client import _log_nifi_api_access, _mark_nifi_request_start


def test_hook_does_not_consume_stream_and_stamps_start_time():
    async def body():
        yield b"x" * 10

    async def run():
        request = httpx.Request("GET", "https://nifi.example/nifi-api/provenance-events/1/content/output")
        await _mark_nifi_request_start(request)
        response = httpx.Response(200, request=request, content=body())
        await _log_nifi_api_access(response, "srv")
        assert not response.is_stream_consumed
        assert request.extensions["nifi_access_start"] > 0
        await response.aclose()

    asyncio.run(run())
