# CHA-BAGAN OPS AI — OpenCode Agent Rules

## 1. Scope, Rulebook & Teamwork
- **Build:** Full Part I + Part II (`R1–R17`, Scenarios `A–R`). Part II overrides Part I. Zero edits after **Code Freeze: 5 Dec 2026, 8:00 AM BST**.
- **Anti-Cheat:** Dedicated team repo, meaningful custom code (no no-code primary tools). Never hard-code outcomes by ID—judges may re-seed and rename identifiers. Verify organizer paths locally before calling them.
- **Teamwork (10 marks):** Every member commits to their lane under their own GitHub account (judges inspect commit history), can explain their own code, and documents third-party library attributions in `README.md`.
- **Hygiene & Reproducibility (§14D):** Never commit `.env` or `*.db*`. Commit `.env.example`, config placeholder files (`slo.example.yaml`, `agent.example.yaml`), pinned dependencies (`requirements.txt`, `package-lock.json`), a `scripts/seed_reset.py` script that resets the untracked DB and loads shipped `fixtures/` directly by default (with an optional flag to invoke `make_fixtures.py` if present), and pass `ruff check` / `ruff format --check`.

## 2. 4-Person Lane Ownership & Conflict-Free Git Rules
Every OpenCode session MUST check `git branch` and `git status` before editing, stay on the assigned branch, and modify ONLY files inside that lane's folders:

| Member | Branch | Allowed Folders (Strict Lock) | OpenCode Go Setup | Core Ownership |
| :--- | :--- | :--- | :--- | :--- |
| **Person 1 (Core & Docs)** | `feat/person1-domain` | `domain/`, `docs/` | GLM-5 / Kimi K2.5 (`high`) | Pure Python 3.11+ domain models, `ports.py`, 8-stage pipeline, §17 errata math, `domain/guardrails.py` (5 guardrails), C4 + 5 ADRs. |
| **Person 2 (Tests & Seed)** | `feat/person2-tests` | `tests/`, `scripts/` | MiniMax M2.5 / Qwen3-Coder-Next (`medium`) | `test_architecture.py`, Scenarios `A–R` automated checks, `scripts/seed_reset.py`, organizer verification scripts. Never alter `fixtures/`. |
| **Person 3 (Backend & Agent)** | `feat/person3-backend` | `api/`, `worker/`, `agent/`, `adapters/`, `stack/` | Kimi K2.5 / GLM-5 (`medium`) | FastAPI + Uvicorn, SQLite-WAL (`busy_timeout=5000`) Event Store/Outbox/Idempotency, `google-genai`/`groq` bounded loop, `httpx` telemetry, OTel (`R13`), LB/Worker (`R17`). |
| **Person 4 (Frontend UI)** | `feat/person4-frontend` | `frontend/` | Kimi K2.5 (`low`) | React (Vite) + TS + Tailwind + shadcn/ui + Recharts. **Preserve existing theme/CSS variables.** Role switcher, SLO editor, exclusions, evidence, history, replay, `L0–L3`/Kill Switch, approvals. |

- **Shared Root Files (`AGENTS.md`, `README.md`, `.env.example`, `requirements.txt`, `slo.example.yaml`, `agent.example.yaml`):** Edit only on `main` after quick team sync to avoid merge conflicts.
- **Multi-Agent Workflow:** For any multi-file task, launch parallel read-only `@explore` subagents first to read `domain/ports.py` and `fixtures/`, then delegate code edits to `@general` subagents strictly within your lane's folders.

## 3. Tech Stack & Starter Reuse
- **Reuse Pack:** Copy verified organizer assets (`fixtures/corrected/`, `fixtures/advanced/`, `fixtures/agentic/`, `tools/`, `starter/`, `stack/`, `stack/lb/`, `tests/`).
- **Core (`domain/`):** Pure Python 3.11+ (`dataclasses`, `Protocol`, `enum`). Zero framework/DB/HTTP/LLM/OTel/Git/K8s imports—enforced by `tests/test_architecture.py`.
- **Backend (`api/`, `worker/`, `adapters/storage/`):** FastAPI + Uvicorn + Pydantic v2, SQLite-WAL (`busy_timeout=5000`) for Event Store + Transactional Outbox + Idempotency. Run 2+ API instances + separate Worker (`R17`). Inspect `stack/lb/nginx.conf`; because NGINX OSS only supports passive health checks, switch to **HAProxy** or **Traefik** if active `/ready` interval failover is required—if HAProxy/Traefik is used, update `stack/lb/` accordingly and document it in an ADR.
- **Agent & Telemetry (`agent/`, `adapters/`):** `google-genai` (primary) + `groq` (backup) + custom bounded loop; `httpx` (bounded PromQL/LogQL/TraceQL with circuit breakers); self-OTel spans/metrics/logs (`R13`).
- **Frontend (`frontend/`):** React (Vite) + TypeScript + Tailwind CSS + shadcn/ui + Recharts. Do not overwrite existing theme tokens, colors, or font setup.

