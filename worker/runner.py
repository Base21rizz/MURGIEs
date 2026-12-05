"""Compatibility shim: the runner lives in :mod:`backend.worker.runner`."""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.worker.runner import (
    compute_stats,
    describe_revision,
    latest_revision,
    load_fixture,
    run_scenario,
)

__all__ = [
    "compute_stats",
    "describe_revision",
    "latest_revision",
    "load_fixture",
    "run_scenario",
]
