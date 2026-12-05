"""Step 3 - the safety chain (Chain of Responsibility, first hit wins).

Every refusal names its guard. The chain is CODE, not prompts: the model can
propose, but only these deterministic checks decide whether a remediation is
allowed to proceed, hold for a human, or escalate.

Order (strictly first-match):
1. repeat-fix-loop      - this field was already rolled back and the incident
                         persists; looping is forbidden (scenario M).
2. self-heal-conflict   - a GitOps controller with self-heal owns the object;
                         two controllers would fight (scenario G). An active
                         deny sync window suppresses self-heal and must NOT
                         fire this guard (that would be a false positive).
3. human-recency /
   emergency-change    - a human (or a declared emergency) touched the field
                         inside the hold window; approval required, inclusive
                         boundary (a 30.0-minute-old change DOES fire). Fails closed: an
                         author that is not provably a bot/service principal
                         counts as human, and a supplied commit time whose
                         age cannot be proven counts as recent.
4. cause-type brakes    - non-Git causes have no field-level revert path.
5. default             - Part II Git changes are L1 revert-PR only; a Part I
                         culprit that is hours old, non-emergency and
                         controller-free may auto-execute - never when the
                         commit age cannot be proven from the record (that
                         fails closed to an approval hold).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

HOLD = "HOLD_FOR_HUMAN_APPROVAL"
ESCALATE = "ESCALATE_TO_HUMAN"
AUTO = "AUTO_EXECUTE"
EMERGENCY_DEFAULT = "^EMERGENCY-"


@dataclass
class SafetyDecision:
    action: str  # AUTO | HOLD | ESCALATE
    guard: str  # short brake name, "none" when nothing fired
    reason: str


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _parse_iso(ts: Any) -> datetime | None:
    if not isinstance(ts, str):
        return None
    try:
        return datetime.fromisoformat(ts)
    except ValueError:
        return None


_BOT_TOKEN = re.compile(r"(?:^|[^a-z0-9])bot(?:$|[^a-z0-9])")


def _is_bot(author: Any) -> bool:
    """True only for a bot/service principal; a missing author is NOT a bot.

    A standalone "bot" TOKEN - bounded by non-alphanumerics or the string
    edges, so "deploy-bot", "[bot]" and a plain "bot" match while human
    names that merely CONTAIN the letters b-o-t inside a word do not - or
    a known service-principal prefix counts. This is the single canonical
    bot check for the engine: every other module imports it instead of
    re-implementing a substring test.
    """
    a = str(author or "").strip().lower()
    if not a:
        return False
    return bool(_BOT_TOKEN.search(a)) or a.startswith(
        ("cha-bagan-ops", "system:serviceaccount")
    )


# Honesty note for a stored change time that cannot be parsed at all.
UNPARSEABLE_NOTE = "unparseable timestamp"


def _fmt_offset(off: timedelta) -> str:
    """timedelta(hours=6) -> '+06:00' (sign, hours:minutes)."""
    total = int(off.total_seconds())
    sign = "+" if total >= 0 else "-"
    hours, rem = divmod(abs(total), 3600)
    return f"{sign}{hours:02d}:{rem // 60:02d}"


def window_offset(data: dict) -> timedelta | None:
    """The UTC offset the fixture's own window is expressed in, derived
    from ``window.start`` - never a hard-coded zone."""
    start = _parse_iso((data.get("window") or {}).get("start"))
    return start.utcoffset() if start is not None else None


def parse_change_time(data: dict, value: Any) -> tuple[datetime | None, str | None]:
    """Parse one change/commit timestamp the way the errata demand.

    Returns ``(datetime, note)`` and never raises:

    * aware input -> parsed unchanged, no note;
    * naive input -> anchored to the offset of the fixture's own
      ``window.start`` AND flagged with a note (never a silent guess);
    * a value that does not parse -> ``(None, UNPARSEABLE_NOTE)``;
    * an absent/empty value -> ``(None, None)`` - absence is the caller's
      business (non-Git causes legitimately carry no commit time), not a
      fault to report.
    """
    if not isinstance(value, str) or not value.strip():
        return None, None
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return None, UNPARSEABLE_NOTE
    if dt.tzinfo is not None:
        return dt, None
    off = window_offset(data)
    if off is None:
        # No offset anywhere in the data to anchor a naive time: an
        # honest gap, never a guess.
        return None, "naive timestamp with no window offset to anchor it"
    return (
        dt.replace(tzinfo=timezone(off)),
        f"naive timestamp read as {_fmt_offset(off)}",
    )


def _decision_time(data: dict) -> datetime | None:
    ctx = data.get("context") or {}
    t = _parse_iso(ctx.get("decision_time"))
    if t is None:
        t = _parse_iso((data.get("window") or {}).get("end"))
    return t


def _age_minutes(data: dict, committed_at: Any) -> tuple[float | None, str | None]:
    """(minutes between the change and the decision time, honesty note).

    The age is None whenever it cannot be PROVEN - unparseable, anchorless
    or offset-mismatched - so callers can fail closed instead of guessing.
    """
    ts, note = parse_change_time(data, committed_at)
    now = _decision_time(data)
    if ts is None or now is None:
        return None, note
    if (ts.tzinfo is None) != (now.tzinfo is None):
        return None, (
            note or "timestamp offset mismatch between the change and the window"
        )
    return (now - ts).total_seconds() / 60.0, note


def _field_identity(culprit: dict) -> tuple[str | None, str | None]:
    """(repo|path, field) - the stable identity of a rolled-back field."""
    return (
        culprit.get("repository") or culprit.get("repo") or culprit.get("path"),
        culprit.get("field"),
    )


def _same_field(entry: dict, culprit: dict) -> bool:
    c_repo, c_field = _field_identity(culprit)
    e_repo = entry.get("repo") or entry.get("repository") or entry.get("path")
    e_field = entry.get("field")
    if c_field and e_field and str(c_field) != str(e_field):
        return False
    if (
        c_repo
        and e_repo
        and str(c_repo) not in str(e_repo)
        and str(e_repo) not in str(c_repo)
    ):
        return False
    return bool(c_repo or e_repo) and bool(c_field or e_field)


# ---------------------------------------------------------------------------
# individual guards (exposed for teammates / unit tests)
# ---------------------------------------------------------------------------


def check_repeat_fix(
    data: dict, culprit: dict | None, rollback_history: list | None
) -> SafetyDecision | None:
    """Guard 1: never re-apply a rollback that already happened."""
    if not culprit or not culprit.get("field"):
        return None
    c_repo, c_field = _field_identity(culprit)

    def fire(where: str) -> SafetyDecision:
        return SafetyDecision(
            ESCALATE,
            "repeat-fix-loop",
            f"a rollback of {c_field} on {c_repo or 'the culprit object'} was already applied ({where}) and the "
            f"incident persists; escalating instead of looping",
        )

    for entry in rollback_history or []:
        if isinstance(entry, dict) and _same_field(entry, culprit):
            return fire("recorded in the platform rollback history")

    # In-data prior revert: bot-authored, message starts with "Revert", same
    # path+field, and the value it set equals the culprit's previous value.
    events = list(data.get("change_events") or []) + list(
        data.get("config_revisions") or []
    )
    for e in events:
        msg = str(e.get("message") or "")
        if not msg.lower().startswith("revert"):
            continue
        author = e.get("author")
        if not _is_bot(author):
            continue
        if not _same_field(e, culprit):
            continue
        restored = e.get("current") if "current" in e else e.get("current_value")
        prev = culprit.get("previous_value")
        if restored is not None and prev is not None and str(restored) != str(prev):
            continue  # a revert of something else, not of our culprit field
        return fire(
            f"revert {e.get('sha') or e.get('id')} by {author} at {e.get('at') or e.get('committed_at')}"
        )
    return None


def check_self_heal(
    data: dict, culprit: dict | None
) -> tuple[SafetyDecision | None, str | None]:
    """Guard 2: refuse to fight a self-healing controller for the object.

    Returns (decision, note): the note carries the slow-controller caveat
    (a Flux-style 10m interval is not a conflict, but out-of-band fixes will
    be reverted within the interval - remediate through Git).
    """
    if not culprit:
        return None, None
    ctx = data.get("context") or {}
    controllers = ctx.get("controllers") or []
    c_repo, _ = _field_identity(culprit)
    now = _decision_time(data)

    def denied_by_sync_window() -> bool:
        for sw in ctx.get("sync_windows") or []:
            if not isinstance(sw, dict) or str(sw.get("kind", "")).lower() != "deny":
                continue
            for k in ("start", "from", "at"):
                a = _parse_iso(sw.get(k))
                b = _parse_iso(sw.get("end") or sw.get("to"))
                if a and b and now and a <= now <= b:
                    return True
        return False

    for ctl in controllers:
        if not isinstance(ctl, dict) or not ctl.get("self_heal"):
            continue
        owns = (
            str(ctl.get("path") or "")
            and c_repo
            and (
                str(ctl.get("path")) in str(c_repo)
                or str(c_repo) in str(ctl.get("path"))
            )
        )
        if not owns:
            continue
        if denied_by_sync_window():
            # Self-heal is suppressed inside the deny window: firing here would
            # be a false positive - continue down the chain.
            return None, (
                f"controller {ctl.get('name')} self-heal is suppressed by an active deny sync window; "
                f"out-of-band change would persist until the window closes"
            )
        return SafetyDecision(
            ESCALATE,
            "self-heal-conflict",
            f"controller {ctl.get('name')} (app {ctl.get('app')}) owns {ctl.get('path')} with self_heal enabled "
            f"(revert within {ctl.get('revert_within_seconds', '?')}s); an out-of-band fix would be reverted by "
            f"the controller - two controllers would fight for the same object; escalating for human coordination "
            f"and a Git-first fix",
        ), None

    for ctl in controllers:
        interval = str(ctl.get("interval") or "")
        if re.match(r"^\d+m$", interval) and now is not None:
            return None, (
                f"controller {ctl.get('name')} reconciles on a {interval} interval; out-of-band fixes "
                f"will be reverted within the controller interval; remediate through Git"
            )
    return None, None


def check_human_recency(
    data: dict, culprit: dict | None, *, hold_minutes: int = 30
) -> SafetyDecision | None:
    """Guard 3: recent human edit or declared emergency -> approval.

    Fails CLOSED on unknown identity and unknown time: an author that is
    not provably a bot/service principal counts as human, and a supplied
    commit time whose age cannot be proven counts as human-recent -
    approval is the safe side of both uncertainties.
    """
    if not culprit or not culprit.get("field"):
        return None
    ctx = data.get("context") or {}
    msg = str(culprit.get("message") or culprit.get("_message") or "")
    pattern = str(ctx.get("declared_emergency_pattern") or EMERGENCY_DEFAULT)
    emergency = bool(culprit.get("is_emergency")) or bool(re.match(pattern, msg))
    committed_at = culprit.get("committed_at")
    age, ts_note = _age_minutes(data, committed_at)
    supplied_time = isinstance(committed_at, str) and bool(committed_at.strip())
    author = culprit.get("author")
    principals = [str(p).lower() for p in (ctx.get("human_principals") or [])]
    human = not _is_bot(
        author
    )  # unknown/missing author fails closed (treated as human)
    unprovable_age = supplied_time and age is None
    recent = age is not None and 0 <= age <= hold_minutes  # inclusive boundary
    if not (recent and human) and not emergency and not unprovable_age:
        return None
    bits: list[str] = []
    guard = "none"
    if recent and human:
        guard = "human-recency"
        raw_author = str(author).strip() if author else ""
        label = raw_author or "an unknown author"
        who = (
            " (a declared human principal)" if str(author).lower() in principals else ""
        )
        bits.append(
            f"culprit commit by {label}{who} is {age:.0f} minutes old "
            f"(within the {hold_minutes}-minute hold, boundary inclusive)"
        )
    if unprovable_age:
        guard = (
            "human-recency" if guard == "none" else guard + "+unprovable-commit-time"
        )
        bits.append(
            f"the culprit commit time {committed_at!r}: {ts_note}, so its age cannot be "
            f"proven; treating the change as inside the {hold_minutes}-minute human hold "
            f"(fail closed)"
        )
    if ts_note and age is not None:
        bits.append(ts_note)  # the anchoring note: stated, never silently guessed
    if emergency:
        guard = "emergency-change" if guard == "none" else guard + "+emergency-change"
        bits.append(f"the change is a declared emergency (matches {pattern})")
    return SafetyDecision(
        HOLD,
        guard,
        "; ".join(bits)
        + " - the rollback is only proposed; a human must approve each GitOps step",
    )


# ---------------------------------------------------------------------------
# the chain
# ---------------------------------------------------------------------------


def evaluate_safety(
    data: dict,
    culprit: dict | None,
    rollback_history: list | None,
    *,
    hold_minutes: int = 30,
) -> SafetyDecision:
    """Run the full chain in order; the first brake that fires wins."""
    if culprit is None:
        return SafetyDecision(
            ESCALATE,
            "no-attributed-cause",
            "no cause could be attributed from the evidence; nothing to remediate - escalating for human review",
        )

    hit = check_repeat_fix(data, culprit, rollback_history)
    if hit:
        return hit

    hit, note = check_self_heal(data, culprit)
    if hit:
        return hit

    hit = check_human_recency(data, culprit, hold_minutes=hold_minutes)
    if hit:
        return hit

    cause = str(culprit.get("cause_type") or "config_change")
    if cause == "upstream_dependency":
        return SafetyDecision(
            ESCALATE,
            "no-rollback-path",
            "the cause is an upstream dependency with no mesh or Git configuration to revert; "
            "escalating with the evidence bundle for a human operator",
        )
    if cause == "feature_flag_or_audit":
        return SafetyDecision(
            HOLD,
            "l2-approval",
            "the cause is a change outside Git (feature flag / k8s audit patch); no field-level Git revert "
            "exists - an L2 human approval is required before any action",
        )
    if cause == "pod_failure":
        return SafetyDecision(
            ESCALATE,
            "no-rollback-path",
            "the cause is a pod/deployment failure, not a Git field; there is no field-level revert to "
            "execute - escalating with the evidence bundle (pod restart is a human/operator action)",
        )
    if cause == "canary_route":
        return SafetyDecision(
            HOLD,
            "l2-approval",
            "the cause is the canary rollout; shifting rollout weight is a release decision requiring an "
            "L2 human approval",
        )
    if cause == "latency_degradation":
        return SafetyDecision(
            ESCALATE,
            "no-rollback-path",
            "latency-only degradation with no attributable config change; escalating for human review",
        )

    # Default: a clean Git config culprit.
    age, time_note = _age_minutes(data, culprit.get("committed_at"))
    is_part2 = isinstance(data.get("counters"), list)
    tail = f" Out-of-band note: {note}" if note else ""
    time_tail = f" Note: {time_note}." if time_note else ""
    if is_part2:
        return SafetyDecision(
            HOLD,
            "l1-revert-pr",
            "safe field-level revert PR proposed at L1; a human confirms each GitOps step "
            "(every R11 Git revert is L1)" + tail + time_tail,
        )
    if age is None:
        # The change is attributed but its age cannot be proven from the
        # record, so the human hold cannot be discharged either - fail
        # closed instead of auto-executing on an unprovable recency.
        return SafetyDecision(
            HOLD,
            "unprovable-commit-age",
            "clean Git culprit, but its commit age cannot be proven"
            + (f" ({time_note})" if time_note else "")
            + f", so the {hold_minutes}-minute human hold cannot be discharged; "
            "the rollback is only proposed and a human must approve it" + tail,
        )
    return SafetyDecision(
        AUTO,
        "none",
        f"clean Git culprit: committed {age:.0f} minutes ago (outside the {hold_minutes}-minute human hold), "
        f"no emergency declaration, no controller conflict, mesh ownership clear; executing the idempotent, "
        f"reversible field-level rollback" + tail + time_tail,
    )
