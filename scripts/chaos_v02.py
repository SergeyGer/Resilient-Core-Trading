#!/usr/bin/env python3
"""v0.2 failure matrix: F03 lost reply, F05 stale writer, F09 journal outage.

Each case uses the same durable settings as the release: two engine daemons, the fenced journal
and the gRPC gateway. Faults are injected at exact boundaries and the durable evidence is
inspected afterwards. Exit codes: 0 PASS, 1 FAIL, 2 BLOCKED.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import servers  # noqa: E402
from common import DriverError  # noqa: E402
from demo_v02 import (  # noqa: E402
    ENGINE_A_PORT, ENGINE_B_PORT, GATEWAY_PORT, LEASE_SECONDS, RTO_TARGET_MS,
    Report, marker_epoch_ms, place, seed_fixture,
)

COMMAND_COUNT_SQL = "select count(*) from journal_command where book_id='EURUSD' and session_id='{session}';"
EVENT_COUNT_SQL = "select count(*) from journal_event where book_id='EURUSD' and session_id='{session}';"
OUTBOX_COUNT_SQL = "select count(*) from journal_outbox where book_id='EURUSD' and session_id='{session}';"
SEQUENCE_SQL = "select last_sequence from journal_book where book_id='EURUSD' and session_id='{session}';"
FENCE_SQL = "select owner, epoch from journal_book where book_id='EURUSD' and session_id='{session}';"


def sql_scalar(statement: str) -> int:
    output = common.db_sql(statement)
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    for line in reversed(lines):
        if line.isdigit():
            return int(line)
    raise DriverError(f"no scalar in SQL output: {output[-300:]}")


def sql_row(statement: str) -> str:
    output = common.db_sql(statement)
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    for line in reversed(lines):
        if "|" not in line:
            continue
        if set(line) <= set("-+| "):
            continue
        first_field = line.split("|")[0].strip()
        if first_field in ("owner", "column_name"):
            continue
        return line
    raise DriverError(f"no row in SQL output: {output[-300:]}")


def daemon_post(port: int, payload: dict) -> tuple[int, dict]:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/commands",
        data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read())
        except json.JSONDecodeError:
            return error.code, {}


# ------------------------------------------------------------------ F03

def case_f03(run_dir: Path, report: Report) -> None:
    session = "f03"
    case_dir = run_dir / "F03"
    case_dir.mkdir(parents=True, exist_ok=True)
    marker_dir = case_dir / "markers"
    marker_dir.mkdir(parents=True, exist_ok=True)
    log_dir = case_dir / "logs"
    token_s = servers.make_token("S")
    token_b = servers.make_token("B")
    processes: list[servers.ServerProcess] = []
    try:
        common.hard_reset_session(session)
        seed_fixture(case_dir / "seed-fixture.json", session)
        engine_a = servers.start_engine("engine-a", ENGINE_A_PORT, log_dir, session=session,
                                        lease_seconds=LEASE_SECONDS,
                                        fault_barrier="after_commit_before_reply",
                                        fault_sequence=2, marker_dir=marker_dir)
        engine_b = servers.start_engine("engine-b", ENGINE_B_PORT, log_dir, session=session,
                                        lease_seconds=LEASE_SECONDS,
                                        fault_barrier="after_commit_before_reply",
                                        fault_sequence=2, marker_dir=marker_dir)
        processes.extend([engine_a, engine_b])
        servers.wait_port(ENGINE_A_PORT)
        servers.wait_port(ENGINE_B_PORT)
        servers.wait_any_leader([ENGINE_A_PORT, ENGINE_B_PORT])
        gateway = servers.start_gateway(GATEWAY_PORT, log_dir, session=session, retry_window_ms=6000)
        processes.append(gateway)
        servers.wait_port(GATEWAY_PORT, timeout=30)

        code, receipt, stderr = place(token_s, session, "SELL", 1000, "f03-sell",
                                      case_dir / "state-s.json", "sell", retries=5)
        report.check("F03.seller_committed", code == 0 and receipt is not None
                     and receipt.get("outcome") == "ACCEPTED",
                     f"seller receipt {receipt.get('outcome') if receipt else stderr[-200:]}")

        code, receipt, stderr = place(token_b, session, "BUY", 600, "f03-buy",
                                      case_dir / "client-state.json", "buy",
                                      retries=40, retry_delay_ms=150)
        ack_epoch_ms = int(time.time() * 1000)
        stop_epoch_ms = marker_epoch_ms(marker_dir)
        rto_ms = None if stop_epoch_ms is None else ack_epoch_ms - stop_epoch_ms
        report.check("F03.lost_reply_witnessed", stop_epoch_ms is not None,
                     f"engine stopped at the after-commit boundary ({stop_epoch_ms})")
        report.check("F03.retry_succeeded_with_original_ids",
                     code == 0 and receipt is not None
                     and receipt.get("outcome") == "DUPLICATE"
                     and receipt.get("order_id") == f"{session}/2"
                     and len(receipt.get("execution_ids") or []) == 1,
                     f"retry receipt {json.dumps(receipt) if receipt else stderr[-300:]}")
        report.check("F03.rto_under_target", rto_ms is not None and rto_ms < RTO_TARGET_MS,
                     f"RTO {rto_ms} ms (target < {RTO_TARGET_MS} ms)")

        command_count = sql_scalar(COMMAND_COUNT_SQL.format(session=session))
        event_count = sql_scalar(EVENT_COUNT_SQL.format(session=session))
        outbox_count = sql_scalar(OUTBOX_COUNT_SQL.format(session=session))
        report.check("F03.no_new_journal_effects",
                     command_count == 2 and outbox_count == event_count,
                     f"commands {command_count}, events {event_count}, outbox {outbox_count} after retry")
        export_dir = case_dir / "export"
        env = servers.base_env({"FIXTURE_ID": "f03"})
        common.run_engine(["export", "--session", session, "--out", str(export_dir)], env)
        manifest = json.loads((export_dir / "manifest.json").read_text())
        report.check("F03.single_logical_execution", manifest.get("last_sequence") == 2,
                     f"last sequence {manifest.get('last_sequence')}")

        # Restart the client process: it re-reads the persisted command ID and converges.
        code, receipt, stderr = place(token_b, session, "BUY", 600, "f03-buy",
                                      case_dir / "client-state.json", "buy",
                                      retries=3, retry_delay_ms=100)
        report.check("F03.restarted_client_converges",
                     code == 0 and receipt is not None
                     and receipt.get("outcome") == "DUPLICATE"
                     and receipt.get("order_id") == f"{session}/2",
                     f"restarted client receipt {receipt.get('outcome') if receipt else stderr[-200:]}")
        report.check("F03.idempotent_effects_after_restart",
                     sql_scalar(COMMAND_COUNT_SQL.format(session=session)) == 2,
                     "the restarted client did not add a journal command")
    finally:
        servers.stop_all(processes)


# ------------------------------------------------------------------ F05

def case_f05(run_dir: Path, report: Report) -> None:
    session = "f05"
    case_dir = run_dir / "F05"
    case_dir.mkdir(parents=True, exist_ok=True)
    log_dir = case_dir / "logs"
    token_s = servers.make_token("S")
    processes: list[servers.ServerProcess] = []
    try:
        common.hard_reset_session(session)
        seed_fixture(case_dir / "seed-fixture.json", session)
        engine_a = servers.start_engine("engine-a", ENGINE_A_PORT, log_dir, session=session,
                                        lease_seconds=LEASE_SECONDS)
        engine_b = servers.start_engine("engine-b", ENGINE_B_PORT, log_dir, session=session,
                                        lease_seconds=LEASE_SECONDS)
        processes.extend([engine_a, engine_b])
        servers.wait_port(ENGINE_A_PORT)
        servers.wait_port(ENGINE_B_PORT)
        leader_port, leader_status = servers.wait_any_leader([ENGINE_A_PORT, ENGINE_B_PORT])
        follower_port = ENGINE_B_PORT if leader_port == ENGINE_A_PORT else ENGINE_A_PORT
        leader_process = engine_a if leader_port == ENGINE_A_PORT else engine_b
        gateway = servers.start_gateway(GATEWAY_PORT, log_dir, session=session, retry_window_ms=6000)
        processes.append(gateway)
        servers.wait_port(GATEWAY_PORT, timeout=30)
        code, receipt, stderr = place(token_s, session, "SELL", 1000, "f05-first",
                                      case_dir / "state-first.json", "first", retries=5)
        report.check("F05.baseline_commit", code == 0 and receipt is not None
                     and receipt.get("outcome") == "ACCEPTED",
                     f"baseline receipt {receipt.get('outcome') if receipt else stderr[-200:]}")
        epoch_before = leader_status["epoch"]
        sequence_before = sql_scalar(SEQUENCE_SQL.format(session=session))

        leader_process.pause()
        try:
            deadline = time.monotonic() + 20
            promoted = None
            while time.monotonic() < deadline:
                status = servers.engine_status(follower_port)
                if status.get("role") == "LEADER" and status.get("ready"):
                    promoted = status
                    break
                time.sleep(0.05)
            report.check("F05.standby_promoted",
                         promoted is not None and promoted.get("epoch", 0) > epoch_before,
                         f"promoted epoch {promoted.get('epoch') if promoted else '?'} (before {epoch_before})")
        finally:
            leader_process.resume()

        # The resumed process must not commit with its stale epoch.
        time.sleep(0.5)
        stale_status, stale_body = daemon_post(leader_port, {
            "operation": "PlaceLimit", "session_id": session, "client_id": "S",
            "command_id": "f05-stale-write", "side": "SELL",
            "price_ticks": 11000, "quantity_lots": 100,
        })
        report.check("F05.stale_writer_rejected",
                     stale_status == 503 and stale_body.get("error") == "NOT_LEADER",
                     f"stale writer returned HTTP {stale_status} {stale_body.get('error')}")
        sequence_after = sql_scalar(SEQUENCE_SQL.format(session=session))
        report.check("F05.no_stale_commit", sequence_after == sequence_before,
                     f"sequence before {sequence_before} -> after {sequence_after}")
        fence = sql_row(FENCE_SQL.format(session=session))
        owner, epoch_text = fence.split("|")
        report.check("F05.epochs_auditable", int(epoch_text) > epoch_before,
                     f"fence owner {owner.strip()} epoch {epoch_text.strip()} (baseline {epoch_before})")

        # The old writer rejoins as a reader and catches up.
        deadline = time.monotonic() + 20
        rejoined = None
        while time.monotonic() < deadline:
            status = servers.engine_status(leader_port)
            if status.get("role") == "FOLLOWER":
                rejoined = status
                break
            time.sleep(0.05)
        report.check("F05.old_writer_rejoins_as_reader", rejoined is not None,
                     f"old writer role {rejoined.get('role') if rejoined else 'LEADER (stale)'}")

        # The promoted writer continues to serve new commands through the gateway.
        code, receipt, stderr = place(token_s, session, "SELL", 100, "f05-second",
                                      case_dir / "state-second.json", "second", retries=10)
        report.check("F05.new_writer_serves",
                     code == 0 and receipt is not None
                     and receipt.get("outcome") == "ACCEPTED"
                     and receipt.get("command_seq") == sequence_before + 1,
                     f"post-promotion receipt {receipt.get('outcome') if receipt else stderr[-200:]}")
        report.check("F05.old_writer_caught_up",
                     servers.engine_status(leader_port).get("last_sequence") == sequence_before + 1,
                     "the old writer replica watermark advanced to the new sequence")
    finally:
        servers.stop_all(processes)


# ------------------------------------------------------------------ F09

def case_f09(run_dir: Path, report: Report) -> None:
    session = "f09"
    case_dir = run_dir / "F09"
    case_dir.mkdir(parents=True, exist_ok=True)
    log_dir = case_dir / "logs"
    token_s = servers.make_token("S")
    token_b = servers.make_token("B")
    processes: list[servers.ServerProcess] = []
    database_stopped = False
    try:
        common.hard_reset_session(session)
        seed_fixture(case_dir / "seed-fixture.json", session)
        engine_a = servers.start_engine("engine-a", ENGINE_A_PORT, log_dir, session=session,
                                        lease_seconds=LEASE_SECONDS)
        engine_b = servers.start_engine("engine-b", ENGINE_B_PORT, log_dir, session=session,
                                        lease_seconds=LEASE_SECONDS)
        processes.extend([engine_a, engine_b])
        servers.wait_port(ENGINE_A_PORT)
        servers.wait_port(ENGINE_B_PORT)
        servers.wait_any_leader([ENGINE_A_PORT, ENGINE_B_PORT])
        gateway = servers.start_gateway(GATEWAY_PORT, log_dir, session=session, retry_window_ms=2500)
        processes.append(gateway)
        servers.wait_port(GATEWAY_PORT, timeout=30)
        code, receipt, stderr = place(token_s, session, "SELL", 1000, "f09-sell",
                                      case_dir / "state-s.json", "sell", retries=5)
        report.check("F09.baseline_commit", code == 0 and receipt is not None
                     and receipt.get("outcome") == "ACCEPTED",
                     f"baseline receipt {receipt.get('outcome') if receipt else stderr[-200:]}")
        sequence_before = sql_scalar(SEQUENCE_SQL.format(session=session))

        subprocess.run(["docker", "stop", common.JOURNAL_CONTAINER], check=True,
                       capture_output=True, text=True)
        database_stopped = True
        code, receipt, stderr = place(token_b, session, "BUY", 600, "f09-outage-buy",
                                      case_dir / "client-state.json", "outage-buy",
                                      retries=2, retry_delay_ms=300)
        report.check("F09.no_ack_during_outage", code != 0 and receipt is None,
                     f"client received no durable ACK during the outage (exit {code})")
        report.check("F09.explicit_unavailable",
                     "UNAVAILABLE" in (stderr or "").upper(),
                     f"client error surfaced as UNAVAILABLE: {stderr.strip().splitlines()[-1][:160] if stderr else 'none'}")

        subprocess.run(["docker", "start", common.JOURNAL_CONTAINER], check=True,
                       capture_output=True, text=True)
        database_stopped = False
        if not common.wait_db_ready(timeout=90):
            report.check("F09.database_recovered", False, "journal container did not become ready")
            return
        report.check("F09.database_recovered", True, "journal container restarted")
        sequence_after = sql_scalar(SEQUENCE_SQL.format(session=session))
        report.check("F09.no_durable_ack_during_outage", sequence_after == sequence_before,
                     f"sequence before {sequence_before} -> after {sequence_after}")

        deadline = time.monotonic() + 40
        engines_ready = False
        while time.monotonic() < deadline:
            try:
                statuses = {port: servers.engine_status(port)
                            for port in (ENGINE_A_PORT, ENGINE_B_PORT)}
            except OSError:
                statuses = {}
            if any(status.get("journal_available") for status in statuses.values()):
                engines_ready = True
                break
            time.sleep(0.1)
        report.check("F09.engines_recover_journal", engines_ready,
                     "engine daemons re-established journal access after the outage")

        code, receipt, stderr = place(token_b, session, "BUY", 600, "f09-outage-buy",
                                      case_dir / "client-state.json", "outage-buy",
                                      retries=40, retry_delay_ms=200)
        report.check("F09.retry_after_recovery_accepted",
                     code == 0 and receipt is not None and receipt.get("outcome") == "ACCEPTED",
                     f"post-outage retry outcome {receipt.get('outcome') if receipt else stderr[-300:]}")
        report.check("F09.exactly_one_commit",
                     sql_scalar(COMMAND_COUNT_SQL.format(session=session)) == sequence_before + 1,
                     "the recovered command is committed exactly once")
    finally:
        if database_stopped:
            subprocess.run(["docker", "start", common.JOURNAL_CONTAINER], check=False,
                           capture_output=True, text=True)
            common.wait_db_ready(timeout=90)
        servers.stop_all(processes)


def main() -> int:
    try:
        common.ensure_built(require_recovery=True)
    except DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    run_id = common.new_run_id("chaos-v02")
    run_dir = common.RUNS / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    report = Report()
    print(f"run: {run_id}")
    cases = [("F03", case_f03), ("F05", case_f05), ("F09", case_f09)]
    for name, function in cases:
        print(f"[case] {name}")
        try:
            function(run_dir, report)
        except (DriverError, RuntimeError) as error:
            report.check(f"{name}.driver", False, str(error))
    verdict = report.verdict()
    manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "verdict": verdict,
        "git_sha": common.git_sha(),
        "engine_version": common.engine_version(),
        "release_scope": "v0.2 Recovery",
        "matrix": ["F03", "F05", "F09-database"],
        "checks": report.checks,
        "reproduction": "make up-core && make chaos-recovery",
    }
    common.write_json(run_dir / "chaos-v02-manifest.json", manifest)
    latest = common.RUNS / "latest-v02-chaos"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    latest.symlink_to(run_dir.name)
    print(f"evidence: {run_dir}")
    print(f"verdict: {verdict}")
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
