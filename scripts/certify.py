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
import host_budget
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


RELAY_STATUS_URL = "http://127.0.0.1:7301/status"
PROFILE = "host-class"  # updated from the CLI before any evidence is written
ANALYTICS = False       # start the analytical pipeline for freshness/gateway-to-Kafka evidence


def engine_status(port: int) -> dict:
    return http_json(f"http://127.0.0.1:{port}/v1/status")


def measure_freshness(run_id: str, probes: int = 8) -> dict | None:
    """Measures durable fill to visible ClickHouse result latency with unique probe trades."""
    try:
        if not v1_admin.wait_http(f"http://127.0.0.1:{v1_admin.STREAMS_STATUS_PORT}/status", 5):
            return None
    except Exception:  # noqa: BLE001 - the analytical pipeline is optional here
        return None
    seller = servers.make_token("perf-seller")
    buyer = servers.make_token("perf-buyer")
    # Measure freshness on a caught-up pipeline, not behind the campaign's final backlog.
    try:
        v1_admin.run(["java", "-jar", str(common.RELAY_JAR), "drain"], timeout=180)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            status = v1_admin.http_json(f"http://127.0.0.1:{v1_admin.RELAY_STATUS_PORT}/status")
            if int(status.get("backlog_rows", -1)) == 0:
                break
            time.sleep(0.2)
    except Exception:  # noqa: BLE001 - a missing pipeline returns None below
        pass
    samples: list[float] = []
    for index in range(probes):
        prefix = f"freshness/{run_id}/{index}"
        try:
            code, _, _ = servers.run_client([
                "place", "--target", f"127.0.0.1:{v1_admin.GATEWAY_PORT}",
                "--session", "fx1", "--side", "SELL", "--price-ticks", "12100",
                "--lots", "100", "--command-id", prefix + "/sell",
                "--retry-attempts", "2", "--retry-delay-ms", "100"],
                seller, timeout=20)
            if code != 0:
                continue
            code, receipt, _ = servers.run_client([
                "place", "--target", f"127.0.0.1:{v1_admin.GATEWAY_PORT}",
                "--session", "fx1", "--side", "BUY", "--price-ticks", "12100",
                "--lots", "100", "--command-id", prefix + "/buy",
                "--retry-attempts", "2", "--retry-delay-ms", "100"],
                buyer, timeout=20)
            if code != 0 or not receipt or not receipt.get("execution_ids"):
                continue
            execution_id = str(receipt["execution_ids"][0])
            acknowledged = time.monotonic()
            deadline = acknowledged + 15.0
            visible = None
            while time.monotonic() < deadline:
                count = v1_admin.ch_query(
                    "SELECT count() FROM rct.executions_canonical WHERE execution_id = '"
                    + execution_id.replace("'", "''") + "'").strip()
                if count.splitlines() and count.splitlines()[-1].strip() not in ("", "0"):
                    visible = time.monotonic()
                    break
                time.sleep(0.02)
            if visible is not None:
                samples.append((visible - acknowledged) * 1_000_000.0)
        except (OSError, subprocess.SubprocessError):
            continue
    try:
        v1_admin.run(["java", "-jar", str(common.RELAY_JAR), "drain"], timeout=120)
    except Exception:  # noqa: BLE001 - draining is best effort for the evidence
        pass
    if not samples:
        return None
    ordered = sorted(samples)
    def percentile(ratio: float) -> float:
        index = min(len(ordered) - 1, max(0, int(round(ratio * (len(ordered) - 1)))))
        return round(ordered[index], 1)
    return {"count": len(ordered), "p50_us": percentile(0.50), "p95_us": percentile(0.95),
            "p99_us": percentile(0.99), "max_us": round(ordered[-1], 1),
            "probes": probes, "clock_source": "monotonic ack-to-ClickHouse-visible"}


def gateway_kafka_instrument() -> dict | None:
    """Reads the relay histogram of gateway-ingress to broker-ack latency when the relay is running."""
    try:
        status = http_json(RELAY_STATUS_URL, timeout=5)
    except (OSError, ValueError):
        return None
    instrument = status.get("gateway_kafka")
    if not isinstance(instrument, dict):
        return None
    return instrument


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


