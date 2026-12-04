"""Compatibility shim: the summariser lives in :mod:`backend.adapters.llm_summarizer`."""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.adapters.llm_summarizer import summarize_incident

__all__ = ["summarize_incident"]
