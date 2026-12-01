#!/usr/bin/env python3
"""Lifecycle manager for the v1.0 analytical stack.

Infrastructure (Kafka KRaft, Schema Registry, ClickHouse, ClickHouse Keeper, Kafka Connect and
the PostgreSQL journal) runs in Compose. The Java relay, Kafka Streams job, engine daemons and
the gRPC gateway run as host processes with PID files and log files under `runs/v1-stack/`.

Commands:
  up      start infrastructure, migrations, relay, streams and the engine/gateway processes
  down    stop host processes and the Compose stack
  reset   recreate the analytical namespace (Kafka topics, ClickHouse tables, connector, streams
          state) for a fresh acceptance run; services are left running
  status  print the current stack status
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import servers  # noqa: E402

ROOT = common.ROOT
COMPOSE_V1 = ROOT / "deploy" / "compose" / "docker-compose.v1.yml"
RELAY_JAR = ROOT / "services" / "relay" / "target" / "resilient-relay.jar"
STREAMS_JAR = ROOT / "services" / "streams" / "target" / "resilient-streams.jar"
STACK_DIR = ROOT / "runs" / "v1-stack"
LOG_DIR = STACK_DIR / "logs"
PID_DIR = STACK_DIR / "pids"
STREAMS_STATE = "/tmp/rct-kafka-streams"
CONNECT_URL = "http://127.0.0.1:18083"
CH_URL = "http://127.0.0.1:8123"

ENGINE_A_PORT = 7101
ENGINE_B_PORT = 7102
GATEWAY_PORT = 7200
RELAY_STATUS_PORT = 7301
STREAMS_STATUS_PORT = 7302

USER_TOPICS = [
    "executions.raw.v1", "executions.canonical.v1", "orders.events.v1", "turnover.v1",
    "alerts.v1", "integrity.alerts.v1", "data_quality.v1", "reference.limits.v1",
    "run.markers.v1", "run.markers.streams.v1",
]
STREAMS_INTERNAL_PREFIX = "rct-analytics-"
CONNECT_TOPICS = ["rct-connect-configs", "rct-connect-offsets", "rct-connect-status"]


# ---------------------------------------------------------------- helpers

def run(args: list[str], check: bool = True, timeout: int = 300, env: dict | None = None,
        cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=str(cwd or ROOT), capture_output=True, text=True,
                          check=check, timeout=timeout, env=env)


def http_json(url: str, method: str = "GET", body: dict | None = None, timeout: float = 10.0) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
        return json.loads(raw) if raw else {}


def wait_http(url: str, timeout: float = 120.0, body: str = "OK") -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.5)
    return False


def ch_query(sql: str) -> str:
    """Runs a ClickHouse SQL statement over the HTTP interface (POST keeps it writable)."""
    request = urllib.request.Request(CH_URL, data=sql.encode("utf-8"), method="POST")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read().decode()
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace")[:400]
        raise RuntimeError(f"clickhouse statement failed ({error.code}): {sql[:80]}: {detail}") from error


def kafka(args: list[str], timeout: int = 60) -> str:
    result = run(["docker", "exec", "rct-kafka", "bash", "-c",
                  " ".join(args)], check=False, timeout=timeout)
    return result.stdout + result.stderr


def compose(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return run(["docker", "compose", "-f", str(COMPOSE_V1), *args], check=check, timeout=900)


# ---------------------------------------------------------------- host processes

def pid_file(name: str) -> Path:
    return PID_DIR / f"{name}.pid"


def start_process(name: str, args: list[str], env: dict[str, str]) -> int:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    PID_DIR.mkdir(parents=True, exist_ok=True)
    log = open(LOG_DIR / f"{name}.log", "ab", buffering=0)
    log.write(f"\n===== start {name} =====\n".encode())
    process = subprocess.Popen(args, cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
                               start_new_session=True)
    pid_file(name).write_text(str(process.pid))
    return process.pid


def stop_process(name: str) -> None:
    path = pid_file(name)
    if not path.exists():
        return
    try:
        pid = int(path.read_text().strip())
    except ValueError:
        path.unlink(missing_ok=True)
        return
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except ProcessLookupError:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except ProcessLookupError:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    path.unlink(missing_ok=True)


def host_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = common.engine_env()
    env.setdefault("KAFKA_BOOTSTRAP_SERVERS", "127.0.0.1:9092")
    env.setdefault("SCHEMA_REGISTRY_URL", "http://127.0.0.1:8081")
    env.setdefault("STREAMS_STATE_DIR", STREAMS_STATE)
    if extra:
        env.update(extra)
    return env


# ---------------------------------------------------------------- compose readiness

def wait_infra(timeout: float = 300.0) -> None:
    deadline = time.monotonic() + timeout
    checks = {
        "kafka": lambda: "Healthy" in compose_ps("rct-kafka"),
        "schema-registry": lambda: wait_http("http://127.0.0.1:8081/subjects", 1),
        "clickhouse": lambda: wait_http(f"{CH_URL}/ping", 1),
        "connect": lambda: wait_http(f"{CONNECT_URL}/", 1),
        "journal": lambda: run(["docker", "exec", "rct-journal", "pg_isready", "-U", "resilient",
                                "-d", "resilient"], check=False).returncode == 0,
    }
    while time.monotonic() < deadline:
        status = {name: check() for name, check in checks.items()}
        if all(status.values()):
            return
        time.sleep(1)
    raise RuntimeError(f"infrastructure not ready: {status}")


def compose_ps(container: str) -> str:
    result = run(["docker", "inspect", "-f", "{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}",
                  container], check=False)
    return result.stdout.strip()


# ---------------------------------------------------------------- lifecycle

def prepare_connect_plugin() -> None:
    plugin_dir = ROOT / "deploy" / "connect" / "plugin"
    if any(plugin_dir.glob("*.jar")):
        return
    run(["bash", str(ROOT / "scripts" / "prepare_connect_plugin.sh")], timeout=600)


def up() -> int:
    ensure_built()
    # The v1 profile owns the journal container; stop the v0.x core profile first if present.
    core = ROOT / "deploy" / "compose" / "docker-compose.core.yml"
    run(["docker", "compose", "-f", str(core), "down"], check=False, timeout=180)
    prepare_connect_plugin()
    compose("up", "-d", "--build", "--wait")
    wait_infra()
    apply_clickhouse_schema()
    env = host_env()
    run(["java", "-jar", str(common.ENGINE_JAR), "migrate"], env=env)
    start_relay(env)
    wait_http(f"http://127.0.0.1:{RELAY_STATUS_PORT}/status", 60)
    run(["java", "-jar", str(RELAY_JAR), "seed-limits"], env=env, timeout=120)
    start_streams(env)
    wait_http(f"http://127.0.0.1:{STREAMS_STATUS_PORT}/status", 90)
    start_engines_and_gateway(env)
    run(["python3", str(ROOT / "scripts" / "connectors.py"), "register", "--wait"], env=env,
        timeout=240)
    print(json.dumps(status(), indent=2))
    return 0


def start_relay(env: dict[str, str]) -> None:
    start_process("relay", ["java", "-jar", str(RELAY_JAR), "run"], env)


def start_streams(env: dict[str, str]) -> None:
    start_process("streams", ["java", "-jar", str(STREAMS_JAR)], env)


def start_engines_and_gateway(env: dict[str, str]) -> None:
    start_process("engine-a", ["java", "-cp", str(common.ENGINE_JAR),
                               "com.resilientcore.engine.daemon.EngineDaemon",
                               "--owner", "engine-a", "--port", str(ENGINE_A_PORT),
                               "--lease-seconds", "2", "--tick-ms", "150"],
                  host_env({"ENGINE_OWNER": "engine-a"}))
    start_process("engine-b", ["java", "-cp", str(common.ENGINE_JAR),
                               "com.resilientcore.engine.daemon.EngineDaemon",
                               "--owner", "engine-b", "--port", str(ENGINE_B_PORT),
                               "--lease-seconds", "2", "--tick-ms", "150"],
                  host_env({"ENGINE_OWNER": "engine-b"}))
    servers.wait_port(ENGINE_A_PORT, timeout=60)
    servers.wait_port(ENGINE_B_PORT, timeout=60)
    servers.wait_any_leader([ENGINE_A_PORT, ENGINE_B_PORT])
    start_process("gateway", ["java", "-jar", str(common.GATEWAY_JAR), "--port", str(GATEWAY_PORT)],
                  host_env({
                      "ENGINE_ENDPOINTS": f"engine-a=http://127.0.0.1:{ENGINE_A_PORT},"
                                          f"engine-b=http://127.0.0.1:{ENGINE_B_PORT}",
                      "GATEWAY_PORT": str(GATEWAY_PORT),
                  }))
    servers.wait_port(GATEWAY_PORT, timeout=60)


def stop_host_processes() -> None:
    for name in ("gateway", "engine-b", "engine-a", "streams", "relay"):
        stop_process(name)


def down() -> int:
    stop_host_processes()
    compose("down", check=False)
    print(json.dumps({"status": "down"}))
    return 0


def apply_clickhouse_schema() -> None:
    """Applies the idempotent ClickHouse schema so existing volumes gain new tables."""
    import re
    script = (ROOT / "deploy" / "clickhouse" / "init.sql").read_text()
    script = re.sub(r"--[^\n]*", "", script)
    for statement in script.split(";"):
        sql = statement.strip()
        if sql:
            ch_query(sql)


def delete_connector(name: str = "analytics-sink") -> None:
    try:
        http_json(f"{CONNECT_URL}/connectors/{name}", method="DELETE")
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise


def delete_topics(prefixes: list[str], timeout: float = 90.0) -> int:
    topics = kafka(["kafka-topics --bootstrap-server localhost:29092 --list"]).split()
    targets = [topic for topic in topics if any(topic.startswith(prefix) for prefix in prefixes)]
    if targets:
        kafka(["kafka-topics --bootstrap-server localhost:29092 --delete --topic "
               + " --topic ".join(targets)])
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = set(kafka(["kafka-topics --bootstrap-server localhost:29092 --list"]).split())
            if not any(topic in remaining for topic in targets):
                break
            time.sleep(1)
    return len(targets)


def delete_consumer_groups(groups: list[str]) -> None:
    for group in groups:
        kafka(["kafka-consumer-groups --bootstrap-server localhost:29092 --delete --group " + group])


def reset_analytics() -> int:
    """Recreates the analytical namespace so an acceptance run starts from zero."""
    steps: list[str] = []
    stop_process("streams")
    stop_process("relay")
    delete_connector()
    steps.append("connector deleted")
    delete_consumer_groups(["rct-analytics", "connect-analytics-sink"])
    steps.append("consumer groups deleted")
    deleted = delete_topics(USER_TOPICS + [STREAMS_INTERNAL_PREFIX])
    steps.append(f"{deleted} kafka topics deleted")
    # Kafka Connect keeps its own state topics; recreate the worker so they are rebuilt cleanly.
    run(["docker", "compose", "-f", str(COMPOSE_V1), "stop", "connect"], check=False, timeout=180)
    kafka(["kafka-topics --bootstrap-server localhost:29092 --delete --topic " + " --topic ".join(CONNECT_TOPICS)])
    delete_topics(CONNECT_TOPICS)
    steps.append("connect state topics deleted")
    run(["docker", "compose", "-f", str(COMPOSE_V1), "up", "-d", "--force-recreate", "connect"], timeout=600)
    wait_http(f"{CONNECT_URL}/", 180)
    steps.append("connect restarted")
    apply_clickhouse_schema()
    for table in ("executions_raw", "executions_canonical", "order_events", "turnover", "alerts",
                  "integrity_alerts", "data_quality", "run_markers"):
        print(f"truncating rct.{table}", flush=True)
        ch_query(f"TRUNCATE TABLE rct.{table}")
    steps.append("clickhouse tables truncated")
    streams_state = Path(STREAMS_STATE)
    if streams_state.exists():
        import shutil
        shutil.rmtree(streams_state, ignore_errors=True)
    steps.append("streams local state cleared")
    env = host_env()
    start_relay(env)
    wait_http(f"http://127.0.0.1:{RELAY_STATUS_PORT}/status", 120)
    run(["java", "-jar", str(RELAY_JAR), "seed-limits"], env=env, timeout=120)
    steps.append("relay restarted and limits seeded")
    start_streams(env)
    wait_http(f"http://127.0.0.1:{STREAMS_STATUS_PORT}/status", 120)
    run(["python3", str(ROOT / "scripts" / "connectors.py"), "register", "--wait"], env=env,
        timeout=240)
    steps.append("streams and connector running")
    result = {"status": "reset", "steps": steps}
    print(json.dumps(result, indent=2))
    return 0


def status() -> dict:
    def safe(callable_value):
        try:
            return callable_value()
        except Exception as error:  # noqa: BLE001 - status must never fail the caller
            return f"unavailable: {error}"

    containers = {}
    for container in ("rct-journal", "rct-kafka", "rct-schema-registry", "rct-clickhouse",
                      "rct-clickhouse-keeper", "rct-connect"):
        containers[container] = safe(lambda name=container: compose_ps(name))
    return {
        "containers": containers,
        "relay": safe(lambda: http_json(f"http://127.0.0.1:{RELAY_STATUS_PORT}/status")),
        "streams": safe(lambda: http_json(f"http://127.0.0.1:{STREAMS_STATUS_PORT}/status")),
        "gateway": safe(lambda: servers.engine_status(ENGINE_A_PORT)),
        "connectors": safe(lambda: http_json(f"{CONNECT_URL}/connectors")),
        "clickhouse": safe(lambda: ch_query("SELECT count() FROM rct.executions_canonical").strip()),
    }


def ensure_built() -> None:
    required = [common.ENGINE_JAR, common.GATEWAY_JAR, RELAY_JAR, STREAMS_JAR]
    missing = [str(path.relative_to(ROOT)) for path in required if not path.exists()]
    if missing:
        raise SystemExit("missing build artifacts: " + ", ".join(missing) + " — run `make build`")


def main() -> int:
    parser = argparse.ArgumentParser(description="v1.0 analytical stack manager")
    parser.add_argument("action", choices=["up", "down", "reset", "status"])
    args = parser.parse_args()
    if args.action == "up":
        return up()
    if args.action == "down":
        return down()
    if args.action == "reset":
        return reset_analytics()
    print(json.dumps(status(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
