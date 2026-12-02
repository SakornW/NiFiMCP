"""Oversized tool results are rejected with an actionable ToolError."""

import asyncio

import pytest
from mcp.server.fastmcp.exceptions import ToolError

import config.settings as settings
from nifi_mcp_server.api_tools.utils import tool_phases


@tool_phases(["Review"])
async def _big_tool(n: int):
    return {"items": ["x" * 100] * n}


def test_large_result_rejected(monkeypatch):
    monkeypatch.setitem(settings._APP_CONFIG.setdefault("mcp_features", {}), "max_tool_result_chars", 5000)
    with pytest.raises(ToolError) as e:
        asyncio.run(_big_tool(1000))
    assert "too large" in str(e.value) and "_big_tool" in str(e.value)


def test_small_result_passes(monkeypatch):
    monkeypatch.setitem(settings._APP_CONFIG.setdefault("mcp_features", {}), "max_tool_result_chars", 5000)
    assert len(asyncio.run(_big_tool(10))["items"]) == 10


def test_zero_disables_guard(monkeypatch):
    monkeypatch.setitem(settings._APP_CONFIG.setdefault("mcp_features", {}), "max_tool_result_chars", 0)
    assert len(asyncio.run(_big_tool(1000))["items"]) == 1000
