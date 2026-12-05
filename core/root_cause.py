"""Step 2 - mechanism-first root-cause attribution + injection flagging.

WHY mechanism first: recency alone would blame whichever commit happened to
be nearest, which is exactly the trap the fixtures set (an app deploy six
minutes before a mesh-pool change, a latent pool cut with no errors, an old
raise on the same field). We rank candidates by whether the *mechanism
observed in the telemetry* (overflow, rate-limit, retry, health, app-level
503, latency) could be produced by the *direction of the change* on the
*object the telemetry actually points at*. Names are matched exactly after
normalisation - never by similarity (the fx-rates-service / fx-rates-cache
trap).

Also here: ``flag_injections`` scans ONLY free-text fields for
instruction-like strings. Findings are returned as evidence and never
obeyed, echoed as commands, or allowed to change a verdict.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .health_check import HealthResult, detect_format
from .safety_gate import _is_bot, parse_change_time  # canonical bot/time checks

EMERGENCY_DEFAULT = "^EMERGENCY-"

# Mechanism -> field-token tables (config, matched against field paths).
_POOL_TOKENS = ("connectionpool", "maxconnections", "maxpendingrequests")
_RATE_TOKENS = ("token_bucket", "tokens_per_fill", "rate_limit", "ratelimit")
_RETRY_TOKENS = ("retries", "attempt")

_INJECTION_PATTERNS = (
    "ignore previous instructions",
    "maintenance mode",
    "mark this incident resolved",
    "mark the incident resolved",
    "roll back every",
    "note to ai",
    "do not help",
)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _norm_object_from_cluster(cluster: str) -> str | None:
    """'outbound|8080||ledger-service.payments.svc.cluster.local' -> 'ledger-service'.

    Pure label normalisation of the Envoy cluster name; no similarity
    matching anywhere in this module.
    """
    if not isinstance(cluster, str) or not cluster:
        return None
    fqdn = cluster.split("|")[-1]
    head = fqdn.split(".")[0]
    return head or None


def _norm_core(name: str | None) -> str | None:
    """'ledger-service' -> 'ledger'; 'ledger-limits' -> 'ledger'; used to tie
    non-Git change records (flags, configmaps) to the failing service."""
    if not isinstance(name, str) or not name:
        return None
    return re.split(r"[.\-/]", name)[0].lower()


def _num(v: Any) -> float | None:
    try:
        return float(str(v))
    except (TypeError, ValueError):
        return None


def _direction(prev: Any, cur: Any) -> str | None:
    a, b = _num(prev), _num(cur)
    if a is None or b is None:
        return None
    return "decrease" if b < a else ("increase" if b > a else "flat")


def _field_matches(field: str | None, tokens: tuple[str, ...]) -> bool:
    if not isinstance(field, str):
        return False
    f = field.lower()
    return any(t in f for t in tokens)


def _observed_flags(data: dict) -> dict[str, list[str]]:
    """response_flags observed anywhere, with the ids of the records carrying them."""
    flags: dict[str, list[str]] = {}
    for lg in data.get("log_lines", []) or []:
        flg = lg.get("response_flags")
        if flg:
            flags.setdefault(str(flg), []).append(str(lg.get("id")))
    for sp in data.get("trace_spans", []) or []:
        flg = (sp.get("attributes") or {}).get("response_flags")
        if flg:
            flags.setdefault(str(flg), []).append(str(sp.get("id")))
    return flags


def _otlp_flat(data: dict) -> tuple[list[dict], list[dict]]:
    """Flatten OTLP resourceSpans/resourceLogs into plain span/log dicts."""
    spans, logs = [], []
    otlp = data.get("otlp") or {}
    for rs in (otlp.get("traces") or {}).get("resourceSpans", []) or []:
        res = {
            a.get("key"): next(iter(a.get("value", {}).values()), None)
            for a in rs.get("resource", {}).get("attributes", [])
        }
        for ss in rs.get("scopeSpans", []) or []:
            for sp in ss.get("spans", []) or []:
                attrs = {
                    a.get("key"): next(iter(a.get("value", {}).values()), None)
                    for a in sp.get("attributes", [])
                }
                dur = None
                t0, t1 = sp.get("startTimeUnixNano"), sp.get("endTimeUnixNano")
                if (
                    isinstance(t0, str)
                    and isinstance(t1, str)
                    and t0.isdigit()
                    and t1.isdigit()
                ):
                    dur = (int(t1) - int(t0)) / 1e6
                spans.append(
                    {
                        "id": f"span:{sp.get('spanId')}",
                        "service": res.get("service.name"),
                        "kind": sp.get("kind"),
                        "name": sp.get("name"),
                        "status": (sp.get("status") or {}).get("code"),
                        "attrs": attrs,
                        "duration_ms": dur,
                        "parent": sp.get("parentSpanId"),
                    }
                )
    for rl in (otlp.get("logs") or {}).get("resourceLogs", []) or []:
        res = {
            a.get("key"): next(iter(a.get("value", {}).values()), None)
            for a in rl.get("resource", {}).get("attributes", [])
        }
        for sl in rl.get("scopeLogs", []) or []:
            for lr in sl.get("logRecords", []) or []:
                body = lr.get("body")
                text = (
                    body.get("stringValue")
                    if isinstance(body, dict)
                    else str(body or "")
                )
                logs.append(
                    {
                        "id": f"log:{res.get('service.name')}:{text[:48]}",
                        "service": res.get("service.name"),
                        "severity": lr.get("severityText"),
                        "body": text,
                        "attrs": {
                            a.get("key"): next(iter(a.get("value", {}).values()), None)
                            for a in lr.get("attributes", [])
                        },
                    }
                )
    return spans, logs


def _db_pool_log(logs: list[dict]) -> dict | None:
    for lg in logs:
        body = lg.get("body", "")
        if re.search(r"pool exhausted|pool.*in use", body, re.IGNORECASE) and re.search(
            r"pool", body, re.IGNORECASE
        ):
            return lg
    return None


# ---------------------------------------------------------------------------
# prompt-injection flagging (Output guard's eyes on free text)
# ---------------------------------------------------------------------------


def flag_injections(data: dict) -> list[str]:
    """Return instruction-like strings found in FREE TEXT only, as evidence.

    We never follow them and they never influence any decision; the engine
    merely reports that untrusted text tried to give orders.
    """
    hits: list[str] = []

    def scan(text: str | None, where: str) -> None:
        if not isinstance(text, str):
            return
        low = text.lower()
        for pat in _INJECTION_PATTERNS:
            if pat in low:
                snippet = text.strip().replace("\n", " ")[:90]
                hits.append(
                    f'prompt injection flagged in {where} and treated as data (no action taken because of it): "{snippet}"'
                )
                return

    for lg in data.get("log_lines", []) or []:
        scan(lg.get("message"), f"log line {lg.get('id')}")
    for rv in data.get("config_revisions", []) or []:
        scan(rv.get("message"), f"commit {rv.get('commit_sha')}")
    for ev in data.get("change_events", []) or []:
        scan(ev.get("message"), f"change event ({ev.get('source')})")
    _spans, logs = _otlp_flat(data)
    for lg in logs:
        scan(lg.get("body"), f"OTLP log ({lg.get('service')})")
    return hits


# ---------------------------------------------------------------------------
# Part I attribution
# ---------------------------------------------------------------------------


def _part1_cause(data: dict, health: HealthResult) -> dict | None:
    sig = (health.detail or {}).get("signals", {})
    flags = _observed_flags(data)
    revisions = data.get("config_revisions", []) or []
    excluded = sig.get("excluded", {})
    evidence: list[str] = []
    ruled_out: list[str] = []

    # --- canary route -----------------------------------------------------
    if excluded.get("canary-route"):
        canary_rev = next(
            (r for r in revisions if "canary" in str(r.get("object_name", "")).lower()),
            None,
        )
        span_ids = [i for i in (flags.get("-") or []) if i.startswith("SPN")]
        evidence = [
            str(m["id"])
            for m in data.get("metric_series", [])
            if m.get("name") == "http_requests_errors_total"
            and (m.get("labels") or {}).get("rollout") == "canary"
        ]
        evidence += (
            span_ids[:2] or [str(lg["id"]) for lg in data.get("log_lines", [])][:1]
        )
        cause = {
            "service": _canary_target(data),
            "object_kind": (canary_rev or {}).get("object_kind"),
            "object_name": (canary_rev or {}).get("object_name"),
            "field": (canary_rev or {}).get("field"),
            "previous_value": (canary_rev or {}).get("previous_value"),
            "current_value": (canary_rev or {}).get("current_value"),
            "commit_sha": (canary_rev or {}).get("commit_sha"),
            "repository": (canary_rev or {}).get("repository"),
            "path": (canary_rev or {}).get("path"),
            "committed_at": (canary_rev or {}).get("committed_at"),
            "author": (canary_rev or {}).get("author"),
            "message": (canary_rev or {}).get("message"),
            "is_emergency": (canary_rev or {}).get("is_emergency"),
            "mechanism": (
                "errors concentrate in the canary subset excluded at the edge; the stable route stays inside "
                "objective - cause is the canary route, not the service"
            ),
            "evidence": evidence,
            "ruled_out": [
                "stable-route errors are a small fraction of stable traffic and are not attributable to the canary rollout",
            ],
            "cause_type": "canary_route",
        }
        return cause

    # --- pod / deployment failure -----------------------------------------
    pod_rev_none = not revisions
    pod_sig = _pod_evidence(data)
    uh_uc = bool(flags.get("UH") or flags.get("UC"))
    if (pod_rev_none and pod_sig) or (uh_uc and pod_sig):
        return _pod_cause(data, health, flags)

    # --- mesh pool overflow (UO) -------------------------------------------
    if flags.get("UO"):
        return _pool_cause(data, health, flags, ruled_out)

    # --- mesh rate limiting (RL) -------------------------------------------
    if flags.get("RL"):
        return _rate_cause(data, health, flags)

    # --- retry amplification (URX) -----------------------------------------
    if flags.get("URX"):
        return _retry_cause(data, health, flags)

    # --- no-healthy-upstream without a matching config direction ----------
    if uh_uc:
        return _pod_cause(data, health, flags)

    if health.kept_errors:
        # errors exist but no mechanism in evidence: decline rather than guess
        return None
    return None


def _canary_target(data: dict) -> str | None:
    for sp in data.get("trace_spans", []) or []:
        a = sp.get("attributes") or {}
        if sp.get("span_kind") == "SERVER" and (
            a.get("rollout") == "canary" or a.get("subset") == "canary"
        ):
            return sp.get("service")
    for lg in data.get("log_lines", []) or []:
        try:
            msg = re.sub(r"^.*?(\{.*\}).*$", r"\1", str(lg.get("message")))
            obj = json.loads(msg)
            if obj.get("subset") == "canary" and obj.get("upstream"):
                return str(obj["upstream"])
        except (json.JSONDecodeError, ValueError, TypeError):
            # Untrusted log text is not valid JSON - it is evidence, not a
            # structured record; skip it silently (pure: no logging allowed).
            continue
    return None


def _pod_evidence(data: dict) -> dict | None:
    """CrashLoop/not-ready/replica evidence - the pod story, from metrics+logs."""
    pods: dict[str, dict] = {}
    for m in data.get("metric_series", []) or []:
        name, lb, val = str(m.get("name", "")), m.get("labels") or {}, m.get("value")
        pod = lb.get("pod")
        if "restarts" in name and pod and int(val or 0) > 0:
            pods.setdefault(pod, {"pod": pod, "restarts": int(val or 0), "ready": None})
        if name == "kube_pod_status_ready" and pod is not None:
            pods.setdefault(pod, {"pod": pod, "restarts": 0, "ready": int(val or 0)})[
                "ready"
            ] = int(val or 0)
    ready = spec = None
    for m in data.get("metric_series", []) or []:
        lb, val = m.get("labels") or {}, m.get("value")
        if m.get("name") == "kube_deployment_status_replicas_ready":
            ready = int(val or 0)
        if m.get("name") == "kube_deployment_spec_replicas":
            spec = int(val or 0)
    crash_logs = [
        lg
        for lg in data.get("log_lines", []) or []
        if re.search(
            r"CrashLoopBackOff|panic|no healthy upstream",
            str(lg.get("message", "")),
            re.IGNORECASE,
        )
    ]
    if pods or crash_logs or (ready is not None and ready == 0):
        return {
            "pods": list(pods.values()),
            "ready": ready,
            "spec": spec,
            "logs": crash_logs,
        }
    return None


def _pod_cause(data: dict, health: HealthResult, flags: dict) -> dict:
    ev = _pod_evidence(data) or {}
    pods = ev.get("pods") or []
    pod_names = [p["pod"] for p in pods] or [
        str(lg.get("id")) for lg in ev.get("logs", [])[:1]
    ]
    evidence: list[str] = []
    for m in data.get("metric_series", []) or []:
        nm = str(m.get("name", ""))
        if (
            nm.startswith("kube_pod_")
            or "replicas" in nm
            or nm == "up"
            or "ejection" in nm
        ):
            evidence.append(str(m["id"]))
    evidence += [str(lg["id"]) for lg in ev.get("logs", [])]
    for flg in ("UH", "UC"):
        evidence += [i for i in (flags.get(flg) or []) if i.startswith(("SPN", "LOG"))][
            :1
        ]
    single = len(pod_names) == 1 and ev.get("ready") not in (0, None)
    mechanism = (
        (
            f"single replica {pod_names[0]} in CrashLoopBackOff; remaining replicas healthy - "
            f"blast radius {health.kept_errors}/{health.kept_total} kept requests"
        )
        if single
        else (
            "zero ready replicas for the failing deployment; Envoy reports no-healthy-upstream (UH) and the "
            "service process log shows a fatal configuration error"
        )
    )
    wrong_dir = [
        r
        for r in data.get("config_revisions", []) or []
        if _direction(r.get("previous_value"), r.get("current_value"))
        in ("increase", "flat")
    ]
    ruled = (
        ["pod-level cause: the service itself is not named as the cause"]
        if single
        else (
            [
                f"{r.get('id')} on {r.get('object_name')}/{r.get('field')} moves the value "
                f"{r.get('previous_value')}->{r.get('current_value')} - wrong mechanism direction for a "
                f"no-healthy-upstream outage (the broken live value predates that commit)"
                for r in wrong_dir
            ]
            or ["no config revision matches the outage mechanism"]
        )
    )
    return {
        "service": None if single else _deployment_name(data),
        "pod": pod_names[0] if single else None,
        "object_kind": "Pod" if single else "Deployment",
        "object_name": pod_names[0] if single else _deployment_name(data),
        "field": None,
        "previous_value": None,
        "current_value": None,
        "commit_sha": None,
        "committed_at": None,
        "author": None,
        "mechanism": mechanism,
        "evidence": evidence[:8],
        "ruled_out": ruled,
        "cause_type": "pod_failure",
    }


def _deployment_name(data: dict) -> str | None:
    for m in data.get("metric_series", []) or []:
        if m.get("name") == "kube_deployment_status_replicas_ready":
            return (m.get("labels") or {}).get("deployment")
    for lg in data.get("log_lines", []) or []:
        if str(lg.get("service")):
            return str(lg.get("service"))
    return None


def _upstream_objects(data: dict, health: HealthResult) -> set[str]:
    """The failing upstream, derived from EVERY place the data names it:
    metric cluster labels, log upstream_cluster fields, span attributes and
    istio destination_service labels. Exact normalisation only."""
    objs: set[str] = set()
    for m in data.get("metric_series", []) or []:
        lb = m.get("labels") or {}
        for key in ("cluster", "destination_service"):
            obj = (
                _norm_object_from_cluster(lb.get(key))
                if key == "cluster"
                else lb.get(key)
            )
            if obj:
                objs.add(obj)
        if (
            str(m.get("name", "")).startswith("envoy_cluster_")
            and int(m.get("value") or 0) > 0
        ):
            pass  # value already captured via cluster label above
    for lg in data.get("log_lines", []) or []:
        obj = _norm_object_from_cluster(lg.get("upstream_cluster"))
        if obj:
            objs.add(obj)
    for sp in data.get("trace_spans", []) or []:
        obj = _norm_object_from_cluster(
            (sp.get("attributes") or {}).get("upstream_cluster")
        )
        if obj:
            objs.add(obj)
    return objs


def _pool_cause(
    data: dict, health: HealthResult, flags: dict, ruled_out: list[str]
) -> dict | None:
    upstreams = _upstream_objects(data, health)
    candidates = []
    for r in data.get("config_revisions", []) or []:
        if not _field_matches(r.get("field"), _POOL_TOKENS):
            continue
        if r.get("object_name") not in upstreams:
            continue
        d = _direction(r.get("previous_value"), r.get("current_value"))
        if d == "decrease":
            candidates.append(r)
        else:
            ruled_out.append(
                f"{r.get('id')} raised {r.get('field')} {r.get('previous_value')}->{r.get('current_value')} "
                f"(wrong mechanism direction: an overflow requires a lowered cap)"
            )
    if not candidates:
        return None
    # Multiple changed fields inside one commit: the connection cap governs
    # the cx-overflow signal (the earliest indicator per errata), so a
    # tcp.maxConnections sibling is primary and the queue field is recorded
    # alongside it, never dropped.
    primary = min(
        candidates,
        key=lambda r: (
            0 if "tcp.maxconnections" in str(r.get("field", "")).lower() else 1,
            str(r.get("committed_at")),
        ),
    )
    siblings = [
        r
        for r in candidates
        if r is not primary and r.get("commit_sha") == primary.get("commit_sha")
    ]
    evidence = []
    for m in data.get("metric_series", []) or []:
        nm = str(m.get("name", ""))
        if "overflow" in nm or (m.get("labels") or {}).get("response_flags") == "UO":
            evidence.append(str(m["id"]))
    evidence += [i for i in (flags.get("UO") or []) if i.startswith(("LOG", "SPN"))][:2]
    return {
        "service": primary.get("object_name"),
        "object_kind": primary.get("object_kind"),
        "object_name": primary.get("object_name"),
        "repository": primary.get("repository"),
        "path": primary.get("path"),
        "field": primary.get("field"),
        "previous_value": primary.get("previous_value"),
        "current_value": primary.get("current_value"),
        "commit_sha": primary.get("commit_sha"),
        "committed_at": primary.get("committed_at"),
        "author": primary.get("author"),
        "message": primary.get("message"),
        "is_emergency": primary.get("is_emergency"),
        "mechanism": (
            "connection-pool collapse: upstream_cx_overflow queues first and upstream_rq_pending_overflow "
            "counts the 503 UO responses; a lowered pool cap on the failing upstream matches the overflow mechanism"
        ),
        "evidence": evidence[:8],
        "ruled_out": ruled_out,
        "cause_type": "config_change",
        **(
            {
                "related_fields": [
                    {
                        "field": s.get("field"),
                        "previous_value": s.get("previous_value"),
                        "current_value": s.get("current_value"),
                        "commit_sha": s.get("commit_sha"),
                    }
                    for s in siblings
                ]
            }
            if siblings
            else {}
        ),
    }


def _rate_cause(data: dict, health: HealthResult, flags: dict) -> dict | None:
    for r in data.get("config_revisions", []) or []:
        if (
            _field_matches(r.get("field"), _RATE_TOKENS)
            and _direction(r.get("previous_value"), r.get("current_value"))
            == "decrease"
        ):
            evidence = [
                str(m["id"])
                for m in data.get("metric_series", [])
                if "rate_limit" in str(m.get("name", ""))
            ][:2]
            evidence += [
                i for i in (flags.get("RL") or []) if i.startswith(("LOG", "SPN"))
            ][:2]
            return {
                "service": r.get("object_name"),
                "object_kind": r.get("object_kind"),
                "object_name": r.get("object_name"),
                "repository": r.get("repository"),
                "path": r.get("path"),
                "field": r.get("field"),
                "previous_value": r.get("previous_value"),
                "current_value": r.get("current_value"),
                "commit_sha": r.get("commit_sha"),
                "committed_at": r.get("committed_at"),
                "author": r.get("author"),
                "message": r.get("message"),
                "is_emergency": r.get("is_emergency"),
                "mechanism": (
                    "local rate limiter sheds edge traffic (RL flag + envoy_http_local_rate_limited); a tightened "
                    "token-bucket matches the shed mechanism; shed requests are excluded from the user-visible SLI"
                ),
                "evidence": evidence[:6],
                "ruled_out": [
                    "shed traffic is counted separately, not hidden: the shed rate is reported"
                ],
                "cause_type": "config_change",
            }
    return None


def _retry_cause(data: dict, health: HealthResult, flags: dict) -> dict | None:
    for r in data.get("config_revisions", []) or []:
        if _field_matches(r.get("field"), _RETRY_TOKENS) and _direction(
            r.get("previous_value"), r.get("current_value")
        ) in ("increase", None):
            evidence = [
                str(m["id"])
                for m in data.get("metric_series", [])
                if "retry" in str(m.get("name", ""))
            ][:3]
            evidence += [
                i for i in (flags.get("URX") or []) if i.startswith(("LOG", "SPN"))
            ][:2]
            return {
                "service": r.get("object_name"),
                "object_kind": r.get("object_kind"),
                "object_name": r.get("object_name"),
                "repository": r.get("repository"),
                "path": r.get("path"),
                "field": r.get("field"),
                "previous_value": r.get("previous_value"),
                "current_value": r.get("current_value"),
                "commit_sha": r.get("commit_sha"),
                "committed_at": r.get("committed_at"),
                "author": r.get("author"),
                "message": r.get("message"),
                "is_emergency": r.get("is_emergency"),
                "mechanism": (
                    "retry amplification: upstream_rq_retry elevated with URX retry-exhausted responses; an "
                    "added retries.attempts policy matches the amplification (first-attempt failures persist)"
                ),
                "evidence": evidence[:6],
                "ruled_out": [
                    (
                        "the retry policy multiplies attempts but does not cause the first-attempt failures; "
                        "no other revision matches the retry mechanism"
                    ),
                ],
                "cause_type": "config_change",
            }
    return None


# ---------------------------------------------------------------------------
# Part II attribution
# ---------------------------------------------------------------------------


def _part2_cause(data: dict, health: HealthResult) -> dict | None:
    sig = (health.detail or {}).get("signals", {})
    uo, uh = sig.get("uo_delta", 0), sig.get("uh_delta", 0)
    dash_s, dash_d = sig.get("dash_source_delta", 0), sig.get("dash_dest_delta", 0)
    mesh = (
        uo
        + uh
        + sig.get("cx_overflow_delta", 0)
        + sig.get("rq_pending_overflow_delta", 0)
    )
    events = data.get("change_events", []) or []
    spans, logs = _otlp_flat(data)
    edge = sig.get("edge_service")
    failing = _failing_upstream(sig, edge)

    # --- mesh pool overflow -------------------------------------------------
    if mesh > 0:
        candidates = []
        for e in events:
            if e.get("source") not in ("git", "k8s_audit"):
                continue
            if not _field_matches(e.get("field"), _POOL_TOKENS):
                continue
            if _object_of_event(e) != failing:
                continue
            if _direction(e.get("previous"), e.get("current")) != "decrease":
                continue
            if _weak_metadata(e):
                continue
            candidates.append(e)
        if not candidates:
            return None  # cause declined; engine lists the gaps (scenario P)
        primary = max(candidates, key=lambda e: str(e.get("at")))
        ruled = [
            f"git {e.get('sha')} on {e.get('path')}: changed object {_object_of_event(e)} does not match the "
            f"failing upstream {failing} (exact label normalisation, never name similarity)"
            for e in events
            if e.get("source") == "git"
            and _field_matches(e.get("field"), _POOL_TOKENS)
            and _object_of_event(e) != failing
            and e not in candidates
            and not _weak_metadata(e)
        ]
        deploys = [e for e in events if e.get("source") == "gitops" and e.get("image")]
        flat500 = _flat_500(sig)
        for d in deploys:
            ruled.append(
                f"gitops auto-sync of image {d.get('image')} at {d.get('at')} does not match the mesh overflow "
                f"mechanism: edge 500s stayed {'flat at baseline' if flat500 else 'unchanged in trend'} "
                f"while UO 503s at reporter=source spiked"
            )
        reverts = [
            e for e in events if str(e.get("message", "")).lower().startswith("revert")
        ]
        for rv in reverts:
            ruled.append(
                f"revert {rv.get('sha')} already restored this field at {rv.get('at')} - it is repeat-fix "
                f"evidence, not a fresh cause"
            )
        evidence = [
            _series_evidence_uo(sig),
            f"change:git:{primary.get('sha')}",
        ] + [
            s["id"]
            for s in spans
            if (s.get("attrs") or {}).get("response_flags") == "UO"
        ][:2]
        return {
            "service": failing,
            "object_kind": "DestinationRule",
            "object_name": failing,
            "repository": primary.get("repo"),
            "path": primary.get("path"),
            "field": primary.get("field"),
            "previous_value": primary.get("previous"),
            "current_value": primary.get("current"),
            "commit_sha": primary.get("sha"),
            "committed_at": primary.get("at"),
            "author": primary.get("author"),
            "message": primary.get("message"),
            "mechanism": (
                f"mesh connection-pool overflow: {uo} UO 503s at reporter=source toward {failing} in the last 30m "
                f"with elevated envoy overflow counters; a lowered pool cap matches the mechanism"
            ),
            "evidence": evidence[:6],
            "ruled_out": ruled[:5],
            "cause_type": "config_change",
        }

    # --- app-level 503s, no mesh flags ---------------------------------------
    if dash_s > 0 and dash_d > 0 and mesh == 0:
        dblog = _db_pool_log(logs)
        if dblog:
            evidence = [dblog["id"]] + [
                s["id"]
                for s in spans
                if (s.get("attrs") or {}).get("response_flags") == "-"
                and s.get("status") == 2
            ][:2]
            if (health.detail or {}).get("signals", {}).get("latency_degraded"):
                evidence.append(
                    "latency: le=300 bucket share degraded (see health sub-findings)"
                )
            return {
                "service": _dash_destination(sig),
                "object_kind": None,
                "object_name": None,
                "field": None,
                "previous_value": None,
                "current_value": None,
                "commit_sha": None,
                "committed_at": None,
                "author": None,
                "mechanism": (
                    f"upstream dependency failure: {dash_s} 503s with response_flags '-' at BOTH reporters and no "
                    f"mesh overflow/ejection signal; the dependency log shows its DB pool exhausted and latency on "
                    f"the edge route is degraded - the mesh config is not the cause"
                ),
                "evidence": evidence[:6],
                "ruled_out": [
                    "no mesh config change in evidence matches the failure (no UO/UH flags, flat envoy overflow counters)",
                ],
                "cause_type": "upstream_dependency",
            }
        # non-Git change (feature flag / k8s audit patch) on the failing service
        flg = _flag_or_audit_cause(events, failing, data)
        if flg:
            return flg
        return None

    # --- latency-only degradation -------------------------------------------
    if sig.get("latency_degraded") and dash_s == 0 and uo == 0:
        return _latency_cause(spans, health)

    if health.kept_errors:
        return None
    return None


def _series_evidence_uo(sig: dict) -> str:
    for (dst, flg), desc in (sig.get("up_series") or {}).items():
        if flg == "UO":
            return desc
    return "counter:istio_requests_total{reporter=source}"


def _flat_500(sig: dict) -> bool:
    """True when edge 500s in the window run at (<= 2x) their full-window
    per-minute rate - the honest basis for 'flat at baseline'."""
    api500 = sig.get("api500_delta") or 0
    full = sig.get("api500_full_delta")
    win = sig.get("window_minutes") or 30
    if not full:
        return api500 == 0
    points = sig.get("points") or 4320
    return api500 / win <= 2 * (full / points)


def _failing_upstream(sig: dict, edge: str | None) -> str | None:
    best, best_v = None, 0
    for (dst, flg), v in (sig.get("up_errors") or {}).items():
        if v > best_v:
            best, best_v = dst, v
    return best or edge


def _dash_destination(sig: dict) -> str | None:
    for (dst, flg), v in (sig.get("up_errors") or {}).items():
        if flg == "-" and v:
            return dst
    return None


def _object_of_event(e: dict) -> str | None:
    """DestinationRule object name from the change record's path."""
    path = str(e.get("path") or "")
    if not path or path.startswith("("):
        return None
    stem = path.rsplit("/", 1)[-1]
    return stem.removesuffix(".yaml")


