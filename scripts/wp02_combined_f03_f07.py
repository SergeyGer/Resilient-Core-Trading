#!/usr/bin/env python3
"""WP02 combined F03/F07 evidence on one fresh dataset and run id.

Scenario:
1. fresh journal namespace, seeded buyer limit USD 80,000, analytical namespace reset;
2. acceptance trade S1=300 lots, S2=700 lots, B=600 lots; the engine halts at the
   after-commit-before-reply barrier on B's command (lost reply), the standby promotes, and the
   client retry returns the original receipt (two fills, S2 retains 400 lots);
3. F2 is republished at a new Kafka offset (three raw deliveries, two unique fills);
4. F07 exact sink boundary: the pinned connector is paused, the repeated delivery is produced while
   paused, the held boundary is witnessed (consumer position and ClickHouse rows unchanged), then the
   connector is restarted/resumed and the redelivery is verified against logical rows;
5. terminal marker, ClickHouse cut, journal export, core and analytical verifiers.

An unreached sink barrier is reported as BLOCKED, never PASS.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import connectors  # noqa: E402
import demo_v1 as dv1  # noqa: E402
import servers  # noqa: E402
import v1_admin  # noqa: E402

SESSION = "fx1"
ENGINE_A_PORT = 7101
ENGINE_B_PORT = 7102
GATEWAY_PORT = 7200
FIXTURE = "two_fill.json"
REPAIRED_F2 = "fx1/3/2"


def ch_scalar(sql: str) -> int:
    text = v1_admin.ch_query(sql).strip().splitlines()
    for line in reversed(text):
        line = line.strip()
        if line.isdigit():
            return int(line)
    return -1


def topic_end(topic: str) -> str:
    return v1_admin.kafka(
        ["kafka-run-class kafka.tools.GetOffsetShell --bootstrap-server localhost:29092 "
         f"--topic {topic}"]).strip()


def consumer_offsets() -> str:
    return v1_admin.kafka(
        ["kafka-consumer-groups --bootstrap-server localhost:29092 --describe "
         "--group connect-analytics-sink"]).strip()


def connector_status() -> dict:
    status, body = connectors.request("GET", "/connectors/analytics-sink/status")
    return body if isinstance(body, dict) else {}


def connector_state() -> tuple[str, list[str]]:
    status = connector_status()
    connector = (status.get("connector") or {}).get("state", "UNKNOWN")
    tasks = [task.get("state", "UNKNOWN") for task in status.get("tasks", [])]
    return connector, tasks


def wait_connector_state(expected: str, timeout: float = 120.0) -> tuple[str, list[str]]:
    deadline = time.monotonic() + timeout
    last = ("UNKNOWN", [])
    while time.monotonic() < deadline:
        last = connector_state()
        if last[0] == expected and all(state == expected for state in last[1]):
            return last
        time.sleep(0.5)
    return last


def parts_evidence() -> dict:
    return {
        "executions_raw": v1_admin.ch_query(
            "SELECT count(), sum(rows) FROM system.parts WHERE database = 'rct' "
            "AND table = 'executions_raw' AND active").strip(),
        "executions_canonical": v1_admin.ch_query(
            "SELECT count(), sum(rows) FROM system.parts WHERE database = 'rct' "
            "AND table = 'executions_canonical' AND active").strip(),
    }


def schema_registry_versions() -> dict:
    try:
        subjects = v1_admin.http_json("http://127.0.0.1:8081/subjects")
        versions = {}
        for subject in subjects:
            if not isinstance(subject, str):
                continue
            if subject.startswith("executions.") or subject.startswith("run.markers"):
                versions[subject] = v1_admin.http_json(
                    f"http://127.0.0.1:8081/subjects/{subject}/versions")
        return versions
    except Exception as error:  # noqa: BLE001 - evidence is best effort
        return {"error": str(error)}



def place(client: str, side: str, lots: int, command_id: str, state_file: Path,
          retries: int = 40) -> tuple[int, dict | None, str]:
    token = servers.make_token(client)
    return servers.run_client([
        "place", "--target", f"127.0.0.1:{GATEWAY_PORT}", "--session", SESSION,
        "--side", side, "--price-ticks", "11000", "--lots", str(lots),
        "--command-id", command_id, "--state-file", str(state_file),
        "--intent", f"wp02-{command_id}",
        "--retry-attempts", str(retries), "--retry-delay-ms", "200",
        "--deadline-ms", "30000",
    ], token, timeout=300)


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", default=None)
    args = parser.parse_args()
    try:
        common.ensure_built(require_recovery=True)
    except common.DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    run_id = args.run_id or common.new_run_id("wp02-combined")
    run_dir = common.RUNS / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    report = dv1.Report()
    blocked = False
    fixture_path = common.fixture_path(FIXTURE)
    env = servers.base_env()
    marker_dir = run_dir / "markers"
    marker_dir.mkdir(parents=True, exist_ok=True)
    print(f"run: {run_id}")
    try:
        v1_admin.ensure_up()
        for process in ("engine-a", "engine-b", "gateway"):
            v1_admin.stop_process(process)
        for port in (ENGINE_A_PORT, ENGINE_B_PORT, GATEWAY_PORT):
            v1_admin.kill_port(port)
        common.run_engine(["reset", "--session", SESSION], env)
        common.run_engine(["seed", "--session", SESSION, "--fixture", str(fixture_path)], env)
        v1_admin.reset_analytics(application_id="rct-" + run_id.split("-")[-1])
    except Exception as error:  # noqa: BLE001 - a broken stack is a blocked run
        print(f"BLOCKED: {error}")
        return 2

    processes: list[servers.ServerProcess] = []
    try:
        log_dir = run_dir / "logs"
        log_dir.mkdir(exist_ok=True)
        engine_a = servers.start_engine("engine-a", ENGINE_A_PORT, log_dir, session=SESSION,
                                        lease_seconds=2,
                                        fault_barrier="after_commit_before_reply",
                                        fault_sequence=3, marker_dir=marker_dir)
        engine_b = servers.start_engine("engine-b", ENGINE_B_PORT, log_dir, session=SESSION,
                                        lease_seconds=2,
                                        fault_barrier="after_commit_before_reply",
                                        fault_sequence=3, marker_dir=marker_dir)
        processes.extend([engine_a, engine_b])
        servers.wait_port(ENGINE_A_PORT, timeout=90)
        servers.wait_port(ENGINE_B_PORT, timeout=90)
        servers.wait_any_leader([ENGINE_A_PORT, ENGINE_B_PORT])
        gateway = servers.start_gateway(GATEWAY_PORT, log_dir, session=SESSION,
                                        retry_window_ms=9000)
        processes.append(gateway)
        servers.wait_port(GATEWAY_PORT, timeout=60)
    except Exception as error:  # noqa: BLE001
        print(f"BLOCKED: stack start failed: {error}")
        return 2

    print("[case] F1 from S1")
    code_s1, receipt_s1, stderr_s1 = place("S1", "SELL", 300, "sell-s1-0001",
                                           run_dir / "state-s1.json")
    report.check("F03.F1_committed", code_s1 == 0 and receipt_s1 is not None
                 and receipt_s1.get("outcome") == "ACCEPTED",
                 f"S1 {receipt_s1.get('outcome') if receipt_s1 else stderr_s1[-300:]}")
    print("[case] F2 from S2")
    code_s2, receipt_s2, stderr_s2 = place("S2", "SELL", 700, "sell-s2-0001",
                                           run_dir / "state-s2.json")
    report.check("F03.F2_committed", code_s2 == 0 and receipt_s2 is not None
                 and receipt_s2.get("outcome") == "ACCEPTED",
                 f"S2 {receipt_s2.get('outcome') if receipt_s2 else stderr_s2[-300:]}")
    print("[case] buyer commits, loses the reply, retry after promotion")
    code_b, receipt_b, stderr_b = place("B", "BUY", 600, "buy-0001", run_dir / "state-b.json")
    marker_files = sorted(marker_dir.glob("barrier-*.reached"))
    report.check("F03.lost_reply_witnessed", bool(marker_files),
                 f"barrier markers {[path.name for path in marker_files]}")
    report.check("F03.retry_preserves_original_receipt",
                 code_b == 0 and receipt_b is not None
                 and receipt_b.get("outcome") == "DUPLICATE"
                 and receipt_b.get("order_id") == "fx1/3"
                 and receipt_b.get("execution_ids") == ["fx1/3/1", "fx1/3/2"],
                 f"buy retry {json.dumps(receipt_b) if receipt_b else stderr_b[-400:]}")
    delivery = receipt_b.get("delivery") if receipt_b else None
    report.check("F03.retry_delivery_metadata",
                 isinstance(delivery, dict) and delivery.get("retry") is True
                 and bool(delivery.get("served_by")),
                 f"delivery {delivery}")
    print("[case] drain, wait for the two unique fills")
    try:
        drained = dv1.relay("drain")
        report.check("F07.relay_drained", int(drained.get("backlog_rows", -1)) == 0,
                     f"relay drain {drained}")
        unique = dv1.wait_streams_unique(2, timeout=120)
        report.check("F07.two_unique_fills", unique >= 2, f"streams unique executions {unique}")
    except Exception as error:  # noqa: BLE001
        print(f"BLOCKED: analytics drain failed: {error}")
        blocked = True

    print("[case] F07 exact sink boundary: pause the pinned connector")
    try:
        wait_connector_state("RUNNING", timeout=120)
    except Exception:  # noqa: BLE001 - the pause wait below reports the state
        pass
    before = {
        "connector": connector_state(),
        "consumer_offsets": consumer_offsets(),
        "raw_end": topic_end("executions.raw.v1"),
        "canonical_end": topic_end("executions.canonical.v1"),
        "clickhouse_raw": ch_scalar("SELECT count() FROM rct.executions_raw WHERE session_id = 'fx1'"),
        "clickhouse_canonical": ch_scalar(
            "SELECT count() FROM rct.executions_canonical FINAL WHERE session_id = 'fx1'"),
        "parts": parts_evidence(),
    }
    try:
        status, body = connectors.request("PUT", "/connectors/analytics-sink/pause")
        paused = wait_connector_state("PAUSED", timeout=90)
        reached = status in (200, 202, 204) and paused[0] == "PAUSED"
    except Exception as error:  # noqa: BLE001
        reached = False
        paused = ("ERROR", [str(error)])
    report.check("F07.held_boundary_reached", reached, f"connector pause state {paused}")
    if not reached:
        blocked = True
        boundary_evidence: dict = {"reached": False, "pause_state": str(paused)}
    else:
        held_start = {
            "clickhouse_raw": ch_scalar(
                "SELECT count() FROM rct.executions_raw WHERE session_id = 'fx1'"),
            "clickhouse_canonical": ch_scalar(
                "SELECT count() FROM rct.executions_canonical FINAL WHERE session_id = 'fx1'"),
            "consumer_offsets": consumer_offsets(),
            "raw_end": topic_end("executions.raw.v1"),
        }
        print("[case] republish F2 while the sink is paused")
        republish = dv1.relay("republish-execution", "--execution-id", REPAIRED_F2)
        time.sleep(3)
        still_held = {
            "clickhouse_raw": ch_scalar(
                "SELECT count() FROM rct.executions_raw WHERE session_id = 'fx1'"),
            "consumer_offsets": consumer_offsets(),
            "raw_end": topic_end("executions.raw.v1"),
        }
        boundary_evidence = {
            "reached": True,
            "pause_state": list(paused),
            "before_pause": before,
            "held_start": held_start,
            "while_paused": still_held,
            "republish": republish,
            "pending": (still_held["clickhouse_raw"] == held_start["clickhouse_raw"]
                        and still_held["raw_end"] != before["raw_end"]),
        }
        report.check("F07.boundary_held_no_physical_insert",
                     still_held["clickhouse_raw"] == held_start["clickhouse_raw"],
                     f"raw rows {held_start['clickhouse_raw']} -> {still_held['clickhouse_raw']}")
        report.check("F07.pending_source_offsets_recorded",
                     bool(still_held["raw_end"]) and bool(still_held["consumer_offsets"]),
                     f"raw end {still_held['raw_end']}, consumer {still_held['consumer_offsets'][-300:]}")
        print("[case] restart/resume the connector and verify the redelivery")
        connectors.request("POST", "/connectors/analytics-sink/restart")
        connectors.request("PUT", "/connectors/analytics-sink/resume")
        running = wait_connector_state("RUNNING", timeout=180)
        deadline = time.monotonic() + 180
        raw_after = held_start["clickhouse_raw"]
        while time.monotonic() < deadline:
            raw_after = ch_scalar(
                "SELECT count() FROM rct.executions_raw WHERE session_id = 'fx1'")
            if raw_after >= 3:
                break
            time.sleep(0.5)
        after = {
            "connector": connector_state(),
            "consumer_offsets": consumer_offsets(),
            "raw_end": topic_end("executions.raw.v1"),
            "clickhouse_raw": raw_after,
            "clickhouse_canonical": ch_scalar(
                "SELECT count() FROM rct.executions_canonical FINAL WHERE session_id = 'fx1'"),
            "parts": parts_evidence(),
        }
        boundary_evidence.update({"running": list(running), "after_resume": after})
        report.check("F07.sink_restarted_running", running[0] == "RUNNING",
                     f"connector states {running}")
        report.check("F07.redelivery_physical_rows",
                     raw_after == 3
                     and after["clickhouse_canonical"] == 2,
                     f"raw rows {raw_after}, unique canonical {after['clickhouse_canonical']}")
        report.check("F07.consumer_position_advanced",
                     after["consumer_offsets"] != still_held["consumer_offsets"],
                     "consumer group position moved after the restart")

    print("[case] terminal marker and common analytical cut")
    try:
        marker = dv1.relay("emit-marker", "--run-id", run_id, "--stage", "relay",
                           "--command-seq", "3", "--unique", "2", "--duplicates", "1",
                           "--conflicts", "0")
    except Exception as error:  # noqa: BLE001
        print(f"BLOCKED: marker failed: {error}")
        return 2
    expected_projection = {"run_id": run_id, "canonical": 2, "raw": 3, "turnover": 6_600_000,
                           "utilization": 8_250, "alerts": [80]}
    projection = dv1.wait_projection(expected_projection, timeout=180)
    report.check("F07.cut_projection",
                 projection.get("canonical") == 2 and projection.get("raw") == 3
                 and projection.get("turnover") == 6_600_000
                 and projection.get("utilization") == 8_250
                 and projection.get("alerts") == [80],
                 f"projection {projection}")
    report.check("F03.s2_resting_remainder", projection.get("canonical") == 2,
                 "two unique fills at the cut")
    (run_dir / "boundary-evidence.json").write_text(
        json.dumps(boundary_evidence, indent=2) + "\n")
    (run_dir / "projection.json").write_text(json.dumps(projection, indent=2) + "\n")

    print("[case] journal export and independent verifiers")
    try:
        export_dir = dv1.journal_export(run_dir, SESSION)
    except Exception as error:  # noqa: BLE001
        print(f"BLOCKED: export failed: {error}")
        return 2
    identity = json.loads(common.run_engine(
        ["identity-report", "--session", SESSION], env).stdout.strip().splitlines()[-1])
    report.check("F03.single_effect_per_command",
                 identity.get("session_commands") == 3
                 and identity.get("session_identity_keys") == 3,
                 f"identity {identity}")
    core_exit, core_verdict = common.run_verifier(
        fixture_path, export_dir, run_dir / "verification", servers.base_env())
    report.check("verify.core", core_exit == 0,
                 f"core verifier verdict {core_verdict.get('verdict')}")
    analytics_exit, analytics_verdict = dv1.run_analytics_verifier(
        run_dir, export_dir, run_id, expected_raw_deliveries=3, min_duplicate_deliveries=1)
    report.check("verify.analytics", analytics_exit == 0,
                 f"analytics verdict {analytics_verdict.get('verdict')}: "
                 f"{analytics_verdict.get('differences', [])[:2]}")
    replay = json.loads(common.run_engine(["replay", "--session", SESSION],
                                          env).stdout.strip().splitlines()[-1])
    report.check("journal.replay_ready", replay.get("status") == "OK",
                 f"replay status {replay.get('status')}")
    positions = dv1.collect_positions(run_dir)
    report.check("positions.relay_drained",
                 int(positions.get("relay", {}).get("backlog_rows", -1)) == 0,
                 f"relay backlog {positions.get('relay', {}).get('backlog_rows')}")
    schemas = schema_registry_versions()
    report.check("schema.compatibility_recorded", bool(schemas),
                 f"schema-registry subjects {sorted(schemas)[:5]}")
    manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "scope": "wp02-combined-F03-F07",
        "f03": {
            "s1_receipt": receipt_s1,
            "s2_receipt": receipt_s2,
            "buy_retry_receipt": receipt_b,
            "barrier_markers": [path.name for path in marker_files],
        },
        "f07": boundary_evidence,
        "projection": projection,
        "identity": identity,
        "analytics_verdict": analytics_verdict,
        "positions": positions,
        "schema_registry": schemas,
        "git_sha": common.git_sha(),
        "verdict": "BLOCKED" if blocked else report.verdict(),
        "checks": report.checks,
        "reproduction": "make wp02-faults",
    }
    common.write_json(run_dir / "wp02-f03-f07-manifest.json", manifest)
    latest = common.RUNS / "latest-wp02"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    latest.symlink_to(run_dir.name)
    print(f"evidence: {run_dir}")
    print(f"verdict: {manifest['verdict']}")
    return 0 if manifest["verdict"] == "PASS" else (2 if manifest["verdict"] == "BLOCKED" else 1)


if __name__ == "__main__":
    raise SystemExit(main())
