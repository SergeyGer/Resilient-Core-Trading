#!/usr/bin/env python3
"""Pre-flight check for the OBS demo recording on the designated performance host.

Verifies the toolchain, Docker Desktop services, built jars, analytical stack health, console
reachability, free disk space, memory and OBS presence, then prints a READY/BLOCKED summary with the
exact command to fix each failed item. Exit codes: 0 READY, 2 BLOCKED.
"""
from __future__ import annotations

import os
import platform
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JARS = [
    "services/engine/target/resilient-engine.jar",
    "services/gateway/target/resilient-gateway.jar",
    "services/client/target/resilient-client.jar",
    "services/console/target/resilient-console.jar",
    "services/relay/target/resilient-relay.jar",
    "services/streams/target/resilient-streams.jar",
    "services/sentinel/target/resilient-sentinel.jar",
]
CONTAINERS = ["rct-journal", "rct-kafka", "rct-schema-registry", "rct-clickhouse",
              "rct-clickhouse-keeper", "rct-connect"]
PORTS = {"journal": 55432, "engine-a": 7101, "engine-b": 7102, "gateway": 7200,
         "relay-status": 7301, "streams-status": 7302, "sentinel-status": 7401,
         "console": 18080, "connect": 18083, "kafka": 29092}
OBS_CANDIDATES = [
    Path(r"C:\Program Files\obs-studio\bin\64bit\obs64.exe"),
    Path(r"C:\Program Files (x86)\obs-studio\bin\64bit\obs64.exe"),
    Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs\obs-studio\bin\64bit\obs64.exe")),
]
TOOL_CANDIDATES = {
    "java": [Path(r"C:\Program Files\Eclipse Adoptium")],
    "mvn": [Path(r"C:\tools"), Path(r"C:\Program Files")],
    "docker": [Path(r"C:\Program Files\Docker\Docker\resources\bin")],
}

def find_windows_tool(name: str) -> Path | None:
    """Finds a tool outside PATH in the standard installed locations (Windows)."""
    executable = "mvn.cmd" if name == "mvn" else (name + ".exe")
    for root in TOOL_CANDIDATES.get(name, []):
        if not root.exists():
            continue
        for candidate in root.glob("**/" + executable):
            if candidate.exists():
                return candidate
    return None


def path_hint() -> list[str]:
    hints = []
    java_home = next((path for path in Path(r"C:\Program Files\Eclipse Adoptium").glob("jdk-*")
                      if path.exists()), None) if Path(r"C:\Program Files\Eclipse Adoptium").exists() else None
    mvn = find_windows_tool("mvn")
    docker = find_windows_tool("docker")
    if java_home:
        hints.append(f'export JAVA_HOME="/c/Program Files/Eclipse Adoptium/{java_home.name}"')
        hints.append('export PATH="$JAVA_HOME/bin:$PATH"')
    if mvn:
        posix = "/c/" + str(mvn.parent).replace("\\", "/").split(":", 1)[-1]
        hints.append(f'export PATH="{posix.rstrip("/")}:$PATH"  # maven')
    if docker:
        posix = "/c/" + str(docker.parent).replace("\\", "/").split(":", 1)[-1]
        hints.append(f'export PATH="{posix.rstrip("/")}:$PATH"  # docker')
    return hints


class Check:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []

    def add(self, name: str, status: str, detail: str) -> None:
        self.rows.append((name, status, detail))

    def ok(self) -> bool:
        return all(status != "BLOCKED" for _, status, _ in self.rows)


def run(command: list[str], timeout: int = 30) -> tuple[int, str]:
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
        return result.returncode, (result.stdout or result.stderr).strip().splitlines()[0]
    except (OSError, subprocess.SubprocessError, IndexError) as error:
        return 127, str(error)


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
        connection.settimeout(0.5)
        return connection.connect_ex(("127.0.0.1", port)) == 0


def http_ok(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError):
        return False


