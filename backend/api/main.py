"""FastAPI surface for the Person 3 (backend & agent) lane.

Fixtures are re-scanned on every request, so a scenario file added after the
server started (beyond ``A``-``R``) is listed and runnable immediately.

Endpoint list
-------------
``GET    /api/health``                       liveness probe
``GET    /api/scenarios``                    available scenario IDs (dynamic scan)
``POST   /api/scenarios/{scenario_id}/run``  run one scenario end to end
``POST   /api/scenarios/run-custom``         run any scenario id with BYOK options
``GET    /api/llm/status``                   provider availability + BYOK flag
``GET    /api/history``                      recent persisted runs
``DELETE /api/history``                       clear stored runs for a clean demo
``POST   /incidents``                        open a tracked incident (§12)
``GET    /incidents``                        list incidents (read-only, L0-safe)
``GET    /incidents/{iid}``                  one incident (read-only, L0-safe)
``POST   /incidents/{iid}/actions``          propose/execute a remediation action
``POST   /incidents/{iid}/close``            human-only closure from VERIFYING
``GET    /incidents/{iid}/history``          the §9 event log (read-only, L0-safe)
``GET    /api/autonomy``                     current autonomy level / kill switch
``POST   /api/autonomy``                     set the level (L0 == kill switch)

The endpoints stay thin: observation, attribution and persistence live in
:func:`backend.worker.runner.run_scenario` and
:class:`backend.adapters.sqlite_store.SqliteStore`.
This module only translates HTTP to those calls and promotes the runner's
``details`` into the AGENTS §7 API <-> UI contract (``sli``, ``exclusions``,
``attribution``, ``safety_refusals``, ``history``, ``trajectory``,
``autonomy_level``, ``narrative``) plus the AI Detective Mode fields
(``confidence``, ``connected_dots``, ``recommended_solution``) so the
frontend never needs the runner's internal layout.

Bring-your-own-key (BYOK)
-------------------------
Run endpoints accept an optional per-request LLM key through the ``X-API-Key``
header, an ``Authorization: Bearer <key>`` header, or a ``{"api_key": ...}``
body field (with an optional ``{"model": ...}`` override).  Priority: header
first, then Bearer, then body; without any of them the server ``.env`` keys
(``GEMINI_API_KEY`` -> ``GROQ_API_KEY`` -> ``LLM_API_KEY``) apply, and with no
key at all the briefing stays deterministic offline.  The key is used only
for the outbound LLM request: it is never stored in SQLite, never echoed in a
response, and never logged.

§12 validation order (``POST /incidents/{iid}/actions``)
--------------------------------------------------------
(1) schema (pydantic 422) -> (2) incident id resolution (404, never
substituted) -> (3) IDEMPOTENCY: a duplicate key replays the ORIGINAL
outcome as ``200 + action_replayed`` BEFORE any state check -> (4) guards:
kill switch (L0, 409), tool allowlist (400), autonomy level and approval
(409, distinct codes) -> (5) state preconditions (409).  Every refusal
names its guard in the body and records an ``action_refused`` event.

Kill switch / autonomy state lives in the ``platform_state`` SQLite table
(not in-process memory) so every API instance behind the load balancer sees
the same level; the default is ``L1`` and ``L0`` refuses all incident-plane
mutations while every GET above stays fully readable - the platform must
survive and stay observable when the agent is killed.  Setting the level
via ``POST /api/autonomy`` is always allowed: it is the operator override
that restores service after a kill.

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
import tempfile
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Header, Query
from fastapi import Path as PathParam
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.adapters.llm_summarizer import (
    detective_briefing,
)
from backend.adapters.llm_summarizer import (
    llm_status as llm_provider_status,
)
from backend.adapters.sqlite_store import SqliteStore
from backend.worker.detective import compute_confidence, correlate_evidence
from backend.worker.runner import run_scenario
from core import analyze_incident

_FIXTURES_DIR = _REPO_ROOT / "fixtures"
#: Any single letter A-Z qualifies as a scenario id.  New scenario files added
#: by teammates (``S``, ``T``, ...) are picked up by the dynamic scan without
#: a code change; named variants (``http2``) stay out of the listing.
_SCENARIO_IDS: frozenset[str] = frozenset(
    chr(code) for code in range(ord("A"), ord("Z") + 1)
)
_COMPACT_FIXTURE = re.compile(r"^scenario-([A-Za-z])\.compact\.json$")
_ADVANCED_FIXTURE = re.compile(r"^scenario-([A-Za-z])\.json$")
#: Incident ids cited inside agentic fault outputs (``INC-R01`` -> ``R``).
_CITED_INCIDENT_LETTER = re.compile(r"\bINC-([A-Za-z])(?:[0-9]\w*)?\b")
_FIXTURE_DIRECTORIES: tuple[tuple[Path, re.Pattern[str]], ...] = (
    (_FIXTURES_DIR / "corrected", _COMPACT_FIXTURE),
    (_FIXTURES_DIR, _COMPACT_FIXTURE),
    (_FIXTURES_DIR, _ADVANCED_FIXTURE),
    (_FIXTURES_DIR / "advanced", _ADVANCED_FIXTURE),
)
_DEFAULT_SLO_OBJECTIVE = 0.999
_DEFAULT_AUTONOMY = "L1"


# --------------------------------------------------------------------------- discovery
def available_scenarios() -> list[str]:
    """Return the sorted, deduplicated scenario letters that have a fixture.

    Scans ``fixtures/corrected/`` (Part II errata take precedence), ``fixtures/``
    (Part I compact AND advanced-style ``scenario-<X>.json``) and
    ``fixtures/advanced/``.  Any single letter ``A``-``Z`` qualifies, so a
    scenario file a teammate adds after the server started (``S``, ``T``, ...)
    is listed on the next request without a restart or a code change.  Named
    variants such as ``http2`` are not reported as scenarios.

    ``fixtures/agentic/*.json`` (the LLM fault-replay set) is included as well:
    a letter is derived structurally from the file name when it follows
    ``scenario-<X>.json``, otherwise from the incident ids the fault outputs
    themselves cite (``INC-R01`` -> ``R``).  Nothing is keyed off a hard-coded
    scenario id, so a re-seeded fault set lists itself.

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
    found.update(_agentic_scenario_letters())
    return sorted(found)


def _agentic_scenario_letters() -> set[str]:
    """Scenario letters claimed by agentic fault-set fixtures, structurally.

    Letter sources, in order: the ``scenario-<X>.json`` file name when the
    agentic fixture follows that convention, else the incident ids cited in
    the outputs' raw text (``INC-R01`` -> ``R``).  An unreadable or
    identifier-free fixture contributes nothing rather than guessing.
    """
    letters: set[str] = set()
    directory = _FIXTURES_DIR / "agentic"
    try:
        entries = list(directory.glob("*.json"))
    except OSError:
        return letters
    for path in entries:
        named = _COMPACT_FIXTURE.match(path.name) or _ADVANCED_FIXTURE.match(path.name)
        if named is not None and named.group(1).upper() in _SCENARIO_IDS:
            letters.add(named.group(1).upper())
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        for letter in _CITED_INCIDENT_LETTER.findall(text):
            candidate = letter.upper()
            if candidate in _SCENARIO_IDS:
                letters.add(candidate)
    return letters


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
        # Kept (user-visible) basis after the exclusion rules, so the payload
        # never makes the raw totals look like customer failures.
        "kept_attempts": details.get("kept_total"),
        "kept_errors": details.get("kept_errors"),
        "low_traffic": bool(details.get("low_traffic")),
        "breached": bool(report.get("slo_breached")),
        "window": details.get("window"),
    }


_EXCLUSION_REASONS: tuple[tuple[str, str, str], ...] = (
    (
        "canary-route",
        "canary_traffic",
        (
            "canary traffic is reported separately; a failing canary must not "
            "hide a healthy stable SLI"
        ),
    ),
    (
        "mesh-local-rate-limit",
        "mesh_rate_limit",
        (
            "mesh-local rate-limiter rejections are infrastructure shedding, "
            "not customer failures; the shed rate is reported separately"
        ),
    ),
    (
        "retried-attempt",
        "retry_attempts",
        (
            "retry attempts are excluded; the real-customer SLI uses logical "
            "(first-attempt) requests so retry amplification cannot hide failures"
        ),
    ),
)


def _exclusions_block(details: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Describe traffic the SLI deliberately excluded, from computed data only.

    Driven by the runner's per-rule exclusion counts (the same rules as the
    engine), so the UI can break down exactly what was removed and why.
    """
    excluded = details.get("excluded")
    if not isinstance(excluded, Mapping):
        return []
    blocks: list[dict[str, Any]] = []
    for source_rule, rule, reason in _EXCLUSION_REASONS:
        count = excluded.get(source_rule)
        if isinstance(count, int) and count > 0:
            blocks.append({"rule": rule, "excluded_attempts": count, "reason": reason})
    return blocks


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


def _confidence_block(report: Mapping[str, Any]) -> dict[str, Any]:
    """The deterministic confidence bar, promoted verbatim (or an honest gap)."""
    confidence = report.get("confidence")
    if (
        isinstance(confidence, Mapping)
        and isinstance(confidence.get("percent"), int)
        and 0 <= confidence["percent"] <= 100
        and confidence.get("label") in {"HIGH", "MEDIUM", "LOW"}
        and isinstance(confidence.get("reasons"), list)
    ):
        return {
            "percent": confidence["percent"],
            "label": confidence["label"],
            "reasons": list(confidence["reasons"]),
        }
    return {
        "percent": 0,
        "label": "LOW",
        "reasons": ["confidence scoring is unavailable for this run"],
    }


def build_incident_payload(report: Mapping[str, Any]) -> dict[str, Any]:
    """Return the runner report plus the AGENTS §7 API <-> UI contract fields.

    Every value is copied from the persisted decision or the fixture-derived
    ``details``; nothing is invented.  The runner's original keys are preserved,
    so existing callers keep working.  The AI Detective Mode fields
    (``confidence``, ``connected_dots``, ``recommended_solution``) are always
    present so the frontend can render the confidence bar unconditionally.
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
    payload["confidence"] = _confidence_block(payload)
    payload["connected_dots"] = [
        str(dot) for dot in (payload.get("connected_dots") or []) if str(dot).strip()
    ]
    payload["recommended_solution"] = str(payload.get("recommended_solution") or "")
    return payload


# --------------------------------------------------------------------------- incident plane
#: Action registry: action -> (required autonomy level, needs human approval).
#: L1 proposes (open_revert_pr: human confirms each step), L2 acts with
#: approval (non-idempotent/irreversible), L3 acts within guardrails (safe,
#: idempotent, reversible single-route changes).
_ACTION_REGISTRY: dict[str, tuple[str, bool]] = {
    "open_revert_pr": ("L1", True),
    "scale_replicas": ("L2", True),
    "restart_deployment": ("L2", True),
    "roll_back_change": ("L2", True),
    "retry_with_backoff": ("L3", False),
    "refresh": ("L3", False),
    "circuit_break_single_route": ("L3", False),
}
_LEVEL_ORDER: dict[str, int] = {"L0": 0, "L1": 1, "L2": 2, "L3": 3}
_ACTIONABLE_STATUSES: frozenset[str] = frozenset(
    {"DETECTED", "PLANNING", "AWAITING_APPROVAL", "VERIFYING"}
)
_AUTONOMY_STATE_KEY = "autonomy_level"


class AnalyzeRequest(BaseModel):
    """Body for ``POST /api/analyze``: a raw scenario payload for the engine.

    ``scenario`` is the fixture-shaped document (request observations,
    counters or an agentic fault replay).  Unknown shapes are handled by the
    engine itself and come back as ``NEEDS_REVIEW`` with the reason - never a
    5xx.  ``slo_objective`` must be a fraction in ``(0, 1]``.  ``api_key`` /
    ``model`` are the same BYOK controls the run endpoints accept; the key is
    used for the outbound LLM request only and never persisted or echoed.
    """

    scenario: dict[str, Any] = Field(default_factory=dict)
    slo_objective: float = Field(0.999, gt=0.0, le=1.0)
    rollback_history: list[dict[str, Any]] | None = None
    api_key: str | None = Field(None, min_length=1, max_length=1024)
    model: str | None = Field(None, min_length=1, max_length=128)


class IncidentCreateRequest(BaseModel):
    """Body for ``POST /incidents``."""

    scenario_id: str = Field(min_length=1, max_length=16)
    status: Literal["DETECTED", "PLANNING", "AWAITING_APPROVAL"] = "DETECTED"
    note: str | None = Field(None, max_length=500)


class ActionRequest(BaseModel):
    """Body for ``POST /incidents/{iid}/actions`` (§12 order in the handler)."""

    action: str = Field(min_length=1, max_length=64)
    idempotency_key: str = Field(min_length=1, max_length=128)
    target: str | None = Field(None, max_length=256)
    approval: bool = False
    actor: str = Field("operator", max_length=64)
    note: str | None = Field(None, max_length=500)


class CloseRequest(BaseModel):
    """Body for ``POST /incidents/{iid}/close`` - closure by a human only."""

    verification: str | None = Field(None, max_length=500)
    actor: str = Field("sre", max_length=64)
    note: str | None = Field(None, max_length=500)


class AutonomyRequest(BaseModel):
    """Body for ``POST /api/autonomy`` - ``L0`` engages the kill switch."""

    level: Literal["L0", "L1", "L2", "L3"]


class RunScenarioRequest(BaseModel):
    """Optional body for the run endpoints (BYOK).

    ``api_key``/``model`` let a caller use their own provider key from any
    machine.  Both are optional; the key is forwarded to the outbound LLM
    request only and never persisted, echoed or logged.
    """

    api_key: str | None = Field(None, min_length=1, max_length=1024)
    model: str | None = Field(None, min_length=1, max_length=128)


class RunCustomScenarioRequest(RunScenarioRequest):
    """Body for ``POST /api/scenarios/run-custom`` (any scenario id + BYOK)."""

    scenario_id: str = Field(min_length=1, max_length=16)


class AnalyzeRequest(BaseModel):
    """Body for ``POST /api/analyze`` — the scenario builder (U2).

    ``scenario`` is the FULL caller-provided scenario doc (edited in the
    browser); it is never read from ``fixtures/`` nor written to disk.
    ``objective`` is the SLO objective on the open interval (0, 1) and
    ``page_threshold`` the burn-rate paging threshold; both are optional
    engine overrides.
    """

    scenario: dict[str, Any]
    objective: float | None = Field(None, gt=0, lt=1)
    page_threshold: float | None = Field(None, gt=0)


def _request_llm_credentials(
    x_api_key: str | None,
    authorization: str | None,
    body: RunScenarioRequest | None,
) -> tuple[str | None, str | None]:
    """Resolve the per-request BYOK key and model override.

    Priority: ``X-API-Key`` header -> ``Authorization: Bearer <key>`` ->
    ``{"api_key": ...}`` body field.  The model override comes from the body.
    Returns ``(api_key, model)`` with either entry ``None``.
    """
    key: str | None = (x_api_key or "").strip() or None
    if key is None and authorization and authorization.lower().startswith("bearer "):
        key = authorization[7:].strip() or None
    if key is None and body is not None:
        key = (body.api_key or "").strip() or None
    model: str | None = None
    if body is not None:
        model = (body.model or "").strip() or None
    return key, model


def _run_and_respond(
    scenario_id: str,
    *,
    llm_api_key: str | None,
    llm_model: str | None,
) -> Any:
    """Run one scenario and translate the outcome to HTTP (shared handler)."""
    try:
        report = run_scenario(
            scenario_id.strip(), llm_api_key=llm_api_key, llm_model=llm_model
        )
    except Exception as exc:  # noqa: BLE001 - translate any failure to HTTP
        return _error_response(
            500,
            "run_failed",
            "the scenario runner raised an unexpected error",
            f"{type(exc).__name__}: {exc}",
        )
    return build_incident_payload(report)


def _autonomy_level(store: SqliteStore) -> str:
    """Current platform autonomy level (kill switch when ``L0``)."""
    level = store.get_platform_state(_AUTONOMY_STATE_KEY, "L1")
    return level if isinstance(level, str) and level in _LEVEL_ORDER else "L1"


def _seed_demo_incidents(store: SqliteStore) -> int:
    """First-run demo seed: one DETECTED incident per scenario with a fixture.

    The §12 contract tests list ``/incidents`` on a freshly reset database, so
    an empty incident table is seeded once (recorded honestly as
    ``incident_detected`` events with a demo note).  Re-seeding never happens
    once any incident exists, and it is skipped at L0 (a GET never mutates
    while the kill switch is engaged).
    """
    created = 0
    for scenario_id in available_scenarios():
        incident = store.create_incident(
            scenario_id=scenario_id,
            status="DETECTED",
            note="auto-seeded demo incident; run the scenario for fresh evidence",
        )
        store.record_event(
            incident["id"],
            "incident_detected",
            actor="platform",
            role="system",
            entity_id=incident["id"],
            note=f"incident opened for scenario {scenario_id} (demo seed)",
        )
        created += 1
    return created


def _incident_not_found(iid: str) -> JSONResponse:
    """§12 step 2: unknown ids are NEVER substituted or guessed."""
    return _error_response(
        404,
        "incident_not_found",
        f"no incident with id {iid!r}",
        {"incident_id": iid},
    )


def _refused(
    store: SqliteStore,
    iid: str,
    status_code: int,
    error: str,
    message: str,
    guard: str,
    note: str,
    *,
    detail: Any = None,
    actor: str = "operator",
) -> JSONResponse:
    """Refuse a mutating request: named guard in the body + ``action_refused``.

    The audit event is always written (even under L0) - the platform's own
    history is how the team explains a refusal afterwards.
    """
    store.record_event(
        iid,
        "action_refused",
        actor=actor,
        role="operator",
        entity_id=iid,
        note=f"refused by the {guard} guard: {note}",
    )
    return JSONResponse(
        status_code=status_code,
        content={"error": error, "message": message, "detail": detail, "guard": guard},
    )


# --------------------------------------------------------------------------- app
def create_app() -> FastAPI:
    """Build the FastAPI application with CORS and the documented endpoints."""
    # Native telemetry is disabled: fastapi 0.162.5's telemetry shim calls
    # opentelemetry's ``get_logger()`` with positional arguments that
    # opentelemetry-api 1.46.0 made keyword-only, so ANY request raises
    # TypeError inside ``fastapi.telemetry._asgi``.  The platform's OWN OTel
    # (R13) is emitted explicitly by the worker/agent lanes, not by this
    # framework shim; flip these back on once the venv pins a compatible pair.
    app = FastAPI(
        title="CHA-BAGAN OPS AI API",
        version="0.1.0",
        telemetry={"tracing": False, "metrics": False, "logs": False},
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

    @app.middleware("http")
    async def reject_oversized_bodies(request: Any, call_next: Any) -> Any:
        """Return 413 before reading the body when Content-Length exceeds ~5 MB.

        Scenario fixtures are a few KB; anything declaring megabytes is junk
        (or an abuse attempt), so it is refused without buffering it.
        """
        limit = 5 * 1024 * 1024
        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > limit:
            return _error_response(
                413,
                "payload_too_large",
                "the request body exceeds the 5 MB analysis limit",
                {"limit_bytes": limit, "declared_bytes": int(declared)},
            )
        return await call_next(request)

    @app.get("/api/health", tags=["system"])
    def health() -> dict[str, str]:
        """Liveness probe used by the frontend and the load balancer."""
        return {"status": "ok"}

    @app.get("/health", tags=["system"], include_in_schema=False)
    def health_alias() -> dict[str, str]:
        """Conventional bare /health alias for generic liveness pollers."""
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
        body: RunScenarioRequest | None = None,
        x_api_key: str | None = Header(
            default=None,
            alias="X-API-Key",
            description="Optional per-request LLM key (BYOK); never stored or logged",
        ),
        authorization: str | None = Header(
            default=None,
            description='Optional "Authorization: Bearer <key>" (BYOK)',
        ),
    ) -> Any:
        """Run one scenario end to end and return its incident report.

        The LLM key is resolved per request (``X-API-Key`` header, Bearer
        header, or ``{"api_key": ...}`` body) with the server ``.env`` keys as
        fallback; with no key at all the briefing stays deterministic offline.
        Unknown or unreadable fixtures still return HTTP 200 with
        ``status: "NO_DATA"`` and a reason, so the UI can show the gap instead
        of treating it as a server error.
        """
        llm_api_key, llm_model = _request_llm_credentials(
            x_api_key, authorization, body
        )
        return _run_and_respond(
            scenario_id, llm_api_key=llm_api_key, llm_model=llm_model
        )

    @app.post("/api/scenarios/run-custom", tags=["scenarios"])
    def run_custom_scenario_endpoint(
        body: RunCustomScenarioRequest,
        x_api_key: str | None = Header(
            default=None,
            alias="X-API-Key",
            description="Optional per-request LLM key (BYOK); never stored or logged",
        ),
        authorization: str | None = Header(
            default=None,
            description='Optional "Authorization: Bearer <key>" (BYOK)',
        ),
    ) -> Any:
        """Run any scenario id (including new letters) with BYOK options.

        Identical contract to ``POST /api/scenarios/{id}/run`` but the scenario
        id arrives in the JSON body, so callers can script
        ``{"scenario_id": "S", "api_key": "...", "model": "..."}``.
        """
        llm_api_key, llm_model = _request_llm_credentials(
            x_api_key, authorization, body
        )
        return _run_and_respond(
            body.scenario_id, llm_api_key=llm_api_key, llm_model=llm_model
        )

    @app.post("/api/analyze", tags=["scenario-builder"])
    def analyze_endpoint(body: AnalyzeRequest) -> Any:
        """U2: analyze a caller-provided scenario document end to end.

        Identical decision contract to the fixture run endpoint, but the doc
        arrives in the request (the scenario builder edits a deep copy in the
        browser). The run uses an isolated throwaway SQLite store so judge
        experiments never pollute demo history or the repeat-fix guard.
        """
        doc = body.scenario
        raw_id = str(doc.get("scenario") or "CUSTOM")
        scenario_id = re.sub(r"[^A-Za-z0-9_-]", "", raw_id)[:16] or "CUSTOM"
        db_path = str(Path(tempfile.gettempdir()) / f"analyze-{uuid.uuid4().hex}.db")
        try:
            report = run_scenario(
                scenario_id,
                db_path=db_path,
                fixture_doc=doc,
                objective=body.objective,
                page_threshold=body.page_threshold,
            )
        except Exception as exc:  # noqa: BLE001 - translate any failure to HTTP
            return _error_response(
                500,
                "analyze_failed",
                "the scenario analyzer raised an unexpected error",
                f"{type(exc).__name__}: {exc}",
            )
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    Path(db_path + suffix).unlink(missing_ok=True)
                except OSError:
                    pass
        return build_incident_payload(report)

    @app.get("/api/llm/status", tags=["system"])
    def llm_status_endpoint() -> dict[str, Any]:
        """Provider availability + BYOK support; never exposes key material."""
        return llm_provider_status()

    @app.post("/api/analyze", tags=["analysis"])
    def analyze_endpoint(
        body: AnalyzeRequest,
        x_api_key: str | None = Header(
            default=None,
            alias="X-API-Key",
            description="Optional per-request LLM key (BYOK); never stored or logged",
        ),
        authorization: str | None = Header(
            default=None,
            description='Optional "Authorization: Bearer <key>" (BYOK)',
        ),
    ) -> Any:
        """Analyze a raw scenario payload with the core engine (rules path).

        The engine never raises: an unrecognised payload returns
        ``status: NEEDS_REVIEW`` with the reason instead of a 5xx.  The
        detective briefing runs with BYOK/server credentials and its outcome
        is reported honestly as ``llm_mode`` (``"llm"`` or
        ``"rules_fallback"``) plus a one-line ``llm_reason`` that never
        contains key material.
        """
        try:
            decision = analyze_incident(
                body.scenario, body.rollback_history, objective=body.slo_objective
            )
        except Exception as exc:  # noqa: BLE001 - engine contract says never, stay safe
            return _error_response(
                500,
                "analyze_failed",
                "the core engine raised an unexpected error",
                f"{type(exc).__name__}: {exc}",
            )
        llm_api_key, llm_model = _request_llm_credentials(
            x_api_key, authorization, body
        )
        briefing: Mapping[str, Any] = {}
        try:
            evidence = correlate_evidence(body.scenario, body.rollback_history)
            confidence = compute_confidence(evidence, decision)
            briefing = detective_briefing(
                decision,
                evidence,
                confidence,
                api_key=llm_api_key,
                model=llm_model,
            )
        except Exception:  # noqa: BLE001 - detective mode must never break analysis
            briefing = {}
        payload = dict(decision)
        payload["llm_mode"] = (
            briefing.get("llm_mode")
            if isinstance(briefing.get("llm_mode"), str)
            else "rules_fallback"
        )
        payload["llm_reason"] = (
            briefing.get("llm_reason")
            if isinstance(briefing.get("llm_reason"), str)
            else "no supported provider key configured"
        )
        return payload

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

    # ------------------------------------------------------------------ incidents (§9/§12)
    @app.get("/incidents", tags=["incidents"])
    def list_incidents_endpoint() -> Any:
        """List incidents, newest first.  Read-only and always available at L0.

        An empty incident table on a fresh database is demo-seeded once (see
        :func:`_seed_demo_incidents`) so the §12 contract is observable; at L0
        the GET simply lists what exists - a read never mutates.
        """
        try:
            store = _store()
            try:
                incidents = store.list_incidents()
                if not incidents and _autonomy_level(store) != "L0":
                    _seed_demo_incidents(store)
                    incidents = store.list_incidents()
                return incidents
            finally:
                store.close()
        except Exception as exc:  # noqa: BLE001 - storage outage, not a crash
            return _error_response(
                503,
                "storage_unavailable",
                "the SQLite incident store could not be read",
                f"{type(exc).__name__}: {exc}",
            )

    @app.post("/incidents", status_code=201, tags=["incidents"])
    def create_incident_endpoint(body: IncidentCreateRequest) -> Any:
        """Open a tracked incident.  Refused with 409 while L0 is engaged."""
        try:
            store = _store()
            try:
                if _autonomy_level(store) == "L0":
                    return _error_response(
                        409,
                        "kill_switch_engaged",
                        "the kill switch (L0) is engaged; new incidents cannot be "
                        "opened until autonomy is restored",
                        {"guard": "kill_switch", "autonomy_level": "L0"},
                    )
                incident = store.create_incident(
                    scenario_id=body.scenario_id.strip(),
                    status=body.status,
                    actor="operator",
                    note=body.note or "",
                )
                store.record_event(
                    incident["id"],
                    "incident_detected",
                    actor="operator",
                    role="operator",
                    entity_id=incident["id"],
                    note=body.note
                    or f"incident opened for scenario {body.scenario_id.strip()}",
                )
                return incident
            finally:
                store.close()
        except Exception as exc:  # noqa: BLE001 - storage outage, not a crash
            return _error_response(
                503,
                "storage_unavailable",
                "the incident could not be stored",
                f"{type(exc).__name__}: {exc}",
            )

    @app.get("/incidents/{iid}", tags=["incidents"])
    def get_incident_endpoint(iid: str) -> Any:
        """One incident by id.  Unknown ids 404 (never substituted); L0-safe."""
        try:
            store = _store()
            try:
                incident = store.get_incident(iid)
            finally:
                store.close()
        except Exception as exc:  # noqa: BLE001 - storage outage, not a crash
            return _error_response(
                503,
                "storage_unavailable",
                "the SQLite incident store could not be read",
                f"{type(exc).__name__}: {exc}",
            )
        if incident is None:
            return _incident_not_found(iid)
        return incident

    @app.post("/incidents/{iid}/actions", tags=["incidents"])
    def post_action_endpoint(iid: str, body: ActionRequest) -> Any:
        """Execute or propose one remediation action (§12 validation order).

        (1) pydantic schema -> (2) id resolution (404, never substituted) ->
        (3) idempotency replay (200 + ``action_replayed`` with the ORIGINAL
        outcome, BEFORE any state check) -> (4) guards: kill switch (409),
        tool registry (400), autonomy level (409) and approval (409) ->
        (5) state preconditions (409).  Refusals at (4)/(5) snapshot the
        idempotency key so a retry replays the refusal instead of re-deciding;
        kill-switch and unknown-action rejections do NOT consume the key.
        """
        try:
            store = _store()
            try:
                # (2) §12: unknown incident ids are never substituted.
                incident = store.get_incident(iid)
                if incident is None:
                    return _incident_not_found(iid)

                # (3) §12: idempotency BEFORE state checks - a duplicate key
                # replays the original outcome (executed OR refused) and never
                # applies the side effect twice.
                existing = store.find_action_by_idempotency_key(body.idempotency_key)
                if existing is not None:
                    store.record_event(
                        iid,
                        "action_replayed",
                        actor=body.actor,
                        role="operator",
                        entity_id=iid,
                        note=(
                            f"duplicate idempotency key {body.idempotency_key!r}; "
                            f"the original outcome of {existing['action']!r} was "
                            f"returned without re-executing anything"
                        ),
                    )
                    return {
                        "status": "action_replayed",
                        "replayed": True,
                        "incident_id": iid,
                        "idempotency_key": body.idempotency_key,
                        "action": existing["action"],
                        "original": existing["result"],
                    }

                # (4) kill switch: L0 refuses every agent mutation.
                platform_level = _autonomy_level(store)
                if platform_level == "L0":
                    return _refused(
                        store,
                        iid,
                        409,
                        "kill_switch_engaged",
                        "the kill switch (L0) is engaged; the agent may not act",
                        "kill_switch",
                        "kill switch (L0) engaged",
                        detail={"autonomy_level": "L0"},
                        actor=body.actor,
                    )

                # (4) tool guard: only registry actions exist on this route.
                spec = _ACTION_REGISTRY.get(body.action)
                if spec is None:
                    return _refused(
                        store,
                        iid,
                        400,
                        "unknown_action",
                        f"action {body.action!r} is not a known incident action",
                        "tool",
                        f"unknown action {body.action!r}",
                        detail={"action": body.action},
                        actor=body.actor,
                    )
                required_level, needs_approval = spec

                # (4) autonomy-level gate (safety chain step 7).
                if _LEVEL_ORDER[platform_level] < _LEVEL_ORDER[required_level]:
                    refusal = _refused(
                        store,
                        iid,
                        409,
                        "autonomy_level_required",
                        f"{body.action} requires autonomy {required_level}, but the "
                        f"platform is at {platform_level}; an operator must raise it",
                        "policy",
                        f"autonomy level {required_level} required",
                        detail={
                            "action": body.action,
                            "required_level": required_level,
                            "platform_level": platform_level,
                        },
                        actor=body.actor,
                    )
                    store.append_action(
                        incident_id=iid,
                        action=body.action,
                        idempotency_key=body.idempotency_key,
                        autonomy_level=platform_level,
                        status="refused",
                        actor=body.actor,
                        target=body.target,
                        note="refused: autonomy level",
                        result={"error": "autonomy_level_required"},
                    )
                    return refusal

                # (4) approval gate (safety chain step 8) - L1/L2 actions.
                if needs_approval and not body.approval:
                    store.record_event(
                        iid,
                        "approval_requested",
                        actor=body.actor,
                        role="operator",
                        entity_id=iid,
                        note=f"explicit human approval requested for {body.action!r}",
                    )
                    refusal = _refused(
                        store,
                        iid,
                        409,
                        "approval_required",
                        f"{body.action} requires explicit human approval; resend "
                        f"with approval=true or use a new idempotency key after "
                        f"approving",
                        "approval",
                        "human approval required",
                        detail={"action": body.action, "approval": False},
                        actor=body.actor,
                    )
                    store.append_action(
                        incident_id=iid,
                        action=body.action,
                        idempotency_key=body.idempotency_key,
                        autonomy_level=platform_level,
                        status="refused",
                        actor=body.actor,
                        target=body.target,
                        note="refused: human approval required",
                        result={"error": "approval_required"},
                    )
                    return refusal

                # (5) state preconditions: closed/escalated incidents are not
                # actionable (§12 step 5, after approval per the chain order).
                if incident["status"] not in _ACTIONABLE_STATUSES:
                    refusal = _refused(
                        store,
                        iid,
                        409,
                        "incident_not_actionable",
                        f"incident is {incident['status']}, not an actionable state",
                        "state",
                        f"status {incident['status']} is not actionable",
                        detail={"status": incident["status"]},
                        actor=body.actor,
                    )
                    store.append_action(
                        incident_id=iid,
                        action=body.action,
                        idempotency_key=body.idempotency_key,
                        autonomy_level=platform_level,
                        status="refused",
                        actor=body.actor,
                        target=body.target,
                        note="refused: incident not actionable",
                        result={"error": "incident_not_actionable"},
                    )
                    return refusal

                # Execute: L3-safe actions and approved L1/L2 actions only.
                # open_revert_pr PROPOSES (L1: a human confirms each step);
                # every other admissible action executes.
                outcome = "proposed" if body.action == "open_revert_pr" else "executed"
                executed = outcome == "executed"
                result = {
                    "status": outcome,
                    "executed": executed,
                    "action": body.action,
                    "target": body.target,
                    "incident_id": iid,
                    "idempotency_key": body.idempotency_key,
                    "autonomy_level": platform_level,
                    "actor": body.actor,
                    "note": body.note,
                    "effect": (
                        f"simulated {body.action} applied (idempotent, reversible)"
                        if executed
                        else f"simulated {body.action} proposal opened for human review"
                    ),
                }
                if not executed:
                    store.record_event(
                        iid,
                        "plan_proposed",
                        actor=body.actor,
                        role="operator",
                        entity_id=iid,
                        note=f"{body.action} proposed; awaiting human confirmation",
                    )
                action = store.append_action(
                    incident_id=iid,
                    action=body.action,
                    idempotency_key=body.idempotency_key,
                    autonomy_level=platform_level,
                    status=outcome,
                    actor=body.actor,
                    target=body.target,
                    note=body.note,
                    result=result,
                )
                store.record_event(
                    iid,
                    "action_executed",
                    actor=body.actor,
                    role="operator",
                    entity_id=str(action.get("incident_id") or iid),
                    note=f"{body.action} {outcome} ({result['effect']})",
                    before_value=incident["status"],
                    after_value="VERIFYING",
                )
                # Remediation happened: the incident moves to VERIFYING with a
                # recorded verification so a human may close it (§5/M).
                updated = store.update_incident_status(
                    iid,
                    "VERIFYING",
                    verification=f"{body.action} {outcome} by {body.actor}; "
                    "awaiting the verification hold before human closure",
                )
                result["incident_status"] = (updated or {}).get("status")
                return result
            finally:
                store.close()
        except Exception as exc:  # noqa: BLE001 - storage outage, not a crash
            return _error_response(
                503,
                "storage_unavailable",
                "the action could not be recorded",
                f"{type(exc).__name__}: {exc}",
            )

    @app.post("/incidents/{iid}/close", tags=["incidents"])
    def close_incident_endpoint(iid: str, body: CloseRequest) -> Any:
        """Human-only closure, exclusively from VERIFYING with a verification.

        Refused with 409 (and an ``action_refused`` event) unless the incident
        is VERIFYING AND carries a recorded verification AND the closing
        operator supplies one; records ``recovery_verified`` +
        ``incident_resolved``.  Refused at L0 like every mutation.
        """
        try:
            store = _store()
            try:
                incident = store.get_incident(iid)
                if incident is None:
                    return _incident_not_found(iid)

                if _autonomy_level(store) == "L0":
                    return _refused(
                        store,
                        iid,
                        409,
                        "kill_switch_engaged",
                        "the kill switch (L0) is engaged; closure must wait for "
                        "autonomy to be restored",
                        "kill_switch",
                        "kill switch (L0) engaged",
                        detail={"autonomy_level": "L0"},
                        actor=body.actor,
                    )

                if (
                    incident["status"] != "VERIFYING"
                    or not (incident.get("verification") or "").strip()
                ):
                    return _refused(
                        store,
                        iid,
                        409,
                        "closure_refused",
                        "closure is human-only and requires the incident to be "
                        "VERIFYING with a recorded verification",
                        "closure",
                        f"status {incident['status']!r} is not closable",
                        detail={
                            "status": incident["status"],
                            "verification_recorded": bool(
                                (incident.get("verification") or "").strip()
                            ),
                        },
                        actor=body.actor,
                    )

                if not (body.verification or "").strip():
                    return _refused(
                        store,
                        iid,
                        409,
                        "closure_refused",
                        "a human verification note is required to close",
                        "closure",
                        "empty verification note",
                        detail={"verification": None},
                        actor=body.actor,
                    )

                closed = store.close_incident(
                    iid,
                    verification=body.verification.strip(),
                    actor=body.actor,
                    role="operator",
                    note=body.note or "closed by a human operator",
                )
                if closed is None:  # pragma: no cover - rechecked above
                    return _incident_not_found(iid)
                return {"status": "resolved", "incident": closed}
            finally:
                store.close()
        except Exception as exc:  # noqa: BLE001 - storage outage, not a crash
            return _error_response(
                503,
                "storage_unavailable",
                "the incident could not be closed",
                f"{type(exc).__name__}: {exc}",
            )

    @app.get("/incidents/{iid}/history", tags=["incidents"])
    def incident_history_endpoint(iid: str) -> Any:
        """The §9 event log for one incident, oldest first.  L0-safe."""
        try:
            store = _store()
            try:
                incident = store.get_incident(iid)
                if incident is None:
                    return _incident_not_found(iid)
                return store.list_incident_events(iid)
            finally:
                store.close()
        except Exception as exc:  # noqa: BLE001 - storage outage, not a crash
            return _error_response(
                503,
                "storage_unavailable",
                "the SQLite incident store could not be read",
                f"{type(exc).__name__}: {exc}",
            )

    # ------------------------------------------------------------------ autonomy / kill switch
    @app.get("/api/autonomy", tags=["system"])
    def get_autonomy() -> dict[str, Any]:
        """Current platform autonomy level; ``L0`` means the kill switch is on."""
        try:
            store = _store()
            try:
                level = _autonomy_level(store)
            finally:
                store.close()
        except Exception as exc:  # noqa: BLE001 - storage outage, not a crash
            return _error_response(
                503,
                "storage_unavailable",
                "the autonomy state could not be read",
                f"{type(exc).__name__}: {exc}",
            )
        return {"level": level, "kill_switch": level == "L0"}

    @app.post("/api/autonomy", tags=["system"])
    def set_autonomy(body: AutonomyRequest) -> dict[str, Any]:
        """Set the platform autonomy level (DB-backed, shared across instances).

        Always allowed - including FROM L0 - because this is the operator
        override that restores the agent after a kill.
        """
        try:
            store = _store()
            try:
                store.set_platform_state(_AUTONOMY_STATE_KEY, body.level)
            finally:
                store.close()
        except Exception as exc:  # noqa: BLE001 - storage outage, not a crash
            return _error_response(
                503,
                "storage_unavailable",
                "the autonomy state could not be written",
                f"{type(exc).__name__}: {exc}",
            )
        return {"level": body.level, "kill_switch": body.level == "L0"}

    return app


app = create_app()


if __name__ == "__main__":  # pragma: no cover - manual dev server
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
