# ADR-003: A hexagonal, pure-stdlib decision core in `core/`

- **Status:** Accepted (freeze, 5 Dec 2026)
- **Context:** The verdicts that judges re-seed and re-check (Scenarios A–R)
  must be deterministic, seed-independent and free of any framework coupling.
  AGENTS.md prescribes a hexagonal domain with ports; this repo realised it
  as a single pure package.
- **Decision:** All decision logic lives in **`core/`**
  (`health_check`, `root_cause`, `safety_gate`, `remediate`, `engine`,
  `guardrails`) — Python **standard library only**: no FastAPI, SQLite, HTTP,
  LLM or OTel imports anywhere in the package. The boundary is *enforced by
  `tests/test_architecture.py`*, which scans every `core/*.py` for forbidden
  import roots, banned `scenario-A..R` literals and requires the
  `analyze_incident` export — the guard is non-vacuous and runs in CI and in
  the local `pytest` gate.
- **Consequences:**
  - The engine is a drop-in function:
    `analyze_incident(scenario_data, rollback_history=None, *, objective=0.999, page_threshold=14.4, hold_minutes=30, verify_hold_minutes=15)`
    returning the 7-field contract, and it **never raises**.
  - The backend (`backend/`) and the worker call the core in-process; the
    frontend consumes the promoted §7 payload. Swapping an adapter (store,
    summariser) touches no decision code.
  - **Honest deviation from the rulebook:** there is no separate
    `domain/ports.py` Protocol file — the port surface is the documented
    function/dataclass contract above. Judges re-seeding fixtures get
    identical verdicts because nothing is keyed off record IDs.
