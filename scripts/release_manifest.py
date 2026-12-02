#!/usr/bin/env python3
"""Assemble the release manifest, committed evidence example and evidence archive.

Reads the newest demo and failure-matrix runs, records their identities, copies a compact
example into evidence/examples/<tag>/, writes releases/<tag>/manifest.json and SHA256SUMS and
builds an evidence archive under artifacts/ for attachment to the GitHub release.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def tool_versions() -> dict:
    def first_line(command: list[str]) -> str:
        try:
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            return (result.stdout or result.stderr).splitlines()[0].strip()
        except Exception:
            return "unknown"

    postgres = "unknown"
    try:
        result = subprocess.run(
            ["docker", "inspect", "postgres:16-alpine", "--format", "{{index .RepoDigests 0}}"],
            capture_output=True, text=True, check=False)
        if result.returncode == 0 and result.stdout.strip():
            postgres = result.stdout.strip()
    except Exception:
        pass
    return {
        "java": first_line(["java", "-version"]),
        "maven": first_line(["mvn", "-version"]),
        "python": first_line(["python3", "--version"]),
        "postgres_image": postgres,
    }


def latest_run(prefix: str) -> Path:
    candidates = sorted(common.RUNS.glob(prefix + "-*"))
    candidates = [path for path in candidates if path.is_dir() and not path.is_symlink()]
    if not candidates:
        raise SystemExit(f"no {prefix} run found under runs/")
    return candidates[-1]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", required=True, help="release tag, for example v0.2.0")
    parser.add_argument("--scope", default="core",
                        choices=["core", "recovery", "analytics", "sentinel", "assistant"])
    parser.add_argument("--demo-run", default=None)
    parser.add_argument("--chaos-run", default=None)
    args = parser.parse_args()

    recovery = args.scope == "recovery"
    ml_dir = None
    v2_dir = None
    if args.scope == "assistant":
        v2_dir = Path(args.demo_run) if args.demo_run else latest_run("v2-gate")
        v2 = json.loads((v2_dir / "v2-gate-manifest.json").read_text())
        demo_dir = None
        chaos_dir = None
        recovery = False
    elif args.scope == "sentinel":
        ml_dir = Path(args.demo_run) if args.demo_run else latest_run("ml-v1")
        ml = json.loads((ml_dir / "ml-v1-manifest.json").read_text())
        demo_dir = None
        chaos_dir = None
        recovery = False
    elif args.scope == "analytics":
        demo_dir = Path(args.demo_run) if args.demo_run else latest_run("v1-demo")
        chaos_dir = Path(args.chaos_run) if args.chaos_run else latest_run("v1-chaos")
        demo = json.loads((demo_dir / "demo-v1-manifest.json").read_text())
        chaos = json.loads((chaos_dir / "chaos-v1-manifest.json").read_text())
        bench = None
        try:
            bench_dir = latest_run("bench")
            bench = json.loads((bench_dir / "bench-manifest.json").read_text())
        except SystemExit:
            bench = None
        recovery = False
    elif recovery:
        demo_dir = Path(args.demo_run) if args.demo_run else latest_run("demo-v02")
        chaos_dir = Path(args.chaos_run) if args.chaos_run else latest_run("chaos-v02")
        demo = json.loads((demo_dir / "demo-v02-manifest.json").read_text())
        chaos = json.loads((chaos_dir / "chaos-v02-manifest.json").read_text())
    else:
        demo_dir = Path(args.demo_run) if args.demo_run else latest_run("demo")
        chaos_dir = Path(args.chaos_run) if args.chaos_run else latest_run("chaos")
        demo = json.loads((demo_dir / "demo-manifest.json").read_text())
        chaos = json.loads((chaos_dir / "result.json").read_text())

    example_dir = common.ROOT / "evidence" / "examples" / args.tag
    example_dir.mkdir(parents=True, exist_ok=True)
    if args.scope == "assistant":
        (example_dir / "v2-gate-manifest.json").write_text(json.dumps(v2, indent=2) + "\n")
        reports_root = common.ROOT / "runs" / "assistant"
        report_examples = example_dir / "reports"
        report_examples.mkdir(exist_ok=True)
        for incident_id in sorted({case["incident_id"] for case in
                                   (v2.get("ai01") or {}).get("results", [])}):
            incident_dir = reports_root / incident_id
            if not incident_dir.is_dir():
                continue
            target = report_examples / incident_id
            target.mkdir(exist_ok=True)
            for name in ("initial.json", "initial.md"):
                source = incident_dir / name
                if source.exists():
                    (target / name).write_text(source.read_text())
        corpus_copy = common.ROOT / "fixtures" / "v2_incidents" / "corpus-v1.json"
        if corpus_copy.exists():
            manifest_corpus = {
                "path": str(corpus_copy.relative_to(common.ROOT)),
                "sha256": sha256_file(corpus_copy),
                "corpus_id": (v2.get("corpus") or {}).get("corpus_id"),
                "incidents": len(json.loads(corpus_copy.read_text()).get("incidents", [])),
            }
            (example_dir / "corpus-reference.json").write_text(
                json.dumps(manifest_corpus, indent=2) + "\n")
        index_fixture = common.ROOT / "fixtures" / "assistant_index" / "index.json"
        if index_fixture.exists():
            (example_dir / "runbook-index-reference.json").write_text(json.dumps({
                "path": str(index_fixture.relative_to(common.ROOT)),
                "sha256": sha256_file(index_fixture),
                "entries": len(json.loads(index_fixture.read_text()).get("entries", [])),
            }, indent=2) + "\n")
    elif args.scope == "sentinel":
        evaluation_dir = ml_dir / "evaluation"
        for file_name in ("ml01.json", "ml02.json", "data-quality.json",
                          "thresholds-frozen.json"):
            source = evaluation_dir / file_name
            if source.exists():
                (example_dir / file_name).write_text(source.read_text())
        per_episode = evaluation_dir / "per-episode.jsonl"
        if per_episode.exists():
            (example_dir / "per-episode.jsonl").write_text(per_episode.read_text())
        corpus_manifest = ml_dir / "corpus" / "manifest.json"
        if corpus_manifest.exists():
            (example_dir / "corpus-manifest.json").write_text(corpus_manifest.read_text())
        regression = {
            mode: {
                "run_id": run.get("run_id"),
                "verdict": run.get("verdict"),
                "model_enabled": run.get("model_enabled"),
                "checks": run.get("checks"),
                "sentinel": run.get("sentinel"),
            }
            for mode, run in ml.get("regression", {}).items()
        }
        (example_dir / "regression-summary.json").write_text(
            json.dumps(regression, indent=2) + "\n")
    elif args.scope == "analytics":
        (example_dir / "demo-v1-manifest.json").write_text(json.dumps(demo, indent=2) + "\n")
        (example_dir / "chaos-v1-manifest.json").write_text(json.dumps(chaos, indent=2) + "\n")
        analytics_verdict = demo_dir / "verification-analytics" / "analytics-verdict.json"
        if analytics_verdict.exists():
            (example_dir / "analytics-verdict.json").write_text(analytics_verdict.read_text())
        if bench is not None:
            (example_dir / "bench-manifest.json").write_text(json.dumps(bench, indent=2) + "\n")
    elif recovery:
        verdict_path = demo_dir / "verification" / "verdict.json"
        if verdict_path.exists():
            (example_dir / "lost-reply-verdict.json").write_text(verdict_path.read_text())
        (example_dir / "demo-v02-manifest.json").write_text(json.dumps(demo, indent=2) + "\n")
        (example_dir / "chaos-v02-manifest.json").write_text(json.dumps(chaos, indent=2) + "\n")
    else:
        for fixture in demo["fixtures"]:
            verdict_path = demo_dir / fixture["fixture_id"] / "verification" / "verdict.json"
            if verdict_path.exists():
                target = example_dir / f"{fixture['fixture_id']}-verdict.json"
                target.write_text(verdict_path.read_text())
        (example_dir / "demo-manifest.json").write_text(json.dumps(demo, indent=2) + "\n")
        (example_dir / "chaos-result.json").write_text(json.dumps(chaos, indent=2) + "\n")
    example_readme = example_dir / "README.md"
    if args.scope == "assistant":
        example_readme.write_text(
            "# Committed acceptance example\n\n"
            f"Compact copy of the v2.0 assistant evidence for release `{args.tag}`.\n\n"
            "| File | Content |\n| --- | --- |\n"
            "| `v2-gate-manifest.json` | AI01 correctness, AI02 timing, AI03 offline isolation |\n"
            "| `reports/<incident>/initial.json`, `.md` | Preserved JSON-first report revisions per incident |\n"
            "| `corpus-reference.json` | Digest of the committed incident corpus |\n"
            "| `runbook-index-reference.json` | Digest of the committed runbook/ADR index |\n\n"
            "Full run directories and the complete report store are produced by `make v2-gate` and\n"
            "attached to the GitHub release as an evidence archive with checksums.\n")
    elif args.scope == "sentinel":
        example_readme.write_text(
            "# Committed acceptance example\n\n"
            f"Compact copy of the v1.1 Sentinel evidence for release `{args.tag}`.\n\n"
            "| File | Content |\n| --- | --- |\n"
            "| `ml01.json` | Held-out recall, improvement over the matched-budget rule baseline and false-alert rate |\n"
            "| `ml02.json` | Feature-ready scoring latency, cold start, warm-up, RAM and baseline results |\n"
            "| `data-quality.json` | Deterministic missing-field, schema-inconsistency and null-rate-shift checks |\n"
            "| `thresholds-frozen.json` | Thresholds frozen before the holdout |\n"
            "| `corpus-manifest.json` | Seeds, episode counts, normal session-hours and file digests |\n"
            "| `per-episode.jsonl` | Per-episode detections, missed/late/repeated alerts |\n"
            "| `regression-summary.json` | v1 regression with the model enabled and disabled |\n\n"
            "Full run directories are produced by `make ml-v1` and are attached to the GitHub release\n"
            "as an evidence archive with checksums.\n")
    elif args.scope == "analytics":
        example_readme.write_text(
            "# Committed acceptance example\n\n"
            f"Compact copy of the v1.0 analytical acceptance evidence for release `{args.tag}`.\n\n"
            "| File | Content |\n| --- | --- |\n"
            "| `demo-v1-manifest.json` | Acceptance trade, repeated delivery, common cut and checks |\n"
            "| `chaos-v1-manifest.json` | Failure-matrix result (F06-F09) |\n"
            "| `analytics-verdict.json` | Independent analytical verifier verdict at the cut |\n"
            "| `bench-manifest.json` | Measured durable-reply actuals and environment |\n\n"
            "Full run directories are produced by `make demo-v1`, `make chaos-v1` and `make bench-v1`\n"
            "and are attached to the GitHub release as an evidence archive with checksums.\n")
    elif recovery:
        example_readme.write_text(
            "# Committed acceptance example\n\n"
            f"Compact copy of the recovery acceptance evidence recorded for release `{args.tag}`.\n\n"
            "| File | Content |\n| --- | --- |\n"
            "| `demo-v02-manifest.json` | Lost-reply acceptance trade, RTO trials and per-check status |\n"
            "| `lost-reply-verdict.json` | Independent verifier verdict for the recovered journal |\n"
            "| `chaos-v02-manifest.json` | Recovery failure-matrix result (F03, F05, F09 database) |\n\n"
            "Full run directories are produced by `make demo-recovery` and `make chaos-recovery` and\n"
            "are attached to the GitHub release as an evidence archive with checksums.\n")
    else:
        example_readme.write_text(
            "# Committed acceptance example\n\n"
            f"Compact copy of the acceptance evidence recorded for release `{args.tag}`.\n\n"
            "| File | Content |\n| --- | --- |\n"
            "| `demo-manifest.json` | Acceptance fixture runs, per-check status and evidence paths |\n"
            "| `two-fill-verdict.json`, `one-fill-verdict.json` | Independent verifier verdicts |\n"
            "| `chaos-result.json` | Core failure-matrix result (F01, F02, F04, F10, F11) |\n\n"
            "Full run directories are produced by `make demo` and `make chaos-test` and are attached\n"
            "to the GitHub release as an evidence archive with checksums.\n")

    fixture_hashes = {
        name: {
            "sha256": sha256_file(common.FIXTURES / name),
            "book_hash": json.loads((common.FIXTURES / name).read_text())["expected"]["book_hash"],
        }
        for name in ("two_fill.json", "one_fill.json")
    }
    evidence_files = sorted(list(example_dir.glob("*.json")) + list(example_dir.glob("*.jsonl")))
    evidence_hashes = {path.name: sha256_file(path) for path in evidence_files}

    release_dir = common.ROOT / "releases" / args.tag
    release_dir.mkdir(parents=True, exist_ok=True)
    if args.scope == "assistant":
        acceptance = {
            "v2_run_id": v2["run_id"],
            "verdict": v2["verdict"],
            "ai01": v2.get("ai01"),
            "ai02": v2.get("ai02"),
            "ai03": v2.get("ai03"),
            "corpus": v2.get("corpus"),
            "catalogue_id": v2.get("catalogue_id"),
            "git_sha": v2.get("git_sha"),
        }
    elif args.scope == "sentinel":
        acceptance = {
            "ml_run_id": ml["run_id"],
            "verdict": ml["verdict"],
            "gate_summary": ml.get("gate_summary"),
            "corpus": ml.get("corpus"),
            "model_version": ml.get("model_version"),
            "feature_version": ml.get("feature_version"),
            "environment": ml.get("environment"),
            "regression": {
                mode: {"run_id": run.get("run_id"), "verdict": run.get("verdict"),
                       "model_enabled": run.get("model_enabled")}
                for mode, run in ml.get("regression", {}).items()
            },
        }
    elif args.scope == "analytics":
        acceptance = {
            "demo_run_id": demo["run_id"],
            "demo_verdict": demo["verdict"],
            "acceptance_trade": demo.get("acceptance_trade"),
            "repeated_delivery": demo.get("repeated_delivery"),
            "projection": demo.get("projection"),
            "checks": demo.get("checks"),
            "analytics_verdict": demo.get("analytics_verdict", {}).get("verdict"),
            "failure_matrix": {
                "run_id": chaos["run_id"],
                "verdict": chaos["verdict"],
                "matrix": chaos["matrix"],
                "checks": chaos["checks"],
            },
            "benchmark": None if bench is None else {
                "run_id": bench["run_id"],
                "comparisons": bench.get("comparisons"),
                "environment": bench.get("environment"),
            },
        }
    elif recovery:
        acceptance = {
            "demo_run_id": demo["run_id"],
            "demo_verdict": demo["verdict"],
            "lost_reply": demo.get("acceptance_trade"),
            "rto_trials": demo.get("rto_trials"),
            "rto_target_ms": demo.get("rto_target_ms"),
            "checks": demo.get("checks"),
            "failure_matrix": {
                "run_id": chaos["run_id"],
                "verdict": chaos["verdict"],
                "matrix": chaos["matrix"],
                "checks": chaos["checks"],
            },
        }
    else:
        acceptance = {
            "demo_run_id": demo["run_id"],
            "demo_verdict": demo["verdict"],
            "fixtures": [
                {
                    "fixture_id": fixture["fixture_id"],
                    "fixture_file": fixture["fixture_file"],
                    "status": fixture["status"],
                    "verifier": fixture.get("verdict"),
                    "receipts": len(fixture.get("receipts", [])),
                    "book_hash": fixture.get("book_hash"),
                    "verification": [check for check in fixture.get("checks", [])],
                }
                for fixture in demo["fixtures"]
            ],
            "failure_matrix": {
                "run_id": chaos["run_id"],
                "verdict": chaos["verdict"],
                "matrix": chaos["matrix"],
                "checks": chaos["checks"],
            },
        }
    manifest = {
        "release": args.tag,
        "scope": args.scope,
        "engine_version": common.engine_version(),
        "implementation_commit": common.git_sha(),
        "git_sha_note": "commit that produced the acceptance evidence",
        "tool_versions": tool_versions(),
        "licence": {"name": "Apache-2.0", "status": "confirmed by the repository owner",
                    "text_path": "LICENSE",
                    "text_sha256": sha256_file(common.ROOT / "LICENSE")},
        "acceptance": acceptance,
        "fixtures": fixture_hashes,
        "committed_evidence": evidence_hashes,
        "reproduction": ["make up-core", "make demo", "make verify", "make chaos-test"],
        "artifacts": f"artifacts/resilient-core-trading-{args.tag}-evidence.zip",
    }
    manifest_path = release_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")

    checksum_lines = []
    for path in sorted(list(example_dir.rglob("*")) + [manifest_path] + list(release_dir.glob("*.md"))):
        if path.is_file():
            checksum_lines.append(f"{sha256_file(path)}  {path.relative_to(common.ROOT).as_posix()}")
    (release_dir / "SHA256SUMS").write_text("\n".join(checksum_lines) + "\n")

    artifacts = common.ROOT / "artifacts"
    artifacts.mkdir(exist_ok=True)
    archive_path = artifacts / f"resilient-core-trading-{args.tag}-evidence.zip"
    if args.scope == "assistant":
        archive_dirs = [v2_dir]
        assistant_reports = common.ROOT / "runs" / "assistant"
        if assistant_reports.is_dir():
            archive_dirs.append(assistant_reports)
    elif args.scope == "sentinel":
        archive_dirs = [ml_dir]
    else:
        archive_dirs = [demo_dir, chaos_dir]
    if args.scope == "sentinel":
        for run in ml.get("regression", {}).values():
            run_path = common.RUNS / run.get("run_id", "")
            if run.get("run_id") and run_path.is_dir():
                archive_dirs.append(run_path)
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for directory in archive_dirs:
            for path in sorted(directory.rglob("*")):
                if path.is_file():
                    archive.write(path, Path(directory.name) / path.relative_to(directory))
        archive.write(manifest_path, f"{args.tag}/manifest.json")
        archive.write(release_dir / "SHA256SUMS", f"{args.tag}/SHA256SUMS")
    checksum = sha256_file(archive_path)
    (archive_path.parent / (archive_path.name + ".sha256")).write_text(
        f"{checksum}  {archive_path.name}\n")
    print(f"manifest: {manifest_path.relative_to(common.ROOT)}")
    print(f"example:  {example_dir.relative_to(common.ROOT)}")
    print(f"archive:  {archive_path.relative_to(common.ROOT)} ({checksum})")
    if args.scope == "assistant":
        print(f"verdicts: assistant {v2['verdict']}, gates "
              f"{ {key: v2.get(key, {}).get('verdict') for key in ('ai01', 'ai02', 'ai03')} }")
        return 0 if v2["verdict"] == "PASS" else 1
    if args.scope == "sentinel":
        print(f"verdicts: sentinel {ml['verdict']}, gates {ml.get('gate_summary')}")
        return 0 if ml["verdict"] == "PASS" else 1
    print(f"verdicts: demo {demo['verdict']}, chaos {chaos['verdict']}")
    return 0 if demo["verdict"] == "PASS" and chaos["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
