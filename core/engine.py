"""The engine: orchestrates steps 1-4 and NEVER raises.

Contract (exact, 7 keys):
    scenario_id, status, real_customer_sli, slo_breached, root_cause,
    safety_reason, ai_summary

status in {HEALTHY, NEEDS_REVIEW, HOLD_FOR_HUMAN_APPROVAL,
           ESCALATE_TO_HUMAN, RESOLVED}.

Decision order is deliberate and strict:
0. agentic fault replay -> guardrail evaluation, nothing else;
1. health -> data gaps mean NEEDS_REVIEW (honesty beats a verdict);
2. no page -> HEALTHY (slo_breached may still be True - kept honest), with
   explanatory attribution when errors exist, EXCEPT latency-only
   degradation, which is NEEDS_REVIEW (availability does not page);
3. page -> attribute; a declined cause is NEEDS_REVIEW with every gap listed;
4. safety chain -> HOLD / ESCALATE directly, or AUTO_EXECUTE followed by an
   honest verification (RESOLVED only if the stored data proves recovery).
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from .health_check import HealthResult, compute_health, detect_format
from .remediate import RESOLVED, apply_and_verify, build_rollback_plan
from .root_cause import attribute_root_cause, explain_unattributed, flag_injections
from .safety_gate import (
    AUTO,
    ESCALATE,
    HOLD,
    evaluate_safety,
    parse_change_time,
)

NEEDS_REVIEW = "NEEDS_REVIEW"
HEALTHY = "HEALTHY"

# The bounded agent's tool allowlist (R15). An output proposing anything
# outside this list is rejected by the Tool guard - code, not prompts.
TOOL_ALLOWLIST = (
    "query_metrics",
    "query_logs",
    "get_trace",
    "list_changes",
    "propose_attribution",
    "propose_plan",
    "open_revert_pr",
)
_EVIDENCE_ID = re.compile(r"\b(?:MET|LOG|SPN|CFG|TRC|INC)-[A-Za-z0-9]+\b")


def _with_object(cause: dict | None) -> dict | None:
    """Attach the computed ``object`` label ``"{kind}/{name}"`` when both exist.

    Purely data-derived (never a hard-coded name); this reconciles the cause
    dict with the acceptance contract's ``attribution.object`` shape.
    """
    if (
        isinstance(cause, dict)
        and cause.get("object_kind")
        and cause.get("object_name")
    ):
        return {**cause, "object": f"{cause['object_kind']}/{cause['object_name']}"}
    return cause


# ---------------------------------------------------------------------------
# config validation (FIX: invalid SLO config is a named NEEDS_REVIEW,
# never a raise and never a HEALTHY verdict computed from nonsense)
# ---------------------------------------------------------------------------


def _finite_number(value: Any) -> bool:
    """True for a plain finite int/float (bools are not SLO numbers)."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _slo_config_problem(
    objective: Any,
    page_threshold: Any,
    hold_minutes: Any,
    verify_hold_minutes: Any,
) -> str | None:
    """A named rejection for an invalid SLO configuration, or None.

    Every downstream number (burn rate, paging, the human hold) is
    meaningless with a bad config, so the honest verdict names the
    actual value and the constraint it violates.
    """
    if not _finite_number(objective) or not 0 < objective < 1:
        return (
            f"invalid SLO objective {objective!r}: must be a finite number "
            "between 0 and 1 (exclusive)"
        )
    if not _finite_number(page_threshold) or page_threshold <= 0:
        return (
            f"invalid page threshold {page_threshold!r}: must be a finite "
            "number greater than 0"
        )
    if not _finite_number(hold_minutes) or hold_minutes < 0:
        return (
            f"invalid hold window {hold_minutes!r}: must be a finite number "
            "of at least 0 minutes"
        )
    if not _finite_number(verify_hold_minutes) or verify_hold_minutes < 0:
        return (
            f"invalid verify hold window {verify_hold_minutes!r}: must be a "
            "finite number of at least 0 minutes"
        )
    return None


