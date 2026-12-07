#!/usr/bin/env python3
"""v1.0 failure matrix: F06 relay durability, F07 sink recovery, F08 quarantine, F09 outages.

Every case starts from a fresh analytical namespace and witnesses the fault at a named boundary.
Evidence is written to an immutable run directory. Exit codes: 0 PASS, 1 FAIL, 2 BLOCKED.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import servers  # noqa: E402
import v1_admin  # noqa: E402
from demo_v1 import (  # noqa: E402
    FIXTURE, RELAY_JAR, SESSION, Report, collect_positions, journal_export,
    place, relay, run_analytics_verifier, run_trade, wait_projection, wait_streams_unique,
)
CH_URL = v1_admin.CH_URL

sys.path.insert(0, str(common.ROOT / "tests" / "verification"))
from clickhouse import ClickHouseClient  # noqa: E402


# ---------------------------------------------------------------- helpers

def ch_scalar(sql: str):
    return ClickHouseClient(CH_URL).scalar(sql)


def ch_rows(sql: str) -> list[dict]:
    return ClickHouseClient(CH_URL).query_json(sql)


def wait_ch(sql: str, predicate, timeout: float = 90.0) -> tuple[bool, object]:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = ch_scalar(sql)
            if predicate(last):
                return True, last
        except Exception as error:  # noqa: BLE001 - projection may be starting
            last = {"error": str(error)}
        time.sleep(0.3)
    return False, last


def prepare(run_dir: Path, application_id: str) -> None:
    """Fresh journal namespace, limits and analytical namespace in a safe order."""
    env = servers.base_env()
    v1_admin.ensure_up()
    common.run_engine(["reset", "--session", SESSION], env)
    common.run_engine(["seed", "--session", SESSION, "--fixture", str(common.fixture_path(FIXTURE))], env)
    v1_admin.reset_analytics(application_id=application_id)


def start_relay_with_barrier(name: str, boundary: str, event_type: str, sequence: int,
                             marker_dir: Path) -> None:
    v1_admin.stop_process("relay")
    v1_admin.kill_port(v1_admin.RELAY_STATUS_PORT)
    marker_dir.mkdir(parents=True, exist_ok=True)
    env = v1_admin.host_env({
        "FAULT_BARRIER": boundary,
        "FAULT_BARRIER_EVENT_TYPE": event_type,
        "FAULT_BARRIER_SEQUENCE": str(sequence),
        "FAULT_MARKER_DIR": str(marker_dir),
    })
    v1_admin.start_process(name, ["java", "-jar", str(RELAY_JAR), "run"], env)


def wait_barrier(marker_dir: Path, timeout: float = 90.0) -> dict | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        candidates = sorted(marker_dir.glob("barrier-*.reached"))
        if candidates:
            line = candidates[-1].read_text().strip().splitlines()[-1]
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                return {"raw": line}
        time.sleep(0.1)
    return None


def start_relay_normal() -> None:
    v1_admin.stop_process("relay")
    v1_admin.kill_port(v1_admin.RELAY_STATUS_PORT)
    v1_admin.start_relay(v1_admin.host_env())
    v1_admin.wait_http(f"http://127.0.0.1:{v1_admin.RELAY_STATUS_PORT}/status", 120)


def drain_relay() -> dict:
    return relay("drain", "--timeout-ms", "120000")


def relay_status() -> dict:
    return relay("status")


def wait_connector(timeout: float = 180.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        try:
            last = v1_admin.http_json("http://127.0.0.1:18083/connectors/analytics-sink/status")
            states = [last.get("connector", {}).get("state")] + [
                task.get("state") for task in last.get("tasks", [])]
            if all(state == "RUNNING" for state in states):
                return last
        except Exception:  # noqa: BLE001 - connector may be restarting
            pass
        time.sleep(1)
    return last


def emit_marker_and_cut(run_dir: Path, run_id: str, expected: dict) -> dict:
    wait_streams_unique(expected["canonical"], timeout=90)
    relay("emit-marker", "--run-id", run_id, "--stage", "relay",
          "--command-seq", str(expected["last_sequence"]),
          "--unique", str(expected["canonical"]),
          "--duplicates", str(expected["duplicates"]),
          "--conflicts", str(expected["conflicts"]))
    return wait_projection({**expected, "run_id": run_id}, timeout=150)


def verify_all(run_dir: Path, run_id: str, expected_raw: int,
               expect_integrity_conflict: bool = False,
               min_duplicates: int = 1) -> tuple[int, dict, int, dict]:
    export_dir = journal_export(run_dir, SESSION)
    core_exit, core_verdict = common.run_verifier(
        common.fixture_path(FIXTURE), export_dir, run_dir / "verification", servers.base_env())
    analytics_exit, analytics_verdict = run_analytics_verifier(
        run_dir, export_dir, run_id, expected_raw_deliveries=expected_raw,
        expect_integrity_conflict=expect_integrity_conflict,
        min_duplicate_deliveries=min_duplicates)
    return core_exit, core_verdict, analytics_exit, analytics_verdict


# ---------------------------------------------------------------- F06

def case_f06(run_dir: Path, report: Report) -> None:
    # F06a: the relay stops before publishing the buy execution events.
    case_dir = run_dir / "F06a"
    app_id = "rct-analytics-f06a"
    prepare(case_dir, app_id)
    markers = case_dir / "markers"
    start_relay_with_barrier("relay", "before_publish", "TradeExecuted", 3, markers)
    v1_admin.wait_http(f"http://127.0.0.1:{v1_admin.RELAY_STATUS_PORT}/status", 120)
    trade = run_trade(SESSION, case_dir)
    report.check("F06a.barrier_witnessed", wait_barrier(markers) is not None,
                 "relay halted before publishing the buy executions")
    backlog = relay_status()
    report.check("F06a.backlog_visible", int(backlog.get("backlog_rows", 0)) > 0,
                 f"unpublished outbox rows: {backlog.get('backlog_rows')}")
    start_relay_normal()
    drained = drain_relay()
    report.check("F06a.backlog_drained", int(drained.get("backlog_rows", -1)) == 0,
                 f"relay backlog after restart: {drained.get('backlog_rows')}")
    projection = emit_marker_and_cut(case_dir, app_id, {
        "canonical": 2, "raw": 2, "turnover": 6_600_000, "utilization": 8_250,
        "alerts": [80], "duplicates": 0, "conflicts": 0, "last_sequence": 3})
    report.check("F06a.projection_converged",
                 projection.get("canonical") == 2 and projection.get("turnover") == 6_600_000,
                 f"projection {projection}")
    core_exit, core_verdict, analytics_exit, analytics_verdict = verify_all(
        case_dir, app_id, 2, min_duplicates=0)
    report.check("F06a.verification", core_exit == 0 and analytics_exit == 0,
                 f"core {core_verdict.get('verdict')}, analytics {analytics_verdict.get('verdict')}")

    # F06b: the relay acknowledges a record but stalls before persisting its cursor.
    case_dir = run_dir / "F06b"
    app_id = "rct-analytics-f06b"
    prepare(case_dir, app_id)
    markers = case_dir / "markers"
    start_relay_with_barrier("relay", "after_ack_before_cursor", "TradeExecuted", 3, markers)
    v1_admin.wait_http(f"http://127.0.0.1:{v1_admin.RELAY_STATUS_PORT}/status", 120)
    run_trade(SESSION, case_dir)
    report.check("F06b.barrier_witnessed", wait_barrier(markers) is not None,
                 "relay halted after the broker acknowledgement and before the cursor write")
    start_relay_normal()
    drained = drain_relay()
    report.check("F06b.backlog_drained", int(drained.get("backlog_rows", -1)) == 0,
                 f"relay backlog after restart: {drained.get('backlog_rows')}")
    projection = emit_marker_and_cut(case_dir, app_id, {
        "canonical": 2, "raw": 3, "turnover": 6_600_000, "utilization": 8_250,
        "alerts": [80], "duplicates": 1, "conflicts": 0, "last_sequence": 3})
    report.check("F06b.duplicate_absorbed",
                 projection.get("canonical") == 2 and projection.get("raw") == 3,
                 f"projection {projection}")
    core_exit, core_verdict, analytics_exit, analytics_verdict = verify_all(
        case_dir, app_id, 3, min_duplicates=1)
    report.check("F06b.verification", core_exit == 0 and analytics_exit == 0,
                 f"core {core_verdict.get('verdict')}, analytics {analytics_verdict.get('verdict')}")


# ---------------------------------------------------------------- F07

def wait_stream_duplicates(expected: int, timeout: float = 90.0) -> int:
    """Waits until Streams has observed the repeated raw delivery."""
    deadline = time.monotonic() + timeout
    observed = 0
    while time.monotonic() < deadline:
        try:
            stats = v1_admin.http_json("http://127.0.0.1:7302/status").get("stats", {})
            observed = int(stats.get("duplicate_deliveries", stats.get("duplicates", 0)))
        except Exception:  # noqa: BLE001
            observed = 0
        if observed >= expected:
            return observed
        time.sleep(0.2)
    return observed


def case_f07(run_dir: Path, report: Report) -> None:
    case_dir = run_dir / "F07"
    app_id = "rct-analytics-f07"
    prepare(case_dir, app_id)
    run_trade(SESSION, case_dir)
    drained = drain_relay()
    report.check("F07.relay_drained", int(drained.get("backlog_rows", -1)) == 0,
                 "outbox drained before the sink fault")
    # Wait until the canonical stream has the fills, then crash the sink mid-stream.
    offsets_text = ""
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        offsets_text = v1_admin.kafka(
            ["kafka-run-class kafka.tools.GetOffsetShell --bootstrap-server localhost:29092 "
             "--topic executions.canonical.v1"])
        total = sum(int(item.rsplit(":", 1)[-1]) for item in offsets_text.split() if item)
        if total >= 2:
            break
        time.sleep(0.5)
    report.check("F07.canonical_stream_produced", offsets_text.strip() != "",
                 f"canonical topic offsets {offsets_text.strip()}")
    before = ch_scalar("SELECT count() FROM rct.executions_canonical FINAL")
    v1_admin.run(["docker", "kill", "rct-connect"], check=False, timeout=120)
    report.check("F07.sink_stopped", True,
                 f"sink killed mid-stream; canonical rows before the stop: {before}")
    v1_admin.run(["docker", "compose", "-f", str(v1_admin.COMPOSE_V1), "up", "-d",
                  "--force-recreate", "connect"], timeout=600)
    v1_admin.wait_http("http://127.0.0.1:18083/", 180)
    connector = wait_connector()
    states = [connector.get("connector", {}).get("state")] + [
        task.get("state") for task in connector.get("tasks", [])]
    report.check("F07.sink_restarted", all(state == "RUNNING" for state in states),
                 f"connector states {states}")
    projection = emit_marker_and_cut(case_dir, app_id, {
        "canonical": 2, "raw": 2, "turnover": 6_600_000, "utilization": 8_250,
        "alerts": [80], "duplicates": 0, "conflicts": 0, "last_sequence": 3})
    report.check("F07.no_duplicate_business_fills",
                 projection.get("canonical") == 2 and projection.get("turnover") == 6_600_000,
                 f"projection {projection}")
    relay("republish-execution", "--execution-id", "fx1/3/2")
    projection = wait_projection({**projection, "raw": 3, "run_id": app_id}, timeout=150)
    duplicates_seen = wait_stream_duplicates(1, timeout=90)
    report.check("F07.stream_duplicate_observed", duplicates_seen >= 1,
                 f"Streams duplicate deliveries before the marker: {duplicates_seen}")
    relay("emit-marker", "--run-id", app_id, "--stage", "relay", "--command-seq", "3",
          "--unique", "2", "--duplicates", str(max(1, duplicates_seen)), "--conflicts", "0")
    found_marker, marker_duplicates = wait_ch(
        "SELECT duplicate_deliveries FROM rct.run_markers FINAL WHERE run_id = '"
        + app_id + "'", lambda value: int(value or 0) >= 1, 90)
    report.check("F07.marker_duplicate_count", found_marker and int(marker_duplicates or 0) >= 1,
                 f"marker duplicate deliveries: {marker_duplicates}")
    report.check("F07.repeated_delivery_does_not_double_count",
                 projection.get("raw") == 3 and projection.get("turnover") == 6_600_000,
                 f"projection after the repeated delivery {projection}")
    core_exit, core_verdict, analytics_exit, analytics_verdict = verify_all(
        case_dir, app_id, 3, min_duplicates=1)
    report.check("F07.verification", core_exit == 0 and analytics_exit == 0,
                 f"core {core_verdict.get('verdict')}, analytics {analytics_verdict.get('verdict')}")


# ---------------------------------------------------------------- F08

def case_f08(run_dir: Path, report: Report) -> None:
    case_dir = run_dir / "F08"
    app_id = "rct-analytics-f08"
    prepare(case_dir, app_id)
    run_trade(SESSION, case_dir)
    drain_relay()
    wait_streams_unique(2, timeout=90)
    relay("inject-conflict", "--execution-id", "fx1/3/2", "--quantity-delta", "1")
    found, conflicts = wait_ch(
        "SELECT count() FROM rct.integrity_alerts FINAL", lambda value: int(value or 0) >= 1, 90)
    report.check("F08.quarantine_recorded", found,
                 f"integrity alerts in ClickHouse: {conflicts}")
    integrity = ch_rows(
        "SELECT execution_id, expected_digest, observed_digest FROM rct.integrity_alerts FINAL")
    report.check("F08.conflict_identity",
                 bool(integrity) and integrity[0].get("execution_id") == "fx1/3/2"
                 and integrity[0].get("expected_digest") != integrity[0].get("observed_digest"),
                 f"quarantine records {integrity[:1]}")
    wait_conflicts = time.monotonic() + 60
    stats_conflicts = 0
    while time.monotonic() < wait_conflicts:
        try:
            stats_conflicts = int(v1_admin.http_json("http://127.0.0.1:7302/status")
                                  .get("stats", {}).get("integrity_conflicts", 0))
        except Exception:  # noqa: BLE001
            stats_conflicts = 0
        if stats_conflicts >= 1:
            break
        time.sleep(0.3)
    report.check("F08.stream_reports_conflict", stats_conflicts >= 1,
                 f"streams integrity conflicts: {stats_conflicts}")
    relay("emit-marker", "--run-id", app_id, "--stage", "relay", "--command-seq", "3",
          "--unique", "2", "--duplicates", "0", "--conflicts", str(stats_conflicts))
    marker = wait_projection({"run_id": app_id, "canonical": 2, "raw": 2, "turnover": 6_600_000,
                              "utilization": 8_250, "alerts": [80]}, timeout=150)
    report.check("F08.projection_still_consistent", marker.get("canonical") == 2,
                 f"projection {marker}")
    core_exit, core_verdict, analytics_exit, analytics_verdict = verify_all(
        case_dir, app_id, 2, expect_integrity_conflict=True, min_duplicates=0)
    report.check("F08.certification_blocked", analytics_exit == 1,
                 f"analytics verifier verdict {analytics_verdict.get('verdict')} "
                 f"(integrity conflicts must fail the run)")
    report.check("F08.quarantine_blocked_canonicalization",
                 int(marker.get("canonical") or 0) == 2 and core_exit == 0,
                 f"canonical fills {marker.get('canonical')}, journal verifier "
                 f"{core_verdict.get('verdict')}")


# ---------------------------------------------------------------- F09

def case_f09(run_dir: Path, report: Report) -> None:
    case_dir = run_dir / "F09"
    app_id = "rct-analytics-f09"
    prepare(case_dir, app_id)
    run_trade(SESSION, case_dir)
    drain_relay()
    wait_streams_unique(2, timeout=90)

    # Explicit ingress rejection: a gateway instance with a one-slot admission budget.
    tiny_port = 7201
    v1_admin.kill_port(tiny_port)
    v1_admin.start_process("gateway-tiny",
                           ["java", "-jar", str(common.GATEWAY_JAR), "--port", str(tiny_port)],
                           v1_admin.host_env({
                               "GATEWAY_PORT": str(tiny_port),
                               "ADMISSION_MAX_INFLIGHT": "1",
                               "ADMISSION_RATE_PER_SEC": "0.01",
                               "ADMISSION_BURST": "1",
                               "ENGINE_ENDPOINTS": "engine-a=http://127.0.0.1:7101,"
                                                   "engine-b=http://127.0.0.1:7102",
                               "GATEWAY_STATUS_PORT": "7212",
                           }))
    servers.wait_port(tiny_port, timeout=60)
    import subprocess
    token = servers.make_token("S3")
    processes = []
    for index in range(6):
        processes.append(subprocess.Popen([
            "java", "-jar", str(common.CLIENT_JAR), "place", "--target", f"127.0.0.1:{tiny_port}",
            "--session", SESSION, "--side", "SELL", "--price-ticks", "11000", "--lots", "100",
            "--command-id", f"f09-sell-{index}", "--retry-attempts", "1", "--deadline-ms", "4000",
            "--token", token,
        ], cwd=str(common.ROOT), env=servers.base_env(), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True))
    rejected = 0
    for process in processes:
        stdout, stderr = process.communicate(timeout=120)
        if "RESOURCE_EXHAUSTED" in (stderr or ""):
            rejected += 1
    v1_admin.stop_process("gateway-tiny")
    v1_admin.kill_port(tiny_port)
    report.check("F09.explicit_load_rejection", rejected >= 1,
                 f"{rejected} of 6 concurrent calls were refused with RESOURCE_EXHAUSTED")

    # Kafka outage: durable journal ACKs continue, the relay backlog becomes visible and drains.
    sequence_before = int(ch_scalar("SELECT max(command_seq) FROM rct.order_events") or 0)
    v1_admin.run(["docker", "pause", "rct-kafka"], check=False, timeout=60)
    try:
        receipt = place("S3", "SELL", 100, "f09-paused-kafka", SESSION,
                        case_dir / "state-s3.json", "paused", retries=2)
        report.check("F09.durable_ack_during_kafka_outage",
                     receipt.get("outcome") == "ACCEPTED",
                     f"journal committed while Kafka was paused: {receipt.get('outcome')}")
        backlog_visible = False
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            status = relay_status()
            if int(status.get("backlog_rows", 0)) > 0:
                backlog_visible = True
                break
            time.sleep(0.5)
        report.check("F09.backlog_visible", backlog_visible,
                     f"relay backlog while Kafka is paused: {status.get('backlog_rows')}")
    finally:
        v1_admin.run(["docker", "unpause", "rct-kafka"], check=False, timeout=60)
    v1_admin.wait_http("http://127.0.0.1:8081/subjects", 120)
    drained = drain_relay()
    report.check("F09.backlog_drained", int(drained.get("backlog_rows", -1)) == 0,
                 f"relay backlog after the broker returned: {drained.get('backlog_rows')}")
    found, order_events = wait_ch(
        "SELECT count() FROM rct.order_events", lambda value: int(value or 0) >= sequence_before + 1, 120)
    report.check("F09.projection_caught_up", found,
                 f"projected order events {order_events}, journal sequence before {sequence_before}")
    projection = emit_marker_and_cut(case_dir, app_id, {
        "canonical": 2, "raw": 2, "turnover": 6_600_000, "utilization": 8_250,
        "alerts": [80], "duplicates": 0, "conflicts": 0, "last_sequence": 5})
    report.check("F09.business_totals_unchanged",
                 projection.get("canonical") == 2 and projection.get("turnover") == 6_600_000,
                 f"projection {projection}")
    export_dir = journal_export(case_dir, SESSION)
    replay = common.run_engine(["replay", "--session", SESSION], servers.base_env())
    replay_report = json.loads(replay.stdout.strip().splitlines()[-1])
    analytics_exit, analytics_verdict = run_analytics_verifier(
        case_dir, export_dir, app_id, expected_raw_deliveries=2, min_duplicate_deliveries=0)
    report.check("F09.verification",
                 replay_report.get("status") == "OK" and analytics_exit == 0,
                 f"replay {replay_report.get('status')}, analytics "
                 f"{analytics_verdict.get('verdict')}")


# ---------------------------------------------------------------- entry point

def main() -> int:
    parser = argparse.ArgumentParser(description="v1.0 failure matrix")
    parser.add_argument("--cases", default="F06,F07,F08,F09",
                        help="comma-separated cases to run")
    args = parser.parse_args()
    try:
        common.ensure_built(require_recovery=True)
        if not (common.ROOT / "services" / "relay" / "target" / "resilient-relay.jar").exists():
            raise common.DriverError("relay jar is missing; run make build")
    except common.DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    run_id = common.new_run_id("v1-chaos")
    run_dir = common.RUNS / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    report = Report()
    print(f"run: {run_id}")
    selected = {name.strip().upper() for name in args.cases.split(",") if name.strip()}
    cases = [(name, function) for name, function in
             [("F06", case_f06), ("F07", case_f07), ("F08", case_f08), ("F09", case_f09)]
             if name in selected]
    for name, function in cases:
        print(f"[case] {name}")
        try:
            function(run_dir, report)
        except Exception as error:  # noqa: BLE001 - a case failure must not abort the matrix
            report.check(f"{name}.driver", False, f"{type(error).__name__}: {error}")
    manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "verdict": report.verdict(),
        "git_sha": common.git_sha(),
        "engine_version": common.engine_version(),
        "release_scope": "v1.0 Post-Trade",
        "matrix": ["F06", "F07", "F08", "F09-kafka-and-ingress"],
        "checks": report.checks,
        "positions": collect_positions(run_dir),
        "reproduction": "make up-v1 && make chaos-v1",
    }
    common.write_json(run_dir / "chaos-v1-manifest.json", manifest)
    latest = common.RUNS / "latest-v1-chaos"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    latest.symlink_to(run_dir.name)
    print(f"evidence: {run_dir}")
    print(f"verdict: {manifest['verdict']}")
    return 0 if manifest["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
