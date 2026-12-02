"""invoke_http_endpoint must not buffer unbounded bodies, leak secrets, or hit metadata IPs."""

import asyncio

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
        "http://2852039166/",               # decimal form of 169.254.169.254
        "http://0xA9FEA9FE/",               # hex form
        "http://169.254.43518/",            # short dotted form
        "http://[::ffff:169.254.169.254]/",  # IPv4-mapped IPv6
        "http://[fe80::1]/",
        "http://[fd00:ec2::254]/",          # AWS IMDS over IPv6
        "http://100.100.100.200/",          # Alibaba metadata
        "file:///etc/passwd",
        "ftp://example.com/x",
    ],
)
def test_blocked_urls(url):
    assert asyncio.run(_blocked_url_reason(url))


@pytest.mark.parametrize("url", ["http://localhost:9999/x", "https://nifi.internal.invalid:8443/a", "http://10.0.0.5/b"])
def test_allowed_urls(url):
    assert asyncio.run(_blocked_url_reason(url)) is None


def test_redact_headers():
    out = _redact_headers({"Authorization": "Bearer x", "Content-Type": "a", "X-Api-Key": "k"})
    assert out == {"Authorization": "***REDACTED***", "Content-Type": "a", "X-Api-Key": "***REDACTED***"}


def test_blocked_url_raises_tool_error():
    with pytest.raises(ToolError):
        asyncio.run(invoke_http_endpoint(url="http://169.254.169.254/", process_group_id="root", method="GET"))


@pytest.mark.usefixtures("no_env_proxy")
def test_large_response_is_truncated():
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
    assert result["response_body"] == "y" * 1000 + "... [truncated at 1000 bytes]"
    assert result["request_details"]["headers"]["Authorization"] == "***REDACTED***"
