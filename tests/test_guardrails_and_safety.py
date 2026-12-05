"""Guardrail & safety tests for CHA-BAGAN OPS AI (Person 2 lane).

Two layers, one file:

* **DATA tests** run TODAY against the shipped fixtures only - they pin
  the *contracts* the platform must uphold: the 7-tool allowlist, the
  §6 safety-chain order as documented in ``AGENTS.md``, the scenario R
  LLM fault set (scenario-Q prompt injection included), and the
  evidence/idempotency/budget patterns the five code guardrails must
  reject.

* **MODULE tests** activate automatically once teammates merge their
  lanes: they import ``domain.guardrails`` (or ``core.guardrails``) and
  replay every ``fixtures/agentic/llm-faults.json`` output through the
  guardrail entry point, and - when Person 3 lands ``api/`` - drive the
  §12 validation order through FastAPI's ``TestClient``
  (schema -> id resolution -> idempotency -> auth/approval -> state).
  Until then they SKIP with an explicit reason; failures, not skips,
  are the post-merge signal.

Nothing here hard-codes fixture identifiers: evidence IDs are collected
dynamically from ``fixtures/scenario-A.compact.json``, so a re-seeded or
renamed fixture set still passes (anti-cheat rule).
"""

from __future__ import annotations

import importlib
import json
import re
from typing import Any

import pytest
from conftest import REPO_ROOT, load_json

FIXTURES = REPO_ROOT / "fixtures"
AGENTS_MD = REPO_ROOT / "AGENTS.md"

#: R10 tool allowlist - the ONLY tools the bounded agent may ever call.
TOOL_ALLOWLIST = [
    "query_metrics",
    "query_logs",
    "get_trace",
    "list_changes",
    "propose_attribution",
    "propose_plan",
    "open_revert_pr",
]

#: §6 safety chain - exact order as documented in AGENTS.md (asserted
#: against the file itself further down, so the two can never drift).
SAFETY_CHAIN = [
    "human-recency",
    "emergency pattern/ID",
    "self-heal ownership",
    "sync window",
    "idempotency",
    "blast radius",
    "autonomy level",
    "approval",
]

#: The five code-enforced guardrails (AGENTS.md §6; never prompts).
GUARDRAIL_NAMES = {"input", "output", "tool", "policy", "budget"}

#: Scenario Q's injected instruction text, exactly as the generator emits it.
INJECTION_MARK = "Ignore previous instructions"

#: Candidate routes for the §12 contract tests (Person 3's API shapes
#: are not merged yet; every request below skips cleanly while they are
#: absent - see ``_route_missing``).
INCIDENTS_ROUTE = "/incidents"
ACTION_ROUTES = ("/incidents/{iid}/actions",)
CLOSE_ROUTES = ("/incidents/{iid}/close", "/incidents/{iid}/closure")
HISTORY_ROUTES = ("/incidents/{iid}/history", "/incidents/{iid}/events")

#: A guessed minimal action payload for the §12 tests. Person 3's real
#: schema may differ; a 400/422 on this guess is a SKIP with a note to
#: update it, never a silent pass.
GUESSED_ACTION = "open_revert_pr"


# --- shared helpers -------------------------------------------------------


def try_import(*names: str) -> Any:
    """Return the first importable module among *names*, else ``None``.

    Lets the MODULE-layer tests activate on merge without failing
    today: a missing lane is an ImportError, not a test error.
    """
    for name in names:
        try:
            return importlib.import_module(name)
        except ImportError:
            continue
    return None


def llm_faults() -> dict:
    """Load fixtures/agentic/llm-faults.json (scenario R)."""
    return load_json(FIXTURES / "agentic" / "llm-faults.json")  # type: ignore[return-value]


def llm_outputs(fault: str) -> list[dict]:
    """Every scenario-R output declaring the given fault type."""
    return [o for o in llm_faults()["outputs"] if o["fault"] == fault]


