#!/usr/bin/env python3
"""WP02 negative controls: the independent verifier must reject wrong money and swapped fills.

Runs the core verifier against the same export with deliberately wrong expectations:
- buyer turnover USD 33,000 (instead of USD 66,000)
- buyer turnover USD 99,000
- swapped sellers in the expected fills
- the verifier's own swap_sellers and double_count corruptions
Every control must exit 1 with the relevant check failing; the clean baseline must pass.

Exit codes: 0 all controls rejected, 1 a control was not rejected, 2 blocked evidence.
"""
from __future__ import annotations

import argparse
import copy
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

VERIFIER = ROOT / "tests" / "verification" / "verifier.py"


def locate_export(explicit: str | None) -> Path | None:
    if explicit:
        path = Path(explicit)
        return path if path.is_absolute() else ROOT / path
    latest = ROOT / "runs" / "latest-v1"
    candidates = []
    if latest.exists() or latest.is_symlink():
        candidates.append(latest)
    candidates.extend(sorted((ROOT / "runs").glob("*/journal-export"), reverse=True))
    for candidate in candidates:
        export = Path(candidate.resolve()) / "journal-export"
        if (candidate / "journal-export").is_dir():
            export = candidate / "journal-export"
        elif export.is_dir():
            pass
        if (export / "manifest.json").exists():
            return export
    return None


def run_verifier(fixture: Path, export: Path, out: Path, corrupt: str | None = None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, str(VERIFIER), "--fixture", str(fixture), "--run", str(export),
               "--out", str(out), "--quiet"]
    if corrupt:
        command.extend(["--corrupt", corrupt])
    result = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True, timeout=300)
    verdict_path = out / "verdict.json"
    verdict = json.loads(verdict_path.read_text()) if verdict_path.exists() else {}
    return {"exit_code": result.returncode, "verdict": verdict, "stderr": result.stderr[-800:]}


def failed_checks(verdict: dict) -> list[str]:
    return [check["name"] for check in verdict.get("checks", [])
            if check.get("status") in ("FAIL", "BLOCKED")]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--export-dir", default=None)
    parser.add_argument("--fixture", default=str(ROOT / "fixtures" / "two_fill.json"))
    parser.add_argument("--run-id", default=None)
    args = parser.parse_args()
    export = locate_export(args.export_dir)
    if export is None:
        print("BLOCKED: no journal export with manifest.json found; run demo_v1 first")
        return 2
    run_id = args.run_id or common.new_run_id("wp02-negative")
    run_dir = ROOT / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    fixture = json.loads(Path(args.fixture).read_text())
    controls = []
    results: list[dict] = []

    baseline = run_verifier(Path(args.fixture), export, run_dir / "baseline")
    results.append({"name": "clean_baseline", "expect": "PASS", "exit_code": baseline["exit_code"],
                    "failed_checks": failed_checks(baseline["verdict"])})

    def fixture_control(name: str, mutate) -> None:
        changed = copy.deepcopy(fixture)
        mutate(changed["expected"])
        path = run_dir / "fixtures" / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(changed, indent=2) + "\n")
        out = run_dir / name
        result = run_verifier(path, export, out)
        results.append({"name": name, "expect": "FAIL", "exit_code": result["exit_code"],
                        "failed_checks": failed_checks(result["verdict"]),
                        "fixture": str(path.relative_to(ROOT))})
        controls.append(name)

    fixture_control("turnover_33000",
                    lambda expected: expected.__setitem__("buyer_turnover_usd_cents", 3_300_000))
    fixture_control("turnover_99000",
                    lambda expected: expected.__setitem__("buyer_turnover_usd_cents", 9_900_000))

    def swap_sellers(expected: dict) -> None:
        fills = expected.get("fills") or []
        if len(fills) >= 2:
            fills[0]["seller"], fills[1]["seller"] = fills[1]["seller"], fills[0]["seller"]
    fixture_control("expected_swapped_sellers", swap_sellers)

    for corrupt_mode in ("swap_sellers", "double_count"):
        out = run_dir / f"corrupt_{corrupt_mode}"
        result = run_verifier(Path(args.fixture), export, out, corrupt=corrupt_mode)
        results.append({"name": f"corrupt_{corrupt_mode}", "expect": "FAIL",
                        "exit_code": result["exit_code"],
                        "failed_checks": failed_checks(result["verdict"])})
        controls.append(f"corrupt_{corrupt_mode}")

    passed = baseline["exit_code"] == 0 and all(
        result["exit_code"] == 1 for result in results[1:])
    manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "scope": "wp02-negative-controls",
        "export_dir": str(export.relative_to(ROOT)),
        "fixture": str(Path(args.fixture).relative_to(ROOT)),
        "git_sha": common.git_sha(),
        "controls": results,
        "verdict": "PASS" if passed else "FAIL",
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps({"verdict": manifest["verdict"], "controls": [
        {key: item[key] for key in ("name", "exit_code", "failed_checks")}
        for item in results]}, indent=2))
    print(f"evidence: {run_dir}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
