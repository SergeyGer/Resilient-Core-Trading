#!/usr/bin/env python3
"""v1.1 Sentinel gate: ML01, ML02, data-quality checks and the v1 regression in both modes.

Steps:
1. generate the labelled corpus from the deterministic generator (separate scenario seeds for
   training, calibration and holdout),
2. run the independent evaluator (frozen thresholds, per-episode results, latency and RAM),
3. run the v1.0 regression with the Sentinel model enabled and disabled,
4. write one evidence manifest and an immutable run directory.

Exit codes: 0 PASS, 1 FAIL, 2 BLOCKED.
"""
from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import servers  # noqa: E402
import v1_admin  # noqa: E402

EVALUATOR = "com.resilientcore.sentinel.SentinelMain"
MANIFEST_PATH = common.ROOT / "fixtures" / "ml_corpus" / "manifest.json"


def java_environment() -> dict:
    try:
        result = subprocess.run(["java", "-version"], capture_output=True, text=True, timeout=30)
        version = (result.stderr or result.stdout).splitlines()[:1]
    except OSError:
        version = ["java unavailable"]
    cpu = "unknown"
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.lower().startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    memory = 0
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                memory = int(line.split()[1]) * 1024
                break
    except OSError:
        pass
    return {"cpu": cpu, "cores": os.cpu_count(), "memory_bytes": memory,
            "java": version, "os": platform.platform()}


def run(command: list[str], timeout: int = 1800, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(command, cwd=str(common.ROOT), capture_output=True, text=True,
                          timeout=timeout, env=env)


def generate_corpus(run_dir: Path) -> Path:
    corpus = run_dir / "corpus"
    result = run([sys.executable, str(common.ROOT / "scripts" / "ml_corpus.py"),
                  "--out", str(corpus)], timeout=300)
    if result.returncode != 0:
        raise RuntimeError(f"corpus generation failed: {result.stderr[-500:]}")
    manifest = json.loads((corpus / "manifest.json").read_text())
    manifest["corpus_generator"] = "scripts/ml_corpus.py"
    manifest["raw_corpus_policy"] = (
        "the raw corpus is regenerated deterministically from the committed generator and seeds; "
        "the committed manifest pins the file digests and episode plan")
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2) + "\n")
    return corpus


def evaluate(corpus: Path, run_dir: Path) -> dict:
    evaluation = run_dir / "evaluation"
    environment = servers.base_env()
    completed = run(["java", "-cp", str(common.SENTINEL_JAR), EVALUATOR, "eval",
                     "--corpus", str(corpus), "--out", str(evaluation)], timeout=900,
                    env=environment)
    summary: dict = {"exit_code": completed.returncode}
    for file_name in ("evaluator.json", "ml01.json", "ml02.json", "data-quality.json",
                      "thresholds-frozen.json", "calibration-scores.json"):
        path = evaluation / file_name
        if path.exists():
            key = {"data-quality.json": "data_quality"}.get(
                file_name, file_name.replace(".json", ""))
            summary[key] = json.loads(path.read_text())
    if not (evaluation / "ml01.json").exists():
        summary["error"] = (completed.stderr or completed.stdout)[-800:]
    return summary


def run_regression(run_id: str, model_enabled: bool, run_dir: Path) -> dict:
    environment = dict(os.environ)
    environment["SENTINEL_MODEL_ENABLED"] = "true" if model_enabled else "false"
    started = time.monotonic()
    completed = run([sys.executable, str(common.ROOT / "scripts" / "demo_v1.py"),
                     "--run-id", run_id], timeout=1800, env=environment)
    elapsed = round(time.monotonic() - started, 1)
    result: dict = {"run_id": run_id, "model_enabled": model_enabled,
                    "exit_code": completed.returncode, "elapsed_seconds": elapsed}
    demo_dir = common.RUNS / run_id
    manifest_path = demo_dir / "demo-v1-manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
        result["verdict"] = manifest.get("verdict")
        result["checks"] = [
            {"id": check.get("id"), "status": check.get("status")}
            for check in manifest.get("checks", [])
        ]
        sentinel = (manifest.get("positions") or {}).get("sentinel") or {}
        result["sentinel"] = {
            "model_version": sentinel.get("model_version"),
            "feature_version": sentinel.get("feature_version"),
            "model_enabled": (sentinel.get("stats") or {}).get("model_enabled"),
            "alerts": {
                "model": (sentinel.get("stats") or {}).get("model_alerts"),
                "rule": (sentinel.get("stats") or {}).get("rule_alerts"),
                "published": (sentinel.get("stats") or {}).get("alerts_published"),
            },
        }
    else:
        result["verdict"] = "BLOCKED"
        result["error"] = (completed.stderr or completed.stdout)[-800:]
    return result


def regression_from_manifest(run_id: str) -> dict:
    demo_dir = common.RUNS / run_id
    manifest_path = demo_dir / "demo-v1-manifest.json"
    if not manifest_path.exists():
        return {"run_id": run_id, "verdict": "BLOCKED"}
    manifest = json.loads(manifest_path.read_text())
    sentinel = (manifest.get("positions") or {}).get("sentinel") or {}
    return {
        "run_id": run_id,
        "model_enabled": (sentinel.get("stats") or {}).get("model_enabled"),
        "verdict": manifest.get("verdict"),
        "checks": [{"id": check.get("id"), "status": check.get("status")}
                   for check in manifest.get("checks", [])],
        "sentinel": {
            "model_version": sentinel.get("model_version"),
            "feature_version": sentinel.get("feature_version"),
            "model_enabled": (sentinel.get("stats") or {}).get("model_enabled"),
            "alerts": {
                "model": (sentinel.get("stats") or {}).get("model_alerts"),
                "rule": (sentinel.get("stats") or {}).get("rule_alerts"),
                "published": (sentinel.get("stats") or {}).get("alerts_published"),
            },
        },
    }


