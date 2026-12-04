"""Worker lane: end-to-end scenario runner.

Importing this package has no side effects; :func:`run_scenario` is re-exported
lazily from :mod:`backend.worker.runner`.
"""

from typing import Any

__all__ = ["run_scenario"]


def __getattr__(name: str) -> Any:
    """Import the runner lazily so ``import backend.worker`` stays cheap."""
    if name == "run_scenario":
        from .runner import run_scenario

        return run_scenario
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
