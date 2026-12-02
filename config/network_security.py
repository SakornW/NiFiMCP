"""Network exposure policy for the REST bridge and chat UI.

Neither server has authentication, and both can drive NiFi (create/start
processors, call HTTP endpoints, use stored NiFi credentials and LLM keys).
They therefore default to:

* loopback-only binding (when started via ``python -m`` / ``__main__``);
* Host header allow-list (blocks DNS-rebinding attacks from web pages);
* CORS limited to local browser origins;
* rejecting cross-site state-changing requests (CSRF via "simple" requests
  that CORS does not block) and cross-site WebSocket connections.

Overrides (only behind your own auth / reverse proxy):
  NIFIMCP_BIND_HOST            e.g. 0.0.0.0 to listen on all interfaces
  NIFIMCP_ALLOWED_HOSTS        comma-separated Host names, e.g. nifi-chat.example.com
  NIFIMCP_ALLOWED_ORIGIN_REGEX e.g. ^https://nifi-chat\\.example\\.com$
"""

from __future__ import annotations

import os
import re
from typing import Optional

LOCAL_ORIGIN_REGEX = r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$"
LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]")
_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def bind_host() -> str:
    return os.environ.get("NIFIMCP_BIND_HOST", "127.0.0.1")


def allowed_origin_regex() -> str:
    return os.environ.get("NIFIMCP_ALLOWED_ORIGIN_REGEX", LOCAL_ORIGIN_REGEX)


def allowed_hosts() -> set[str]:
    raw = os.environ.get("NIFIMCP_ALLOWED_HOSTS")
    hosts = [h.strip().lower() for h in raw.split(",")] if raw else list(LOCAL_HOSTS)
    return {h for h in hosts if h}


def is_allowed_origin(origin: Optional[str]) -> bool:
    """Non-browser clients send no Origin and are allowed; browsers must match the regex.

    fullmatch, to match Starlette CORSMiddleware's allow_origin_regex semantics.
    """
    if not origin:
        return True
    return re.fullmatch(allowed_origin_regex(), origin) is not None


def _host_without_port(host: str) -> str:
    host = host.strip().lower()
    if host.startswith("["):  # [::1]:8000
        return host.split("]", 1)[0] + "]"
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


class LocalOnlyMiddleware:
    """ASGI middleware: Host allow-list, cross-site write/WebSocket rejection."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        reason = None
        if _host_without_port(headers.get("host", "")) not in allowed_hosts():
            reason = "host not allowed"
        elif scope["type"] == "websocket" or scope.get("method") in _UNSAFE_METHODS:
            if not is_allowed_origin(headers.get("origin")) or headers.get("sec-fetch-site") == "cross-site":
                reason = "cross-site request not allowed"
        if reason is None:
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = reason.encode()
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"text/plain"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


def apply_local_only_policy(app) -> None:
    """Install CORS for allowed browser origins plus LocalOnlyMiddleware."""
    from fastapi.middleware.cors import CORSMiddleware

    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=allowed_origin_regex(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # Added last = outermost: runs before CORS, so rejected requests never reach routes.
    app.add_middleware(LocalOnlyMiddleware)