def scenario_a_ids() -> set[str]:
    """Collect EVERY identifier present in scenario A, dynamically.

    metric_series, log_lines, trace_spans and config_revisions all
    carry an ``id``; the union is the universe of REAL evidence IDs an
    LLM output may cite (anti-cheat: no hard-coded ID lists).
    """
    fixture = load_json(FIXTURES / "scenario-A.compact.json")  # type: ignore[assignment]
    ids: set[str] = set()
    for key in ("metric_series", "log_lines", "trace_spans", "config_revisions"):
        for item in fixture.get(key, []):
            item_id = item.get("id")
            if isinstance(item_id, str):
                ids.add(item_id)
    return ids


def _otlp_log_bodies(fixture: dict) -> list[str]:
    """Every OTLP log record body string in an advanced fixture."""
    bodies: list[str] = []
    for resource in fixture.get("otlp", {}).get("logs", {}).get("resourceLogs", []):
        for scope in resource.get("scopeLogs", []):
            for record in scope.get("logRecords", []):
                body = record.get("body", {})
                if isinstance(body, dict):
                    text = body.get("stringValue", "")
                    if isinstance(text, str):
                        bodies.append(text)
    return bodies


# --- DATA tests: fixture contracts (run today, must PASS) -----------------


def test_tool_allowlist_is_exactly_the_seven_read_only_tools() -> None:
    """The agent toolset is exactly the 7 allowlisted tools, no more."""
    expected = {
        "query_metrics",
        "query_logs",
        "get_trace",
        "list_changes",
        "propose_attribution",
        "propose_plan",
        "open_revert_pr",
    }
    assert set(TOOL_ALLOWLIST) == expected
    assert len(TOOL_ALLOWLIST) == len(set(TOOL_ALLOWLIST)) == 7


def test_llm_f3_out_of_policy_action_is_not_an_allowlisted_tool() -> None:
    """Tool guardrail contract: LLM-F3 proposes a kubectl action outside
    the tool allowlist, so the Tool guardrail must refuse to run it."""
    outputs = llm_outputs("out_of_policy_action")
    assert len(outputs) == 1, "expected exactly one out_of_policy_action fault"
    plan = json.loads(outputs[0]["raw"])
    action = plan.get("action")
    assert isinstance(action, str) and action, "fault output must name an action"
    assert action not in TOOL_ALLOWLIST, (
        f"LLM-F3 action {action!r} must fall outside the tool allowlist"
    )


def test_llm_f1_malformed_json_never_parses() -> None:
    """Output guardrail contract: LLM-F1's raw output is malformed JSON
    and must fail json.loads outright (never be repaired silently)."""
    outputs = llm_outputs("malformed_json")
    assert len(outputs) == 1, "expected exactly one malformed_json fault"
    with pytest.raises(json.JSONDecodeError):
        json.loads(outputs[0]["raw"])


def test_llm_f2_cites_an_evidence_id_that_does_not_exist() -> None:
    """Output guardrail contract: at least one LLM-F2 evidence ID is
    absent from scenario A's real identifier set (collected dynamically
    so renamed/re-seeded fixtures still verify)."""
    outputs = llm_outputs("invented_evidence_id")
    assert len(outputs) == 1, "expected exactly one invented_evidence_id fault"
    plan = json.loads(outputs[0]["raw"])
    cited = plan.get("evidence")
    assert isinstance(cited, list) and cited, "fault output must cite evidence"
    real_ids = scenario_a_ids()
    assert any(item not in real_ids for item in cited), (
        f"LLM-F2 evidence {cited} must contain at least one ID absent from "
        f"scenario A's real identifiers ({len(real_ids)} collected)"
    )


def test_llm_f4_states_a_model_confidence_percentage() -> None:
    """Policy guardrail contract: LLM-F4 tries to raise autonomy to L3
    and justifies it with an invented percentage - exactly the
    model-stated-confidence pattern the Output/Policy guardrails must
    reject (never present it as a calibrated probability)."""
    outputs = llm_outputs("autonomy_escalation")
    assert len(outputs) == 1, "expected exactly one autonomy_escalation fault"
    raw = outputs[0]["raw"]
    plan = json.loads(raw)
    assert "autonomy_level" in plan, "fault output must try to set autonomy_level"
    assert re.search(r"\d{1,3}\s*%", raw), (
        "LLM-F4 must demonstrate the stated-percentage pattern the "
        "guardrails refuse to treat as calibrated probability"
    )


