# ADR-004: SQLite (WAL) as the shared event, idempotency and history store

- **Status:** Accepted (freeze, 5 Dec 2026)
- **Context:** Two API instances must share one consistent view (R17), every
  §9 history event must be recorded, an action replayed with the same
  idempotency key must apply exactly once (§12), and the platform's own
  status/history must stay readable while a serving instance is dead.
- **Decision:** A single **SQLite** database in WAL mode with
  `busy_timeout=5000`, opened per-operation (connection-per-request via
  `CHABAGAN_DB_PATH`), with `BEGIN IMMEDIATE` write transactions. The
  database lives **outside the repo** (system temp dir by default;
  `scripts/seed_reset.py` recreates it deterministically). Tables cover the
  run plane (`runs`, `rollbacks`) and the incident plane (`incidents`,
  `incident_events`, `actions`, `idempotency_keys`, `platform_state`). The
  kill-switch/autonomy level is stored in `platform_state` so both instances
  behind the LB see the same level.
- **Consequences:**
  - `POST /incidents/{iid}/actions` implements the §12 order exactly:
    schema → incident resolution (404, never substituted) → **idempotency
    replay (`200 + action_replayed`) before any state check** → guards
    (403/409) → state preconditions (409). The smoke test proves a replayed
    key does not grow the `action_executed` count.
  - `python scripts/chaos_kill.py` proves instance B keeps serving — and
    the incident survives — after instance A is killed mid-incident
    (transcript in `docs/chaos_kill_transcript.txt`).
  - **Trade-off, documented:** full pytest passes use deterministic
    idempotency keys, so run `python scripts/seed_reset.py` between
    consecutive full passes (the §14D reproducibility workflow). A
    heavy-duty queue (outbox daemon) was cut — see README Limitations.