## 4. Hexagonal Architecture & Patterns (§19)
- **Ports (`domain/ports.py`):** `MetricsQuery`, `LogQuery`, `TraceQuery`, `ChangeEvent`, `Remediation`, `Reasoning` (`llm|rules|fault`), `Notification`, `AuditStore`, `Clock`, `IncidentCommand`. All adapters config-swappable without code changes.
- **Patterns:** Pipes & Filters (8 stages: `Collect→Observe→Correlate→Attribute→Decide→Remediate→Verify→Learn`), Strategy+Spec, Chain of Responsibility, State, Command+Saga, Transactional Outbox, Event Sourcing+CQRS, Anti-Corruption Layer, Circuit Breaker/Bulkhead/Retry Budget, Domain Events.
- **Docs (`docs/`):** C4 Context/Container diagram + 5 ADRs—two mandatory: **(1) avoiding GitOps controller fights**, **(2) code-enforced guardrails outside the model**.

## 5. Part II, §17 Errata & Reliability Rules (Strict)
- **Corrected Math (`fixtures/corrected/`):**
  - **A:** `upstream_cx_overflow` queues first; `upstream_rq_pending_overflow` (`UO`) counts 503s; commit lowered both `maxConnections` and `http1MaxPendingRequests`.
  - **B:** 4,242 failing canary + 18/25,758 stable = `0.07%` (`0.7x` burn, healthy). Still report canary health and shed rate.
  - **D:** 3,600/32,400 = `11.1%` attempt error; 3 attempts/fail; load amp `total/(total-retry) ≈ 1.08x`.
  - **Errata #7/#8/#10:** Record commit, merge, and sync times separately; handle "evidence unavailable" from 1% trace sampling & trimmed Envoy stats; for per-pod client-side limits, scaling *does* reduce errors (do not claim scaling is useless unless shared ambient waypoint).
- **R7 & R9 (Collect/Correlate):** Catch broken `traceparent`, split tail sampler, dropped exemplars, and 90s Collector outage (labelled degraded mode, zero double-counting). Report failed joins as explicit gaps; treat orphan `CLIENT` spans as evidence.
- **R8 (Observe):** Dual-path SLI (request rows + `metric_series`), live config recompute (`99.9%→99%`) on stored data, explicit 5m/1h window assumption, 72h 1m counters across all 4 tiers, counter resets, scrape-gap no-data alert, latency SLI, per-merchant SLI (`M-1007`), low-traffic guard, Occurrences vs Timeslices toggle, OpenSLO/Prometheus rule export.
- **R10 (Attribute):** Classify 5xx/429 by `response_flags × reporter`; ingest all 4 change sources (`git`, `gitops`, `k8s_audit`, `feature_flag`); rank candidates by mechanism (never recency); separate author, merger, bot, and service account; resolve `fx-rates-service` vs `fx-rates-cache` by label normalization (never name similarity). `"hotfix"` is only a hint—only declared `EMERGENCY-` prefix or linked change-record ID counts as emergency.
- **R11, R12, R13:** GitOps Saga handles field-level revert conflicts, sync windows, and predicts Flux 10-min silent regressions. Verify separates `cause_removed` from `symptom_resolved` (Scenario M) with a **hold period** before closure. Platform emits its own OTel traces/metrics/logs, tracks its own SLO + dead-man's switch, and fires/clears all 3 `14B` alerts.
- **Failure, Survivability & Narratives (§7, R6, Scenario H):** A failed remediation escalates with the full evidence bundle and never loops. Platform status and history stay readable when the monitored service is completely down. Never present an invented percentage or model-stated confidence as a calibrated probability—in structured output OR operator-facing narrative text.
- **Required History Event Types (§9):** Record `incident_detected`, `indicator_computed`, `cause_attributed`, `cause_declined`, `severity_changed`, `plan_proposed`, `approval_requested`, `action_executed`, `action_replayed`, `action_refused`, `recovery_verified`, `incident_resolved`, and `incident_escalated` with timestamp (store UTC, display BST `UTC+6`), actor/role, entity ID, and note/before-after values.
- **Validation Order (§12):** (1) Schema (`400/422`) → (2) ID resolution (`404`, never substitute unknown IDs) → (3) **Idempotency** (`200` + `action_replayed`, BEFORE state checks) → (4) Auth/approval (`403/409`) → (5) State preconditions (`409`). Return distinct `409` codes (`{"error","message","detail"}`).

