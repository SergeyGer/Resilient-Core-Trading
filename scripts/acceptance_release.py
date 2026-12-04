#!/usr/bin/env python3
"""Package a passed certification run into a corrective acceptance release.

Reads the certification manifest (default: runs/latest-certify), verifies the bundle verdict,
writes the English release note, the release manifest, SHA256SUMS, a compact committed evidence
example and the evidence archive for attachment to the GitHub release.

Usage:
    python3 scripts/acceptance_release.py --tag v1.3.0 [--run-dir runs/certify-...]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

REPO = "https://github.com/SergeyGer/Resilient-Core-Trading"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def tool_line(command: list[str]) -> str:
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        return (result.stdout or result.stderr).splitlines()[0].strip()
    except Exception:
        return "unknown"


def resolve_run(run_dir: str | None) -> Path:
    if run_dir:
        path = Path(run_dir)
        if not path.is_absolute():
            path = ROOT / path
        return path
    latest = ROOT / "runs" / "latest-certify"
    if latest.exists() or latest.is_symlink():
        text = latest.read_text().strip() if latest.is_file() and not latest.is_symlink() else ""
        if text:
            return ROOT / "runs" / text
        return Path(latest.resolve())
    raise SystemExit("no certification run: pass --run-dir or create runs/latest-certify")


def percent(value: float) -> str:
    return f"{value:.2f}"


def sanitized(manifest: dict) -> dict:
    """Public evidence keeps the host class and capacity numbers, never a machine name."""
    copy = json.loads(json.dumps(manifest))
    host = copy.get("host")
    if isinstance(host, dict):
        host["hostname"] = host.get("host_class") or "declared host class"
        host.pop("machine", None)
    return copy


def render_release_note(tag: str, manifest: dict) -> str:
    grading = manifest.get("grading") or {}
    targets = manifest.get("targets") or {}
    steady = [run for run in manifest.get("runs", []) if run.get("kind") == "steady"]
    normal = [run for run in manifest.get("runs", []) if run.get("kind") == "normal"]
    burst = manifest.get("burst") or {}
    trials = manifest.get("failover_trials") or []
    host = manifest.get("host") or {}
    lines = [
        f"# {tag} - Acceptance certificate on the declared host class",
        "",
        "This corrective release publishes the v1.0 acceptance certificate for the declared host",
        "class under the owner-accepted targets in ADR 0010. Earlier releases and tags are unchanged;",
        "this release adds the certification campaign, its raw evidence and the acceptance matrix.",
        "",
        "## Accepted targets (declared host class, ADR 0010)",
        "",
        "| Target | Value |",
        "| --- | --- |",
        f"| Offered load | {manifest.get('traffic', {}).get('steady_offered_rate_per_second')} placements/s, "
        "120 s warm-up + 600 s measurement, three fresh runs |",
        f"| Unique accepted | >= {targets.get('min_accepted_per_second')}/s in every run |",
        "| Missing commands / capacity rejections | 0 / 0 |",
        f"| Durable-reply p99 | <= {targets.get('durable_p99_limit_us', 0) / 1000:.0f} ms |",
        f"| Matching p99 | <= {targets.get('matching_p99_limit_us', 0) / 1000:.0f} ms |",
        "| Replay after each run | verified (history chain and canonical checkpoint) |",
        "| Failover | 3 witnessed stops, RPO = 0, RTO < 3,000 ms |",
        "",
        "The original 5,000/s and p99 limits remain the capacity goal for the designated performance",
        "host class (ADR 0009); they are recorded separately and are not a prerequisite for this",
        "declared-host certificate.",
        "",
        "## Verification environment",
        "",
        f"- host class: {host.get('host_class') or 'declared host class'}, "
        f"{host.get('cpu_count')} vCPU, "
        f"{round((host.get('memory_total_bytes') or 0) / (1024 ** 3), 1)} GiB RAM, "
        f"kernel {host.get('kernel')}",
        f"- java: {host.get('java_version')}",
        f"- live database settings: {json.dumps(host.get('database_settings') or {})}",
        f"- implementation commit: `{manifest.get('git_sha')}`",
        f"- target profile: {manifest.get('target_profile', 'host-class')}",
        "- public evidence identifies the host by class only; machine names are not published "
        "(measurements and raw counters are unchanged)",
        "",
        "## Measured results",
        "",
        "| Run | Accepted/s | Durable p99 | Matching p99 | Missing commands | Replay | Trade reconciliation |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for run in steady:
        generator = run.get("generator") or {}
        window = generator.get("window") or {}
        histograms = generator.get("histograms") or {}
        durable = histograms.get("durable_reply") or {}
        matching = ((run.get("engine_timings") or {}).get("match") or {})
        replay = run.get("replay") or {}
        reconciliation = run.get("trade_reconciliation") or {}
        lines.append(
            f"| {run.get('label')} | {window.get('accepted_per_second')} | "
            f"{durable.get('p99_us', 0) / 1000:.1f} ms | {matching.get('p99_us', 0) / 1000:.2f} ms | "
            f"{(generator.get('counters') or {}).get('measured_missing_commands')} | "
            f"{replay.get('status')} | {'match' if reconciliation.get('matches') else 'MISMATCH'} |")
    lines.append("")
    if normal:
        run = normal[0]
        generator = run.get("generator") or {}
        lines.append(
            "Normal profile: offered "
            f"{(manifest.get('traffic') or {}).get('normal_offered_rate_per_second')}/s, accepted "
            f"{(generator.get('window') or {}).get('accepted_per_second')}/s, durable p99 "
            f"{((generator.get('histograms') or {}).get('durable_reply') or {}).get('p99_us', 0) / 1000:.1f} ms.")
        lines.append("")
    if burst:
        generator = burst.get("generator") or {}
        lines.append(
            "Burst profile: offered "
            f"{(manifest.get('traffic') or {}).get('burst_offered_rate_per_second')}/s, accepted "
            f"{(generator.get('window') or {}).get('accepted_per_second')}/s, explicit refusals "
            f"{(generator.get('counters') or {}).get('capacity_rejections')}, replay "
            f"{(burst.get('replay') or {}).get('status')}.")
        lines.append("")
    if trials:
        lines.append("| Failover | RTO | RPO missing | Probes |")
        lines.append("| --- | --- | --- | --- |")
        for trial in trials:
            lines.append(
                f"| {trial.get('trial')} | {trial.get('rto_ms')} ms | {trial.get('rpo_missing')} | "
                f"{trial.get('probes')} |")
        lines.append("")
    lines.extend([
        "## Bundle verdict",
        "",
        f"`{grading.get('verdict')}` - every steady run, replay, independent trade reconciliation,",
        "burst accounting and failover invariants were graded independently; missing instruments or",
        "evidence are BLOCKED, observed misses are FAIL.",
        "",
        "## Evidence",
        "",
        "- `resilient-core-trading-" + tag + "-evidence.zip` - full certification archive "
        "(manifest, raw generator runs, engine timings, host record, failover trials)",
        "- `SHA256SUMS` inside the release directory and a checksum sidecar on the release asset",
        f"- committed compact example: `evidence/examples/{tag}/`",
        "",
        "## Reproduction",
        "",
        "```bash",
        "make host-budget   # host record and flush-tail capability",
        "make certify-v1    # declared-host-class certification (this certificate)",
        "make certify-laptop # designated performance host (AVX/5,000/s capacity goal)",
        "```",
        "",
        "The durable-receipt contract, fencing, idempotency and recovery invariants are unchanged;",
        "the measured limits of the declared host and the capacity goal for the designated host are",
        "recorded in ADR 0008, ADR 0009 and ADR 0010.",
    ])
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", required=True, help="corrective release tag, for example v1.3.0")
    parser.add_argument("--run-dir", default=None)
    parser.add_argument("--force", action="store_true",
                        help="allow packaging a non-PASS bundle (records the failure)")
    args = parser.parse_args()
    run = resolve_run(args.run_dir)
    manifest_path = run / "manifest.json"
    if not manifest_path.exists():
        raise SystemExit(f"missing certification manifest: {manifest_path}")
    certification = json.loads(manifest_path.read_text())
    verdict = certification.get("verdict")
    if verdict != "PASS" and not args.force:
        raise SystemExit(f"certification verdict is {verdict}; refusing to publish without --force")

    release_dir = ROOT / "releases" / args.tag
    example_dir = ROOT / "evidence" / "examples" / args.tag
    release_dir.mkdir(parents=True, exist_ok=True)
    example_dir.mkdir(parents=True, exist_ok=True)

    certification = sanitized(certification)
    (release_dir / "README.md").write_text(render_release_note(args.tag, certification))
    (release_dir / "manifest.json").write_text(json.dumps(certification, indent=2) + "\n")

    # Compact committed example: manifest, acceptance matrix and the raw run files.
    (example_dir / "manifest.json").write_text(json.dumps(certification, indent=2) + "\n")
    (example_dir / "acceptance-matrix.md").write_text(
        render_release_note(args.tag, certification))
    raw_dir = example_dir / "raw"
    raw_dir.mkdir(exist_ok=True)
    for source in sorted((run / "raw").glob("*.json")):
        shutil.copy2(source, raw_dir / source.name)

    archive = ROOT / "artifacts" / f"resilient-core-trading-{args.tag}-evidence.zip"
    archive.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted(run.rglob("*")):
            if not path.is_file():
                continue
            if path == manifest_path:
                bundle.writestr(str(path.relative_to(run.parent)),
                                json.dumps(certification, indent=2) + "\n")
            else:
                bundle.write(path, path.relative_to(run.parent))
    archive_hash = sha256_file(archive)
    (archive.with_suffix(archive.suffix + ".sha256")).write_text(
        f"{archive_hash}  {archive.name}\n")

    tooling = {
        "java": tool_line(["java", "-version"]),
        "maven": tool_line(["mvn", "-version"]),
        "python": tool_line(["python3", "--version"]),
    }
    acceptance_manifest = {
        "schema_version": 1,
        "tag": args.tag,
        "scope": "acceptance",
        "repository": REPO,
        "implementation_commit": certification.get("git_sha"),
        "certification_run": run.name,
        "target_profile": certification.get("target_profile"),
        "verdict": verdict,
        "targets": certification.get("targets"),
        "traffic": certification.get("traffic"),
        "host": certification.get("host"),
        "grading": certification.get("grading"),
        "tooling": tooling,
        "evidence_archive": {"name": archive.name, "sha256": archive_hash,
                             "size_bytes": archive.stat().st_size},
        "example_files": sorted(str(path.relative_to(ROOT))
                                for path in example_dir.rglob("*") if path.is_file()),
        "release_note": str((release_dir / "README.md").relative_to(ROOT)),
    }
    (release_dir / "manifest.json").write_text(json.dumps(acceptance_manifest, indent=2) + "\n")
    sums = []
    for path in sorted(release_dir.iterdir()):
        if path.is_file() and path.name != "SHA256SUMS":
            sums.append(f"{sha256_file(path)}  {path.name}")
    sums.append(f"{archive_hash}  ../../artifacts/{archive.name}")
    (release_dir / "SHA256SUMS").write_text("\n".join(sums) + "\n")
    print(f"release directory: {release_dir}")
    print(f"committed example: {example_dir}")
    print(f"evidence archive: {archive} ({archive_hash[:16]}...)")
    print(f"verdict: {verdict}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