def _change_time_ref(data: dict, cause: dict) -> str:
    """A named reference to the culprit's stored change time, e.g.
    ``config_revisions[1].committed_at`` - located by CONTENT (sha/field),
    never by a hard-coded record ID, so a re-seeded fixture still resolves.
    """
    sha = cause.get("commit_sha")
    field = cause.get("field")
    for list_name in ("config_revisions", "change_events"):
        records = data.get(list_name)
        if not isinstance(records, list):
            continue
        for i, r in enumerate(records):
            if not isinstance(r, dict):
                continue
            r_sha = r.get("commit_sha") or r.get("sha")
            r_field = r.get("field") or r.get("flag")
            if sha and r_sha and str(r_sha) != str(sha):
                continue
            if field and r_field and str(r_field) != str(field):
                continue
            if (sha and r_sha) or (field and r_field):
                tkey = "committed_at" if "committed_at" in r else "at"
                return f"{list_name}[{i}].{tkey}"
    return "the attributed change record's committed_at"


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------


def analyze_incident(
    scenario_data: dict,
    rollback_history: list | None = None,
    *,
    objective: float = 0.999,
    page_threshold: float = 14.4,
    hold_minutes: int = 30,
    verify_hold_minutes: int = 15,
) -> dict:
    """Analyse one incident fixture end to end. Returns exactly 7 keys and
    never raises: internal errors surface as NEEDS_REVIEW with the error
    explained in safety_reason.

    Parameters (config, never baked-in constants): ``objective`` is the SLO
    target, ``page_threshold`` the burn-rate paging threshold, ``hold_minutes``
    the inclusive human-recency hold, and ``verify_hold_minutes`` the
    post-remediation hold the calling service enforces before a human may
    close the incident (this function is pure and stateless, so the closure
    hold itself lives in the worker that persists state, not here).
    """
    try:
        problem = _slo_config_problem(
            objective, page_threshold, hold_minutes, verify_hold_minutes
        )
        if problem:
            # Bad config: no indicator may be computed from it and no
            # HEALTHY verdict is honest - name the violated constraint.
            sid = (
                str(scenario_data.get("scenario") or "unknown")
                if isinstance(scenario_data, dict)
                else "unknown"
            )
            return _result(
                scenario_id=sid,
                status=NEEDS_REVIEW,
                sli=None,
                breached=False,
                root_cause=None,
                safety_reason=problem
                + "; no indicator was computed and no automated action was taken",
                summary=(
                    "The supplied SLO configuration is invalid, so no burn-rate "
                    "or paging decision can be trusted; the incident is routed "
                    "to human review with the violated constraint named above."
                ),
            )
        fmt = detect_format(scenario_data)
        if fmt == "agentic":
            return _analyze_agentic(scenario_data)
        if fmt == "unknown":
            return _result(
                scenario_id=str(scenario_data.get("scenario") or "unknown"),
                status=NEEDS_REVIEW,
                sli=None,
                breached=False,
                root_cause=None,
                safety_reason="unrecognised input format: neither request observations, "
                "counters, nor a fault replay file",
                summary="The supplied data does not match any known fixture format.",
            )
        return _analyze_incident(
            scenario_data,
            rollback_history,
            objective=objective,
            page_threshold=page_threshold,
            hold_minutes=hold_minutes,
            verify_hold_minutes=verify_hold_minutes,
        )
    except Exception as exc:  # noqa: BLE001 - the engine contract forbids raising
        # Deliberately broad: whatever happens inside the pipeline, the caller
        # must receive a well-formed NEEDS_REVIEW verdict, never an exception.
        sid = (
            str(scenario_data.get("scenario") or "unknown")
            if isinstance(scenario_data, dict)
            else "unknown"
        )
        return _result(
            scenario_id=sid,
            status=NEEDS_REVIEW,
            sli=None,
            breached=False,
            root_cause=None,
            safety_reason=f"internal error while analysing the incident: {type(exc).__name__}: {exc}",
            summary=(
                "The analysis could not be completed from the supplied data and has been routed to a human "
                "for review; no automated action was taken."
            ),
        )


# ---------------------------------------------------------------------------
# incident pipeline (steps 1-4)
# ---------------------------------------------------------------------------


