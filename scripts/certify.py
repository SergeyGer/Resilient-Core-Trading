#!/usr/bin/env python3
"""Reference-host certification driver (work package WP01/WP04).

Runs the schedule-driven generator against a fresh disposable namespace, snapshots the engine
matching/queue histograms and grades every measured window on its own denominators. Missing
instruments are BLOCKED; measured target misses are FAIL. Raw run files and the grading result are
archived under runs/certify-<run-id>/ and runs/latest-certify.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common
import servers
import v1_admin

ROOT = common.ROOT
REPO = "https://github.com/SergeyGer/Resilient-Core-Trading"


def now_slug() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def git_sha() -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                          text=True).stdout.strip()


def http_json(url: str, method: str = "GET", body: dict | None = None, timeout: float = 10.0):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
        return json.loads(raw) if raw else {}


def engine_status(port: int) -> dict:
    return http_json(f"http://127.0.0.1:{port}/v1/status")


def leader_port() -> int:
    for port in (v1_admin.ENGINE_A_PORT, v1_admin.ENGINE_B_PORT):
        try:
            status = engine_status(port)
            if status.get("role") == "LEADER" and status.get("ready"):
                return port
        except OSError:
            continue
    raise RuntimeError("no ready leader engine")


def reset_engine_timings() -> None:
    for port in (v1_admin.ENGINE_A_PORT, v1_admin.ENGINE_B_PORT):
        try:
            http_json(f"http://127.0.0.1:{port}/v1/timings/reset", method="POST")
        except OSError:
            continue


def fresh_stack(session: str, analytics: bool = False) -> None:
    """Stops every host process, recreates the namespace and starts a new generation of daemons."""
    v1_admin.stop_host_processes()
    common.hard_reset_session(session)
    v1_admin.wait_infra()
    env = servers.base_env()
    v1_admin.start_engines_and_gateway(env)
    v1_admin.stop_process("gateway")
    v1_admin.kill_port(v1_admin.GATEWAY_PORT)
    v1_admin.start_process("gateway", [
        "java", "-jar", str(common.GATEWAY_JAR), "--port", str(v1_admin.GATEWAY_PORT)],
        v1_admin.host_env({
            "GATEWAY_PORT": str(v1_admin.GATEWAY_PORT),
            "ADMISSION_RATE_PER_SEC": "6000",
            "ADMISSION_BURST": "12000",
            "ADMISSION_MAX_INFLIGHT": "2048",
            "ENGINE_ENDPOINTS": ("engine-a=http://127.0.0.1:7101,"
                                 "engine-b=http://127.0.0.1:7102"),
        }))
    servers.wait_port(v1_admin.GATEWAY_PORT, timeout=60)
    reset_engine_timings()


def run_generator(label: str, rate: float, warmup: int | None, duration: int | None,
                  out: Path, command_prefix: str, drain_seconds: int = 120,
                  resolve_max: int = 5000) -> dict:
    seller_token = servers.make_token("perf-seller")
    buyer_token = servers.make_token("perf-buyer")
    command = [
        "java", "-Xmx512m", "-jar", str(common.CERTIFY_JAR),
        "--target", f"127.0.0.1:{v1_admin.GATEWAY_PORT}",
        "--session", "fx1",
        "--seller-token", seller_token,
        "--buyer-token", buyer_token,
        "--rate", str(rate),
        "--command-prefix", command_prefix,
        "--label", label,
        "--crossing-every", "2",
        "--out", str(out),
        "--drain-seconds", str(drain_seconds),
        "--max-inflight", "4096",
        "--resolve-max", str(resolve_max),
    ]
    if warmup is not None:
        command += ["--warmup-seconds", str(warmup)]
    if duration is not None:
        command += ["--duration-seconds", str(duration)]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=3600)
    if result.returncode != 0:
        raise RuntimeError(f"generator failed rc={result.returncode}: {result.stderr[-800:]}")
    return json.loads(out.read_text())


def available_memory_mb() -> int:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) // 1024
    return 0


def require_memory_headroom(stage: str, minimum_mb: int = 3500) -> None:
    available = available_memory_mb()
    if available < minimum_mb:
        raise RuntimeError(f"{stage}: only {available} MB available, need {minimum_mb} MB; "
                           "refusing to start a run that could trigger the OOM killer")


def host_record() -> dict:
    cpu = ""
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        cpu = platform.processor()
    total_ram = 0
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                total_ram = int(line.split()[1]) * 1024
                break
    except OSError:
        pass
    free = shutil.disk_usage(ROOT)
    database = {}
    try:
        query = ("select name || '=' || setting from pg_settings where name in "
                 "('synchronous_commit','fsync','full_page_writes','max_connections',"
                 "'shared_buffers','work_mem','wal_level')")
        output = subprocess.run([
            "docker", "exec", "rct-journal", "psql", "-U", "resilient", "-d", "resilient",
            "-t", "-A", "-c", query], capture_output=True, text=True, timeout=60).stdout
        for line in output.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                database[key.strip()] = value.strip()
    except (OSError, subprocess.SubprocessError):
        database = {"error": "live database query failed"}
    return {
        "hostname": platform.node(),
        "cpu_model": cpu,
        "cpu_count": os.cpu_count(),
        "memory_total_bytes": total_ram,
        "kernel": platform.release(),
        "machine": platform.machine(),
        "filesystem": {"total_bytes": free.total, "free_bytes": free.free},
        "java_version": subprocess.run(["java", "-version"], capture_output=True,
                                       text=True).stderr.splitlines()[0],
        "docker_version": subprocess.run(["docker", "--version"], capture_output=True,
                                         text=True).stdout.strip(),
        "database_settings": database,
    }


def failover_trial(run_id: str, trial: int, load_rate: float, duration: int) -> dict:
    """Kills the active writer under background load and measures RTO and RPO."""
    seller_token = servers.make_token("perf-seller")
    background = subprocess.Popen([
        "java", "-Xmx512m", "-jar", str(common.CERTIFY_JAR),
        "--target", f"127.0.0.1:{v1_admin.GATEWAY_PORT}", "--session", "fx1",
        "--seller-token", seller_token, "--buyer-token", servers.make_token("perf-buyer"),
        "--rate", str(load_rate), "--warmup-seconds", "3", "--duration-seconds",
        str(duration), "--command-prefix", f"failover/{run_id}/{trial}",
        "--label", f"failover-{trial}",
        "--out", str(ROOT / "runs" / run_id / "raw" / f"failover-{trial}.json")],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(10)
    acknowledged: list[str] = []
    probes = []
    rto_ms = None
    owner = "unknown"
    for _ in range(20):
        owner_output = subprocess.run([
            "docker", "exec", "rct-journal", "psql", "-U", "resilient", "-d", "resilient",
            "-t", "-A", "-c", "select owner from journal_book where session_id='fx1'"],
            capture_output=True, text=True).stdout.strip()
        if owner_output and owner_output != "null":
            owner = owner_output
            break
        time.sleep(0.5)
    killed_at = time.monotonic()
    try:
        pid_file = v1_admin.pid_file(owner)
        if pid_file.exists():
            os.kill(int(pid_file.read_text().strip()), 9)
    except (OSError, ValueError):
        pass
    while time.monotonic() - killed_at < 30:
        try:
            code, receipt, _ = servers.run_client([
                "place", "--target", f"127.0.0.1:{v1_admin.GATEWAY_PORT}",
                "--session", "fx1", "--side", "SELL", "--price-ticks", "12000",
                "--lots", "100", "--command-id", f"rto-probe/{run_id}/{trial}/{len(probes)}"],
                seller_token, timeout=10)
        except OSError:
            code, receipt = 1, None
        if code == 0 and receipt:
            probes.append(True)
            acknowledged.append(str(receipt.get("command_id")))
            if len(probes) >= 3:
                rto_ms = (time.monotonic() - killed_at) * 1000.0
                break
        else:
            probes.append(False)
        time.sleep(0.2)
    background.wait(timeout=300)
    # RPO is authoritative from the durable journal: every acknowledged command must be present.
    rpo_missing = 0
    missing_ids = []
    if acknowledged:
        quoted = ",".join("'" + item.replace("'", "''") + "'" for item in acknowledged)
        output = subprocess.run([
            "docker", "exec", "rct-journal", "psql", "-U", "resilient", "-d", "resilient", "-t",
            "-A", "-c", "select command_id from journal_command where session_id='fx1' "
                        f"and command_id in ({quoted})"],
            capture_output=True, text=True, timeout=60).stdout
        durable = {line.strip() for line in output.splitlines() if line.strip()}
        missing_ids = [item for item in acknowledged if item not in durable]
        rpo_missing = len(missing_ids)
    return {"trial": trial, "rto_ms": round(rto_ms, 1) if rto_ms else None,
            "rpo_missing": rpo_missing, "missing_command_ids": missing_ids[:10],
            "acknowledged_commands": len(acknowledged), "probes": probes[:3],
            "killed_owner": owner}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("quick", "full"), default="quick")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--skip-failover", action="store_true")
    args = parser.parse_args()
    run_id = args.run_id or f"certify-{now_slug()}"
    run_dir = ROOT / "runs" / run_id
    raw_dir = run_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    if args.profile == "quick":
        steady_rate = 120.0
        steady = [(2, 8), (2, 8), (2, 8)]
        normal = (1, 5)
        failover_load, failover_duration = 60.0, 15
    else:
        steady_rate = 5200.0
        steady = [(120, 600), (120, 600), (120, 600)]
        normal = (60, 300)
        failover_load, failover_duration = 300.0, 60
    manifest = {"schema_version": 1, "run_id": run_id, "profile": args.profile,
                "git_sha": git_sha(), "repository": REPO, "host": host_record(),
                "targets": {"steady_accepted_per_second": 5000,
                            "durable_p99_us": 10000, "matching_p99_us": 5000,
                            "gateway_kafka_p99_us": 15000, "rto_ms": 3000},
                "runs": [], "started_at_epoch_ms": int(time.time() * 1000)}
    try:
        for index, (warmup, duration) in enumerate(steady):
            label = f"steady-{index + 1}"
            require_memory_headroom(f"{label} before stack")
            fresh_stack("fx1")
            require_memory_headroom(f"{label} after stack")
            raw_path = raw_dir / f"{label}.json"
            generator = run_generator(label, steady_rate, warmup, duration, raw_path,
                                      f"certify/{run_id}/{label}",
                                      drain_seconds=30 if args.profile == "quick" else 120,
                                      resolve_max=2000 if args.profile == "quick" else 5000)
            engine = engine_status(leader_port()).get("timings")
            manifest["runs"].append({"label": label, "kind": "steady",
                                     "generator": generator, "engine_timings": engine,
                                     "gateway_kafka": None, "freshness": None})
            print(f"  {label}: accepted {generator['window']['accepted_per_second']}/s "
                  f"durable p99 {generator['histograms']['durable_reply']['p99_us']}us")
        normal_warmup, normal_duration = normal
        fresh_stack("fx1")
        raw_path = raw_dir / "normal.json"
        generator = run_generator("normal",
                                  80.0 if args.profile == "quick" else 2000.0,
                                  normal_warmup, normal_duration, raw_path,
                                  f"certify/{run_id}/normal",
                                  drain_seconds=30 if args.profile == "quick" else 120,
                                  resolve_max=2000 if args.profile == "quick" else 5000)
        manifest["runs"].append({"label": "normal", "kind": "normal", "generator": generator,
                                 "engine_timings": engine_status(leader_port()).get("timings"),
                                 "gateway_kafka": None, "freshness": None})
        trials = []
        if not args.skip_failover:
            fresh_stack("fx1")
            for trial in range(1, 2 if args.profile == "quick" else 4):
                trials.append(failover_trial(run_id, trial, failover_load, failover_duration))
                print(f"  failover-{trial}: rto {trials[-1]['rto_ms']}ms "
                      f"rpo_missing {trials[-1]['rpo_missing']}")
        sys.path.insert(0, str(ROOT / "tests" / "certification"))
        from grader import grade_bundle
        grading = grade_bundle([run for run in manifest["runs"] if run["kind"] == "steady"],
                               [run for run in manifest["runs"] if run["kind"] == "normal"],
                               trials)
        manifest["failover_trials"] = trials
        manifest["grading"] = grading
        manifest["verdict"] = grading["verdict"]
        manifest["finished_at_epoch_ms"] = int(time.time() * 1000)
        (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        latest = ROOT / "runs" / "latest-certify"
        if latest.is_symlink() or latest.exists():
            latest.unlink()
        latest.symlink_to(run_dir.name)
        print(f"certification verdict: {grading['verdict']}")
        print(f"evidence: {run_dir}")
        if grading["verdict"] == "PASS":
            return 0
        return 1 if grading["verdict"] == "FAIL" else 2
    finally:
        v1_admin.stop_host_processes()


if __name__ == "__main__":
    sys.exit(main())
