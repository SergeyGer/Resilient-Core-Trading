#!/usr/bin/env python3
"""Exercise the real release guard with a positive control and failing controls.

The controls use the production ReleaseGuard code and the production F07 witness validator, with an
in-memory workflow/artifact fixture. They prove that a green workflow alone is insufficient and that a
missing, failed, wrong-SHA or corrupt witness blocks publication.

Usage:
    python3 scripts/guard_controls.py --out evidence/examples/v1.4.2/guard-controls.json
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import release_guard  # noqa: E402

SHA = "a" * 40


def witness(sha: str = SHA, verdict: str = "PASS") -> dict:
    return {
        "schema_version": 1,
        "type": "F07_SAME_OFFSET_SINK_CRASH",
        "candidate_sha": sha,
        "run_id": "guard-control-run",
        "topic": "executions.raw.v1",
        "partition": 2,
        "target_offset": 1,
        "target_execution_id": "fx1/3/2",
        "consumer_group": "connect-analytics-sink",
        "same_consumer_group": True,
        "insert_before_commit": True,
        "committed_next_offset_before_crash": None,
        "committed_next_offset_at_crash": None,
        "committed_next_offset_after_recovery": 2,
        "same_offset_delivery_attempts": 2,
        "physical_rows_before_recovery": 1,
        "physical_rows_after_recovery": 2,
        "unique_executions": 2,
        "turnover_usd_cents": 6600000,
        "source_deliveries": 3,
        "verifiers": {"core": "PASS", "analytics": "PASS"},
        "required_checks_present": True,
        "required_checks": ["F07.insert_visible_before_commit"],
        "verdict": verdict,
    }


def archive(value: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr("f07-publication-witness.json", json.dumps(value))
    return buffer.getvalue()


def run(workflow: str, run_id: int, conclusion: str = "success") -> dict:
    return {"name": workflow, "id": run_id, "run_number": run_id,
            "html_url": f"https://example.invalid/runs/{run_id}", "head_sha": SHA,
            "head_branch": "main", "event": "push", "status": "completed",
            "conclusion": conclusion}


def jobs(conclusion: str = "success") -> dict:
    return {"jobs": [{"name": "candidate", "status": "completed", "conclusion": conclusion,
                      "html_url": "https://example.invalid/job"}]}


class Fetcher:
    def __init__(self, run_conclusions: dict | None = None, job_conclusion: str = "success"):
        self.run_conclusions = run_conclusions or {}
        self.job_conclusion = job_conclusion

    def __call__(self, path: str):
        if path.startswith("/repos/example/repo/actions/runs?"):
            return 200, {"workflow_runs": [
                run("CI", 1, self.run_conclusions.get("CI", "success")),
                run("Analytics E2E", 2, self.run_conclusions.get("Analytics E2E", "success")),
            ]}
        if "/actions/runs/" in path and path.endswith("/jobs?per_page=100"):
            return 200, jobs(self.job_conclusion)
        return 404, {"message": "not found"}


class ArtifactLoader:
    def __init__(self, content: bytes | None):
        self.content = content

    def __call__(self, run_id: int, name: str) -> bytes | None:
        return self.content


def evaluate(name: str, *, expected: str, archive_value: bytes | None,
             run_conclusions: dict | None = None, job_conclusion: str = "success") -> dict:
    guard = release_guard.ReleaseGuard(
        repo="example/repo", token="token", fetcher=Fetcher(run_conclusions, job_conclusion),
        artifact_loader=ArtifactLoader(archive_value))
    report = guard.evaluate(SHA)
    passed = report["verdict"] == expected
    return {"name": name, "expected": expected, "actual": report["verdict"], "passed": passed,
            "blocking_reasons": report["blocking_reasons"],
            "f07_witness": report.get("f07_witness")}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "evidence" / "examples" / "v1.4.2" /
                                             "guard-controls.json"))
    args = parser.parse_args()
    controls = [
        evaluate("positive: green workflows and complete F07 witness", expected="PASS",
                 archive_value=archive(witness())),
        evaluate("negative: F07 witness artifact missing", expected="BLOCKED", archive_value=None),
        evaluate("negative: F07 witness verdict FAIL", expected="BLOCKED",
                 archive_value=archive(witness(verdict="FAIL"))),
        evaluate("negative: F07 witness candidate SHA mismatch", expected="BLOCKED",
                 archive_value=archive(witness(sha="b" * 40))),
        evaluate("negative: corrupt F07 witness archive", expected="BLOCKED",
                 archive_value=b"not a zip"),
        evaluate("negative: required workflow conclusion failure", expected="BLOCKED",
                 archive_value=archive(witness()), run_conclusions={"Analytics E2E": "failure"}),
        evaluate("negative: required job skipped", expected="BLOCKED",
                 archive_value=archive(witness()), job_conclusion="skipped"),
    ]
    result = {
        "schema_version": 1,
        "guard": "scripts/release_guard.py",
        "witness_validator": "scripts/f07_witness.py",
        "candidate_fixture_sha": SHA,
        "controls": controls,
        "verdict": "PASS" if all(item["passed"] for item in controls) else "FAIL",
    }
    target = Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"verdict": result["verdict"],
                      "controls": [{"name": c["name"], "expected": c["expected"],
                                    "actual": c["actual"], "passed": c["passed"]}
                                   for c in controls]}, indent=2))
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
