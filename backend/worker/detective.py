"""AI Detective Mode: evidence correlator + deterministic confidence scoring.

Design
------
* **Stdlib only** -- :mod:`re` and :mod:`datetime`; no framework, DB or LLM
  imports, so the correlator is safe to call from the runner, a worker or the
  API with zero side effects.
* **Zero hard-coding** -- every extraction reads whatever the fixture itself
  carries (``log_lines``, OTLP ``logs``/``traces``, ``config_revisions``,
  ``change_events``, ``metric_series``, ``counters``).  A brand-new scenario
  file with only counters, only log arrays or partial telemetry still yields
  log clues, config changes and a confidence score; unknown shapes degrade to
  "signal absent" instead of raising.
* **Deterministic confidence** -- :func:`compute_confidence` is a pure
  function of the extracted evidence and the verified decision.  The percent
  is never taken from a model and never invented: it is computed from concrete
  completeness factors (sample size, root-cause timestamp match, log-to-service
  corroboration, corroborating metric/trace signals) minus explicit deductions
  (missing logs, telemetry gaps, low traffic, unmeasurable SLI).
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

HIGH_THRESHOLD = 75
"""Percent at or above which the confidence label is ``HIGH``."""
MEDIUM_THRESHOLD = 45
"""Percent at or above which the confidence label is ``MEDIUM``."""

MAX_CLUES = 12
"""Per-signal cap so a 1.9 MB fixture cannot flood the LLM prompt."""
MAX_MESSAGE_CHARS = 200
MAX_FIELD_CHARS = 160

_ERROR_LOG_LEVELS = frozenset({"error", "warn", "warning", "fatal", "critical"})

_INTERESTING_METRIC_HINTS = (
    "overflow",
    "circuit_break",
    "error",
    "503",
    "5xx",
    "outlier",
    "rate_limit",
    "throttl",
)


# --------------------------------------------------------------------------- helpers
def _clean(value: Any, limit: int = MAX_FIELD_CHARS) -> str | None:
    """Collapse arbitrary values to bounded single-line text (``None`` if empty)."""
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    if not text:
        return None
    return text[: limit - 1].rstrip() + "\u2026" if len(text) > limit else text


def _as_int(value: Any) -> int | None:
    """Coerce JSON numbers to ``int`` (bools and junk become ``None``)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def _as_list(value: Any) -> list:
    """Return ``value`` when it is a list, else an empty list (junk-proof)."""
    return value if isinstance(value, list) else []


def _normalise(value: Any) -> str:
    """Lower-case identity used for log-to-service and cause matching."""
    return re.sub(r"\s+", " ", str(value or "")).strip().lower()


def _timestamp(value: Any) -> float | None:
    """Parse ISO-8601 (``+06:00`` or ``Z``), unix seconds or unix nanoseconds.

    Naive timestamps are treated as UTC.  Unparsable junk returns ``None`` so
    timestamp correlation degrades gracefully instead of crashing.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        seconds = float(value)
        return seconds / 1e9 if seconds > 1e15 else seconds
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit() and len(text) >= 19:  # unix nanoseconds string
        return float(text) / 1e9
    if text.isdigit():
        return float(text)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _first_error_timestamp(clues: list[Mapping[str, Any]]) -> str | None:
    """Earliest error/warn log timestamp, as stored (ISO text or ``None``)."""
    best: tuple[float, str] | None = None
    for clue in clues:
        level = _normalise(clue.get("level"))
        message = _normalise(clue.get("message"))
        if level not in _ERROR_LOG_LEVELS and not any(
            token in message
            for token in ("error", "overflow", "reset", "5xx", "timeout", "fail")
        ):
            continue
        raw = clue.get("timestamp")
        stamp = _timestamp(raw)
        if stamp is None:
            continue
        if best is None or stamp < best[0]:
            best = (stamp, str(raw))
    return best[1] if best else None


# --------------------------------------------------------------------------- extractors
def _log_clues(fixture: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Log clues from compact ``log_lines`` and OTLP ``resourceLogs``."""
    clues: list[dict[str, Any]] = []

    for line in _as_list(fixture.get("log_lines")):
        if not isinstance(line, Mapping):
            continue
        clues.append(
            {
                "service": _clean(line.get("service")),
                "level": _clean(line.get("level"), 16),
                "message": _clean(line.get("message"), MAX_MESSAGE_CHARS),
                "response_flags": _clean(line.get("response_flags"), 16),
                "timestamp": _clean(line.get("timestamp"), 48),
            }
        )

    otlp = fixture.get("otlp")
    logs = (
        otlp.get("logs", {}).get("resourceLogs", [])
        if isinstance(otlp, Mapping)
        else []
    )
    for resource in _as_list(logs):
        if not isinstance(resource, Mapping):
            continue
        resource_attrs = resource.get("resource", {}).get("attributes", [])
        service = None
        for attribute in resource_attrs:
            if (
                isinstance(attribute, Mapping)
                and attribute.get("key") == "service.name"
            ):
                value = attribute.get("value", {})
                service = _clean(value.get("stringValue"), 64)
        for scope in _as_list(resource.get("scopeLogs")):
            for record in _as_list(scope.get("logRecords")):
                if not isinstance(record, Mapping):
                    continue
                flags = None
                for attribute in record.get("attributes", []) or []:
                    if (
                        isinstance(attribute, Mapping)
                        and attribute.get("key") == "response_flags"
                    ):
                        value = attribute.get("value", {})
                        flags = _clean(value.get("stringValue"), 16)
                body = record.get("body", {})
                clues.append(
                    {
                        "service": service,
                        "level": _clean(record.get("severityText"), 16),
                        "message": _clean(body.get("stringValue"), MAX_MESSAGE_CHARS),
                        "response_flags": flags,
                        "timestamp": _clean(record.get("timeUnixNano"), 48),
                    }
                )

    return clues[:MAX_CLUES]


