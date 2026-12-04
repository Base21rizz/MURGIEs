"""Compatibility shim: adapters live in :mod:`backend.adapters`.

Kept so commands, tests and merged code that still use the pre-refactor import
paths (``from adapters.sqlite_store import SqliteStore``,
``from adapters import summarize_incident``) keep working after the backend
code moved under ``backend/``.  New code should import ``backend.adapters.*``
directly.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_EXPORTS = {
    "SqliteStore": "backend.adapters.sqlite_store",
    "resolve_db_path": "backend.adapters.sqlite_store",
    "summarize_incident": "backend.adapters.llm_summarizer",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    """Lazily forward public names to their real home in ``backend.adapters``."""
    if name in _EXPORTS:
        return getattr(importlib.import_module(_EXPORTS[name]), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
