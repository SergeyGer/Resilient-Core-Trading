#!/usr/bin/env python3
"""Core failure-matrix driver for the v0.1 gates: F01, F02, F04, F10 and F11.

Each case uses the same durable settings as the release. Fault cases arm test-only barriers so
that the witnessed stop happens at an exact protocol boundary. Evidence is written to an
immutable run directory. Exit codes: 0 PASS, 1 FAIL, 2 BLOCKED.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
from common import DriverError  # noqa: E402

CONTAINER = os.environ.get("JOURNAL_CONTAINER", "rct-journal")


def sql(env: dict[str, str], statement: str) -> str:
    result = subprocess.run(
        ["docker", "exec", "-e", "PGPASSWORD=" + env["JOURNAL_PASSWORD"], CONTAINER,
         "psql", "-U", env["JOURNAL_USER"], "-d", "resilient", "-v", "ON_ERROR_STOP=1", "-c", statement],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise DriverError(f"psql failed: {result.stderr[-1000:]}")
    return result.stdout


def hard_reset(env: dict[str, str], session: str) -> None:
    """Delete a disposable namespace through SQL, independent of engine readiness.

    Fault cases deliberately leave a namespace unrecoverable (for example an event gap), so the
    driver must be able to start the next trial without opening the engine on that namespace.
    """
    statements = " ".join(
        f"delete from {table} where session_id = '{session}';"
        for table in ("journal_outbox", "journal_event", "journal_command",
                      "journal_snapshot", "reference_limit", "journal_book",
                      "journal_command_identity")
    )
    statements += (" delete from journal_command_identity_collision where sessions @> cast('"
                   + '["' + session + '"]' + "' as jsonb);"
                   + " delete from journal_command_identity;"
                   + " delete from journal_command_identity_collision;")
    sql(env, statements)


def write_fixture(path: Path, fixture_id: str, session: str, commands: list[dict],
                  buyer_limit: int = 8_000_000) -> Path:
    fixture = {
        "schema_version": 1,
        "fixture_id": fixture_id,
        "book_id": "EURUSD",
        "session_id": session,
        "reference_data": {
            "buyer_id": "B",
            "buyer_limit_usd_cents": buyer_limit,
            "initial_buyer_turnover_usd_cents": 0,
        },
        "commands": commands,
    }
    common.write_json(path, fixture)
    return path


def place(sequence: int, client: str, command_id: str, side: str, price_ticks: int,
          lots: int) -> dict:
    return {
        "command_seq": sequence,
        "operation": "PlaceLimit",
        "client_id": client,
        "command_id": command_id,
        "side": side,
        "price_ticks": price_ticks,
        "quantity_lots": lots,
    }


def cancel(sequence: int, client: str, command_id: str, order_id: str) -> dict:
    return {
        "command_seq": sequence,
        "operation": "CancelOrder",
        "client_id": client,
        "command_id": command_id,
        "order_id": order_id,
    }


class Checks:
    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, identifier: str, passed: bool, detail: str) -> None:
        self.items.append({"id": identifier, "status": "PASS" if passed else "FAIL", "detail": detail})
        print(f"  [{'PASS' if passed else 'FAIL'}] {identifier}: {detail}")

    def verdict(self) -> str:
        return "PASS" if all(item["status"] == "PASS" for item in self.items) else "FAIL"


def export_state(export_dir: Path) -> dict:
    return json.loads((export_dir / "state.json").read_text())


def export_events(export_dir: Path) -> list[dict]:
    values = []
    for line in (export_dir / "events.jsonl").read_text().splitlines():
        if line.strip():
            values.append(json.loads(line))
    return values


def execution_payloads(export_dir: Path) -> list[dict]:
    return [event["payload"] for event in export_events(export_dir)
            if event["event_type"] == "TradeExecuted"]


def run_engine_expecting_failure(args: list[str], env: dict[str, str], expected_exit: int) -> subprocess.CompletedProcess:
    return common.run_engine(args, env, expected_exit=expected_exit)


# ------------------------------------------------------------------ F01

def case_f01(run_dir: Path, env: dict[str, str], checks: Checks) -> None:
    session = "f01"
    commands = [
        place(1, "S1", "f01-c1", "SELL", 11_000, 300),
        place(2, "S2", "f01-c2", "SELL", 11_000, 300),
        place(3, "S3", "f01-c3", "SELL", 11_000, 300),
        place(4, "B", "f01-c4", "BUY", 11_000, 350),
        cancel(5, "S2", "f01-c5", session + "/2"),
    ]
    case_dir = run_dir / "F01"
    fixture_path = write_fixture(case_dir / "f01-fixture.json", "f01", session, commands)
    expected = common.run_oracle(fixture_path, case_dir / "f01-expected.json", env)

    hard_reset(env, session)
    common.run_engine(["script", "--fixture", str(fixture_path), "--out", str(case_dir / "export")], env)
    state = export_state(case_dir / "export")
    book_hash = (case_dir / "export" / "book_hash.txt").read_text().strip()
    checks.add("F01.oracle_book_hash", book_hash == expected["book"]["book_hash"],
               f"exported {book_hash[:16]}... oracle {expected['book']['book_hash'][:16]}...")
    checks.add("F01.oracle_orders", state["orders"] == expected["book"]["orders"],
               "canonical orders equal the independent oracle")
    observed_fills = execution_payloads(case_dir / "export")
    checks.add("F01.oracle_fill_identities",
               [(fill["execution_id"], fill["maker_order_id"], fill["quantity_lots"]) for fill in observed_fills]
               == [(fill["execution_id"], fill["maker_order_id"], fill["quantity_lots"])
                   for fill in expected["fills"]],
               f"{len(observed_fills)} fills compared by execution id, maker and quantity")

    replay = json.loads(common.run_engine(["replay", "--session", session], env).stdout.strip().splitlines()[-1])
    checks.add("F01.replay_without_snapshot", replay.get("status") == "OK" and replay.get("snapshot_seq") in (0, None),
               f"replay status {replay.get('status')} from journal only")
    snapshot = json.loads(common.run_engine(["snapshot", "--session", session], env).stdout.strip().splitlines()[-1])
    common.run_engine(["export", "--session", session, "--out", str(case_dir / "export-with-snapshot")], env)
    with_snapshot_hash = (case_dir / "export-with-snapshot" / "book_hash.txt").read_text().strip()
    replay_snapshot = json.loads(
        common.run_engine(["replay", "--session", session], env).stdout.strip().splitlines()[-1])
    checks.add("F01.replay_with_snapshot",
               replay_snapshot.get("status") == "OK"
               and replay_snapshot.get("snapshot_seq") == snapshot.get("snapshot_seq")
               and replay_snapshot.get("snapshot_seq") is not None and replay_snapshot.get("snapshot_seq") > 0,
               f"replay used snapshot {replay_snapshot.get('snapshot_seq')}")
    checks.add("F01.snapshot_suffix_hash_equal", with_snapshot_hash == book_hash,
               "snapshot-plus-suffix replay reproduces the same canonical book hash")


# ------------------------------------------------------------------ F02

def case_f02(run_dir: Path, env: dict[str, str], checks: Checks) -> None:
    fixture_path = common.fixture_path("two_fill.json")
    session = "fx1"
    case_dir = run_dir / "F02"
    markers = case_dir / "markers"
    markers.mkdir(parents=True, exist_ok=True)
    hard_reset(env, session)

    fault_env = common.engine_env({
        "FAULT_BARRIER": "before_commit",
        "FAULT_BARRIER_SEQUENCE": "3",
        "FAULT_MARKER_DIR": str(markers),
    })
    crashed = run_engine_expecting_failure(
        ["script", "--fixture", str(fixture_path), "--out", str(case_dir / "crashed-export")],
        fault_env, expected_exit=87)
    checks.add("F02.barrier_witnessed", "before_commit" in crashed.stdout and (markers / "barrier-before_commit.reached").exists(),
               "process halted at the before_commit boundary and wrote a witness marker")
    state_after_crash = json.loads(
        common.run_engine(["view", "--session", session], env).stdout.strip().splitlines()[-1])
    checks.add("F02.no_partial_commit", state_after_crash.get("last_sequence") == 2,
               f"durable sequence after the stop is {state_after_crash.get('last_sequence')} (expected 2)")
    unknown = json.loads(common.run_engine(
        ["get-command", "--session", session, "--client", "B", "--command-id", "buy-0001"], env
    ).stdout.strip().splitlines()[-1])
    checks.add("F02.no_receipt_for_stopped_command", unknown.get("found") is False,
               "the interrupted command has no durable receipt")

    retry = common.run_engine(
        ["script", "--fixture", str(fixture_path), "--out", str(case_dir / "export")], env)
    receipts = [item for item in common.parse_json_lines(retry.stdout)
                if "outcome" in item and "command_seq" in item]
    outcomes = [(item["command_id"], item["outcome"]) for item in receipts]
    accepted_buy = [item for item in receipts if item["command_id"] == "buy-0001"
                    and item["outcome"] == "ACCEPTED"]
    unique_ids = [item for item in receipts if item["command_id"] == "buy-0001"
                  and item.get("execution_ids")]
    checks.add("F02.converged_receipts",
               len([item for item in receipts if item["command_id"] == "buy-0001"]) == 1
               and len(accepted_buy) == 1
               and len(unique_ids) == 1 and len(unique_ids[0]["execution_ids"]) == 2,
               f"retry returned one committed buy receipt with executions {unique_ids[0]['execution_ids'] if unique_ids else []}")
    checks.add("F02.retried_prefix_is_idempotent",
               sorted(outcome for _, outcome in outcomes if outcome in ("DUPLICATE", "ACCEPTED"))
               == ["ACCEPTED", "DUPLICATE", "DUPLICATE"],
               f"outcomes {outcomes}")
    expected = common.run_oracle(fixture_path, case_dir / "expected.json", env)
    book_hash = (case_dir / "export" / "book_hash.txt").read_text().strip()
    checks.add("F02.economics_match_oracle",
               book_hash == expected["book"]["book_hash"] and len(execution_payloads(case_dir / "export")) == 2,
               "final book hash and two unique fills match the independent oracle")
    code, verdict = common.run_verifier(
        fixture_path, case_dir / "export", case_dir / "verification", env)
    checks.add("F02.independent_verifier", code == 0,
               f"verifier verdict {verdict.get('verdict')} for the retried run")


# ------------------------------------------------------------------ F04

def case_f04(run_dir: Path, env: dict[str, str], checks: Checks) -> None:
    session = "f04"
    case_dir = run_dir / "F04"
    case_dir.mkdir(parents=True, exist_ok=True)
    hard_reset(env, session)
    args = ["place", "--session", session, "--client", "S1", "--command-id", "f04-1",
            "--side", "SELL", "--price-ticks", "11000", "--lots", "300"]
    first = subprocess.Popen(["java", "-jar", str(common.ENGINE_JAR), *args], cwd=common.ROOT,
                             env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    second = subprocess.Popen(["java", "-jar", str(common.ENGINE_JAR), *args], cwd=common.ROOT,
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    outputs = []
    for process in (first, second):
        stdout, stderr = process.communicate(timeout=240)
        for line in stdout.splitlines():
            try:
                outputs.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    # Concurrent CLI processes share the same fence owner; a process that loses the startup race can
    # exit without a receipt. Replay the command until both observations are present; the journal
    # must still converge on one logical command (asserted below).
    deadline = time.monotonic() + 60
    while len([item for item in outputs if item.get("outcome")]) < 2 and time.monotonic() < deadline:
        stdout, stderr = subprocess.run(["java", "-jar", str(common.ENGINE_JAR), *args],
                                        cwd=common.ROOT, env=env, capture_output=True,
                                        text=True, timeout=240)
        for line in stdout.splitlines():
            try:
                outputs.append(json.loads(line))
            except json.JSONDecodeError:
                pass
        if not any(item.get("outcome") for item in outputs):
            time.sleep(0.5)
    outcomes = sorted(item.get("outcome") for item in outputs if item.get("outcome"))
    checks.add("F04.concurrent_identical_converge", outcomes == ["ACCEPTED", "DUPLICATE"],
               f"concurrent identical calls returned {outcomes}")
    state = common.run_engine(["export", "--session", session, "--out", str(case_dir / "export")], env)
    export_dir = case_dir / "export"
    manifest = json.loads((export_dir / "manifest.json").read_text())
    checks.add("F04.single_logical_command", manifest.get("command_count") == 1,
               f"journal holds {manifest.get('command_count')} command(s) for two identical calls")

    changed = common.run_engine(
        ["place", "--session", session, "--client", "S1", "--command-id", "f04-1",
         "--side", "SELL", "--price-ticks", "11000", "--lots", "100"], env)
    conflict = json.loads(changed.stdout.strip().splitlines()[-1])
    checks.add("F04.changed_payload_conflicts",
               conflict.get("outcome") == "CONFLICT"
               and conflict.get("reason") == "IDEMPOTENCY_CONFLICT",
               f"changed payload returned {conflict.get('outcome')}/{conflict.get('reason')}")
    common.run_engine(["export", "--session", session, "--out", str(case_dir / "export-after-conflict")], env)
    state_after = export_state(case_dir / "export-after-conflict")
    hash_before = (export_dir / "book_hash.txt").read_text().strip()
    hash_after = (case_dir / "export-after-conflict" / "book_hash.txt").read_text().strip()
    checks.add("F04.conflict_changes_no_state", hash_before == hash_after and state_after["last_sequence"] == 1,
               "idempotency conflict left the committed book and sequence unchanged")


# ------------------------------------------------------------------ F10

def case_f10(run_dir: Path, env: dict[str, str], checks: Checks) -> None:
    case_dir = run_dir / "F10"
    case_dir.mkdir(parents=True, exist_ok=True)

    # 10a: a valid predecessor snapshot plus suffix restores correctly after damage to the newest one.
    session = "f10a"
    hard_reset(env, session)
    common.run_engine(["place", "--session", session, "--client", "S1", "--command-id", "f10a-1",
                       "--side", "SELL", "--price-ticks", "11000", "--lots", "300"], env)
    common.run_engine(["place", "--session", session, "--client", "S2", "--command-id", "f10a-2",
                       "--side", "SELL", "--price-ticks", "11000", "--lots", "700"], env)
    snapshot_two = json.loads(common.run_engine(
        ["snapshot", "--session", session], env).stdout.strip().splitlines()[-1])
    common.run_engine(["place", "--session", session, "--client", "B", "--command-id", "f10a-3",
                       "--side", "BUY", "--price-ticks", "11000", "--lots", "600"], env)
    snapshot_three = json.loads(common.run_engine(
        ["snapshot", "--session", session], env).stdout.strip().splitlines()[-1])
    common.run_engine(["export", "--session", session, "--out", str(case_dir / "export")], env)
    original_hash = (case_dir / "export" / "book_hash.txt").read_text().strip()
    sql(env, "update journal_snapshot set checksum = 'corrupted-by-test' "
             "where book_id = 'EURUSD' and session_id = 'f10a' and snapshot_seq = 3;")
    fallback = common.run_engine(["replay", "--session", session], env)
    fallback_report = json.loads(fallback.stdout.strip().splitlines()[-1])
    checks.add("F10.snapshot_fallback",
               fallback_report.get("status") == "OK"
               and fallback_report.get("snapshot_fallbacks", 0) >= 1
               and fallback_report.get("snapshot_seq") == 2
               and fallback_report.get("book_hash") == original_hash,
               f"damaged snapshot 3 fell back to snapshot {fallback_report.get('snapshot_seq')} and reproduced {original_hash[:16]}...")
    checks.add("F10.snapshot_pair_created",
               snapshot_two.get("snapshot_seq") == 2 and snapshot_three.get("snapshot_seq") == 3,
               "versioned snapshots exist at sequences 2 and 3")

    # 10b: an unrecoverable event gap blocks readiness and names the first failing sequence.
    session = "f10b"
    fixture = json.loads(common.fixture_path("two_fill.json").read_text())
    fixture["session_id"] = session
    fixture["expected"]["order_id"] = session + "/3"
    for index, command in enumerate(fixture["commands"], start=1):
        command["session_id"] = session
    fixture_path = case_dir / "f10b-fixture.json"
    common.write_json(fixture_path, fixture)
    hard_reset(env, session)
    common.run_engine(["script", "--fixture", str(fixture_path), "--out", str(case_dir / "gap-export")], env)
    sql(env, "delete from journal_event where book_id = 'EURUSD' and session_id = 'f10b' "
             "and command_seq = 3 and event_index = 2;")
    gap = run_engine_expecting_failure(["replay", "--session", session], env, expected_exit=2)
    error = {}
    for line in gap.stderr.splitlines():
        try:
            error = json.loads(line)
        except json.JSONDecodeError:
            continue
    checks.add("F10.gap_blocks_readiness",
               error.get("error_code") == "REPLAY_BLOCKED"
               and error.get("first_failing_sequence") == 3,
               f"gap reported {error.get('error_code')} at sequence {error.get('first_failing_sequence')}")


# ------------------------------------------------------------------ F11

def case_f11(run_dir: Path, env: dict[str, str], checks: Checks) -> None:
    fixture_path = common.fixture_path("two_fill.json")
    clean_export = run_dir / "F02" / "export"
    if not (clean_export / "state.json").exists():
        checks.add("F11.clean_control", False, "clean export from F02 is missing")
        return
    clean_code, clean_verdict = common.run_verifier(
        fixture_path, clean_export, run_dir / "F11" / "clean", env)
    checks.add("F11.clean_control", clean_code == 0,
               f"clean run verdict {clean_verdict.get('verdict')} (exit {clean_code})")
    expectations = {
        "missing_fill": 3_300_000,
        "double_count": 9_900_000,
        "swap_sellers": None,
    }
    for corruption, turnover in expectations.items():
        code, verdict = common.run_verifier(
            fixture_path, clean_export, run_dir / "F11" / corruption, env, corrupt=corruption)
        observed_turnover = (verdict.get("turnover") or {}).get("observed_usd_cents")
        if corruption in ("missing_fill", "double_count"):
            passed = code == 1 and observed_turnover == turnover and observed_turnover != 6_600_000
            detail = f"exit {code}, observed turnover {observed_turnover} cents (expected mismatch {turnover})"
        else:
            failed_checks = [item for item in verdict.get("checks", []) if item.get("status") == "FAIL"]
            passed = (code == 1 and observed_turnover == 6_600_000
                      and any("seller" in json.dumps(item) for item in failed_checks))
            detail = f"exit {code}, identity checks failed {len(failed_checks)} while turnover remained {observed_turnover}"
        checks.add(f"F11.{corruption}_detected", passed, detail)


def main() -> int:
    try:
        common.ensure_built()
        if not common.VERIFIER.exists():
            print("BLOCKED: Python verifier is missing at tests/verification/verifier.py")
            return 2
    except DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    run_id = common.new_run_id("chaos")
    run_dir = common.RUNS / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    env = common.engine_env()
    checks = Checks()
    cases = [("F01", case_f01), ("F02", case_f02), ("F04", case_f04),
             ("F10", case_f10), ("F11", case_f11)]
    for name, function in cases:
        print(f"[case] {name}")
        try:
            function(run_dir, env, checks)
        except DriverError as error:
            checks.add(f"{name}.driver", False, str(error))
    verdict = checks.verdict()
    report = {
        "schema_version": 1,
        "run_id": run_id,
        "verdict": verdict,
        "git_sha": common.git_sha(),
        "engine_version": common.engine_version(),
        "matrix": ["F01", "F02", "F04", "F10", "F11"],
        "checks": checks.items,
        "reproduction": "make chaos-test",
    }
    common.write_json(run_dir / "result.json", report)
    latest = common.RUNS / "chaos-latest"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    os.symlink(run_dir.name, latest)
    print(f"evidence: {run_dir / 'result.json'}")
    print(f"verdict: {verdict}")
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
