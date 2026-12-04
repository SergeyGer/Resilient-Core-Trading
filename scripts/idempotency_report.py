#!/usr/bin/env python3
"""Retained-session command identity report (WP02 migration evidence).

Runs the engine identity-report command against the local journal and writes an immutable run
directory with the identity counters, the legacy-collision inventory and the migration marker.
Exit codes: 0 report written, 2 journal or build blocked.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--book", default="EURUSD")
    parser.add_argument("--session", default="fx1")
    parser.add_argument("--out", default=None)
    parser.add_argument("--run-id", default=None)
    args = parser.parse_args()
    try:
        common.ensure_built()
        result = common.run_engine(["identity-report", "--book", args.book,
                                    "--session", args.session], common.engine_env())
        report = json.loads(result.stdout.strip().splitlines()[-1])
    except (common.DriverError, ValueError, IndexError) as error:
        print(f"BLOCKED: {error}")
        return 2
    run_id = args.run_id or common.new_run_id("idempotency")
    run_dir = Path(args.out) if args.out else common.RUNS / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "scope": "wp02-retained-session-identity",
        "book_id": args.book,
        "session_id": args.session,
        "git_sha": common.git_sha(),
        "identity": report,
        "verdict": "PASS" if report.get("migration_marker") else "BLOCKED",
    }
    common.write_json(run_dir / "identity-report.json", manifest)
    latest = common.RUNS / "latest-idempotency"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    latest.symlink_to(run_dir.name)
    print(json.dumps({"commands": report.get("commands"),
                      "identity_keys": report.get("identity_keys"),
                      "session_commands": report.get("session_commands"),
                      "legacy_collision_keys": report.get("legacy_collision_keys"),
                      "migration_marker": report.get("migration_marker"),
                      "verdict": manifest["verdict"]}, indent=2))
    print(f"evidence: {run_dir}")
    return 0 if manifest["verdict"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
