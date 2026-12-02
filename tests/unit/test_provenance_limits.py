"""Provenance result extraction and bounded content reads."""

import asyncio

import httpx

from nifi_mcp_server.nifi_client import (
    MAX_PROVENANCE_CONTENT_BYTES,
    NiFiClient,
    extract_provenance_events,
)


def test_extract_events_from_results_block():
    status = {"finished": True, "results": {"provenanceEvents": [{"eventId": 1}]}}
    assert extract_provenance_events(status) == [{"eventId": 1}]


def test_extract_events_handles_missing_and_legacy_shapes():
    assert extract_provenance_events({}) == []
    assert extract_provenance_events(None) == []
    assert extract_provenance_events({"provenanceEvents": [{"eventId": 2}]}) == [{"eventId": 2}]


def _client_with(handler) -> NiFiClient:
    c = NiFiClient(base_url="https://nifi.example/nifi-api", server_id="s")
    c._token = "tok"
    real = c._get_client

    async def patched():
        cl = await real()
        cl._transport = httpx.MockTransport(handler)
        cl._mounts = {}
        return cl

    c._get_client = patched
    return c


def test_content_read_stops_at_limit_even_if_server_sends_more():
    big = b"x" * (5 * 1024 * 1024)

    def handler(request):
        return httpx.Response(200, content=big)

    async def run():
        c = _client_with(handler)
        data, truncated = await c.read_provenance_event_content(1, "output", 10_000)
        assert len(data) == 10_000 and truncated
        data, truncated = await c.read_provenance_event_content(1, "output", 10**12)
        assert len(data) == MAX_PROVENANCE_CONTENT_BYTES and truncated
        await c.close()

    asyncio.run(run())


def test_content_read_small_payload_not_truncated():
    def handler(request):
        return httpx.Response(200, content=b"hello")

    async def run():
        c = _client_with(handler)
        assert await c.read_provenance_event_content(1, "input", 4096) == (b"hello", False)
        await c.close()

    asyncio.run(run())
