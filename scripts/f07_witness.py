#!/usr/bin/env python3
"""Build and validate the F07 publication witness.

The witness is the small, stable projection of the recorded same-offset sink-crash evidence that the
release guard checks for the exact candidate SHA. It deliberately contains only facts a reviewer needs
to decide publication, not the full verifier dumps.

CLI:
    python3 scripts/f07_witness.py --evidence runs/<run>/sink-crash-evidence.json \
        --expected-sha <sha> --out artifacts/f07-publication-witness.json
    python3 scripts/f07_witness.py --check artifacts/f07-publication-witness.json --expected-sha <sha>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WITNESS_TYPE = "F07_SAME_OFFSET_SINK_CRASH"
SCHEMA_VERSION = 1
EXPECTED_TOPIC = "executions.raw.v1"
EXPECTED_TARGET_EXECUTION = "fx1/3/2"
EXPECTED_TURNOVER_USD_CENTS = 6_600_000
EXPECTED_UNIQUE_EXECUTIONS = 2
REQUIRED_CHECKS = (
    "F07.source_baseline",
    "F07.insert_visible_before_commit",
    "F07.offset_not_committed",
    "F07.crash_with_uncommitted_offset",
    "F07.same_offset_redelivered",
    "F07.recovered_position_past_target",
    "F07.source_oracle",
    "F07.final_business_projection",
    "F07.verifiers",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_map(evidence: dict) -> dict[str, dict]:
    return {item.get("id"): item for item in evidence.get("checks", []) if isinstance(item, dict)}


def build_witness(evidence: dict, source_evidence_sha256: str | None = None) -> dict:
    """Project one sink-crash evidence document into the publication witness."""
    baseline = evidence.get("baseline") or {}
    target = baseline.get("target") or {}
    layers = evidence.get("layers") or {}
    recovery = evidence.get("recovery") or {}
    first_insert = evidence.get("first_insert") or {}
    crash = evidence.get("crash") or {}
    group = evidence.get("group") or ""
    topic_partition = target.get("topic_partition") or ""
    partition = topic_partition.split(":")[1] if ":" in topic_partition else None
    try:
        partition = int(partition)
    except (TypeError, ValueError):
        partition = None
    target_offset = target.get("offset")
    try:
        target_offset = int(target_offset)
    except (TypeError, ValueError):
        target_offset = None
    first_committed = first_insert.get("committed_offsets") or {}
    crash_committed = crash.get("committed_offsets") or {}
    recovered_committed = recovery.get("committed_after_normal_flush") or {}
    partition_key = str(partition) if partition is not None else ""
    committed_before = first_committed.get(partition_key)
    committed_at_crash = crash_committed.get(partition_key)
    committed_after = recovered_committed.get(partition_key)
    verifiers = evidence.get("verifiers") or {}
    core_verdict = (verifiers.get("core") or {}).get("verdict")
    analytics_verdict = (verifiers.get("analytics") or {}).get("verdict")
    checks = _check_map(evidence)
    checks_passed = bool(evidence.get("checks")) and all(
        item.get("status") == "PASS" for item in evidence.get("checks", []))
    required_checks_present = all(name in checks and checks[name].get("status") == "PASS"
                                  for name in REQUIRED_CHECKS)
    witness = {
        "schema_version": SCHEMA_VERSION,
        "type": WITNESS_TYPE,
        "candidate_sha": (evidence.get("git_sha") or "").strip(),
        "run_id": evidence.get("run_id"),
        "topic": evidence.get("topic") or "",
        "partition": partition,
        "target_offset": target_offset,
        "target_execution_id": evidence.get("target_execution_id"),
        "consumer_group": group,
        "same_consumer_group": bool(evidence.get("group_same")),
        "insert_before_commit": bool(
            (checks.get("F07.insert_visible_before_commit") or {}).get("status") == "PASS"
            and (checks.get("F07.offset_not_committed") or {}).get("status") == "PASS"),
        "committed_next_offset_before_crash": committed_before,
        "committed_next_offset_at_crash": committed_at_crash,
        "committed_next_offset_after_recovery": committed_after,
        "same_offset_delivery_attempts": layers.get("same_offset_delivery_attempts"),
        "physical_rows_before_recovery": recovery.get("raw_execution_rows_before"),
        "physical_rows_after_recovery": recovery.get("raw_execution_rows_after"),
        "unique_executions": layers.get("unique_executions"),
        "turnover_usd_cents": layers.get("turnover_usd_cents"),
        "source_deliveries": layers.get("source_deliveries"),
        "verifiers": {"core": core_verdict, "analytics": analytics_verdict},
        "required_checks_present": required_checks_present,
        "checks_count": len(evidence.get("checks", [])),
        "source_evidence_sha256": source_evidence_sha256,
        "required_checks": list(REQUIRED_CHECKS),
        "verdict": "PASS" if (
            evidence.get("verdict") == "PASS" and checks_passed and required_checks_present
            and core_verdict == "PASS" and analytics_verdict == "PASS") else "FAIL",
    }
    return witness


def validate_witness(witness: dict, expected_sha: str | None = None) -> dict:
    """Validate the witness for publication and return a machine-readable result."""
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "status": "PASS" if ok else "FAIL", "detail": detail})

    check("witness.schema", witness.get("schema_version") == SCHEMA_VERSION,
          f"schema_version={witness.get('schema_version')}")
    check("witness.type", witness.get("type") == WITNESS_TYPE, f"type={witness.get('type')}")
    sha = (witness.get("candidate_sha") or "").strip()
    check("witness.candidate_sha",
          len(sha) == 40 and (not expected_sha or sha == expected_sha),
          f"candidate={sha or 'missing'} expected={expected_sha or 'not checked'}")
    check("witness.run_id", bool(witness.get("run_id")), f"run_id={witness.get('run_id')}")
    check("witness.topic", witness.get("topic") == EXPECTED_TOPIC,
          f"topic={witness.get('topic')}")
    check("witness.partition", isinstance(witness.get("partition"), int),
          f"partition={witness.get('partition')}")
    check("witness.target_offset", isinstance(witness.get("target_offset"), int),
          f"target_offset={witness.get('target_offset')}")
    check("witness.target_execution",
          witness.get("target_execution_id") == EXPECTED_TARGET_EXECUTION,
          f"target_execution_id={witness.get('target_execution_id')}")
    check("witness.consumer_group", bool(witness.get("consumer_group")),
          f"consumer_group={witness.get('consumer_group')}")
    check("witness.same_consumer_group", witness.get("same_consumer_group") is True,
          f"same_consumer_group={witness.get('same_consumer_group')}")
    check("witness.insert_before_commit", witness.get("insert_before_commit") is True,
          f"insert_before_commit={witness.get('insert_before_commit')}")
    check("witness.same_offset_delivery_attempts",
          witness.get("same_offset_delivery_attempts") == 2,
          f"same_offset_delivery_attempts={witness.get('same_offset_delivery_attempts')}")
    before = witness.get("committed_next_offset_before_crash")
    at_crash = witness.get("committed_next_offset_at_crash")
    after = witness.get("committed_next_offset_after_recovery")
    target_offset = witness.get("target_offset")
    check("witness.offset_uncommitted_before_crash",
          target_offset is not None and (at_crash is None or at_crash <= target_offset),
          f"at_crash={at_crash} target={target_offset}")
    check("witness.offset_committed_after_recovery",
          target_offset is not None and isinstance(after, int) and after > target_offset,
          f"after={after} target={target_offset}")
    check("witness.physical_rows_increased",
          isinstance(witness.get("physical_rows_after_recovery"), int)
          and isinstance(witness.get("physical_rows_before_recovery"), int)
          and witness["physical_rows_after_recovery"] > witness["physical_rows_before_recovery"],
          f"rows {witness.get('physical_rows_before_recovery')} -> "
          f"{witness.get('physical_rows_after_recovery')}")
    check("witness.unique_executions", witness.get("unique_executions") == EXPECTED_UNIQUE_EXECUTIONS,
          f"unique_executions={witness.get('unique_executions')}")
    check("witness.turnover", witness.get("turnover_usd_cents") == EXPECTED_TURNOVER_USD_CENTS,
          f"turnover_usd_cents={witness.get('turnover_usd_cents')}")
    check("witness.core_verifier", (witness.get("verifiers") or {}).get("core") == "PASS",
          f"core={(witness.get('verifiers') or {}).get('core')}")
    check("witness.analytics_verifier", (witness.get("verifiers") or {}).get("analytics") == "PASS",
          f"analytics={(witness.get('verifiers') or {}).get('analytics')}")
    check("witness.required_checks", witness.get("required_checks_present") is True,
          f"required_checks_present={witness.get('required_checks_present')}")
    check("witness.verdict", witness.get("verdict") == "PASS", f"verdict={witness.get('verdict')}")
    verdict = "PASS" if all(item["status"] == "PASS" for item in checks) else "BLOCKED"
    return {"schema_version": 1, "expected_sha": expected_sha,
            "candidate_sha": sha or None, "witness_verdict": witness.get("verdict"),
            "checks": checks, "verdict": verdict}


def extract_witness(evidence_path: Path) -> dict:
    evidence = json.loads(Path(evidence_path).read_text())
    return build_witness(evidence, source_evidence_sha256=sha256_file(Path(evidence_path)))


def latest_evidence(runs_root: Path) -> Path | None:
    candidates = sorted(Path(runs_root).glob("v141-sink-crash-*/sink-crash-evidence.json"),
                        key=lambda path: path.stat().st_mtime, reverse=True)
    return candidates[0] if candidates else None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", help="sink-crash-evidence.json path")
    parser.add_argument("--runs", default=str(ROOT / "runs"),
                        help="runs directory used when --evidence is omitted")
    parser.add_argument("--expected-sha", default=None)
    parser.add_argument("--out", default=None)
    parser.add_argument("--check", default=None, help="validate an existing witness JSON")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()
    if args.check:
        witness = json.loads(Path(args.check).read_text())
        result = validate_witness(witness, args.expected_sha)
        if not args.quiet:
            print(json.dumps(result, indent=2))
        print(f"F07 witness check: {result['verdict']}")
        return 0 if result["verdict"] == "PASS" else 1
    evidence_path = Path(args.evidence) if args.evidence else latest_evidence(Path(args.runs))
    if evidence_path is None or not evidence_path.exists():
        print(f"BLOCKED: no F07 evidence found under {args.runs}")
        return 1
    witness = extract_witness(evidence_path)
    validation = validate_witness(witness, args.expected_sha)
    witness["validation"] = validation
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(witness, indent=2) + "\n")
    if not args.quiet:
        print(json.dumps(witness, indent=2))
    print(f"F07 witness: {validation['verdict']} evidence={evidence_path}")
    return 0 if validation["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
