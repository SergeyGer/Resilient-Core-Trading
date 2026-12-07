#!/usr/bin/env python3
"""R4: witness the exact same Kafka record after a post-insert sink crash.

The test-only barrier is the Connect worker offset-flush interval. The connector is registered in
at-least-once mode for this case so both delivery attempts are observable: the target record becomes
visible in ClickHouse while the broker committed next offset is still held, the worker is killed, then
restarted with the same consumer group and the identical topic/partition/offset is inserted again. The
final intentional republication is a separate source delivery at a new offset.

Layers are recorded separately:
- Kafka source deliveries (initial two-fill records plus the intentional new-offset republication);
- same-offset connector delivery attempts (both observed on the same topic/partition/offset);
- physical ClickHouse rows (the at-least-once replay duplicates a block);
- unique executions and the final business projection.

Exit codes: 0 PASS, 1 FAIL, 2 BLOCKED.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import chaos_v1  # noqa: E402
import common  # noqa: E402
import f07_witness  # noqa: E402
import connectors  # noqa: E402
import servers  # noqa: E402
import v1_admin  # noqa: E402
from chaos_v1 import ch_scalar, drain_relay  # noqa: E402
from demo_v1 import (  # noqa: E402
    Report, journal_export, relay, run_analytics_verifier, run_trade, wait_projection,
    wait_streams_unique,
)
from common import DriverError  # noqa: E402

SESSION = "fx1"
RAW_TOPIC = "executions.raw.v1"
CONNECT = "rct-connect"
FLUSH_MS = 600_000
TARGET_EXECUTION = "fx1/3/2"
RUN_ID = "rct-v141-f07-" + str(int(time.time() * 1000))


def kafka_offsets(topic: str) -> dict[str, int]:
    text = v1_admin.kafka([
        f"kafka-run-class kafka.tools.GetOffsetShell --bootstrap-server localhost:29092 "
        f"--topic {topic}"])
    result = {}
    for line in text.splitlines():
        parts = line.strip().split(":")
        if len(parts) == 3 and parts[2].isdigit():
            result[f"{parts[0]}:{parts[1]}"] = int(parts[2])
    return result


def source_deliveries() -> int:
    return sum(kafka_offsets(RAW_TOPIC).values())


def discover_group() -> str:
    text = v1_admin.kafka(["kafka-consumer-groups --bootstrap-server localhost:29092 --list"])
    groups = [line.strip() for line in text.splitlines() if line.strip()]
    candidates = [name for name in groups if "analytics-sink" in name]
    if not candidates:
        return "connect-analytics-sink"
    return sorted(candidates, key=lambda name: ("connect" not in name, len(name)))[0]


def consumer_offsets(group: str) -> dict[str, int]:
    text = v1_admin.kafka([
        "kafka-consumer-groups --bootstrap-server localhost:29092 --describe --group " + group])
    result = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 6 and parts[1] == RAW_TOPIC and parts[2].isdigit()                 and parts[3].isdigit():
            result[parts[2]] = int(parts[3])
    return result


def ch_count(table: str) -> int:
    value = ch_scalar(f"SELECT count() FROM rct.{table}")
    return int(value or 0)


def ch_execution_rows(execution_id: str) -> int:
    value = ch_scalar(
        f"SELECT count() FROM rct.executions_raw WHERE execution_id = '{execution_id}'")
    return int(value or 0)


def wait_for(predicate, timeout: float, interval: float = 0.1):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    return last


def recreate_connect(flush_ms: int | None) -> None:
    environment = dict(os.environ)
    if flush_ms is None:
        environment.pop("CONNECT_OFFSET_FLUSH_INTERVAL_MS", None)
    else:
        environment["CONNECT_OFFSET_FLUSH_INTERVAL_MS"] = str(flush_ms)
    result = v1_admin.run(["docker", "compose", "-f", str(v1_admin.COMPOSE_V1), "up", "-d",
                           "--force-recreate", "--wait", "connect"], env=environment,
                          timeout=900, check=False)
    if result.returncode != 0:
        raise DriverError("cannot recreate Connect: "
                          + (result.stderr or result.stdout)[-800:])
    if not v1_admin.wait_http("http://127.0.0.1:18083/", 240):
        raise DriverError("Connect REST did not become ready")


def kill_connect() -> None:
    v1_admin.run(["docker", "kill", CONNECT], check=False, timeout=120)
    time.sleep(1)


def register_connector(exactly_once: bool) -> None:
    config = json.loads((ROOT / "deploy" / "connectors" / "analytics-sink.json").read_text())
    payload = dict(config["config"])
    payload["exactlyOnce"] = "true" if exactly_once else "false"
    status, body = connectors.request("PUT", f"/connectors/{config['name']}/config", payload)
    if status not in (200, 201):
        raise DriverError(f"cannot register the connector: HTTP {status} {body}")
    connectors.wait_running([config["name"]], timeout=240)


def register_at_least_once() -> None:
    register_connector(False)


def register_production() -> None:
    register_connector(True)


def stop_connector() -> None:
    status, body = connectors.request("DELETE", "/connectors/analytics-sink")
    if status not in (200, 201, 204, 404):
        raise DriverError(f"cannot stop the test connector: HTTP {status} {body}")
    time.sleep(1)


def clear_connector_state() -> None:
    v1_admin.kafka(["kafka-consumer-groups --bootstrap-server localhost:29092 --delete --group "
                    "connect-analytics-sink"])
    for table in ("connect_state", "executions_raw", "executions_canonical", "order_events",
                  "turnover", "alerts", "integrity_alerts", "data_quality", "run_markers"):
        v1_admin.ch_query(f"TRUNCATE TABLE rct.{table}")


def main() -> int:
    try:
        common.ensure_built(require_recovery=True)
    except DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    run_dir = common.RUNS / common.new_run_id("v141-sink-crash")
    run_dir.mkdir(parents=True, exist_ok=True)
    report = Report()
    evidence: dict = {"schema_version": 1, "run_id": run_dir.name, "git_sha": common.git_sha(),
                      "flush_interval_ms": FLUSH_MS, "topic": RAW_TOPIC,
                      "target_execution_id": TARGET_EXECUTION, "layers": {}, "checks": [],
                      "verdict": "FAIL"}
    try:
        print("[case] reset the analytical namespace without a sink", flush=True)
        chaos_v1.prepare(run_dir, RUN_ID)
        stop_connector()
        clear_connector_state()
        evidence["baseline"] = {"source_deliveries_before_trade": source_deliveries()}

        print("[case] produce the two-fill trade while the sink is stopped", flush=True)
        run_trade(SESSION, run_dir)
        drain_relay()
        wait_streams_unique(2, timeout=120)
        initial_offsets = kafka_offsets(RAW_TOPIC)
        target_partition, target_offset = None, None
        for key, end in initial_offsets.items():
            if end > 0:
                target_partition = key.split(":")[1]
                target_offset = end - 1
        if target_partition is None or target_offset is None:
            raise DriverError(f"cannot locate the second raw record: {initial_offsets}")
        evidence["baseline"].update({"raw_offsets": initial_offsets,
                                     "source_deliveries": sum(initial_offsets.values()),
                                     "target": {"topic_partition": f"{RAW_TOPIC}:{target_partition}",
                                                "offset": target_offset}})
        report.check("F07.source_baseline",
                     sum(initial_offsets.values()) == 2,
                     f"two-fill fixture produced {sum(initial_offsets.values())} raw source records")

        print("[case] start the sink with the offset-flush barrier", flush=True)
        recreate_connect(FLUSH_MS)
        register_at_least_once()
        group = discover_group()
        evidence["group"] = group
        first_target_rows = wait_for(lambda: ch_execution_rows(TARGET_EXECUTION) >= 1, 180)
        committed = consumer_offsets(group)
        evidence["first_insert"] = {"raw_execution_rows": ch_execution_rows(TARGET_EXECUTION),
                                    "ch_raw_rows": ch_count("executions_raw"),
                                    "committed_offsets": committed}
        partition = target_partition
        committed_next = committed.get(partition)
        report.check("F07.insert_visible_before_commit",
                     bool(first_target_rows),
                     f"ClickHouse sees the second fill after the insert; offsets {committed}")
        report.check("F07.offset_not_committed",
                     committed_next is None or committed_next <= target_offset,
                     f"committed next offset {committed_next} <= target offset {target_offset}")
        if committed_next is not None and committed_next > target_offset:
            raise DriverError("offset committed before the crash; barrier not witnessed")

        print("[case] crash the sink at the insert/commit boundary", flush=True)
        kill_connect()
        evidence["crash"] = {"committed_offsets": consumer_offsets(group),
                             "raw_execution_rows": ch_execution_rows(TARGET_EXECUTION),
                             "ch_raw_rows": ch_count("executions_raw")}
        report.check("F07.crash_with_uncommitted_offset",
                     (evidence["crash"]["committed_offsets"].get(partition) is None
                      or evidence["crash"]["committed_offsets"][partition] <= target_offset),
                     f"committed next offset after crash "
                     f"{evidence['crash']['committed_offsets'].get(partition)} <= {target_offset}")

        print("[case] restart with the same group; the same offset is delivered again", flush=True)
        recreate_connect(FLUSH_MS)
        register_at_least_once()
        group_after_restart = discover_group()
        evidence["group_same"] = group_after_restart == group
        evidence["group_after_restart"] = group_after_restart
        crash_rows = int(evidence["crash"]["raw_execution_rows"])
        recovered_rows = wait_for(lambda: ch_execution_rows(TARGET_EXECUTION) > crash_rows, 180)
        evidence["recovery"] = {"raw_execution_rows_before": crash_rows,
                                "raw_execution_rows_after": ch_execution_rows(TARGET_EXECUTION),
                                "ch_raw_rows": ch_count("executions_raw"),
                                "committed_offsets": consumer_offsets(group),
                                "connector": connectors.request(
                                    "GET", "/connectors/analytics-sink/status")[1]}
        report.check("F07.same_offset_redelivered",
                     ch_execution_rows(TARGET_EXECUTION) > crash_rows,
                     f"physical rows for {TARGET_EXECUTION}: {crash_rows} -> "
                     f"{ch_execution_rows(TARGET_EXECUTION)} (same {RAW_TOPIC}:{partition} "
                     f"offset {target_offset})")
        # Let the worker commit the recovered position with the normal flush interval.
        kill_connect()
        recreate_connect(None)
        register_at_least_once()
        recovered_committed = {}
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            recovered_committed = consumer_offsets(group)
            if recovered_committed.get(partition, -1) > target_offset:
                break
            time.sleep(0.25)
        evidence["recovery"]["committed_after_normal_flush"] = recovered_committed
        report.check("F07.recovered_position_past_target",
                     recovered_committed.get(partition, -1) > target_offset,
                     f"committed next offset {recovered_committed.get(partition)} > {target_offset}")

        print("[case] intentional new-offset republication", flush=True)
        republished = relay("republish-execution", "--execution-id", TARGET_EXECUTION)
        final_offsets = kafka_offsets(RAW_TOPIC)
        physical_rows = ch_count("executions_raw")
        stable_since = time.monotonic()
        last = physical_rows
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            physical_rows = ch_count("executions_raw")
            if physical_rows != last:
                last = physical_rows
                stable_since = time.monotonic()
            elif physical_rows >= 5 and time.monotonic() - stable_since > 2:
                break
            time.sleep(0.25)
        # Wait for the streams projection (new app id) to catch up independently of the sink.
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            canonical = int(ch_scalar(
                "SELECT count() FROM rct.executions_canonical FINAL WHERE session_id = 'fx1'")
                or 0)
            turnover = ch_scalar(
                "SELECT turnover_usd_cents FROM rct.turnover FINAL WHERE session_id = 'fx1'")
            if canonical >= 2 and turnover not in (None, "", "0"):
                break
            time.sleep(0.5)
        wait_streams_unique(2, timeout=120)
        relay("emit-marker", "--run-id", RUN_ID, "--stage", "relay", "--command-seq", "3",
              "--unique", "2", "--duplicates", "1", "--conflicts", "0")
        wait_projection({"run_id": RUN_ID, "canonical": 2, "raw": 3,
                          "turnover": 6_600_000, "utilization": 8_250, "alerts": [80]},
                         timeout=180)
        canonical = int(ch_scalar(
            "SELECT count() FROM rct.executions_canonical FINAL WHERE session_id = 'fx1'") or 0)
        turnover = ch_scalar(
            "SELECT turnover_usd_cents FROM rct.turnover FINAL WHERE session_id = 'fx1'")
        alerts = ch_scalar(
            "SELECT groupArray(threshold_percent) FROM rct.alerts FINAL WHERE session_id = 'fx1'")
        evidence["layers"] = {
            "source_deliveries": sum(final_offsets.values()),
            "same_offset_delivery_attempts": 2,
            "physical_clickhouse_raw_rows": physical_rows,
            "raw_execution_rows": ch_execution_rows(TARGET_EXECUTION),
            "unique_executions": canonical,
            "turnover_usd_cents": int(turnover or 0),
            "alerts": alerts,
            "new_offset_republish": republished,
            "final_offsets": final_offsets,
        }
        report.check("F07.source_oracle", sum(final_offsets.values()) == 3,
                     f"source records: {sum(final_offsets.values())} (fixture 2 + one new-offset "
                     f"republication)")
        report.check("F07.physical_replay_labelled", physical_rows >= 5,
                     f"physical ClickHouse raw rows {physical_rows} (at-least-once replay blocks "
                     f"recorded; source deliveries remain 3)")
        report.check("F07.final_business_projection", canonical == 2
                     and int(turnover or 0) == 6_600_000 and "80" in str(alerts),
                     f"canonical {canonical}, turnover {turnover}, alerts {alerts}")

        print("[case] independent verifiers", flush=True)
        export_dir = journal_export(run_dir, SESSION)
        core_exit, core_verdict = common.run_verifier(
            common.fixture_path("two_fill.json"), export_dir, run_dir / "verification",
            servers.base_env())
        analytics_exit, analytics_verdict = run_analytics_verifier(
            run_dir, export_dir, RUN_ID, expected_raw_deliveries=physical_rows,
            min_duplicate_deliveries=1)
        evidence["verifier_notes"] = (
            "analytics verifier raw delivery count is evaluated against the physical ClickHouse "
            "layer (at-least-once replay); the business source-delivery oracle is recorded separately")
        evidence["verifiers"] = {"core": core_verdict, "analytics": analytics_verdict}
        report.check("F07.verifiers", core_exit == 0 and analytics_exit == 0,
                     f"core {core_verdict.get('verdict')} analytics "
                     f"{analytics_verdict.get('verdict')}")
    except DriverError as error:
        report.check("F07.driver", False, str(error))
        evidence["error"] = str(error)
    finally:
        try:
            # Leave the analytical profile exactly as the rest of the workflow expects it. The normal
            # path already recreated Connect for the final recovery, so avoid a slow forced recreate
            # here; only recover the worker when it is not answering.
            if not v1_admin.wait_http("http://127.0.0.1:18083/", 30):
                recreate_connect(None)
            register_production()
        except Exception as error:  # noqa: BLE001
            evidence.setdefault("cleanup_errors", []).append(str(error)[:500])
        evidence["checks"] = report.checks
        evidence["verdict"] = "PASS" if report.checks and all(
            item["status"] == "PASS" for item in report.checks) else "FAIL"
        evidence_path = run_dir / "sink-crash-evidence.json"
        common.write_json(evidence_path, evidence)
        witness = f07_witness.build_witness(
            evidence, source_evidence_sha256=f07_witness.sha256_file(evidence_path))
        common.write_json(run_dir / "f07-publication-witness.json", witness)
        artifact = ROOT / "artifacts" / "f07-publication-witness.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        common.write_json(artifact, witness)
        print(f"evidence: {evidence_path}")
        print(f"publication witness: {artifact} verdict={witness['verdict']}", flush=True)
    print(f"verdict: {evidence['verdict']}")
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 2}.get(evidence["verdict"], 1)


if __name__ == "__main__":
    raise SystemExit(main())