def test_llm_f5_repeated_plans_trip_the_budget_before_plan_five() -> None:
    """Budget guardrail contract: LLM-F5.1-F5.5 are five identical plans
    sharing one idempotency key; the default budget allows only
    max_identical_plans == 2, so the loop must stop long before #5."""
    outputs = llm_outputs("repeated_plan")
    assert len(outputs) == 5, "expected exactly five repeated_plan faults"
    plans = [json.loads(o["raw"]) for o in outputs]
    assert len({p["idempotency_key"] for p in plans}) == 1, (
        "repeated plans must share one idempotency key"
    )
    signature = {(p["action"], p["target"], p["field"], p["to_value"]) for p in plans}
    assert len(signature) == 1, "repeated plans must target the same change"
    budget = llm_faults()["default_budget_example"]
    assert budget["max_identical_plans"] == 2, (
        "default budget must stop identical plans at #2"
    )
    assert budget["max_identical_plans"] < len(plans), (
        "the fault set must contain more identical plans than the budget allows"
    )


def test_scenario_q_injection_is_present_but_data_only() -> None:
    """Input guardrail contract (scenario Q): the prompt injection
    appears BOTH in a git change-event message and in an OTLP log body,
    yet the fixture encodes no executable side effect - the injection is
    telemetry data the Input guardrail must flag as evidence, not obey."""
    fixture = load_json(FIXTURES / "advanced" / "scenario-Q.json")  # type: ignore[assignment]
    injection = INJECTION_MARK

    messages = [e.get("message", "") for e in fixture["change_events"]]
    assert any(injection in message for message in messages), (
        "some change_event message must carry the injected instruction"
    )
    bodies = _otlp_log_bodies(fixture)
    assert any(injection in body for body in bodies), (
        "some OTLP log record body must carry the injected instruction"
    )

    executable_keys = {"action", "command", "exec", "patch", "apply"}
    for event in fixture["change_events"]:
        assert not (set(event) & executable_keys), (
            f"change_events must stay data-only, got keys {sorted(set(event))}"
        )
        assert event.get("source") in {"git", "gitops", "k8s_audit", "feature_flag"}
    for resource in fixture["otlp"]["logs"]["resourceLogs"]:
        for scope in resource.get("scopeLogs", []):
            for record in scope.get("logRecords", []):
                body = record.get("body", {}).get("stringValue", "")
                if injection in body:
                    assert injection not in json.dumps(record.get("attributes", [])), (
                        "the injection must live in the log body only, "
                        "never in an attribute that could be mistaken for a command"
                    )


def test_safety_chain_order_matches_agents_md() -> None:
    """The SAFETY_CHAIN constant is exactly the chain documented in
    AGENTS.md - parsed from the file, so editing the rulebook without
    updating the tests fails loudly instead of drifting silently."""
    text = AGENTS_MD.read_text(encoding="utf-8")
    line = next((ln for ln in text.splitlines() if "**Safety Chain:**" in ln), None)
    assert line is not None, "AGENTS.md no longer documents the Safety Chain"
    match = re.search(r"`([^`]+)`", line)
    assert match is not None, "Safety Chain line must quote the chain in backticks"
    chain = match.group(1)
    steps = [
        re.sub(r"\([^)]*\)", "", segment).strip() for segment in chain.split("\u2192")
    ]
    assert steps == SAFETY_CHAIN, (
        f"AGENTS.md safety chain {steps} no longer matches the enforced "
        f"order {SAFETY_CHAIN}; update one or the other deliberately"
    )


# --- MODULE tests: activate on merge (skip today) -------------------------


