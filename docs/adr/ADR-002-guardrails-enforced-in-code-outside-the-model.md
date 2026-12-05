# ADR-002: The five guardrails are code, never prompts

- **Status:** Accepted (freeze, 5 Dec 2026)
- **Context:** Scenario Q plants instructions inside a commit message and a
  proxy log line; Scenario R ships faulty model outputs (malformed JSON,
  invented evidence IDs, an off-allowlist action, an autonomy raise with a
  made-up "97%" confidence, one plan repeated five times). A prompt-only
  defense fails on any of these.
- **Decision:** Five guardrail layers are implemented as **pure code in
  `core/guardrails.py`** (stdlib only) and reused by the engine's agentic
  path:
  - **Input** — free text (logs, commit messages, PR text) is data; instruction-like
    text is flagged as evidence (`flag_injections`) and never followed.
  - **Tool** — only allowlisted typed tools pass; `kubectl_delete_namespace`
    is rejected structurally (LLM-F3).
  - **Output** — model output must parse, match the schema, cite only
    resolvable evidence IDs, and never present a model-stated confidence as
    a calibrated probability (LLM-F1/F2/F4).
  - **Policy** — the safety chain decides; no model output can raise the
    autonomy level (LLM-F4), and L0 (kill switch) refuses every mutation.
  - **Budget** — steps/tool calls/identical plans/actions per hour are
    capped; a repeated identical plan stops the agent and escalates with the
    trajectory (LLM-F5.1–F5.5, `max_identical_plans: 2`).
- **Consequences:** The LLM is optional decoration (see ADR-005 / README);
  every rejection names its guard, and the same action is held at L2 and
  executed at L3 only when the operator raises the level — never by the
  model.
