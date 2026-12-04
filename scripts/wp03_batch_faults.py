#!/usr/bin/env python3
"""WP03 bounded durable group-commit fault evidence.

Cases (each from a clean namespace):
A. stop before commit: the leader halts at the before-commit barrier; nothing is committed; after
   promotion the retry commits exactly one effect.
B. slow flush backpressure: the fence row is locked so the writer cannot commit; commands queue and
   become visible only after the lock releases, then the whole disjoint batch commits without gaps.
C. queue-full refusal: a deliberately tiny queue is flooded while the writer is blocked; refusals are
   explicit (queue_full_rejections), not silent loss, and retries converge after the drain.
D. promotion with an in-flight batch: the leader is killed while its batch waits on the locked fence;
   the promoted standby serves the retry and the old in-flight transaction leaves no effect.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import servers  # noqa: E402
import v1_admin  # noqa: E402

SESSION = "wp03"
ENGINE_A = 7101
ENGINE_B = 7102
GATEWAY = 7200


def psql(sql: str, timeout: float = 120.0) -> str:
    result = v1_admin.run(["docker", "exec", "rct-journal", "psql", "-U", "resilient",
                           "-d", "resilient", "-t", "-A", "-c", sql], check=False,
                          timeout=int(timeout))
    return (result.stdout or "").strip()


def scalar(sql: str) -> int:
    text = psql(sql)
    for line in reversed(text.splitlines()):
        if line.strip().isdigit():
            return int(line.strip())
    return -1


def stop_stack() -> None:
    v1_admin.stop_host_processes()
    for port in (ENGINE_A, ENGINE_B, GATEWAY):
        v1_admin.kill_port(port)
    time.sleep(0.5)


def fresh(session: str) -> None:
    stop_stack()
    common.run_engine(["reset", "--session", session], servers.base_env())


def start_engine(owner: str, port: int, log_dir: Path, marker_dir: Path | None = None,
                 barrier: str | None = None, sequence: int | None = None,
                 extra_env: dict[str, str] | None = None) -> servers.ServerProcess:
    return servers.start_engine(owner, port, log_dir, session=SESSION, lease_seconds=2,
                                fault_barrier=barrier, fault_sequence=sequence,
                                marker_dir=marker_dir, extra_env=extra_env)


def start_gateway(log_dir: Path) -> servers.ServerProcess:
    process = servers.start_gateway(GATEWAY, log_dir, session=SESSION, retry_window_ms=9000,
                                   endpoints=f"engine-a=http://127.0.0.1:{ENGINE_A},"
                                             f"engine-b=http://127.0.0.1:{ENGINE_B}")
    servers.wait_port(GATEWAY, timeout=60)
    return process


def leader_owner() -> str:
    return psql("select owner from journal_book where session_id = '" + SESSION + "'") or ""


def place(client: str, command_id: str, side: str, lots: int, retries: int = 2,
          timeout: float = 60) -> tuple[int, dict | None, str]:
    token = servers.make_token(client)
    return servers.run_client([
        "place", "--target", f"127.0.0.1:{GATEWAY}", "--session", SESSION,
        "--side", side, "--price-ticks", "11000", "--lots", str(lots),
        "--command-id", command_id, "--retry-attempts", str(retries),
        "--retry-delay-ms", "200", "--deadline-ms", "10000"], token, timeout=timeout)


def counts() -> dict:
    return {
        "commands": scalar("select count(*) from journal_command where session_id = '" + SESSION + "'"),
        "events": scalar("select count(*) from journal_event where session_id = '" + SESSION + "'"),
        "outbox": scalar("select count(*) from journal_outbox where session_id = '" + SESSION + "'"),
        "identity": scalar("select count(*) from journal_command_identity where session_id = '"
                           + SESSION + "'"),
    }


def engine_status(port: int) -> dict:
    try:
        return v1_admin.http_json(f"http://127.0.0.1:{port}/v1/status")
    except Exception:  # noqa: BLE001
        return {}


def case_a(run_dir: Path, report) -> None:
    fresh(SESSION)
    log_dir = run_dir / "A" / "logs"
    marker_dir = run_dir / "A" / "markers"
    log_dir.mkdir(parents=True, exist_ok=True)
    marker_dir.mkdir(parents=True, exist_ok=True)
    start_engine("engine-a", ENGINE_A, log_dir, marker_dir=marker_dir,
                 barrier="before_commit", sequence=1)
    start_gateway(log_dir)
    servers.wait_any_leader([ENGINE_A])
    code, receipt, stderr = place("A-seller", "wp03-stop-before", "SELL", 100, retries=1,
                                  timeout=30)
    markers = list(marker_dir.glob("barrier-before_commit.reached"))
    after_halt = counts()
    report.check("A.barrier_reached", bool(markers), f"markers {[m.name for m in markers]}")
    report.check("A.no_partial_effect_before_promotion",
                 after_halt["commands"] == 0 and after_halt["outbox"] == 0,
                 f"counts after halt {after_halt}")
    start_engine("engine-b", ENGINE_B, log_dir)
    servers.wait_port(ENGINE_B, timeout=60)
    servers.wait_any_leader([ENGINE_B])
    code, receipt, stderr = place("A-seller", "wp03-stop-before", "SELL", 100, retries=8,
                                  timeout=90)
    final = counts()
    report.check("A.retry_commits_exactly_one_effect",
                 code == 0 and receipt is not None and receipt.get("outcome") == "ACCEPTED"
                 and final["commands"] == 1 and final["outbox"] == final["events"]
                 and final["identity"] == 1,
                 f"receipt {receipt.get('outcome') if receipt else stderr[-200:]}, counts {final}")


def case_b(run_dir: Path, report) -> None:
    fresh(SESSION)
    log_dir = run_dir / "B" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    engine_a = start_engine("engine-a", ENGINE_A, log_dir)
    engine_b = start_engine("engine-b", ENGINE_B, log_dir)
    servers.wait_port(ENGINE_A, timeout=60)
    servers.wait_port(ENGINE_B, timeout=60)
    servers.wait_any_leader([ENGINE_A, ENGINE_B])
    start_gateway(log_dir)
    lock = subprocess.Popen([
        "docker", "exec", "rct-journal", "psql", "-U", "resilient", "-d", "resilient",
        "-c", "begin; select 1 from journal_book where session_id = '" + SESSION
              + "' for update; select pg_sleep(22); commit;"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(1.0)
    submitted: list[tuple[int, dict | None, str]] = []
    lock_while: dict = {}
    def submit(index: int) -> None:
        submitted.append(place("B-trader", f"wp03-slow-{index}", "SELL", 100, retries=6,
                               timeout=120))
    threads = [threading.Thread(target=submit, args=(index,)) for index in range(24)]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + 12
    queue_depth = 0
    while time.monotonic() < deadline:
        for port in (ENGINE_A, ENGINE_B):
            depth = int((engine_status(port).get("timings") or {}).get("queue_depth") or 0)
            queue_depth = max(queue_depth, depth)
        if queue_depth >= 1:
            break
        time.sleep(0.3)
    lock_while = {"queue_depth": queue_depth, "commands_in_db": counts()["commands"]}
    for thread in threads:
        thread.join(timeout=180)
    lock.wait(timeout=60)
    final = counts()
    accepted = sum(1 for code, receipt, _ in submitted
                   if code == 0 and receipt is not None and receipt.get("outcome") == "ACCEPTED")
    report.check("B.flush_blocked_no_partial_visibility",
                 lock_while["commands_in_db"] == 0,
                 f"while blocked {lock_while}")
    status_after = engine_status(ENGINE_A) if engine_status(ENGINE_A) else engine_status(ENGINE_B)
    batches = int((status_after.get("timings") or {}).get("batches_committed") or 0)
    report.check("B.batch_diagnostics_recorded", batches >= 1,
                 f"batches committed after the slow flush: {batches}")
    report.check("B.batch_commits_disjointly_after_release",
                 accepted == 24 and final["commands"] == 24
                 and final["outbox"] == final["events"],
                 f"accepted {accepted}, counts {final}")
    replay = json.loads(common.run_engine(["replay", "--session", SESSION],
                                          servers.base_env()).stdout.strip().splitlines()[-1])
    report.check("B.replay_ok_after_slow_flush", replay.get("status") == "OK",
                 f"replay {replay.get('status')}")


def case_c(run_dir: Path, report) -> None:
    fresh(SESSION)
    log_dir = run_dir / "C" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    start_engine("engine-a", ENGINE_A, log_dir,
                 extra_env={"JOURNAL_QUEUE_CAPACITY": "2", "JOURNAL_BATCH_SIZE": "1",
                            "JOURNAL_BATCH_DWELL_MICROS": "100000"})
    start_gateway(log_dir)
    servers.wait_any_leader([ENGINE_A])
    lock = subprocess.Popen([
        "docker", "exec", "rct-journal", "psql", "-U", "resilient", "-d", "resilient",
        "-c", "begin; select 1 from journal_book where session_id = '" + SESSION
              + "' for update; select pg_sleep(10); commit;"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(0.8)
    results: list[tuple[int, dict | None, str]] = []
    def submit(index: int) -> None:
        results.append(place("C-trader", f"wp03-queue-{index}", "SELL", 100, retries=1,
                             timeout=40))
    threads = [threading.Thread(target=submit, args=(index,)) for index in range(40)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    deadline = time.monotonic() + 5
    refused = 0
    while time.monotonic() < deadline:
        status = engine_status(ENGINE_A)
        refused = int(((status.get("timings") or {}).get("queue_full_rejections")) or 0)
        if refused >= 1:
            break
        time.sleep(0.3)
    lock.wait(timeout=60)
    time.sleep(1)
    retry_results = [place("C-trader", f"wp03-queue-{index}", "SELL", 100, retries=8,
                           timeout=120) for index in range(40)]
    final = counts()
    accepted = sum(1 for code, receipt, _ in retry_results
                   if code == 0 and receipt is not None and receipt.get("outcome") in
                   ("ACCEPTED", "DUPLICATE"))
    report.check("C.explicit_queue_full_refusal", refused >= 1,
                 f"queue_full_rejections {refused}")
    report.check("C.retries_converge_without_loss",
                 accepted == 40 and final["commands"] == 40
                 and final["outbox"] == final["events"],
                 f"accepted {accepted}, counts {final}")


def case_d(run_dir: Path, report) -> None:
    fresh(SESSION)
    log_dir = run_dir / "D" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    engine_a = start_engine("engine-a", ENGINE_A, log_dir)
    engine_b = start_engine("engine-b", ENGINE_B, log_dir)
    servers.wait_port(ENGINE_A, timeout=60)
    servers.wait_port(ENGINE_B, timeout=60)
    servers.wait_any_leader([ENGINE_A, ENGINE_B])
    start_gateway(log_dir)
    lock = subprocess.Popen([
        "docker", "exec", "rct-journal", "psql", "-U", "resilient", "-d", "resilient",
        "-c", "begin; select 1 from journal_book where session_id = '" + SESSION
              + "' for update; select pg_sleep(8); commit;"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(1.0)
    result: list[tuple[int, dict | None, str]] = []
    thread = threading.Thread(target=lambda: result.append(
        place("D-trader", "wp03-inflight", "SELL", 100, retries=10, timeout=120)))
    thread.start()
    time.sleep(2.0)
    owner = leader_owner()
    killed = False
    try:
        import signal as signal_module
        target = engine_a if owner == "engine-a" else engine_b
        if target.alive():
            target.stop(sig=signal_module.SIGKILL)
            killed = True
    except Exception:  # noqa: BLE001
        killed = False
    time.sleep(2.5)
    lock.wait(timeout=60)
    thread.join(timeout=180)
    retry = place("D-trader", "wp03-inflight", "SELL", 100, retries=8, timeout=120)
    final = counts()
    receipt = result[0][1] if result else None
    outcomes = {receipt.get("outcome") if receipt else None,
                retry[1].get("outcome") if retry[1] else None}
    report.check("D.leader_killed_with_inflight_batch", killed, f"killed leader {owner}")
    report.check("D.single_effect_after_promotion",
                 final["commands"] == 1 and final["identity"] == 1
                 and final["outbox"] == final["events"],
                 f"counts {final}")
    report.check("D.retry_returns_business_receipt",
                 retry[0] == 0 and retry[1] is not None
                 and retry[1].get("outcome") in ("ACCEPTED", "DUPLICATE"),
                 f"retry {retry[1].get('outcome') if retry[1] else retry[2][-200:]}")


class Report:
    def __init__(self) -> None:
        self.checks: list[dict] = []

    def check(self, identifier: str, passed: bool, detail: str) -> None:
        self.checks.append({"id": identifier, "status": "PASS" if passed else "FAIL",
                            "detail": detail})

    def verdict(self) -> str:
        return "PASS" if all(check["status"] == "PASS" for check in self.checks) else "FAIL"


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", default=None)
    args = parser.parse_args()
    try:
        common.ensure_built(require_recovery=True)
        v1_admin.wait_infra(240, analytics=False)
    except Exception as error:  # noqa: BLE001
        print(f"BLOCKED: {error}")
        return 2
    run_id = args.run_id or common.new_run_id("wp03-faults")
    run_dir = common.RUNS / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    report = Report()
    for name, case in (("A", case_a), ("B", case_b), ("C", case_c), ("D", case_d)):
        print(f"[case] {name}")
        try:
            case(run_dir, report)
        except Exception as error:  # noqa: BLE001 - a failed case stays visible evidence
            report.check(f"{name}.case_completed", False,
                         f"{type(error).__name__}: {error}")
        for check in report.checks:
            if check["id"].startswith(name + "."):
                print(f"  [{check['status']}] {check['id']}: {check['detail'][:200]}")
        stop_stack()
    manifest = {"schema_version": 1, "run_id": run_id, "scope": "wp03-group-commit-faults",
                "git_sha": common.git_sha(), "checks": report.checks,
                "verdict": report.verdict(),
                "reproduction": "make wp03-faults"}
    common.write_json(run_dir / "wp03-faults-manifest.json", manifest)
    latest = common.RUNS / "latest-wp03"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    latest.symlink_to(run_dir.name)
    print(f"evidence: {run_dir}")
    print(f"verdict: {manifest['verdict']}")
    return 0 if manifest["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
