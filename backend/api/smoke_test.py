"""End-to-end smoke test for the Person 3 FastAPI surface.

Usage
-----
    python backend/api/smoke_test.py

The test points ``CHABAGAN_DB_PATH`` at a temporary SQLite file and clears the
``GEMINI_API_KEY``, ``GROQ_API_KEY`` and ``LLM_API_KEY`` provider keys
(deterministic offline summariser, no network), then drives the real
application with FastAPI's ``TestClient``:

* ``GET /api/health``
* ``GET /api/scenarios`` (sorted, deduplicated, A-R only)
* ``POST /api/scenarios/{id}/run`` for every letter ``A``-``R``
* ``GET /api/history`` (including the ``scenario_id`` filter)
* ``DELETE /api/history`` (and that the server still works afterwards)
* CORS preflight, so Person 4's React app can connect from any local port

Exit code is 0 only when every check passes.  A scenario without a fixture
(``R`` today) or without request rows (the advanced ``I``-``Q`` counters) is
*not* a failure: the runner must return a valid ``NO_DATA`` report instead of
raising, and the test asserts that shape.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

SCENARIO_IDS: tuple[str, ...] = tuple(
    chr(code) for code in range(ord("A"), ord("R") + 1)
)
REPORT_KEYS: tuple[str, ...] = (
    "scenario_id",
    "status",
    "real_customer_sli",
    "slo_breached",
    "root_cause",
    "safety_reason",
    "ai_summary",
    "details",
    "run_id",
)
CONTRACT_KEYS: tuple[str, ...] = (
    "sli",
    "exclusions",
    "attribution",
    "safety_refusals",
    "history",
    "trajectory",
    "autonomy_level",
    "narrative",
)
HISTORY_EVENT_KEYS: tuple[str, ...] = (
    "type",
    "timestamp",
    "actor",
    "role",
    "entity_id",
    "note",
)
AUTONOMY_LEVELS = frozenset({"L0", "L1", "L2", "L3"})


class Checks:
    """Tiny PASS/FAIL recorder so the smoke test prints one line per check."""

    def __init__(self) -> None:
        self.passed = 0
        self.failures: list[str] = []

    def check(self, condition: bool, label: str, detail: str = "") -> bool:
        """Record one check and print its outcome."""
        if condition:
            self.passed += 1
            print(f"PASS {label}")
            return True
        self.failures.append(label)
        suffix = f" ({detail})" if detail else ""
        print(f"FAIL {label}{suffix}")
        return False


def _report_problems(payload: Any, scenario_id: str) -> list[str]:
    """Return every contract violation in one incident report (empty means valid)."""
    if not isinstance(payload, dict):
        return ["response body is not a JSON object"]
    problems = [
        f"missing {key}" for key in REPORT_KEYS + CONTRACT_KEYS if key not in payload
    ]
    if problems:
        return problems

    if payload["scenario_id"] != scenario_id:
        problems.append(f"scenario_id={payload['scenario_id']!r}")
    if not isinstance(payload["status"], str) or not payload["status"].strip():
        problems.append("empty status")
    if not isinstance(payload["ai_summary"], str) or not payload["ai_summary"].strip():
        problems.append("empty ai_summary")
    if not isinstance(payload["run_id"], int) or payload["run_id"] <= 0:
        problems.append("run_id is not a positive integer")
    if not isinstance(payload["details"], dict):
        problems.append("details is not an object")

    sli = payload["sli"]
    attribution = payload["attribution"]
    if not isinstance(sli, dict):
        problems.append("sli is not an object")
    elif payload["status"] == "NO_DATA":
        if sli.get("value") is not None:
            problems.append("NO_DATA must not report an SLI value")
        if not isinstance(attribution, dict) or (
            attribution.get("status") != "missing_evidence"
        ):
            problems.append("NO_DATA attribution must be missing_evidence")
    elif not isinstance(sli.get("value"), (int, float)):
        problems.append("computed scenario has no numeric SLI")

    if not isinstance(payload["exclusions"], list):
        problems.append("exclusions is not a list")
    if not isinstance(attribution, dict):
        problems.append("attribution is not an object")
    if payload["autonomy_level"] not in AUTONOMY_LEVELS:
        problems.append(f"invalid autonomy_level={payload['autonomy_level']!r}")
    if not isinstance(payload["narrative"], str) or not payload["narrative"].strip():
        problems.append("empty narrative")

    for key in ("safety_refusals", "history", "trajectory"):
        if not isinstance(payload[key], list):
            problems.append(f"{key} is not a list")

    for event in payload["history"]:
        if not isinstance(event, dict) or any(
            key not in event for key in HISTORY_EVENT_KEYS
        ):
            problems.append("history event is missing required keys")
            break
    for step in payload["trajectory"]:
        if not isinstance(step, dict) or "stage" not in step or "status" not in step:
            problems.append("trajectory step is missing stage/status")
            break
    return problems


def _check_health(client: Any, checks: Checks) -> None:
    """Verify the liveness probe returns exactly the documented body."""
    response = client.get("/api/health")
    checks.check(
        response.status_code == 200,
        "GET /api/health returns 200",
        f"got {response.status_code}",
    )
    checks.check(
        response.json() == {"status": "ok"},
        'GET /api/health returns {"status": "ok"}',
    )


def _check_scenarios(client: Any, checks: Checks) -> list[str]:
    """Verify the scenario listing is sorted, deduplicated and A-R only."""
    response = client.get("/api/scenarios")
    checks.check(
        response.status_code == 200,
        "GET /api/scenarios returns 200",
        f"got {response.status_code}",
    )
    payload = response.json() if response.status_code == 200 else None
    if not checks.check(isinstance(payload, list), "GET /api/scenarios returns a list"):
        return []
    checks.check(payload == sorted(payload), "scenario IDs are sorted")
    checks.check(len(payload) == len(set(payload)), "scenario IDs are deduplicated")
    checks.check(
        all(scenario_id in SCENARIO_IDS for scenario_id in payload),
        "scenario listing contains only A-R letters",
    )
    discovered = [scenario_id for scenario_id in SCENARIO_IDS if scenario_id in payload]
    checks.check(
        len(discovered) >= 17,
        "at least A-Q fixtures are discovered",
        f"discovered: {', '.join(discovered)}",
    )
    missing = [
        scenario_id for scenario_id in SCENARIO_IDS if scenario_id not in payload
    ]
    if missing:
        print(
            f"NOTE no fixture on disk for: {', '.join(missing)} (run returns NO_DATA)"
        )
    return payload


def _run_all(client: Any, checks: Checks) -> list[dict[str, Any]]:
    """POST every scenario letter A-R and validate each incident report."""
    results: list[dict[str, Any]] = []
    for scenario_id in SCENARIO_IDS:
        response = client.post(f"/api/scenarios/{scenario_id}/run")
        if response.status_code != 200:
            checks.check(
                False,
                f"{scenario_id}: POST run returns 200",
                f"got {response.status_code}",
            )
            continue
        try:
            payload = response.json()
        except ValueError:
            checks.check(False, f"{scenario_id}: response is JSON")
            continue
        problems = _report_problems(payload, scenario_id)
        checks.check(
            not problems,
            f"{scenario_id}: valid incident report",
            "; ".join(problems),
        )
        results.append(payload)

    checks.check(
        len(results) == len(SCENARIO_IDS),
        "all 18 scenarios returned a report",
        f"{len(results)}/{len(SCENARIO_IDS)}",
    )
    computed = [payload for payload in results if payload["status"] != "NO_DATA"]
    checks.check(bool(computed), "at least one scenario produced a computed SLI")
    checks.check(
        all(
            isinstance(payload["sli"].get("value"), (int, float))
            for payload in computed
        ),
        "computed scenarios carry a numeric SLI",
    )
    return results


def _check_history(client: Any, checks: Checks, expected: int) -> None:
    """Verify history persistence, ordering and the scenario filter."""
    response = client.get("/api/history", params={"limit": 500})
    checks.check(
        response.status_code == 200,
        "GET /api/history returns 200",
        f"got {response.status_code}",
    )
    runs = response.json() if response.status_code == 200 else None
    if not checks.check(isinstance(runs, list), "GET /api/history returns a list"):
        return
    checks.check(
        len(runs) == expected,
        "history stores one run per scenario",
        f"got {len(runs)}, expected {expected}",
    )
    checks.check(
        bool(runs) and runs[0]["scenario_id"] == SCENARIO_IDS[-1],
        "history is newest first",
        f"newest: {runs[0]['scenario_id'] if runs else 'none'}",
    )
    filtered = client.get("/api/history", params={"scenario_id": "A"})
    filtered_runs = filtered.json() if filtered.status_code == 200 else []
    checks.check(
        len(filtered_runs) == 1 and filtered_runs[0]["scenario_id"] == "A",
        "history filters by scenario_id",
        f"got {len(filtered_runs)} run(s)",
    )


def _check_clear(client: Any, checks: Checks, expected: int) -> None:
    """Verify DELETE clears the store and the API keeps working afterwards."""
    response = client.delete("/api/history")
    checks.check(
        response.status_code == 200,
        "DELETE /api/history returns 200",
        f"got {response.status_code}",
    )
    payload = response.json() if response.status_code == 200 else {}
    checks.check(
        payload.get("deleted") == expected,
        "DELETE reports the number of cleared runs",
        f"got {payload.get('deleted')!r}, expected {expected}",
    )
    checks.check(
        client.get("/api/history").json() == [],
        "history is empty after DELETE",
    )

    rerun = client.post("/api/scenarios/A/run")
    checks.check(
        rerun.status_code == 200,
        "server still runs a scenario after DELETE",
        f"got {rerun.status_code}",
    )
    checks.check(
        len(client.get("/api/history").json()) == 1,
        "a new run is persisted after the reset",
    )
    second = client.delete("/api/history")
    checks.check(
        second.json().get("deleted") == 1,
        "a second DELETE removes the new run",
        f"got {second.json().get('deleted')!r}",
    )


def _check_cors(client: Any, checks: Checks) -> None:
    """Verify Person 4's frontend can call the API from any local port."""
    response = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
    checks.check(
        response.headers.get("access-control-allow-origin") == "*",
        "CORS allows any local frontend origin",
        f"got {response.headers.get('access-control-allow-origin')!r}",
    )
    preflight = client.options(
        "/api/scenarios/A/run",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
        },
    )
    checks.check(
        preflight.status_code in {200, 204},
        "CORS preflight for POST run succeeds",
        f"got {preflight.status_code}",
    )


