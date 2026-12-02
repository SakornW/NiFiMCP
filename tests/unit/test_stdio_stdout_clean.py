"""stdout must carry only JSON-RPC in MCP stdio mode.

config/settings.py used to print ~30 lines of configuration summary to stdout at
import time (and a warning at runtime), which MCP clients read as corrupt
protocol messages.
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


# Inject a dummy server so the test does not depend on a local config.yaml.
# No NiFi connection is made: the stdio server authenticates lazily.
_BOOT = (
    "import config.settings as s; "
    "s._APP_CONFIG.setdefault('nifi', {})['servers'] = "
    "[{'id': 't', 'name': 't', 'url': 'http://127.0.0.1:9/nifi-api'}]; "
    "from nifi_mcp_server.stdio_server import main; main()"
)


def test_stdio_server_stdout_is_pure_jsonrpc():
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    }
    proc = subprocess.run(
        [sys.executable, "-c", _BOOT],
        input=json.dumps(init) + "\n",
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=60,
    )
    lines = [l for l in proc.stdout.splitlines() if l.strip()]
    assert lines, f"no stdout; stderr tail: {proc.stderr[-2000:]}"
    for line in lines:
        msg = json.loads(line)  # every line must be a JSON-RPC message
        assert msg.get("jsonrpc") == "2.0", line


def test_settings_import_prints_nothing_to_stdout():
    proc = subprocess.run(
        [sys.executable, "-c", "import config.settings, config.logging_setup"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == ""
