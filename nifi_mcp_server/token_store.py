"""
Persistent token storage for OIDC authentication.

This module provides file-based token storage that can be shared
across multiple processes (frontend API and MCP server).
"""

import contextlib
import json
import os
import tempfile
from pathlib import Path
from typing import Optional, Dict
from loguru import logger

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None


class TokenStore:
    """File-based token storage shared by the chat API and MCP server processes.

    Writes are atomic (0600 temp file + rename) so readers never see a partial file.
    Read-modify-write updates are serialized across processes with an exclusive lock on
    a sidecar ``.lock`` file (POSIX; on Windows concurrent updates are last-writer-wins).
    """

    def __init__(self, store_path: str = "nifi_tokens.json"):
        """Initialize token store.

        Args:
            store_path: Path to the JSON file for storing tokens
        """
        self.store_path = Path(store_path)
        self._lock_path = self.store_path.with_name(self.store_path.name + ".lock")
        self.logger = logger.bind(component="TokenStore")
        if self.store_path.exists():
            self._restrict_permissions()
        else:
            self._atomic_write({})
            self.logger.debug(f"Created token store file: {self.store_path}")

    def _restrict_permissions(self):
        """Bearer tokens grant full NiFi access as the user: never group/world readable."""
        try:
            if os.name == "posix" and (self.store_path.stat().st_mode & 0o077):
                os.chmod(self.store_path, 0o600)
        except OSError as e:
            self.logger.warning(f"Could not restrict permissions on {self.store_path}: {e}")

    @contextlib.contextmanager
    def _update_lock(self):
        """Exclusive cross-process lock for read-modify-write (no-op without fcntl)."""
        if fcntl is None:
            yield
            return
        fd = os.open(self._lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)  # releases the lock

    def _atomic_write(self, data: Dict[str, str]):
        """Write via a temp file (mkstemp creates it 0600) + rename."""
        fd, tmp = tempfile.mkstemp(prefix=".nifi_tokens.", suffix=".tmp", dir=self.store_path.parent)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.store_path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def _read_store(self) -> Dict[str, str]:
        """Read tokens; a missing or corrupt file reads as empty."""
        try:
            with open(self.store_path, "r") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except json.JSONDecodeError:
            self.logger.warning(f"Token store file corrupted, resetting: {self.store_path}")
            return {}
        except Exception as e:
            self.logger.error(f"Error reading token store: {e}")
            return {}

    def _update(self, mutate) -> None:
        """Apply ``mutate(data) -> bool changed`` under the cross-process lock and persist."""
        try:
            with self._update_lock():
                data = self._read_store()
                if mutate(data):
                    self._atomic_write(data)
        except Exception as e:
            self.logger.error(f"Error writing token store: {e}")
            raise

    def set_token(self, server_id: str, token: str):
        """Store a token for a server."""
        def mutate(data):
            data[server_id] = token
            return True
        self._update(mutate)
        self.logger.debug(f"Stored token for server {server_id} (length: {len(token)})")

    def get_token(self, server_id: str) -> Optional[str]:
        """Retrieve a token for a server."""
        data = self._read_store()
        token = data.get(server_id)
        if token:
            self.logger.debug(f"Retrieved token for server {server_id} (length: {len(token)})")
        else:
            self.logger.debug(f"No token found for server {server_id}")
        return token
    
    def clear_token(self, server_id: str):
        """Remove a token for a server."""
        self._update(lambda data: data.pop(server_id, None) is not None)
        self.logger.debug(f"Cleared token for server {server_id}")

    def get_all_server_ids(self) -> list:
        """Get list of all server IDs with stored tokens."""
        data = self._read_store()
        return list(data.keys())


# Global token store instance
_token_store_instance = TokenStore()

def set_token(server_id: str, token: str):
    """Store a token for a server."""
    _token_store_instance.set_token(server_id, token)

def get_token(server_id: str) -> Optional[str]:
    """Retrieve a token for a server."""
    return _token_store_instance.get_token(server_id)

def clear_token(server_id: str):
    """Remove a token for a server."""
    _token_store_instance.clear_token(server_id)

def get_token_store_keys() -> list:
    """Get list of all server IDs with stored tokens."""
    return _token_store_instance.get_all_server_ids()

