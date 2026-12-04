"""Configuration-swappable adapters: SQLite history store and LLM summarizer.

Submodules are imported lazily by callers (``from backend.adapters.sqlite_store import SqliteStore``)
so that importing the package itself has no side effects.  ``summarize_incident`` is
re-exported lazily from :mod:`backend.adapters.llm_summarizer` for the same reason.
"""

from typing import Any

__all__ = ["summarize_incident"]


def __getattr__(name: str) -> Any:
    """Import the LLM summariser lazily so ``import backend.adapters`` stays side-effect free."""
    if name == "summarize_incident":
        from .llm_summarizer import summarize_incident

        return summarize_incident
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
