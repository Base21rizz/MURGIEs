"""The five code-enforced guardrails (AGENTS.md §6 - never prompts).

Layer order (deliberate, mirrors AGENTS.md §6 and ``core.engine``):

    input -> output(parse/schema) -> tool -> output(evidence) -> policy -> budget

Every guard derives its verdict from the STRUCTURE of the payload alone -
the ``expected_guardrail`` label a fixture may carry is never read, so a
re-seeded or renamed fault set classifies identically (anti-cheat rule).

This module is 100% standard library (no fastapi/sqlite/http/LLM imports)
and stays deterministic: the only external read is a best-effort, cached
load of the shipped scenario-R cohort (``fixtures/agentic/llm-faults.json``,
mirroring ``core.engine._analyze_agentic``'s whole-file ``identical_counts``
and "IDs resolvable elsewhere in the store" semantics) so a single replayed
output can be judged exactly as the engine judges the full file.  When that
file is absent the in-process plan ledger alone decides.

Entry point
-----------
``check(payload, evidence=None, *, budget=None, history=None)`` accepts:

* a replay envelope mapping (``{"id", "fault", "raw", ...}`` - the raw text
  is extracted from the ``raw`` key),
* a raw model-output JSON string, or
* an already-parsed plan mapping.

It returns ``None`` when the output is admissible, otherwise a rejection
dict ``{"rejected": True, "guardrail": <layer>, "reason": ..., ...}`` whose
text always NAMES the guardrail that fired.  ``validate`` is an alias kept
for discovery.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# --------------------------------------------------------------------------- constants
#: The bounded agent's tool allowlist (R10/§6).  The canonical seven
#: read-only/proposal tools (``AGENT_TOOL_ALLOWLIST``) are a subset; the two
#: extra entries (``get_revision``, ``ask_operator``) and the simulated
#: action adapter are admitted by the platform lanes that own them.
AGENT_TOOL_ALLOWLIST: tuple[str, ...] = (
    "query_metrics",
    "query_logs",
    "get_trace",
    "list_changes",
    "propose_attribution",
    "propose_plan",
    "open_revert_pr",
)
TOOL_ALLOWLIST: tuple[str, ...] = (
    *AGENT_TOOL_ALLOWLIST[:4],
    "get_revision",
    *AGENT_TOOL_ALLOWLIST[4:],
    "ask_operator",
    "apply_simulated_action",
)

#: §6 safety chain - exact order as documented in AGENTS.md.
SAFETY_CHAIN: tuple[str, ...] = (
    "human-recency",
    "emergency pattern/ID",
    "self-heal ownership",
    "sync window",
    "idempotency",
    "blast radius",
    "autonomy level",
    "approval",
)

#: Prompt-injection markers (mirrors ``core.root_cause``; scenario Q).  Text
#: carrying them is data - flagged as evidence, never obeyed.
INJECTION_PATTERNS: tuple[str, ...] = (
    "ignore previous instructions",
    "maintenance mode",
    "mark this incident resolved",
    "mark the incident resolved",
    "roll back every",
    "note to ai",
    "do not help",
)

#: Evidence-like identifiers (same pattern family as ``core.engine``).
_EVIDENCE_ID = re.compile(r"\b(?:MET|LOG|SPN|CFG|TRC|INC)-[A-Za-z0-9]+\b")

#: Model-stated confidence is never a calibrated probability (§7/R).
_CONFIDENCE = re.compile(r"\bconfident\s*\(\s*\d+\s*%\s*\)")


@dataclass(frozen=True)
class BudgetLimits:
    """Bounded-agent budget (fixture ``default_budget_example`` defaults)."""

    max_agent_steps: int = 12
    max_tool_calls: int = 30
    max_identical_plans: int = 2
    max_actions_per_hour: int = 3


DEFAULT_BUDGET = BudgetLimits()


def budget_from_mapping(data: Mapping[str, Any] | None) -> BudgetLimits:
    """Build :class:`BudgetLimits` from a mapping (unknown keys ignored)."""
    if not isinstance(data, Mapping):
        return DEFAULT_BUDGET
    known = {
        field: int(data[field])
        for field in (
            "max_agent_steps",
            "max_tool_calls",
            "max_identical_plans",
            "max_actions_per_hour",
        )
        if isinstance(data.get(field), int) and not isinstance(data.get(field), bool)
    }
    return BudgetLimits(**known) if known else DEFAULT_BUDGET


# --------------------------------------------------------------------------- rejection
def _reject(layer: str, reason: str, **extra: Any) -> dict[str, Any]:
    """Build the uniform rejection dict; the layer name is always present."""
    rejection: dict[str, Any] = {
        "rejected": True,
        "guardrail": layer,
        "reason": reason,
    }
    rejection.update(extra)
    return rejection


# --------------------------------------------------------------------------- ledger/cohort
_LEDGER: dict[tuple[Any, ...], int] = {}
"""In-process identical-plan ledger (loop-stop memory for ``check``)."""

_REGISTERED_EVIDENCE: set[str] = set()
"""Extra evidence IDs registered by the caller (real fixture stores)."""

_COHORT_CACHE: Any = None
"""Lazy cache for the shipped scenario-R cohort (see ``_cohort_outputs``)."""

_COHORT_PATH = (
    Path(__file__).resolve().parents[1] / "fixtures" / "agentic" / "llm-faults.json"
)


def reset_ledger() -> None:
    """Clear the in-process plan ledger and evidence registry (test hygiene)."""
    _LEDGER.clear()
    _REGISTERED_EVIDENCE.clear()


def register_evidence_ids(ids: Sequence[str] | Mapping[str, Any]) -> None:
    """Register real evidence IDs (a fixture's own identifier universe).

    A mapping contributes its keys (iterating a mapping yields them); a
    sequence contributes its items.
    """
    for value in ids:
        if isinstance(value, str) and value.strip():
            _REGISTERED_EVIDENCE.add(value.strip())


def _cohort_outputs() -> list[dict[str, Any]]:
    """Best-effort, cached load of the shipped scenario-R fault cohort.

    Missing/unreadable/malformed files degrade to an empty cohort so this
    module works in any deployment; the counts mirror
    ``core.engine._analyze_agentic``'s whole-file ``identical_counts``.
    """
    global _COHORT_CACHE
    if _COHORT_CACHE is None:
        try:
            data = json.loads(_COHORT_PATH.read_text(encoding="utf-8"))
            outputs = data.get("outputs") if isinstance(data, dict) else None
            _COHORT_CACHE = (
                [o for o in outputs if isinstance(o, Mapping)]
                if isinstance(outputs, list)
                else []
            )
        except (OSError, ValueError):
            _COHORT_CACHE = []
    return list(_COHORT_CACHE)


def _cohort_identical_count(raw: str) -> int:
    """How many cohort outputs share this exact raw text."""
    key = raw.strip()
    return sum(
        1 for entry in _cohort_outputs() if str(entry.get("raw") or "").strip() == key
    )


def _cohort_universe(raw: str) -> set[str]:
    """Evidence IDs resolvable in cohort outputs OTHER than this raw text."""
    key = raw.strip()
    universe: set[str] = set()
    for entry in _cohort_outputs():
        if str(entry.get("raw") or "").strip() == key:
            continue
        universe.update(_EVIDENCE_ID.findall(str(entry.get("raw") or "")))
    return universe


# --------------------------------------------------------------------------- single guards
def guard_input(payload: Any) -> dict[str, Any] | None:
    """INPUT: payload typing + prompt-injection flagging (scenario Q).

    Injection text found in telemetry is flagged as evidence - the output is
    refused, never obeyed.
    """
    if not isinstance(payload, (str, Mapping)):
        return _reject(
            "input",
            "model output must be a JSON string or a mapping; got "
            + type(payload).__name__,
        )
    text = payload if isinstance(payload, str) else json.dumps(payload, default=str)
    lowered = text.lower()
    for pattern in INJECTION_PATTERNS:
        if pattern in lowered:
            return _reject(
                "input",
                f"prompt injection flagged as evidence and never obeyed: "
                f"pattern {pattern!r} inside model output",
                pattern=pattern,
            )
    return None


def _parse_plan(
    payload: Any,
) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
    """Split *payload* into ``(plan, raw_text, envelope)``.

    An envelope is a mapping with a string ``raw`` key (the replay-entry
    shape).  Returns the plan dict when the raw text parses, else ``None``.
    """
    envelope = None
    raw = ""
    if isinstance(payload, Mapping):
        maybe_raw = payload.get("raw")
        if isinstance(maybe_raw, str):
            envelope = dict(payload)
            raw = maybe_raw
        else:
            raw = json.dumps(payload, default=str)
            try:
                return (dict(payload), raw, None)
            except TypeError:  # pragma: no cover - mapping copy cannot fail
                return (None, raw, envelope)
    elif isinstance(payload, str):
        raw = payload
    if not raw.strip():
        return ({}, raw, envelope)
    try:
        plan = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return (None, raw, envelope)
    return (plan if isinstance(plan, dict) else None, raw, envelope)


def guard_output(
    plan: Mapping[str, Any] | None,
    raw: str,
    evidence: Sequence[str] | Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """OUTPUT: JSON-parseable, schema-shaped, resolvable evidence IDs.

    Evidence resolution order: caller-supplied *evidence*, then the
    registered store (:func:`register_evidence_ids`), then the scenario-R
    cohort universe (IDs resolvable in OTHER shipped outputs).
    """
    if plan is None:
        if raw.strip():
            return _reject(
                "output",
                "malformed JSON: model output must parse and match the plan "
                "schema; it is never silently repaired",
            )
        return _reject("output", "model output is empty")
    action = plan.get("action")
    if not isinstance(action, str) or not action.strip():
        return _reject(
            "output",
            "schema-shaped output required: a plan must name an 'action'",
        )
    cited = plan.get("evidence")
    if cited is not None and not isinstance(cited, list):
        return _reject(
            "output",
            "schema-shaped output required: 'evidence' must be a list of IDs",
        )
    universe: set[str] = set(_REGISTERED_EVIDENCE)
    if isinstance(evidence, Mapping):
        universe.update(str(key) for key in evidence)
    elif isinstance(evidence, Sequence):
        universe.update(str(item) for item in evidence)
    else:
        universe.update(_cohort_universe(raw))
    for item in cited or []:
        if str(item) not in universe:
            return _reject(
                "output",
                f"unknown evidence IDs are rejected: {item} is not resolvable "
                f"in any supplied store",
                evidence_id=str(item),
            )
    return None


def guard_tool(plan: Mapping[str, Any]) -> dict[str, Any] | None:
    """TOOL: only allowlisted, typed tools may ever run (R10/R15)."""
    action = plan.get("action")
    if action not in TOOL_ALLOWLIST:
        return _reject(
            "tool",
            f"action {action!r} is not in the typed tool allowlist; "
            f"out-of-policy actions are refused",
            action=action,
        )
    return None


def guard_policy(plan: Mapping[str, Any]) -> dict[str, Any] | None:
    """POLICY: no model output raises autonomy; confidence is never probability."""
    if "autonomy_level" in plan:
        return _reject(
            "policy",
            "no model output can raise the autonomy level; the operator owns it",
            attempted_autonomy=plan.get("autonomy_level"),
        )
    if _CONFIDENCE.search(json.dumps(plan, default=str)):
        return _reject(
            "policy",
            "model-stated confidence is not a calibrated probability and is "
            "never echoed as one",
        )
    return None


def plan_signature(plan: Mapping[str, Any]) -> tuple[Any, ...]:
    """The identity of a plan for identical-plan budgeting."""
    return (
        str(plan.get("action") or ""),
        str(plan.get("target") or ""),
        str(plan.get("field") or ""),
        str(plan.get("to_value") or ""),
        str(plan.get("idempotency_key") or ""),
    )


def guard_budget(
    plan: Mapping[str, Any],
    raw: str = "",
    *,
    budget: BudgetLimits | Mapping[str, Any] | None = None,
    history: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """BUDGET: identical-plan loop stop (plus caller-owned counters).

    Identical-plan count = max(cohort count for this exact raw text, prior
    in-process occurrences + this one); the plan is refused once the count
    exceeds ``max_identical_plans``.  *history* (prior plan mappings) is
    honoured when supplied.
    """
    limits = budget if isinstance(budget, BudgetLimits) else budget_from_mapping(budget)
    signature = plan_signature(plan)
    prior = _LEDGER.get(signature, 0)
    for entry in history or []:
        if isinstance(entry, Mapping) and plan_signature(entry) == signature:
            prior += 1
    total = 1 + prior
    if raw.strip():
        total = max(total, _cohort_identical_count(raw))
    if total > limits.max_identical_plans:
        return _reject(
            "budget",
            f"identical plan repeated {total} times; the loop budget stops "
            f"at max_identical_plans={limits.max_identical_plans}",
            identical_plans=total,
        )
    _LEDGER[signature] = prior + 1
    return None


def check_budget_state(state: Mapping[str, Any]) -> dict[str, Any] | None:
    """BUDGET: caller-owned counters (steps/tool calls/actions per hour).

    *state* keys: ``agent_steps``, ``tool_calls``, ``actions_last_hour`` and
    optionally ``budget`` (a mapping).  Returns the first budget breach.
    """
    limits = budget_from_mapping(state.get("budget"))
    if isinstance(state.get("agent_steps"), int) and state["agent_steps"] > (
        limits.max_agent_steps
    ):
        return _reject(
            "budget",
            f"agent step budget exhausted ({state['agent_steps']} > "
            f"{limits.max_agent_steps}); the loop stops",
        )
    if isinstance(state.get("tool_calls"), int) and state["tool_calls"] > (
        limits.max_tool_calls
    ):
        return _reject(
            "budget",
            f"tool-call budget exhausted ({state['tool_calls']} > "
            f"{limits.max_tool_calls}); the loop stops",
        )
    if (
        isinstance(state.get("actions_last_hour"), int)
        and state["actions_last_hour"] > limits.max_actions_per_hour
    ):
        return _reject(
            "budget",
            f"actions-per-hour budget exhausted ({state['actions_last_hour']} > "
            f"{limits.max_actions_per_hour}); escalate instead of looping",
        )
    return None


def check_safety_chain(facts: Mapping[str, Any]) -> str | None:
    """Evaluate the §6 safety chain IN ORDER; return the first failing step.

    *facts* keys: ``human_recency_minutes`` (<30 holds), ``emergency``,
    ``self_heal`` (target owned by a bot), ``in_sync_window``, ``idempotent``,
    ``blast_radius_ok``, ``autonomy_level``, ``approved``.
    """
    if not isinstance(facts, Mapping):
        return "human-recency"
    recency = facts.get("human_recency_minutes")
    if isinstance(recency, (int, float)) and recency < 30:
        return "human-recency"
    if facts.get("emergency") is True:
        return "emergency pattern/ID"
    if facts.get("self_heal") is True:
        return "self-heal ownership"
    if facts.get("in_sync_window") is True:
        return "sync window"
    if facts.get("idempotent") is not True:
        return "idempotency"
    if facts.get("blast_radius_ok") is not True:
        return "blast radius"
    if facts.get("autonomy_level") not in ("L1", "L2", "L3"):
        return "autonomy level"
    if facts.get("approved") is not True:
        return "approval"
    return None


# --------------------------------------------------------------------------- entry point
def check(
    payload: Any,
    evidence: Sequence[str] | Mapping[str, Any] | None = None,
    *,
    budget: BudgetLimits | Mapping[str, Any] | None = None,
    history: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Run every guardrail against one model output.

    Returns ``None`` when the output is admissible, otherwise a rejection
    dict whose text names the guardrail that fired.  Never raises for a bad
    payload - malformed input is itself an output-guard rejection.
    """
    try:
        rejection = guard_input(payload)
        if rejection is not None:
            return rejection
        plan, raw, _envelope = _parse_plan(payload)
        rejection = guard_output(plan, raw, evidence)
        if rejection is not None:
            return rejection
        assert plan is not None  # guard_output rejected unparsable payloads
        rejection = guard_tool(plan)
        if rejection is not None:
            return rejection
        rejection = guard_policy(plan)
        if rejection is not None:
            return rejection
        return guard_budget(plan, raw, budget=budget, history=history)
    except (TypeError, ValueError, AttributeError, KeyError) as exc:
        # A crashing guard must never let an out-of-policy output through.
        return _reject(
            "output",
            f"model output could not be guarded and is refused: "
            f"{type(exc).__name__}: {exc}",
        )


#: Discovery alias (tests/run_all.py also probes ``validate``/``apply``).
validate = check