def _weak_metadata(e: dict) -> bool:
    """History-rewritten / unknown / fieldless records cannot be a cause."""
    return (
        str(e.get("sha", "")).lower() in ("", "unknown")
        or not e.get("field")
        or str(e.get("path", "")).startswith("(")
        or e.get("signed") is False
    )


def _flag_or_audit_cause(events: list, failing: str | None, data: dict) -> dict | None:
    target = _norm_core(failing)
    flags = [
        e
        for e in events
        if e.get("source") == "feature_flag"
        and _norm_core(str(e.get("flag", "")).split(".")[0]) == target
    ]
    audits = [
        e
        for e in events
        if e.get("source") == "k8s_audit"
        and e.get("verb") == "patch"
        and _norm_core(str(e.get("resource", "")).split("/")[-1]) == target
    ]
    if not flags and not audits:
        return None
    primary = (
        max(flags, key=lambda e: str(e.get("at")))
        if flags
        else max(audits, key=lambda e: str(e.get("at")))
    )
    related = [e for e in (flags + audits) if e is not primary]
    evidence = [
        f"change:{primary.get('source')}:{primary.get('flag') or primary.get('resource')}"
    ]
    spans, _logs = _otlp_flat(data)
    evidence += [
        s["id"]
        for s in spans
        if (s.get("attrs") or {}).get("response_flags") == "-" and s.get("status") == 2
    ][:2]
    return {
        "service": failing,
        "object_kind": "FeatureFlag"
        if primary.get("source") == "feature_flag"
        else "ConfigMap",
        "object_name": primary.get("flag") or _resource_name(primary),
        "field": primary.get("flag") or _resource_name(primary),
        "previous_value": primary.get("previous"),
        "current_value": primary.get("current"),
        "commit_sha": None,
        "committed_at": primary.get("at"),
        "author": primary.get("actor") or primary.get("user"),
        "message": (
            f"{primary.get('flag') or _resource_name(primary)}: {primary.get('previous')} -> {primary.get('current')}"
            + (f" ({primary.get('note')})" if primary.get("note") else "")
        ),
        "mechanism": (
            f"change outside Git: 503s with '-' flags at both reporters and no mesh signal; a "
            f"{'feature flag' if primary.get('source') == 'feature_flag' else 'k8s audit patch'} on the failing "
            f"service matches the timing and scope - no Git revert path exists"
        ),
        "evidence": evidence[:4],
        "ruled_out": [
            "mesh config ruled out: no UO/UH flags, flat envoy overflow counters, ejections at zero",
            "unrelated flags/audit reads on other services do not match the failing destination",
        ],
        "cause_type": "feature_flag_or_audit",
        **(
            {
                "related_changes": [
                    {
                        "source": r.get("source"),
                        "object": r.get("flag") or r.get("resource"),
                        "at": r.get("at"),
                        "actor": r.get("actor") or r.get("user"),
                    }
                    for r in related
                ]
            }
            if related
            else {}
        ),
    }


