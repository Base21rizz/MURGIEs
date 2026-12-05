"""Shared pytest configuration for the CHA-BAGAN OPS AI test suite.

Three responsibilities, all import-path and environment hygiene (organizer-
owned files - ``tests/run_all.py``, ``tests/check_cases.py``,
``tests/acceptance/`` - are never touched from here):

1. **Import paths.** The repository root goes to the FRONT of ``sys.path``
   so post-merge imports such as ``import core`` or ``import api.main``
   resolve regardless of where pytest was launched from. ``backend/`` is
   APPENDED (never inserted at the front): Person 3's ``api/main.py``
   imports ``adapters`` and ``worker`` as top-level packages, and they
   live under ``backend/``. Inserting ``backend/`` at position 0 would
   shadow the repo-root ``api/`` package with ``backend/api/main.py``
   (the older 5-endpoint app without the ``/incidents`` routes) and the
   §12 tests would silently re-skip via route-missing instead of
   import-missing - the exact trap this layout avoids.

2. **Hermetic LLM environment.** ``backend/adapters/llm_summarizer.py``
   loads the repository-root ``.env`` at import time (``os.environ
   .setdefault`` for the provider keys). Blank values are assigned to all
   three provider keys at conftest import time - BEFORE any test imports
   the app - so ``_load_dotenv()`` short-circuits, ``_provider_config()``
   sees empty keys and the deterministic offline summariser runs. This
   beats both the process environment and ``.env``: scenario runs in the
   test session can never make network LLM calls.

3. **Per-session isolated platform DB.** ``api/main.py`` resolves the
   SQLite path on every request (``CHABAGAN_DB_PATH`` first). The
   session-scoped autouse fixture below points that variable at a FRESH
   temp file and removes it plus its ``-wal``/``-shm`` sidecars on
   teardown, so idempotency-replay and incident-state assertions never
   collide with a stale database.

Also exposes the tiny helpers (``REPO_ROOT``, ``load_json``) shared by
the Person 2 test modules.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_ROOT = REPO_ROOT / "backend"

# Make the repo root importable for post-merge teammate modules
# (core, api.main, ...) without requiring an installed package.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# backend/ must ALSO be importable (adapters/worker are top-level packages
# for api.main). APPEND only - see the module docstring for why inserting
# at the front would shadow the repo-root api/ package.
if str(BACKEND_ROOT) not in sys.path:
    sys.path.append(str(BACKEND_ROOT))

# Hermetic provider keys: assigned (not setdefault) BEFORE any test imports
# the app, so neither the process environment nor the repo-root .env can
# arm a live LLM call inside the test session.
for _llm_key in ("GEMINI_API_KEY", "GROQ_API_KEY", "LLM_API_KEY"):
    os.environ[_llm_key] = ""


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Absolute path to the repository root (C:\\MURGIEs on the team box)."""
    return REPO_ROOT


@pytest.fixture(scope="session", autouse=True)
def isolated_platform_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Bind the platform's DB resolution to a fresh temp file for the run.

    The app auto-seeds demo incidents the first time ``GET /incidents``
    sees an empty table, so no external seeding step is required - but a
    STALE database would break the §12 idempotency contract (a key left
    over from an earlier run replays 200 instead of being decided fresh).
    A brand-new file per session keeps every test reproducible; the file
    and its WAL sidecars are deleted on teardown.
    """
    db_path = tmp_path_factory.mktemp("chabagan_platform_db") / "platform.db"
    saved = os.environ.get("CHABAGAN_DB_PATH")
    os.environ["CHABAGAN_DB_PATH"] = str(db_path)
    try:
        yield db_path
    finally:
        if saved is None:
            os.environ.pop("CHABAGAN_DB_PATH", None)
        else:
            os.environ["CHABAGAN_DB_PATH"] = saved
        for suffix in ("", "-wal", "-shm"):
            Path(f"{db_path}{suffix}").unlink(missing_ok=True)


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
