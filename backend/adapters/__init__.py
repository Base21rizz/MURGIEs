"""Configuration-swappable adapters: SQLite history store and LLM summarizer.

Submodules are imported lazily by callers (``from backend.adapters.sqlite_store import SqliteStore``)
so that importing the package itself has no side effects.  ``summarize_incident`` is
re-exported lazily from :mod:`backend.adapters.llm_summarizer` for the same reason.
"""

from typing import Any

__all__ = ["detective_briefing", "llm_status", "resolve_provider", "summarize_incident"]

_LAZY_ATTRS = {
    "summarize_incident": "summarize_incident",
    "detective_briefing": "detective_briefing",
    "resolve_provider": "resolve_provider",
    "llm_status": "llm_status",
}


def __getattr__(name: str) -> Any:
    """Import the LLM summariser lazily so ``import backend.adapters`` stays side-effect free."""
    attribute = _LAZY_ATTRS.get(name)
    if attribute is not None:
        from . import llm_summarizer

        return getattr(llm_summarizer, attribute)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
