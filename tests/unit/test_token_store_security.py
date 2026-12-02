"""Token store file must be owner-only and written atomically."""

import os
import stat

import pytest

from nifi_mcp_server.token_store import TokenStore

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")


def _mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


def test_new_store_is_0600(tmp_path):
    p = tmp_path / "tokens.json"
    store = TokenStore(str(p))
    store.set_token("s1", "a.b.c")
    assert _mode(p) == 0o600
    assert store.get_token("s1") == "a.b.c"


def test_existing_world_readable_store_is_tightened(tmp_path):
    p = tmp_path / "tokens.json"
    p.write_text('{"s": "x.y.z"}')
    os.chmod(p, 0o644)
    store = TokenStore(str(p))
    assert _mode(p) == 0o600
    assert store.get_token("s") == "x.y.z"


def test_no_temp_files_left_behind(tmp_path):
    p = tmp_path / "tokens.json"
    store = TokenStore(str(p))
    for i in range(5):
        store.set_token(f"s{i}", "t")
    store.clear_token("s0")
    assert sorted(x.name for x in tmp_path.iterdir()) == ["tokens.json", "tokens.json.lock"]
    assert store.get_all_server_ids() == ["s1", "s2", "s3", "s4"]


def test_concurrent_updates_from_two_stores_are_not_lost(tmp_path):
    """Two processes (here: two instances) updating different keys must both persist."""
    import threading

    p = tmp_path / "tokens.json"
    a, b = TokenStore(str(p)), TokenStore(str(p))

    def writer(store, prefix):
        for i in range(30):
            store.set_token(f"{prefix}{i}", "t")

    threads = [threading.Thread(target=writer, args=(a, "a")), threading.Thread(target=writer, args=(b, "b"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(TokenStore(str(p)).get_all_server_ids()) == 60
