#!/usr/bin/env python3
"""Shared helpers for the demo, verification and failure-matrix drivers."""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "runs"
ENGINE_JAR = ROOT / "services" / "engine" / "target" / "resilient-engine.jar"
CONSOLE_JAR = ROOT / "services" / "console" / "target" / "resilient-console.jar"
ORACLE_JAR = ROOT / "tests" / "oracle" / "target" / "resilient-oracle.jar"
VERIFIER = ROOT / "tests" / "verification" / "verifier.py"
FIXTURES = ROOT / "fixtures"

DEFAULT_URL = "jdbc:postgresql://127.0.0.1:55432/resilient"
DEFAULT_USER = "resilient"
DEFAULT_PASSWORD = "resilient-local"


class DriverError(RuntimeError):
    """Raised when an external command fails in a way the driver cannot continue from."""


def git_sha() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT, capture_output=True, text=True, check=True,
        ).stdout.strip()
    except Exception:
        return "unknown"


def engine_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("JOURNAL_URL", DEFAULT_URL)
    env.setdefault("JOURNAL_USER", DEFAULT_USER)
    env.setdefault("JOURNAL_PASSWORD", DEFAULT_PASSWORD)
    env.setdefault("ENGINE_OWNER", "demo-engine")
    env["GIT_SHA"] = git_sha()
    env.pop("FAULT_BARRIER", None)
    env.pop("FAULT_BARRIER_SEQUENCE", None)
    env.pop("FAULT_MARKER_DIR", None)
    if extra:
        env.update(extra)
    return env


def new_run_id(prefix: str = "run") -> str:
    return f"{prefix}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{secrets.token_hex(3)}"


def ensure_built() -> None:
    missing = [str(path.relative_to(ROOT)) for path in (ENGINE_JAR, ORACLE_JAR) if not path.exists()]
    if missing:
        raise DriverError(
            "missing build artifacts: " + ", ".join(missing) + " — run `make build` first"
        )


def run_process(args: list[str], env: dict[str, str], timeout: int = 240) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, cwd=ROOT, capture_output=True, text=True, env=env, timeout=timeout,
    )


def run_engine(args: list[str], env: dict[str, str], expected_exit: int | None = 0,
               timeout: int = 240) -> subprocess.CompletedProcess:
    result = run_process(["java", "-jar", str(ENGINE_JAR), *args], env, timeout=timeout)
    if expected_exit is not None and result.returncode != expected_exit:
        raise DriverError(
            f"engine {' '.join(args[:2])} exited {result.returncode} (expected {expected_exit})\n"
            f"stdout: {result.stdout[-2000:]}\nstderr: {result.stderr[-2000:]}"
        )
    return result


def parse_json_lines(text: str) -> list[dict]:
    values = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            values.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return values


def run_oracle(fixture: Path, out: Path, env: dict[str, str]) -> dict:
    result = run_process(
        ["java", "-jar", str(ORACLE_JAR), "--fixture", str(fixture), "--out", str(out)], env)
    if result.returncode != 0:
        raise DriverError(f"oracle failed for {fixture.name}: {result.stderr[-2000:]}")
    return json.loads(out.read_text())


def run_verifier(fixture: Path, run_dir: Path, out_dir: Path, env: dict[str, str],
                 corrupt: str | None = None) -> tuple[int, dict]:
    out_dir.mkdir(parents=True, exist_ok=True)
    args = [sys.executable, str(VERIFIER), "--fixture", str(fixture), "--run", str(run_dir),
            "--out", str(out_dir)]
    if corrupt:
        args.extend(["--corrupt", corrupt])
    result = run_process(args, env)
    verdict_path = out_dir / "verdict.json"
    verdict = {}
    if verdict_path.exists():
        verdict = json.loads(verdict_path.read_text())
    if result.returncode not in (0, 1, 2):
        raise DriverError(f"verifier crashed for {fixture.name}: {result.stderr[-2000:]}")
    return result.returncode, verdict


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=False) + "\n")


def fixture_path(name: str) -> Path:
    return FIXTURES / name
