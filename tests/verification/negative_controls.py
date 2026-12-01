#!/usr/bin/env python3
"""F11 negative-control gate for the independent verifier.

Builds one synthetic, valid export for ``fixtures/two_fill.json`` and feeds the verifier four
observed datasets:

* ``clean``         -- no corruption; must exit 0 (PASS).
* ``missing_fill``  -- drop the second canonical execution; must exit 1 and observe USD 33,000.
* ``double_count``  -- repeat the second fill's monetary contribution; must exit 1 and observe
  USD 99,000.
* ``swap_sellers``  -- swap the two seller identities while the aggregate money is unchanged;
  must exit 1 on an identity comparison, with observed turnover still USD 66,000.

The corruption modes are applied by the verifier to a disposable in-memory copy of the observed
evidence.  This script verifies that the run directory is byte-identical after all four cases.

Usage::

    python3 tests/verification/negative_controls.py

Exit code 0 means every expectation held; 1 means at least one control did not behave as
required (or the verifier accepted a corrupted dataset).  CI uses this as the deliberately
failing verification fixture gate.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional

try:  # script execution
    import synthetic
except ImportError:  # pragma: no cover - package-style import
    from tests.verification import synthetic  # type: ignore

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(HERE))
FIXTURE = os.path.join(REPO_ROOT, "fixtures", "two_fill.json")
VERIFIER = os.path.join(HERE, "verifier.py")


def _tree_digest(directory: str) -> str:
    digest = hashlib.sha256()
    for name in sorted(os.listdir(directory)):
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        with open(path, "rb") as handle:
            digest.update(handle.read())
        digest.update(b"\0")
    return digest.hexdigest()


def _run_verifier(fixture: str, run_dir: str, out_dir: str, corrupt: Optional[str]) -> Dict[str, Any]:
    command = [
        sys.executable,
        VERIFIER,
        "--fixture",
        fixture,
        "--run",
        run_dir,
        "--out",
        out_dir,
        "--quiet",
    ]
    if corrupt:
        command.extend(["--corrupt", corrupt])
    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    verdict_path = os.path.join(out_dir, "verdict.json")
    verdict: Optional[Dict[str, Any]] = None
    if os.path.isfile(verdict_path):
        with open(verdict_path, "r", encoding="utf-8") as handle:
            verdict = json.load(handle)
    return {
        "returncode": completed.returncode,
        "stdout": completed.stdout.strip(),
        "stderr": completed.stderr.strip(),
        "verdict": verdict,
    }


def _check_case(
    name: str,
    corrupt: Optional[str],
    expected_exit: int,
    expected_verdict: str,
    expected_turnover: Optional[int],
    result: Dict[str, Any],
) -> List[str]:
    problems: List[str] = []
    if result["returncode"] != expected_exit:
        problems.append(f"exit {result['returncode']} != {expected_exit}")
    verdict = result["verdict"]
    if verdict is None:
        problems.append("verdict.json was not written")
        return problems
    if verdict.get("verdict") != expected_verdict:
        problems.append(f"verdict {verdict.get('verdict')} != {expected_verdict}")
    if corrupt:
        if verdict.get("corrupted_with") != corrupt:
            problems.append(f"corrupted_with {verdict.get('corrupted_with')!r} != {corrupt!r}")
    observed_turnover = verdict.get("turnover", {}).get("observed_usd_cents")
    if expected_turnover is not None and observed_turnover != expected_turnover:
        problems.append(f"observed turnover {observed_turnover} != {expected_turnover}")

    if name == "clean":
        failed = [check["name"] for check in verdict.get("checks", []) if check.get("status") != "PASS"]
        if failed:
            problems.append(f"clean run has non-PASS checks: {failed}")
    else:
        failed = [check["name"] for check in verdict.get("checks", []) if check.get("status") == "FAIL"]
        if not failed:
            problems.append("corrupted run has no FAIL check")
        if verdict.get("first_mismatching_identifier") in (None, ""):
            problems.append("corrupted run does not identify the affected execution or field")

    if name == "swap_sellers":
        expected_money = verdict.get("turnover", {}).get("expected_usd_cents")
        if observed_turnover != expected_money:
            problems.append(
                f"swap_sellers changed money: observed {observed_turnover} != expected {expected_money}"
            )
        seller_differences = [
            difference
            for difference in verdict.get("differences", [])
            if ".seller" in str(difference.get("field", ""))
        ]
        if not seller_differences:
            problems.append("swap_sellers failure does not name the seller identity")
        if not any(
            check.get("name") == "executions.format_and_consistency"
            or check.get("name") == "executions.match_expected"
            for check in verdict.get("checks", [])
            if check.get("status") == "FAIL"
        ):
            problems.append("swap_sellers failed only for reasons other than execution identity")
    return problems


def main(argv: Optional[List[str]] = None) -> int:  # noqa: ARG001 - CLI symmetry
    fixture = FIXTURE
    if not os.path.isfile(fixture):
        print(f"negative controls: fixture not found: {fixture}", file=sys.stderr)
        return 1
    if not os.path.isfile(VERIFIER):
        print(f"negative controls: verifier not found: {VERIFIER}", file=sys.stderr)
        return 1

    cases = [
        ("clean", None, 0, "PASS", 6_600_000),
        ("missing_fill", "missing_fill", 1, "FAIL", 3_300_000),
        ("double_count", "double_count", 1, "FAIL", 9_900_000),
        ("swap_sellers", "swap_sellers", 1, "FAIL", 6_600_000),
    ]

    failures: List[str] = []
    rows: List[Dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="rct-negative-controls-") as temp_dir:
        run_dir = os.path.join(temp_dir, "run")
        try:
            synthetic.build_synthetic_export(fixture, run_dir)
        except (OSError, ValueError) as exc:
            print(f"negative controls: cannot build synthetic export: {exc}", file=sys.stderr)
            return 1
        before = _tree_digest(run_dir)

        for index, (name, corrupt, expected_exit, expected_verdict, expected_turnover) in enumerate(cases):
            out_dir = os.path.join(temp_dir, f"verdict-{index}-{name}")
            result = _run_verifier(fixture, run_dir, out_dir, corrupt)
            problems = _check_case(
                name, corrupt, expected_exit, expected_verdict, expected_turnover, result
            )
            verdict = result["verdict"] or {}
            rows.append(
                {
                    "control": name,
                    "exit": result["returncode"],
                    "verdict": verdict.get("verdict", "MISSING"),
                    "observed": verdict.get("turnover", {}).get("observed_usd_cents"),
                    "expected": verdict.get("turnover", {}).get("expected_usd_cents"),
                    "first": verdict.get("first_mismatching_identifier"),
                    "ok": not problems,
                    "problems": problems,
                    "stderr": result["stderr"],
                }
            )
            failures.extend(f"{name}: {problem}" for problem in problems)

        after = _tree_digest(run_dir)
        if before != after:
            failures.append("run directory changed during negative controls; corruption leaked to disk")

    headers = ("control", "exit", "verdict", "observed", "expected", "first_mismatch", "result")
    table = [
        [
            row["control"],
            str(row["exit"]),
            row["verdict"],
            "" if row["observed"] is None else str(row["observed"]),
            "" if row["expected"] is None else str(row["expected"]),
            "" if row["first"] is None else str(row["first"]),
            "ok" if row["ok"] else "VIOLATION",
        ]
        for row in rows
    ]
    widths = [
        max(len(headers[column]), *(len(line[column]) for line in table)) if table else len(headers[column])
        for column in range(len(headers))
    ]
    print("  ".join(header.ljust(widths[index]) for index, header in enumerate(headers)))
    print("  ".join("-" * width for width in widths))
    for line in table:
        print("  ".join(value.ljust(widths[index]) for index, value in enumerate(line)))

    if failures:
        print()
        print("negative controls: FAILED", file=sys.stderr)
        for failure in failures:
            print(f"  - {failure}", file=sys.stderr)
        for row in rows:
            if not row["ok"] and row["stderr"]:
                print(f"  - {row['control']} verifier stderr: {row['stderr']}", file=sys.stderr)
        return 1

    print()
    print(f"negative controls: {len(rows)}/{len(cases)} expectations met; clean PASS, corruptions FAIL")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
