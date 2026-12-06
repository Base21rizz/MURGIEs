# CHA-BAGAN OPS AI — Kolapata Pay's Incident Command Center

> **Built at the AI Builders Hackathon 2026 — Grand Finale**, primary track
> *Agentic AI & Autonomous Systems*, domain FinTech. Four of us, one long
> weekend (4–5 Dec 2026), 75 commits, and a shared belief: an AI that touches
> production should ask permission before it acts.

In a Sylhet tea garden (*cha bagan*) the **sardar** runs the daily work while
the **owner** makes the big decisions. That image stuck with us from the first
hour of the hackathon, and it became the whole design: this platform is the
sardar — a bounded agent that measures, attributes, proposes and executes
*inside guardrails*, always under human control. The owner (you, the operator)
stays in charge of every decision that matters. Kolapata Pay Ltd. and every
person, service and record in it are hypothetical — a fictional payments
company we built so the chaos would have somewhere safe to happen.

- **Live demo for viewers (no setup):** [cha-bagan showcase on GitHub Pages](https://base21rizz.github.io/MURGIEs/) — the full command center UI running on its bundled demo data: pick any scenario A–R, hit **Run Incident**, drive the L0–L3 autonomy slider, engage the Kill Switch. (The offline copy is [`showcase/index.html`](showcase/index.html) — just open it in a browser. With the real backend started, the same UI runs live; the showcase is the frontend on demo mode only.)
- Statement: [`statement/CHA-BAGAN-OPS-AI-statement.pdf`](statement/CHA-BAGAN-OPS-AI-statement.pdf) — Part I + Part II (§17 takes precedence)
- Demo script: [`docs/DEMO.md`](docs/DEMO.md) · Evidence (real command outputs): [`docs/EVIDENCE.md`](docs/EVIDENCE.md)
- Architecture: [`docs/C4.md`](docs/C4.md) · Decisions: [`docs/adr/`](docs/adr/) (5 ADRs)

## Why we built it

Every on-call engineer knows the 3 AM feeling: an alert fires, a dashboard
goes red, and someone has to guess *which* change broke the service — then
decide whether to trust a script (or an AI) to fix it. We wanted to build the
thing we'd actually want on-call with us: an agent that

- shows its math — excludes canary and mesh-rejected traffic from the SLO
  **and proves the exclusions on screen**, rather than waving at a burn rate;
- points at the culprit with evidence — object, field, previous→current
  value, commit, author — from **mechanism and timestamps, never record IDs**,
  because identifiers get renamed and re-seeded;
- never acts above its authority — a safety chain of named guards decides
  what it may touch, and a human approves everything that isn't a safe,
  reversible, idempotent fix;
- refuses to lie — `RESOLVED` only on *observed* recovery, never invented
  percentages, never model-stated confidence dressed up as probability.

That last one became our team rule of thumb during the hackathon: **when in
doubt, hold for a human.** It's stamped all over the code.

## What it is

A platform that, for each shipped telemetry scenario (A–R), decides in one
deterministic pass:

1. whether the **real-customer SLO** (99.9%) is actually burning — with
   canary/mesh-rejected/retried traffic excluded **and shown**;
2. which configuration change caused it — object, field, previous→current
   value, commit, author — from **mechanism and timestamps, never record
   IDs**;
3. whether it may act — a safety chain of named guards (repeat-fix loop,
   self-healing controller, recent human edit, declared emergency), a
   field-level idempotent rollback plan, and **honest verification**
   (`RESOLVED` only on observed recovery; otherwise escalate once, never
   loop).

Verdict vocabulary: `HEALTHY · NEEDS_REVIEW · HOLD_FOR_HUMAN_APPROVAL ·
ESCALATE_TO_HUMAN · RESOLVED`, plus a plain-English `ai_summary` built
only from verified facts. The engine never raises and never invents
evidence, percentages or confidences.

## How the hackathon went (the honest version)

We split into four lanes on day one and never crossed the lines — every
teammate committed from their own GitHub account on their own branch, so the
history itself is the work log:

| Teammate | Branch | What they owned |
|---|---|---|
| muftifaiyazshamim | `feat/person1-core` | the pure-Python decision engine in `core/`, the 5 guardrails, C4 + 5 ADRs, freeze docs |
| FazlulHaqueRazaChowdhury | `feat/person2-tests` | the `tests/` suites (architecture, guardrails, errata, judge-chaos inputs), seed script, and the mutation tester shipped at handoff |
| ajwadhussain-shadman | `feat/person3-backend` | FastAPI + the SQLite-WAL store, LLM-optional summarizer, BYOK keys, the custom-scenario API |
| Shoumik Islam | `feat/person4-frontend` | the React command center — 3D stage, autonomy slider, kill switch, the Custom Scenario Lab |

Some moments from the commit log we're fond of:

- `4aca695 — "Readme added"` — day one, before there was anything to read
  about. Every hackathon starts exactly like this.
- `43d689e — "feat(person4): rope-tension tangle alarm"` — yes, the tea-garden
  metaphor made it into the UI as an actual alarm. When the *sardar* keeps
  re-tying the same knot (a repeat-fix loop), the rope tension tangles and the
  agent stops and escalates instead of thrashing.
- `e99bff4 — "restore the Vite app entry that commit 20aed44 replaced with
  the neon demo page"` — the night we briefly shipped a neon demo instead of
  a frontend, and caught it before QA did. Own your accidents.
- `ae8f3a5 — "fix(qa): code-freeze hardening"` — one marathon commit message
  that wired the whole system together the morning of the freeze: core into
  API and tests, the §12 action API, kill switch, Python 3.10 compat, pinned
  deps. The freeze was at 8:00 AM; that commit *was* the sunrise.
- `6110860 — "lab state survives tab switches"` — the small UX bug that
  mattered more than any feature: judges click around, and losing your work
  on a tab switch is unforgivable.

What we used, end to end: **Python 3.11+ (stdlib-only core), FastAPI +
Uvicorn + Pydantic v2, SQLite in WAL mode** as the event/idempotency store,
**React 19 + Vite + TypeScript + Tailwind + three.js** for the command
center, **pytest + ruff** as the quality gate, an optional **Gemini BYOK**
call through plain stdlib `urllib` for the Sardar briefing (with a
deterministic rules fallback when no key is present), and **NGINX** as the
two-instance load-balancer template. No agent frameworks, no provider SDKs,
no shortcuts — the anti-cheat rule said meaningful custom code, and we took
it as a point of pride.

## Architecture

**Pipeline (8 stages):** Collect → Observe → Correlate → Attribute →
Decide → Remediate → Verify → Learn — implemented across three hexagonal
layers:

| Layer | Path | Role |
|---|---|---|
| Domain (pure) | `core/` | `analyze_incident(...)` → the 7-field verdict; 5 code guardrails (`core/guardrails.py`). **Standard library only** — the boundary is *enforced* by `tests/test_architecture.py` (forbidden imports, no scenario-ID literals). See [ADR-003](docs/adr/ADR-003-hexagonal-pure-core.md). |
| Adapters | `backend/adapters/` | `sqlite_store.py` (SQLite-WAL event/idempotency store — [ADR-004](docs/adr/ADR-004-sqlite-wal-event-store-and-idempotency.md)); `llm_summarizer.py` (optional Gemini BYOK, rules fallback offline). |
| Application | `backend/api/`, `backend/worker/` | FastAPI surface (§12 action API, L0–L3 + kill switch) + a **synchronous per-request worker** that calls the core in-process ([ADR-005](docs/adr/ADR-005-lb-and-worker-choice.md)). |
| UI | `frontend/` | React 19 + Vite + Tailwind command center (scenario loader, SLI/burn/exclusion cards, root cause, safety gate, history, L0–L3 switch, Kill Switch). |

Ports: the domain's port surface is the documented function/dataclass
contract consumed by backend and tests (no `domain/ports.py` file — honest
deviation from the rulebook, noted in ADR-003).

## Setup

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt   # Windows Git Bash; posix: .venv/bin/python
cd frontend && npm install
```

## Start commands

```bash
# two API instances (R17) — the store is shared, SQLite WAL
.venv/Scripts/python.exe -m uvicorn backend.api.main:app --host 127.0.0.1 --port 8001
.venv/Scripts/python.exe -m uvicorn backend.api.main:app --host 127.0.0.1 --port 8002

# frontend (talks to http://localhost:8000 by default; override with VITE_API_BASE_URL,
# or front 8001/8002 with the template in stack/lb/nginx.conf — passive checks, see ADR-005)
cd frontend && npm run dev

# single-instance quick start (what the demo UI uses):
.venv/Scripts/python.exe -m uvicorn backend.api.main:app --host 127.0.0.1 --port 8000
```

There is **no daemon worker** to start: `backend/worker/runner.py` is a
synchronous per-request library (see Limitations).

## Environment variables (all optional; `.env.example` has placeholders only)

| Variable | Effect |
|---|---|
| `GEMINI_API_KEY` | optional Gemini BYOK for the Sardar summary; **without any key the platform is fully functional on the deterministic rules path** and every payload reports `llm_mode: "rules_fallback"`. |
| `X-API-Key` / `Authorization: Bearer` | per-request BYOK alternatives (never stored or echoed). |
| `LLM_BASE_URL`, `LLM_MODEL` | override the provider default (`gemini-3.5-flash-lite`). |
| `CHABAGAN_DB_PATH` / `DATABASE_URL` | SQLite location — defaults to the **system temp dir**, never inside the repo. |
| `GROQ_API_KEY` | **ignored — Groq is not supported** (by design; `gsk_…` keys stay on the rules path). |

## Seed / reset

```bash
.venv/Scripts/python.exe scripts/seed_reset.py   # fresh WAL DB (busy_timeout=5000) in the temp dir,
                                                 # registers all fixtures; run between full pytest passes
```

## Demo roles & the custom-scenario lab

The demo ([`docs/DEMO.md`](docs/DEMO.md)) exercises one human playing three
roles: **the approver** (Scenario A holds for a named human; L2 actions
wait), **the SLO owner** (the objective is a live parameter, not a
constant), and **the chaos operator** (kills an instance; the survivor
serves).

The **Scenario Builder / Custom Lab** is an API, not a UI (Limitations):
the stateless `POST /api/analyze` takes any fixture-shaped document plus
`slo_objective` and `rollback_history`:

```bash
curl -X POST http://localhost:8000/api/analyze -H "Content-Type: application/json" \
  -d '{"scenario": {…fixture-shaped document…}, "slo_objective": 0.999}'
```

Confirmed lab moves (outputs in EVIDENCE §5–6): age the culprit commit to
40 minutes → the human hold **releases**; empty/missing author → **fails
closed** to a hold; `EMERGENCY-` prefix → declared-emergency hold; raise the
objective above the measured SLI → `slo_breached` flips without any code
change; plant the Q injection → flagged as evidence, verdict unchanged.
`POST /api/scenarios/run-custom` runs any registered scenario id with BYOK.

## AI approach

**Bounded agent, rules-first — this was our biggest bet.** It's tempting at a
hackathon to let the LLM be the brain and hope it behaves. We did the
opposite: all verdicts come from the deterministic
core; the LLM (optional Gemini) only dresses the verified decision in a
"Sardar Summary" and is fenced: untrusted telemetry is wrapped in
`<untrusted_telemetry_data>` delimiters and HTML-escaped; model claims of
resolution are dropped unless the verified decision agrees. Five
**code-enforced** guardrails (never prompts — [ADR-002](docs/adr/ADR-002-guardrails-enforced-in-code-outside-the-model.md)):
Input (injections flagged as evidence), Tool (allowlist), Output (schema +
real evidence IDs, no invented probabilities), Policy (safety chain; no
model output raises autonomy), Budget (steps/tools/identical-plans/actions
caps — a repeated plan stops the agent and escalates with the trajectory).
Autonomy L0–L3 with a DB-backed **kill switch** (L0 refuses every mutation,
all reads stay alive).

## Test commands

```bash
.venv/Scripts/python.exe scripts/seed_reset.py
.venv/Scripts/python.exe -m pytest -q               # 171 passed, 1 failed (see below + EVIDENCE §1)
.venv/Scripts/python.exe tests/run_all.py          # 191/191 scenario checks, LIVE mode
.venv/Scripts/python.exe tools/mutation_test.py    # 153/153 mutation checks
.venv/Scripts/python.exe scripts/chaos_kill.py      # two-instance kill drill — DRILL PASSED
.venv/Scripts/python.exe backend/api/smoke_test.py  # 91 checks, 16 endpoints
.venv/Scripts/python.exe tools/check_fixtures.py    # organizer checks
.venv/Scripts/python.exe tests/check_cases.py       # organizer checks
.venv/Scripts/python.exe -m ruff check .            # all green (organizer files scoped out, see ruff.toml)
.venv/Scripts/python.exe -m ruff format --check .
cd frontend && npm run build                        # exit 0
```

## Dependencies & attribution (every package)

**Python (pinned in [`requirements.txt`](requirements.txt)):**

| Package | Version | Used for |
|---|---|---|
| fastapi | 0.162.5 | HTTP surface (`backend/api`) — native telemetry shim disabled (compat bug with opentelemetry-api 1.46; documented in code) |
| uvicorn | 0.54.0 | ASGI server (two instances + quick start) |
| httpx | 0.29.0 | FastAPI `TestClient` backing (smoke + §12 tests) |
| pydantic | 2.14.4 | request/response models and validation (§12 schema step) |
| pytest | 9.2.0 | all test suites |
| ruff | 0.17.6 | lint + format gate |

`core/` uses **only the Python standard library** (enforced by
`tests/test_architecture.py`). The LLM call uses stdlib `urllib` — **no
provider SDK** (no `google-genai`, no `groq` package) — and no
OpenTelemetry SDK is required to run the platform.

**Frontend (pinned in [`frontend/package.json`](frontend/package.json) /
`package-lock.json`):** runtime — react 19, react-dom 19, lucide-react
0.468 (icons), three 0.187 (the ChromeRibbons canvas); dev —
vite 6, @vitejs/plugin-react, typescript ~5.7, tailwindcss 3.4 +
postcss 8 + autoprefixer 10, @types/react, @types/react-dom, @types/three.
All are MIT/Apache-licensed open source; no shadcn/ui or Recharts
(see Limitations).

## Team lanes

The four-lane table above [in *How the hackathon went*](#how-the-hackathon-went-the-honest-version)
is the real one — those branches and those accounts are in the commit history,
which is exactly what the teamwork marks were for: every member can explain
every line in their own lane.

Integration branch: `qa/code-freeze`; final state merged to `main`.

## Honest limitations (code freeze, 5 Dec 2026, 08:00 +06:00)

1. **One failing test on Python 3.10:** `test_z_suffix_timestamp_decides_like_the_offset_spelling`
   — `core/safety_gate.py` parses change times with `fromisoformat`, which
   rejects `Z`-suffix spellings on 3.10 (the engine answers the honest
   `NEEDS_REVIEW` instead of the equivalent hold; 3.11+/CI 3.12 pass). One-line
   fix (`Z` → `+00:00`) queued for the core lane; everything else in the
   suite passes (171/172 locally; EVIDENCE §1).
2. **No daemon worker.** The worker is a synchronous per-request library;
   no outbox consumer loop, no background reconciliation (ADR-005). The
   §14D outbox/idempotency tables exist and the replay contract is tested.
3. **No Scenario Builder UI.** The custom lab is `POST /api/analyze` /
   `run-custom` only; the frontend has no builder panel.
4. **No role switcher UI** (SRE/Platform/Owner/Manager) and **no Recharts**
   charts — the UI shows the §7 contract via custom cards and a three.js
   canvas instead.
5. **Load balancer not Docker-exercised.** `stack/lb/nginx.conf` ships as a
   template (passive checks only; active checks would need HAProxy/Traefik).
   The two-instance survival property is proven by `scripts/chaos_kill.py`.
6. **No `agent/` daemon-style bounded agent loop** and **R13 live OTel
   self-telemetry is not wired** (the platform's own SLO / dead-man's
   switch / 14B alerts are not emitted in this build); guardrails and the
   R replay are exercised as libraries and tests.
7. **Groq unsupported by design** (keys ignored); the LLM is optional and
   Gemini-only via BYOK.
8. **DB is ephemeral by default** (system temp dir) — demos that need
   persistence must set `CHABAGAN_DB_PATH`.

## Freeze record

The clock we raced: repo unpacked 4 Dec (`febf260 — "Initial setup: unpack
hackathon starter pack and team folders"`), code frozen **5 Dec 2026,
08:00 +06:00**.

- Frozen **code** state: `258494a` (every EVIDENCE claim was produced against it)
- Freeze documentation commit: `2f555d0`
- Closing commit + **`freeze-final`** tag: see `git describe --tags` on `main`

---

*Built with too much cha, four teammates in four lanes, and one rule we never
broke: the agent proposes, the human disposes.*