def fresh_stack(session: str, analytics: bool = False, max_inflight: int = 4096) -> None:
    """Stops every host process, recreates the namespace and starts a new generation of daemons."""
    v1_admin.stop_host_processes()
    v1_admin.wait_infra(analytics=False)
    env = servers.base_env()
    env["ENGINE_LEASE_SECONDS"] = "1"
    env["ENGINE_TICK_MS"] = "100"
    # A fresh laptop/CI infrastructure volume has no tables yet: migrate before resetting data.
    common.run_engine(["migrate"], env)
    common.hard_reset_session(session)
    v1_admin.start_engines_and_gateway(env)
    v1_admin.stop_process("gateway")
    v1_admin.kill_port(v1_admin.GATEWAY_PORT)
    v1_admin.start_process("gateway", [
        "java", "-jar", str(common.GATEWAY_JAR), "--port", str(v1_admin.GATEWAY_PORT)],
        v1_admin.host_env({
            "GATEWAY_PORT": str(v1_admin.GATEWAY_PORT),
            "ADMISSION_RATE_PER_SEC": "6000",
            "ADMISSION_BURST": "12000",
            "ADMISSION_MAX_INFLIGHT": str(max_inflight),
            # Failover measurements must observe the service, not an 8 s gateway retry window.
            "GATEWAY_RETRY_WINDOW_MS": "800",
            "GATEWAY_DISCOVERY_TTL_MS": "50",
            "ENGINE_ENDPOINTS": ("engine-a=http://127.0.0.1:7101,"
                                 "engine-b=http://127.0.0.1:7102"),
        }))
    servers.wait_port(v1_admin.GATEWAY_PORT, timeout=60)
    if analytics:
        # Each repetition gets a fresh streams application id; reusing one against recreated topics
        # leaves stale consumer-group generations that can stall the analytics pipeline.
        try:
            v1_admin.delete_consumer_groups_matching("rct-certify-")
        except Exception:  # noqa: BLE001 - stale groups are best-effort cleanup
            pass
        v1_admin.reset_analytics(
            application_id=f"rct-certify-{session}-{int(time.time() * 1000)}")
    reset_engine_timings()


