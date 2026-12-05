"""End-to-end scenario runner for the Person 3 (backend & agent) lane.

Pipeline
--------
``load fixture -> observe -> query rollback history -> attribute -> decide ->
correlate evidence -> score confidence -> brief (detective) -> persist``.  The
runner is deliberately framework-free: it uses the SQLite history adapter and
the safe summariser directly, so the same function can back a FastAPI
endpoint, a CLI or a background worker.

Integration rules
-----------------
* **Core is preferred, fallback is a safety net.** When the ``core`` package
  exposes ``analyze_incident`` (``core.analyze_incident`` /
  ``core.engine.analyze_incident``), its verified 7-field decision - status,
  SLI, breach flag, root cause, safety reason, narrative - is merged over the
  deterministic fallback, and the rollback history recorded in this platform's
  store is passed in so the engine's repeat-fix guard can fire. Legacy
  candidate names (``analyze_scenario``/``run_scenario``) are still tried for
  compatibility; while ``core`` is unimplemented the fallback still returns
  every AGENTS output field, and ``NO_DATA`` stays reserved for fixtures that
  are genuinely absent, unreadable or unmeasurable by both paths.
* **No hard-coded outcomes per scenario ID.** The fallback derives the SLI from the
  fixture's own request observations and the cause from its own change records.
* **Failures never crash the caller.** Missing/malformed fixtures and storage
  errors produce a ``NO_DATA`` decision with a recorded reason.
* **Rollback guard.** A ``(service, field)`` pair rolled back within the store's
  look-back window forces status ``HELD`` so another automated change cannot loop.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import sys
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_FIXTURES_DIR = _REPO_ROOT / "fixtures"
_SAFE_SCENARIO_ID = re.compile(r"^[A-Za-z0-9_-]{1,16}$")

SLO_OBJECTIVE = 0.999
"""Default SLO objective assumed when a fixture does not carry one."""
LOW_TRAFFIC_MIN_ATTEMPTS = 100
"""Below this many first attempts the indicator is reported but not conclusive."""
AUTONOMY_LEVEL = "L1"
"""Suggest-only: the worker never executes remediation on its own."""
ROLLBACK_HISTORY_WINDOW = timedelta(hours=24)
"""How far back recorded rollbacks are fed to the engine's repeat-fix guard.

