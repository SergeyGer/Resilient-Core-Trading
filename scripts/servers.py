#!/usr/bin/env python3
"""Process manager and helpers for the v0.2 recovery environment.

Engine daemons and the gateway are host processes that share the Compose-managed PostgreSQL
journal. The manager keeps their logs, exposes start/stop/pause/resume and waits for readiness.
"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINE_JAR = ROOT / "services" / "engine" / "target" / "resilient-engine.jar"
GATEWAY_JAR = ROOT / "services" / "gateway" / "target" / "resilient-gateway.jar"
CLIENT_JAR = ROOT / "services" / "client" / "target" / "resilient-client.jar"
MAKE_TOKEN = ROOT / "scripts" / "make_token.py"

DEFAULT_JWT_SECRET = "local-development-secret"


def base_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("JOURNAL_URL", "jdbc:postgresql://127.0.0.1:55432/resilient")
    env.setdefault("JOURNAL_USER", "resilient")
    env.setdefault("JOURNAL_PASSWORD", "resilient-local")
    env.setdefault("LOCAL_JWT_SECRET", DEFAULT_JWT_SECRET)
    env.pop("FAULT_BARRIER", None)
    env.pop("FAULT_BARRIER_SEQUENCE", None)
    env.pop("FAULT_MARKER_DIR", None)
    if extra:
        env.update(extra)
    return env


class ServerProcess:
    """A supervised child process with a log file and a process group."""

    def __init__(self, name: str, args: list[str], env: dict[str, str], log_path: Path) -> None:
        self.name = name
        self.log_path = log_path
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log = open(log_path, "ab", buffering=0)
        self._log.write(f"\n===== start {name} {' '.join(args)} =====\n".encode())
        self.proc = subprocess.Popen(
            args, cwd=str(ROOT), env=env, stdout=self._log, stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    def pid(self) -> int:
        return self.proc.pid

    def alive(self) -> bool:
        return self.proc.poll() is None

    def returncode(self) -> int | None:
        return self.proc.poll()

    def wait(self, timeout: float) -> int | None:
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None

    def stop(self, sig: int = signal.SIGTERM, timeout: float = 8.0) -> None:
        if self.proc.poll() is None:
            try:
                os.killpg(os.getpgid(self.proc.pid), sig)
            except ProcessLookupError:
                pass
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        self._log.close()

    def kill(self) -> None:
        self.stop(signal.SIGKILL, timeout=3.0)

    def pause(self) -> None:
        os.killpg(os.getpgid(self.proc.pid), signal.SIGSTOP)

    def resume(self) -> None:
        os.killpg(os.getpgid(self.proc.pid), signal.SIGCONT)

    def log_text(self) -> str:
        try:
            return self.log_path.read_text(errors="replace")
        except OSError:
            return ""


def start_engine(owner: str, port: int, log_dir: Path, *, session: str = "fx1",
                 lease_seconds: int = 2, tick_ms: int = 150,
                 fault_barrier: str | None = None, fault_sequence: int | None = None,
                 marker_dir: Path | None = None, extra_env: dict[str, str] | None = None) -> ServerProcess:
    env = base_env({"ENGINE_OWNER": owner, "SESSION_ID": session})
    if fault_barrier:
        env["FAULT_BARRIER"] = fault_barrier
    if fault_sequence is not None:
        env["FAULT_BARRIER_SEQUENCE"] = str(fault_sequence)
    if marker_dir is not None:
        env["FAULT_MARKER_DIR"] = str(marker_dir)
    if extra_env:
        env.update(extra_env)
    args = [
        "java", "-cp", str(ENGINE_JAR), "com.resilientcore.engine.daemon.EngineDaemon",
        "--owner", owner, "--port", str(port), "--session", session,
        "--lease-seconds", str(lease_seconds), "--tick-ms", str(tick_ms),
    ]
    return ServerProcess(owner, args, env, log_dir / f"{owner}.log")


def start_gateway(port: int, log_dir: Path, *, session: str = "fx1",
                  endpoints: str = "engine-a=http://127.0.0.1:7101,engine-b=http://127.0.0.1:7102",
                  retry_window_ms: int = 8000,
                  extra_env: dict[str, str] | None = None) -> ServerProcess:
    env = base_env(extra_env)
    env["SESSION_ID"] = session
    env["ENGINE_ENDPOINTS"] = endpoints
    env["GATEWAY_RETRY_WINDOW_MS"] = str(retry_window_ms)
    env["GATEWAY_PORT"] = str(port)
    args = ["java", "-jar", str(GATEWAY_JAR), "--port", str(port), "--session", session]
    return ServerProcess("gateway", args, env, log_dir / "gateway.log")


def tcp_open(port: int, host: str = "127.0.0.1", timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_port(port: int, timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if tcp_open(port):
            return True
        time.sleep(0.05)
    return False


def http_get(url: str, timeout: float = 2.0) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read())


def engine_status(port: int) -> dict:
    return http_get(f"http://127.0.0.1:{port}/v1/status")


def wait_engine_role(port: int, role: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        try:
            last = engine_status(port)
            if last.get("role") == role:
                return last
        except OSError:
            pass
        time.sleep(0.05)
    raise RuntimeError(f"engine on port {port} did not become {role}: {last}")


def wait_leader_ready(port: int, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        try:
            last = engine_status(port)
            if last.get("role") == "LEADER" and last.get("ready"):
                return last
        except OSError:
            pass
        time.sleep(0.05)
    raise RuntimeError(f"engine on port {port} did not become a ready leader: {last}")


def wait_any_leader(ports: list[int], timeout: float = 30.0) -> tuple[int, dict]:
    """Waits until one of the engines holds the ready write lease and returns (port, status)."""
    deadline = time.monotonic() + timeout
    last: dict[int, dict] = {}
    while time.monotonic() < deadline:
        for port in ports:
            try:
                status = engine_status(port)
            except OSError:
                continue
            last[port] = status
            if status.get("role") == "LEADER" and status.get("ready"):
                return port, status
        time.sleep(0.05)
    raise RuntimeError(f"no engine became a ready leader: {last}")


def wait_engine_role(port: int, role: str, timeout: float = 30.0) -> dict:
    """Waits for a specific role on one engine port (used by promotion assertions)."""
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        try:
            last = engine_status(port)
            if last.get("role") == role:
                return last
        except OSError:
            pass
        time.sleep(0.05)
    raise RuntimeError(f"engine on port {port} did not become {role}: {last}")


def make_token(client: str, role: str = "trader", secret: str = DEFAULT_JWT_SECRET,
               exp_seconds: int = 3600) -> str:
    import subprocess as sp
    result = sp.run(
        [sys.executable, str(MAKE_TOKEN), "--client", client, "--role", role,
         "--secret", secret, "--exp-seconds", str(exp_seconds)],
        capture_output=True, text=True, check=True,
    )
    return result.stdout.strip()


def run_client(args: list[str], token: str, timeout: float = 120.0,
               java_opts: list[str] | None = None) -> tuple[int, dict | None, str]:
    result = subprocess.run(
        ["java", *(java_opts or []), "-jar", str(CLIENT_JAR), *args, "--token", token],
        cwd=str(ROOT), capture_output=True, text=True, timeout=timeout,
    )
    output = None
    for line in reversed(result.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                output = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    return result.returncode, output, result.stderr


def stop_all(processes: list[ServerProcess]) -> None:
    for process in reversed(processes):
        try:
            process.stop()
        except Exception:
            try:
                process.kill()
            except Exception:
                pass
