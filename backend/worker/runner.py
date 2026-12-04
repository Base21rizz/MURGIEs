"""End-to-end scenario runner for the Person 3 (backend & agent) lane.

Pipeline
--------
``load fixture -> observe -> query rollback history -> attribute -> decide ->
summarise -> persist``.  The runner is deliberately framework-free: it uses the
SQLite history adapter and the safe summariser directly, so the same function can
back a FastAPI endpoint, a CLI or a background worker.

Integration rules
-----------------
* **Core is optional.** If Person 1's ``core`` package exposes
  ``analyze_scenario``/``run_scenario`` (or ``core.pipeline.analyze_scenario``),
  its verified decision is merged over the deterministic fallback.  While ``core``
  is unimplemented the fallback still returns every AGENTS output field.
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
from datetime import UTC, datetime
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

_CORE_CANDIDATES = (
    ("core", "analyze_scenario"),
    ("core", "run_scenario"),
    ("core.pipeline", "analyze_scenario"),
)


# --------------------------------------------------------------------------- fixture
def _candidate_paths(scenario_id: str) -> list[Path]:
    """Return supported fixture locations for ``scenario_id``.

    AGENTS §17 errata take precedence, so the corrected fixture is preferred when
    one exists; the shipped Part I ``scenario-{id}.compact.json`` remains a fallback.
    """
    return [
        _FIXTURES_DIR / "corrected" / f"scenario-{scenario_id}.compact.json",
        _FIXTURES_DIR / f"scenario-{scenario_id}.compact.json",
        _FIXTURES_DIR / "advanced" / f"scenario-{scenario_id}.json",
        _FIXTURES_DIR / "advanced" / "variants" / f"{scenario_id}.json",
    ]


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
    for row in rows:
        attempt = _cell(row, index, "attempt_number", 1)
        if attempt is not None and str(attempt).strip() not in {"1", "1.0"}:
            continue
        failed = str(_cell(row, index, "outcome", "")).strip().lower() == "error"
        is_canary = _as_bool(_cell(row, index, "is_canary", False))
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
    """Overlay a core-provided decision while keeping runner-owned identity."""
    merged = dict(decision)
    for key in (
        "status",
        "real_customer_sli",
        "slo_breached",
        "root_cause",
        "safety_reason",
    ):
        if key in core_output and core_output[key] is not None:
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


def _invoke_optional(candidate: Any, fixture: Mapping[str, Any]) -> Any | None:
    """Call a collaborator, treating any failure as 'not available'."""
    try:
        return candidate(dict(fixture))
    except Exception:  # noqa: BLE001 - a broken core must not break the worker
        return None


def _call_core(fixture: Mapping[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Call Person 1's core adapter when one is present, else return ``(None, None)``."""
    for module_name, attribute in _CORE_CANDIDATES:
        module = _import_optional(module_name)
        if module is None:
            continue
        candidate = getattr(module, attribute, None)
        if not callable(candidate):
            continue
        output = _invoke_optional(candidate, fixture)
        if isinstance(output, Mapping) and _text(output.get("status")):
            return dict(output), f"{module_name}.{attribute}"
    return None, None


# --------------------------------------------------------------------------- history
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
                "note": _text(decision.get("root_cause")),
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


# --------------------------------------------------------------------------- public API
def run_scenario(scenario_id: str, db_path: str | None = None) -> dict[str, Any]:
    """Run one scenario end to end and return the persisted decision dict.

    Args:
        scenario_id: Scenario letter/identifier, e.g. ``"A"``.
        db_path: Optional SQLite path; defaults to the adapter's temp location.

    Returns:
        The decision with ``scenario_id``, ``status``, ``real_customer_sli``,
        ``slo_breached``, ``root_cause``, ``safety_reason``, ``ai_summary``,
        ``details`` and the persisted ``run_id`` (``None`` when storage failed).
    """
    fixture, fixture_path, error = load_fixture(scenario_id)
    safe_id = scenario_id.strip() if isinstance(scenario_id, str) else str(scenario_id)

    if fixture is None or fixture_path is None:
        decision = _no_data_decision(safe_id, error or "fixture unavailable")
        decision["details"]["fixture_path"] = None
        adapter = "none"
        rollback_recent = False
        service = field = None
    else:
        try:
            stats = compute_stats(fixture)
        except (TypeError, ValueError) as exc:
            decision = _no_data_decision(safe_id, str(exc))
            decision["details"]["fixture_path"] = str(fixture_path)
            adapter = "none"
            rollback_recent = False
            service = field = None
        else:
            decision = _base_decision(safe_id, fixture, stats)
            decision["details"]["fixture_path"] = str(fixture_path)
            adapter = "fallback"
            service = decision.pop("service", None)
            field = decision.pop("field", None)

            core_output, core_adapter = _call_core(fixture)
            if core_output is not None:
                decision = _merge_core(decision, core_output, safe_id)
                decision["details"]["fixture_path"] = str(fixture_path)
                adapter = core_adapter or "core"

            rollback_recent = False

    store = None
    storage_error: str | None = None
    try:
        from backend.adapters.sqlite_store import SqliteStore

        store = SqliteStore(db_path)
        if service and field:
            rollback_recent = bool(store.was_rolled_back_recently(service, field))
    except Exception as exc:  # noqa: BLE001 - storage outage must not lose the decision
        storage_error = f"{type(exc).__name__}: {exc}"
        store = None

    if rollback_recent:
        decision["status"] = "HELD"
        decision["safety_reason"] = (
            "This service and field were already rolled back within the look-back "
            "window; a human must review before another automated change."
        )

    now = datetime.now(UTC).isoformat(timespec="seconds")
    raw_telemetry = {
        "title": fixture.get("title") if fixture else None,
        "errata": fixture.get("errata") if fixture else None,
        "log_lines": fixture.get("log_lines") if fixture else None,
        "config_revisions": fixture.get("config_revisions") if fixture else None,
    }
    from backend.adapters import summarize_incident

    decision["ai_summary"] = summarize_incident(decision, raw_telemetry)

    details = dict(decision.get("details") or {})
    details.update(
        {
            "adapter": adapter,
            "rollback_recent": rollback_recent,
            "storage_error": storage_error,
            "narrative": decision["ai_summary"],
            "history": _history_events(decision, safe_id, now, rollback_recent),
            "trajectory": _trajectory(
                fixture_path.name if fixture_path else "unavailable", adapter
            ),
            "safety_refusals": ([decision["safety_reason"]] if rollback_recent else []),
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
        "details",
        "run_id",
    )
    if any(key not in result for key in required):
        return False
    if not isinstance(result["status"], str) or not result["status"]:
        return False
    if not isinstance(result["ai_summary"], str) or not result["ai_summary"]:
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
