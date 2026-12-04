"""FastAPI surface for the Person 3 (backend & agent) lane.

Endpoints
---------
``GET    /api/health``                       liveness probe
``GET    /api/scenarios``                    available scenario IDs (A-R)
``POST   /api/scenarios/{scenario_id}/run``  run one scenario end to end
``GET    /api/history``                      recent persisted runs
``DELETE /api/history``                      clear stored runs for a clean demo

The endpoints stay thin: observation, attribution and persistence live in
:func:`backend.worker.runner.run_scenario` and
:class:`backend.adapters.sqlite_store.SqliteStore`.
This module only translates HTTP to those calls and promotes the runner's
``details`` into the AGENTS §7 API <-> UI contract (``sli``, ``exclusions``,
``attribution``, ``safety_refusals``, ``history``, ``trajectory``,
``autonomy_level``, ``narrative``) so the frontend never needs the runner's
internal layout.

CORS is deliberately wide open (``allow_origins=["*"]``) because the demo
frontend is served from an arbitrary local Vite port.  This is a local
hackathon deployment, not a public service.

Database selection
------------------
Every request resolves the SQLite path through
:func:`backend.adapters.sqlite_store.resolve_db_path`, which honours
``CHABAGAN_DB_PATH`` first.  Point that variable at a temp file to isolate a
test run (see :mod:`backend.api.smoke_test`).
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Query
from fastapi import Path as PathParam
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.adapters.sqlite_store import SqliteStore
from backend.worker.runner import run_scenario

_FIXTURES_DIR = _REPO_ROOT / "fixtures"
_SCENARIO_IDS: tuple[str, ...] = tuple(
    chr(code) for code in range(ord("A"), ord("R") + 1)
)
_COMPACT_FIXTURE = re.compile(r"^scenario-([A-Za-z])\.compact\.json$")
_ADVANCED_FIXTURE = re.compile(r"^scenario-([A-Za-z])\.json$")
_FIXTURE_DIRECTORIES: tuple[tuple[Path, re.Pattern[str]], ...] = (
    (_FIXTURES_DIR / "corrected", _COMPACT_FIXTURE),
    (_FIXTURES_DIR, _COMPACT_FIXTURE),
    (_FIXTURES_DIR / "advanced", _ADVANCED_FIXTURE),
)
_DEFAULT_SLO_OBJECTIVE = 0.999
_DEFAULT_AUTONOMY = "L1"


# --------------------------------------------------------------------------- discovery
def available_scenarios() -> list[str]:
    """Return the sorted, deduplicated scenario letters that have a fixture.

    Scans ``fixtures/corrected/`` (Part II errata take precedence), ``fixtures/``
    (Part I compact) and ``fixtures/advanced/``.  Only single letters ``A``-``R``
    qualify, so named variants such as ``http2`` are not reported as scenarios.
    The filesystem is re-read on every call so a re-seed is picked up live.
    """
    found: set[str] = set()
    for directory, pattern in _FIXTURE_DIRECTORIES:
        try:
            entries = list(directory.glob("scenario-*.json"))
        except OSError:
            continue
        for path in entries:
            match = pattern.match(path.name)
            if match is None:
                continue
            letter = match.group(1).upper()
            if letter in _SCENARIO_IDS:
                found.add(letter)
    return sorted(found)


# --------------------------------------------------------------------------- storage
def _db_path() -> str | None:
    """Database override for this request, or ``None`` for the adapter default."""
    override = os.environ.get("CHABAGAN_DB_PATH", "").strip()
    return override or None


def _store() -> SqliteStore:
    """Build a store bound to the current database selection."""
    return SqliteStore(_db_path())


def _error_response(
    status_code: int, error: str, message: str, detail: Any = None
) -> JSONResponse:
    """Return the AGENTS §12 error shape ``{"error", "message", "detail"}``."""
    return JSONResponse(
        status_code=status_code,
        content={"error": error, "message": message, "detail": detail},
    )


# --------------------------------------------------------------------------- contract
def _sli_block(report: Mapping[str, Any], details: Mapping[str, Any]) -> dict[str, Any]:
    """Structured SLI for the frontend, copied from the runner's own numbers."""
    return {
        "value": report.get("real_customer_sli"),
        "objective": details.get("slo_objective", _DEFAULT_SLO_OBJECTIVE),
        "method": details.get("sli_method"),
        "scope": details.get("sli_scope"),
        "attempts": details.get("attempts"),
        "errors": details.get("errors"),
        "low_traffic": bool(details.get("low_traffic")),
        "breached": bool(report.get("slo_breached")),
        "window": details.get("window"),
    }