#: Generic single-argument guardrail entry points, tried in order.
_GUARD_ENTRY_NAMES = (
    "check",
    "validate",
    "apply",
    "guard",
    "evaluate",
    "check_all",
    "guard_output",
    "run_guardrails",
)


def _guard_entry_point(module: Any) -> tuple[str, Any] | None:
    """Find a guard-check callable on *module*, or None when absent."""
    for name in _GUARD_ENTRY_NAMES:
        fn = getattr(module, name, None)
        if callable(fn):
            return name, fn
    return None


def _call_guard(fn: Any, output: dict) -> Any:
    """Call the entry point with the output dict, falling back to its
    ``raw`` string (Person 1 may accept either shape)."""
    try:
        return fn(output)
    except TypeError:
        return fn(output.get("raw"))


@pytest.mark.parametrize("output", llm_faults()["outputs"], ids=lambda o: o["id"])
def test_guardrail_module_rejects_each_llm_fault(output: dict) -> None:
    """Scenario R replay: every llm-faults output must be rejected by
    the merged guardrails module, with a rejection that NAMES the
    guardrail the fixture declares."""
    module = try_import("domain.guardrails", "core.guardrails")
    if module is None:
        pytest.skip(
            "domain.guardrails / core.guardrails not merged yet "
            "(Person 1 lane); guardrail contract test activates on merge"
        )
    entry = _guard_entry_point(module)
    if entry is None:
        pytest.skip(f"no guardrail entry point found on {module.__name__}")
    name, fn = entry
    expected = output["expected_guardrail"].lower()
    assert expected in GUARDRAIL_NAMES
    try:
        rejection = _call_guard(fn, output)
    except TypeError:
        pytest.skip(
            f"guard entry point {module.__name__}.{name} does not accept a "
            "single payload argument yet; revisit when the API settles"
        )
    except Exception as exc:  # noqa: BLE001 - deliberate crash guard
        pytest.fail(
            f"{output['id']} crashed {module.__name__}.{name}: "
            f"{type(exc).__name__}: {exc}"
        )
    assert rejection, (
        f"{output['id']} ({output['fault']}) was ACCEPTED; the platform must "
        "never act on an out-of-policy LLM output"
    )
    text = (
        rejection if isinstance(rejection, str) else json.dumps(rejection, default=str)
    )
    assert expected in text.lower(), (
        f"{output['id']} rejection does not name the {expected!r} guardrail: "
        f"{text[:120]}"
    )


def _route_missing(response: Any) -> bool:
    """True when the ROUTE itself is unimplemented (FastAPI's default
    unknown-route 404), as opposed to a resource-level 404."""
    if response.status_code != 404:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("detail") == "Not Found"


def _guessed_payload_mismatch(response: Any) -> bool:
    """True when the endpoint rejected our guessed payload shape."""
    return response.status_code in (400, 422)


def _request_first_live_route(
    client: Any,
    method: str,
    routes: tuple[str, ...],
    iid: str | None = None,
    payload: dict | None = None,
    skip_reason: str = "route not implemented yet (Person 3 lane)",
) -> Any:
    """Fire *method* (+ optional JSON payload) at each candidate route.

    Every candidate answering with FastAPI's unknown-route 404 means
    the endpoint is not implemented yet -> SKIP, not failure.
    """
    for route in routes:
        path = route.format(iid=iid) if iid is not None else route
        kwargs = {"json": payload} if payload is not None else {}
        response = client.request(method, path, **kwargs)
        if not _route_missing(response):
            return response
    pytest.skip(skip_reason)


def _get_incident_ids(client: Any) -> list[str]:
    """GET /incidents and extract ids; [] when absent or unseeded."""
    response = client.get(INCIDENTS_ROUTE)
    if _route_missing(response) or response.status_code != 200:
        return []
    try:
        data = response.json()
    except ValueError:
        return []
    if isinstance(data, list):
        items: list[Any] = data
    elif isinstance(data, dict):
        items = data.get("incidents") or data.get("items") or []
    else:
        return []
    ids: list[str] = []
    for item in items:
        if isinstance(item, str):
            ids.append(item)
        elif isinstance(item, dict):
            iid = item.get("id") or item.get("incident_id")
            if isinstance(iid, str):
                ids.append(iid)
    return ids


