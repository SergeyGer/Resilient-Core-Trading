#!/usr/bin/env python3
"""Independent analytical verification at the declared common cut.

The verifier recomputes the expected economic output from the golden fixture, then reads the
journal export, the canonical ClickHouse projection, the accumulated turnover and the threshold
alerts. Every fill identity and both counterparties are compared; raw deliveries are counted
separately from unique fills. Exit codes: 0 PASS, 1 FAIL, 2 BLOCKED.

Usage:
    python3 tests/verification/verifier_analytics.py \
        --fixture fixtures/two_fill.json \
        --run <journal-export-dir> \
        --session fx1 --run-id <evidence-run-id> \
        [--expected-raw-deliveries 3] [--clickhouse http://127.0.0.1:8123] \
        [--expect-integrity-conflict] [--out <dir>]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from clickhouse import ClickHouseClient, ClickHouseError  # noqa: E402

PASS = "PASS"
FAIL = "FAIL"
BLOCKED = "BLOCKED"


class Report:
    def __init__(self) -> None:
        self.checks: list[dict] = []
        self.differences: list[dict] = []
        self.positions: dict = {}
        self.blob: dict = {}

    def add(self, name: str, status: str, expected, observed, detail: str) -> None:
        self.checks.append({
            "name": name, "status": status, "expected": expected,
            "observed": observed, "detail": detail,
        })

    def check(self, name: str, passed: bool, expected, observed, detail: str) -> None:
        self.add(name, PASS if passed else FAIL, expected, observed, detail)
        if not passed:
            self.differences.append({"field": name, "expected": expected, "observed": observed})

    def blocked(self, name: str, detail: str) -> None:
        self.add(name, BLOCKED, "evidence", "missing", detail)

    def verdict(self) -> str:
        statuses = {item["status"] for item in self.checks}
        if BLOCKED in statuses:
            return BLOCKED
        if FAIL in statuses:
            return FAIL
        return PASS


def load_fixture(path: Path) -> dict:
    return json.loads(path.read_text())


def expected_fills(fixture: dict) -> list[dict]:
    return [
        {
            "execution_id": fill["execution_id"],
            "seller_id": fill["seller"],
            "buyer_id": fill["buyer"],
            "price_ticks": fill["price_ticks"],
            "quantity_lots": fill["lots"],
            "notional_usd_cents": fill["price_ticks"] * fill["lots"],
        }
        for fill in fixture["expected"]["fills"]
    ]


def normalize_execution(row: dict) -> dict:
    return {
        "execution_id": row["execution_id"],
        "seller_id": row["seller_id"],
        "buyer_id": row["buyer_id"],
        "price_ticks": int(row["price_ticks"]),
        "quantity_lots": int(row["quantity_lots"]),
        "notional_usd_cents": int(row["notional_usd_cents"]),
    }


def wait_for_cut(client: ClickHouseClient, run_id: str, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    last_marker = None
    while time.monotonic() < deadline:
        markers = client.query_json(
            "SELECT run_id, stage, marker_kind, unique_executions, duplicate_deliveries, "
            "integrity_conflicts, emitted_at_epoch_ms FROM rct.run_markers FINAL "
            "WHERE run_id = '%s' ORDER BY emitted_at_epoch_ms DESC LIMIT 1"
            % run_id.replace("'", ""))
        last_marker = markers
        if markers:
            return True
        time.sleep(0.5)
    return False


def verify(args) -> dict:
    fixture = load_fixture(Path(args.fixture))
    session = args.session or fixture["session_id"]
    expected = fixture["expected"]
    fills = expected_fills(fixture)
    report = Report()
    results: dict = {"fixture_id": fixture.get("fixture_id"), "session_id": session,
                     "run_id": args.run_id, "checks": report.checks,
                     "differences": report.differences, "positions": report.positions}

    if not Path(args.run).exists():
        report.blocked("evidence.journal_export", "journal export directory is missing")
        results["verdict"] = report.verdict()
        return results
    try:
        manifest = json.loads((Path(args.run) / "manifest.json").read_text())
    except (OSError, json.JSONDecodeError):
        report.blocked("evidence.manifest", "journal export manifest is unreadable")
        results["verdict"] = report.verdict()
        return results
    report.check("evidence.session", manifest.get("session_id") == session,
                 session, manifest.get("session_id"), "journal export belongs to the session")

    client = ClickHouseClient(args.clickhouse)
    if not client.ping():
        report.blocked("clickhouse.reachable", f"ClickHouse is not reachable at {args.clickhouse}")
        results["verdict"] = report.verdict()
        return results
    try:
        client.query("SELECT 1")
    except ClickHouseError as error:
        report.blocked("clickhouse.write_guard", str(error))
        results["verdict"] = report.verdict()
        return results

    if not wait_for_cut(client, args.run_id, args.timeout):
        report.blocked("cut.marker", f"no streams marker for run {args.run_id} within {args.timeout}s")
        results["verdict"] = report.verdict()
        return results

    marker = client.query_json(
        "SELECT stage, marker_kind, unique_executions, duplicate_deliveries, integrity_conflicts, "
        "emitted_at_epoch_ms FROM rct.run_markers FINAL WHERE run_id = '%s' "
        "ORDER BY emitted_at_epoch_ms DESC LIMIT 1"
        % args.run_id.replace("'", ""))
    marker_row = marker[0] if marker else {}
    report.positions["marker"] = marker_row
    report.check("cut.marker_stage", marker_row.get("stage") == "streams",
                 "streams", marker_row.get("stage"), "terminal marker passed through the stream")
    report.check("cut.unique_executions", int(marker_row.get("unique_executions", 0)) == len(fills),
                 len(fills), marker_row.get("unique_executions"), "unique execution count at the cut")
    report.check("cut.duplicate_deliveries",
                 int(marker_row.get("duplicate_deliveries", 0)) >= args.min_duplicate_deliveries,
                 f">= {args.min_duplicate_deliveries}", marker_row.get("duplicate_deliveries"),
                 "repeated deliveries are counted and suppressed where the scenario repeats one")
    report.check("cut.integrity_conflicts", int(marker_row.get("integrity_conflicts", 0)) == 0,
                 0, marker_row.get("integrity_conflicts"), "no conflicting payloads block certification")

    canonical = client.query_json(
        "SELECT execution_id, order_id, maker_order_id, buyer_id, seller_id, price_ticks, "
        "quantity_lots, notional_usd_cents, source_offset FROM rct.executions_canonical FINAL "
        "WHERE session_id = '%s' ORDER BY execution_id" % session.replace("'", ""))
    report.positions["canonical_rows"] = canonical
    observed_fills = sorted((normalize_execution(row) for row in canonical),
                            key=lambda item: item["execution_id"])
    expected_sorted = sorted((dict(item) for item in fills), key=lambda item: item["execution_id"])
    report.check("canonical.fill_identities", observed_fills == expected_sorted,
                 expected_sorted, observed_fills, "every canonical fill and both counterparties")
    report.check("canonical.count", len(observed_fills) == len(fills), len(fills),
                 len(observed_fills), "one logical execution per execution ID")

    raw_count = int(client.scalar(
        "SELECT count() FROM rct.executions_raw WHERE session_id = '%s'" % session.replace("'", "")))
    raw_unique = int(client.scalar(
        "SELECT count(DISTINCT execution_id) FROM rct.executions_raw WHERE session_id = '%s'"
        % session.replace("'", "")))
    report.positions["raw_deliveries"] = {"total": raw_count, "unique": raw_unique}
    report.check("raw.deliveries", raw_count == args.expected_raw_deliveries,
                 args.expected_raw_deliveries, raw_count,
                 "raw deliveries are preserved separately from unique fills")
    report.check("raw.unique_identities", raw_unique == len(fills), len(fills), raw_unique,
                 "unique raw execution IDs equal the unique fills")

    turnover = client.query_json(
        "SELECT buyer_id, turnover_usd_cents, utilization_bps, limit_usd_cents, limit_version "
        "FROM rct.turnover FINAL WHERE session_id = '%s'" % session.replace("'", ""))
    report.positions["turnover"] = turnover
    expected_turnover = int(expected["buyer_turnover_usd_cents"])
    expected_utilization = int(expected["utilization_bps"])
    turnover_row = turnover[0] if turnover else {}
    report.check("turnover.total", int(turnover_row.get("turnover_usd_cents", -1)) == expected_turnover,
                 expected_turnover, turnover_row.get("turnover_usd_cents"),
                 "published turnover from unique executions")
    report.check("turnover.utilization", int(turnover_row.get("utilization_bps", -1)) == expected_utilization,
                 expected_utilization, turnover_row.get("utilization_bps"),
                 "utilization in basis points")
    report.check("turnover.limit", int(turnover_row.get("limit_usd_cents", -1))
                 == int(expected["buyer_limit_usd_cents"]),
                 expected["buyer_limit_usd_cents"], turnover_row.get("limit_usd_cents"),
                 "frozen limit carried on the projection")

    alerts = client.query_json(
        "SELECT alert_id, threshold_percent, turnover_usd_cents, trigger_execution_id "
        "FROM rct.alerts FINAL WHERE session_id = '%s' ORDER BY threshold_percent"
        % session.replace("'", ""))
    report.positions["alerts"] = alerts
    counted = {int(row["threshold_percent"]): row for row in alerts}
    report.check("alerts.count_80", len([row for row in alerts if int(row["threshold_percent"]) == 80])
                 == int(expected["alerts_80"]), expected["alerts_80"],
                 len([row for row in alerts if int(row["threshold_percent"]) == 80]),
                 "one 80% warning")
    report.check("alerts.count_100", len([row for row in alerts if int(row["threshold_percent"]) == 100])
                 == int(expected["alerts_100"]), expected["alerts_100"],
                 len([row for row in alerts if int(row["threshold_percent"]) == 100]),
                 "zero 100% alerts")
    if expected["alerts_80"]:
        expected_alert = expected["alerts"][0]
        observed_alert = counted.get(80, {})
        report.check("alerts.identity_80",
                     observed_alert.get("trigger_execution_id") == expected_alert["trigger_execution_id"]
                     and int(observed_alert.get("turnover_usd_cents", -1)) == expected_alert["turnover_usd_cents"],
                     expected_alert, observed_alert, "80% alert identity and triggering execution")

    integrity = client.query_json(
        "SELECT alert_id, execution_id, expected_digest, observed_digest FROM rct.integrity_alerts FINAL "
        "WHERE alert_id LIKE 'integrity|%'")
    conflict_count = len(integrity)
    report.positions["integrity_alerts"] = integrity
    if args.expect_integrity_conflict:
        report.check("integrity.conflict_recorded", conflict_count >= 1, ">= 1", conflict_count,
                     "F08 conflicting payload is quarantined")
    else:
        report.check("integrity.clean", conflict_count == 0, 0, conflict_count,
                     "no conflicting payload blocks certification")

    data_quality = client.query_json(
        "SELECT event_id, kind, detail FROM rct.data_quality FINAL WHERE session_id = '%s'"
        % session.replace("'", ""))
    report.positions["data_quality"] = data_quality
    missing_limit = [row for row in data_quality if row.get("kind") == "MISSING_LIMIT"]
    if args.expect_integrity_conflict:
        results["verdict"] = report.verdict()
        return results
    report.check("data_quality.limit_present", len(missing_limit) == 0, 0, len(missing_limit),
                 "a positive limit is seeded for the session")

    results["verdict"] = report.verdict()
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify the analytical projection at the common cut.")
    parser.add_argument("--fixture", required=True)
    parser.add_argument("--run", required=True, help="journal export directory")
    parser.add_argument("--session", default=None)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--clickhouse", default="http://127.0.0.1:8123")
    parser.add_argument("--expected-raw-deliveries", type=int, default=3)
    parser.add_argument("--expect-integrity-conflict", action="store_true")
    parser.add_argument("--min-duplicate-deliveries", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=90.0)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    result = verify(args)
    if args.out:
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "analytics-verdict.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"verdict": result["verdict"],
                      "checks": len(result["checks"]),
                      "differences": result["differences"][:5]}, indent=2))
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 2}[result["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
