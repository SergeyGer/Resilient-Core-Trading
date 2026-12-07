#!/usr/bin/env python3
"""Positive and failing controls for the detached evidence index and clean-directory verifier."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import evidence_index  # noqa: E402

SHA = "c" * 40
OLD_SHA = "d" * 40
INDEX_NAME = "resilient-core-trading-v1.4.2-evidence-index.json"


def fixture(root: Path) -> Path:
    assets = root / "staging"
    assets.mkdir(parents=True)
    files = {
        "resilient-core-trading-v1.4.2-demo.mp4": b"film-bytes",
        "resilient-core-trading-v1.4.2-film.srt": b"1\n00:00:00,000 --> 00:00:01,000\nA trade\n",
        "resilient-core-trading-v1.4.2-release-guard.json": json.dumps({"candidate_sha": SHA}).encode(),
        "resilient-core-trading-v1.4.2-f07-witness.json": json.dumps({"candidate_sha": SHA}).encode(),
        "historical-v1.4.1-guard.json": json.dumps({"candidate_sha": OLD_SHA}).encode(),
    }
    for name, content in files.items():
        (assets / name).write_bytes(content)
    input_data = {
        "schema_version": 1,
        "tag": "v1.4.2",
        "candidate_sha": SHA,
        "generated_by": "scripts/evidence_index_controls.py",
        "runs": [
            {"workflow": "CI", "run_id": 1, "html_url": "https://example.invalid/ci",
             "head_sha": SHA, "conclusion": "success"},
            {"workflow": "Analytics E2E", "run_id": 2, "html_url": "https://example.invalid/analytics",
             "head_sha": SHA, "conclusion": "success"},
        ],
        "gates": [{"id": f"R{index}", "verdict": "PASS", "evidence": ["control"]}
                  for index in range(1, 7)],
        "assets": [
            {"name": "resilient-core-trading-v1.4.2-demo.mp4", "role": "film"},
            {"name": "resilient-core-trading-v1.4.2-film.srt", "role": "captions"},
            {"name": "resilient-core-trading-v1.4.2-release-guard.json", "role": "guard"},
            {"name": "resilient-core-trading-v1.4.2-f07-witness.json", "role": "witness"},
            {"name": "historical-v1.4.1-guard.json", "role": "historical-example",
             "source_sha": OLD_SHA, "scope": "v1.4.1 release guard"},
        ],
    }
    (root / "input.json").write_text(json.dumps(input_data))
    evidence_index.build_index(root / "input.json", assets, assets, INDEX_NAME)
    return assets


def copy_clean(source: Path, target: Path) -> Path:
    target.mkdir(parents=True)
    for path in source.iterdir():
        if path.is_file():
            shutil.copy2(path, target / path.name)
    return target


def verify(directory: Path, expected_sha: str = SHA) -> dict:
    return evidence_index.verify_index(directory / INDEX_NAME, directory, expected_sha)


def control(name: str, expected: str, func) -> dict:
    try:
        report = func()
        actual = report["verdict"]
        detail = [item["name"] for item in report.get("checks", []) if item["status"] != "PASS"]
    except Exception as error:  # noqa: BLE001
        actual = "ERROR"
        detail = [str(error)]
    return {"name": name, "expected": expected, "actual": actual,
            "passed": actual == expected, "detail": detail}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "evidence" / "examples" / "v1.4.2" /
                                             "evidence-index-controls.json"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="evidence-index-controls-") as temporary:
        root = Path(temporary)
        staging = fixture(root)
        clean = copy_clean(staging, root / "clean")
        controls = [control("positive: clean directory with final index", "PASS",
                            lambda: verify(clean))]

        tampered = copy_clean(clean, root / "tampered")
        target = tampered / "resilient-core-trading-v1.4.2-demo.mp4"
        target.write_bytes(target.read_bytes() + b"x")
        controls.append(control("negative: one corrupted byte", "FAIL",
                                lambda: verify(tampered)))

        substituted = copy_clean(clean, root / "substituted")
        old = substituted / "resilient-core-trading-v1.4.2-release-guard.json"
        old.write_bytes((substituted / "historical-v1.4.1-guard.json").read_bytes())
        controls.append(control("negative: substituted prior guard", "FAIL",
                                lambda: verify(substituted)))

        missing = copy_clean(clean, root / "missing")
        (missing / "resilient-core-trading-v1.4.2-film.srt").unlink()
        controls.append(control("negative: missing published asset", "FAIL",
                                lambda: verify(missing)))

        unexpected = copy_clean(clean, root / "unexpected")
        (unexpected / "extra.txt").write_text("unindexed")
        controls.append(control("negative: unindexed file", "FAIL",
                                lambda: verify(unexpected)))

        controls.append(control("negative: candidate SHA mismatch", "FAIL",
                                lambda: verify(clean, expected_sha="e" * 40)))

        circular = json.loads((root / "input.json").read_text())
        circular["assets"].append({"name": INDEX_NAME, "role": "guard"})
        circular_input = root / "circular.json"
        circular_input.write_text(json.dumps(circular))
        circular_dir = copy_clean(staging, root / "circular")
        def build_circular():
            evidence_index.build_index(circular_input, circular_dir, circular_dir, INDEX_NAME)
            return {"verdict": "PASS", "checks": []}
        controls.append(control("negative: index listed inside itself", "ERROR",
                                build_circular))

        result = {
            "schema_version": 1,
            "index_builder": "scripts/evidence_index.py",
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