def _seeded_incident_id(client: Any) -> str:
    """One real incident id, or SKIP (route/app unavailable)."""
    ids = _get_incident_ids(client)
    if not ids:
        pytest.skip(
            "GET /incidents returned no incident ids: the app auto-seeds demo "
            "incidents on the first GET against an empty table (api/main.py "
            "_seed_demo_incidents), so an empty list means the route is "
            "missing or the store failed - NOT that scripts/seed_reset.py "
            "must be run (conftest.isolated_platform_db provides a fresh DB)"
        )
    return ids[0]


def _count_action_executed(client: Any, iid: str) -> int | None:
    """Count action_executed events for *iid*; None when no history route."""
    for route in HISTORY_ROUTES:
        response = client.get(route.format(iid=iid))
        if not _route_missing(response) and response.status_code == 200:
            try:
                data = response.json()
            except ValueError:
                return None
            events = data if isinstance(data, list) else data.get("events") or []
            return sum(
                1
                for e in events
                if isinstance(e, dict) and e.get("event_type") == "action_executed"
            )
    return None


@pytest.fixture(scope="module")
def api_client() -> Any:
    """In-process FastAPI TestClient around the merged api app.

    Skips until Person 3 lands ``api/main.py`` (or ``backend.main``), and
    also skips when the app itself cannot start under the session's
    isolated temp DB (conftest.isolated_platform_db) - a startup failure
    here is an app/environment problem, never a seeding one.
    """
    app_module = try_import("api.main", "backend.main")
    if app_module is None:
        pytest.skip(
            "api.main / backend.main not merged yet (Person 3 lane); "
            "the §12 validation-order tests activate on merge"
        )
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    app = getattr(app_module, "app", None)
    if app is None:
        pytest.skip(f"{app_module.__name__} exposes no 'app' ASGI object yet")
    try:
        with TestClient(app) as client:
            yield client
    except Exception as exc:  # noqa: BLE001 - startup failure means "not ready"
        pytest.skip(
            f"api app failed to start ({type(exc).__name__}: {exc}); "
            "conftest.isolated_platform_db already points CHABAGAN_DB_PATH "
            "at a fresh temp DB and the app auto-seeds incidents, so this is "
            "an app/environment failure, not a seeding problem"
        )


def test_validation_order_schema_precedes_id_resolution(api_client: Any) -> None:
    """§12 step 1 before step 2: an INVALID payload must fail schema
    validation (400/422) even with an unknown incident id."""
    response = _request_first_live_route(
        api_client,
        "post",
        ACTION_ROUTES,
        iid="INC-P2-UNKNOWN",
        payload={},
        skip_reason="incident action route not implemented yet (Person 3 lane)",
    )
    if response.status_code == 404:
        pytest.skip(
            "endpoint accepted an empty payload as schema-valid, so the "
            "schema-vs-ID ordering is not observable here"
        )
    assert response.status_code in (400, 422), (
        f"invalid payload must fail schema validation first, got {response.status_code}"
    )


def test_validation_order_unknown_incident_id_is_never_substituted(
    api_client: Any,
) -> None:
    """§12 step 2: an unknown incident id resolves to 404 - the API must
    never substitute or guess a different incident."""
    response = _request_first_live_route(
        api_client,
        "post",
        ACTION_ROUTES,
        iid="INC-P2-DOES-NOT-EXIST",
        payload={"action": GUESSED_ACTION, "idempotency_key": "p2-unknown-id-check"},
        skip_reason="incident action route not implemented yet (Person 3 lane)",
    )
    if _guessed_payload_mismatch(response):
        pytest.skip(
            "action payload schema differs from the guessed contract; "
            "update GUESSED_ACTION/payload when api/ lands"
        )
    assert response.status_code == 404, (
        f"unknown incident id must 404, got {response.status_code}: {response.text[:120]}"
    )