def _print_summary(results: list[dict[str, Any]]) -> None:
    """Print one row per scenario so the run is easy to read in the demo."""
    print()
    print(f"{'scenario':<9}{'status':<12}{'sli':<11}{'run_id':<8}note")
    for payload in results:
        value = payload["sli"].get("value")
        sli_text = f"{value:.6f}" if isinstance(value, (int, float)) else "-"
        note = payload["attribution"].get("gap") or payload.get("root_cause") or ""
        note = " ".join(str(note).split())[:64]
        print(
            f"{payload['scenario_id']:<9}{payload['status']:<12}"
            f"{sli_text:<11}{payload['run_id']!s:<8}{note}"
        )


def _run_checks() -> int:
    """Import the app against the temp database and execute every check."""
    try:
        from fastapi.testclient import TestClient

        from backend.api.main import app
    except Exception as exc:  # noqa: BLE001 - report missing deps as a failure
        print(f"FAIL import backend.api.main: {type(exc).__name__}: {exc}")
        return 1

    checks = Checks()
    with TestClient(app) as client:
        _check_cors(client, checks)
        _check_health(client, checks)
        _check_scenarios(client, checks)
        results = _run_all(client, checks)
        _check_history(client, checks, len(results))
        _check_clear(client, checks, len(results))

    _print_summary(results)
    print()
    if checks.failures:
        print(f"smoke-test: FAIL ({len(checks.failures)} failure(s))")
        for failure in checks.failures:
            print(f"  - {failure}")
        return 1
    print(
        f"smoke-test: OK ({checks.passed} checks, "
        f"{len(results)}/18 scenario reports, 5 endpoints)"
    )
    return 0


def main() -> int:
    """Run the smoke test with an isolated database and the offline summariser."""
    llm_keys = ("GEMINI_API_KEY", "GROQ_API_KEY", "LLM_API_KEY")
    saved_keys = {key: os.environ.get(key) for key in llm_keys}
    saved_db = os.environ.get("CHABAGAN_DB_PATH")
    # Empty values beat both the process environment and .env auto-loading, so
    # the smoke test never makes a real LLM request.
    for key in llm_keys:
        os.environ[key] = ""
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["CHABAGAN_DB_PATH"] = str(Path(tmp) / "api_smoke.db")
            return _run_checks()
    finally:
        for key, value in saved_keys.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        if saved_db is None:
            os.environ.pop("CHABAGAN_DB_PATH", None)
        else:
            os.environ["CHABAGAN_DB_PATH"] = saved_db


if __name__ == "__main__":  # pragma: no cover - manual smoke test
    raise SystemExit(main())
