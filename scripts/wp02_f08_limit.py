#!/usr/bin/env python3
"""WP02 F08 limit case: missing buyer limit at a live analytical cut, then restore and replay.

Phase 1 (missing input): fresh journal namespace with principals but no buyer limit; the acceptance
trade runs through the gateway, the limit monitor emits MISSING_LIMIT data-quality events and the
independent analytics verifier returns an incomplete (failing) verdict.
Phase 2 (restore + replay): the limit is restored, the analytical pipeline is reset and the same
durable executions are republished from the journal; the cut must reach the expected turnover,
utilization and 80% warning and the analytics verifier must PASS. Schema-registry versions are
recorded before and after to keep the compatibility evidence.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import demo_v1 as dv1  # noqa: E402
import servers  # noqa: E402
import v1_admin  # noqa: E402

SESSION = "fx1"
FIXTURE = "two_fill.json"


def ch_scalar(sql: str) -> int:
    lines = [line.strip() for line in v1_admin.ch_query(sql).splitlines() if line.strip()]
    for line in reversed(lines):
        if line.isdigit():
            return int(line)
    return -1


def delete_limit() -> None:
    v1_admin.run(["docker", "exec", "rct-journal", "psql", "-U", "resilient", "-d", "resilient",
                  "-c", "delete from reference_limit where session_id = 'fx1'"], check=True,
                 timeout=120)


def schema_versions() -> dict:
    subjects = v1_admin.http_json("http://127.0.0.1:8081/subjects")
    versions = {}
    for subject in subjects if isinstance(subjects, list) else []:
        if not isinstance(subject, str):
            continue
        if subject.startswith(("executions.", "run.markers", "alerts.", "turnover.",
                               "data_quality.")):
            versions[subject] = v1_admin.http_json(
                f"http://127.0.0.1:8081/subjects/{subject}/versions")
    return versions


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", default=None)
    args = parser.parse_args()
    try:
        common.ensure_built(require_recovery=True)
    except common.DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    run_id = args.run_id or common.new_run_id("wp02-f08")
    replay_run = run_id + "-replay"
    run_dir = common.RUNS / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    report = dv1.Report()
    fixture_path = common.fixture_path(FIXTURE)
    env = servers.base_env()
    print(f"run: {run_id}")
    try:
        v1_admin.ensure_up()
        common.run_engine(["reset", "--session", SESSION], env)
        common.run_engine(["seed", "--session", SESSION, "--fixture", str(fixture_path)], env)
        delete_limit()
        v1_admin.reset_analytics(application_id="rct-" + run_id.split("-")[-1])
    except Exception as error:  # noqa: BLE001 - broken stack is blocked
        print(f"BLOCKED: {error}")
        return 2
    schemas_before = schema_versions()

    print("[case] trade without a buyer limit")
    try:
        trade = dv1.run_trade(SESSION, run_dir)
    except RuntimeError as error:
        print(f"BLOCKED: trade failed: {error}")
        return 2
    buy = trade["buy_receipt"]
    dv1.relay("drain")
    dv1.wait_streams_unique(2, timeout=120)
    dv1.relay("emit-marker", "--run-id", run_id, "--stage", "relay", "--command-seq", "3",
              "--unique", "2", "--duplicates", "0", "--conflicts", "0")
    deadline = time.monotonic() + 120
    missing_limit_rows = 0
    while time.monotonic() < deadline:
        missing_limit_rows = ch_scalar(
            "SELECT count() FROM rct.data_quality FINAL WHERE session_id = 'fx1' "
            "AND kind = 'MISSING_LIMIT'")
        if missing_limit_rows > 0:
            break
        time.sleep(0.5)
    alerts_without_limit = ch_scalar(
        "SELECT count() FROM rct.alerts FINAL WHERE session_id = 'fx1'")
    report.check("F08.trade_still_committed",
                 buy.get("outcome") == "ACCEPTED" and buy.get("order_id") == "fx1/3",
                 f"buy receipt {buy.get('outcome')} {buy.get('order_id')}")
    report.check("F08.data_quality_missing_limit", missing_limit_rows >= 1,
                 f"MISSING_LIMIT rows {missing_limit_rows}")
    report.check("F08.no_limit_alerts_without_input", alerts_without_limit == 0,
                 f"alerts without limit {alerts_without_limit}")
    export_dir = dv1.journal_export(run_dir, SESSION)
    core_exit, core_verdict = common.run_verifier(
        fixture_path, export_dir, run_dir / "verification-missing", servers.base_env())
    analytics_exit_missing, analytics_missing = dv1.run_analytics_verifier(
        run_dir, export_dir, run_id, expected_raw_deliveries=2, min_duplicate_deliveries=0)
    failing = [check.get("name") for check in analytics_missing.get("checks", [])
               if check.get("status") in ("FAIL", "BLOCKED")]
    report.check("F08.incomplete_verdict_without_limit",
                 analytics_exit_missing == 1
                 and "data_quality.limit_present" in failing[:3] + failing,
                 f"analytics verdict {analytics_missing.get('verdict')} failing {failing[:4]}")
    report.check("F08.core_journal_still_valid", core_exit == 0,
                 f"core verifier {core_verdict.get('verdict')}")

    print("[case] restore the limit and replay the durable executions")
    try:
        common.run_engine(["seed", "--session", SESSION, "--fixture", str(fixture_path)], env)
        dv1.relay("seed-limits")
        v1_admin.reset_analytics(application_id="rct-" + replay_run.split("-")[-1])
        for execution_id in ("fx1/3/1", "fx1/3/2"):
            dv1.relay("republish-execution", "--execution-id", execution_id)
        dv1.wait_streams_unique(2, timeout=120)
        dv1.relay("emit-marker", "--run-id", replay_run, "--stage", "relay",
                  "--command-seq", "3", "--unique", "2", "--duplicates", "0", "--conflicts", "0")
    except Exception as error:  # noqa: BLE001
        print(f"BLOCKED: replay failed: {error}")
        return 2
    expected = {"run_id": replay_run, "canonical": 2, "raw": 2, "turnover": 6_600_000,
                "utilization": 8_250, "alerts": [80]}
    projection = dv1.wait_projection(expected, timeout=180)
    report.check("F08.replay_cut", projection.get("canonical") == 2
                 and projection.get("turnover") == 6_600_000
                 and projection.get("utilization") == 8_250
                 and projection.get("alerts") == [80],
                 f"projection {projection}")
    replay_export = run_dir / "journal-export-replay"
    if replay_export.exists():
        import shutil
        shutil.rmtree(replay_export)
    common.run_engine(["export", "--session", SESSION, "--out", str(replay_export)], env)
    analytics_exit_replay, analytics_replay = dv1.run_analytics_verifier(
        run_dir, replay_export, replay_run, expected_raw_deliveries=2,
        min_duplicate_deliveries=0)
    report.check("F08.replay_verdict", analytics_exit_replay == 0,
                 f"replay analytics verdict {analytics_replay.get('verdict')}: "
                 f"{analytics_replay.get('differences', [])[:2]}")
    schemas_after = schema_versions()
    report.check("F08.schema_compatibility", schemas_before == schemas_after and bool(schemas_after),
                 f"schema versions unchanged: {sorted(schemas_after)[:4]}")
    manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "replay_run_id": replay_run,
        "scope": "wp02-F08-limit-case",
        "missing_limit": {
            "data_quality_rows": missing_limit_rows,
            "alerts_without_limit": alerts_without_limit,
            "analytics_verdict": analytics_missing,
            "core_verdict": core_verdict,
        },
        "replay": {"projection": projection, "analytics_verdict": analytics_replay},
        "schema_registry_before": schemas_before,
        "schema_registry_after": schemas_after,
        "git_sha": common.git_sha(),
        "verdict": report.verdict(),
        "checks": report.checks,
        "reproduction": "make wp02-f08",
    }
    common.write_json(run_dir / "wp02-f08-manifest.json", manifest)
    latest = common.RUNS / "latest-wp02-f08"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    latest.symlink_to(run_dir.name)
    print(f"evidence: {run_dir}")
    print(f"verdict: {manifest['verdict']}")
    return 0 if manifest["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
