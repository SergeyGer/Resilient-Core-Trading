#!/usr/bin/env python3
"""v1.0 acceptance: the full acceptance trade through the gateway into the analytical projection.

Scenario:
1. fresh analytical namespace, journal session and seeded limits,
2. two sellers and the buyer trade through the gRPC gateway (persisted command IDs),
3. F2 is delivered again at a new Kafka offset,
4. a terminal marker is published and the run is cut when the marker, the canonical fills,
   turnover and alerts are all visible in ClickHouse,
5. the journal export is verified by the independent core verifier and the projection is verified
   independently against the golden fixture.

Exit codes: 0 PASS, 1 FAIL, 2 BLOCKED.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import servers  # noqa: E402
import v1_admin  # noqa: E402
from v1_admin import CH_URL, GATEWAY_PORT, RELAY_JAR  # noqa: E402

sys.path.insert(0, str(common.ROOT / "tests" / "verification"))
from clickhouse import ClickHouseClient  # noqa: E402

FIXTURE = "two_fill.json"
SESSION = "fx1"
SELLS = [("S1", 300, "sell-s1-0001"), ("S2", 700, "sell-s2-0001")]
BUY = ("B", 600, "buy-0001")  # the acceptance buyer command


class Report:
    def __init__(self) -> None:
        self.checks: list[dict] = []

    def check(self, identifier: str, passed: bool, detail: str, expected=None, observed=None) -> None:
        self.checks.append({"id": identifier, "status": "PASS" if passed else "FAIL",
                            "detail": detail, "expected": expected, "observed": observed})
        print(f"  [{'PASS' if passed else 'FAIL'}] {identifier}: {detail}")

    def verdict(self) -> str:
        return "PASS" if all(item["status"] == "PASS" for item in self.checks) else "FAIL"


def wait_streams_unique(expected: int, timeout: float = 90.0) -> int:
    """Waits until the streams job reports the expected unique executions before the cut."""
    deadline = time.monotonic() + timeout
    observed = 0
    while time.monotonic() < deadline:
        try:
            status = v1_admin.http_json("http://127.0.0.1:7302/status")
            observed = int(status.get("stats", {}).get("unique_executions", 0))
            if observed >= expected:
                return observed
        except Exception:  # noqa: BLE001 - streams status may be starting
            pass
        time.sleep(0.3)
    return observed


def wait_projection(expected: dict, timeout: float = 120.0, session: str | None = None) -> dict:
    """Waits for the ClickHouse projection to reach the declared cut and returns a snapshot."""
    session = session or SESSION
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        client = ClickHouseClient(CH_URL)
        try:
            safe_session = session.replace("'", "")
            canonical = client.query_json(
                "SELECT count() AS n FROM rct.executions_canonical FINAL WHERE session_id = '"
                + safe_session + "'")
            raw = client.query_json(
                "SELECT count() AS n FROM rct.executions_raw WHERE session_id = '"
                + safe_session + "'")
            turnover = client.query_json(
                "SELECT turnover_usd_cents, utilization_bps FROM rct.turnover FINAL "
                "WHERE session_id = '" + safe_session + "'")
            alerts = client.query_json(
                "SELECT threshold_percent FROM rct.alerts FINAL WHERE session_id = '"
                + safe_session + "'")
            markers = client.query_json(
                "SELECT stage FROM rct.run_markers WHERE run_id = '%s'" % expected["run_id"])
        except Exception as error:  # noqa: BLE001 - projection may not be reachable yet
            last = {"error": str(error)}
            time.sleep(0.5)
            continue
        snapshot = {
            "canonical": int(canonical[0]["n"]) if canonical else 0,
            "raw": int(raw[0]["n"]) if raw else 0,
            "turnover": int(turnover[0]["turnover_usd_cents"]) if turnover else -1,
            "utilization": int(turnover[0]["utilization_bps"]) if turnover else -1,
            "alerts": sorted(int(row["threshold_percent"]) for row in alerts),
            "markers": [row["stage"] for row in markers],
        }
        last = snapshot
        if (snapshot["canonical"] == expected["canonical"]
                and snapshot["raw"] == expected["raw"]
                and snapshot["turnover"] == expected["turnover"]
                and snapshot["utilization"] == expected["utilization"]
                and snapshot["alerts"] == expected["alerts"]
                and "streams" in snapshot["markers"]):
            return snapshot
        time.sleep(0.5)
    return last


def place(client: str, side: str, lots: int, command_id: str, session: str,
          state_file: Path, intent: str, retries: int = 8) -> dict:
    token = servers.make_token(client)
    code, receipt, stderr = servers.run_client([
        "place", "--target", f"127.0.0.1:{GATEWAY_PORT}", "--session", session,
        "--side", side, "--price-ticks", "11000", "--lots", str(lots),
        "--command-id", command_id, "--state-file", str(state_file), "--intent", intent,
        "--retry-attempts", str(retries), "--retry-delay-ms", "150", "--deadline-ms", "20000",
    ], token, timeout=180)
    if code != 0 or receipt is None:
        raise RuntimeError(f"client {client} failed: exit {code}: {stderr[-500:]}")
    return receipt


def run_trade(session: str, run_dir: Path) -> dict:
    receipts = []
    for client, lots, command_id in SELLS:
        receipts.append(place(client, "SELL", lots, command_id, session,
                              run_dir / f"state-{client.lower()}.json", f"sell-{client.lower()}"))
    receipts.append(place(BUY[0], "BUY", BUY[1], BUY[2], session,
                          run_dir / "state-b.json", "acceptance-buy"))
    return {
        "receipts": receipts,
        "buy_receipt": receipts[-1],
        "execution_ids": [fill_id for receipt in receipts for fill_id in receipt.get("execution_ids", [])],
    }


def journal_export(run_dir: Path, session: str) -> Path:
    export_dir = run_dir / "journal-export"
    fixture_id = FIXTURE.replace("_", "-").replace(".json", "")
    env = servers.base_env({"FIXTURE_ID": fixture_id})
    common.run_engine(["export", "--session", session, "--out", str(export_dir)], env)
    common.run_engine(["snapshot", "--session", session], env)
    return export_dir


def run_analytics_verifier(run_dir: Path, export_dir: Path, run_id: str,
                           expected_raw_deliveries: int = 3,
                           expect_integrity_conflict: bool = False,
                           min_duplicate_deliveries: int = 1,
                           session: str | None = None,
                           fixture_path: Path | None = None) -> tuple[int, dict]:
    """Runs the independent analytical verifier against the current ClickHouse projection."""
    out_dir = run_dir / "verification-analytics"
    out_dir.mkdir(parents=True, exist_ok=True)
    args = [
        sys.executable, str(common.ROOT / "tests" / "verification" / "verifier_analytics.py"),
        "--fixture", str(fixture_path or common.fixture_path(FIXTURE)),
        "--run", str(export_dir), "--session", session or SESSION, "--run-id", run_id,
        "--expected-raw-deliveries", str(expected_raw_deliveries),
        "--min-duplicate-deliveries", str(min_duplicate_deliveries), "--out", str(out_dir),
    ]
    if expect_integrity_conflict:
        args.append("--expect-integrity-conflict")
    completed = v1_admin.run(args, check=False, timeout=300)
    verdict: dict = {}
    verdict_path = out_dir / "analytics-verdict.json"
    if verdict_path.exists():
        verdict = json.loads(verdict_path.read_text())
    return completed.returncode, verdict


def relay(*args: str) -> dict:
    import subprocess
    env = servers.base_env()
    completed = subprocess.run(["java", "-jar", str(RELAY_JAR), *args], cwd=str(common.ROOT),
                               env=env, capture_output=True, text=True, timeout=180)
    if completed.returncode != 0:
        raise RuntimeError(f"relay {args[0]} failed: {completed.stderr[-500:]}")
    output = None
    for line in reversed(completed.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                output = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    return output or {}


def collect_positions(run_dir: Path) -> dict:
    positions: dict = {}
    for name, url in (("relay", "http://127.0.0.1:7301/status"),
                      ("streams", "http://127.0.0.1:7302/status"),
                      ("sentinel", "http://127.0.0.1:7401/status")):
        try:
            positions[name] = v1_admin.http_json(url)
        except Exception as error:  # noqa: BLE001
            positions[name] = {"error": str(error)}
    try:
        positions["connector"] = v1_admin.http_json(
            "http://127.0.0.1:18083/connectors/analytics-sink/status")
    except Exception as error:  # noqa: BLE001
        positions["connector"] = {"error": str(error)}
    try:
        positions["kafka"] = {
            "canonical": v1_admin.kafka(
                ["kafka-run-class kafka.tools.GetOffsetShell --bootstrap-server localhost:29092 "
                 "--topic executions.canonical.v1"]).strip(),
            "raw": v1_admin.kafka(
                ["kafka-run-class kafka.tools.GetOffsetShell --bootstrap-server localhost:29092 "
                 "--topic executions.raw.v1"]).strip(),
        }
    except Exception as error:  # noqa: BLE001
        positions["kafka"] = {"error": str(error)}
    try:
        positions["journal"] = v1_admin.http_json("http://127.0.0.1:7301/status")
    except Exception:  # noqa: BLE001
        pass
    (run_dir / "positions.json").write_text(json.dumps(positions, indent=2) + "\n")
    return positions


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--skip-reset", action="store_true")
    args = parser.parse_args()
    try:
        common.ensure_built(require_recovery=True)
    except common.DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    run_id = args.run_id or common.new_run_id("v1-demo")
    run_dir = common.RUNS / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    report = Report()
    print(f"run: {run_id}")
    fixture_path = common.fixture_path(FIXTURE)
    env = servers.base_env()
    try:
        v1_admin.ensure_up()
        # Clear the journal namespace first so the analytical reset cannot republish stale rows.
        common.run_engine(["reset", "--session", SESSION], env)
        common.run_engine(["seed", "--session", SESSION, "--fixture", str(fixture_path)], env)
        if not args.skip_reset:
            v1_admin.reset_analytics(application_id="rct-analytics-" + run_id.split("-")[-1])
    except Exception as error:  # noqa: BLE001 - a broken stack is a blocked run
        print(f"BLOCKED: {error}")
        return 2

    print("[case] acceptance trade through the gateway")
    try:
        trade = run_trade(SESSION, run_dir)
    except RuntimeError as error:
        print(f"BLOCKED: {error}")
        return 2
    buy = trade["buy_receipt"]
    report.check("trade.buy_filled", buy.get("order_id") == "fx1/3"
                 and buy.get("execution_ids") == ["fx1/3/1", "fx1/3/2"],
                 f"buy receipt {buy.get('order_id')} executions {buy.get('execution_ids')}")

    print("[case] repeat F2 at a new Kafka offset")
    try:
        republish = relay("republish-execution", "--execution-id", "fx1/3/2")
        wait_streams_unique(2, timeout=90)
        marker = relay("emit-marker", "--run-id", run_id, "--stage", "relay",
                       "--command-seq", "3", "--unique", "2", "--duplicates", "1",
                       "--conflicts", "0")
    except RuntimeError as error:
        print(f"BLOCKED: {error}")
        return 2
    report.check("delivery.repeated_at_new_offset", republish.get("published") == 1,
                 f"replayed F2 at offset {republish}")

    expected_projection = {
        "run_id": run_id, "canonical": 2, "raw": 3, "turnover": 6600000,
        "utilization": 8250, "alerts": [80],
    }
    print("[case] wait for the common cut")
    projection = wait_projection(expected_projection, timeout=150)
    report.check("cut.projection_reached",
                 projection.get("canonical") == 2 and projection.get("raw") == 3
                 and projection.get("turnover") == 6600000
                 and projection.get("utilization") == 8250
                 and projection.get("alerts") == [80]
                 and "streams" in projection.get("markers", []),
                 f"projection {projection}")
    (run_dir / "projection.json").write_text(json.dumps(projection, indent=2) + "\n")

    print("[case] journal export and independent verification")
    analytics_verdict: dict = {}
    try:
        export_dir = journal_export(run_dir, SESSION)
    except Exception as error:  # noqa: BLE001 - export failure blocks the evidence
        print(f"BLOCKED: journal export failed: {error}")
        common.write_json(run_dir / "demo-v1-manifest.json", {
            "schema_version": 1, "run_id": run_id, "verdict": "BLOCKED",
            "git_sha": common.git_sha(), "checks": report.checks,
            "error": f"journal export failed: {error}",
        })
        return 2
    core_exit, core_verdict = common.run_verifier(
        fixture_path, export_dir, run_dir / "verification", servers.base_env())
    report.check("verify.core", core_exit == 0,
                 f"core verifier verdict {core_verdict.get('verdict')}")

    analytics_exit, analytics_verdict = run_analytics_verifier(
        run_dir, export_dir, run_id, expected_raw_deliveries=3)
    report.check("verify.analytics", analytics_exit == 0,
                 f"analytics verifier verdict {analytics_verdict.get('verdict')}: "
                 f"{analytics_verdict.get('differences', [])[:2]}")

    print("[case] replay readiness")
    replay = common.run_engine(["replay", "--session", SESSION], env)
    replay_report = json.loads(replay.stdout.strip().splitlines()[-1])
    report.check("journal.replay_ready", replay_report.get("status") == "OK",
                 f"replay status {replay_report.get('status')}")

    positions = collect_positions(run_dir)
    report.check("positions.relay_drained",
                 int(positions.get("relay", {}).get("backlog_rows", -1)) == 0,
                 f"relay backlog {positions.get('relay', {}).get('backlog_rows')}")

    manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "verdict": report.verdict(),
        "git_sha": common.git_sha(),
        "engine_version": common.engine_version(),
        "release_scope": "v1.0 Post-Trade",
        "session_id": SESSION,
        "acceptance_trade": trade,
        "repeated_delivery": republish,
        "marker": marker,
        "projection": projection,
        "analytics_verdict": analytics_verdict,
        "positions": positions,
        "checks": report.checks,
        "reproduction": "make up-v1 && make demo-v1",
    }
    common.write_json(run_dir / "demo-v1-manifest.json", manifest)
    latest = common.RUNS / "latest-v1"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    latest.symlink_to(run_dir.name)
    print(f"evidence: {run_dir}")
    print(f"verdict: {manifest['verdict']}")
    return 0 if manifest["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
