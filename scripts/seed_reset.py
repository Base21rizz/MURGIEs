#!/usr/bin/env python3
"""Single-command reproducible DB reset & seed for CHA-BAGAN OPS AI.

    python scripts/seed_reset.py                 # default DB, shipped fixtures
    python scripts/seed_reset.py --db PATH        # custom DB location
    python scripts/seed_reset.py --regenerate    # rerun tools/make_fixtures.py first
    python scripts/seed_reset.py --quiet

Purpose (§14D hygiene & reproducibility): the team database is an
UNTRACKED artifact - this script deletes it (plus its -wal/-shm sidecars),
recreates it with the SQLite-WAL conventions the platform mandates
(``PRAGMA journal_mode=WAL`` and ``busy_timeout=5000`` for the Event
Store / Transactional Outbox / Idempotency tables) and loads the SHIPPED
fixtures read-only into a small, auditable REGISTRY (one row per scenario:
fixture path, reading, window, row counts, load timestamp). It never
modifies ``fixtures/`` and never commits DB files (``.gitignore`` already
covers ``*.db``/``*.sqlite*``/``.env``); the database itself lives
OUTSIDE the repo (AGENTS.md §14D).

What it is NOT: a prerequisite for pytest or for the platform API/worker.
The platform services manage their OWN event-store schema - ``api/main.py``
creates its tables on first use and auto-seeds demo incidents the first
time ``GET /incidents`` sees an empty table, and the pytest session points
``CHABAGAN_DB_PATH`` at its own fresh temp database (see
``tests/conftest.py``). This script exists so a human can reset the
shared demo database to a known, reproducible fixture state in one
command (§14D), not to feed the app.

Location: ``--db PATH`` overrides everything; otherwise the
``CHABAGAN_DB_PATH`` environment variable wins; otherwise the default is
``<system temp dir>/chabagan_ops.db`` (the same convention as the
adapters, so no ``*.db*`` file is ever left inside the repo). Works from
any working directory.

``--regenerate`` caveat: it re-runs ``tools/make_fixtures.py`` with the
default seed (20261203) BEFORE loading, which deterministically rewrites
``fixtures/`` - CI diffs byte-identity, so hand-edits to fixtures are
always caught. If the tool is missing locally, a warning is printed and
the shipped fixtures are used unchanged.

``events`` table (§9): records the 13 required history event types -
incident_detected, indicator_computed, cause_attributed, cause_declined,
severity_changed, plan_proposed, approval_requested, action_executed,
action_replayed, action_refused, recovery_verified, incident_resolved,
incident_escalated - with timestamp (stored UTC, displayed BST UTC+6),
actor/role, entity_id and note/before-after values.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"
MAKE_FIXTURES = ROOT / "tools" / "make_fixtures.py"
DEFAULT_SEED = "20261203"
ADVANCED_POINTS_FALLBACK = 4320  # 72h of one-minute counters (R8)

SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS seeded_scenarios (
        id            TEXT PRIMARY KEY,
        title         TEXT NOT NULL,
        fixture_path  TEXT NOT NULL,
        reading       TEXT NOT NULL,
        window_start  TEXT,
        window_end    TEXT,
        row_count     INTEGER,
        loaded_at_utc TEXT NOT NULL
    )
    """,
    # §9 history events: stored UTC, displayed BST (UTC+6).
    """
    CREATE TABLE IF NOT EXISTS events (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        incident_id    TEXT NOT NULL,
        event_type     TEXT NOT NULL,
        timestamp_utc  TEXT NOT NULL,
        actor          TEXT,
        role           TEXT,
        entity_id      TEXT,
        note           TEXT,
        before_value   TEXT,
        after_value    TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_events_incident ON events (incident_id)",
    "CREATE INDEX IF NOT EXISTS idx_events_type ON events (event_type)",
    """
    CREATE TABLE IF NOT EXISTS idempotency_keys (
        key            TEXT PRIMARY KEY,
        incident_id    TEXT,
        action         TEXT,
        result_json    TEXT,
        created_at_utc TEXT NOT NULL
    )
    """,
    # Transactional outbox: worker polls unprocessed rows.
    """
    CREATE TABLE IF NOT EXISTS outbox (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        incident_id     TEXT,
        event_type      TEXT,
        payload_json    TEXT NOT NULL,
        created_at_utc  TEXT NOT NULL,
        processed_at_utc TEXT,
        attempts        INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_outbox_processed ON outbox (processed_at_utc)",
)