Matches the store's default repeat window by design (see
``adapters.sqlite_store.REPEAT_WINDOW_DEFAULT``); the store itself is owned
by another lane and is not widened here.
"""

_CORE_CANDIDATES = (
    ("core", "analyze_incident"),
    ("core.engine", "analyze_incident"),
    ("core", "analyze_scenario"),
    ("core", "run_scenario"),
    ("core.pipeline", "analyze_scenario"),
)


# --------------------------------------------------------------------------- fixture
def _candidate_paths(scenario_id: str) -> list[Path]:
    """Return supported fixture locations for ``scenario_id``.

    AGENTS §17 errata take precedence, so the corrected fixture is preferred when
    one exists; the shipped Part I ``scenario-{id}.compact.json`` remains a fallback.
    The agentic fault set has no ``scenario-R`` file of its own - it IS the
    fixture for that scenario letter, and the engine handles its format natively
    (guardrail replay), so it is tried last for that id only.
    """
    paths = [
        _FIXTURES_DIR / "corrected" / f"scenario-{scenario_id}.compact.json",
        _FIXTURES_DIR / f"scenario-{scenario_id}.compact.json",
        _FIXTURES_DIR / f"scenario-{scenario_id}.json",
        _FIXTURES_DIR / "advanced" / f"scenario-{scenario_id}.json",
        _FIXTURES_DIR / "advanced" / "variants" / f"{scenario_id}.json",
    ]
    if scenario_id.strip().upper() == "R":
        paths.append(_FIXTURES_DIR / "agentic" / "llm-faults.json")
    return paths


def load_fixture(
    scenario_id: str,
) -> tuple[dict[str, Any] | None, Path | None, str | None]:
    """Load a scenario fixture, returning ``(fixture, path, error_reason)``.

    Missing, unreadable, malformed and non-object JSON files are reported as a
    reason instead of raising, so callers always get a usable decision.
    """
    if not isinstance(scenario_id, str) or not _SAFE_SCENARIO_ID.match(
        scenario_id.strip()
    ):
        return None, None, "scenario_id must be 1-16 letters, digits, '_' or '-'"
    safe_id = scenario_id.strip()

    for path in _candidate_paths(safe_id):
        if not path.is_file():
            continue
        try:
            with path.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            return None, path, f"fixture could not be parsed: {type(exc).__name__}"
        if not isinstance(payload, dict):
            return None, path, "fixture root must be a JSON object"
        return payload, path, None
    return None, None, f"no fixture found for scenario {safe_id!r}"


# --------------------------------------------------------------------------- maths
def _text(value: Any, limit: int = 240) -> str | None:
    """Return a single-line string or ``None`` when the value is empty."""
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    if not text:
        return None
    return text[: limit - 1] + "\u2026" if len(text) > limit else text


def _as_bool(value: Any) -> bool:
    """Interpret JSON booleans and common string spellings."""
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y"}


def _cell(row: Any, index: Mapping[str, int], name: str, default: Any = None) -> Any:
    """Read ``row[position]`` for a column name, tolerating short or odd rows."""
    position = index.get(name)
    if position is None or not isinstance(row, (list, tuple)):
        return default
    if position >= len(row):
        return default
    return row[position]


def compute_stats(fixture: Mapping[str, Any]) -> dict[str, Any]:
    """Derive attempt counts and first-attempt success ratios from the fixture.

    Raises:
        ValueError: When the fixture has no usable ``request_observations`` block.
    """
    observations = fixture.get("request_observations")
    if not isinstance(observations, Mapping):
        raise TypeError("fixture has no request_observations block")
    columns = observations.get("columns")
    rows = observations.get("rows")
    if not isinstance(columns, list) or not isinstance(rows, list) or not rows:
        raise ValueError("request_observations needs non-empty columns and rows")

    index = {str(name): position for position, name in enumerate(columns)}
    if "outcome" not in index:
        raise ValueError("request_observations is missing the 'outcome' column")

    total = errors = 0
    stable_total = stable_errors = 0
    canary_total = canary_errors = 0
    kept_total = kept_errors = attempt_total = attempt_errors = 0
    excluded: dict[str, int] = {
        "canary-route": 0,
        "mesh-local-rate-limit": 0,
        "retried-attempt": 0,
    }
    for row in rows:
        failed = str(_cell(row, index, "outcome", "")).strip().lower() == "error"
        is_canary = _as_bool(_cell(row, index, "is_canary", False))
        mesh_rejected = _as_bool(_cell(row, index, "mesh_rejected", False))
        attempt = _cell(row, index, "attempt_number", 1)
        retried = attempt is not None and str(attempt).strip() not in {"1", "1.0"}

        # Attempt basis (all attempts of non-canary, non-mesh requests) for
        # the retry-amplification view.
        if not is_canary and not mesh_rejected:
            attempt_total += 1
            attempt_errors += int(failed)

        # Same rule order as core/health_check.EDGE_EXCLUSIONS: a row removed
        # by any rule is NOT part of the user-visible SLI, but every rule
        # keeps its count so the UI can show what was excluded and why.
        if is_canary:
            excluded["canary-route"] += 1
        elif mesh_rejected:
            excluded["mesh-local-rate-limit"] += 1
        elif retried:
            excluded["retried-attempt"] += 1
        else:
            kept_total += 1
            kept_errors += int(failed)

        if retried:
            continue  # first-attempt (logical request) totals below
        total += 1
        errors += int(failed)
        if is_canary:
            canary_total += 1
            canary_errors += int(failed)
        else:
            stable_total += 1
            stable_errors += int(failed)

    if total == 0:
        raise ValueError("request_observations has no first attempts")

    if stable_total:
        customer_sli = (stable_total - stable_errors) / stable_total
        sli_scope = "stable"
    else:
        customer_sli = (total - errors) / total
        sli_scope = "all"

    canary_health: dict[str, Any] | None = None
    if canary_total:
        canary_health = {
            "attempts": canary_total,
            "error_rate": canary_errors / canary_total,
            "shed_rate": canary_total / total,
        }

    return {
        "attempts": total,
        "errors": errors,
        "customer_sli": customer_sli,
        "sli_scope": sli_scope,
        "stable_attempts": stable_total,
        "stable_errors": stable_errors,
        "canary_attempts": canary_total,
        "canary_errors": canary_errors,
        "canary_health": canary_health,
        "low_traffic": total < LOW_TRAFFIC_MIN_ATTEMPTS,
        # Kept (user-visible) basis after the engine's exclusion rules, plus
        # per-rule counts and the all-rows attempt basis, so the API contract
        # can describe exactly which traffic the SLI excluded.
        "kept_total": kept_total,
        "kept_errors": kept_errors,
        "excluded": excluded,
        "attempt_total": attempt_total,
        "attempt_errors": attempt_errors,
    }


# --------------------------------------------------------------------------- attribution
def _revision_time(revision: Mapping[str, Any]) -> float:
    """Sort key for change records; unparsable timestamps sort first."""
    raw = revision.get("committed_at") or revision.get("merged_at") or ""
    try:
        return datetime.fromisoformat(str(raw)).timestamp()
    except ValueError:
        return 0.0


def latest_revision(fixture: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Return the most recently committed change record, if any."""
    revisions = fixture.get("config_revisions")
    if not isinstance(revisions, list):
        return None
    candidates = [item for item in revisions if isinstance(item, Mapping)]
    return max(candidates, key=_revision_time) if candidates else None


