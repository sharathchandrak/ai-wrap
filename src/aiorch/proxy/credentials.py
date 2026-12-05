"""API-key loading for Phase 3 cloud adapters.

Keys come from real environment variables first, then
``~/.ai-wrap/credentials.env`` (``KEY=value`` lines, ``#`` comments).
They are never written to config files, logs, or SQLite.
"""

from __future__ import annotations

import os
from pathlib import Path

from aiorch.config import global_home


def credentials_path() -> Path:
    return global_home() / "credentials.env"


def load_credentials() -> dict[str, str]:
    path = credentials_path()
    creds: dict[str, str] = {}
    if not path.exists():
        return creds
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        creds[key.strip()] = value.strip().strip('"').strip("'")
    return creds


def api_key_for(env_name: str) -> str | None:
    """Resolve one key; real env wins over the credentials file. None if unset."""
    if not env_name:
        return None
    return os.environ.get(env_name) or load_credentials().get(env_name)