def run_generator(label: str, rate: float, warmup: int | None, duration: int | None,
                  out: Path, command_prefix: str, drain_seconds: int = 120,
                  resolve_max: int = 5000, deadline_ms: int = 15000,
                  crossing_every: int = 10) -> dict:
    seller_token = servers.make_token("perf-seller")
    buyer_token = servers.make_token("perf-buyer")
    command = [
        "java", "-Xmx2g", "-jar", str(common.CERTIFY_JAR),
        "--target", f"127.0.0.1:{v1_admin.GATEWAY_PORT}",
        "--session", "fx1",
        "--seller-token", seller_token,
        "--buyer-token", buyer_token,
        "--rate", str(rate),
        "--command-prefix", command_prefix,
        "--label", label,
        "--deadline-ms", str(deadline_ms),
        "--crossing-every", str(crossing_every),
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
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except OSError:
        pass
    return int(host_budget.read_meminfo().get("MemAvailable", 0)) // (1024 * 1024)


def require_memory_headroom(stage: str, minimum_mb: int = 3500) -> None:
    available = available_memory_mb()
    if available < minimum_mb:
        raise RuntimeError(f"{stage}: only {available} MB available, need {minimum_mb} MB; "
                           "refusing to start a run that could trigger the OOM killer")


def trade_reconciliation(generator: dict) -> dict:
    """Compares client receipts with durable trade events (independent of the engine's own hash)."""
    query = ("select count(*) || '|' || coalesce(sum((payload->>'quantity_lots')::bigint), 0) "
             "from journal_event where book_id='EURUSD' and session_id='fx1' "
             "and event_type='TradeExecuted'")
    output = subprocess.run([
        "docker", "exec", "rct-journal", "psql", "-U", "resilient", "-d", "resilient", "-t",
        "-A", "-c", query], capture_output=True, text=True, timeout=60).stdout.strip()
    durable_count, durable_lots = (int(part) for part in output.split("|"))
    counters = generator.get("counters") or {}
    receipt_count = counters.get("receipt_execution_ids", 0)
    receipt_lots = counters.get("receipt_executed_lots", 0)
    return {
        "receipt_execution_ids": receipt_count,
        "journal_trade_events": durable_count,
        "receipt_executed_lots": receipt_lots,
        "journal_trade_lots": durable_lots,
        "execution_count_matches": receipt_count == durable_count,
        "executed_lots_matches": receipt_lots == durable_lots,
        "matches": receipt_count == durable_count and receipt_lots == durable_lots,
    }


def host_record() -> dict:
    cpu = ""
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        cpu = platform.processor() or os.environ.get("PROCESSOR_IDENTIFIER", "") or "unknown"
    try:
        total_ram = int(host_budget.read_meminfo()["MemTotal"])
    except (OSError, KeyError, ValueError):
        total_ram = 0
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
    host_class = ("designated-performance-host" if PROFILE == "performance"
                  else "declared-host-class")
    return {
        "hostname": host_class,
        "host_class": host_class,
        "cpu_model": cpu,
        "cpu_count": os.cpu_count(),
        "memory_total_bytes": total_ram,
        "kernel": platform.release(),
        "machine": platform.machine(),
        "filesystem": {"total_bytes": free.total, "free_bytes": free.free},
        "java_version": (subprocess.run(["java", "-version"], capture_output=True, text=True)
                         .stderr.splitlines() or ["unknown"])[0],
        "docker_version": subprocess.run(["docker", "--version"], capture_output=True,
                                         text=True).stdout.strip(),
        "database_settings": database,
    }


def failover_trial(run_id: str, trial: int, load_rate: float, duration: int) -> dict:
    """Kills the active writer under background load and measures RTO and RPO."""
    seller_token = servers.make_token("perf-seller")
    background = subprocess.Popen([
        "java", "-Xmx2g", "-jar", str(common.CERTIFY_JAR),
        "--target", f"127.0.0.1:{v1_admin.GATEWAY_PORT}", "--session", "fx1",
        "--seller-token", seller_token, "--buyer-token", servers.make_token("perf-buyer"),
        "--rate", str(load_rate), "--warmup-seconds", "3", "--duration-seconds",
        str(duration), "--command-prefix", f"failover/{run_id}/{trial}",
        "--label", f"failover-{trial}",
        "--out", str(ROOT / "runs" / run_id / "raw" / f"failover-{trial}.json")],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(10)
    acknowledged: list[str] = []
    probes: list[bool] = []
    probe_timeline = []
    probe_durations: list[float] = []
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
    def fence_state() -> tuple[str, int]:
        output = subprocess.run([
            "docker", "exec", "rct-journal", "psql", "-U", "resilient", "-d", "resilient",
            "-t", "-A", "-c", "select owner || '|' || epoch from journal_book "
                              "where session_id='fx1'"],
            capture_output=True, text=True, timeout=60).stdout.strip()
        try:
            fence_owner, fence_epoch = output.split("|")
            return fence_owner, int(fence_epoch)
        except (ValueError, IndexError):
            return "unknown", 0

    fence_owner_before, fence_epoch_before = fence_state()
    killed_epoch_ms = int(time.time() * 1000)
    killed_at = time.monotonic()
    killed_pid = None
    try:
        pid_file = v1_admin.pid_file(owner)
        if pid_file.exists():
            killed_pid = int(pid_file.read_text().strip())
            os.kill(killed_pid, 9)
    except (OSError, ValueError):
        killed_pid = None
    probe_opts = ["-XX:TieredStopAtLevel=1", "-XX:+UseSerialGC", "-Xms64m", "-Xmx256m"]
    probe_processes = []
    try:
        for probe_index in range(2):
            probe_processes.append(subprocess.Popen([
                "java", *probe_opts, "-jar", str(common.CERTIFY_JAR), "--probe",
                "--target", f"127.0.0.1:{v1_admin.GATEWAY_PORT}", "--session", "fx1",
                "--token", seller_token, "--interval-ms", "100", "--deadline-seconds", "10",
                "--command-prefix", f"rto-probe/{run_id}/{trial}/{probe_index}"],
                cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                bufsize=1))
        def process_alive(pid: int) -> bool:
            try:
                with open(f"/proc/{pid}/stat", encoding="utf-8") as handle:
                    return handle.read().split()[2] != "Z"
            except FileNotFoundError:
                return False

        if killed_pid is not None:
            try:
                os.waitpid(killed_pid, os.WNOHANG)
            except (ChildProcessError, OSError):
                pass
            if process_alive(killed_pid):
                raise RuntimeError(f"writer process {killed_pid} survived the kill")
        promoted_owner, promoted_epoch = None, None
        promotion_deadline = time.monotonic() + 8
        while time.monotonic() < promotion_deadline:
            candidate_owner, candidate_epoch = fence_state()
            if (candidate_owner not in ("unknown", fence_owner_before)
                    and candidate_epoch != fence_epoch_before):
                promoted_owner, promoted_epoch = candidate_owner, candidate_epoch
                break
            time.sleep(0.1)
        if promoted_owner is None:
            raise RuntimeError(
                f"no leadership promotion witnessed after killing {fence_owner_before} "
                f"epoch {fence_epoch_before}")
        attempts_by_probe: list[list[dict]] = [[] for _ in probe_processes]
        import threading
        def collect(index: int, process: subprocess.Popen) -> None:
            for line in process.stdout:
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if record.get("event") == "probe_attempt":
                    attempts_by_probe[index].append(record)
        readers = [threading.Thread(target=collect, args=(index, process), daemon=True)
                   for index, process in enumerate(probe_processes)]
        for reader in readers:
            reader.start()
        for process in probe_processes:
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
        for reader in readers:
            reader.join(timeout=5)
        best_rto = None
        best_attempts: list[dict] = []
        for attempts in attempts_by_probe:
            for index in range(0, max(0, len(attempts) - 2)):
                window = attempts[index:index + 3]
                if all(item.get("ok") and item.get("outcome") == "COMMAND_OUTCOME_ACCEPTED"
                       for item in window):
                    candidate = window[0]["at_epoch_ms"] - killed_epoch_ms
                    if candidate >= 0 and (best_rto is None or candidate < best_rto):
                        best_rto = candidate
                        best_attempts = window
                    break
        for attempt in best_attempts:
            acknowledged.append(str(attempt.get("command_id")))
        probes = [True, True, True] if best_rto is not None else []
        probe_timeline = [
            {"at_ms": record.get("at_epoch_ms", 0) - killed_epoch_ms,
             "ok": bool(record.get("ok")), "code": record.get("code"),
             "outcome": record.get("outcome")}
            for attempts in attempts_by_probe for record in attempts[:12]]
        if best_rto is not None:
            rto_ms = float(best_rto)
    finally:
        for process in probe_processes:
            if process.poll() is None:
                process.kill()
        if background.poll() is None:
            background.kill()
        try:
            background.wait(timeout=30)
        except subprocess.TimeoutExpired:
            background.kill()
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
            "probe_timeline": probe_timeline[:25],
            "probe_durations_ms": [round(value, 1) for value in probe_durations[:5]],
            "killed_owner": owner,
            "fence_before": {"owner": fence_owner_before, "epoch": fence_epoch_before},
            "promoted_fence": {"owner": promoted_owner, "epoch": promoted_epoch},
            "killed_pid": killed_pid}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("quick", "host-class", "performance"),
                        default="host-class")
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--skip-failover", action="store_true")
    parser.add_argument("--analytics", action="store_true",
                        help="start relay/streams/sentinel for freshness and gateway-to-Kafka evidence")
    args = parser.parse_args()
    global ANALYTICS
    PROFILE = args.profile
    ANALYTICS = args.analytics or args.profile == "performance"
    run_id = args.run_id or f"certify-{now_slug()}"
    run_dir = ROOT / "runs" / run_id
    raw_dir = run_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    if args.profile == "quick":
        steady_rate = 120.0
        steady = [(2, 8), (2, 8), (2, 8)]
        normal = (1, 5)
        burst = (500.0, 5)
        failover_load, failover_duration = 60.0, 15
        crossing_every = 2
        target_profile = "host-class"
    elif args.profile == "host-class":
        steady_rate = 1200.0
        steady = [(120, 600), (120, 600), (120, 600)]
        normal = (60, 300)
        burst = (10000.0, 30)
        failover_load, failover_duration = 300.0, 60
        crossing_every = 2
        target_profile = "host-class"
    else:
        steady_rate = 5200.0
        steady = [(120, 600), (120, 600), (120, 600)]
        normal = (60, 300)
        burst = (10000.0, 30)
        failover_load, failover_duration = 300.0, 60
        crossing_every = 2
        target_profile = "performance"
    sys.path.insert(0, str(ROOT / "tests" / "certification"))
    from grader import TARGET_PROFILES, grade_bundle
    targets = TARGET_PROFILES[target_profile]
    manifest = {"schema_version": 1, "run_id": run_id, "profile": args.profile,
                "target_profile": target_profile, "git_sha": git_sha(), "repository": REPO,
                "host": host_record(), "targets": targets,
                "traffic": {"steady_offered_rate_per_second": steady_rate,
                            "crossing_every": crossing_every,
                            "normal_offered_rate_per_second":
                                80.0 if args.profile == "quick" else 2000.0,
                            "burst_offered_rate_per_second": burst[0]},
                "runs": [], "started_at_epoch_ms": int(time.time() * 1000)}

    def replay_check(label: str) -> dict:
        """Quiesces the writer and verifies the committed journal replays to the fence hash."""
        time.sleep(3)
        result = common.run_engine(["replay", "--session", "fx1"], servers.base_env(),
                                   expected_exit=None)
        lines = [line for line in (result.stdout or "").splitlines() if line.strip()]
        parsed: dict = {}
        for line in reversed(lines):
            try:
                parsed = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
        parsed["exit_code"] = result.returncode
        print(f"  {label}: replay {parsed.get('status')} "
              f"seq={parsed.get('last_sequence')}", flush=True)
        return parsed

    try:
        for index, (warmup, duration) in enumerate(steady):
            label = f"steady-{index + 1}"
            require_memory_headroom(f"{label} before stack")
            fresh_stack("fx1", analytics=ANALYTICS)
            require_memory_headroom(f"{label} after stack")
            raw_path = raw_dir / f"{label}.json"
            generator = run_generator(label, steady_rate, warmup, duration, raw_path,
                                      f"certify/{run_id}/{label}",
                                      drain_seconds=30 if args.profile == "quick" else 120,
                                      resolve_max=2000 if args.profile == "quick" else 5000,
                                      deadline_ms=15000,
                                      crossing_every=crossing_every)
            leader = engine_status(leader_port())
            replay = replay_check(label)
            reconciliation = trade_reconciliation(generator)
            print(f"  {label}: trade reconciliation "
                  f"{'OK' if reconciliation['matches'] else 'MISMATCH'} "
                  f"(receipts {reconciliation['receipt_execution_ids']} ids / "
                  f"{reconciliation['receipt_executed_lots']} lots vs journal "
                  f"{reconciliation['journal_trade_events']} / "
                  f"{reconciliation['journal_trade_lots']})", flush=True)
            gateway_kafka = gateway_kafka_instrument()
            freshness = measure_freshness(run_id + f"-steady-{index}") if ANALYTICS else None
            if freshness is not None:
                print(f"  {label}: report freshness p50 {freshness['p50_us'] / 1000:.1f} ms "
                      f"p95 {freshness['p95_us'] / 1000:.1f} ms "
                      f"p99 {freshness['p99_us'] / 1000:.1f} ms "
                      f"({freshness['count']} probes)", flush=True)
            manifest["runs"].append({"label": label, "kind": "steady",
                                     "generator": generator,
                                     "engine_timings": leader.get("timings"),
                                     "gateway_kafka": gateway_kafka,
                                     "engine_batch": {
                                         "size_limit": (leader.get("timings") or {})
                                             .get("batch_size_limit"),
                                         "dwell_micros": (leader.get("timings") or {})
                                             .get("batch_dwell_micros"),
                                         "queue_capacity": (leader.get("timings") or {})
                                             .get("queue_capacity")},
                                     "replay": replay,
                                     "trade_reconciliation": reconciliation,
                                     "freshness": freshness})
            print(f"  {label}: accepted {generator['window']['accepted_per_second']}/s "
                  f"durable p99 {generator['histograms']['durable_reply']['p99_us']}us",
                  flush=True)

        normal_warmup, normal_duration = normal
        require_memory_headroom("normal")
        fresh_stack("fx1", analytics=ANALYTICS)
        raw_path = raw_dir / "normal.json"
        generator = run_generator("normal",
                                  80.0 if args.profile == "quick" else 2000.0,
                                  normal_warmup, normal_duration, raw_path,
                                  f"certify/{run_id}/normal",
                                  drain_seconds=30 if args.profile == "quick" else 120,
                                  resolve_max=2000 if args.profile == "quick" else 5000,
                                  deadline_ms=15000,
                                  crossing_every=crossing_every)
        manifest["runs"].append({"label": "normal", "kind": "normal", "generator": generator,
                                 "engine_timings": engine_status(leader_port()).get("timings"),
                                 "replay": replay_check("normal"),
                                 "gateway_kafka": None, "freshness": None})

        burst_rate, burst_duration = burst
        require_memory_headroom("burst")
        fresh_stack("fx1", analytics=ANALYTICS)
        burst_raw = raw_dir / "burst.json"
        burst_generator = run_generator("burst", burst_rate, 0, burst_duration, burst_raw,
                                        f"certify/{run_id}/burst",
                                        drain_seconds=30 if args.profile == "quick" else 120,
                                        resolve_max=2000 if args.profile == "quick" else 5000,
                                        deadline_ms=15000, crossing_every=crossing_every)
        manifest["burst"] = {"generator": burst_generator, "replay": replay_check("burst")}
        print(f"  burst: accepted {burst_generator['window']['accepted_per_second']}/s "
              f"refusals {burst_generator['counters']['capacity_rejections']}", flush=True)

        trials = []
        if not args.skip_failover:
            require_memory_headroom("failover")
            for trial in range(1, 2 if args.profile == "quick" else 4):
                fresh_stack("fx1")
                try:
                    record = failover_trial(run_id, trial, failover_load, failover_duration)
                except Exception as error:  # noqa: BLE001 - a single trial never aborts the bundle
                    record = {"trial": trial, "rto_ms": None, "rpo_missing": None,
                              "probes": [], "driver_error": str(error)[:600]}
                trials.append(record)
                print(f"  failover-{trial}: rto {record.get('rto_ms')}ms "
                      f"rpo_missing {record.get('rpo_missing')}", flush=True)
        grading = grade_bundle([run for run in manifest["runs"] if run["kind"] == "steady"],
                               [run for run in manifest["runs"] if run["kind"] == "normal"],
                               trials, target_profile)
        manifest["failover_trials"] = trials
        manifest["grading"] = grading
        manifest["verdict"] = grading["verdict"]
        manifest["finished_at_epoch_ms"] = int(time.time() * 1000)
        (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        latest = ROOT / "runs" / "latest-certify"
        if latest.is_symlink() or latest.exists():
            latest.unlink()
        try:
            latest.symlink_to(run_dir.name)
        except (OSError, NotImplementedError):
            # Windows without developer mode cannot create symlinks; keep a plain pointer file.
            latest.write_text(run_dir.name + "\n", encoding="utf-8")
        print(f"certification verdict: {grading['verdict']}")
        print(f"evidence: {run_dir}")
        if grading["verdict"] == "PASS":
            return 0
        return 1 if grading["verdict"] == "FAIL" else 2
    except Exception as error:  # noqa: BLE001 - archive partial evidence instead of crashing
        import traceback
        traceback.print_exc()
        manifest["driver_error"] = str(error)[:1000]
        manifest["verdict"] = "BLOCKED"
        manifest["finished_at_epoch_ms"] = int(time.time() * 1000)
        try:
            (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        finally:
            print(f"  driver error: {manifest['driver_error']}")
            print(f"evidence: {run_dir}")
        return 2
    finally:
        v1_admin.stop_host_processes()


if __name__ == "__main__":
    sys.exit(main())