def main() -> int:
    report = Check()
    report.add("operating system", "PASS", f"{platform.system()} {platform.release()}")
    report.add("python", "PASS" if sys.version_info >= (3, 10) else "BLOCKED",
               platform.python_version())
    detected: dict[str, Path] = {}
    for tool, command in (("git", ["git", "--version"]), ("java", ["java", "-version"]),
                          ("maven", ["mvn", "-version"]),
                          ("docker", ["docker", "--version"])):
        code, line = run(command)
        if code != 0:
            candidate = find_windows_tool({"maven": "mvn"}.get(tool, tool))
            if candidate is not None:
                detected[tool] = candidate
                report.add(tool, "WARN", f"found at {candidate} but not on PATH")
                continue
        report.add(tool, "PASS" if code == 0 else "BLOCKED", line)
    code, line = run(["docker", "compose", "version"])
    report.add("docker compose", "PASS" if code == 0 else "BLOCKED", line)
    code, line = run(["docker", "info", "--format", "{{.ServerVersion}}"])
    report.add("docker engine", "PASS" if code == 0 else "BLOCKED",
               "running" if code == 0 else "Docker Desktop is not running")
    for jar in JARS:
        path = ROOT / jar
        report.add(f"built: {Path(jar).name}", "PASS" if path.exists() else "BLOCKED",
                   "present" if path.exists() else "run `make build`")
    for container in CONTAINERS:
        code, line = run(["docker", "inspect", "-f", "{{.State.Health.Status}}", container], 15)
        status = "PASS" if code == 0 and line == "healthy" else "WARN"
        if code != 0:
            status = "BLOCKED"
        report.add(f"container: {container}", status,
                   line if code == 0 else "run `make up-v1`")
    try:
        result = subprocess.run(
            ["docker", "exec", "rct-journal", "psql", "-U", "resilient", "-d", "resilient",
             "-t", "-A", "-c",
             "select count(*), (select setting::int from pg_settings "
             "where name = 'max_connections') from pg_stat_activity where datname = 'resilient'"],
            capture_output=True, text=True, timeout=60)
        connections, maximum = [int(value) for value in result.stdout.strip().split("|")]
        if maximum < 150:
            report.add("journal capacity", "BLOCKED",
                       f"max_connections={maximum}; run `git pull`, then "
                       "`python scripts/v1_admin.py down && python scripts/v1_admin.py up`")
        if connections >= max(10, int(maximum * 0.85)):
            report.add("journal connections", "BLOCKED",
                       f"{connections}/{maximum} used - run `python scripts/host_cleanup.py --apply`")
        elif connections >= int(maximum * 0.6):
            report.add("journal connections", "WARN", f"{connections}/{maximum} used")
        else:
            report.add("journal connections", "PASS", f"{connections}/{maximum} used")
    except (ValueError, OSError, subprocess.SubprocessError):
        report.add("journal connections", "WARN", "journal is not reachable yet")
    essential_ports = {"engine-a", "engine-b", "gateway", "relay-status",
                       "streams-status", "console"}
    for name, port in PORTS.items():
        open_now = port_open(port)
        if open_now:
            report.add(f"port: {name}", "PASS", "listening")
        elif name in essential_ports:
            report.add(f"port: {name}", "BLOCKED",
                       "not listening - run `python scripts/v1_admin.py down` then "
                       "`python scripts/v1_admin.py up`")
        else:
            report.add(f"port: {name}", "WARN", "not listening yet")
    report.add("operator console", "PASS" if http_ok("http://127.0.0.1:18080/") else "WARN",
               "http://127.0.0.1:18080/")
    voiceover = ROOT / "deploy" / "demo" / "voiceover" / "segments.json"
    report.add("voiceover segments", "PASS" if voiceover.exists() else "BLOCKED",
               "generated English narration is present" if voiceover.exists()
               else "run `git pull` - narration is committed under deploy/demo/voiceover")
    obs = next((path for path in OBS_CANDIDATES if path.exists()), None)
    if obs is None and platform.system() == "Windows":
        found = shutil.which("obs64")
        obs = Path(found) if found else None
    report.add("OBS Studio", "PASS" if obs else "WARN",
               str(obs) if obs else "OBS must already be installed and open for recording (user tool)")
    try:
        free_gb = shutil.disk_usage(ROOT).free / (1024 ** 3)
        report.add("free disk", "PASS" if free_gb >= 10 else "BLOCKED",
                   f"{free_gb:.1f} GiB free (need >= 10)")
    except OSError as error:
        report.add("free disk", "WARN", str(error))
    if platform.system() == "Windows":
        try:
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            status = MemoryStatus()
            status.dwLength = ctypes.sizeof(MemoryStatus)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
            free_gib = status.ullAvailPhys / (1024 ** 3)
            report.add("free memory", "PASS" if free_gib >= 8 else "WARN",
                       f"{free_gib:.1f} GiB available")
        except Exception as error:  # noqa: BLE001 - memory is informational
            report.add("free memory", "WARN", str(error))
    print("=" * 78)
    print("DEMO RECORDING PRE-FLIGHT")
    print("=" * 78)
    for name, status, detail in report.rows:
        print(f"[{status:<7}] {name:<34} {detail[:120]}")
    hints = path_hint() if platform.system() == "Windows" and any(
        status == "WARN" for _, status, _ in report.rows) else []
    if hints:
        print("-" * 78)
        print("Run these exports in this shell before the next command:")
        for hint in hints:
            print("  " + hint)
    print("-" * 78)
    if report.ok():
        print("READY: start OBS (F9) and run:")
        print("  python scripts/demo_recording.py --tag v1.4.0 --open-console")
        return 0
    print("BLOCKED: fix the items marked BLOCKED above, then run this check again.")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
