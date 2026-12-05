"""Compatibility shim: the worker lives in :mod:`backend.worker`.

Kept so pre-refactor import paths such as ``from worker.runner import
run_scenario`` keep working after the backend code moved under ``backend/``.
New code should import ``backend.worker.*`` directly.
"""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

__all__ = ["runner"]


def __getattr__(name: str):
    """Lazily forward submodule lookups to ``backend.worker``."""
    if name == "runner":
        import backend.worker.runner

        return backend.worker.runner
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
