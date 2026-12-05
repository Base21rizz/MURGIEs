"""Compatibility shim: the store lives in :mod:`backend.adapters.sqlite_store`."""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.adapters.sqlite_store import SqliteStore, resolve_db_path

__all__ = ["SqliteStore", "resolve_db_path"]