def assemble(run_dir: Path, manifest: dict) -> str:
    ml01 = manifest["evaluation"].get("ml01", {})
    ml02 = manifest["evaluation"].get("ml02", {})
    data_quality = manifest["evaluation"].get("data_quality", {})
    regression_ok = all(run.get("verdict") == "PASS"
                        for run in manifest["regression"].values())
    sentinel_modes_ok = (manifest["regression"]["enabled"].get("sentinel", {})
                         .get("model_enabled") is True
                         and manifest["regression"]["disabled"].get("sentinel", {})
                         .get("model_enabled") is False)
    verdict = "PASS" if (ml01.get("verdict") == "PASS" and ml02.get("verdict") == "PASS"
                         and data_quality.get("all_cases_detected") is True
                         and regression_ok and sentinel_modes_ok) else "FAIL"
    manifest["verdict"] = verdict
    manifest["gate_summary"] = {
        "ML01": {"verdict": ml01.get("verdict"), "recall": ml01.get("recall"),
                 "improvement_over_baseline": ml01.get("improvement_over_baseline"),
                 "false_alerts_per_10_normal_hours":
                     ml01.get("false_alerts_per_10_normal_hours"),
                 "normal_session_hours": ml01.get("normal_holdout_session_hours")},
        "ML02": {"verdict": ml02.get("verdict"),
                 "scoring_p99_ms": (ml02.get("feature_ready_scoring") or {}).get("p99_ms"),
                 "ram_mb": ml02.get("ram_mb"),
                 "cold_start_ms": ml02.get("cold_start_ms")},
        "data_quality": data_quality.get("all_cases_detected"),
        "v1_regression_enabled": manifest["regression"]["enabled"].get("verdict"),
        "v1_regression_disabled": manifest["regression"]["disabled"].get("verdict"),
        "sentinel_mode_switch_visible": sentinel_modes_ok,
    }
    common.write_json(run_dir / "ml-v1-manifest.json", manifest)
    latest = common.RUNS / "latest-ml"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    latest.symlink_to(run_dir.name)
    print(json.dumps(manifest["gate_summary"], indent=2))
    print(f"evidence: {run_dir}")
    print(f"verdict: {verdict}")
    return verdict


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description="v1.1 Sentinel gate driver")
    parser.add_argument("--finalize", default=None,
                        help="recompute the manifest for an existing ml-v1 run directory")
    args = parser.parse_args()
    if args.finalize:
        run_dir = common.RUNS / args.finalize
        manifest = json.loads((run_dir / "ml-v1-manifest.json").read_text())
        evaluation = {}
        evaluation_dir = run_dir / "evaluation"
        for file_name in ("evaluator.json", "ml01.json", "ml02.json", "data-quality.json",
                          "thresholds-frozen.json", "calibration-scores.json"):
            path = evaluation_dir / file_name
            if path.exists():
                key = {"data-quality.json": "data_quality"}.get(
                    file_name, file_name.replace(".json", ""))
                evaluation[key] = json.loads(path.read_text())
        manifest["evaluation"] = evaluation
        corpus_manifest = run_dir / "corpus" / "manifest.json"
        if corpus_manifest.exists():
            manifest["corpus"] = json.loads(corpus_manifest.read_text())
        suffix = args.finalize.split("-")[-1]
        manifest["regression"] = {
            "enabled": regression_from_manifest(f"v1-regression-enabled-{suffix}"),
            "disabled": regression_from_manifest(f"v1-regression-disabled-{suffix}"),
        }
        return 0 if assemble(run_dir, manifest) == "PASS" else 1
    try:
        common.ensure_built(require_recovery=True)
        if not common.SENTINEL_JAR.exists():
            raise common.DriverError("the Sentinel jar is missing; run make build")
    except common.DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    run_id = common.new_run_id("ml-v1")
    run_dir = common.RUNS / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    print(f"run: {run_id}")
    manifest: dict = {
        "schema_version": 1,
        "run_id": run_id,
        "release_scope": "v1.1 Sentinel",
        "git_sha": common.git_sha(),
        "engine_version": common.engine_version(),
        "model_version": "hst-ensemble-v1",
        "feature_version": "sentinel-features-v1",
        "environment": java_environment(),
        "reproduction": "make ml-v1",
    }
    try:
        corpus = generate_corpus(run_dir)
        print("[1/3] corpus generated")
        manifest["corpus"] = json.loads((corpus / "manifest.json").read_text())
        manifest["evaluation"] = evaluate(corpus, run_dir)
        print("[2/3] evaluator done")
        v1_admin.ensure_up()
        suffix = run_id.split("-")[-1]
        enabled_run = run_regression(f"v1-regression-enabled-{suffix}", True)
        disabled_run = run_regression(f"v1-regression-disabled-{suffix}", False)
        manifest["regression"] = {"enabled": enabled_run, "disabled": disabled_run}
        print("[3/3] v1 regression done (model enabled and disabled)")
    except Exception as error:  # noqa: BLE001 - a driver failure is a blocked run
        manifest["verdict"] = "BLOCKED"
        manifest["error"] = f"{type(error).__name__}: {error}"
        common.write_json(run_dir / "ml-v1-manifest.json", manifest)
        print(f"BLOCKED: {error}")
        return 2
    return 0 if assemble(run_dir, manifest) == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
