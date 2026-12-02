import pytest
import httpx
from typing import AsyncGenerator
from unittest.mock import patch, MagicMock

# Unit test configuration - no server connectivity required
# This prevents integration test fixtures from causing warnings

# Mock FastMCP to prevent import errors during unit tests
@pytest.fixture(scope="session", autouse=True)
def mock_fastmcp():
    """Mock FastMCP to prevent import errors in unit tests."""
    with patch('nifi_mcp_server.core.FastMCP') as mock_mcp:
        mock_mcp.return_value = MagicMock()
        yield

# Override the fixtures from parent conftest.py to prevent warnings
@pytest.fixture(scope="module")
def async_client():
    """Mock async client for unit tests (not used but prevents warnings)."""
    return None

@pytest.fixture(scope="module", autouse=True)  # Override the parent fixture completely
def check_server_connectivity():
    """Mock server connectivity check for unit tests (not used but prevents warnings)."""
    # Do nothing - unit tests don't need server connectivity
    return True

@pytest.fixture(scope="session")
def global_logger():
    """Mock logger for unit tests."""
    import logging
    return logging.getLogger(__name__)

@pytest.fixture(scope="session")
def base_url():
    """Base URL for unit tests; respects MCP_SERVER_URL or MCP_SERVER_PORT."""
    import os
    url = os.environ.get("MCP_SERVER_URL")
    if url:
        return url
    port = os.environ.get("MCP_SERVER_PORT", "8000")
    return f"http://localhost:{port}"

@pytest.fixture(scope="session")
def target_nifi_server_id():
    """Mock NiFi server ID for unit tests."""
    return "test-server"

@pytest.fixture(scope="session")
def nifi_test_server_id():
    """Mock NiFi test server ID for unit tests."""
    return "test-server"

@pytest.fixture
def anyio_backend():
    """Configure anyio to only use asyncio backend for unit tests."""
    return 'asyncio' 

# --- Shared fixtures for NiFiClient / tool tests -------------------------------

_PROXY_ENV_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


@pytest.fixture
def no_env_proxy(monkeypatch):
    """Drop proxy env vars so httpx talks to local test servers directly."""
    for var in _PROXY_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def app_config(monkeypatch):
    """Set config.yaml values for one test: app_config("mcp_features", "max_tool_result_chars", 10)."""
    import config.settings as settings

    def set_value(section: str, key: str, value):
        updated = dict(settings._APP_CONFIG.get(section) or {})
        updated[key] = value
        monkeypatch.setitem(settings._APP_CONFIG, section, updated)

    return set_value


@pytest.fixture
def make_nifi_client():
    """Factory for an already-'authenticated' NiFiClient (fake token), optionally on a mock transport."""
    from nifi_mcp_server.nifi_client import NiFiClient

    def make(base_url: str = "https://nifi.example/nifi-api", token: str = "tok", **kwargs):
        client = NiFiClient(base_url=base_url, server_id="s", **kwargs)
        client._token = token
        return client

    return make
