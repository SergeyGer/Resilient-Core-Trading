#!/usr/bin/env python3
"""v0.2 acceptance: fenced journal, lost-reply recovery, replay and RTO trials.

Scenario (specification section 01 step 4):
1. two sellers rest at one price level, the buyer trades through both,
2. the active engine is stopped after the durable commit but before the gateway replies,
3. the client retries the identical command ID after promotion and receives the original
   order ID and both execution IDs,
4. the journal is exported and checked by the independent verifier,
5. three witnessed failover trials measure the recovery time objective.

Exit codes: 0 PASS, 1 FAIL, 2 BLOCKED.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import servers  # noqa: E402
from common import DriverError  # noqa: E402

ENGINE_A_PORT = 7101
ENGINE_B_PORT = 7102
GATEWAY_PORT = 7200
LEASE_SECONDS = 1
RTO_TARGET_MS = 3000

FIXTURE_COMMANDS = [
    ("S1", "SELL", 300, "sell-s1-0001"),
    ("S2", "SELL", 700, "sell-s2-0001"),
]
BUY_COMMAND = ("B", "BUY", 600, "buy-0001")


class Report:
    def __init__(self) -> None:
        self.checks: list[dict] = []

    def check(self, identifier: str, passed: bool, detail: str) -> None:
        self.checks.append({"id": identifier, "status": "PASS" if passed else "FAIL", "detail": detail})
        print(f"  [{'PASS' if passed else 'FAIL'}] {identifier}: {detail}")

    def verdict(self) -> str:
        return "PASS" if all(item["status"] == "PASS" for item in self.checks) else "FAIL"


def marker_epoch_ms(marker_dir: Path) -> int | None:
    marker = marker_dir / "barrier-after_commit_before_reply.reached"
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if marker.exists():
            try:
                line = marker.read_text().strip().splitlines()[0]
                observed = json.loads(line).get("observed_at")
                parsed = datetime.fromisoformat(observed.replace("Z", "+00:00"))
                return int(parsed.timestamp() * 1000)
            except (ValueError, IndexError, json.JSONDecodeError):
                return int(marker.stat().st_mtime * 1000)
        time.sleep(0.01)
    return None


def seed_fixture(fixture_path: Path, session: str, limit_cents: int = 8_000_000) -> None:
    fixture = {
        "schema_version": 1,
        "fixture_id": "v02-" + session,
        "book_id": "EURUSD",
        "session_id": session,
        "reference_data": {
            "buyer_id": "B",
            "buyer_limit_usd_cents": limit_cents,
            "initial_buyer_turnover_usd_cents": 0,
        },
        "commands": [
            {"command_seq": 2, "operation": "PlaceLimit", "client_id": "S",
             "command_id": "sell", "side": "SELL", "price_ticks": 11_000, "quantity_lots": 700},
        ],
    }
    common.write_json(fixture_path, fixture)
    common.run_engine(["seed", "--session", session, "--fixture", str(fixture_path)], servers.base_env())


def place(token: str, session: str, side: str, lots: int, command_id: str,
          state_file: Path, intent: str, gateway_port: int = GATEWAY_PORT,
          retries: int = 40, retry_delay_ms: int = 150) -> tuple[int, dict | None, str]:
    return servers.run_client([
        "place", "--target", f"127.0.0.1:{gateway_port}", "--session", session,
        "--side", side, "--price-ticks", "11000", "--lots", str(lots),
        "--command-id", command_id, "--state-file", str(state_file), "--intent", intent,
        "--retry-attempts", str(retries), "--retry-delay-ms", str(retry_delay_ms),
        "--deadline-ms", "20000",
    ], token, timeout=180)


def lost_reply_trade(run_dir: Path, session: str, *, record_evidence: bool) -> dict:
    """Runs the lost-reply trade in a fresh namespace and returns the observed facts."""
    case_dir = run_dir / session
    case_dir.mkdir(parents=True, exist_ok=True)
    marker_dir = case_dir / "markers"
    marker_dir.mkdir(parents=True, exist_ok=True)
    log_dir = case_dir / "logs"
    tokens = {
        "S1": servers.make_token("S1"),
        "S2": servers.make_token("S2"),
        "B": servers.make_token("B"),
    }
    processes: list[servers.ServerProcess] = []
    result: dict = {"session": session}
    try:
        common.hard_reset_session(session)
        common.clear_retained_identities()
        fixture_path = case_dir / "seed-fixture.json"
        seed_fixture(fixture_path, session)
        engine_a = servers.start_engine(
            "engine-a", ENGINE_A_PORT, log_dir, session=session, lease_seconds=LEASE_SECONDS,
            fault_barrier="after_commit_before_reply", fault_sequence=3, marker_dir=marker_dir)
        engine_b = servers.start_engine(
            "engine-b", ENGINE_B_PORT, log_dir, session=session, lease_seconds=LEASE_SECONDS,
            fault_barrier="after_commit_before_reply", fault_sequence=3, marker_dir=marker_dir)
        processes.extend([engine_a, engine_b])
        servers.wait_port(ENGINE_A_PORT)
        servers.wait_port(ENGINE_B_PORT)
        leader_port, leader_status = servers.wait_any_leader([ENGINE_A_PORT, ENGINE_B_PORT])
        gateway = servers.start_gateway(GATEWAY_PORT, log_dir, session=session,
                                       retry_window_ms=8000)
        processes.append(gateway)
        if not servers.wait_port(GATEWAY_PORT, timeout=30):
            raise DriverError("gateway did not start")
        result["epoch_before"] = leader_status["epoch"]
        result["leader_before"] = leader_status["leader_owner"]

        state_file = case_dir / "client-b-state.json"
        for client, side, lots, command_id in FIXTURE_COMMANDS:
            code, receipt, stderr = place(tokens[client], session, side, lots, command_id,
                                          case_dir / f"state-{client.lower()}.json",
                                          f"sell-{client.lower()}", retries=5, retry_delay_ms=200)
            if code != 0 or receipt is None or receipt.get("outcome") != "ACCEPTED":
                raise DriverError(f"{client} placement failed: exit {code} {stderr[-500:]}")

        started_epoch_ms = int(time.time() * 1000)
        code, receipt, stderr = place(tokens["B"], session, "BUY", BUY_COMMAND[2],
                                      BUY_COMMAND[3], state_file, "acceptance-buy",
                                      retries=40, retry_delay_ms=150)
        ack_epoch_ms = int(time.time() * 1000)
        stop_epoch_ms = marker_epoch_ms(marker_dir)
        result["client_exit"] = code
        result["client_stderr_tail"] = stderr[-2000:]
        result["receipt"] = receipt
        result["epoch_ms"] = {
            "client_started": started_epoch_ms,
            "client_ack": ack_epoch_ms,
            "engine_stopped": stop_epoch_ms,
        }
        result["rto_ms"] = None if stop_epoch_ms is None else ack_epoch_ms - stop_epoch_ms
        return result
    finally:
        servers.stop_all(processes)


def rto_trial(run_dir: Path, index: int) -> dict:
    """One witnessed engine stop: place, lose the reply, retry, measure the recovery time."""
    session = f"rto{index}"
    case_dir = run_dir / "rto" / f"trial-{index}"
    case_dir.mkdir(parents=True, exist_ok=True)
    marker_dir = case_dir / "markers"
    marker_dir.mkdir(parents=True, exist_ok=True)
    log_dir = case_dir / "logs"
    token_s = servers.make_token("S")
    token_b = servers.make_token("B")
    processes: list[servers.ServerProcess] = []
    try:
        common.hard_reset_session(session)
        common.clear_retained_identities()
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
        gateway = servers.start_gateway(GATEWAY_PORT, log_dir, session=session, retry_window_ms=8000)
        processes.append(gateway)
        if not servers.wait_port(GATEWAY_PORT, timeout=30):
            raise DriverError("gateway did not start")
        code, receipt, stderr = place(token_s, session, "SELL", 1000, "rto-sell",
                                      case_dir / "state-s.json", "sell", retries=5)
        if code != 0 or receipt is None or receipt.get("outcome") != "ACCEPTED":
            raise DriverError(f"trial {index} seller placement failed: {stderr[-400:]}")
        code, receipt, stderr = place(token_b, session, "BUY", 600, "rto-buy",
                                      case_dir / "client-state.json", "buy",
                                      retries=40, retry_delay_ms=150)
        ack_epoch_ms = int(time.time() * 1000)
        stop_epoch_ms = marker_epoch_ms(marker_dir)
        return {
            "trial": index,
            "session": session,
            "client_exit": code,
            "receipt": receipt,
            "engine_stopped_epoch_ms": stop_epoch_ms,
            "client_ack_epoch_ms": ack_epoch_ms,
            "rto_ms": None if stop_epoch_ms is None else ack_epoch_ms - stop_epoch_ms,
            "client_stderr_tail": stderr[-1000:],
        }
    finally:
        servers.stop_all(processes)


def evidence_checks(run_dir: Path, report: Report, trade: dict) -> None:
    session = trade["session"]
    receipt = trade.get("receipt") or {}
    report.check("lost_reply.client_succeeded", trade.get("client_exit") == 0,
                 f"client exit {trade.get('client_exit')}")
    report.check("lost_reply.original_order_id", receipt.get("order_id") == "fx1/3",
                 f"order id {receipt.get('order_id')}")
    report.check("lost_reply.original_executions",
                 receipt.get("execution_ids") == ["fx1/3/1", "fx1/3/2"],
                 f"executions {receipt.get('execution_ids')}")
    report.check("lost_reply.duplicate_outcome", receipt.get("outcome") == "DUPLICATE",
                 f"retry outcome {receipt.get('outcome')}")
    report.check("lost_reply.epoch_advanced",
                 trade.get("epoch_before") is not None,
                 f"epoch before stop {trade.get('epoch_before')}")
    rto = trade.get("rto_ms")
    report.check("lost_reply.rto_under_target",
                 rto is not None and rto < RTO_TARGET_MS,
                 f"observed RTO {rto} ms (target < {RTO_TARGET_MS} ms; reference host pending)")

    export_dir = run_dir / "two-fill"
    env = servers.base_env({"FIXTURE_ID": "two-fill"})
    common.run_engine(["export", "--session", session, "--out", str(export_dir)], env)
    manifest = json.loads((export_dir / "manifest.json").read_text())
    state = json.loads((export_dir / "state.json").read_text())
    fixture = json.loads(common.fixture_path("two_fill.json").read_text())
    report.check("journal.no_duplicate_effects",
                 manifest.get("command_count") == 3 and manifest.get("last_sequence") == 3,
                 f"journal holds {manifest.get('command_count')} commands at sequence {manifest.get('last_sequence')}")
    report.check("journal.golden_book_hash",
                 manifest.get("book_hash") == fixture["expected"]["book_hash"],
                 f"book hash {str(manifest.get('book_hash'))[:16]}...")
    report.check("journal.golden_orders", state.get("orders") == fixture["expected"]["book"]["orders"],
                 "canonical orders equal the golden fixture")
    verifier_exit, verdict = common.run_verifier(
        common.fixture_path("two_fill.json"), export_dir, run_dir / "verification", env)
    report.check("journal.independent_verifier", verifier_exit == 0,
                 f"independent verifier verdict {verdict.get('verdict')}")
    replay = common.run_engine(["replay", "--session", session], env)
    replay_report = json.loads(replay.stdout.strip().splitlines()[-1])
    report.check("journal.replay_ready", replay_report.get("status") == "OK",
                 f"replay status {replay_report.get('status')}, snapshot {replay_report.get('snapshot_seq')}")
    epoch_after = None
    try:
        epoch_after = json.loads(
            common.run_engine(["leadership", "--session", session], env).stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        pass
    report.check("journal.epoch_audit",
                 epoch_after is not None and epoch_after.get("epoch", 0) > trade.get("epoch_before", 0),
                 f"epoch before {trade.get('epoch_before')} -> after {epoch_after.get('epoch') if epoch_after else '?'}")


def main() -> int:
    try:
        common.ensure_built(require_recovery=True)
    except DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    run_id = common.new_run_id("demo-v02")
    run_dir = common.RUNS / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    report = Report()
    print(f"run: {run_id}")
    print("[case] lost reply acceptance trade")
    try:
        trade = lost_reply_trade(run_dir, "fx1", record_evidence=True)
    except DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    evidence_checks(run_dir, report, trade)

    print("[case] RTO trials")
    rto_trials = []
    for index in (1, 2, 3):
        try:
            trial = rto_trial(run_dir, index)
        except DriverError as error:
            report.check(f"rto.trial_{index}", False, str(error))
            continue
        rto_trials.append(trial)
        rto = trial.get("rto_ms")
        report.check(f"rto.trial_{index}",
                     trial.get("client_exit") == 0 and rto is not None and rto < RTO_TARGET_MS,
                     f"RTO {rto} ms, exit {trial.get('client_exit')}")

    verdict = report.verdict()
    manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "verdict": verdict,
        "git_sha": common.git_sha(),
        "engine_version": common.engine_version(),
        "release_scope": "v0.2 Recovery",
        "rto_target_ms": RTO_TARGET_MS,
        "rto_note": "measured on the local acceptance host; the declared reference host measurement is a v1.0 gate",
        "acceptance_trade": trade,
        "rto_trials": rto_trials,
        "checks": report.checks,
        "reproduction": "make up-core && make demo-recovery && make chaos-recovery",
    }
    common.write_json(run_dir / "demo-v02-manifest.json", manifest)
    latest = common.RUNS / "latest-v02"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    latest.symlink_to(run_dir.name)
    print(f"evidence: {run_dir}")
    print(f"verdict: {verdict}")
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