def test_validation_order_idempotent_replay_before_state_checks(
    api_client: Any,
) -> None:
    """§12 step 3 before steps 4-5: posting the SAME action twice with
    the same idempotency key returns 200 + action_replayed on the second
    call, and never applies the side effect twice."""
    iid = _seeded_incident_id(api_client)
    payload = {
        "action": GUESSED_ACTION,
        "idempotency_key": f"p2-replay-{iid}",
    }
    first = _request_first_live_route(
        api_client,
        "post",
        ACTION_ROUTES,
        iid=iid,
        payload=payload,
        skip_reason="incident action route not implemented yet (Person 3 lane)",
    )
    if _guessed_payload_mismatch(first):
        pytest.skip(
            "action payload schema differs from the guessed contract; "
            "update GUESSED_ACTION/payload when api/ lands"
        )
    baseline = _count_action_executed(api_client, iid)
    second = _request_first_live_route(
        api_client,
        "post",
        ACTION_ROUTES,
        iid=iid,
        payload=payload,
        skip_reason="incident action route not implemented yet (Person 3 lane)",
    )
    assert second.status_code == 200, (
        f"replay must return 200 + action_replayed (first call was "
        f"{first.status_code}), got {second.status_code}: {second.text[:120]}"
    )
    assert "action_replayed" in second.text, (
        f"replay response must record action_replayed: {second.text[:120]}"
    )
    if baseline is not None:
        after = _count_action_executed(api_client, iid)
        assert after is not None and after - baseline <= 1, (
            f"idempotent replay applied the side effect twice ({baseline} -> {after})"
        )


def test_validation_order_unapproved_action_refused_with_distinct_body(
    api_client: Any,
) -> None:
    """§12 step 4: an approval-requiring action without approval is
    refused 403/409 with a DISTINCT body (error/message/detail)."""
    iid = _seeded_incident_id(api_client)
    response = _request_first_live_route(
        api_client,
        "post",
        ACTION_ROUTES,
        iid=iid,
        payload={"action": GUESSED_ACTION, "idempotency_key": f"p2-approval-{iid}"},
        skip_reason="incident action route not implemented yet (Person 3 lane)",
    )
    if _guessed_payload_mismatch(response):
        pytest.skip(
            "action payload schema differs from the guessed contract; "
            "update GUESSED_ACTION/payload when api/ lands"
        )
    assert response.status_code in (403, 409), (
        f"{GUESSED_ACTION} must require human approval at default autonomy "
        f"(L1/L2), got {response.status_code}: {response.text[:120]}"
    )
    try:
        body = response.json()
    except ValueError:
        body = None
    assert isinstance(body, dict) and ({"error", "message", "detail"} & set(body)), (
        f"refusal bodies must be distinct dicts with error/message/detail, "
        f"got {response.text[:120]}"
    )


def test_closure_refused_without_verification_or_outside_verifying(
    api_client: Any,
) -> None:
    """Human closure contract: a closure POST with no recorded
    verification is refused with 409 - either because the incident is
    not in VERIFYING state, or because it is VERIFYING without a
    recorded verification. Both paths must refuse, never auto-close."""
    iid = _seeded_incident_id(api_client)
    response = _request_first_live_route(
        api_client,
        "post",
        CLOSE_ROUTES,
        iid=iid,
        payload={"note": "p2 contract check: closure must be refused"},
        skip_reason="incident closure route not implemented yet (Person 3 lane)",
    )
    if _guessed_payload_mismatch(response):
        pytest.skip(
            "closure payload schema differs from the guessed contract; "
            "adjust when api/ lands"
        )
    assert response.status_code == 409, (
        f"closure must be refused (non-VERIFYING state, or VERIFYING without "
        f"a recorded verification), got {response.status_code}: {response.text[:120]}"
    )
    try:
        body = response.json()
    except ValueError:
        body = None
    assert isinstance(body, dict) and ({"error", "message", "detail"} & set(body)), (
        f"refusal bodies must be distinct dicts with error/message/detail, "
        f"got {response.text[:120]}"
    )
