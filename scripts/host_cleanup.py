#!/usr/bin/env python3
"""Remove stale host processes from previous certification/demo campaigns and free journal connections.

The certification campaigns and recording walkthroughs start engines, gateways, relay, streams,
sentinel and console as host Java processes. A runner workspace or an interrupted run can leave
processes alive that keep PostgreSQL connections and ports; this script lists the project processes,
optionally terminates them and, after they are gone, terminates leftover journal backend sessions.
Only command lines that clearly belong to this repository are touched.

Usage:
    python scripts/host_cleanup.py            # dry run: list matching processes
    python scripts/host_cleanup.py --apply    # terminate them and free journal backends
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SYS_PATH = str(Path(__file__).resolve().parent)
sys.path.insert(0, SYS_PATH)
import v1_admin  # noqa: E402

PATTERNS = (
    "com.resilientcore",
    "resilient-engine.jar",
    "resilient-gateway.jar",
    "resilient-console.jar",
    "resilient-relay.jar",
    "resilient-streams.jar",
    "resilient-sentinel.jar",
    "resilient-certify.jar",
    "resilient-client.jar",
    "rct-performance",
)


def windows_java_processes() -> list[tuple[int, str]]:
    """Lists java.exe processes via PowerShell/CIM (wmic is absent on current Windows 11)."""
    try:
        result = subprocess.run(
            ["wmic", "process", "where", "name='java.exe'", "get",
             "ProcessId,CommandLine", "/format:csv"],
            capture_output=True, text=True, timeout=120, errors="replace")
        if result.returncode == 0 and result.stdout.strip():
            rows = []
            for line in result.stdout.splitlines():
                if not line.strip() or line.startswith("Node,"):
                    continue
                parts = line.rsplit(",", 2)
                if len(parts) < 3 or not parts[2].strip().isdigit():
                    continue
                rows.append((int(parts[2].strip()), parts[0]))
            if rows:
                return rows
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        pass
    script = ("Get-CimInstance Win32_Process -Filter \"name='java.exe'\" | "
              "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress")
    try:
        result = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                                capture_output=True, text=True, timeout=120, errors="replace")
        raw = (result.stdout or "").strip()
        if not raw:
            return []
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        rows = []
        for item in data:
            pid = item.get("ProcessId")
            command = item.get("CommandLine") or ""
            if isinstance(pid, int) and command:
                rows.append((pid, command))
        return rows
    except (FileNotFoundError, OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return []


def java_processes() -> list[tuple[int, str]]:
    system = platform.system()
    processes: list[tuple[int, str]] = []
    if system == "Windows":
        processes.extend(windows_java_processes())
    else:
        result = subprocess.run(["ps", "-eo", "pid=,args="], capture_output=True, text=True,
                                timeout=60)
        for line in (result.stdout or "").splitlines():
            line = line.strip()
            match = re.match(r"(\d+)\s+(.*)", line)
            if match:
                processes.append((int(match.group(1)), match.group(2)))
    return [(pid, command) for pid, command in processes
            if pid != os.getpid()
            and "host_cleanup.py" not in command
            and any(pattern in command for pattern in PATTERNS)]


def kill(pid: int) -> tuple[bool, str]:
    if platform.system() == "Windows":
        result = subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                                capture_output=True, text=True, timeout=60)
    else:
        result = subprocess.run(["kill", "-9", str(pid)], capture_output=True, text=True,
                                timeout=60)
    return result.returncode == 0, (result.stdout or result.stderr).strip()


def journal_connections() -> dict:
    try:
        total = int(v1_admin.ch_query if False else subprocess.run(
            ["docker", "exec", "rct-journal", "psql", "-U", "resilient", "-d", "resilient",
             "-t", "-A", "-c",
             "select count(*) from pg_stat_activity where datname = 'resilient'"],
            capture_output=True, text=True, timeout=60).stdout.strip() or "0")
        maximum = int(subprocess.run(
            ["docker", "exec", "rct-journal", "psql", "-U", "resilient", "-d", "resilient",
             "-t", "-A", "-c", "show max_connections"],
            capture_output=True, text=True, timeout=60).stdout.strip() or "0")
        return {"connections": total, "max_connections": maximum}
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {"error": str(error)}


def terminate_journal_backends() -> int:
    try:
        result = subprocess.run(
        ["docker", "exec", "rct-journal", "psql", "-U", "resilient", "-d", "resilient",
         "-t", "-A", "-c",
         "select count(pg_terminate_backend(pid)) from pg_stat_activity "
         "where datname = 'resilient' and pid <> pg_backend_pid()"],
            capture_output=True, text=True, timeout=120)
        return int((result.stdout or "0").strip().splitlines()[0])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true",
                        help="terminate the listed processes and free journal backends")
    args = parser.parse_args()
    processes = java_processes()
    print(json.dumps({"matching_processes": len(processes),
                      "processes": [{"pid": pid, "command": command[:160]}
                                    for pid, command in processes],
                      "journal": journal_connections()}, indent=2))
    if not args.apply:
        print("dry run: pass --apply to terminate these project processes")
        return 0
    terminated = 0
    for pid, command in processes:
        okay, detail = kill(pid)
        terminated += 1 if okay else 0
        print(f"{'killed' if okay else 'failed'} {pid}: {detail[:120]}")
    freed = terminate_journal_backends()
    print(json.dumps({"terminated": terminated, "journal_backends_terminated": freed,
                      "journal": journal_connections()}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