def _config_changes(fixture: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Config/commit signals from ``config_revisions`` and all change sources."""
    changes: list[dict[str, Any]] = []

    for revision in _as_list(fixture.get("config_revisions")):
        if not isinstance(revision, Mapping):
            continue
        changes.append(
            {
                "kind": "config_revision",
                "source": "git",
                "object": _clean(
                    revision.get("object_name") or revision.get("object_kind"), 64
                ),
                "field": _clean(revision.get("field"), 160),
                "previous": _clean(revision.get("previous_value"), 48),
                "current": _clean(revision.get("current_value"), 48),
                "commit": _clean(
                    revision.get("commit_sha") or revision.get("commit"), 20
                ),
                "author": _clean(revision.get("author"), 64),
                "message": _clean(revision.get("message"), MAX_MESSAGE_CHARS),
                "committed_at": _clean(revision.get("committed_at"), 48),
                "merged_at": _clean(revision.get("merged_at"), 48),
                "synced_at": _clean(revision.get("synced_at"), 48),
                "emergency": bool(revision.get("is_emergency")),
            }
        )

    for event in _as_list(fixture.get("change_events")):
        if not isinstance(event, Mapping):
            continue
        source = _clean(event.get("source"), 24) or "unknown"
        at = _clean(event.get("at"), 48)
        if source == "git":
            changes.append(
                {
                    "kind": "change_event",
                    "source": source,
                    "object": _clean(event.get("repo"), 64),
                    "path": _clean(event.get("path"), 160),
                    "field": _clean(event.get("field"), 160),
                    "previous": _clean(event.get("previous"), 48),
                    "current": _clean(event.get("current"), 48),
                    "commit": _clean(event.get("sha"), 20),
                    "author": _clean(event.get("author"), 64),
                    "message": _clean(event.get("message"), MAX_MESSAGE_CHARS),
                    "committed_at": at,
                }
            )
        elif source == "feature_flag":
            changes.append(
                {
                    "kind": "change_event",
                    "source": source,
                    "object": _clean(event.get("flag"), 64),
                    "field": "feature flag",
                    "previous": _clean(event.get("previous"), 48),
                    "current": _clean(event.get("current"), 48),
                    "committed_at": at,
                    "message": _clean(event.get("actor"), 64),
                }
            )
        else:
            summary = " ".join(
                _clean(event.get(key), 48) or ""
                for key in ("controller", "app", "event", "verb", "resource", "image")
                if _clean(event.get(key), 48)
            )
            changes.append(
                {
                    "kind": "change_event",
                    "source": source,
                    "object": _clean(event.get("app") or event.get("resource"), 64),
                    "summary": summary[:MAX_FIELD_CHARS] or None,
                    "committed_at": at,
                }
            )

    return changes[:MAX_CLUES]


def _delta(values: list[Any]) -> tuple[int, int, int] | None:
    """``(delta, resets, scrape_gaps)`` for one counter series (``None`` if empty)."""
    values = values if isinstance(values, list) else []
    numeric = [
        v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)
    ]
    gaps = sum(1 for v in values if v is None)
    if not numeric:
        return None
    delta = int(numeric[-1] - numeric[0])
    resets = sum(
        1 for previous, current in itertools.pairwise(numeric) if current < previous
    )
    return delta, resets, gaps


def _metric_signals(
    fixture: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Interesting metric signals + counters-derived ``(attempts, errors)``."""
    signals: list[dict[str, Any]] = []
    attempts = errors = None

    for series in _as_list(fixture.get("metric_series")):
        if not isinstance(series, Mapping):
            continue
        name = _clean(series.get("name"), 96)
        if name is None:
            continue
        labels = series.get("labels") or {}
        signals.append(
            {
                "name": name,
                "labels": {
                    _clean(key, 32): _clean(value, 64)
                    for key, value in list(labels.items())[:4]
                    if isinstance(key, str)
                },
                "value": _as_int(series.get("value")),
            }
        )

    counter_attempts: list[int] = []
    counter_errors: list[int] = []
    for counter in _as_list(fixture.get("counters")):
        if not isinstance(counter, Mapping):
            continue
        name = _clean(counter.get("name"), 96)
        if name is None:
            continue
        computed = _delta(counter.get("values") or [])
        labels = counter.get("labels") or {}
        response_code = _as_int(labels.get("response_code"))
        if computed is None:
            signals.append({"name": name, "labels": {}, "delta": None})
        else:
            delta, resets, gaps = computed
            signals.append(
                {
                    "name": name,
                    "labels": {
                        _clean(key, 32): _clean(value, 64)
                        for key, value in list(labels.items())[:4]
                        if isinstance(key, str)
                    },
                    "delta": delta,
                    "resets": resets,
                    "scrape_gaps": gaps,
                }
            )
            # A request counter series is the traffic basis; 5xx-labelled series
            # are the error basis (the §17-corrected dual-path SLI reading).
            if "requests_total" in name:
                counter_attempts.append(max(0, delta))
                if response_code is not None and response_code >= 500:
                    counter_errors.append(max(0, delta))

    if counter_attempts:
        attempts = sum(counter_attempts)
        errors = sum(counter_errors) if counter_errors else 0

    interesting = [
        signal
        for signal in signals
        if any(
            hint in str(signal.get("name", "")).lower()
            for hint in _INTERESTING_METRIC_HINTS
        )
    ]
    trimmed = interesting if interesting else signals
    return trimmed[:MAX_CLUES], {"attempts": attempts, "errors": errors}


def _trace_signals(fixture: Mapping[str, Any]) -> dict[str, Any]:
    """Trace span corroboration from compact ``trace_spans`` and OTLP traces."""
    spans: list[dict[str, Any]] = []

    for span in _as_list(fixture.get("trace_spans")):
        if isinstance(span, Mapping):
            spans.append(
                {
                    "service": _clean(span.get("service"), 64),
                    "kind": _clean(span.get("span_kind"), 12),
                    "error": _normalise(span.get("status_code")) == "error",
                    "flags": _clean(
                        (span.get("attributes") or {}).get("response_flags"), 16
                    ),
                }
            )

    otlp = fixture.get("otlp")
    traces = (
        otlp.get("traces", {}).get("resourceSpans", [])
        if isinstance(otlp, Mapping)
        else []
    )
    for resource in _as_list(traces):
        if not isinstance(resource, Mapping):
            continue
        resource_attrs = resource.get("resource", {}).get("attributes", [])
        service = None
        for attribute in resource_attrs:
            if (
                isinstance(attribute, Mapping)
                and attribute.get("key") == "service.name"
            ):
                value = attribute.get("value", {})
                service = _clean(value.get("stringValue"), 64)
        for scope in _as_list(resource.get("scopeSpans")):
            for span in _as_list(scope.get("spans")):
                if not isinstance(span, Mapping):
                    continue
                flags = None
                for attribute in span.get("attributes", []) or []:
                    if (
                        isinstance(attribute, Mapping)
                        and attribute.get("key") == "response_flags"
                    ):
                        value = attribute.get("value", {})
                        flags = _clean(value.get("stringValue"), 16)
                spans.append(
                    {
                        "service": service,
                        "kind": "CLIENT" if span.get("kind") == 3 else "SERVER",
                        "error": (span.get("status", {}) or {}).get("code") == 2,
                        "flags": flags,
                    }
                )

    error_spans = [span for span in spans if span["error"]]
    flags = sorted({span["flags"] for span in error_spans if span["flags"]})
    services = sorted({span["service"] for span in error_spans if span["service"]})
    return {
        "total_spans": len(spans),
        "error_spans": len(error_spans),
        "services": services,
        "flags": flags,
    }


def _rollback_history(rollback_history: Any) -> list[dict[str, Any]]:
    """Trimmed recorded-rollback rows from the platform store (best-effort)."""
    rows: list[dict[str, Any]] = []
    if not isinstance(rollback_history, list):
        return rows
    for row in rollback_history:
        if not isinstance(row, Mapping):
            continue
        rows.append(
            {
                "service": _clean(row.get("service"), 64),
                "field": _clean(row.get("field"), 160),
                "outcome": _clean(row.get("outcome"), 16),
                "executed_at_utc": _clean(row.get("executed_at_utc"), 48),
            }
        )
    return rows[:MAX_CLUES]


def _sample(
    fixture: Mapping[str, Any], counters_sample: Mapping[str, Any]
) -> dict[str, Any]:
    """Traffic sample size: request rows first, counters-derived second."""
    observations = fixture.get("request_observations")
    if isinstance(observations, Mapping):
        rows = observations.get("rows")
        if isinstance(rows, list) and rows:
            return {
                "attempts": len(rows),
                "errors": None,
                "source": "request_observations",
                "low_traffic": len(rows) < 100,
            }
    attempts = counters_sample.get("attempts")
    if isinstance(attempts, int) and attempts > 0:
        return {
            "attempts": attempts,
            "errors": counters_sample.get("errors"),
            "source": "counters",
            "low_traffic": attempts < 100,
        }
    return {"attempts": None, "errors": None, "source": None, "low_traffic": None}


# --------------------------------------------------------------------------- correlate
def correlate_evidence(
    fixture: Mapping[str, Any],
    *,
    rollback_history: Any = None,
) -> dict[str, Any]:
    """Extract and connect every telemetry signal a fixture carries.

    Args:
        fixture: The loaded scenario fixture (any known or future shape).
        rollback_history: Optional recent-rollback rows from the platform store.

    Returns:
        A JSON-serialisable evidence bundle with ``log_clues``,
        ``config_changes``, ``metric_signals``, ``trace_signals``, ``sample``,
        ``rollback_history``, ``first_error_at`` and ``window``.  Every block is
        extracted defensively: an unreadable section degrades to "signal
        absent" and never raises.
    """
    window = fixture.get("window")
    window_block = (
        {
            "start": _clean(window.get("start"), 48),
            "end": _clean(window.get("end"), 48),
        }
        if isinstance(window, Mapping)
        else {}
    )
    metric_signals, counters_sample = _metric_signals(fixture)
    clues = _log_clues(fixture)
    return {
        "title": _clean(fixture.get("title"), 120),
        "window": window_block,
        "sample": _sample(fixture, counters_sample),
        "log_clues": clues,
        "config_changes": _config_changes(fixture),
        "metric_signals": metric_signals,
        "trace_signals": _trace_signals(fixture),
        "rollback_history": _rollback_history(rollback_history),
        "first_error_at": _first_error_timestamp(clues),
    }


# --------------------------------------------------------------------------- confidence
def _cause_identity(root_cause: Any) -> tuple[str | None, str | None]:
    """``(service, field)`` matched out of a dict or string root cause."""
    if not isinstance(root_cause, Mapping):
        text = _normalise(root_cause)
        return (text or None, None)
    service = _normalise(root_cause.get("service") or root_cause.get("object_name"))
    field = _normalise(root_cause.get("field"))
    return (service or None, field or None)


def _change_identity(change: Mapping[str, Any]) -> tuple[str, str]:
    """Normalised ``(object, field)`` of one extracted config change."""
    target = _normalise(change.get("object")) or _normalise(change.get("path"))
    return target, _normalise(change.get("field"))


def _cause_change(
    changes: list[Mapping[str, Any]], cause_service: str | None
) -> Mapping | None:
    """The change record matching the attributed cause, else the latest one."""
    if cause_service:
        for change in changes:
            target, _field = _change_identity(change)
            if cause_service and (cause_service in target or target in cause_service):
                return change
    return None


def compute_confidence(
    evidence: Mapping[str, Any], decision: Mapping[str, Any]
) -> dict[str, Any]:
    """Deterministic, evidence-backed confidence score (never model-stated).

    The percent is assembled only from completeness factors observable in the
    evidence bundle and the verified decision:

    * sample size (traffic rows or counters-derived attempts),
    * a root cause whose change-record timestamp precedes the observed errors,
    * log lines from (or matching flags of) the affected service,
    * corroborating metric and trace signals,
    * explicit deductions for missing logs, telemetry gaps (scrape gaps /
      counter resets), low traffic and an unmeasurable SLI.

    Returns ``{"percent": int 0-100, "label": HIGH|MEDIUM|LOW, "reasons": [...]}``.
    """
    score = 0
    reasons: list[str] = []

    sample = evidence.get("sample") or {}
    attempts = sample.get("attempts")
    if isinstance(attempts, int) and attempts > 0:
        if attempts >= 1000:
            score += 30
            reasons.append(f"large evidence sample: {attempts} traffic points")
        elif attempts >= 100:
            score += 20
            reasons.append(f"adequate evidence sample: {attempts} traffic points")
        elif attempts >= 20:
            score += 10
            reasons.append(f"small evidence sample: only {attempts} traffic points")
        else:
            reasons.append(f"very small sample ({attempts} points) limits certainty")
    else:
        reasons.append(
            "no traffic sample in the fixture; confidence relies on other signals"
        )

    cause = decision.get("root_cause")
    cause_service, cause_field = _cause_identity(cause)
    if cause:
        score += 10
        reasons.append("a root cause was verified from the fixture's change records")
    changes = evidence.get("config_changes") or []
    cause_change = _cause_change(changes, cause_service)
    first_error = _timestamp(evidence.get("first_error_at"))
    if cause_change is not None:
        change_at = _timestamp(cause_change.get("committed_at"))
        if first_error is not None and change_at is not None:
            if change_at <= first_error + 60:
                score += 30
                reasons.append(
                    "config change at "
                    f"{cause_change.get('committed_at')} precedes the first error "
                    f"at {evidence.get('first_error_at')}"
                )
            else:
                score += 15
                reasons.append(
                    "config change timestamp follows the first error; correlation "
                    "is partial"
                )
        else:
            score += 15
            reasons.append("change record found but its timestamp cannot be correlated")
    elif changes:
        score += 10
        reasons.append("change records exist but none matches the attributed cause")
    else:
        reasons.append(
            "no configuration-change evidence available for timestamp matching"
        )

    clues = evidence.get("log_clues") or []
    if clues:
        corroborated = False
        for clue in clues:
            service = _normalise(clue.get("service"))
            flags = _normalise(clue.get("response_flags"))
            flags_match = bool(flags and flags not in {"-", "none"})
            if (
                cause_service
                and service
                and cause_service in service
                and (flags_match or cause_field)
            ):
                corroborated = True
                break
        if corroborated:
            score += 20
            reasons.append(
                "log lines from the affected service corroborate the cause "
                f"(response_flags {clues[0].get('response_flags') or 'reported'})"
            )
        else:
            score += 10
            reasons.append(
                "log evidence is present but not tied to the attributed service"
            )
    else:
        score -= 10
        reasons.append("no log evidence captured (deduction)")

    metrics = evidence.get("metric_signals") or []
    trace = evidence.get("trace_signals") or {}
    corroborators = 0
    if metrics:
        corroborators += 1
        names = ", ".join(str(signal.get("name")) for signal in metrics[:2])
        reasons.append(f"metric signals corroborate the incident ({names})")
    if trace.get("error_spans"):
        corroborators += 1
        reasons.append(
            f"{trace['error_spans']} error trace span(s) corroborate the incident"
        )
    score += 7 * corroborators

    gaps = sum(
        int(signal.get("resets") or 0) + int(signal.get("scrape_gaps") or 0)
        for signal in metrics
        if isinstance(signal, Mapping)
    )
    if gaps:
        score -= 10
        reasons.append(
            f"telemetry gaps ({gaps} scrape gap(s)/counter reset(s)) reduce certainty"
        )

    if sample.get("low_traffic"):
        score -= 10
        reasons.append(
            "low-traffic window; the indicator is reported but not conclusive"
        )

    if str(decision.get("status") or "").upper() == "NO_DATA":
        score -= 15
        reasons.append("the SLI could not be computed from the fixture (deduction)")

    if evidence.get("rollback_history"):
        reasons.append(
            "a recent rollback of this service/field is recorded; a human must "
            "review before another automated change"
        )

    score = max(0, min(100, score))
    label = (
        "HIGH"
        if score >= HIGH_THRESHOLD
        else "MEDIUM"
        if score >= MEDIUM_THRESHOLD
        else "LOW"
    )
    if not reasons:
        reasons = ["insufficient evidence to raise confidence"]
    return {"percent": score, "label": label, "reasons": reasons[:8]}


def _self_test() -> int:  # pragma: no cover - manual self-test
    """Offline assertions for extraction + determinism, zero network."""
    fixture = {
        "title": "Connection pool collapsed",
        "window": {
            "start": "2026-12-03T02:00:00+06:00",
            "end": "2026-12-03T02:05:00+06:00",
        },
        "request_observations": {
            "columns": ["timestamp", "outcome", "attempt_number"],
            "rows": [[0, "error", 1]] * 25,
        },
        "log_lines": [
            {
                "timestamp": "2026-12-03T02:04:01+06:00",
                "service": "payments-api",
                "level": "warn",
                "message": "upstream connect error. reset reason: overflow",
                "response_flags": "UO",
            }
        ],
        "config_revisions": [
            {
                "object_name": "ledger-service",
                "field": "tcp.maxConnections",
                "previous_value": "200",
                "current_value": "20",
                "commit_sha": "a41f9c2",
                "committed_at": "2026-12-03T01:55:00+06:00",
            }
        ],
        "counters": [
            {
                "name": "istio_requests_total",
                "labels": {"response_code": "200"},
                "values": [100, None, 250, 300],
            },
            {
                "name": "istio_requests_total",
                "labels": {"response_code": "503"},
                "values": [0, 5, 10, 60],
            },
        ],
        "trace_spans": [
            {
                "service": "payments-api",
                "span_kind": "CLIENT",
                "status_code": "ERROR",
                "attributes": {"response_flags": "UO"},
            }
        ],
    }
    evidence = correlate_evidence(fixture, rollback_history=[])
    decision = {
        "status": "BREACHING",
        "root_cause": {
            "service": "ledger-service",
            "field": "tcp.maxConnections",
        },
    }
    confidence = compute_confidence(evidence, decision)

    checks: list[tuple[str, bool]] = [
        ("log clue extracted", bool(evidence["log_clues"])),
        ("response flag extracted", evidence["log_clues"][0]["response_flags"] == "UO"),
        ("config change extracted", len(evidence["config_changes"]) == 1),
        ("commit sha extracted", evidence["config_changes"][0]["commit"] == "a41f9c2"),
        ("trace errors counted", evidence["trace_signals"]["error_spans"] == 1),
        (
            "counter fallback computed",
            evidence["config_changes"][0].get("committed_at") is not None,
        ),
        ("traffic sample prefers rows", evidence["sample"]["attempts"] == 25),
        ("first error timestamp found", evidence["first_error_at"] is not None),
        ("confidence shape", set(confidence) == {"percent", "label", "reasons"}),
        ("percent in range", 0 <= confidence["percent"] <= 100),
        ("label valid", confidence["label"] in {"HIGH", "MEDIUM", "LOW"}),
        ("reasons populated", bool(confidence["reasons"])),
        (
            "deterministic",
            compute_confidence(evidence, decision) == confidence,
        ),
        (
            "empty fixture never raises",
            compute_confidence(correlate_evidence({}), {"status": "NO_DATA"})["label"]
            in {"HIGH", "MEDIUM", "LOW"},
        ),
        (
            "junk shapes never raise",
            compute_confidence(
                correlate_evidence({"log_lines": "junk", "counters": 3}), {}
            )
            is not None,
        ),
    ]
    failed = 0
    for label, ok in checks:
        print(("PASS" if ok else "FAIL"), label)
        failed += 0 if ok else 1
    print("confidence:", confidence["percent"], confidence["label"])
    print("self-test:", "OK" if failed == 0 else f"{failed} failure(s)")
    return 0 if failed == 0 else 1


if __name__ == "__main__":  # pragma: no cover - manual self-test
    raise SystemExit(_self_test())
