#!/usr/bin/env python3
"""Kafka Connect connector management for the v1.0 analytical profile."""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONNECTOR_DIR = ROOT / "deploy" / "connectors"
CONNECT_URL = "http://127.0.0.1:18083"


class ConnectError(RuntimeError):
    pass


def request(method: str, path: str, body: dict | None = None, timeout: float = 20.0) -> tuple[int, object]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(CONNECT_URL + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read()
            return response.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = raw.decode(errors="replace")
        return error.code, parsed


def connector_files() -> list[Path]:
    return sorted(CONNECTOR_DIR.glob("*.json"))


def upsert(path: Path) -> str:
    config = json.loads(path.read_text())
    name = config["name"]
    status, existing = request("GET", f"/connectors/{name}")
    if status == 200:
        status, body = request("PUT", f"/connectors/{name}/config", config["config"])
        if status not in (200, 201):
            raise ConnectError(f"cannot update connector {name}: HTTP {status} {body}")
        return f"updated {name}"
    status, body = request("POST", "/connectors", config)
    if status not in (200, 201):
        raise ConnectError(f"cannot create connector {name}: HTTP {status} {body}")
    return f"created {name}"


def wait_running(names: list[str], timeout: float = 120.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        states = {}
        ready = True
        for name in names:
            status, body = request("GET", f"/connectors/{name}/status")
            connector_state = (body or {}).get("connector", {}).get("state", "UNKNOWN")
            tasks = (body or {}).get("tasks", [])
            task_states = [task.get("state", "UNKNOWN") for task in tasks]
            states[name] = {"connector": connector_state, "tasks": task_states}
            if connector_state != "RUNNING" or any(state != "RUNNING" for state in task_states):
                ready = False
        last = states
        if ready:
            return states
        time.sleep(2)
    raise ConnectError(f"connectors did not reach RUNNING: {json.dumps(last)}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Register and inspect Kafka Connect connectors.")
    parser.add_argument("action", choices=["register", "status", "delete"])
    parser.add_argument("--names", default="", help="comma-separated connector names (default: all JSON files)")
    parser.add_argument("--wait", action="store_true", help="wait for RUNNING state after registration")
    args = parser.parse_args()

    files = connector_files()
    names = [name.strip() for name in args.names.split(",") if name.strip()]
    if not names:
        names = [json.loads(path.read_text())["name"] for path in files]

    if args.action == "register":
        for path in files:
            if json.loads(path.read_text())["name"] in names:
                print(upsert(path))
        if args.wait:
            states = wait_running(names)
            print(json.dumps({"connectors": states}, indent=2))
    elif args.action == "status":
        states = {}
        for name in names:
            status, body = request("GET", f"/connectors/{name}/status")
            states[name] = body if status == 200 else {"http_status": status}
        print(json.dumps(states, indent=2))
    else:
        for name in names:
            status, body = request("DELETE", f"/connectors/{name}")
            print(f"deleted {name}: HTTP {status}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
