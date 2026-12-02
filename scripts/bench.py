#!/usr/bin/env python3
"""Benchmark protocol driver for the v1.0 durable client reply path.

The specification declares targets for a named CPU-only reference host. This driver records the
actual measurements on the available acceptance host, the exact measurement boundaries and the
environment, and compares them with the configured targets without claiming reference-host
certification.

Reduced profiles are used so a review can reproduce the run quickly:
  - steady: 10 s warm-up and 60 s measurement at 2,000 offered placements/s,
  - burst: 10 s offered at 5,000 placements/s,
  - the specification profiles (2 min warm-up, 10 min measurement, 5,200/s, three repetitions)
    remain the reference-host procedure.

Exit codes: 0 measurements recorded, 2 BLOCKED when the stack cannot run the protocol.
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
import servers  # noqa: E402
import v1_admin  # noqa: E402

TARGETS = {
    "steady_accepted_per_second": 5_000,
    "internal_matching_p99_ms": 5.0,
    "durable_client_reply_p99_ms": 10.0,
    "gateway_to_kafka_p99_ms": 15.0,
    "failover_rto_ms": 3_000,
}
PROFILES = {
    "steady": {"rate": 2_000, "warmup": 10, "duration": 60, "threads": 16},
    "burst": {"rate": 5_000, "warmup": 2, "duration": 10, "threads": 24},
}
# The binding specification protocol: warm up two minutes, measure ten minutes, repeat three
# times at 5,200 offered placements/s, plus separate 2,000/s normal and 10,000/s burst profiles.
REFERENCE_PROFILES = {
    "steady": {"rate": 5_200, "warmup": 120, "duration": 600, "threads": 64, "repetitions": 3},
    "normal": {"rate": 2_000, "warmup": 30, "duration": 120, "threads": 24, "repetitions": 1},
    "burst": {"rate": 10_000, "warmup": 10, "duration": 30, "threads": 64, "repetitions": 1},
}
SESSION = "fx1"  # the engine daemons own one namespace; bench reuses it on a fresh reset


def cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return "unknown"


def memory_bytes() -> int:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 0


def environment() -> dict:
    import platform
    images = {}
    for container in ("rct-journal", "rct-kafka", "rct-clickhouse", "rct-connect"):
        result = v1_admin.run(["docker", "inspect", "-f", "{{.Config.Image}} {{index .RepoDigests 0}}",
                               container], check=False)
        images[container] = result.stdout.strip()
    return {
        "host_cpu_model": cpu_model(),
        "host_cores": os.cpu_count(),
        "host_memory_bytes": memory_bytes(),
        "host_os": platform.platform(),
        "disk": v1_admin.run(["df", "-h", "/"], check=False).stdout.strip().splitlines()[-1],
        "java": v1_admin.run(["java", "-version"], check=False).stderr.strip().splitlines()[:1],
        "images": images,
        "journal_durability": "synchronous_commit=on, fsync=on (compose command flags)",
        "acceptance_host_certified_as_reference": False,
        "reference_host_note": "the specification requires a separately declared reference host; "
                               "these are actuals on the available acceptance host",
    }


def restart_gateway_high_admission() -> None:
    v1_admin.stop_process("gateway")
    v1_admin.kill_port(v1_admin.GATEWAY_PORT)
    v1_admin.start_process("gateway",
                           ["java", "-jar", str(common.GATEWAY_JAR), "--port", str(v1_admin.GATEWAY_PORT)],
                           v1_admin.host_env({
                               "GATEWAY_PORT": str(v1_admin.GATEWAY_PORT),
                               "ADMISSION_RATE_PER_SEC": "20000",
                               "ADMISSION_BURST": "20000",
                               "ADMISSION_MAX_INFLIGHT": "1024",
                               "ENGINE_ENDPOINTS": "engine-a=http://127.0.0.1:7101,"
                                                   "engine-b=http://127.0.0.1:7102",
                           }))
    servers.wait_port(v1_admin.GATEWAY_PORT, timeout=60)


def run_profile(name: str, profile: dict, token: str, repetition: int = 1) -> dict:
    command = [
        "java", "-jar", str(common.CLIENT_JAR), "bench",
        "--target", f"127.0.0.1:{v1_admin.GATEWAY_PORT}",
        "--token", token, "--session", SESSION,
        "--rate", str(profile["rate"]), "--warmup", str(profile["warmup"]),
        "--duration", str(profile["duration"]), "--threads", str(profile["threads"]),
        "--side", "SELL", "--price-ticks", "12000", "--lots", "100",
        "--command-prefix", f"bench-{name}-r{repetition}",
    ]
    started = time.monotonic()
    result = v1_admin.run(command, check=False, timeout=profile["duration"] + profile["warmup"] + 300)
    elapsed = time.monotonic() - started
    output = {}
    for line in reversed(result.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                output = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    if not output:
        raise RuntimeError(f"profile {name} produced no result: {result.stderr[-500:]}")
    output["driver_elapsed_seconds"] = round(elapsed, 2)
    return output


def drain_relay() -> dict:
    started = time.monotonic()
    result = v1_admin.run(["java", "-jar", str(v1_admin.RELAY_JAR), "drain", "--timeout-ms", "180000"],
                          env=servers.base_env(), check=False, timeout=240)
    drained = {"elapsed_seconds": round(time.monotonic() - started, 2)}
    for line in reversed(result.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                drained.update(json.loads(line))
                break
            except json.JSONDecodeError:
                continue
    return drained


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Durable-reply benchmark driver")
    parser.add_argument("--protocol", default="reduced", choices=["reduced", "reference"],
                        help="reduced profiles (default) or the full specification protocol")
    args = parser.parse_args()
    reference = args.protocol == "reference"
    try:
        common.ensure_built(require_recovery=True)
        v1_admin.ensure_up()
    except Exception as error:  # noqa: BLE001 - a broken stack blocks the protocol
        print(f"BLOCKED: {error}")
        return 2
    run_id = common.new_run_id("bench-reference" if reference else "bench")
    run_dir = common.RUNS / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    env = servers.base_env()
    common.run_engine(["reset", "--session", SESSION], env)
    common.run_engine(["seed", "--session", SESSION, "--fixture",
                       str(common.fixture_path("two_fill.json"))], env)
    try:
        restart_gateway_high_admission()
        token = servers.make_token("bench-load")
        measurements = {}
        print(f"run: {run_id} protocol={args.protocol}")
        active = REFERENCE_PROFILES if reference else PROFILES
        for name, profile in active.items():
            repetitions = int(profile.get("repetitions", 1))
            runs = []
            for repetition in range(1, repetitions + 1):
                print(f"[profile] {name} repetition {repetition}/{repetitions}: {profile}")
                result = run_profile(name, profile, token, repetition)
                runs.append(result)
                print(f"  accepted/s: {result.get('accepted_per_second')}, "
                      f"p99: {result.get('latency', {}).get('p99_ms')} ms, "
                      f"errors: {result.get('errors')}")
            if repetitions == 1:
                measurements[name] = runs[0]
            else:
                measurements[name] = {
                    "repetitions": runs,
                    "accepted_per_second": [run.get("accepted_per_second") for run in runs],
                    "durable_reply_p99_ms": [run.get("latency", {}).get("p99_ms") for run in runs],
                    "errors": [run.get("errors") for run in runs],
                }
        drain = drain_relay()
        print(f"[drain] relay drained in {drain.get('elapsed_seconds')} s")
    finally:
        # Restore the gateway defaults and remove the load namespace from the journal. A stack
        # that is unstable after an overload run must not hide the measured evidence.
        restore_error = None
        try:
            v1_admin.stop_process("gateway")
            v1_admin.kill_port(v1_admin.GATEWAY_PORT)
            common.run_engine(["reset", "--session", SESSION], env, expected_exit=None)
            v1_admin.ensure_up()
        except Exception as error:  # noqa: BLE001 - recorded as part of the evidence
            restore_error = f"{type(error).__name__}: {error}"
            print(f"warning: post-run restore failed: {restore_error}")

    def worst_steady(key: str):
        steady = measurements["steady"]
        if "repetitions" in steady:
            return min(value for value in steady.get(key) or [0])
        return steady.get(key)

    actuals = {
        "steady_accepted_per_second": worst_steady("accepted_per_second"),
        "durable_client_reply_p99_ms": worst_steady("durable_reply_p99_ms"),
        "internal_matching_p99_ms": None,
        "gateway_to_kafka_p99_ms": None,
        "failover_rto_ms": None,
    }
    comparisons = {}
    for key, target in TARGETS.items():
        actual = actuals.get(key)
        comparisons[key] = {
            "target": target,
            "actual": actual,
            "status": "NOT_MEASURED" if actual is None else ("PASS" if (
                actual <= target if key != "steady_accepted_per_second" else actual >= target
            ) else "BELOW_TARGET"),
        }
    manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "git_sha": common.git_sha(),
        "engine_version": common.engine_version(),
        "release_scope": "v1.0 Post-Trade",
        "protocol": args.protocol,
        "profiles": REFERENCE_PROFILES if reference else PROFILES,
        "measurement_boundaries": {
            "steady_accepted_per_second": "unique accepted PlaceLimit receipts divided by the "
                                          "measured interval; retries, rejections and errors counted separately",
            "durable_client_reply_p99_ms": "from the client send until the committed receipt is received",
            "internal_matching_p99_ms": "not instrumented in this run (requires engine-side histograms)",
            "gateway_to_kafka_p99_ms": "not instrumented in this run (requires trace sampling)",
            "failover_rto_ms": "measured by the v0.2 recovery trials, not by this protocol",
        },
        "measurements": measurements,
        "relay_drain": drain,
        "restore_warning": restore_error,
        "environment": environment(),
        "comparisons": comparisons,
        "reproduction": "make bench-v1" if not reference else "python3 scripts/bench.py --protocol reference",
        "verdict": "MEASURED",
    }
    common.write_json(run_dir / "bench-manifest.json", manifest)
    latest = common.RUNS / "latest-bench"
    if reference:
        print("reference protocol results written to the evidence manifest")
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    latest.symlink_to(run_dir.name)
    print(json.dumps(comparisons, indent=2))
    print(f"evidence: {run_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
