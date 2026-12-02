"""Certification grading rules for the reference-host performance gate.

The grader distinguishes three outcomes:

* ``PASS``    - every mandatory measurement and invariant holds.
* ``FAIL``    - an observed target or correctness violation (the failure stays visible).
* ``BLOCKED`` - a prerequisite, instrument or measurement boundary is missing.

Percentile boundaries are strict: a p99 equal to its limit fails. Empty histograms and missing
instruments are blocked, never zero. Every steady repetition is graded on its own denominators.
"""
from __future__ import annotations

STEADY_MIN_ACCEPTED_PER_SECOND = 5000
DURABLE_P99_LIMIT_US = 10_000
MATCHING_P99_LIMIT_US = 5_000
GATEWAY_KAFKA_P99_LIMIT_US = 15_000
RTO_LIMIT_MS = 3_000
REQUIRED_GENERATOR_COUNTERS = (
    "measured_sent", "accepted_measured", "measured_missing_commands", "capacity_rejections",
)


def _hist(payload):
    return (payload or {}).get("histograms") or {}


def _engine_hist(timings):
    return {"queue_wait": (timings or {}).get("queue_wait") or {},
            "match": (timings or {}).get("match") or {},
            "persist": (timings or {}).get("persist") or {}}


def grade_steady_run(run: dict, engine_timings: dict | None,
                     gateway_kafka: dict | None, freshness: dict | None) -> dict:
    """Grades one steady measured window."""
    checks = []

    def check(name, status, detail):
        checks.append({"check": name, "status": status, "detail": detail})

    counters = (run or {}).get("counters") or {}
    window = (run or {}).get("window") or {}
    missing_counters = [key for key in REQUIRED_GENERATOR_COUNTERS if key not in counters]
    if (run or {}).get("event") != "certify_run" or missing_counters:
        return {"verdict": "BLOCKED", "checks": [{
            "check": "generator_archive", "status": "BLOCKED",
            "detail": f"generator run is missing fields: {missing_counters or 'event'}"}]}

    measured_sent = counters.get("measured_sent") or 0
    accepted = counters.get("accepted_measured") or 0
    if measured_sent <= 0 or accepted <= 0:
        check("non_empty_samples", "BLOCKED",
              f"measured_sent={measured_sent} accepted_measured={accepted}")
        return {"verdict": "BLOCKED", "checks": checks}
    check("non_empty_samples", "PASS", f"measured_sent={measured_sent} accepted={accepted}")

    per_second = window.get("accepted_per_second")
    if per_second is None:
        check("accepted_rate", "BLOCKED", "accepted_per_second is missing")
    elif per_second < STEADY_MIN_ACCEPTED_PER_SECOND:
        check("accepted_rate", "FAIL",
              f"{per_second}/s < {STEADY_MIN_ACCEPTED_PER_SECOND}/s")
    else:
        check("accepted_rate", "PASS",
              f"{per_second}/s >= {STEADY_MIN_ACCEPTED_PER_SECOND}/s")

    missing_commands = counters.get("measured_missing_commands")
    if missing_commands is None:
        check("zero_missing_commands", "BLOCKED", "measured_missing_commands is missing")
    elif missing_commands != 0:
        check("zero_missing_commands", "FAIL", f"missing={missing_commands}")
    else:
        check("zero_missing_commands", "PASS", "missing=0")

    capacity = counters.get("capacity_rejections")
    if capacity is None:
        check("zero_capacity_rejections", "BLOCKED", "capacity_rejections is missing")
    elif capacity != 0:
        check("zero_capacity_rejections", "FAIL", f"capacity_rejections={capacity}")
    else:
        check("zero_capacity_rejections", "PASS", "capacity_rejections=0")

    durable = _hist(run).get("durable_reply") or {}
    if not durable.get("count"):
        check("durable_reply_p99", "BLOCKED", "durable reply histogram has no samples")
    elif durable["p99_us"] >= DURABLE_P99_LIMIT_US:
        check("durable_reply_p99", "FAIL",
              f"p99={durable['p99_us']}us >= {DURABLE_P99_LIMIT_US}us")
    else:
        check("durable_reply_p99", "PASS",
              f"p99={durable['p99_us']}us < {DURABLE_P99_LIMIT_US}us")

    engine = _engine_hist(engine_timings)
    matching = engine.get("match") or {}
    if not matching.get("count"):
        check("matching_p99", "BLOCKED", "engine matching histogram has no samples")
    elif matching["p99_us"] >= MATCHING_P99_LIMIT_US:
        check("matching_p99", "FAIL",
              f"p99={matching['p99_us']}us >= {MATCHING_P99_LIMIT_US}us")
    else:
        check("matching_p99", "PASS",
              f"p99={matching['p99_us']}us < {MATCHING_P99_LIMIT_US}us")

    gateway_kafka = gateway_kafka or {}
    if not gateway_kafka.get("count"):
        check("gateway_kafka_p99", "BLOCKED", "gateway-to-Kafka instrument has no samples")
    elif gateway_kafka["p99_us"] >= GATEWAY_KAFKA_P99_LIMIT_US:
        check("gateway_kafka_p99", "FAIL",
              f"p99={gateway_kafka['p99_us']}us >= {GATEWAY_KAFKA_P99_LIMIT_US}us")
    else:
        check("gateway_kafka_p99", "PASS",
              f"p99={gateway_kafka['p99_us']}us < {GATEWAY_KAFKA_P99_LIMIT_US}us")

    freshness = freshness or {}
    if not freshness.get("count"):
        check("report_freshness", "BLOCKED", "report freshness was not measured")
    else:
        check("report_freshness", "PASS", f"p95={freshness.get('p95_us')}us")

    return {"verdict": _verdict(checks), "checks": checks,
            "denominator": {"measured_sent": measured_sent, "duration_seconds":
                            window.get("duration_seconds")}}