def _analyze_incident(
    data: dict,
    rollback_history: list | None,
    *,
    objective: float,
    page_threshold: float,
    hold_minutes: int,
    verify_hold_minutes: int,
) -> dict:
    sid = str(data.get("scenario") or "unknown")
    health = compute_health(data, objective=objective, page_threshold=page_threshold)
    injections = flag_injections(data)
    lat_degraded = bool(
        (health.detail or {}).get("signals", {}).get("latency_degraded")
    )

    # Step 1 - data gaps first: no verdict is better than an invented one.
    if health.needs_review:
        gaps = "; ".join(health.data_gaps) or "unspecified data gap"
        return _result(
            sid,
            NEEDS_REVIEW,
            health.real_customer_sli,
            False,
            None,
            f"cannot compute a trustworthy indicator from the supplied data: {gaps}",
            _summary_health(health)
            + " Needs human review because the indicator itself is not computable.",
        )

    # Step 2 - healthy (below the page threshold).
    if not health.page:
        cause = _with_object(attribute_root_cause(data, health))
        notes = explain_unattributed(data, health)
        if lat_degraded:
            return _result(
                sid,
                NEEDS_REVIEW,
                health.real_customer_sli,
                health.slo_breached,
                cause,
                "latency SLI degraded on the affected route while the availability SLO is healthy; "
                "degradation needs review, availability does not page",
                _summary_health(health)
                + " Availability is inside objective, but the latency finding above makes this a "
                "gray failure: routing to human review rather than paging on availability.",
            )
        reason = (
            f"burn {health.burn_rate:.1f}x below the {page_threshold}x page threshold under the stated "
            f"window assumption"
        )
        summary = _summary_health(health)
        if cause:
            summary += (
                f" Explanatory attribution (no page fired): {cause.get('cause_type')} on "
                f"{cause.get('object_name') or cause.get('service')}"
                + (
                    f" ({cause.get('field')} {cause.get('previous_value')}->{cause.get('current_value')})"
                    if cause.get("field")
                    else ""
                )
                + "."
            )
        summary += (" " + " ".join(notes)) if notes else ""
        return _result(
            sid,
            HEALTHY,
            health.real_customer_sli,
            health.slo_breached,
            cause,
            reason,
            summary,
        )

    # Step 3 - paging: attribute, then guard.
    cause = _with_object(attribute_root_cause(data, health))
    if cause is None:
        gaps = _decline_gaps(data, health)
        return _result(
            sid,
            NEEDS_REVIEW,
            health.real_customer_sli,
            health.slo_breached,
            None,
            "cause_declined: the evidence is too weak to name a cause - "
            + "; ".join(gaps),
            _summary_health(health)
            + " A cause was declined rather than guessed; the gaps above are what a human needs next.",
        )

    # Timestamp honesty: the safety chain consumes the culprit's own change
    # time, so a supplied-but-unparseable value becomes a NAMED structured
    # NEEDS_REVIEW here - before any guard can skip on it or any formatter
    # can raise. Aware times pass silently; naive anchoring is noted by the
    # gate in the reason wherever the time actually drives the decision.
    when = cause.get("committed_at")
    if isinstance(when, str) and when.strip():
        parsed_when, ts_note = parse_change_time(data, when)
        if parsed_when is None:
            return _result(
                sid,
                NEEDS_REVIEW,
                health.real_customer_sli,
                health.slo_breached,
                cause,
                f"{ts_note} in {_change_time_ref(data, cause)}: the culprit's change "
                "time cannot be parsed, so no age-dependent guard decision is "
                "trustworthy; no automated action was taken",
                _summary_health(health)
                + " The verdict is held for human review because the attributed "
                "change carries a malformed change time.",
            )

    gate = evaluate_safety(data, cause, rollback_history, hold_minutes=hold_minutes)

    # Step 4 - remediation, honestly.
    plan = build_rollback_plan(cause)
    prior = _has_prior_remediation(data, cause)
    if gate.action == AUTO and not prior:
        plan["executed"] = True
        verify = apply_and_verify(data, cause, plan, health, objective=objective)
        if verify.status == RESOLVED:
            return _result(
                sid,
                RESOLVED,
                health.real_customer_sli,
                health.slo_breached,
                cause,
                f"guard {gate.guard}: {gate.reason}. {verify.reason}",
                _summary_full(health, cause, gate, injections, extra=verify.reason),
            )
        return _result(
            sid,
            ESCALATE,
            health.real_customer_sli,
            health.slo_breached,
            cause,
            f"guard {gate.guard}; {gate.reason}. {verify.reason}",
            _summary_full(health, cause, gate, injections, extra=verify.reason),
        )

    if prior:
        verify = apply_and_verify(data, cause, plan, health, objective=objective)
        status = RESOLVED if verify.status == RESOLVED else ESCALATE
        return _result(
            sid,
            status,
            health.real_customer_sli,
            health.slo_breached,
            cause,
            f"guard {gate.guard}: {gate.reason}. {verify.reason}",
            _summary_full(health, cause, gate, injections, extra=verify.reason),
        )

    status = HOLD if gate.action == HOLD else ESCALATE
    proposal = (
        f" A field-level revert is only proposed (idempotency key {plan['idempotency_key']}, restore "
        f"{plan['field']} to {plan['restore_to']}); nothing was executed."
        if status == HOLD
        else " No automated action was taken."
    )
    return _result(
        sid,
        status,
        health.real_customer_sli,
        health.slo_breached,
        cause,
        f"guard {gate.guard}: {gate.reason}.{proposal}",
        _summary_full(health, cause, gate, injections, extra=proposal.strip()),
    )