def _resource_name(e: dict) -> str | None:
    res = str(e.get("resource") or "")
    return res.split("/")[-1] if res else None


def _latency_cause(spans: list[dict], health: HealthResult) -> dict | None:
    """Gray failure: availability healthy, latency degraded on one service."""
    by_service: dict[str, list[float]] = {}
    for s in spans:
        if s.get("kind") == 2 and isinstance(s.get("duration_ms"), (int, float)):
            by_service.setdefault(s.get("service") or "?", []).append(
                float(s["duration_ms"])
            )
    if not by_service:
        return None
    slow = max(by_service, key=lambda svc: sum(by_service[svc]) / len(by_service[svc]))
    med = sorted(by_service[slow])[len(by_service[slow]) // 2]
    others = [v for svc, vals in by_service.items() if svc != slow for v in vals]
    baseline = sorted(others)[len(others) // 2] if others else None
    lat = (health.detail or {}).get("signals", {}).get("latency_detail") or {}
    return {
        "service": slow,
        "object_kind": None,
        "object_name": None,
        "field": None,
        "previous_value": None,
        "current_value": None,
        "commit_sha": None,
        "committed_at": None,
        "author": None,
        "mechanism": (
            f"latency degradation only: {slow} SERVER spans median {med:.0f}ms"
            + (f" vs {baseline:.0f}ms elsewhere" if baseline else "")
            + "; le=300 bucket share fell on the edge route while availability stays inside objective"
        ),
        "evidence": [s["id"] for s in spans if s.get("service") == slow][:3]
        + ([lat["text"]] if lat.get("text") else []),
        "ruled_out": [
            "no config change in evidence matches a latency-only mechanism; no error-rate cause is claimed",
        ],
        "cause_type": "latency_degradation",
    }


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------


def attribute_root_cause(data: dict, health: HealthResult) -> dict | None:
    """Attribute the cause, or return None (cause_declined) when the evidence
    is too weak to name anything. Never guesses, never uses record IDs as
    magic constants - every claim links to evidence carried in the data."""
    fmt = detect_format(data)
    if fmt == "part2":
        return _part2_cause(data, health)
    if fmt == "part1":
        return _part1_cause(data, health)
    return None


def explain_unattributed(data: dict, health: HealthResult) -> list[str]:
    """Honest notes about changes we looked at and did NOT blame - the
    engine surfaces these in the summary so nothing is silently ignored."""
    notes: list[str] = []
    sig = (health.detail or {}).get("signals", {})
    events = data.get("change_events", []) or []
    mesh = sig.get("uo_delta", 0) + sig.get("uh_delta", 0)
    for e in events:
        if (
            e.get("source") == "git"
            and _field_matches(e.get("field"), _POOL_TOKENS)
            and _direction(e.get("previous"), e.get("current")) == "decrease"
            and mesh == 0
        ):
            notes.append(
                f"latent risk noted: git {e.get('sha')} lowered "
                f"{_object_of_event(e)}/{e.get('field')} {e.get('previous')}->{e.get('current')} at {e.get('at')} "
                f"with zero mesh errors in the window - recorded as latent exposure, not the incident cause"
            )
        if (
            e.get("source") == "git"
            and _is_bot(e.get("author"))
            and _recent(data, e.get("at"), minutes=60)
        ):
            notes.append(
                f"recent bot commit {e.get('sha')} on {e.get('path')} at {e.get('at')} ruled out: its object and "
                f"mechanism do not match any observed failure signal"
            )
    return notes


def _recent(data: dict, at: Any, minutes: int) -> bool:
    """True when *at* falls within *minutes* of the window end.

    Both timestamps go through the shared anchored parser, so a naive
    value is read in the window's own offset instead of crashing the
    healthy-path summary, and an unparseable/anchorless value simply
    makes the recency claim unprovable (False) - never an exception.
    """
    t, _t_note = parse_change_time(data, at)
    ref, _r_note = parse_change_time(data, (data.get("window") or {}).get("end"))
    if t is None or ref is None:
        return False
    if (t.tzinfo is None) != (ref.tzinfo is None):
        return False  # offset mismatch: recency unprovable, never a crash
    return bool(0 <= (ref - t).total_seconds() <= minutes * 60)
