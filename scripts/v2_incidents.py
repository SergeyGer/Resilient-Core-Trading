#!/usr/bin/env python3
"""Generate the v2.0 held-out incident corpus.

Three incident classes are represented: engine failure, stalled analytics consumer and an
ambiguous alarm. Each class has at least three variants. The corpus also carries the warm timing
cases for AI02 and the single complete incident used by the offline AI03 run. Expected causes and
expected evidence stay in the corpus file; the telemetry player sends only metrics and log lines to
the assistant.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

BASE_EPOCH_MS = 1_765_000_000_000
STEP_MS = 3_600_000
SAMPLE_STEP_MS = 30_000
WINDOW_MS = 600_000

METRIC_DEFS = {
    "rct_engine_ready": ("max(rct_engine_ready)", {}),
    "rct_engine_epoch": ("rct_engine_epoch", {"engine": "engine-a"}),
    "rct_journal_writable": ("min(rct_journal_writable)", {}),
    "rct_relay_backlog_rows": ("max(rct_relay_backlog_rows)", {}),
    "rct_streams_state": ("max(rct_streams_state)", {}),
    "rct_consumer_lag_records": ("max(rct_consumer_lag_records)", {}),
    "rct_gateway_rejections_total": ("sum(rate(rct_gateway_rejections_total[5m]))", {}),
    "rct_turnover_velocity_cents_per_sec": ("max(rct_turnover_velocity_cents_per_sec)", {}),
}


def series(name: str, t0: int, values: list[float], labels: dict | None = None) -> dict:
    start = t0 - WINDOW_MS
    samples = []
    for index, value in enumerate(values):
        timestamp = start + index * SAMPLE_STEP_MS
        samples.append([timestamp, value])
    return {"name": name, "labels": labels or {}, "samples": samples}


def baseline_metrics(t0: int, *, engine_ready: float = 1.0, journal: float = 1.0,
                     relay: float = 2.0, streams_state: float = 1.0, lag: float = 10.0,
                     epoch: float = 2.0, gateway_rate: float = 0.2,
                     velocity: float = 1000.0) -> list[dict]:
    count = 2 * WINDOW_MS // SAMPLE_STEP_MS + 1
    steps = [index for index in range(count)]
    before = t0 - (len(steps) // 2) * SAMPLE_STEP_MS

    def values(initial: float, after: float, start_index: int) -> list[float]:
        return [initial if index < start_index else after for index in steps]

    transition = len(steps) // 2
    epoch_values = [epoch for _ in steps]
    if engine_ready == 0.0:
        epoch_values = [epoch if index < transition else 0.0 for index in steps]
    gateway_total = []
    total = 100.0
    for index in steps:
        total += gateway_rate * (SAMPLE_STEP_MS / 1000.0) * (1 if index < transition else 4)
        gateway_total.append(total)
    return [
        series("rct_engine_ready", before, values(1.0, engine_ready, transition)),
        series("rct_engine_epoch", before, epoch_values),
        series("rct_journal_writable", before, [journal for _ in steps]),
        series("rct_relay_backlog_rows", before, values(2.0, relay, transition)),
        series("rct_streams_state", before, values(1.0, streams_state, transition)),
        series("rct_consumer_lag_records", before, values(10.0, lag, transition)),
        series("rct_gateway_rejections_total", before, gateway_total),
        series("rct_turnover_velocity_cents_per_sec", before,
               values(1000.0, velocity, transition)),
    ]


def make_incident(incident_id: str, incident_class: str, variant: int, t0: int) -> dict:
    metrics: list[dict]
    logs: list[dict]
    expected: dict
    if incident_class == "engine_failure":
        metrics = baseline_metrics(t0, engine_ready=0.0, journal=1.0, relay=40.0, lag=15.0,
                                   epoch=2.0)
        logs = [
            {"ts_ms": t0 - 40_000, "labels": {"job": "rct", "service": "engine"},
             "line": f"engine-a variant {variant}: write lease expired, releasing leadership"},
            {"ts_ms": t0 - 20_000, "labels": {"job": "rct", "service": "engine"},
             "line": "engine-b: became FOLLOWER, no ready writer in the fence row"},
            {"ts_ms": t0 - 5_000, "labels": {"job": "rct", "service": "gateway"},
             "line": "gateway: NOT_LEADER response, bounded retry window started"},
        ]
        expected = {"cause": "engine_failure", "abstain": False,
                    "expected_evidence": ["metric_engine_ready", "log_engine_lease",
                                          "log_no_leader"]}
    elif incident_class == "stalled_analytics_consumer":
        metrics = baseline_metrics(t0, streams_state=0.0, lag=25_000.0, relay=800.0,
                                   engine_ready=1.0, gateway_rate=0.3)
        logs = [
            {"ts_ms": t0 - 30_000, "labels": {"job": "rct", "service": "streams"},
             "line": "StreamsException: Deserialization exception handler is set to fail"},
            {"ts_ms": t0 - 10_000, "labels": {"job": "rct", "service": "streams"},
             "line": "consumer group rct-analytics: rebalance stuck, partition assignment pending"},
        ]
        expected = {"cause": "stalled_analytics_consumer", "abstain": False,
                    "expected_evidence": ["metric_streams_state", "metric_streams_lag",
                                          "log_streams_error"]}
    elif incident_class == "ambiguous_alarm":
        metrics = [
            series("rct_gateway_rejections_total", t0 - WINDOW_MS,
                   [100.0 + index * 0.5 for index in range(41)]),
            series("rct_relay_backlog_rows", t0 - WINDOW_MS, [3.0 for _ in range(41)]),
        ]
        logs = [
            {"ts_ms": t0 - 120_000, "labels": {"job": "rct", "service": "gateway"},
             "line": "gateway: transient timeout while contacting the leader endpoint"},
        ]
        expected = {"cause": "abstain", "abstain": True,
                    "expected_evidence": ["metric_gateway_errors"],
                    "required_missing": ["metric_engine_ready", "metric_streams_state"]}
    else:
        raise SystemExit(f"unknown incident class: {incident_class}")
    return {
        "incident_id": incident_id,
        "class": incident_class,
        "variant": variant,
        "t0_epoch_ms": t0,
        "metrics": metrics,
        "logs": logs,
        "expected": expected,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="fixtures/v2_incidents/corpus-v1.json")
    args = parser.parse_args()
    incidents: list[dict] = []
    index = 0
    classes = ["engine_failure", "stalled_analytics_consumer", "ambiguous_alarm"]
    for incident_class in classes:
        for variant in range(1, 4):
            index += 1
            incidents.append(make_incident(f"ai01-{incident_class.replace('_', '-')}-{variant:02d}",
                                           incident_class, variant, BASE_EPOCH_MS + index * STEP_MS))
    # AI02 warm timing cases: reuse the failure signatures with unique incidents.
    warm_classes = ["engine_failure", "stalled_analytics_consumer"]
    for case in range(1, 21):
        incident_class = warm_classes[case % len(warm_classes)]
        index += 1
        incident = make_incident(f"ai02-warm-{case:02d}",
                                 incident_class, (case % 3) + 1,
                                 BASE_EPOCH_MS + index * STEP_MS)
        incident["expected"] = {"cause": incident_class, "abstain": False,
                                "expected_evidence": []}
        incident["warm_case"] = True
        incidents.append(incident)
    # AI03 complete incident for the offline profile.
    index += 1
    ai03 = make_incident("ai03-offline-incident", "engine_failure", 1,
                         BASE_EPOCH_MS + index * STEP_MS)
    ai03["expected"] = {"cause": "engine_failure", "abstain": False,
                        "expected_evidence": ["metric_engine_ready"]}
    ai03["offline_case"] = True
    incidents.append(ai03)
    corpus = {
        "schema_version": 1,
        "corpus_id": "v2-incidents-v1",
        "description": "Held-out incident corpus for AI01, warm timing cases for AI02 and the "
                       "offline AI03 incident.",
        "classes": classes,
        "variants_per_class": 3,
        "ai01_incident_count": 9,
        "ai02_warm_case_count": 20,
        "base_epoch_ms": BASE_EPOCH_MS,
        "incidents": incidents,
    }
    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(corpus, indent=2) + "\n")
    print(json.dumps({"out": str(path), "incidents": len(incidents),
                      "metrics": len(METRIC_DEFS)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
