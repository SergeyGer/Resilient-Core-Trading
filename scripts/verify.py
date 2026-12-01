#!/usr/bin/env python3
"""Verify the current run (or an explicit RUN_ID) against the independent verifier.

Exit codes: 0 PASS, 1 FAIL, 2 BLOCKED.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
from common import DriverError  # noqa: E402


def resolve_run(value: str) -> Path:
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = common.ROOT / candidate if (common.ROOT / value).exists() else common.RUNS / value
    if not candidate.exists():
        raise DriverError(f"run directory not found: {candidate}")
    return candidate


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify a recorded run.")
    parser.add_argument("--run", default=str(common.RUNS / "latest"),
                        help="run directory or run id (default: runs/latest)")
    parser.add_argument("--fixture", default=None, help="only verify this fixture file name")
    args = parser.parse_args()
    try:
        run_dir = resolve_run(args.run)
    except DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    manifest_path = run_dir / "demo-manifest.json"
    if not manifest_path.exists():
        print(f"BLOCKED: {manifest_path} is missing")
        return 2
    manifest = json.loads(manifest_path.read_text())
    env = common.engine_env()

    exit_codes: list[int] = []
    for fixture_result in manifest.get("fixtures", []):
        if args.fixture and fixture_result.get("fixture_file") != args.fixture:
            continue
        export_dir = common.ROOT / fixture_result["export_dir"]
        fixture_path = common.fixture_path(fixture_result["fixture_file"])
        if not export_dir.exists():
            print(f"BLOCKED: export directory missing for {fixture_result['fixture_file']}")
            exit_codes.append(2)
            continue
        try:
            code, verdict = common.run_verifier(
                fixture_path, export_dir,
                run_dir / fixture_result["fixture_id"] / "verification", env)
        except DriverError as error:
            print(f"BLOCKED: {error}")
            exit_codes.append(2)
            continue
        exit_codes.append(code)
        turnover = verdict.get("turnover") or {}
        print(f"[{verdict.get('verdict', 'UNKNOWN')}] {fixture_result['fixture_file']} "
              f"(exit {code}) observed turnover {turnover.get('observed_usd_cents')} cents, "
              f"expected {turnover.get('expected_usd_cents')} cents")

    if not exit_codes:
        print("BLOCKED: no fixtures matched")
        return 2
    if any(code == 1 for code in exit_codes):
        print("verdict: FAIL")
        return 1
    if any(code == 2 for code in exit_codes):
        print("verdict: BLOCKED")
        return 2
    print("verdict: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