def _log(message: str, quiet: bool) -> None:
    if not quiet:
        print(message)


def default_db_path() -> Path:
    """$CHABAGAN_DB_PATH if set, else <system temp dir>/chabagan_ops.db.

    Matches the adapters' resolution order (AGENTS.md §14D): the database is
    an untracked artifact and must never live inside the repo.
    """
    env_value = os.environ.get("CHABAGAN_DB_PATH")
    if env_value:
        return Path(env_value).expanduser()
    return Path(tempfile.gettempdir()) / "chabagan_ops.db"


def reset_database(db_path: Path, quiet: bool) -> sqlite3.Connection:
    """Delete DB + WAL sidecars, recreate with WAL + busy_timeout pragmas."""
    for suffix in ("", "-wal", "-shm"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            sidecar.unlink()
            _log(f"deleted {sidecar}", quiet)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(db_path))
    mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()[0]
    if str(mode).lower() != "wal":
        connection.close()
        raise RuntimeError(f"journal_mode=WAL not accepted (got {mode!r})")
    connection.execute("PRAGMA busy_timeout=5000")
    return connection


def _load_json(path: Path, *, optional: bool) -> dict | None:
    """Parse a JSON file; a missing OPTIONAL index warns and returns None."""
    if not path.is_file():
        if optional:
            print(
                f"WARNING: optional index missing: {path} (continuing)",
                file=sys.stderr,
            )
            return None
        raise RuntimeError(f"required file not found: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _part1_registration(
    entry: dict, fixture_path: Path, reading: str, scenario_id: str
) -> dict:
    """One Part I / corrected scenario row (row_count = request rows)."""
    fixture = _load_json(fixture_path, optional=False) or {}
    window = fixture.get("window", {})
    return {
        "id": scenario_id,
        "title": fixture.get("title", entry.get("title", scenario_id)),
        "fixture_path": fixture_path.relative_to(ROOT).as_posix(),
        "reading": reading,
        "window_start": window.get("start"),
        "window_end": window.get("end"),
        "row_count": len(fixture.get("request_observations", {}).get("rows", [])),
    }


def _advanced_registration(entry: dict, fixture_path: Path) -> dict:
    """One Part II scenario row (row_count = counter points, 4320)."""
    fixture = _load_json(fixture_path, optional=False) or {}
    window = fixture.get("window", {})
    counters = fixture.get("counters") or []
    if counters and isinstance(counters[0].get("values"), list):
        row_count = len(counters[0]["values"])
    else:
        row_count = window.get("points", ADVANCED_POINTS_FALLBACK)
    return {
        "id": entry.get("id", fixture_path.stem.replace("scenario-", "")),
        "title": fixture.get("title", entry.get("title", "")),
        "fixture_path": fixture_path.relative_to(ROOT).as_posix(),
        "reading": "advanced",
        "window_start": window.get("start"),
        "window_end": window.get("end"),
        "row_count": row_count,
    }


def _agentic_registration(fixture_path: Path) -> dict:
    """Scenario R: the agentic fault set (never in advanced/index.json)."""
    fixture = _load_json(fixture_path, optional=False) or {}
    return {
        "id": "R",
        "title": "Agentic LLM fault injection",
        "fixture_path": fixture_path.relative_to(ROOT).as_posix(),
        "reading": "agentic",
        "window_start": None,
        "window_end": None,
        "row_count": len(fixture.get("outputs", [])),
    }


