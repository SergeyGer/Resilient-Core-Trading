#!/usr/bin/env python3
"""Run the scripted acceptance fixtures against the durable journal and verify the evidence.

For each golden fixture the driver:
1. resets the identified demo namespace,
2. seeds synthetic principals and the buyer limit,
3. executes the fixture commands through the engine CLI (durable commits),
4. writes and verifies a snapshot,
5. exports the run directory defined by docs/contracts/journal-export-v1.md,
6. replays the journal from storage and checks readiness,
7. runs the independent Python verifier and records its verdict.

Exit codes: 0 PASS, 1 FAIL, 2 BLOCKED.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
from common import DriverError  # noqa: E402

FIXTURE_FILES = ["two_fill.json", "one_fill.json"]


def verify_fixture(fixture_file: str, run_dir: Path, env: dict[str, str]) -> dict:
    fixture_path = common.fixture_path(fixture_file)
    fixture = json.loads(fixture_path.read_text())
    session = fixture["session_id"]
    export_dir = run_dir / fixture["fixture_id"]
    export_dir.mkdir(parents=True, exist_ok=True)
    fixture_env = dict(env)
    fixture_env["FIXTURE_ID"] = fixture["fixture_id"]

    common.run_engine(["migrate"], env)
    common.run_engine(["reset", "--session", session], env)

    script = common.run_engine(
        ["script", "--fixture", str(fixture_path), "--out", str(export_dir)], fixture_env)
    receipts = common.parse_json_lines(script.stdout)
    receipts = [receipt for receipt in receipts if "outcome" in receipt]
    expected_fills = fixture["expected"]["fills"]

    snapshot = common.run_engine(["snapshot", "--session", session], env)
    snapshot_report = json.loads(snapshot.stdout.strip().splitlines()[-1])
    common.run_engine(["export", "--session", session, "--out", str(export_dir)], fixture_env)

    replay = common.run_engine(["replay", "--session", session], env)
    replay_report = json.loads(replay.stdout.strip().splitlines()[-1])

    manifest = json.loads((export_dir / "manifest.json").read_text())
    state = json.loads((export_dir / "state.json").read_text())
    book_hash = (export_dir / "book_hash.txt").read_text().strip()

    checks: list[dict] = []

    def check(identifier: str, passed: bool, detail: str) -> None:
        checks.append({"id": identifier, "status": "PASS" if passed else "FAIL", "detail": detail})

    check("receipt_count", len(receipts) == len(fixture["commands"]),
          f"{len(receipts)} receipts for {len(fixture['commands'])} commands")
    check("snapshot_created", snapshot_report.get("snapshot_seq") == manifest.get("last_sequence"),
          f"snapshot at sequence {snapshot_report.get('snapshot_seq')}")
    check("replay_ready", replay_report.get("status") == "OK",
          f"replay status {replay_report.get('status')}")
    check("replay_proves_snapshot", (replay_report.get("snapshot_seq") or 0) > 0,
          f"replay used snapshot sequence {replay_report.get('snapshot_seq')}")
    check("book_hash_matches_golden", book_hash == fixture["expected"]["book_hash"],
          f"exported {book_hash[:16]}... expected {fixture['expected']['book_hash'][:16]}...")
    check("state_matches_golden", state.get("orders") == fixture["expected"]["book"]["orders"],
          "canonical orders equal the golden fixture")
    check("fill_identities_in_receipts",
          _fill_ids(receipts) == [fill["execution_id"] for fill in expected_fills],
          f"receipt execution ids {_fill_ids(receipts)}")

    verifier_exit, verdict = common.run_verifier(
        fixture_path, export_dir, run_dir / fixture["fixture_id"] / "verification", env)
    check("independent_verifier", verifier_exit == 0,
          f"verdict {verdict.get('verdict')} from independent oracle and verifier")

    status = "FAIL" if any(item["status"] != "PASS" for item in checks) else "PASS"
    return {
        "fixture_id": fixture["fixture_id"],
        "fixture_file": fixture_file,
        "session_id": session,
        "status": status,
        "checks": checks,
        "export_dir": str(export_dir.relative_to(common.ROOT)),
        "verdict": verdict.get("verdict"),
        "book_hash": book_hash,
        "last_sequence": manifest.get("last_sequence"),
        "receipts": receipts,
        "snapshot": snapshot_report,
        "replay": replay_report,
    }


def _fill_ids(receipts: list[dict]) -> list[str]:
    values: list[str] = []
    for receipt in receipts:
        values.extend(receipt.get("execution_ids") or [])
    return values


def main() -> int:
    try:
        common.ensure_built()
    except DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    run_id = common.new_run_id("demo")
    run_dir = common.RUNS / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    env = common.engine_env()

    results = []
    for fixture_file in FIXTURE_FILES:
        session = json.loads(common.fixture_path(fixture_file).read_text())["session_id"]
        try:
            result = verify_fixture(fixture_file, run_dir, env)
        except DriverError as error:
            result = {"fixture_file": fixture_file, "status": "BLOCKED", "error": str(error)}
        finally:
            # Each fixture owns a demo namespace. Clearing its session after the evidence is written
            # prevents retained cross-session command identities from leaking into the next fixture
            # while keeping the released evidence files untouched.
            try:
                common.run_engine(["reset", "--session", session], env)
            except DriverError:
                pass
        results.append(result)
        print(f"[{result['status']}] {fixture_file}")

    overall = "PASS"
    if any(result["status"] == "BLOCKED" for result in results):
        overall = "BLOCKED"
    elif any(result["status"] != "PASS" for result in results):
        overall = "FAIL"

    demo_manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "verdict": overall,
        "git_sha": common.git_sha(),
        "engine_version": common.engine_version(),
        "fixtures": results,
        "reproduction": "make demo && make verify",
    }
    common.write_json(run_dir / "demo-manifest.json", demo_manifest)
    latest = common.RUNS / "latest"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    os.symlink(run_dir.name, latest)
    print(f"evidence: {run_dir}")
    print(f"verdict: {overall}")
    if overall == "PASS":
        for result in results:
            book_hash = (result.get("book_hash") or "")[:16]
            print(f"  {result['fixture_id']}: {len(result.get('receipts', []))} receipts, "
                  f"book {book_hash}..., verifier {result.get('verdict')}")
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 2}[overall]


if __name__ == "__main__":
    raise SystemExit(main())