def describe_revision(revision: Mapping[str, Any]) -> str | None:
    """Describe a change record without claiming a mechanism it does not prove."""
    target = _text(revision.get("object_name")) or _text(revision.get("object_kind"))
    field = _text(revision.get("field"))
    if target is None and field is None:
        return None
    previous = _text(revision.get("previous_value"), 60)
    current = _text(revision.get("current_value"), 60)
    subject = " ".join(part for part in (target, field) if part)
    if previous is not None and current is not None:
        return f"{subject} changed from {previous} to {current}"
    return f"{subject} changed"


def change_cause_from_events(fixture: Mapping[str, Any]) -> str | None:
    """Derive a descriptive cause from ``change_events`` when there is no
    ``config_revisions`` block (new scenarios may ship counters + change
    events only).

    Reads only ``git``-source events (a gitops sync or feature flag flip is a
    delivery mechanism, not the cause), prefers the most recent one by the
    event's own timestamp string, and never raises on junk shapes.
    """
    revision = latest_revision(fixture)
    if revision is not None:
        described = describe_revision(revision)
        if described is not None:
            return described
    latest_at: str | None = None
    cause: str | None = None
    events = fixture.get("change_events")
    if not isinstance(events, list):
        return None
    for event in events:
        if not isinstance(event, Mapping) or event.get("source") != "git":
            continue
        at = _text(event.get("at"), 48) or ""
        if latest_at is not None and at < latest_at:
            continue
        latest_at = at
        subject = " ".join(
            part
            for part in (_text(event.get("path"), 80), _text(event.get("field")))
            if part
        )
        previous = _text(event.get("previous"), 48)
        current = _text(event.get("current"), 48)
        commit = _text(event.get("sha"), 20)
        if subject and previous and current:
            cause = f"{subject} changed from {previous} to {current}"
        elif subject:
            cause = f"{subject} changed"
        else:
            cause = None
        if cause and commit:
            cause += f" in commit {commit}"
    return cause


# --------------------------------------------------------------------------- decision
def _base_decision(
    scenario_id: str, fixture: Mapping[str, Any], stats: Mapping[str, Any]
) -> dict[str, Any]:
    """Build the deterministic fallback decision from fixture data alone."""
    revision = latest_revision(fixture)
    service = _text(revision.get("object_name")) if revision else None
    field = _text(revision.get("field")) if revision else None
    root_cause = describe_revision(revision) if revision else None

    if stats["low_traffic"]:
        status = "OBSERVING"
        safety_reason = (
            "Low-traffic window: fewer than "
            f"{LOW_TRAFFIC_MIN_ATTEMPTS} first attempts, so the indicator is "
            "reported but not conclusive."
        )
    elif stats["customer_sli"] < SLO_OBJECTIVE:
        status = "BREACHING"
        safety_reason = ""
    else:
        status = "HEALTHY"
        safety_reason = ""
        canary = stats.get("canary_health")
        if canary and canary["error_rate"] > (1.0 - SLO_OBJECTIVE):
            root_cause = (
                f"failing canary traffic ({canary['error_rate']:.1%} error) "
                "while stable traffic stays within the objective"
            )

    return {
        "scenario_id": scenario_id,
        "status": status,
        "real_customer_sli": round(float(stats["customer_sli"]), 6),
        "slo_breached": status == "BREACHING",
        "root_cause": root_cause,
        "safety_reason": safety_reason,
        "service": service,
        "field": field,
        "details": {
            "title": _text(fixture.get("title"), 120),
            "window": fixture.get("window"),
            "slo_objective": SLO_OBJECTIVE,
            "sli_method": "first-attempt success ratio",
            "sli_scope": stats["sli_scope"],
            "attempts": stats["attempts"],
            "errors": stats["errors"],
            "canary_health": stats.get("canary_health"),
            "kept_total": stats.get("kept_total"),
            "kept_errors": stats.get("kept_errors"),
            "excluded": stats.get("excluded"),
            "attempt_total": stats.get("attempt_total"),
            "attempt_errors": stats.get("attempt_errors"),
            "low_traffic": stats["low_traffic"],
            "autonomy_level": AUTONOMY_LEVEL,
        },
    }


def _no_data_decision(scenario_id: str, reason: str) -> dict[str, Any]:
    """Decision used when a fixture cannot be loaded or understood."""
    return {
        "scenario_id": scenario_id,
        "status": "NO_DATA",
        "real_customer_sli": None,
        "slo_breached": False,
        "root_cause": None,
        "safety_reason": reason,
        "service": None,
        "field": None,
        "details": {
            "autonomy_level": AUTONOMY_LEVEL,
            "sli_method": "unavailable",
            "low_traffic": True,
        },
    }