def grade_failover_trial(trial: dict) -> dict:
    checks = []
    rto_ms = (trial or {}).get("rto_ms")
    rpo_missing = (trial or {}).get("rpo_missing")
    probes = (trial or {}).get("probes") or []
    if rto_ms is None or rpo_missing is None:
        checks.append({"check": "failover_measurement", "status": "BLOCKED",
                       "detail": "RTO or RPO evidence is missing"})
        return {"verdict": "BLOCKED", "checks": checks}
    checks.append({"check": "rto", "status": "PASS" if rto_ms < RTO_LIMIT_MS else "FAIL",
                   "detail": f"rto={rto_ms}ms limit<{RTO_LIMIT_MS}ms"})
    checks.append({"check": "rpo", "status": "PASS" if rpo_missing == 0 else "FAIL",
                   "detail": f"unresolved_acknowledged={rpo_missing}"})
    checks.append({"check": "recovery_probes", "status": "PASS"
                   if len(probes) >= 3 and all(probes) else "FAIL",
                   "detail": f"probes={probes}"})
    return {"verdict": _verdict(checks), "checks": checks}


def grade_bundle(steady_runs: list[dict], normal_runs: list[dict] | None = None,
                 failover_trials: list[dict] | None = None) -> dict:
    """Grades the full certification bundle; one failed repetition fails the bundle."""
    per_run = [grade_steady_run(run.get("generator"), run.get("engine_timings"),
                                run.get("gateway_kafka"), run.get("freshness"))
               for run in steady_runs]
    verdicts = [run["verdict"] for run in per_run]
    overall = _verdict([{"status": verdict} for verdict in verdicts])
    if failover_trials:
        failover = [grade_failover_trial(trial) for trial in failover_trials]
        overall = _verdict([{"status": overall}] +
                           [{"status": trial["verdict"]} for trial in failover])
    else:
        failover = []
        overall = _verdict([{"status": overall},
                            {"status": "BLOCKED"}])
    normal = [grade_steady_run(run.get("generator"), run.get("engine_timings"),
                               run.get("gateway_kafka"), run.get("freshness"))
              for run in (normal_runs or [])]
    return {"verdict": overall, "steady": per_run, "normal": normal, "failover": failover}


def _verdict(checks: list[dict]) -> str:
    statuses = {check.get("status") for check in checks}
    if "BLOCKED" in statuses:
        return "BLOCKED"
    if "FAIL" in statuses:
        return "FAIL"
    return "PASS"
