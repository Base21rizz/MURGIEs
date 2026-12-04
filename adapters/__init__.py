"""Configuration-swappable adapters: SQLite history store and LLM summarizer.

Submodules are imported lazily by callers (``from adapters.sqlite_store import SqliteStore``)
so that importing the package itself has no side effects.
"""
