"""Cross-platform data paths (Windows / Linux)."""

from __future__ import annotations

import os
from pathlib import Path

from platformdirs import user_data_dir

APP_NAME = "mcp-dbclient"
ENV_HOME = "DBCLIENT_HOME"


def data_dir() -> Path:
    """Data directory: DBCLIENT_HOME or the OS default via platformdirs.

    Windows: %LOCALAPPDATA%\\mcp-dbclient\\mcp-dbclient
    Linux:   ~/.local/share/mcp-dbclient
    """
    override = os.environ.get(ENV_HOME)
    if override:
        return Path(override).expanduser()
    return Path(user_data_dir(APP_NAME))


def ensure_data_dir() -> Path:
    path = data_dir()
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)  # harmless on Windows; restricts access on Linux
    except OSError:
        pass
    return path


def db_path() -> Path:
    return ensure_data_dir() / "connections.db"


def audit_path() -> Path:
    return ensure_data_dir() / "audit.jsonl"
