"""Oversized tool results are rejected at the outermost call only, with an actionable ToolError."""

import asyncio

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from nifi_mcp_server.api_tools.utils import tool_phases


@tool_phases(["Review"])
async def _big_tool(n: int):
    return {"items": ["x" * 100] * n}


@tool_phases(["Review"])
async def _outer_tool(n: int):
    inner = await _big_tool(n)  # nested tool call: large intermediate result is fine
    return {"count": len(inner["items"])}


@pytest.mark.parametrize("limit,n,should_raise", [(5000, 1000, True), (5000, 10, False), (0, 1000, False)])
def test_size_limit(app_config, limit, n, should_raise):
    app_config("mcp_features", "max_tool_result_chars", limit)
    if should_raise:
        with pytest.raises(ToolError) as e:
            asyncio.run(_big_tool(n))
        assert "_big_tool" in str(e.value) and "do NOT repeat" in str(e.value)
    else:
        assert len(asyncio.run(_big_tool(n))["items"]) == n


def test_nested_tool_calls_are_not_limited(app_config):
    app_config("mcp_features", "max_tool_result_chars", 5000)
    assert asyncio.run(_outer_tool(1000)) == {"count": 1000}