def _merge_core(
    decision: dict[str, Any], core_output: Mapping[str, Any], scenario_id: str
) -> dict[str, Any]:
    """Overlay the engine's 7-field decision while keeping runner-owned identity.

    ``root_cause`` is taken verbatim - a ``None`` from the engine is an
    explicit cause decline and must REPLACE the fallback's guess so the two
    never disagree; every other engine key is copied whenever present.
    """
    merged = dict(decision)
    for key in (
        "status",
        "real_customer_sli",
        "slo_breached",
        "root_cause",
        "safety_reason",
        "ai_summary",
    ):
        if key in core_output:
            merged[key] = core_output[key]
    merged["scenario_id"] = scenario_id
    details = dict(decision.get("details") or {})
    core_details = core_output.get("details")
    if isinstance(core_details, Mapping):
        details.update(core_details)
    merged["details"] = details
    return merged


def _import_optional(module_name: str) -> Any | None:
    """Import an optional collaborator; ``None`` means it is not available."""
    try:
        return importlib.import_module(module_name)
    except Exception:  # noqa: BLE001 - core is optional and untrusted at runtime
        return None


def _invoke_optional(
    candidate: Any,
    fixture: Mapping[str, Any],
    rollback_history: list | None = None,
    extra: Mapping[str, Any] | None = None,
) -> Any | None:
    """Call a collaborator, treating any failure as 'not available'.

    ``analyze_incident`` accepts the platform's rollback history as its second
    argument and optional SLO config keyword arguments; a candidate without
    those parameters (legacy names) is retried without them.
    """
    kwargs: dict[str, Any] = dict(extra or {})
    attempts: list[tuple[list[Any], dict[str, Any]]] = []
    if rollback_history:
        attempts.append(([dict(fixture), rollback_history], kwargs))
    attempts.append(([dict(fixture)], kwargs))
    if kwargs:
        # Legacy single-argument candidates: retry without the config kwargs.
        attempts.append(([dict(fixture)], {}))
    for args, call_kwargs in attempts:
        try:
            return candidate(*args, **call_kwargs)
        except TypeError:
            continue
        except Exception:  # noqa: BLE001 - a broken core must not break the worker
            return None
    return None


