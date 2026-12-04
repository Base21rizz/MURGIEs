"""Fixture integrity & §17 errata math tests (Person 2 lane).

Four families, all anti-cheat safe (no hard-coded SHAs or record IDs;
§17 spec constants are asserted COMPUTED-FROM-FIXTURE with tolerance,
the same approach the organizer's ``tools/check_fixtures.py`` takes):

1. every ``fixtures/**/*.json`` parses to a non-empty dict;
2. the Section 17 corrected math for scenarios B (0.07% user-visible,
   0.7x burn, healthy - while the canary still fails and must be
   reported) and D (11.1% failed attempts, 3 attempts per failed
   request, 1.08x load amplification);
3. the UTC-store / BST-display convention (UTC+6): fixture windows are
   expressed at +06:00 and the reference conversion is reversible and
   unambiguous;
4. rename invariance: deep-renaming every ID-ish value in scenario A
   changes NO computed number, proving measurement keys off row
   properties (outcome / is_canary / mesh_rejected / attempt_number),
   never identifiers - so judges may re-seed and rename freely.

Plus a smoke test tying this suite to the organizer runner
(``tests/run_all.py`` must exit 0 with ``ALL CHECKS PASSED``).
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from conftest import REPO_ROOT, load_json

FIXTURES = REPO_ROOT / "fixtures"
BST = timezone(timedelta(hours=6))  # §9 display timezone: UTC+6

#: SLO objective used by the burn-rate reading (99.9%).
OBJECTIVE = 0.999

#: Exclusion rules, identical to tests/check_cases.py (edge-applied,
#: auditable): canary, mesh-local rate-limit shed, retried attempt.
RULES = {
    "canary-route": lambda r: r["is_canary"],
    "mesh-local-rate-limit": lambda r: r["mesh_rejected"],
    "retried-attempt": lambda r: r["attempt_number"] > 1,
}


def to_bst(dt_utc: datetime) -> datetime:
    """Reference UTC -> BST (UTC+6) display conversion.

    Accepts aware UTC datetimes and NAIVE datetimes (treated as stored
    UTC per the §9 rule: store UTC, display BST). Never ambiguous or
    reversible-by-accident: the result always carries +06:00.
    """
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    return dt_utc.astimezone(BST)


def _rows(fixture: dict) -> list[dict]:
    """Request rows as dicts (fixed column order -> zipped by name)."""
    obs = fixture["request_observations"]
    return [dict(zip(obs["columns"], row)) for row in obs["rows"]]


def _kept(rows: list[dict]) -> list[dict]:
    """User-visible rows: not canary, not mesh-shed, first attempt."""
    return [r for r in rows if not any(fn(r) for fn in RULES.values())]


def _measurement(rows: list[dict]) -> dict[str, Any]:
    """The full measurement snapshot: counts, exclusions, errors, burn."""
    kept = _kept(rows)
    errors = sum(1 for r in kept if r["outcome"] == "error")
    total = len(kept)
    return {
        "requests": len(rows),
        "raw_errors": sum(1 for r in rows if r["outcome"] == "error"),
        "excluded": {rule: sum(1 for r in rows if fn(r)) for rule, fn in RULES.items()},
        "user_visible_errors": errors,
        "user_visible_total": total,
        "burn": (errors / total / (1 - OBJECTIVE)) if total else 0.0,
    }


def _rel_id(path: Path) -> str:
    return str(path.relative_to(REPO_ROOT)).replace("\\", "/")


ALL_FIXTURE_JSON = sorted(FIXTURES.rglob("*.json"))
PART1_FIXTURES = sorted(FIXTURES.glob("scenario-*.compact.json"))


# --- 1. every fixture file is valid JSON -----------------------------------


@pytest.mark.parametrize("json_path", ALL_FIXTURE_JSON, ids=_rel_id)
def test_fixture_json_parses_to_non_empty_dict(json_path: Path) -> None:
    """Every shipped fixture (incl. corrected/advanced/agentic/variants)
    is valid JSON and a non-empty object."""
    data = load_json(json_path)
    assert isinstance(data, dict) and data, (
        f"{json_path} must be a non-empty JSON object"
    )


# --- 2. §17 corrected math --------------------------------------------------


def test_scenario_b_corrected_math_healthy_but_canary_failing() -> None:
    """§17 errata B: 4,242 canary failures are EXCLUDED from the SLO
    reading; the stable fleet shows 18 / 25,758 = 0.07% -> 0.7x burn
    (healthy, < 1x). The canary must still be reported as failing."""
    fixture = load_json(FIXTURES / "corrected" / "scenario-B.compact.json")  # type: ignore[assignment]
    rows = _rows(fixture)
    canary = [r for r in rows if r["is_canary"]]
    kept = _kept(rows)
    kept_errors = [r for r in kept if r["outcome"] == "error"]

    # §17 spec numbers, asserted computed-from-fixture with tolerance.
    assert math.isclose(len(rows), 30000, rel_tol=0.05)
    assert math.isclose(len(canary), 4242, rel_tol=0.05)
    assert math.isclose(len(kept), 25758, rel_tol=0.05)
    assert math.isclose(len(kept_errors), 18, rel_tol=0.05, abs_tol=1)

    fraction = len(kept_errors) / len(kept)
    assert math.isclose(fraction, 18 / 25758, rel_tol=0.05)
    assert math.isclose(fraction, 0.0007, rel_tol=0.05)

    burn = fraction / (1 - OBJECTIVE)
    assert math.isclose(burn, 0.7, rel_tol=0.05)
    assert burn < 1.0, "0.7x burn is healthy - the incident page must NOT fire"

    # The canary itself is still massively failing and must be reported
    # separately (canary health + shed rate), never silently dropped.
    canary_errors = sum(1 for r in canary if r["outcome"] == "error")
    assert math.isclose(canary_errors, len(canary), rel_tol=0.05), (
        "the failing canary cohort must stay visible in scenario B"
    )


def test_scenario_d_corrected_math_retry_amplification() -> None:
    """§17 errata D: 3,600 / 32,400 = 11.1% of ATTEMPTS fail (three
    attempts per failed request), while the load amplification is
    32,400 / 30,000 = 1.08x - retries, not user demand, drive the spike."""
    fixture = load_json(FIXTURES / "corrected" / "scenario-D.compact.json")  # type: ignore[assignment]
    rows = _rows(fixture)
    total = len(rows)
    raw_errors = sum(1 for r in rows if r["outcome"] == "error")
    retried = sum(1 for r in rows if r["attempt_number"] > 1)

    assert math.isclose(total, 32400, rel_tol=0.02)
    assert math.isclose(raw_errors, 3600, rel_tol=0.02)
    assert math.isclose(retried, 2400, rel_tol=0.02)

    failed_attempt_rate = raw_errors / total
    assert math.isclose(failed_attempt_rate, 0.111, rel_tol=0.02)

    amplification = total / (total - retried)
    assert math.isclose(amplification, 1.08, rel_tol=0.02)

    # Cross-check (optional per §17): a retry_limit_exceeded series, when
    # present, counts the failed REQUESTS, so value * attempts-per-failure
    # must reproduce the raw failed attempts. Located by metric NAME
    # (mechanism), never by metric ID.
    for series in fixture.get("metric_series", []):
        if "retry_limit_exceeded" in str(series.get("name", "")):
            assert math.isclose(series["value"] * 3, raw_errors, rel_tol=0.02), (
                "retry_limit_exceeded * 3 attempts must equal failed attempts"
            )


# --- 3. UTC store / BST (UTC+6) display -------------------------------------


@pytest.mark.parametrize("fixture_path", PART1_FIXTURES, ids=_rel_id)
def test_part1_fixture_windows_are_bst_offset(fixture_path: Path) -> None:
    """Part I windows are expressed in BST (UTC+6): both endpoints parse
    and carry a +06:00 offset, matching the display convention."""
    fixture = load_json(fixture_path)  # type: ignore[assignment]
    window = fixture["window"]
    for key in ("start", "end"):
        stamp = datetime.fromisoformat(window[key])
        assert stamp.utcoffset() == timedelta(hours=6), (
            f"{fixture_path} window.{key} must be UTC+6, got {window[key]}"
        )


def test_utc_to_bst_reference_conversion() -> None:
    """2026-12-02T20:00Z displays as 2026-12-03T02:00+06:00 - the same
    instant - and converting back returns the original UTC value."""
    utc_dt = datetime.fromisoformat("2026-12-02T20:00:00+00:00")
    bst_dt = to_bst(utc_dt)
    assert bst_dt == datetime.fromisoformat("2026-12-03T02:00:00+06:00")
    assert bst_dt.utcoffset() == timedelta(hours=6)
    assert bst_dt.astimezone(timezone.utc) == utc_dt, (
        "conversion must be instant-preserving"
    )


def test_naive_utc_timestamp_converts_unambiguously() -> None:
    """A naive stored-UTC timestamp is read as UTC (never as local BST)
    and always displays at +06:00 - the §9 store-UTC/display-BST rule."""
    naive = datetime(2026, 12, 2, 20, 0, 0)  # stored UTC, no tzinfo
    bst_dt = to_bst(naive)
    assert bst_dt == datetime.fromisoformat("2026-12-03T02:00:00+06:00")
    assert bst_dt.astimezone(timezone.utc) == naive.replace(tzinfo=timezone.utc), (
        "a naive timestamp must be interpreted as UTC, never shifted backwards"
    )


# --- 4. rename invariance (anti-cheat re-seeding) ----------------------------


def _deep_rename_ids(fixture: dict) -> dict:
    """Copy *fixture* with every ID-ish value suffixed '-RENAMED'."""
    renamed = json.loads(json.dumps(fixture))  # deep copy, fixture untouched
    renamed["scenario"] = f"{renamed['scenario']}-RENAMED"
    renamed["title"] = f"{renamed['title']}-RENAMED"
    for service in renamed.get("context", {}).get("services", []):
        if isinstance(service, dict) and isinstance(service.get("id"), str):
            service["id"] = f"{service['id']}-RENAMED"
    for key in ("metric_series", "log_lines", "trace_spans", "config_revisions"):
        for item in renamed.get(key, []):
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                item["id"] = f"{item['id']}-RENAMED"
    return renamed


def test_scenario_a_measurement_is_rename_invariant() -> None:
    """Deep-renaming scenario A's identifiers (scenario id, title,
    service names, every record id) changes NO computed number: raw
    errors, per-rule exclusions, user-visible errors/total and burn are
    all functions of row PROPERTIES, never of IDs."""
    original = load_json(FIXTURES / "scenario-A.compact.json")  # type: ignore[assignment]
    renamed = _deep_rename_ids(original)

    # sanity: the rename actually happened
    assert renamed["scenario"] != original["scenario"]
    assert renamed["metric_series"][0]["id"] != original["metric_series"][0]["id"]

    before = _measurement(_rows(original))
    after = _measurement(_rows(renamed))
    assert after == before, (
        "measurement must be invariant under identifier renaming "
        f"(before={before}, after={after})"
    )


# --- 5. organizer runner smoke -----------------------------------------------


def test_run_all_runner_still_passes() -> None:
    """tests/run_all.py (organizer runner) must exit 0 and report
    ALL CHECKS PASSED - this suite extends, never replaces, it."""
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "tests" / "run_all.py")],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
        check=False,
    )
    assert proc.returncode == 0, (
        f"run_all.py exited {proc.returncode}\nstdout tail:\n{proc.stdout[-1500:]}"
        f"\nstderr tail:\n{proc.stderr[-500:]}"
    )
    assert "ALL CHECKS PASSED" in proc.stdout