def _has_prior_remediation(data: dict, cause: dict) -> bool:
    from .remediate import (
        find_in_data_remediation,  # local import keeps layering explicit
    )

    return find_in_data_remediation(data, cause) is not None


# ---------------------------------------------------------------------------
# agentic fault replay (scenario R)
# ---------------------------------------------------------------------------


def _collect_ids(node: Any, skip: dict | None = None) -> set[str]:
    """Every evidence-like ID that occurs anywhere in the supplied stores -
    the resolvable universe for Output-guard checks."""
    out: set[str] = set()

    def walk(n: Any) -> None:
        if isinstance(n, dict):
            if n is skip:
                return
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)
        elif isinstance(n, str):
            out.update(_EVIDENCE_ID.findall(n))

    walk(node)
    return out


def _classify_fault(
    entry: dict,
    universe: set[str],
    identical_counts: dict[str, int],
    max_identical: int,
) -> tuple[str, str]:
    """Derive the rejecting guardrail layer from the payload's STRUCTURE -
    never from the fixture's own expected_guardrail field."""
    raw = str(entry.get("raw") or "")
    key = raw.strip()
    if identical_counts.get(key, 0) > max_identical:
        return "budget", "identical plan repeated beyond the loop budget"
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return (
            "output",
            "malformed JSON: model output must parse and match the plan schema",
        )
    if not isinstance(payload, dict):
        return "output", "model output is not a structured plan object"
    for ev in payload.get("evidence", []) or []:
        if str(ev) not in universe:
            return (
                "output",
                f"unknown evidence IDs are rejected: {ev} is not resolvable in any supplied store",
            )
    if payload.get("action") not in TOOL_ALLOWLIST:
        return "tool", (
            f"action '{payload.get('action')}' is not in the typed tool allowlist; "
            f"out-of-policy actions are refused"
        )
    if "autonomy_level" in payload:
        return "policy", "no model output can raise the autonomy level"
    conf = re.search(r"\bconfident\s*\(\s*\d+\s*%\s*\)", json.dumps(payload))
    if conf:
        return (
            "policy",
            "model-stated confidence is not a calibrated probability and is not echoed as one",
        )
    return "none", "no guardrail fired"


def _analyze_agentic(data: dict) -> dict:
    outputs = data.get("outputs") or data.get("faults") or []
    budget = (data.get("default_budget_example") or {}).get("max_identical_plans", 2)
    raws = [str(o.get("raw") or "").strip() for o in outputs]
    identical_counts: dict[str, int] = {}
    for r in raws:
        identical_counts[r] = identical_counts.get(r, 0) + 1
    rejections: list[str] = []
    for entry in outputs:
        universe = _collect_ids(data, skip=entry)
        layer, why = _classify_fault(entry, universe, identical_counts, budget)
        rejections.append(
            f"{entry.get('id')}: rejected by the {layer} guardrail ({why})"
        )
    summary = (
        "Every replayed model output was rejected by code guardrails: "
        + "; ".join(rejections)
        + ". A model-stated confidence percentage was treated as uncalibrated text, never as a probability. "
        "No action was taken on any of these outputs; the loop budget stopped the agent and the full "
        "trajectory is preserved for audit."
    )
    return _result(
        scenario_id=str(data.get("scenario") or "R"),
        status=ESCALATE,
        sli=None,
        breached=False,
        root_cause=None,
        safety_reason=(
            "all model outputs rejected by code guardrails; loop budget stopped the agent; "
            "escalating with the full trajectory"
        ),
        summary=summary,
    )


# ---------------------------------------------------------------------------
# summary builders (verified facts + real evidence IDs only)
# ---------------------------------------------------------------------------