def _call_core(
    fixture: Mapping[str, Any],
    rollback_history: list | None,
    *,
    objective: float | None = None,
    page_threshold: float | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Call the core engine when one is present, else return ``(None, None)``.

    ``analyze_incident`` is tried first (with the recorded rollback history so
    its repeat-fix guard can fire); the legacy ``analyze_scenario`` /
    ``run_scenario`` names remain as single-argument fallbacks. When the
    caller supplies SLO config overrides they are forwarded to candidates
    whose signature accepts them (never to legacy single-argument names).
    """
    extra: dict[str, Any] = {}
    if objective is not None:
        extra["objective"] = objective
    if page_threshold is not None:
        extra["page_threshold"] = page_threshold
    for module_name, attribute in _CORE_CANDIDATES:
        module = _import_optional(module_name)
        if module is None:
            continue
        candidate = getattr(module, attribute, None)
        if not callable(candidate):
            continue
        output = _invoke_optional(candidate, fixture, rollback_history, extra)
        if isinstance(output, Mapping) and _text(output.get("status")):
            return dict(output), f"{module_name}.{attribute}"
    return None, None


def _recent_rollback_history(
    store: Any, *, within: timedelta | None = None
) -> list[dict[str, Any]] | None:
    """Every rollback the platform recorded recently, regardless of service.

    ``SqliteStore`` (owned by another lane) exposes per-``(service, field)``
    queries only, while the engine's repeat-fix guard wants the whole recent
    history. Rather than widening that adapter, this helper opens the SAME
    database file with the stdlib :mod:`sqlite3` module and runs a single
    SELECT (it never writes). Each decoded row already carries ``field`` plus
    the recorded identity keys - exactly the shape ``core``'s safety gate
    matches on.

    Returns ``None`` whenever the history cannot be read (missing table,
    locked database, storage error); the engine then relies on its in-data
    revert evidence, exactly as if no history existed. A missing database file
    means no rollback was ever recorded and returns ``[]``.
    """
    path = getattr(store, "db_path", None)
    if getattr(store, "is_memory", False) or path is None:
        return None
    if not Path(path).is_file():
        return []
    window = ROLLBACK_HISTORY_WINDOW if within is None else within
    cutoff = (datetime.now(timezone.utc) - window).isoformat(timespec="microseconds")
    try:
        import sqlite3

        conn = sqlite3.connect(str(path), timeout=5.0)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT service, field, object_kind, object_name, outcome, "
                "note, executed_at_utc FROM rollbacks "
                "WHERE executed_at_utc >= ? AND outcome IN ('executed', 'failed') "
                "ORDER BY executed_at_utc DESC LIMIT 100",
                (cutoff,),
            ).fetchall()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - history is best-effort, never fatal
        return None
    return [dict(row) for row in rows]


# --------------------------------------------------------------------------- history
def _cause_note(root_cause: Any) -> str | None:
    """One-line cause description for history events (dict or string cause)."""
    if isinstance(root_cause, Mapping):
        parts = [str(root_cause.get("cause_type") or "attributed_cause")]
        target = (
            root_cause.get("object")
            or root_cause.get("object_name")
            or root_cause.get("service")
        )
        if target:
            parts.append(f"on {target}")
        if root_cause.get("field"):
            parts.append(f"field {root_cause.get('field')}")
        return _text(" ".join(parts), 240)
    return _text(root_cause)


def _history_events(
    decision: Mapping[str, Any], scenario_id: str, now: str, rollback_recent: bool
) -> list[dict[str, Any]]:
    """Minimal AGENTS history trail for the decision (stored UTC)."""
    sli = decision.get("real_customer_sli")
    events: list[dict[str, Any]] = [
        {
            "type": "incident_detected",
            "timestamp": now,
            "actor": "worker",
            "role": "system",
            "entity_id": scenario_id,
            "note": "scenario fixture loaded",
        },
        {
            "type": "indicator_computed",
            "timestamp": now,
            "actor": "worker",
            "role": "system",
            "entity_id": scenario_id,
            "note": f"real_customer_sli={sli}",
        },
    ]
    if decision.get("root_cause"):
        events.append(
            {
                "type": "cause_attributed",
                "timestamp": now,
                "actor": "worker",
                "role": "system",
                "entity_id": scenario_id,
                "note": _cause_note(decision.get("root_cause")),
            }
        )
    else:
        events.append(
            {
                "type": "cause_declined",
                "timestamp": now,
                "actor": "worker",
                "role": "system",
                "entity_id": scenario_id,
                "note": "no configuration change evidence in the fixture",
            }
        )
    if rollback_recent:
        events.append(
            {
                "type": "action_refused",
                "timestamp": now,
                "actor": "worker",
                "role": "guardrail",
                "entity_id": scenario_id,
                "note": _text(decision.get("safety_reason")),
            }
        )
    return events


def _trajectory(fixture_name: str, adapter: str) -> list[dict[str, str]]:
    """Step-by-step pipeline trace for the UI replay view."""
    return [
        {"stage": "Collect", "status": "done", "note": fixture_name},
        {"stage": "Observe", "status": "done", "note": "first-attempt SLI"},
        {"stage": "Correlate", "status": "done", "note": "fixture change records"},
        {"stage": "Attribute", "status": "done", "note": adapter},
        {"stage": "Decide", "status": "done", "note": AUTONOMY_LEVEL},
        {"stage": "Remediate", "status": "skipped", "note": "worker is read-only"},
        {"stage": "Verify", "status": "skipped", "note": "no action executed"},
        {"stage": "Learn", "status": "skipped", "note": "no outcome yet"},
    ]


_CORE_REFUSAL_STATUSES = frozenset(
    {
        "HOLD_FOR_HUMAN_APPROVAL",
        "ESCALATE_TO_HUMAN",
    }
)
"""Engine verdicts produced by a named guard: their safety_reason is a refusal."""


def _safety_refusals(
    decision: Mapping[str, Any], used_core: bool, rollback_recent: bool
) -> list[str]:
    """Reasons an automated action was refused, oldest fact first.

    With the engine present these are its own guard reasons (every HOLD /
    ESCALATE verdict is produced by a named guard in the safety chain); the
    fallback path keeps its rollback-loop refusal.
    """
    refusals: list[str] = []
    if used_core:
        status = str(decision.get("status") or "")
        reason = _text(decision.get("safety_reason"))
        if status.upper() in _CORE_REFUSAL_STATUSES and reason:
            refusals.append(reason)
    if rollback_recent:
        refusals.append(
            "This service and field were already rolled back within the "
            "look-back window; a human must review before another automated "
            "change."
        )
    return refusals


# --------------------------------------------------------------------------- detective
def _correlate_evidence(
    fixture: Mapping[str, Any] | None, rollback_history: list[dict[str, Any]] | None
) -> dict[str, Any]:
    """Correlated evidence bundle for AI Detective Mode (never raises)."""
    try:
        from backend.worker.detective import correlate_evidence

        return correlate_evidence(
            fixture if isinstance(fixture, Mapping) else {},
            rollback_history=rollback_history,
        )
    except Exception:  # noqa: BLE001 - detective mode must never break a run
        return {
            "title": None,
            "window": {},
            "sample": {
                "attempts": None,
                "errors": None,
                "source": None,
                "low_traffic": None,
            },
            "log_clues": [],
            "config_changes": [],
            "metric_signals": [],
            "trace_signals": {},
            "rollback_history": [],
            "first_error_at": None,
        }


def _score_confidence(
    evidence: Mapping[str, Any], decision: Mapping[str, Any]
) -> dict[str, Any]:
    """Deterministic evidence-backed confidence bar (never model-stated)."""
    try:
        from backend.worker.detective import compute_confidence

        return compute_confidence(evidence, decision)
    except Exception:  # noqa: BLE001 - the bar must exist even if scoring fails
        return {
            "percent": 0,
            "label": "LOW",
            "reasons": ["confidence scoring is unavailable for this run"],
        }


def _detective_briefing(
    decision: Mapping[str, Any],
    evidence: Mapping[str, Any],
    confidence: Mapping[str, Any],
    *,
    api_key: str | None,
    model: str | None,
) -> dict[str, Any]:
    """AI detective pass: connected dots, recommended solution, narrative.

    Uses the Gemini/Groq briefing when a key is available (per-request BYOK
    key first, server ``.env`` second) and the deterministic evidence-derived
    fallback otherwise.  The verified decision is always authoritative.
    """
    try:
        from backend.adapters import detective_briefing

        return detective_briefing(
            dict(decision),
            dict(evidence),
            dict(confidence),
            api_key=api_key,
            model=model,
        )
    except Exception:  # noqa: BLE001 - the briefing must never break a run
        status = _text(decision.get("status")) or "UNKNOWN"
        narrative = f"Scenario is currently {status}."
        cause = _cause_note(decision.get("root_cause"))
        dots = [f"Verified decision: {status}."]
        if cause:
            dots.append(f"Verified cause: {cause}.")
        if decision.get("root_cause"):
            solution = (
                "Safest next action: revert the verified configuration change "
                "after explicit human approval (the platform is suggest-only, L1)."
            )
        else:
            solution = (
                "No root cause is verified yet, so hold automated changes and "
                "escalate to a human SRE for review."
            )
        return {
            "connected_dots": dots,
            "recommended_solution": solution,
            "narrative": narrative.removeprefix("Sardar Summary: "),
            "llm_used": False,
        }


# --------------------------------------------------------------------------- public API
def run_scenario(
    scenario_id: str,
    db_path: str | None = None,
    *,
    llm_api_key: str | None = None,
    llm_model: str | None = None,
    fixture_doc: Mapping[str, Any] | None = None,
    objective: float | None = None,
    page_threshold: float | None = None,
) -> dict[str, Any]:
    """Run one scenario end to end and return the persisted decision dict.

    The engine (``core.analyze_incident``) is the primary decision maker when
    importable: its 7 fields overlay the deterministic fallback, and the
    rollback history recorded in this platform's store is passed in so the
    engine's repeat-fix guard can fire. The fallback stays as a safety net
    for a missing or broken core; ``NO_DATA`` is reserved for fixtures that
    are genuinely absent, unreadable or unmeasurable by BOTH paths.

    AI Detective Mode: the fixture's telemetry is correlated into an evidence
    bundle, the confidence bar is scored deterministically in Python, and the
    operator briefing (``ai_summary`` / ``narrative``) plus ``connected_dots``
    and ``recommended_solution`` are produced by the Gemini/Groq detective
    pass when a key is available and deterministically otherwise.

    Args:
        scenario_id: Scenario letter/identifier, e.g. ``"A"``.
        db_path: Optional SQLite path; defaults to the adapter's temp location.
        llm_api_key: Optional per-request (BYOK) key. Used only for the
            briefing request; never stored in the decision, the database or
            any log line.
        llm_model: Optional per-request model override.
        fixture_doc: Optional caller-provided fixture (the scenario-builder
            analyze path). When given it is used INSTEAD of loading a file
            from ``fixtures/``; the doc is never written to disk.
        objective: Optional SLO objective override (0 < o < 1) threaded to
            the core engine; the engine default applies when ``None``.
        page_threshold: Optional burn-rate paging threshold override; the
            engine default applies when ``None``.

    Returns:
        The decision with ``scenario_id``, ``status``, ``real_customer_sli``,
        ``slo_breached``, ``root_cause``, ``safety_reason``, ``ai_summary``,
        ``confidence``, ``connected_dots``, ``recommended_solution``,
        ``details`` and the persisted ``run_id`` (``None`` when storage failed).
    """
    if isinstance(fixture_doc, Mapping) and fixture_doc:
        fixture, fixture_path, error = (
            dict(fixture_doc),
            Path("<caller-provided>"),
            None,
        )
    else:
        fixture, fixture_path, error = load_fixture(scenario_id)
    safe_id = scenario_id.strip() if isinstance(scenario_id, str) else str(scenario_id)

    # Storage and rollback history come first: the engine's repeat-fix guard
    # needs what this platform already rolled back, and the fallback needs
    # the same store for its own hold rule.
    store = None
    storage_error: str | None = None
    rollback_history: list[dict[str, Any]] | None = None
    try:
        from adapters.sqlite_store import SqliteStore

        store = SqliteStore(db_path)
        rollback_history = _recent_rollback_history(store)
    except Exception as exc:  # noqa: BLE001 - storage outage must not lose the decision
        storage_error = f"{type(exc).__name__}: {exc}"
        store = None

    used_core = False
    stats: dict[str, Any] | None = None
    stats_error: str | None = None
    service: str | None = None
    field: str | None = None

    if fixture is None or fixture_path is None:
        decision = _no_data_decision(safe_id, error or "fixture unavailable")
        decision["details"]["fixture_path"] = None
        adapter = "none"
    else:
        try:
            stats = compute_stats(fixture)
        except (TypeError, ValueError) as exc:
            # A shape the fallback cannot measure (e.g. the agentic fault
            # set) is still handled natively by the engine; only a missing
            # engine turns it into NO_DATA.
            stats_error = str(exc)

        core_output, core_adapter = _call_core(
            fixture,
            rollback_history,
            objective=objective,
            page_threshold=page_threshold,
        )
        if core_output is not None:
            used_core = True
            adapter = core_adapter or "core"
            if stats is None:
                base = _no_data_decision(
                    safe_id, stats_error or "fallback measurement unavailable"
                )
                fallback_service = fallback_field = None
            else:
                base = _base_decision(safe_id, fixture, stats)
                fallback_service = base.pop("service", None)
                fallback_field = base.pop("field", None)
            decision = _merge_core(base, core_output, safe_id)
            decision["details"]["fixture_path"] = str(fixture_path)
            cause = decision.get("root_cause")
            if isinstance(cause, Mapping):
                service = _text(cause.get("service")) or _text(cause.get("object_name"))
                field = _text(cause.get("field"))
            else:
                service, field = fallback_service, fallback_field
        elif stats is None:
            decision = _no_data_decision(
                safe_id, stats_error or "fixture not measurable"
            )
            decision["details"]["fixture_path"] = str(fixture_path)
            adapter = "none"
            # Zero-hardcoding graceful degradation: a counter/log-only fixture
            # the fallback cannot measure still reports its own change
            # evidence so attribution and the confidence bar have something
            # honest to work with (the status stays NO_DATA: no usable SLI).
            change_cause = change_cause_from_events(fixture)
            if change_cause:
                decision["root_cause"] = change_cause
                decision["details"]["change_cause_note"] = change_cause
        else:
            decision = _base_decision(safe_id, fixture, stats)
            decision["details"]["fixture_path"] = str(fixture_path)
            adapter = "fallback"
            service = decision.pop("service", None)
            field = decision.pop("field", None)

    rollback_recent = False
    if store is not None and service and field:
        try:
            rollback_recent = bool(store.was_rolled_back_recently(service, field))
        except Exception as exc:  # noqa: BLE001 - report, never crash the caller
            storage_error = f"{type(exc).__name__}: {exc}"

    if rollback_recent and not used_core:
        # Fallback safety net (engine absent): never loop another rollback.
        decision["status"] = "HELD"
        decision["safety_reason"] = (
            "This service and field were already rolled back within the look-back "
            "window; a human must review before another automated change."
        )
    # With the engine present its verdict stands: the same store history was
    # already evaluated by the engine's repeat-fix guard, so the fact is
    # recorded in safety_refusals/history instead of overriding the status.

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    engine_narrative = _text(decision.get("ai_summary")) or None
    # AI Detective Mode: correlate the fixture's telemetry into an evidence
    # bundle, score the confidence bar deterministically in Python (never from
    # a model), and produce the operator briefing.  The briefing's narrative
    # is the §7 contract's ``ai_summary``/``narrative``: the Gemini/Groq
    # detective pass when a key is configured (per-request BYOK key first),
    # the deterministic evidence-derived briefing otherwise.  The core
    # engine's own narrative is never lost - it is kept verbatim in
    # ``details["narrative"]`` below - and the summariser's guardrails
    # (verified status prefix, closure-claim stripping) still win over
    # anything the model says.
    evidence = _correlate_evidence(fixture, rollback_history)
    confidence = _score_confidence(evidence, decision)
    briefing = _detective_briefing(
        decision,
        evidence,
        confidence,
        api_key=llm_api_key,
        model=llm_model,
    )
    narrative_text = briefing.get("narrative")
    if not isinstance(narrative_text, str) or not narrative_text.strip():
        narrative_text = (
            "The incident decision has been recorded; the briefing is unavailable."
        )
    decision["ai_summary"] = "Sardar Summary: " + narrative_text.strip()
    decision["confidence"] = confidence
    decision["connected_dots"] = (
        briefing.get("connected_dots")
        if isinstance(briefing.get("connected_dots"), list)
        else []
    )
    decision["recommended_solution"] = (
        briefing.get("recommended_solution")
        if isinstance(briefing.get("recommended_solution"), str)
        else ""
    )
    # Honest LLM provenance (B2): "llm" when the provider pass produced the
    # briefing, "rules_fallback" with a one-line, secret-free reason when no
    # supported key is configured or the provider call failed.
    decision["llm_mode"] = (
        briefing.get("llm_mode")
        if isinstance(briefing.get("llm_mode"), str)
        else "rules_fallback"
    )
    decision["llm_reason"] = (
        briefing.get("llm_reason")
        if isinstance(briefing.get("llm_reason"), str)
        else ""
    )

    details = dict(decision.get("details") or {})
    if used_core and stats is not None:
        # The engine's SLI excludes canary/mesh/retry traffic; relabel the
        # method so the api's sli block never misdescribes the merged value.
        details["sli_method"] = "engine: exclusion-applied user-visible SLI"
    details.update(
        {
            "adapter": adapter,
            "rollback_recent": rollback_recent,
            "storage_error": storage_error,
            "narrative": engine_narrative or decision["ai_summary"],
            "history": _history_events(decision, safe_id, now, rollback_recent),
            "trajectory": _trajectory(
                fixture_path.name if fixture_path else "unavailable", adapter
            ),
            "safety_refusals": _safety_refusals(decision, used_core, rollback_recent),
        }
    )
    decision["details"] = details

    run_id: int | None = None
    if store is not None:
        try:
            run_id = store.save_run(decision, service=service, field=field)
        except Exception as exc:  # noqa: BLE001 - report, never crash the caller
            storage_error = f"{type(exc).__name__}: {exc}"
            decision["details"]["storage_error"] = storage_error
        finally:
            store.close()
    decision["run_id"] = run_id
    return decision


# --------------------------------------------------------------------------- self-test
def _check_result(result: Mapping[str, Any]) -> bool:
    """Return whether a runner result satisfies the AGENTS decision contract."""
    required = (
        "scenario_id",
        "status",
        "real_customer_sli",
        "slo_breached",
        "root_cause",
        "safety_reason",
        "ai_summary",
        "confidence",
        "connected_dots",
        "recommended_solution",
        "details",
        "run_id",
    )
    if any(key not in result for key in required):
        return False
    if not isinstance(result["status"], str) or not result["status"]:
        return False
    if not isinstance(result["ai_summary"], str) or not result["ai_summary"]:
        return False
    confidence = result["confidence"]
    if not isinstance(confidence, dict):
        return False
    percent = confidence.get("percent")
    if not isinstance(percent, int) or not 0 <= percent <= 100:
        return False
    if confidence.get("label") not in {"HIGH", "MEDIUM", "LOW"}:
        return False
    if not isinstance(confidence.get("reasons"), list) or not confidence["reasons"]:
        return False
    if not isinstance(result["connected_dots"], list) or not result["connected_dots"]:
        return False
    if (
        not isinstance(result["recommended_solution"], str)
        or not result["recommended_solution"]
    ):
        return False
    return isinstance(result["run_id"], int)


def _self_test() -> int:
    """Run scenarios A and B against a temp database and report PASS/FAIL."""
    llm_keys = ("GEMINI_API_KEY", "GROQ_API_KEY", "LLM_API_KEY")
    saved_keys = {key: os.environ.get(key) for key in llm_keys}
    for key in llm_keys:
        os.environ[key] = ""
    failures = 0
    try:
        with TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "runner.db")
            for scenario_id in ("A", "B"):
                result = run_scenario(scenario_id, db_path=db_path)
                ok = _check_result(result)
                print(
                    "PASS" if ok else "FAIL",
                    f"scenario {scenario_id}: status={result.get('status')}"
                    f" sli={result.get('real_customer_sli')}"
                    f" run_id={result.get('run_id')}",
                )
                if ok:
                    print("  summary:", result["ai_summary"])
                else:
                    failures += 1

            missing = run_scenario("ZZZ_MISSING", db_path=db_path)
            missing_ok = missing.get("status") == "NO_DATA"
            print(
                "PASS" if missing_ok else "FAIL",
                f"missing fixture handled: status={missing.get('status')}",
            )
            failures += 0 if missing_ok else 1
    finally:
        for key, value in saved_keys.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    print("self-test:", "OK" if failures == 0 else f"{failures} failure(s)")
    return 0 if failures == 0 else 1


if __name__ == "__main__":  # pragma: no cover - manual self-test
    raise SystemExit(_self_test())