def collect_registrations() -> list[dict]:
    """Every scenario to register, discovered from the shipped indexes."""
    if not FIXTURES.is_dir():
        raise RuntimeError(f"fixtures directory not found: {FIXTURES}")

    registrations: list[dict] = []

    part1 = _load_json(FIXTURES / "index.json", optional=True)
    if part1:
        for entry in part1.get("scenarios", []):
            registrations.append(
                _part1_registration(
                    entry, FIXTURES / entry["file"], "part1", entry["id"]
                )
            )

    corrected = _load_json(FIXTURES / "corrected" / "index.json", optional=True)
    if corrected:
        for entry in corrected.get("scenarios", []):
            registrations.append(
                _part1_registration(
                    entry,
                    FIXTURES / "corrected" / entry["file"],
                    "corrected",
                    f"{entry['id']}-corrected",
                )
            )

    advanced = _load_json(FIXTURES / "advanced" / "index.json", optional=True)
    if advanced:
        for entry in advanced.get("scenarios", []):
            registrations.append(
                _advanced_registration(entry, FIXTURES / "advanced" / entry["file"])
            )

    # Scenario R is not indexed anywhere: discover it by glob.
    agentic_dir = FIXTURES / "agentic"
    if agentic_dir.is_dir():
        for path in sorted(agentic_dir.glob("*.json")):
            registrations.append(_agentic_registration(path))
    return registrations


def load_registrations(
    connection: sqlite3.Connection, registrations: list[dict]
) -> None:
    """Insert every registration in ONE transaction (all-or-nothing)."""
    loaded_at = datetime.now(timezone.utc).isoformat()
    connection.execute("BEGIN")
    for statement in SCHEMA_STATEMENTS:
        connection.execute(statement)
    for reg in registrations:
        connection.execute(
            """
            INSERT INTO seeded_scenarios
                (id, title, fixture_path, reading,
                 window_start, window_end, row_count, loaded_at_utc)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                reg["id"],
                reg["title"],
                reg["fixture_path"],
                reg["reading"],
                reg["window_start"],
                reg["window_end"],
                reg["row_count"],
                loaded_at,
            ),
        )
    connection.commit()


def regenerate_fixtures(quiet: bool) -> None:
    """--regenerate: rerun tools/make_fixtures.py (default seed) first."""
    if not MAKE_FIXTURES.is_file():
        print(
            "WARNING: tools/make_fixtures.py not found locally; "
            "loading shipped fixtures as-is",
            file=sys.stderr,
        )
        return
    proc = subprocess.run(
        [sys.executable, str(MAKE_FIXTURES), "--seed", DEFAULT_SEED],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"tools/make_fixtures.py exited {proc.returncode}: {proc.stderr[-400:]}"
        )
    _log(f"regenerated fixtures/ with default seed {DEFAULT_SEED}", quiet)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; returns the process exit code."""
    parser = argparse.ArgumentParser(
        description="Reset the untracked CHA-BAGAN OPS AI SQLite DB "
        "(WAL, busy_timeout=5000) and seed it from shipped fixtures."
    )
    parser.add_argument(
        "--db",
        default=None,
        help="DB path (default: $CHABAGAN_DB_PATH or <tempdir>/chabagan_ops.db)",
    )
    parser.add_argument(
        "--regenerate",
        action="store_true",
        help="rerun tools/make_fixtures.py with the default seed before loading",
    )
    parser.add_argument("--quiet", action="store_true", help="suppress summary")
    args = parser.parse_args(argv)

    db_path = Path(args.db).expanduser() if args.db else default_db_path()

    try:
        if args.regenerate:
            regenerate_fixtures(args.quiet)
        registrations = collect_registrations()
        connection = reset_database(db_path, args.quiet)
        try:
            load_registrations(connection, registrations)
        finally:
            connection.close()
    except (RuntimeError, OSError, json.JSONDecodeError, sqlite3.Error) as exc:
        print(f"ERROR: seed reset failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    _log(f"seeded {len(registrations)} scenarios into {db_path}", args.quiet)
    per_reading: dict[str, int] = {}
    for reg in registrations:
        per_reading[reg["reading"]] = per_reading.get(reg["reading"], 0) + 1
    for reading in sorted(per_reading):
        _log(f"  {reading}: {per_reading[reading]}", args.quiet)
    _log("pragmas confirmed: journal_mode=wal, busy_timeout=5000", args.quiet)
    return 0


if __name__ == "__main__":
    sys.exit(main())