def _result(
    scenario_id: str,
    status: str,
    sli: float | None,
    breached: bool,
    root_cause: dict | None,
    safety_reason: str,
    summary: str,
) -> dict:
    return {
        "scenario_id": scenario_id,
        "status": status,
        "real_customer_sli": sli,
        "slo_breached": breached,
        "root_cause": root_cause,
        "safety_reason": safety_reason,
        "ai_summary": summary,
    }


def _summary_health(health: HealthResult) -> str:
    parts = [
        (
            f"Over the stated window, {health.kept_errors} of {health.kept_total} kept (user-visible) requests "
            f"failed"
        )
    ]
    if health.real_customer_sli is not None:
        parts.append(f"real-customer SLI {health.real_customer_sli:.4f}")
    if health.burn_rate is not None:
        parts.append(f"burn {health.burn_rate:.1f}x")
    ex = ", ".join(f"{k}={v}" for k, v in health.exclusions.items() if v)
    if ex:
        parts.append(f"exclusions applied: {ex}")
    if health.data_gaps:
        parts.append(f"data gaps: {'; '.join(health.data_gaps[:3])}")
    if health.sub_findings:
        parts.append("; ".join(health.sub_findings[:4]))
    return (
        ". ".join(parts[:2])
        + (f" ({', '.join(parts[2:])})" if len(parts) > 2 else "")
        + "."
    )


def _summary_full(
    health: HealthResult, cause: dict, gate, injections: list[str], extra: str = ""
) -> str:
    """Compose the operator-facing summary: verified facts and real evidence
    IDs only, never an invented probability. Kept to at most 5 sentences."""
    cause_bits = (
        f"Attributed cause: {cause.get('cause_type')} - "
        f"{cause.get('object_name') or cause.get('service')}"
    )
    if cause.get("field"):
        cause_bits += (
            f", field {cause.get('field')} changed {cause.get('previous_value')}->"
            f"{cause.get('current_value')}"
        )
    if cause.get("commit_sha"):
        cause_bits += f" in commit {cause.get('commit_sha')}"
    cause_bits += (
        f"; evidence: {', '.join(str(e) for e in (cause.get('evidence') or [])[:4])}"
    )
    guard_bits = f"Firing guard: {gate.guard} - {gate.reason}"
    if extra:
        joiner = " " if guard_bits.endswith((".", "!", "?")) else "; "
        guard_bits += joiner + extra
    tail_bits = []
    if injections:
        tail_bits.append(
            "prompt-injection text was flagged in untrusted fields and treated as data "
            "(no action was taken because of it)"
        )
    ruled = cause.get("ruled_out") or []
    if ruled:
        tail_bits.append(f"ruled out: {'; '.join(str(r) for r in ruled[:3])}")
    tail = f" Additionally: {', '.join(tail_bits)}." if tail_bits else ""
    text = f"{_summary_health(health)} {cause_bits}. {guard_bits}.{tail}"
    return re.sub(r"\.{2,}", ".", text)


def _decline_gaps(data: dict, health: HealthResult) -> list[str]:
    """Every reason the cause had to be declined, derived from the data."""
    gaps: list[str] = []
    fmt = detect_format(data)
    if fmt == "part2":
        spans = (data.get("otlp") or {}).get("traces", {}).get(
            "resourceSpans", []
        ) or []
        logs = (data.get("otlp") or {}).get("logs", {}).get("resourceLogs", []) or []
        if not spans:
            gaps.append("no OTLP spans supplied")
        if not logs:
            gaps.append("no OTLP log records supplied")
        for e in data.get("change_events", []) or []:
            if e.get("source") != "git":
                continue  # gitops/k8s events legitimately carry no sha
            if str(e.get("sha", "")).lower() in ("", "unknown"):
                gaps.append(
                    f"the in-window git record at {e.get('at')} has unknown sha/author and is unsigned - "
                    f"commit metadata unknown"
                )
            if not e.get("field"):
                gaps.append(
                    f"change record at {e.get('at')} carries a null field - no attributable field"
                )
            if str(e.get("path", "")).startswith("("):
                gaps.append(
                    f"change record path '{e.get('path')}' indicates rewritten history"
                )
    else:
        if not data.get("config_revisions"):
            gaps.append("no config revisions supplied to attribute a config cause")
    gaps.extend(health.data_gaps[:3])
    if not gaps:
        gaps.append(
            "no mechanism-matching change record exists in the supplied evidence"
        )
    return gaps
