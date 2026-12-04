"""SQLite-backed audit/history store for incident-analysis runs and rollbacks.

Design
------
* **Stdlib only** -- this module uses :mod:`sqlite3` and nothing third-party.
* **Fresh connection per public operation** -- every method opens its own connection
  through :meth:`SqliteStore._connect`, applies ``PRAGMA journal_mode=WAL`` and
  ``PRAGMA busy_timeout=5000``, and closes it again.  That is safe across FastAPI's
  threadpool (one connection per call, never shared between threads) and means nothing
  depends on startup ordering: every public method auto-creates the schema first.
* **Explicit transactions** -- write operations run inside ``BEGIN IMMEDIATE`` ...
  ``COMMIT`` so a run and its rollback row are stored atomically and concurrent
  writers queue on the busy timeout instead of failing.
* **Timestamps** are stored as UTC ISO-8601 strings with a fixed width
  (``YYYY-MM-DDTHH:MM:SS.ffffff+00:00``), so lexicographic order equals chronological
  order and ``ORDER BY created_at_utc`` is correct without parsing.

Database path resolution (``resolve_db_path``)
---------------------------------------------
The documented default is ``/tmp/chabagan_ops.db`` so that no binary database file ever
pollutes the Git repository.  Because ``/tmp`` does not exist on every Windows machine
the path is resolved with the following precedence:

1. ``CHABAGAN_DB_PATH`` when set and non-empty.
2. ``DATABASE_URL`` when it starts with ``sqlite:///``.  The prefix is stripped:
   ``sqlite:///./data/platform.db`` becomes ``./data/platform.db`` and absolute paths
   are kept.  URLs for other engines are ignored (we fall through to the next step).
3. ``/tmp/chabagan_ops.db`` when the directory ``/tmp`` exists (made absolute, so on
   Windows ``\\tmp`` on the current drive is used).
4. Otherwise ``<tempfile.gettempdir()>/chabagan_ops.db``.

Parent directories are always created.  Pass ``":memory:"`` as ``db_path`` for a
private in-memory database (used by quick smoke tests); it is kept open for the
lifetime of the store because an in-memory database dies with its connection.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_DB_NAME = "chabagan_ops.db"
"""File name used by the documented default location ``/tmp/chabagan_ops.db``."""

REPEAT_WINDOW_DEFAULT = timedelta(hours=24)
"""Design choice: how far back the "this field was rolled back recently" check looks."""

ALLOWED_OUTCOMES: frozenset[str] = frozenset(
    {"proposed", "executed", "refused", "failed"}
)
"""Legal values for ``rollbacks.outcome``; anything else raises :class:`ValueError`."""

DEFAULT_ROLLBACK_OUTCOMES: tuple[str, ...] = ("executed", "failed")
"""Outcomes that count as "a rollback really happened" (proposals/refusals do not)."""

_MEMORY_DB_PATH = ":memory:"
"""``db_path`` value that selects the private in-memory database mode."""

_DEFAULT_DB_PATH = "/tmp/chabagan_ops.db"
_SQLITE_URL_PREFIX = "sqlite:///"
_BUSY_TIMEOUT_MS = 5000
_JOURNAL_MODE = "WAL"

# ----------------------------------------------------------------------------------------------
# Schema (idempotent; executed before every public operation)
# ----------------------------------------------------------------------------------------------
_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS runs (
        run_id INTEGER PRIMARY KEY AUTOINCREMENT,
        scenario_id TEXT NOT NULL,
        status TEXT NOT NULL,
        real_customer_sli REAL,
        slo_breached INTEGER NOT NULL,
        root_cause TEXT,
        safety_reason TEXT,
        ai_summary TEXT,
        service TEXT,
        field TEXT,
        details_json TEXT,
        created_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS rollbacks (
        rollback_id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id INTEGER,
        service TEXT NOT NULL,
        field TEXT NOT NULL,
        object_kind TEXT,
        object_name TEXT,
        action TEXT NOT NULL DEFAULT 'roll_back',
        from_value TEXT,
        to_value TEXT,
        actor TEXT,
        outcome TEXT NOT NULL DEFAULT 'executed',
        note TEXT,
        executed_at_utc TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_runs_created ON runs (created_at_utc DESC)",
    (
        "CREATE INDEX IF NOT EXISTS idx_rollbacks_lookup"
        " ON rollbacks (service, field, executed_at_utc)"
    ),
    # ------------------------------------------------------------------ incident plane
    # (§9/§12): incidents, their §9 history events, executed/proposed actions
    # with a UNIQUE idempotency key, response snapshots for replay, and the
    # platform key/value state (autonomy level / kill switch).  The
    # ``idempotency_keys`` definition is byte-identical to the one shipped in
    # scripts/seed_reset.py so either creator yields the same table.
    """
    CREATE TABLE IF NOT EXISTS incidents (
        id             TEXT PRIMARY KEY,
        scenario_id    TEXT NOT NULL,
        status         TEXT NOT NULL,
        autonomy_level TEXT NOT NULL DEFAULT 'L1',
        actor          TEXT,
        note           TEXT,
        verification   TEXT,
        created_at_utc TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS incident_events (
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
    """
    CREATE TABLE IF NOT EXISTS actions (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        incident_id     TEXT NOT NULL,
        action          TEXT NOT NULL,
        target          TEXT,
        actor           TEXT,
        idempotency_key TEXT NOT NULL UNIQUE,
        autonomy_level  TEXT,
        status          TEXT NOT NULL,
        note            TEXT,
        created_at_utc  TEXT NOT NULL
    )
    """,
    # Exactly the shape scripts/seed_reset.py creates (see its SCHEMA_STATEMENTS).
    """
    CREATE TABLE IF NOT EXISTS idempotency_keys (
        key            TEXT PRIMARY KEY,
        incident_id    TEXT,
        action         TEXT,
        result_json    TEXT,
        created_at_utc TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS platform_state (
        key            TEXT PRIMARY KEY,
        value_json      TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_incident_events ON incident_events (incident_id)",
    "CREATE INDEX IF NOT EXISTS idx_incidents_created ON incidents (created_at_utc DESC)",
)

INCIDENT_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "incident_detected",
        "indicator_computed",
        "cause_attributed",
        "cause_declined",
        "severity_changed",
        "plan_proposed",
        "approval_requested",
        "action_executed",
        "action_replayed",
        "action_refused",
        "recovery_verified",
        "incident_resolved",
        "incident_escalated",
    }
)
"""The 13 §9 history event types (stored UTC, displayed BST UTC+6)."""

_RUN_COLUMNS: tuple[str, ...] = (
    "scenario_id",
    "status",
    "real_customer_sli",
    "slo_breached",
    "root_cause",
    "safety_reason",
    "ai_summary",
    "service",
    "field",
    "details_json",
    "created_at_utc",
)
_ROLLBACK_COLUMNS: tuple[str, ...] = (
    "run_id",
    "service",
    "field",
    "object_kind",
    "object_name",
    "action",
    "from_value",
    "to_value",
    "actor",
    "outcome",
    "note",
    "executed_at_utc",
)


def _insert_sql(table: str, columns: Sequence[str]) -> str:
    """Build a parameterised ``INSERT`` with double-quoted identifiers.

    Quoting keeps column names such as ``action`` safe regardless of SQLite's keyword
    fallback rules, and the ``?`` placeholders mean no value is ever interpolated into
    SQL text.
    """
    quoted = ", ".join(f'"{column}"' for column in columns)
    marks = ", ".join("?" for _ in columns)
    return f'INSERT INTO "{table}" ({quoted}) VALUES ({marks})'


_INSERT_RUN_SQL = _insert_sql("runs", _RUN_COLUMNS)
_INSERT_ROLLBACK_SQL = _insert_sql("rollbacks", _ROLLBACK_COLUMNS)
_SELECT_ROLLBACK_SQL = (
    "SELECT "
    + ", ".join(f'"{c}"' for c in ("rollback_id", *_ROLLBACK_COLUMNS))
    + " FROM rollbacks"
)


# ----------------------------------------------------------------------------------------------
# Small value helpers
# ----------------------------------------------------------------------------------------------
def _utc_now() -> datetime:
    """Current time as an aware UTC :class:`datetime`."""
    return datetime.now(timezone.utc)


def _to_utc_iso(value: datetime | str) -> str:
    """Normalise a datetime (or ISO-8601 string) to a fixed-width UTC ISO-8601 string.

    Naive datetimes are assumed to be UTC.  ``timespec="microseconds"`` keeps every
    timestamp the same width, which makes string comparison in SQLite chronological.
    """
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _as_text(value: Any) -> str | None:
    """Coerce ``value`` to ``str | None`` (enums become their value, ``None`` stays ``None``)."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return str(getattr(value, "value", value))


def _first_text(*values: Any) -> str | None:
    """Return the first value that is a non-empty string after stripping, else ``None``."""
    for value in values:
        text = _as_text(value)
        if text is not None and text.strip():
            return text
    return None


def _as_float(value: Any) -> float | None:
    """Coerce ``value`` to ``float``; anything missing or unparseable becomes ``None``."""
    if value is None or isinstance(value, bool):
        return None if value is None else float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_mapping(value: Any) -> Mapping[str, Any]:
    """Return ``value`` when it is a mapping, otherwise an empty mapping."""
    return value if isinstance(value, Mapping) else {}


def _dumps_json(value: Any) -> str | None:
    """Serialise ``value`` compactly; ``None`` becomes SQL ``NULL``.

    ``default=str`` lets the backend put datetimes, paths or enums in ``details``
    without the store raising; a genuinely unserialisable object degrades to a marker
    instead of failing the whole run save.
    """
    if value is None:
        return None
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):  # e.g. circular reference
        return json.dumps({"_unserialisable": type(value).__name__})


def _decode_root_cause(raw: str | None) -> Any:
    """Restore a structured ``root_cause`` (dict) from its stored JSON text.

    The worker persists engine dict causes as JSON so no field is lost.  On
    decode, ``json.loads`` results that are dicts are restored losslessly;
    anything else (legacy descriptive strings, unparsable text, NULL) keeps
    the previous behaviour verbatim.
    """
    if raw is None or not isinstance(raw, str):
        return raw
    try:
        decoded = json.loads(raw)
    except ValueError:
        return raw
    return decoded if isinstance(decoded, dict) else raw


def _encode_root_cause(value: Any) -> str | None:
    """Persist ``root_cause`` losslessly: dicts as JSON text, strings as-is."""
    if isinstance(value, Mapping):
        return _dumps_json(dict(value))
    return _as_text(value)


def _loads_details(raw: str | None) -> dict[str, Any]:
    """Decode ``details_json`` back into a dict (never raises; empty when nothing stored)."""
    if not raw:
        return {}
    try:
        decoded = json.loads(raw)
    except ValueError:
        return {"_unparsed": raw}
    if isinstance(decoded, dict):
        return decoded
    if decoded is None:
        return {}
    return {"_value": decoded}


def _require_key(name: str, value: Any) -> str:
    """Validate a required lookup key such as ``service``/``field``: non-empty after stripping."""
    text = _first_text(value)
    if text is None:
        raise ValueError(f"{name} must be a non-empty string")
    return text


def _require_outcome(outcome: Any) -> str:
    """Validate ``outcome`` against :data:`ALLOWED_OUTCOMES` (case-insensitive, trimmed)."""
    text = _as_text(outcome)
    if text is None:
        raise ValueError(
            f"outcome must be one of {sorted(ALLOWED_OUTCOMES)}; got {outcome!r}"
        )
    normalised = text.strip().lower()
    if normalised not in ALLOWED_OUTCOMES:
        raise ValueError(
            f"outcome must be one of {sorted(ALLOWED_OUTCOMES)}; got {outcome!r}"
        )
    return normalised


def _ensure_parent_dir(path: Path) -> None:
    """Create the parent directory of ``path`` when it does not exist yet."""
    path.parent.mkdir(parents=True, exist_ok=True)


def _path_from_sqlite_url(url: str) -> Path | None:
    """Turn ``sqlite:///./data/platform.db`` into ``Path("./data/platform.db")``.

    Query strings and fragments (``?check_same_thread=false``) are dropped.  Returns
    ``None`` when nothing usable follows the prefix (``sqlite:///`` alone).
    """
    rest = url[len(_SQLITE_URL_PREFIX) :]
    for separator in ("?", "#"):
        rest = rest.split(separator, 1)[0]
    if not rest.strip():
        return None
    return Path(rest.strip())


def resolve_db_path() -> Path:
    """Return the database file to use, following the documented precedence.

    ``(1)`` ``CHABAGAN_DB_PATH`` if set/non-empty, ``(2)`` ``DATABASE_URL`` when it
    starts with ``sqlite:///``, ``(3)`` ``/tmp/chabagan_ops.db`` when ``/tmp`` exists,
    ``(4)`` otherwise ``<tempdir>/chabagan_ops.db``.  Parent directories are created.
    The returned path always lives outside the Git repository unless the operator
    explicitly configures otherwise.
    """
    override = os.environ.get("CHABAGAN_DB_PATH", "").strip()
    if override:
        path = Path(override)
        _ensure_parent_dir(path)
        return path

    url = os.environ.get("DATABASE_URL", "").strip()
    if url.lower().startswith(_SQLITE_URL_PREFIX):
        path = _path_from_sqlite_url(url)
        if path is not None:
            _ensure_parent_dir(path)
            return path

    if Path(_DEFAULT_DB_PATH).is_dir():
        # ``Path("/tmp/...")`` has no drive on Windows; ``abspath`` pins it to the current
        # drive so the result is absolute (and therefore stable) on every platform.
        return Path(os.path.abspath(_DEFAULT_DB_PATH))

    return Path(tempfile.gettempdir()) / DEFAULT_DB_NAME


def _new_connection(path: Path) -> sqlite3.Connection:
    """Open a connection in Python-level autocommit mode with the required PRAGMAs.

    Autocommit mode means the :mod:`sqlite3` module never issues implicit ``BEGIN``s;
    transactions are opened explicitly with ``BEGIN IMMEDIATE`` where needed.  Python
    3.12+ uses the ``autocommit`` parameter, older versions the equivalent
    ``isolation_level=None``.
    """
    try:
        conn = sqlite3.connect(path, timeout=_BUSY_TIMEOUT_MS / 1000, autocommit=True)
    except TypeError:  # Python <= 3.11: no ``autocommit`` parameter
        conn = sqlite3.connect(
            path, timeout=_BUSY_TIMEOUT_MS / 1000, isolation_level=None
        )
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA journal_mode={_JOURNAL_MODE}")
    conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
    return conn


class SqliteStore:
    """Persistence for incident-analysis runs and rollback records.

    The store is cheap to construct and may be shared between threads: each public
    operation opens (and closes) its own connection, so no connection object ever
    crosses a thread boundary.

    Args:
        db_path: Database file.  ``None`` resolves the path from the environment (see
            :func:`resolve_db_path`).  A ``sqlite:///`` URL string is also accepted and
            parsed the same way.  ``":memory:"`` selects a private in-memory database.
        repeat_window: Default look-back for "rolled back recently" queries
            (:data:`REPEAT_WINDOW_DEFAULT` is 24 hours by design).
    """

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        repeat_window: timedelta = REPEAT_WINDOW_DEFAULT,
    ) -> None:
        if repeat_window < timedelta(0):
            raise ValueError("repeat_window must not be negative")
        self._repeat_window = repeat_window
        self._memory_conn: sqlite3.Connection | None = None
        self._memory_lock = threading.RLock()

        if isinstance(db_path, str) and db_path.strip().lower().startswith(
            _SQLITE_URL_PREFIX
        ):
            path = _path_from_sqlite_url(db_path.strip())
            self._db_path = path if path is not None else resolve_db_path()
        elif db_path is None or (isinstance(db_path, str) and not db_path.strip()):
            self._db_path = resolve_db_path()
        else:
            self._db_path = Path(db_path)

        if not self.is_memory:
            _ensure_parent_dir(self._db_path)

    # ------------------------------------------------------------------ properties / basics
    @property
    def db_path(self) -> Path:
        """Filesystem path of the SQLite database (``:memory:`` in in-memory mode)."""
        return self._db_path

    @property
    def repeat_window(self) -> timedelta:
        """Default look-back used by :meth:`recent_rollbacks` / :meth:`was_rolled_back_recently`."""
        return self._repeat_window

    @property
    def is_memory(self) -> bool:
        """Whether this store backs onto a private in-memory database."""
        return str(self._db_path) == _MEMORY_DB_PATH

    def __repr__(self) -> str:
        return f"SqliteStore(db_path={str(self._db_path)!r}, repeat_window={self._repeat_window!r})"

    # ------------------------------------------------------------------ connection handling
    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Yield a configured connection for one operation and close it afterwards.

        In-memory databases are the one exception: the single connection is kept for
        the lifetime of the store (a ``:memory:`` database vanishes when its connection
        closes) and guarded by a lock so operations stay serialised.
        """
        if self.is_memory:
            with self._memory_lock:
                if self._memory_conn is None:
                    self._memory_conn = _new_connection(self._db_path)
                yield self._memory_conn
            return
        _ensure_parent_dir(self._db_path)
        conn = _new_connection(self._db_path)
        try:
            yield conn
        finally:
            conn.close()

    @staticmethod
    def _ensure_schema(conn: sqlite3.Connection) -> None:
        """Create tables and indexes when they do not exist yet (idempotent)."""
        for statement in _SCHEMA_STATEMENTS:
            conn.execute(statement)

    @contextmanager
    def _write_transaction(self) -> Iterator[sqlite3.Connection]:
        """Yield a connection inside ``BEGIN IMMEDIATE`` ... ``COMMIT`` with schema present.

        ``BEGIN IMMEDIATE`` takes the write lock up front so concurrent writers wait on
        the busy timeout instead of failing with ``database is locked`` mid-transaction.
        Any exception rolls everything back.
        """
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._ensure_schema(conn)
                yield conn
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass  # connection is unusable; the original error is more useful
                raise
            conn.execute("COMMIT")

    # ------------------------------------------------------------------ lifecycle
    def initialize(self) -> None:
        """Create tables and indexes if missing.  Safe to call repeatedly."""
        with self._write_transaction():
            pass

    def close(self) -> None:
        """Release resources.

        A no-op for file-backed stores because connections live only for the duration
        of a single operation; kept for API symmetry (and usable as a context manager
        exit).  An in-memory database is closed, which discards it.
        """
        if self._memory_conn is not None:
            with self._memory_lock:
                self._memory_conn.close()
                self._memory_conn = None

    def __enter__(self) -> SqliteStore:
        self.initialize()
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    # ------------------------------------------------------------------ runs
    def save_run(
        self,
        result: Mapping[str, Any],
        *,
        service: str | None = None,
        field: str | None = None,
        rollback: Mapping[str, Any] | None = None,
    ) -> int:
        """Persist one analysis result and return its ``run_id``.

        Args:
            result: The 7-field decision (``scenario_id``, ``status``, ``real_customer_sli``,
                ``slo_breached``, ``root_cause``, ``safety_reason``, ``ai_summary``) plus an
                optional ``details`` mapping, which is stored as JSON.  ``slo_breached`` is
                stored as 0/1; ``real_customer_sli`` may be ``None``.
            service: Service/object the cause points at; falls back to ``details.service``.
            field: Configuration field the cause points at; falls back to ``details.field``.
            rollback: Optional rollback record (keys as in :meth:`record_rollback`) stored in
                the same transaction with ``run_id`` set to the new run.  Its ``service`` and
                ``field`` default to the values resolved above when omitted.

        Returns:
            The new ``run_id``.

        Raises:
            ValueError: If ``scenario_id``/``status`` are missing, or ``rollback`` is invalid.
        """
        if not isinstance(result, Mapping):
            raise TypeError("result must be a mapping")
        details = _as_mapping(result.get("details"))

        scenario_id = _first_text(result.get("scenario_id"))
        status = _first_text(result.get("status"))
        if scenario_id is None or status is None:
            raise ValueError("result must include non-empty 'scenario_id' and 'status'")

        service_value = _first_text(service, details.get("service"))
        field_value = _first_text(field, details.get("field"))
        run_values = (
            scenario_id,
            status,
            _as_float(result.get("real_customer_sli")),
            int(bool(result.get("slo_breached"))),
            _encode_root_cause(result.get("root_cause")),
            _as_text(result.get("safety_reason")),
            _as_text(result.get("ai_summary")),
            service_value,
            field_value,
            _dumps_json(result.get("details")),
            _to_utc_iso(_utc_now()),
        )

        with self._write_transaction() as conn:
            run_id = int(conn.execute(_INSERT_RUN_SQL, run_values).lastrowid)
            if rollback is not None:
                row = _rollback_row(
                    rollback,
                    default_service=service_value,
                    default_field=field_value,
                    run_id=run_id,
                )
                conn.execute(_INSERT_ROLLBACK_SQL, row)
        return run_id

    def get_run(self, run_id: int) -> dict[str, Any] | None:
        """Return one decoded run (``slo_breached`` as ``bool``, ``details`` as a dict) or ``None``."""
        with self._connect() as conn:
            self._ensure_schema(conn)
            row = conn.execute(
                "SELECT * FROM runs WHERE run_id = ?", (int(run_id),)
            ).fetchone()
        return None if row is None else _decode_run(row)

    def list_runs(
        self, limit: int = 50, *, scenario_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Return decoded runs, newest first.

        Args:
            limit: Maximum number of rows (``None`` means no limit; negative raises).
            scenario_id: When given, only runs whose ``scenario_id`` equals it exactly.
        """
        sql = "SELECT * FROM runs"
        params: list[Any] = []
        if scenario_id is not None:
            sql += " WHERE scenario_id = ?"
            params.append(scenario_id)
        sql += " ORDER BY created_at_utc DESC, run_id DESC"
        if limit is not None:
            if limit < 0:
                raise ValueError("limit must not be negative")
            sql += " LIMIT ?"
            params.append(int(limit))
        with self._connect() as conn:
            self._ensure_schema(conn)
            rows = conn.execute(sql, params).fetchall()
        return [_decode_run(row) for row in rows]

    def count_runs(self) -> int:
        """Return the number of stored runs."""
        with self._connect() as conn:
            self._ensure_schema(conn)
            row = conn.execute("SELECT COUNT(*) FROM runs").fetchone()
        return int(row[0])

    # ------------------------------------------------------------------ rollbacks
    def record_rollback(
        self,
        *,
        service: str,
        field: str,
        object_kind: str = "",
        object_name: str = "",
        action: str = "roll_back",
        from_value: str = "",
        to_value: str = "",
        actor: str = "platform",
        outcome: str = "executed",
        note: str = "",
        run_id: int | None = None,
        executed_at_utc: datetime | None = None,
    ) -> int:
        """Record one rollback action and return its ``rollback_id``.

        Raises:
            ValueError: If ``service``/``field`` are empty or ``outcome`` is not one of
                ``proposed | executed | refused | failed``.
        """
        row = _rollback_row(
            {
                "service": service,
                "field": field,
                "object_kind": object_kind,
                "object_name": object_name,
                "action": action,
                "from_value": from_value,
                "to_value": to_value,
                "actor": actor,
                "outcome": outcome,
                "note": note,
                "executed_at_utc": executed_at_utc,
            },
            default_service=None,
            default_field=None,
            run_id=run_id,
        )
        with self._write_transaction() as conn:
            return int(conn.execute(_INSERT_ROLLBACK_SQL, row).lastrowid)

    def recent_rollbacks(
        self,
        service: str,
        field: str,
        *,
        within: timedelta | None = None,
        outcomes: tuple[str, ...] = DEFAULT_ROLLBACK_OUTCOMES,
    ) -> list[dict[str, Any]]:
        """Return rollback rows for this exact (``service``, ``field``), newest first.

        Matching is exact and case-sensitive on both keys.  Only rows with
        ``executed_at_utc >= now - within`` are returned; ``within`` defaults to the
        store's ``repeat_window`` (24 hours).  Pass ``outcomes=None`` for every
        outcome, or an empty tuple for none.

        Raises:
            ValueError: If ``service``/``field`` are empty, ``within`` is negative, or an
                outcome is unknown.
        """
        service_key = _require_key("service", service)
        field_key = _require_key("field", field)
        window = self._repeat_window if within is None else within
        if window < timedelta(0):
            raise ValueError("within must not be negative")

        sql = (
            _SELECT_ROLLBACK_SQL
            + " WHERE service = ? AND field = ? AND executed_at_utc >= ?"
        )
        params: list[Any] = [service_key, field_key, _to_utc_iso(_utc_now() - window)]
        if outcomes is not None:
            wanted = tuple(_require_outcome(outcome) for outcome in outcomes)
            if not wanted:
                return []
            sql += f" AND outcome IN ({', '.join('?' for _ in wanted)})"
            params.extend(wanted)
        sql += " ORDER BY executed_at_utc DESC, rollback_id DESC"

        with self._connect() as conn:
            self._ensure_schema(conn)
            rows = conn.execute(sql, params).fetchall()
        return [_decode_rollback(row) for row in rows]

    def was_rolled_back_recently(
        self,
        service: str,
        field: str,
        *,
        within: timedelta | None = None,
    ) -> bool:
        """Whether this exact (``service``, ``field``) was executed or failed recently."""
        return bool(self.recent_rollbacks(service, field, within=within))

    # ------------------------------------------------------------------ incidents (§9/§12)
    def create_incident(
        self,
        *,
        scenario_id: str,
        status: str = "DETECTED",
        autonomy_level: str = "L1",
        actor: str = "platform",
        note: str = "",
        incident_id: str | None = None,
    ) -> dict[str, Any]:
        """Create one incident row and return its decoded dict.

        The id is generated as ``INC-######`` (next numeric suffix) unless
        ``incident_id`` is supplied; a duplicate id raises :class:`ValueError`.
        """
        scenario_key = _require_key("scenario_id", scenario_id)
        status_key = _require_key("status", status)
        now = _to_utc_iso(_utc_now())
        with self._write_transaction() as conn:
            resolved_id = _as_text(incident_id)
            if resolved_id is None:
                rows = conn.execute("SELECT id FROM incidents").fetchall()
                highest = 0
                for row in rows:
                    match = re.match(r"^INC-(\d+)$", str(row["id"]))
                    if match is not None:
                        highest = max(highest, int(match.group(1)))
                resolved_id = f"INC-{highest + 1:06d}"
            try:
                conn.execute(
                    _insert_sql(
                        "incidents",
                        (
                            "id",
                            "scenario_id",
                            "status",
                            "autonomy_level",
                            "actor",
                            "note",
                            "verification",
                            "created_at_utc",
                            "updated_at_utc",
                        ),
                    ),
                    (
                        resolved_id,
                        scenario_key,
                        status_key,
                        _as_text(autonomy_level) or "L1",
                        _as_text(actor) or "platform",
                        _as_text(note) or "",
                        None,
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"incident id already exists: {resolved_id}") from exc
        incident = self.get_incident(resolved_id)
        assert incident is not None  # the row was just written in this transaction
        return incident

    def get_incident(self, incident_id: str) -> dict[str, Any] | None:
        """Return one incident dict, or ``None`` when the id is unknown (404)."""
        key = _as_text(incident_id)
        if key is None:
            return None
        with self._connect() as conn:
            self._ensure_schema(conn)
            row = conn.execute(
                "SELECT * FROM incidents WHERE id = ?", (key,)
            ).fetchone()
        return None if row is None else _decode_incident(row)

    def list_incidents(self) -> list[dict[str, Any]]:
        """Return every incident, newest first."""
        with self._connect() as conn:
            self._ensure_schema(conn)
            rows = conn.execute(
                "SELECT * FROM incidents ORDER BY created_at_utc DESC, id DESC"
            ).fetchall()
        return [_decode_incident(row) for row in rows]

    def update_incident_status(
        self,
        incident_id: str,
        status: str,
        *,
        verification: str | None = None,
    ) -> dict[str, Any] | None:
        """Set the lifecycle ``status`` (and optionally the verification record).

        Returns the updated incident dict, or ``None`` when the id is unknown.
        """
        key = _as_text(incident_id)
        status_key = _require_key("status", status)
        now = _to_utc_iso(_utc_now())
        with self._write_transaction() as conn:
            exists = conn.execute(
                "SELECT 1 FROM incidents WHERE id = ?", (key,)
            ).fetchone()
            if exists is None:
                return None
            if verification is None:
                conn.execute(
                    "UPDATE incidents SET status = ?, updated_at_utc = ? WHERE id = ?",
                    (status_key, now, key),
                )
            else:
                conn.execute(
                    "UPDATE incidents SET status = ?, verification = ?,"
                    " updated_at_utc = ? WHERE id = ?",
                    (status_key, _as_text(verification) or "", now, key),
                )
        return self.get_incident(key)

    def record_event(
        self,
        incident_id: str,
        event_type: str,
        *,
        actor: str = "platform",
        role: str = "operator",
        entity_id: str | None = None,
        note: str | None = None,
        before_value: str | None = None,
        after_value: str | None = None,
    ) -> int:
        """Append one §9 history event and return its row id.

        ``event_type`` must be one of :data:`INCIDENT_EVENT_TYPES`; anything
        else raises :class:`ValueError` (the §9 list is closed).
        """
        key = _as_text(incident_id)
        if key is None:
            raise ValueError("incident_id must be a non-empty string")
        text = _as_text(event_type)
        if text is None or text.strip().lower() not in INCIDENT_EVENT_TYPES:
            raise ValueError(
                f"event_type must be one of the 13 §9 types; got {event_type!r}"
            )
        with self._write_transaction() as conn:
            return int(
                conn.execute(
                    _insert_sql(
                        "incident_events",
                        (
                            "incident_id",
                            "event_type",
                            "timestamp_utc",
                            "actor",
                            "role",
                            "entity_id",
                            "note",
                            "before_value",
                            "after_value",
                        ),
                    ),
                    (
                        key,
                        text.strip().lower(),
                        _to_utc_iso(_utc_now()),
                        _as_text(actor) or "platform",
                        _as_text(role) or "operator",
                        _as_text(entity_id),
                        _as_text(note),
                        _as_text(before_value),
                        _as_text(after_value),
                    ),
                ).lastrowid
            )

    def list_incident_events(self, incident_id: str) -> list[dict[str, Any]]:
        """Return the incident's §9 events, oldest first (replay order)."""
        key = _as_text(incident_id)
        if key is None:
            return []
        with self._connect() as conn:
            self._ensure_schema(conn)
            rows = conn.execute(
                "SELECT * FROM incident_events WHERE incident_id = ? ORDER BY id ASC",
                (key,),
            ).fetchall()
        return [_decode_incident_event(row) for row in rows]

    def append_action(
        self,
        *,
        incident_id: str,
        action: str,
        idempotency_key: str,
        autonomy_level: str = "L1",
        status: str = "executed",
        actor: str = "operator",
        target: str | None = None,
        note: str | None = None,
        result: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Record one action AND its idempotency snapshot in a single transaction.

        The snapshot (``result_json``) is whatever outcome the caller wants a
        duplicate request to replay - an executed result or a refusal.  A
        duplicate ``idempotency_key`` raises :class:`ValueError` (callers should
        check :meth:`find_action_by_idempotency_key` first).
        """
        incident_key = _require_key("incident_id", incident_id)
        action_key = _require_key("action", action)
        idem_key = _require_key("idempotency_key", idempotency_key)
        now = _to_utc_iso(_utc_now())
        with self._write_transaction() as conn:
            try:
                conn.execute(
                    _insert_sql(
                        "actions",
                        (
                            "incident_id",
                            "action",
                            "target",
                            "actor",
                            "idempotency_key",
                            "autonomy_level",
                            "status",
                            "note",
                            "created_at_utc",
                        ),
                    ),
                    (
                        incident_key,
                        action_key,
                        _as_text(target),
                        _as_text(actor) or "operator",
                        idem_key,
                        _as_text(autonomy_level) or "L1",
                        _require_key("status", status),
                        _as_text(note),
                        now,
                    ),
                )
                conn.execute(
                    _insert_sql(
                        "idempotency_keys",
                        (
                            "key",
                            "incident_id",
                            "action",
                            "result_json",
                            "created_at_utc",
                        ),
                    ),
                    (
                        idem_key,
                        incident_key,
                        action_key,
                        _dumps_json(dict(result) if result is not None else None),
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(
                    f"idempotency_key already recorded: {idem_key}"
                ) from exc
        action = self.find_action_by_idempotency_key(idem_key)
        assert action is not None  # the row pair was just written atomically
        return action

    def find_action_by_idempotency_key(self, key: str) -> dict[str, Any] | None:
        """Return the ORIGINAL action + outcome snapshot for a replay, or None."""
        idem_key = _as_text(key)
        if idem_key is None:
            return None
        with self._connect() as conn:
            self._ensure_schema(conn)
            row = conn.execute(
                "SELECT * FROM idempotency_keys WHERE key = ?", (idem_key,)
            ).fetchone()
        if row is None:
            return None
        return {
            "key": row["key"],
            "incident_id": row["incident_id"],
            "action": row["action"],
            "result": _loads_details(row["result_json"]),
            "created_at_utc": row["created_at_utc"],
        }

    def close_incident(
        self,
        incident_id: str,
        *,
        verification: str,
        actor: str = "sre",
        role: str = "operator",
        note: str = "",
    ) -> dict[str, Any] | None:
        """Human closure: VERIFYING -> RESOLVED with recovery_verified and
        incident_resolved events, all in one transaction.

        Returns the updated incident dict, or ``None`` when the id is unknown.
        Preconditions (VERIFYING state, recorded verification, human actor) are
        enforced by the API layer (§12); this method performs the write.
        """
        key = _as_text(incident_id)
        verification_text = _require_key("verification", verification)
        now = _to_utc_iso(_utc_now())
        with self._write_transaction() as conn:
            row = conn.execute(
                "SELECT status FROM incidents WHERE id = ?", (key,)
            ).fetchone()
            if row is None:
                return None
            before = str(row["status"])
            conn.execute(
                "UPDATE incidents SET status = 'RESOLVED', verification = ?,"
                " updated_at_utc = ? WHERE id = ?",
                (verification_text, now, key),
            )
            for event_type, event_note in (
                ("recovery_verified", verification_text),
                ("incident_resolved", _as_text(note) or "closed by a human operator"),
            ):
                conn.execute(
                    _insert_sql(
                        "incident_events",
                        (
                            "incident_id",
                            "event_type",
                            "timestamp_utc",
                            "actor",
                            "role",
                            "entity_id",
                            "note",
                            "before_value",
                            "after_value",
                        ),
                    ),
                    (
                        key,
                        event_type,
                        now,
                        _as_text(actor) or "sre",
                        _as_text(role) or "operator",
                        key,
                        event_note,
                        before,
                        "RESOLVED",
                    ),
                )
        return self.get_incident(key)

    # ------------------------------------------------------------------ platform state
    def get_platform_state(self, key: str, default: Any = None) -> Any:
        """Read one platform key (JSON decoded); ``default`` when absent."""
        state_key = _require_key("key", key)
        with self._connect() as conn:
            self._ensure_schema(conn)
            row = conn.execute(
                "SELECT value_json FROM platform_state WHERE key = ?", (state_key,)
            ).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value_json"])
        except ValueError:  # pragma: no cover - values are always written as JSON
            return default

    def set_platform_state(self, key: str, value: Any) -> None:
        """Write one platform key (JSON encoded) - e.g. the autonomy level."""
        state_key = _require_key("key", key)
        with self._write_transaction() as conn:
            conn.execute(
                "INSERT INTO platform_state (key, value_json, updated_at_utc)"
                " VALUES (?, ?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json,"
                " updated_at_utc = excluded.updated_at_utc",
                (
                    state_key,
                    _dumps_json(value) or "null",
                    _to_utc_iso(_utc_now()),
                ),
            )

    def reset(self) -> None:
        """Delete every run and rollback row (for demos and tests) and restart id numbering."""
        with self._write_transaction() as conn:
            conn.execute("DELETE FROM runs")
            conn.execute("DELETE FROM rollbacks")
            # AUTOINCREMENT keeps its counter in sqlite_sequence; clear it so ids start at 1 again.
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'"
            ).fetchone()
            if exists is not None:
                conn.execute(
                    "DELETE FROM sqlite_sequence WHERE name IN ('runs', 'rollbacks')"
                )


# ----------------------------------------------------------------------------------------------
# Row encoding / decoding helpers (module-private)
# ----------------------------------------------------------------------------------------------
def _rollback_row(
    data: Mapping[str, Any],
    *,
    default_service: str | None,
    default_field: str | None,
    run_id: int | None,
) -> tuple[Any, ...]:
    """Validate a rollback mapping and return the column values in ``_ROLLBACK_COLUMNS`` order.

    ``service``/``field`` fall back to ``default_service``/``default_field`` (used by
    :meth:`SqliteStore.save_run`, which passes the run's own keys).  ``run_id`` is always
    taken from the caller, never from ``data``.
    """
    service = _require_key("service", _first_text(data.get("service"), default_service))
    field = _require_key("field", _first_text(data.get("field"), default_field))
    executed_at = data.get("executed_at_utc")
    parsed_run_id: int | None = None
    if run_id is not None:
        parsed_run_id = int(run_id)
    return (
        parsed_run_id,
        service,
        field,
        _as_text(data.get("object_kind")) or "",
        _as_text(data.get("object_name")) or "",
        _as_text(data.get("action")) or "roll_back",
        _as_text(data.get("from_value")) or "",
        _as_text(data.get("to_value")) or "",
        _as_text(data.get("actor")) or "platform",
        _require_outcome(data.get("outcome", "executed")),
        _as_text(data.get("note")) or "",
        _to_utc_iso(executed_at)
        if executed_at is not None
        else _to_utc_iso(_utc_now()),
    )


def _decode_run(row: sqlite3.Row) -> dict[str, Any]:
    """Turn a ``runs`` row into the public dict shape (``slo_breached`` bool, ``details`` dict)."""
    return {
        "run_id": int(row["run_id"]),
        "created_at_utc": row["created_at_utc"],
        "scenario_id": row["scenario_id"],
        "status": row["status"],
        "real_customer_sli": row["real_customer_sli"],
        "slo_breached": bool(row["slo_breached"]),
        "root_cause": _decode_root_cause(row["root_cause"]),
        "safety_reason": row["safety_reason"],
        "ai_summary": row["ai_summary"],
        "service": row["service"],
        "field": row["field"],
        "details": _loads_details(row["details_json"]),
    }


def _decode_rollback(row: sqlite3.Row) -> dict[str, Any]:
    """Turn a ``rollbacks`` row into the public dict shape."""
    decoded = {column: row[column] for column in _ROLLBACK_COLUMNS}
    return {"rollback_id": int(row["rollback_id"]), **decoded}


def _decode_incident(row: sqlite3.Row) -> dict[str, Any]:
    """Turn an ``incidents`` row into the public dict shape."""
    return {
        "id": row["id"],
        "scenario_id": row["scenario_id"],
        "status": row["status"],
        "autonomy_level": row["autonomy_level"],
        "actor": row["actor"],
        "note": row["note"],
        "verification": row["verification"],
        "created_at_utc": row["created_at_utc"],
        "updated_at_utc": row["updated_at_utc"],
    }


def _decode_incident_event(row: sqlite3.Row) -> dict[str, Any]:
    """Turn an ``incident_events`` row into the §9 history shape."""
    return {
        "id": int(row["id"]),
        "incident_id": row["incident_id"],
        "event_type": row["event_type"],
        "timestamp_utc": row["timestamp_utc"],
        "actor": row["actor"],
        "role": row["role"],
        "entity_id": row["entity_id"],
        "note": row["note"],
        "before_value": row["before_value"],
        "after_value": row["after_value"],
    }


def _self_demo() -> None:
    """Manual smoke demo (``python backend/adapters/sqlite_store.py``) using a temp-dir database."""
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as tmp, SqliteStore(Path(tmp) / "demo.db") as store:
        sample = {
            "scenario_id": "A",
            "status": "ATTRIBUTED",
            "real_customer_sli": 0.858,
            "slo_breached": True,
            "root_cause": "maxConnections lowered from 200 to 20",
            "safety_reason": "",
            "ai_summary": "demo",
            "details": {"title": "Connection pool collapsed", "objective": 0.999},
        }
        run_id = store.save_run(
            sample,
            service="ledger-service",
            field="trafficPolicy.connectionPool.tcp.maxConnections",
            rollback={"outcome": "proposed", "from_value": "20", "to_value": "200"},
        )
        store.record_rollback(
            service="ledger-service",
            field="trafficPolicy.connectionPool.tcp.maxConnections",
            run_id=run_id,
        )
        print("db_path:", store.db_path)
        print(
            "runs:",
            store.count_runs(),
            "| recent:",
            len(
                store.recent_rollbacks(
                    "ledger-service", "trafficPolicy.connectionPool.tcp.maxConnections"
                )
            ),
        )
        print("resolved default:", resolve_db_path())


if __name__ == "__main__":  # pragma: no cover - manual smoke demo
    _self_demo()
