"""Step 1 - real-customer health indicator (dual path).

WHY two paths: Part I fixtures carry per-request edge observations, Part II
fixtures carry cumulative 1-minute Prometheus counters over a 72 h window.
Both must produce the same shape of answer - a user-visible SLI computed
after the stated exclusion rules, an honest burn rate, and a paging decision
- because downstream steps (attribution, safety, remediation) only look at
this result plus the raw data.

Purity: no clock, no randomness, no I/O. The window is whatever the data says;
thresholds are parameters, never constants baked into the logic.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

# ---------------------------------------------------------------------------
# Exclusion rules (config, applied by predicate on row values - never by ID).
# A request excluded by any rule is NOT part of the real-customer SLI, but
# every exclusion is counted so the UI can show which rule removed what.
# ---------------------------------------------------------------------------
EDGE_EXCLUSIONS: tuple[tuple[str, Callable[[dict], bool]], ...] = (
    ("canary-route", lambda r: _truthy(r.get("is_canary"))),
    ("mesh-local-rate-limit", lambda r: _truthy(r.get("mesh_rejected"))),
    ("retried-attempt", lambda r: _as_int(r.get("attempt_number"), 1) > 1),
)

_LOW_TRAFFIC_MIN = 10  # requests: below this a route never pages
_MERCHANT_MIN = 10  # requests before a per-merchant verdict is legal
_MERCHANT_FAIL = 0.5  # error fraction that makes a merchant "failing"
_LAT_DEGRADE_PP = 0.05  # le=300 bucket share drop that counts as degrade
_MERCHANT_WINDOW = 120  # minutes for the per-merchant check


@dataclass
class HealthResult:
    """Everything step 1 knows, in a form every later step can consume."""

    scenario_id: str
    real_customer_sli: float | None
    error_rate: float | None
    burn_rate: float | None
    slo_breached: bool
    page: bool
    kept_total: int
    kept_errors: int
    exclusions: dict[str, int] = field(default_factory=dict)
    sub_findings: list[str] = field(default_factory=list)
    data_gaps: list[str] = field(default_factory=list)
    needs_review: bool = False
    window_assumption: str = ""
    fmt: str = "part1"  # "part1" | "part2" - internal, for siblings
    detail: dict = field(default_factory=dict)  # mechanism deltas etc.


# ---------------------------------------------------------------------------
# small pure helpers
# ---------------------------------------------------------------------------


def detect_format(data: dict) -> str:
    """Auto-detect the three fixture shapes by their structural keys."""
    if not isinstance(data, dict):
        return "unknown"
    if (
        isinstance(data.get("outputs"), list)
        and data["outputs"]
        and all(isinstance(o, dict) and "raw" in o for o in data["outputs"])
    ):
        return "agentic"  # llm-faults replay file (also honours a "faults" key)
    if isinstance(data.get("faults"), list):
        return "agentic"
    if isinstance(data.get("counters"), list):
        return "part2"
    if isinstance(data.get("request_observations"), dict):
        return "part1"
    return "unknown"


def _truthy(v: Any) -> bool:
    return v is True or v == 1 or (isinstance(v, str) and v.lower() == "true")


def _as_int(v: Any, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _as_float(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def _series_desc(name: str, labels: dict) -> str:
    inner = ",".join(f"{k}={labels[k]}" for k in sorted(labels))
    return f"counter:{name}{{{inner}}}"


def _compress_ranges(indices: list[int]) -> str:
    """[3919,3920,3921] -> '3919-3921' (readable gap reporting)."""
    if not indices:
        return ""
    out, start, prev = [], indices[0], indices[0]
    for i in indices[1:]:
        if i == prev + 1:
            prev = i
            continue
        out.append(f"{start}-{prev}" if prev > start else f"{start}")
        start = prev = i
    out.append(f"{start}-{prev}" if prev > start else f"{start}")
    return ", ".join(out)


# ---------------------------------------------------------------------------
# Part II counter helpers
# ---------------------------------------------------------------------------


def _delta(values: list, start: int, end: int) -> int | None:
    """Cumulative-counter delta, clamped at resets, None on scrape gaps.

    We never interpolate across a null (spec: a gap is a gap - it is reported,
    not bridged) and we clamp negative deltas to 0 (a counter reset means the
    series restarted; the pre-reset total is unknowable from the data).
    """
    if start < 0 or end >= len(values) or start > end:
        return None
    a, b = values[start], values[end]
    if a is None or b is None:
        return None
    return max(0, int(b) - int(a))


def _match(counters: list, name: str, **labels: Any) -> list[dict]:
    """Find series by name + exact label equality (never by list index)."""
    out = []
    for c in counters:
        if c.get("name") != name:
            continue
        lb = c.get("labels") or {}
        if all(lb.get(k) == v for k, v in labels.items()):
            out.append(c)
    return out


def _series_anomalies(counters: list) -> tuple[list[str], list[str]]:
    """Aggregated data-gap strings (nulls) + reset strings, derived from values.

    All series share the same scrape cadence, so null points are reported once
    for the whole window instead of once per series - readable, still honest.
    """
    null_idx: set[int] = set()
    series_with_nulls = 0
    resets: list[str] = []
    for c in counters:
        vals = c.get("values") or []
        nulls = [i for i, v in enumerate(vals) if v is None]
        if nulls:
            series_with_nulls += 1
            null_idx.update(nulls)
        prev = None
        for i, v in enumerate(vals):
            if v is None:
                prev = None
                continue
            if prev is not None and int(v) < prev:
                resets.append(
                    f"counter reset at point {i} in "
                    f"{_series_desc(c.get('name', '?'), c.get('labels') or {})} (delta clamped to 0)"
                )
            prev = int(v)
    gaps: list[str] = []
    if null_idx:
        gaps.append(
            f"scrape gap: {len(null_idx)} null point(s) at index {_compress_ranges(sorted(null_idx))} "
            f"across {series_with_nulls} counter series (never interpolated)"
        )
    return gaps, resets


def _edge_service(counters: list, win: int) -> str | None:
    """The user-facing service: the destination with the largest 200-delta.

    Derived from data (traffic volume), not from a hard-coded name, so renamed
    fixtures still work. Falls back to None when no candidate exists.
    """
    best, best_delta = None, -1
    for c in _match(
        counters, "istio_requests_total", reporter="destination", response_code="200"
    ):
        lb = c.get("labels") or {}
        if "pod" in lb or "route" in lb:
            continue  # per-pod / per-route slices are not the edge aggregate
        d = _delta(
            c.get("values") or [],
            len(c.get("values") or []) - 1 - win,
            len(c.get("values") or []) - 1,
        )
        if d is not None and d > best_delta:
            best, best_delta = lb.get("destination_service"), d
    return best


# ---------------------------------------------------------------------------
# public entry point
# ---------------------------------------------------------------------------


def compute_health(
    data: dict,
    *,
    objective: float = 0.999,
    page_threshold: float = 14.4,
    window_minutes: int = 30,
) -> HealthResult:
    """Compute the health indicator; never raises on malformed input."""
    fmt = detect_format(data)
    sid = str(data.get("scenario") or data.get("id") or "unknown")
    if fmt == "part2":
        return _part2_health(
            data,
            sid,
            objective=objective,
            page_threshold=page_threshold,
            window_minutes=window_minutes,
        )
    return _part1_health(data, sid, objective=objective, page_threshold=page_threshold)


# ---------------------------------------------------------------------------
# Part I - request-observation path
# ---------------------------------------------------------------------------


def _part1_health(
    data: dict, sid: str, *, objective: float, page_threshold: float
) -> HealthResult:
    ro = data.get("request_observations") or {}
    columns = ro.get("columns") or []
    rows = ro.get("rows") or []
    gaps: list[str] = []
    findings: list[str] = []
    window = data.get("window") or {}
    assumption = (
        f"5m edge window {window.get('start')} to {window.get('end')} at "
        f"{window.get('requests_per_second', '?')} req/s; SLI from request rows after exclusions"
    )

    if not columns or not rows:
        return HealthResult(
            scenario_id=sid,
            real_customer_sli=None,
            error_rate=None,
            burn_rate=None,
            slo_breached=False,
            page=False,
            kept_total=0,
            kept_errors=0,
            exclusions={},
            sub_findings=[],
            data_gaps=[
                "request_observations absent, empty or without columns - no real-customer observations in window"
            ],
            needs_review=True,
            window_assumption=assumption,
            fmt="part1",
        )

    kept: list[dict] = []
    excluded: dict[str, int] = {name: 0 for name, _ in EDGE_EXCLUSIONS}
    error_ts: list[int] = []
    for n, row in enumerate(rows):
        rec = dict(zip(columns, row)) if isinstance(row, (list, tuple)) else dict(row)
        if rec.get("timestamp") is None:
            gaps.append(f"row {n} has no timestamp - skipped")
            continue
        hit = False
        for name, pred in EDGE_EXCLUSIONS:
            if pred(rec):
                excluded[name] += 1
                hit = True
        if hit:
            continue
        kept.append(rec)
        if rec.get("outcome") == "error":
            error_ts.append(_as_int(rec.get("timestamp"), 0))

    kept_total, kept_errors = (
        len(kept),
        sum(1 for r in kept if r.get("outcome") == "error"),
    )
    if kept_total == 0:
        gaps.append(
            "no real-customer observations in window after exclusions (kept_total=0)"
        )
        return HealthResult(
            scenario_id=sid,
            real_customer_sli=None,
            error_rate=None,
            burn_rate=None,
            slo_breached=False,
            page=False,
            kept_total=0,
            kept_errors=0,
            exclusions=excluded,
            sub_findings=findings,
            data_gaps=gaps,
            needs_review=True,
            window_assumption=assumption,
            fmt="part1",
        )

    error_rate = kept_errors / kept_total
    sli = 1.0 - error_rate
    budget = max(1e-9, 1.0 - objective)
    burn = error_rate / budget
    findings.extend(_part1_findings(data, excluded, kept_total, kept_errors, error_ts))

    # Dual-path cross-check: metric series vs kept rows (honesty about drift).
    m_tot = [
        m
        for m in data.get("metric_series", [])
        if m.get("name") == "http_requests_total"
        and "rollout" not in (m.get("labels") or {})
    ]
    m_err = [
        m
        for m in data.get("metric_series", [])
        if m.get("name") == "http_requests_errors_total"
        and "rollout" not in (m.get("labels") or {})
    ]
    if m_tot and m_err:
        mt = sum(int(m.get("value") or 0) for m in m_tot)
        me = sum(int(m.get("value") or 0) for m in m_err)
        if mt != kept_total or me != kept_errors:
            ex = ", ".join(f"{k}={v}" for k, v in excluded.items() if v) or "none"
            findings.append(
                f"dual-path cross-check: metric series report {mt} requests / {me} errors while the kept "
                f"edge rows count {kept_total} / {kept_errors}; the difference is excluded traffic ({ex}) - "
                f"the request-row path is authoritative for the user-visible SLI"
            )

    signals = {
        "excluded": excluded,
        "kept_errors": kept_errors,
        "kept_total": kept_total,
        "error_ts_range": (min(error_ts), max(error_ts)) if error_ts else None,
        "clusters": sorted(
            {
                lb
                for m in data.get("metric_series", [])
                if (lb := (m.get("labels") or {}).get("cluster"))
            }
        ),
    }
    return HealthResult(
        scenario_id=sid,
        real_customer_sli=sli,
        error_rate=error_rate,
        burn_rate=burn,
        slo_breached=sli < objective,
        page=burn >= page_threshold,
        kept_total=kept_total,
        kept_errors=kept_errors,
        exclusions=excluded,
        sub_findings=findings,
        data_gaps=gaps,
        needs_review=False,
        window_assumption=assumption,
        fmt="part1",
        detail={"signals": signals},
    )


def _part1_findings(
    data: dict, excluded: dict, kept_total: int, kept_errors: int, error_ts: list[int]
) -> list[str]:
    """Shed rate, canary health, retry amplification, pod blast radius."""
    out: list[str] = []
    rows = (data.get("request_observations") or {}).get("rows") or []
    columns = (data.get("request_observations") or {}).get("columns") or []
    total = len(rows)
    if excluded.get("mesh-local-rate-limit"):
        n = excluded["mesh-local-rate-limit"]
        out.append(
            f"mesh local rate limiter shed {n} of {total} edge requests ({_pct(n / total)}) - excluded by rule, shed rate reported"
        )
    canary = [
        dict(zip(columns, r))
        for r in rows
        if isinstance(r, (list, tuple))
        and _truthy(dict(zip(columns, r)).get("is_canary"))
    ]
    if canary:
        cerr = sum(1 for r in canary if r.get("outcome") == "error")
        out.append(
            f"canary health: {cerr} of {len(canary)} canary requests failed ({_pct(cerr / len(canary))}) "
            f"vs {kept_errors} of {kept_total} kept stable-route failures ({_pct(kept_errors / kept_total)})"
        )
    if excluded.get("retried-attempt"):
        met = {m.get("name"): m for m in data.get("metric_series", [])}
        rq, edge = (
            met.get("envoy_cluster_upstream_rq_total"),
            met.get("http_requests_total"),
        )
        if rq and edge:
            amp = int(rq.get("value") or 0) / max(1, int(edge.get("value") or 0))
            out.append(
                f"retry amplifier: {excluded['retried-attempt']} retried attempts excluded from the user-visible SLI; "
                f"upstream_rq_total {rq.get('value')} vs edge total {edge.get('value')} -> load amplification {amp:.2f}x"
            )
    pod_metrics = [
        m
        for m in data.get("metric_series", [])
        if str(m.get("name", "")).startswith("kube_pod_")
    ]
    for m in pod_metrics:
        lb = m.get("labels") or {}
        if "restarts" in str(m.get("name")) and int(m.get("value") or 0) > 0:
            out.append(
                f"pod {lb.get('pod')} in CrashLoopBackOff ({m.get('value')} restarts); "
                f"blast radius {kept_errors} of {kept_total} kept requests ({_pct(kept_errors / kept_total)}) - "
                f"pod-level cause, the service is not blamed"
            )
    return out


# ---------------------------------------------------------------------------
# Part II - cumulative-counter path
# ---------------------------------------------------------------------------


def _part2_health(
    data: dict,
    sid: str,
    *,
    objective: float,
    page_threshold: float,
    window_minutes: int,
) -> HealthResult:
    counters = data.get("counters") or []
    window = data.get("window") or {}
    step = _as_int(window.get("step_seconds"), 60)
    assumption = (
        f"last {window_minutes}m of the 72h counter window assumed representative of the 5m short window "
        f"(errata #5: fixture carries no independent long window)"
    )
    gaps, resets = _series_anomalies(counters)
    findings: list[str] = []

    edge = _edge_service(counters, window_minutes)
    if edge is None:
        return HealthResult(
            scenario_id=sid,
            real_customer_sli=None,
            error_rate=None,
            burn_rate=None,
            slo_breached=False,
            page=False,
            kept_total=0,
            kept_errors=0,
            sub_findings=findings,
            data_gaps=gaps
            + ["no destination 200-series found - cannot compute an edge SLI"],
            needs_review=True,
            window_assumption=assumption,
            fmt="part2",
        )

    def win_delta(c: dict, minutes: int) -> int | None:
        vals = c.get("values") or []
        return _delta(vals, len(vals) - 1 - minutes, len(vals) - 1)

    def full_delta(c: dict) -> int | None:
        vals = c.get("values") or []
        return _delta(vals, 0, len(vals) - 1)

    agg200 = [
        c
        for c in _match(
            counters,
            "istio_requests_total",
            reporter="destination",
            destination_service=edge,
            response_code="200",
        )
        if "pod" not in (c.get("labels") or {})
        and "route" not in (c.get("labels") or {})
    ]
    agg200_deltas = [win_delta(c, window_minutes) for c in agg200]
    if agg200 and any(d is None for d in agg200_deltas):
        gaps.append(
            "scrape gap covers the window boundary of the edge 200-series - SLI not computable from counters"
        )
        return HealthResult(
            scenario_id=sid,
            real_customer_sli=None,
            error_rate=None,
            burn_rate=None,
            slo_breached=False,
            page=False,
            kept_total=0,
            kept_errors=0,
            sub_findings=findings,
            data_gaps=gaps,
            needs_review=True,
            window_assumption=assumption,
            fmt="part2",
        )
    api200 = sum(d for d in agg200_deltas if d is not None)
    api500 = sum(
        d
        for c in _match(
            counters,
            "istio_requests_total",
            reporter="destination",
            destination_service=edge,
            response_code="500",
        )
        if (d := win_delta(c, window_minutes)) is not None
    )
    # Upstream hop counted ONCE via reporter=source: the destination-reporter
    # series sees the same requests from the other end - summing both would
    # double-count every failure.
    up_errors: dict[tuple, int] = {}
    up_series: dict[tuple, str] = {}
    for c in _match(
        counters, "istio_requests_total", reporter="source", source_workload=edge
    ):
        lb = c.get("labels") or {}
        if not str(lb.get("response_code", "")).startswith("5"):
            continue
        key = (lb.get("destination_service"), lb.get("response_flags", "-"))
        d = win_delta(c, window_minutes)
        if d is None:
            gaps.append(
                f"scrape gap covers window boundary - series skipped: {_series_desc(c.get('name', ''), lb)}"
            )
            continue
        up_errors[key] = up_errors.get(key, 0) + d
        up_series[key] = _series_desc(c.get("name", ""), lb)

    mesh_err = sum(v for (dst, flg), v in up_errors.items() if flg in ("UO", "UH"))
    app_err = sum(v for (dst, flg), v in up_errors.items() if flg == "-")
    errors = mesh_err + app_err + api500
    total = api200 + errors
    if total <= 0:
        gaps.append("zero denominator: no kept requests in the counter window")
        return HealthResult(
            scenario_id=sid,
            real_customer_sli=None,
            error_rate=None,
            burn_rate=None,
            slo_breached=False,
            page=False,
            kept_total=0,
            kept_errors=0,
            sub_findings=findings,
            data_gaps=gaps,
            needs_review=True,
            window_assumption=assumption,
            fmt="part2",
        )

    error_rate = errors / total
    sli = 1.0 - error_rate
    burn = error_rate / max(1e-9, 1.0 - objective)

    # --- sub-findings -----------------------------------------------------
    for m in _merchants(counters, _MERCHANT_WINDOW):
        tot = m["success"] + m["error"]
        if tot >= _MERCHANT_MIN and m["error"] / tot >= _MERCHANT_FAIL:
            findings.append(
                f"merchant {m['merchant']} failing inside the aggregate: {m['error']} of {tot} "
                f"requests in the last {_MERCHANT_WINDOW}m failed ({_pct(m['error'] / tot)})"
            )
    findings.extend(_low_traffic_routes(counters, window_minutes))
    lat = _latency_finding(counters, window_minutes, _LAT_DEGRADE_PP)
    if lat:
        findings.append(lat["text"])
    alerts = _alert_storm(data)
    if alerts:
        findings.append(alerts)
    orphans = _orphan_client_spans(data)
    if orphans:
        findings.append(
            f"orphan CLIENT span(s) {orphans} retained as evidence per R7 (broken traceparent/failed join reported, never discarded)"
        )

    signals = {
        "edge_service": edge,
        "api200_delta": api200,
        "api500_delta": api500,
        "uo_delta": sum(v for (dst, flg), v in up_errors.items() if flg == "UO"),
        "uh_delta": sum(v for (dst, flg), v in up_errors.items() if flg == "UH"),
        "dash_source_delta": sum(
            v for (dst, flg), v in up_errors.items() if flg == "-"
        ),
        "dash_dest_delta": _dest_dash_delta(counters, edge, window_minutes),
        "up_errors": up_errors,
        "up_series": up_series,
        "mesh_err": mesh_err,
        "app_err": app_err,
        "cx_overflow_delta": _envoy_delta(
            counters, "envoy_cluster_upstream_cx_overflow", window_minutes
        ),
        "rq_pending_overflow_delta": _envoy_delta(
            counters, "envoy_cluster_upstream_rq_pending_overflow", window_minutes
        ),
        "ejections_last": _gauge_last(
            counters, "envoy_cluster_outlier_detection_ejections_active"
        ),
        "api500_full_delta": _full_delta_by_code(counters, edge, "500"),
        "window_minutes": window_minutes,
        "points": int(window.get("points") or 0),
        "latency_degraded": bool(lat),
        "latency_detail": lat,
        "window": dict(window),
        "step_seconds": step,
    }
    return HealthResult(
        scenario_id=sid,
        real_customer_sli=sli,
        error_rate=error_rate,
        burn_rate=burn,
        slo_breached=sli < objective,
        page=burn >= page_threshold,
        kept_total=total,
        kept_errors=errors,
        exclusions={"mesh-hop-counted-once-via-source-reporter": mesh_err + app_err},
        sub_findings=findings,
        data_gaps=gaps + resets,
        needs_review=False,
        window_assumption=assumption,
        fmt="part2",
        detail={"signals": signals},
    )


def _dest_dash_delta(counters: list, edge: str, win: int) -> int:
    """Delta of destination-reporter 503 '-' - used only as *corroboration*."""
    total = 0
    for c in _match(
        counters,
        "istio_requests_total",
        reporter="destination",
        response_code="503",
        response_flags="-",
    ):
        d = None
        vals = c.get("values") or []
        if len(vals) > win:
            d = _delta(vals, len(vals) - 1 - win, len(vals) - 1)
        if d:
            total += d
    return total


def _envoy_delta(counters: list, name: str, win: int) -> int:
    total = 0
    for c in _match(counters, name):
        vals = c.get("values") or []
        if len(vals) > win:
            d = _delta(vals, len(vals) - 1 - win, len(vals) - 1)
            if d:
                total += d
    return total


def _gauge_last(counters: list, name: str) -> int | None:
    for c in _match(counters, name):
        for v in reversed(c.get("values") or []):
            if v is not None:
                return int(v)
    return None


def _full_delta_by_code(counters: list, edge: str, code: str) -> int:
    """Full-72h delta for a destination-reporter status code (baseline rate)."""
    total = 0
    for c in _match(
        counters,
        "istio_requests_total",
        reporter="destination",
        destination_service=edge,
        response_code=code,
    ):
        if "pod" in (c.get("labels") or {}) or "route" in (c.get("labels") or {}):
            continue
        d = _delta(c.get("values") or [], 0, len(c.get("values") or []) - 1)
        if d:
            total += d
    return total


def _merchants(counters: list, minutes: int) -> list[dict]:
    out: dict[str, dict] = {}
    for c in _match(counters, "payments_requests_total"):
        lb = c.get("labels") or {}
        m = out.setdefault(
            lb.get("merchant", "?"),
            {"merchant": lb.get("merchant", "?"), "success": 0, "error": 0},
        )
        vals = c.get("values") or []
        d = (
            _delta(vals, len(vals) - 1 - minutes, len(vals) - 1)
            if len(vals) > minutes
            else None
        )
        if d:
            m["success" if lb.get("outcome") == "success" else "error"] += d
    return list(out.values())


def _low_traffic_routes(counters: list, win: int) -> list[str]:
    """Volume guard: a route with < _LOW_TRAFFIC_MIN requests in the window
    must never page, however dramatic a single failure looks."""
    out: list[str] = []
    routes: dict[str, dict] = {}
    for c in _match(counters, "istio_requests_total", reporter="destination"):
        lb = c.get("labels") or {}
        if "route" not in lb:
            continue
        r = routes.setdefault(lb["route"], {"w": 0, "f72": 0})
        vals = c.get("values") or []
        if len(vals) > win:
            d = _delta(vals, len(vals) - 1 - win, len(vals) - 1)
            if d:
                r["w"] += d
        fd = _delta(vals, 0, len(vals) - 1)
        if lb.get("response_code") == "503" and fd:
            r["f72"] += fd
    for route, st in sorted(routes.items()):
        if st["w"] < _LOW_TRAFFIC_MIN:
            extra = f", {st['f72']} isolated failure(s) in 72h" if st["f72"] else ""
            out.append(
                f"low-traffic guard: route {route} saw {st['w']} request(s) in the last {win}m{extra} - "
                f"single failures on low-volume routes never page (volume guard)"
            )
    return out


def _latency_finding(counters: list, win: int, degrade_pp: float) -> dict | None:
    """le=300 bucket share, last window vs the full-window baseline."""
    buckets: dict[str, dict] = {}
    count = None
    for c in counters:
        if c.get("name") == "istio_request_duration_milliseconds_bucket":
            lb = c.get("labels") or {}
            buckets.setdefault(lb.get("le", ""), c)
        elif c.get("name") == "istio_request_duration_milliseconds_count":
            count = c
    if count is None or "300" not in buckets:
        return None
    vals = count.get("values") or []
    if len(vals) <= win:
        return None

    def share(c: dict, start: int) -> float | None:
        v = c.get("values") or []
        dn, dc = _delta(v, start, len(v) - 1), _delta(vals, start, len(vals) - 1)
        if not dc:
            return None
        return (dn or 0) / dc

    now, base = share(buckets["300"], len(vals) - 1 - win), share(buckets["300"], 0)
    if now is None or base is None:
        return None
    if base - now > degrade_pp:
        route = (count.get("labels") or {}).get("route", "?")
        return {
            "text": (
                f"latency degraded on route {route}: share of requests <=300ms fell from {_pct(base)} "
                f"(72h baseline) to {_pct(now)} (last {win}m) - a {degrade_pp * 100:.0f}+ percentage-point drop"
            ),
            "route": route,
            "now": now,
            "base": base,
        }
    return None


def _alert_storm(data: dict) -> str | None:
    """Count 'ALERT firing' log records (scenario O: many alerts, one cause)."""
    n, services = 0, []
    for rl in (data.get("otlp") or {}).get("logs", {}).get("resourceLogs", []) or []:
        svc = next(
            (
                a.get("value", {}).get("stringValue")
                for a in rl.get("resource", {}).get("attributes", [])
                if a.get("key") == "service.name"
            ),
            None,
        )
        for sl in rl.get("scopeLogs", []) or []:
            for lr in sl.get("logRecords", []) or []:
                body = lr.get("body")
                text = (
                    body.get("stringValue")
                    if isinstance(body, dict)
                    else str(body or "")
                )
                if re.match(r"^\s*ALERT firing", text):
                    n += 1
                    if svc:
                        services.append(svc)
    if n >= 5:
        return (
            f"alert storm: {n} firing alerts across {len(set(services))} services correlated into "
            f"this single incident - one mesh cause, deduplicated"
        )
    return None


def _orphan_client_spans(data: dict) -> list[str]:
    out = []
    for rs in (data.get("otlp") or {}).get("traces", {}).get("resourceSpans", []) or []:
        for ss in rs.get("scopeSpans", []) or []:
            for sp in ss.get("spans", []) or []:
                if sp.get("kind") == 3 and not sp.get("parentSpanId"):
                    out.append(f"span:{sp.get('spanId')}")
    return out