def _exclusions_block(details: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Describe traffic the SLI deliberately excluded, from computed data only."""
    canary = details.get("canary_health")
    if details.get("sli_scope") != "stable" or not isinstance(canary, Mapping):
        return []
    return [
        {
            "rule": "canary_traffic",
            "excluded_attempts": canary.get("attempts"),
            "reason": (
                "canary traffic is reported separately; a failing canary must "
                "not hide a healthy stable SLI"
            ),
        }
    ]


def _attribution_block(
    report: Mapping[str, Any], details: Mapping[str, Any]
) -> dict[str, Any]:
    """Attribution, an explicit decline, or a missing-evidence gap."""
    adapter = details.get("adapter")
    if report.get("status") == "NO_DATA":
        return {
            "status": "missing_evidence",
            "cause": None,
            "adapter": adapter,
            "gap": report.get("safety_reason"),
        }
    cause = report.get("root_cause")
    if cause:
        return {
            "status": "attributed",
            "cause": cause,
            "adapter": adapter,
            "gap": None,
        }
    return {
        "status": "declined",
        "cause": None,
        "adapter": adapter,
        "gap": "no configuration change evidence in the fixture",
    }


def build_incident_payload(report: Mapping[str, Any]) -> dict[str, Any]:
    """Return the runner report plus the AGENTS §7 API <-> UI contract fields.

    Every value is copied from the persisted decision or the fixture-derived
    ``details``; nothing is invented.  The runner's original keys are preserved,
    so existing callers keep working.
    """
    payload = dict(report)
    raw_details = payload.get("details")
    details = dict(raw_details) if isinstance(raw_details, Mapping) else {}
    summary = payload.get("ai_summary")
    payload["sli"] = _sli_block(payload, details)
    payload["exclusions"] = _exclusions_block(details)
    payload["attribution"] = _attribution_block(payload, details)
    payload["autonomy_level"] = details.get("autonomy_level", _DEFAULT_AUTONOMY)
    payload["narrative"] = details.get("narrative") or summary or ""
    payload["safety_refusals"] = list(details.get("safety_refusals") or [])
    payload["history"] = list(details.get("history") or [])
    payload["trajectory"] = list(details.get("trajectory") or [])
    return payload


# --------------------------------------------------------------------------- app
def create_app() -> FastAPI:
    """Build the FastAPI application with CORS and the five public endpoints."""
    app = FastAPI(
        title="CHA-BAGAN OPS AI API",
        version="0.1.0",
        description=(
            "Incident analysis, scenario runs and audit history for the "
            "CHA-BAGAN OPS AI demo."
        ),
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health", tags=["system"])
    def health() -> dict[str, str]:
        """Liveness probe used by the frontend and the load balancer."""
        return {"status": "ok"}

    @app.get("/api/scenarios", tags=["scenarios"])
    def list_scenarios() -> list[str]:
        """Sorted, deduplicated scenario IDs that have a fixture on disk."""
        return available_scenarios()

    @app.post("/api/scenarios/{scenario_id}/run", tags=["scenarios"])
    def run_scenario_endpoint(
        scenario_id: str = PathParam(
            ...,
            min_length=1,
            max_length=16,
            description="Scenario letter, for example A",
        ),
    ) -> Any:
        """Run one scenario end to end and return its incident report.

        Unknown or unreadable fixtures still return HTTP 200 with
        ``status: "NO_DATA"`` and a reason, so the UI can show the gap instead
        of treating it as a server error.
        """
        try:
            report = run_scenario(scenario_id.strip())
        except Exception as exc:  # noqa: BLE001 - translate any failure to HTTP
            return _error_response(
                500,
                "run_failed",
                "the scenario runner raised an unexpected error",
                f"{type(exc).__name__}: {exc}",
            )
        return build_incident_payload(report)

    @app.get("/api/history", tags=["history"])
    def history(
        limit: int = Query(
            50, ge=1, le=500, description="Maximum number of runs to return"
        ),
        scenario_id: str | None = Query(
            None, min_length=1, max_length=16, description="Filter by scenario ID"
        ),
    ) -> Any:
        """Return recent persisted runs, newest first."""
        try:
            store = _store()
            try:
                return store.list_runs(limit=limit, scenario_id=scenario_id)
            finally:
                store.close()
        except Exception as exc:  # noqa: BLE001 - report storage outages as 503
            return _error_response(
                503,
                "storage_unavailable",
                "the SQLite history store could not be read",
                f"{type(exc).__name__}: {exc}",
            )

    @app.delete("/api/history", tags=["history"])
    def clear_history() -> Any:
        """Delete every stored run and rollback row so a demo starts clean."""
        deleted = 0
        try:
            store = _store()
            try:
                deleted = store.count_runs()
                store.reset()
            finally:
                store.close()
        except Exception as exc:  # noqa: BLE001 - report storage outages as 503
            return _error_response(
                503,
                "storage_unavailable",
                "the SQLite history store could not be reset",
                f"{type(exc).__name__}: {exc}",
            )
        return {"status": "reset", "deleted": deleted}

    return app


app = create_app()


if __name__ == "__main__":  # pragma: no cover - manual dev server
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
