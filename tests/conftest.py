"""Shared pytest configuration for the CHA-BAGAN OPS AI test suite.

Puts the repository root at the front of ``sys.path`` so that post-merge
imports such as ``import domain.guardrails`` or ``import api.main``
resolve regardless of where pytest was launched from, and exposes the
tiny helpers (``REPO_ROOT``, ``load_json``) shared by the Person 2 test
modules. Organizer-owned files (``tests/run_all.py``, ``tests/check_cases.py``,
``tests/acceptance/``) are never touched from here.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

# Make the repo root importable for post-merge teammate modules
# (domain.guardrails, api.main, ...) without requiring an installed package.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Absolute path to the repository root (C:\\MURGIEs on the team box)."""
    return REPO_ROOT


def load_json(path: Path) -> object:
    """Parse a UTF-8 JSON file with a readable error message.

    Raises ``RuntimeError`` (not bare OSError/JSONDecodeError) so callers
    can distinguish "fixture broken" from "test logic broken".
    """
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RuntimeError(f"file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"invalid JSON in {path}: {exc}") from exc
