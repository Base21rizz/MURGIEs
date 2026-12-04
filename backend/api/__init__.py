"""API lane: FastAPI surface for scenario runs and audit history.

Importing this package has no side effects; :data:`app` and :func:`create_app`
are re-exported lazily from :mod:`backend.api.main` so ``from backend.api import app`` does not
build the application until it is actually needed.
"""

from typing import Any

__all__ = ["app", "create_app"]


def __getattr__(name: str) -> Any:
    """Import the FastAPI application lazily."""
    if name in {"app", "create_app"}:
        from . import main

        return getattr(main, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
