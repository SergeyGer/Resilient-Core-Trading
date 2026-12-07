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
GATEWAY_JAR = ROOT / "services" / "gateway" / "target" / "resilient-gateway.jar"
SENTINEL_JAR = ROOT / "services" / "sentinel" / "target" / "resilient-sentinel.jar"
CLIENT_JAR = ROOT / "services" / "client" / "target" / "resilient-client.jar"
ORACLE_JAR = ROOT / "tests" / "oracle" / "target" / "resilient-oracle.jar"
CERTIFY_JAR = ROOT / "tests" / "certify" / "target" / "resilient-certify.jar"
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


AVRO_TRUST_OPTION = "-Dorg.apache.avro.SERIALIZABLE_PACKAGES=com.resilientcore.contracts.avro.v1"
# Co-located certification workloads must never grow an unbounded heap: the declared host has
# 16 GiB total, no swap, and the Kafka/Connect/ClickHouse/Keeper infrastructure alone holds ~3.4 GiB.
DEFAULT_JAVA_HEAP = "-Xmx768m"


def with_java_options(env: dict[str, str]) -> dict[str, str]:
    """Adds the Avro 1.12 class-trust option and a bounded heap to a service environment."""
    existing = env.get("JAVA_TOOL_OPTIONS", "")
    options = [AVRO_TRUST_OPTION]
    if "-Xmx" not in existing:
        options.append(DEFAULT_JAVA_HEAP)
    env["JAVA_TOOL_OPTIONS"] = (existing + " " if existing else "") + " ".join(options)
    return env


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
    return with_java_options(env)


def new_run_id(prefix: str = "run") -> str:
    return f"{prefix}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{secrets.token_hex(3)}"


def ensure_built(require_recovery: bool = False) -> None:
    required = [ENGINE_JAR, ORACLE_JAR]
    if require_recovery:
        required.extend([GATEWAY_JAR, CLIENT_JAR])
    missing = [str(path.relative_to(ROOT)) for path in required if not path.exists()]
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


JOURNAL_CONTAINER = os.environ.get("JOURNAL_CONTAINER", "rct-journal")


def db_sql(statement: str) -> str:
    """Runs one SQL statement against the Compose journal container (disposable demo data)."""
    result = subprocess.run(
        ["docker", "exec", "-e", "PGPASSWORD=" + os.environ.get("JOURNAL_PASSWORD", "resilient-local"),
         JOURNAL_CONTAINER, "psql", "-U", os.environ.get("JOURNAL_USER", "resilient"),
         "-d", "resilient", "-v", "ON_ERROR_STOP=1", "-c", statement],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise DriverError(f"db statement failed: {result.stderr[-1000:]}")
    return result.stdout


def hard_reset_session(session: str) -> None:
    """Deletes one disposable namespace without opening the engine on it."""
    statements = " ".join(
        f"delete from {table} where session_id = '{session}';"
        for table in ("journal_outbox", "journal_event", "journal_command",
                      "journal_snapshot", "reference_limit", "journal_book",
                      "journal_command_identity")
    )
    # Cross-session retained identities are keyed by command, not by the disposable session; a
    # namespace reset must also remove collision inventory entries that mention this session.
    statements += (" delete from journal_command_identity_collision where sessions @> cast('"
                   + '["' + session + '"]' + "' as jsonb);")
    db_sql(statements)


def clear_retained_identities() -> None:
    """Clears retained command-identity rows in a disposable acceptance database.

    Fault and fixture drivers replay the same command IDs in different sessions. The public
    retained-session contract intentionally treats that as a conflict, so disposable test namespaces
    must start from an empty identity namespace. Production data is never touched by release-path
    drivers; they run against the isolated Compose journal.
    """
    db_sql("delete from journal_command_identity; "
           "delete from journal_command_identity_collision;")


def wait_db_ready(timeout: float = 60.0) -> bool:
    """Polls the journal container health after a stop/start trial."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = subprocess.run(
            ["docker", "exec", JOURNAL_CONTAINER, "pg_isready", "-U",
             os.environ.get("JOURNAL_USER", "resilient"), "-d", "resilient"],
            capture_output=True, text=True,
        )
        if result.returncode == 0:
            return True
        time.sleep(0.1)
    return False


def engine_version() -> str:
    """Reads the release version compiled into the domain module."""
    try:
        text = (ROOT / "services/domain/src/main/java/com/resilientcore/domain/Version.java").read_text()
        match = __import__("re").search(r'VERSION\s*=\s*"([^"]+)"', text)
        return match.group(1) if match else "unknown"
    except OSError:
        return "unknown"
