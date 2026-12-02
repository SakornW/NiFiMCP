"""Network exposure defaults for the REST bridge and chat UI.

Neither server has authentication, and both can drive NiFi (create/start
processors, call HTTP endpoints, use stored NiFi credentials and LLM keys).
They therefore default to loopback-only binding and only accept browser
requests / WebSocket connections from local origins.

Overrides (only do this behind your own auth / reverse proxy):
  NIFIMCP_BIND_HOST            e.g. 0.0.0.0 to listen on all interfaces
  NIFIMCP_ALLOWED_ORIGIN_REGEX e.g. ^https://nifi-chat\\.example\\.com$
"""

from __future__ import annotations

import os
import re
from typing import Optional

LOCAL_ORIGIN_REGEX = r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$"


def bind_host() -> str:
    return os.environ.get("NIFIMCP_BIND_HOST", "127.0.0.1")


def allowed_origin_regex() -> str:
    return os.environ.get("NIFIMCP_ALLOWED_ORIGIN_REGEX", LOCAL_ORIGIN_REGEX)


def is_allowed_origin(origin: Optional[str]) -> bool:
    """Non-browser clients send no Origin and are allowed; browsers must match the regex."""
    if not origin:
        return True
    return re.match(allowed_origin_regex(), origin) is not None
