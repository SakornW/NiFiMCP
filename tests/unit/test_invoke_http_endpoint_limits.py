"""invoke_http_endpoint must not buffer unbounded bodies, leak secrets, or hit metadata IPs."""

import asyncio
import os

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from nifi_mcp_server.api_tools.operation import (
    _blocked_url_reason,
    _redact_headers,
    invoke_http_endpoint,
)


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data/",
        "http://[fe80::1]/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "file:///etc/passwd",
        "ftp://example.com/x",
    ],
)
def test_blocked_urls(url):
    assert _blocked_url_reason(url)


@pytest.mark.parametrize("url", ["http://localhost:9999/x", "https://nifi.internal:8443/a", "http://10.0.0.5/b"])
def test_allowed_urls(url):
    assert _blocked_url_reason(url) is None


def test_redact_headers():
    out = _redact_headers({"Authorization": "Bearer x", "Content-Type": "a", "X-Api-Key": "k"})
    assert out == {"Authorization": "***REDACTED***", "Content-Type": "a", "X-Api-Key": "***REDACTED***"}


def test_blocked_url_raises_tool_error():
    with pytest.raises(ToolError):
        asyncio.run(invoke_http_endpoint(url="http://169.254.169.254/", process_group_id="root", method="GET"))


def test_large_response_is_truncated(monkeypatch):
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(k, raising=False)
    big = b"y" * (3 * 1024 * 1024)

    async def run():
        async def handle(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(big)).encode() + b"\r\n\r\n")
            try:
                writer.write(big)
                await writer.drain()
            except ConnectionError:
                pass
            writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            return await invoke_http_endpoint(
                url=f"http://127.0.0.1:{port}/big",
                process_group_id="root",
                method="GET",
                headers={"Authorization": "Bearer secret"},
                max_response_bytes=1000,
            )
        finally:
            server.close()

    result = asyncio.run(run())
    assert result["status"] == "success", result
    assert result["response_truncated"] is True
    assert result["response_body"].startswith("y" * 1000)
    assert len(result["response_body"]) < 1100
    assert result["request_details"]["headers"]["Authorization"] == "***REDACTED***"
