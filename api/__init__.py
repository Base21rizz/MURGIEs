"""Compatibility shim for the pre-refactor import path.

The implementation lives in :mod:`backend.api`.  This package only exists so
older commands and IDE run configurations such as ``uvicorn api.main:app`` keep
working after the backend code moved under ``backend/``.
"""

from typing import Any

__all__ = ["app", "create_app"]


def __getattr__(name: str) -> Any:
    """Resolve the real application lazily from :mod:`backend.api`."""
    if name in {"app", "create_app"}:
        from backend.api import main

        return getattr(main, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