## 6. Bounded Agent, Autonomy & Guardrails (R15–R16)
- **Tools Only:** Allowlisted typed tools (`query_metrics`, `query_logs`, `get_trace`, `list_changes`, `propose_attribution`, `propose_plan`, `open_revert_pr`). Never mutate incident state directly. Persist full trajectories.
- **Safety Chain:** `human-recency (<30m) → emergency pattern/ID → self-heal ownership → sync window → idempotency → blast radius → autonomy level → approval`. Every refusal names its guard.
- **Autonomy Defaults:**
  - `L0` Observe: Kill Switch / read-only explanation.
  - `L1` Suggest: Attribution and the R11 Git revert PR flow (human confirms each step).
  - `L2` Act with approval: Non-idempotent/irreversible actions; anything targeting a recent-human, emergency, or self-heal object is **never above `L2`** and always passes through the safety chain first.
  - `L3` Act within guardrails: Safe, idempotent, reversible single-route retry/refresh/circuit-break. Demo the same action held at `L2` and executed at `L3`.
- **Human Closure & Timeout:** Closure is by a human only, exclusively from `VERIFYING` with a recorded verification and closure record (refuse otherwise). Approval timeouts escalate; never auto-approve.
- **5 Code Guardrails (`domain/guardrails.py`, never prompts):** `Input` (flag prompt injection as evidence — Q), `Tool` (allowlist/schema/dry-run/idempotency), `Output` (JSON schema + real evidence IDs + no invented/model-stated probabilities — R), `Policy` (safety chain; model cannot raise autonomy), `Budget` (max steps/tools/tokens/time/actions-per-hr + loop stop — R).

## 7. UI/UX (15 Marks), Checkpoints & Cut Order
- **Required UI Features:** Role switcher (SRE, Platform, Service Owner, Manager), live SLO config editor + exclusions breakdown, clickable evidence query links, incident/decision history view, clearly labelled degraded/read-only banner, step-by-step trajectory replay, `L0–L3` autonomy switch, Kill Switch, Approve/Edit/Reject/Take Over/Close controls, Scenario `A–R` loader.
- **API ↔ UI Contract:** Every incident payload returned by `api/` to `frontend/` must include structured `sli` + `exclusions`, `status`, `attribution` (or declined/missing-evidence gap), `safety_refusals`, `history` (stored UTC, rendered BST `UTC+6`), `trajectory`, `autonomy_level`, and `narrative` (verified facts only, zero invented probabilities).
- **CP1 (4 Dec, 4:00 PM):** Hexagonal `domain/` + `test_architecture.py`, SQLite-WAL + FastAPI, Scenarios `A–D` end-to-end, UI showing live SLO recompute + exclusions + role switcher + history view, C4 + 2 mandatory ADRs.
- **CP2 (4 Dec, 10:00 PM):** Scenarios `E–M, Q, R` (all P0 + P1), bounded agent + 5 guardrails + `L2→L3` & Kill Switch + trajectory replay UI, live `stack/` OTel/Prom/Loki/Tempo + LB (`R17`) + Worker, config adapter swap demo.
- **Code Freeze (5 Dec, 8:00 AM):** Scenarios `N–P`, full `R8` (72h, `M-1007`, low-traffic, Occurrences/Timeslices, export), `R13` (3 alerts, own SLO, dead-man's switch), `R14` (calibration, PIR, visible correction reuse), chaos/replay tests + `docs/EVIDENCE.md`, 5 ADRs, `README.md` (setup, config, start commands, demo roles, seed/reset, AI approach/limitations, dependencies, attribution), and 3-min demo script + frozen commit SHA. If any P2/P3 item (including `R14`) is cut, state it honestly in `README.md` limitations.
- **Priority Tiers & Cut Order (trim `P3 → P2 → P1`; NEVER cut `P0`; document any cuts in `README.md`):**
  - **P0 (Must ship):** R1–R6, Scenarios `A–H`, Hexagonal core + `test_architecture.py`, 5 code guardrails, core UI (SLI/exclusions, role switcher, evidence, history, approvals), `scripts/seed_reset.py`, `README.md`.
  - **P1 (High-value Part II):** Scenarios `I–M, Q, R`, bounded agent + trajectory replay, `L2→L3` & Kill Switch, LB failover (`R17`).
  - **P2 (Secondary Part II):** Scenarios `N–P`, full live `stack/` OTel outage/split drills, Flux 10-min regression prediction, `R14` correction reuse.
  - **P3 (Trim first):** Extra `variants/`, OpenSLO/Prometheus rule export, optional Grafana dashboards.

## 8. Pre-Commit Check & Debrief
- Before committing, run `ruff check .`, `ruff format --check .`, `pytest`, `git status`, plus whichever organizer verification scripts exist locally (for example, `python tools/check_fixtures.py` and `python tests/check_cases.py`).
- End every task with 4 bullets: (1) Changes made, (2) Rules/guardrails enforced, (3) Tests/commands + results, (4) Risks or next step.