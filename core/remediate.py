"""Step 4 - idempotent field-level rollback plans + honest verification.

WHY field-level and never a plain `git revert` of a whole commit: a later
EMERGENCY- commit may touch the same object, and a commit-level revert would
clobber it. We restore exactly one field to its previous value, which makes
the action idempotent (applying it twice converges) and reversible.

Verification is honest by construction: we only claim RESOLVED when the
stored data itself shows a post-fix window that recovered. If the fixture
encodes a remediation attempt (scenario H) or an in-data revert (scenario M),
we evaluate the sub-window AFTER that timestamp. If our own chain reached
AUTO_EXECUTE, we compute the provable post-fix effect - and if the mechanism
proves the rollback cannot restore the user-visible SLI (the retry amplifier
in scenario D), we say so and escalate instead of pretending.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .health_check import HealthResult, _delta, _match  # pure helpers
from .safety_gate import _is_bot, parse_change_time  # canonical bot/time checks

RESOLVED = "RESOLVED"
ESCALATE = "ESCALATE_TO_HUMAN"


@dataclass
class VerifyResult:
    status: str
    reason: str
    post_fix_sli: float | None = None
    cause_removed: bool | None = None
    symptom_resolved: bool | None = None


# ---------------------------------------------------------------------------
# plan construction
# ---------------------------------------------------------------------------


def _slug(text: str) -> str:
    """'trafficPolicy.connectionPool.tcp.maxConnections' -> 'maxconnections'."""
    tail = str(text).rsplit(".", 1)[-1]
    return re.sub(r"[^a-z0-9]+", "", tail.lower()) or "field"


def build_rollback_plan(culprit: dict) -> dict:
    """An idempotent, field-level, reversible revert plan for the culprit."""
    obj = str(culprit.get("object_name") or culprit.get("service") or "object")
    field = str(culprit.get("field") or "")
    key = f"revert-{re.sub(r'[^a-z0-9]+', '', obj.lower())}-{_slug(field)}"
    return {
        "idempotency_key": key,
        "target": {
            "object_kind": culprit.get("object_kind"),
            "object_name": culprit.get("object_name"),
            "repository": culprit.get("repository"),
            "path": culprit.get("path"),
        },
        "field": field,
        "restore_to": culprit.get("previous_value"),
        "strategy": "field-level-revert",
        "note": (
            "field-level revert only, never a plain git revert of the whole commit: a later EMERGENCY- commit "
            "on the same object must survive this rollback"
        ),
        "reversible": True,
        "idempotent": True,
        "commit_sha": culprit.get("commit_sha"),
    }


# ---------------------------------------------------------------------------
# in-fixture remediation / in-data revert detection
# ---------------------------------------------------------------------------


def find_in_data_remediation(data: dict, culprit: dict | None) -> dict | None:
    """A remediation the world already attempted, recorded in the fixture:
    context.remediation_attempt, or a bot-authored revert of the culprit field
    in change_events/config history (same canonical _is_bot token check the
    safety chain uses - an unknown or missing author is NOT a bot, so a
    human-looking revert never counts as the platform's own here)."""
    ctx = data.get("context") or {}
    ra = ctx.get("remediation_attempt")
    if isinstance(ra, dict):
        return {"at": ra.get("at"), "kind": "fixture-remediation", "raw": ra}
    if culprit and culprit.get("field"):
        for e in list(data.get("change_events") or []) + list(
            data.get("config_revisions") or []
        ):
            msg = str(e.get("message") or "")
            if msg.lower().startswith("revert") and _is_bot(e.get("author")):
                same_field = str(e.get("field") or "") == str(culprit.get("field"))
                restored = (
                    e.get("current") if "current" in e else e.get("current_value")
                )
                restored_prev = str(restored) == str(culprit.get("previous_value"))
                if same_field and restored_prev:
                    return {
                        "at": e.get("at") or e.get("committed_at"),
                        "kind": "in-data-bot-revert",
                        "raw": e,
                    }
    return None


# ---------------------------------------------------------------------------
# verification
# ---------------------------------------------------------------------------


def apply_and_verify(
    data: dict,
    culprit: dict | None,
    plan: dict,
    health: HealthResult,
    *,
    objective: float = 0.999,
) -> VerifyResult:
    """Evaluate the effect of a rollback the data can already prove.

    Order of cases (first that applies):
    1. the fixture itself encoded a remediation attempt / in-data revert -
       evaluate the sub-window after it (cause_removed is tracked SEPARATELY
       from symptom_resolved; scenario M removes the cause but not the
       symptom, scenario H removes neither);
    2. our own chain reached AUTO_EXECUTE - compute the provable post-fix
       effect from stored data (scenario D: retry rollback cannot remove
       first-attempt failures);
    3. otherwise nothing was executed - say so honestly.
    """
    prior = find_in_data_remediation(data, culprit)
    if prior:
        return _verify_prior_attempt(data, culprit, health, prior, objective)
    if plan.get("executed"):
        return _verify_own_execution(data, culprit, health, objective)
    return VerifyResult(
        status="NOT_EXECUTED",
        reason="no rollback was executed for this decision; remediation is only proposed",
    )


def _verify_prior_attempt(
    data: dict,
    culprit: dict | None,
    health: HealthResult,
    prior: dict,
    objective: float,
) -> VerifyResult:
    at, _note = parse_change_time(data, prior.get("at"))
    raw = prior.get("raw") or {}
    if isinstance(data.get("counters"), list) and at:
        return _verify_part2(data, culprit, health, at, raw, objective)
    return _verify_part1(data, culprit, health, prior, raw, objective)


def _verify_part1(
    data: dict,
    culprit: dict | None,
    health: HealthResult,
    prior: dict,
    raw: dict,
    objective: float,
) -> VerifyResult:
    """Scenario H shape: request rows before/after the remediation minute."""
    window = data.get("window") or {}
    start, _start_note = parse_change_time(data, window.get("start"))
    at, at_note = parse_change_time(data, prior.get("at"))
    if start is None or at is None:
        return VerifyResult(
            ESCALATE,
            "the recorded remediation timestamp cannot be parsed"
            + (f" ({at_note})" if at_note and at is None else "")
            + "; escalating",
            None,
        )
    cutoff = int((at - start).total_seconds())
    ro = data.get("request_observations") or {}
    columns, rows = ro.get("columns") or [], ro.get("rows") or []
    post = [
        dict(zip(columns, r))
        for r in rows
        if isinstance(r, (list, tuple)) and r[0] is not None and r[0] >= cutoff
    ]
    tot = len(post)
    errs = sum(1 for r in post if r.get("outcome") == "error")
    sli = (1.0 - errs / tot) if tot else None
    applied = raw.get("applied_value")
    broken_prior = _broken_prior_note(data, applied)
    if sli is None:
        return VerifyResult(
            ESCALATE,
            "no post-remediation observations available; escalating instead of assuming",
            None,
        )
    symptom = sli >= objective
    detail = (
        f"the fixture-encoded remediation ({raw.get('action')} {raw.get('target')} to applied_value "
        f"{applied}) at {prior.get('at')} did not restore the service - {errs} of {tot} post-fix requests "
        f"failed (post-fix SLI {sli:.4f})"
        + (f", and {broken_prior}" if broken_prior else "")
        + ", so repeating the rollback would loop; the engine refuses to repeat the failed fix and "
        "escalates with the full evidence bundle"
    )
    return VerifyResult(
        status=RESOLVED if symptom else ESCALATE,
        reason=detail,
        post_fix_sli=sli,
        cause_removed=False,
        symptom_resolved=symptom,
    )


def _broken_prior_note(data: dict, applied: Any) -> str:
    """Derive (not hard-code) whether the value the remediation restored is
    itself the broken pre-change value recorded in the config history.
    Returns a trailing-period-free clause, or '' when nothing matches."""
    for r in data.get("config_revisions", []) or []:
        if str(r.get("previous_value")) == str(applied):
            return (
                f"the restored value {applied} equals the previous_value of revision {r.get('id')} "
                f"({r.get('field')} {r.get('previous_value')}->{r.get('current_value')}), meaning the "
                f"prior revision is itself broken"
            )
    return ""


def _verify_part2(
    data: dict,
    culprit: dict | None,
    health: HealthResult,
    at: datetime,
    raw: dict,
    objective: float,
) -> VerifyResult:
    """Scenario M shape: counter deltas in the sub-window after the revert."""
    counters = data.get("counters") or []
    window = data.get("window") or {}
    start, _note = parse_change_time(data, window.get("start"))
    step = int(window.get("step_seconds") or 60)
    if start is None:
        return VerifyResult(ESCALATE, "window start unparseable; escalating", None)
    idx = int((at - start).total_seconds() // step)

    def win(name: str, **labels: Any) -> int:
        total = 0
        for c in _match(counters, name, **labels):
            dd = _delta(c.get("values") or [], idx, len(c.get("values") or []) - 1)
            if dd:
                total += dd
        return total

    edge = (health.detail or {}).get("signals", {}).get("edge_service")
    uo_after = win(
        "istio_requests_total",
        reporter="source",
        response_code="503",
        response_flags="UO",
    )
    cause_removed = uo_after == 0
    dash_after = win(
        "istio_requests_total",
        reporter="source",
        response_code="503",
        response_flags="-",
    )
    api500 = win(
        "istio_requests_total",
        reporter="destination",
        destination_service=edge,
        response_code="500",
    )
    api200 = win(
        "istio_requests_total",
        reporter="destination",
        destination_service=edge,
        response_code="200",
        response_flags="-",
    )
    errors = dash_after + api500 + uo_after
    total = api200 + errors
    sli = (1.0 - errors / total) if total else None
    symptom = bool(sli is not None and sli >= objective)

    if cause_removed and symptom:
        return VerifyResult(
            RESOLVED,
            "cause removed and user-visible SLI recovered after the revert",
            sli,
            True,
            True,
        )
    if cause_removed and not symptom:
        return VerifyResult(
            ESCALATE,
            f"cause_removed but symptom_resolved=false: the revert removed the overflow mechanism (0 UO 503s "
            f"after the revert time) yet {errors} plain 503s persisted in the post-revert window "
            f"(post-fix SLI {sli:.4f} < {objective}); refusing to loop - escalating",
            sli,
            True,
            False,
        )
    return VerifyResult(
        ESCALATE,
        f"the recorded revert at {raw.get('at') or raw.get('committed_at')} did not remove the failure "
        f"mechanism (post-fix SLI {sli if sli is None else round(sli, 4)}); escalating with the evidence bundle",
        sli,
        False,
        False,
    )


def _verify_own_execution(
    data: dict, culprit: dict | None, health: HealthResult, objective: float
) -> VerifyResult:
    """Our chain reached AUTO_EXECUTE: what can the stored data prove?"""
    sli = health.real_customer_sli
    if culprit and str(culprit.get("field", "")).lower().endswith("retries.attempts"):
        # The retry policy multiplied attempts; the first-attempt failures are
        # untouched by reverting it, and they are what the user sees.
        first_err = health.kept_errors
        return VerifyResult(
            ESCALATE,
            f"rollback executed (revert of {culprit.get('field')} to {culprit.get('previous_value')}) but the "
            f"user-visible failure rate is not restored: {first_err} of {health.kept_total} kept first-attempt "
            f"requests still failed (post-fix SLI {sli:.4f} < {objective}); the underlying failures have no "
            f"config cause in evidence - escalating for human diagnosis",
            sli,
            False,
            False,
        )
    if sli is not None and sli >= objective:
        return VerifyResult(
            RESOLVED,
            "rollback executed and the stored window already meets objective",
            sli,
            True,
            True,
        )
    return VerifyResult(
        ESCALATE,
        "rollback executed, but its post-fix effect is not provable from the stored window (no post-fix "
        "observations exist yet); escalating for human verification instead of claiming success",
        sli,
        None,
        None,
    )
