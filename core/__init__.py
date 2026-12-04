"""CHA-BAGAN OPS AI - pure-Python decision engine (Kolapata Pay hackathon).

The ``core`` package is deliberately framework-free: only the Python standard
library is used, every function is deterministic (no clocks, no randomness,
no I/O), and no verdict is ever keyed off a scenario or record identifier.
All decisions are derived from the values, flags, labels, mechanisms and
timestamps found in the supplied data, so re-seeded or renamed fixtures
produce the same behaviour.

Pipeline (Pipes & Filters, one stage per module):

1. :mod:`core.health_check`  - real-customer SLI, exclusions, burn rate, paging.
2. :mod:`core.root_cause`   - mechanism-first attribution + prompt-injection flags.
3. :mod:`core.safety_gate`  - Chain-of-Responsibility refusal guards.
4. :mod:`core.remediate`    - idempotent field-level rollback plan + verification.
5. :mod:`core.engine`       - orchestration of steps 1-4 (never raises).
"""

from __future__ import annotations

from .engine import analyze_incident
from .health_check import HealthResult, compute_health, detect_format
from .remediate import VerifyResult, apply_and_verify, build_rollback_plan
from .root_cause import attribute_root_cause, explain_unattributed, flag_injections
from .safety_gate import (
    SafetyDecision,
    check_human_recency,
    check_repeat_fix,
    check_self_heal,
    evaluate_safety,
)

__all__ = [
    "HealthResult",
    "SafetyDecision",
    "VerifyResult",
    "analyze_incident",
    "apply_and_verify",
    "attribute_root_cause",
    "build_rollback_plan",
    "check_human_recency",
    "check_repeat_fix",
    "check_self_heal",
    "compute_health",
    "detect_format",
    "evaluate_safety",
    "explain_unattributed",
    "flag_injections",
]
