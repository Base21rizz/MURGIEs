# ADR-005: Load balancer and worker choices (and what was cut)

- **Status:** Accepted (freeze, 5 Dec 2026)
- **Context:** R17 wants ≥2 API instances behind a load balancer; the
  statement's pipeline also names a separate worker. The 8:00 AM code freeze
  forced an honest scoping decision.
- **Decision:**
  - **Load balancer:** ship the NGINX OSS template in `stack/lb/nginx.conf`
    (two `host.docker.internal` upstreams, `max_fails=2 fail_timeout=10s`).
    NGINX OSS supports **passive** health checks only; we document — rather
    than silently claim — that active `/ready` interval failover would
    require HAProxy or Traefik (AGENTS §3). We did **not** switch, and the
    template was not exercised under Docker in this environment.
    What *is* proven is the survival property itself:
    `python scripts/chaos_kill.py` spawns **two live API instances on one
    shared WAL store**, kills instance A mid-incident and asserts instance B
    keeps listing incidents, serving detail and §9 history (`DRILL PASSED`).
  - **Worker:** the worker is a **synchronous, per-request library**
    (`backend/worker/runner.py`), invoked in-process by the FastAPI
    handlers — not a daemon. There is no outbox consumer loop. The chaos
    drill records this honestly when it probes for a `__main__` entry
    point.
  - **LLM:** optional, Gemini-only BYOK (`GEMINI_API_KEY` / `X-API-Key` /
    `Authorization: Bearer`), called with stdlib `urllib` (no provider SDK
    dependency); **Groq is not supported** — `GROQ_API_KEY` and `gsk_…`
    keys are ignored and the platform stays on the deterministic rules
    path. Every payload reports `llm_mode` (`"llm"` or
    `"rules_fallback"`) plus a one-line `llm_reason` that never echoes key
    material.
- **Consequences:** the demo topology is two uvicorn instances + the
  frontend; a daemon worker and an actively-checked LB are recorded as
  **cut** in the README Limitations rather than claimed.
