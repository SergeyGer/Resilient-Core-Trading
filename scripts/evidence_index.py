#!/usr/bin/env python3
"""Build and verify the final detached evidence index for a release.

The index is generated after testing. It names the exact candidate, required workflow runs, gate
verdicts and every published asset with its size and SHA-256. SHA256SUMS contains bare published names
only; the index is not listed inside itself and the checksum file does not need a checksum of itself.

CLI:
    python3 scripts/evidence_index.py build --input staging/index-input.json --assets-dir staging \
        --out-dir staging --index-name resilient-core-trading-v1.4.2-evidence-index.json
    python3 scripts/evidence_index.py verify --index dist/<index>.json --assets-dir dist \
        --expected-sha <candidate> --report dist/evidence-index-verification.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUMS_NAME = "SHA256SUMS"
ROLE_VALUES = {"film", "captions", "master-frame", "guard", "witness", "ci-evidence",
               "analytics-evidence", "receipt-matrix", "incident", "operators", "governance",
               "release-note", "manifest", "historical-example", "supporting"}
SUM_LINE = re.compile(r"^([0-9a-f]{64})  ([A-Za-z0-9][A-Za-z0-9._-]*)$")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def valid_sha(value: str | None) -> bool:
    return bool(value) and len(value) == 40 and all(ch in "0123456789abcdef" for ch in value)


def valid_name(name: str) -> bool:
    return (bool(name) and "/" not in name and "\\" not in name and ".." not in name
            and name not in (SUMS_NAME,) and not name.startswith("."))


def read_sums(path: Path) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for line_number, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip():
            continue
        match = SUM_LINE.match(line.strip())
        if not match:
            raise ValueError(f"invalid checksum line {line_number}: {line!r}")
        digest, name = match.groups()
        if not valid_name(name):
            raise ValueError(f"unsafe checksum filename {line_number}: {name!r}")
        entries.append((digest, name))
    return entries


def build_index(input_path: Path, assets_dir: Path, out_dir: Path,
                index_name: str = "evidence-index.json") -> dict:
    data = json.loads(Path(input_path).read_text())
    candidate = (data.get("candidate_sha") or "").strip()
    if not valid_sha(candidate):
        raise ValueError("candidate_sha must be a full 40-character lowercase SHA")
    tag = (data.get("tag") or "").strip()
    if not tag.startswith("v"):
        raise ValueError("tag must start with 'v'")
    if not valid_name(index_name) or not index_name.endswith(".json"):
        raise ValueError("index_name must be a bare .json filename")
    runs = data.get("runs") or []
    if not runs:
        raise ValueError("at least one workflow run is required")
    for run in runs:
        for field in ("workflow", "run_id", "html_url", "head_sha", "conclusion"):
            if not run.get(field):
                raise ValueError(f"run is missing {field}: {run!r}")
        if run["head_sha"] != candidate:
            raise ValueError(f"run {run['workflow']} head_sha does not match the candidate")
    gates = data.get("gates") or []
    if not gates:
        raise ValueError("at least one gate verdict is required")
    for gate in gates:
        if gate.get("verdict") not in ("PASS", "FAIL", "BLOCKED"):
            raise ValueError(f"gate {gate.get('id')} has invalid verdict")
    assets: list[dict] = []
    sources: dict[str, Path] = {}
    seen: set[str] = set()
    for item in data.get("assets") or []:
        name = item.get("name") or ""
        role = item.get("role") or "supporting"
        if not valid_name(name) or name == index_name:
            raise ValueError(f"invalid or self-referential asset name: {name!r}")
        if name in seen:
            raise ValueError(f"duplicate asset name: {name}")
        if role not in ROLE_VALUES:
            raise ValueError(f"invalid asset role {role!r} for {name}")
        source = Path(item.get("path") or assets_dir / name)
        if not source.is_absolute():
            source = assets_dir / source
        if not source.exists():
            raise FileNotFoundError(f"asset file missing: {source}")
        entry = {"name": name, "role": role, "size": source.stat().st_size,
                 "sha256": sha256_file(source)}
        for key in ("source_sha", "scope", "note"):
            if item.get(key):
                entry[key] = item[key]
        if role == "historical-example":
            if not valid_sha(entry.get("source_sha")):
                raise ValueError(f"historical example {name} needs a full source_sha")
            if not entry.get("scope"):
                raise ValueError(f"historical example {name} needs a scope")
        else:
            if entry.get("source_sha") and not valid_sha(entry["source_sha"]):
                raise ValueError(f"asset {name} has an invalid source_sha")
        assets.append(entry)
        sources[name] = source
        seen.add(name)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for entry in assets:
        source = sources[entry["name"]]
        destination = out_dir / entry["name"]
        if source.resolve() != destination.resolve():
            destination.write_bytes(source.read_bytes())
        if sha256_file(destination) != entry["sha256"]:
            raise ValueError(f"asset changed while staging: {entry['name']}")
    index = {
        "schema_version": 1,
        "tag": tag,
        "candidate_sha": candidate,
        "generated_by": data.get("generated_by") or "scripts/evidence_index.py",
        "generation_note": "Detached index generated after testing; this file does not list itself "
                           "and has no self-referential checksum.",
        "runs": runs,
        "gates": gates,
        "assets": assets,
        "notes": data.get("notes") or [],
    }
    index_path = out_dir / index_name
    index_path.write_text(json.dumps(index, indent=2) + "\n")
    names = [index_name] + [asset["name"] for asset in assets]
    if len(names) != len(set(names)):
        raise ValueError("duplicate published names in index")
    sums = "".join(f"{sha256_file(out_dir / name)}  {name}\n" for name in names)
    (out_dir / SUMS_NAME).write_text(sums)
    return {"index": str(index_path), "checksums": str(out_dir / SUMS_NAME),
            "assets": len(assets), "candidate_sha": candidate, "tag": tag}


def verify_index(index_path: Path, assets_dir: Path,
                 expected_sha: str | None = None) -> dict:
    index_path = Path(index_path)
    assets_dir = Path(assets_dir)
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "status": "PASS" if ok else "FAIL", "detail": detail})

    sums_path = assets_dir / SUMS_NAME
    check("checksums.present", sums_path.exists(), str(sums_path))
    if not sums_path.exists():
        return _verification(checks, None)
    try:
        sums = read_sums(sums_path)
    except ValueError as error:
        check("checksums.format", False, str(error))
        return _verification(checks, None)
    check("checksums.format", [name for _, name in sums] == list(dict.fromkeys(name for _, name in sums))
          and all(valid_name(name) for _, name in sums),
          f"{len(sums)} bare-name entries")
    sums_names = [name for _, name in sums]
    check("checksums.no_duplicates", len(sums_names) == len(set(sums_names)),
          f"{len(sums_names)} entries, {len(set(sums_names))} unique")
    check("checksums.bare_paths", all("/" not in name and "\\" not in name for name in sums_names),
          "all names are bare published filenames")
    digests: dict[str, str] = {}
    for digest, name in sums:
        path = assets_dir / name
        ok = path.is_file()
        if ok:
            actual = sha256_file(path)
            ok = actual == digest
            digests[name] = actual
        check(f"checksums.digest.{name}", ok, f"{name} digest")
    try:
        index = json.loads(index_path.read_text())
    except Exception as error:  # noqa: BLE001
        check("index.readable", False, str(error))
        return _verification(checks, None)
    check("index.readable", isinstance(index, dict), str(index_path))
    if not isinstance(index, dict):
        return _verification(checks, None)
    required = ("schema_version", "tag", "candidate_sha", "runs", "gates", "assets")
    for field in required:
        check(f"index.field.{field}", bool(index.get(field)) or field == "schema_version",
              f"{field}={index.get(field)!r}")
    candidate = (index.get("candidate_sha") or "").strip()
    check("index.candidate_sha", valid_sha(candidate), f"candidate={candidate or 'missing'}")
    if expected_sha:
        check("index.expected_sha", candidate == expected_sha,
              f"index={candidate} expected={expected_sha}")
    runs = index.get("runs") or []
    check("index.runs", bool(runs) and all(
        run.get("head_sha") == candidate for run in runs if isinstance(run, dict)),
        f"{len(runs)} runs tied to the candidate")
    assets = index.get("assets") or []
    names = [asset.get("name") for asset in assets if isinstance(asset, dict)]
    check("index.asset_count", len(assets) > 0, f"{len(assets)} assets")
    check("index.asset_names_unique", len(names) == len(set(names)),
          f"{len(names)} names, {len(set(names))} unique")
    check("index.no_self_asset", index_path.name not in names and SUMS_NAME not in names,
          "index and checksum file are not listed as assets")
    for asset in assets:
        if not isinstance(asset, dict):
            check("index.asset_entry", False, f"non-object asset: {asset!r}")
            continue
        name = asset.get("name")
        check(f"index.asset.{name}.name", bool(name) and valid_name(name), str(name))
        check(f"index.asset.{name}.role", asset.get("role") in ROLE_VALUES, str(asset.get("role")))
        path = assets_dir / str(name)
        check(f"index.asset.{name}.exists", path.is_file(), str(path))
        if path.is_file():
            actual = sha256_file(path)
            check(f"index.asset.{name}.size", path.stat().st_size == asset.get("size"),
                  f"{path.stat().st_size} vs {asset.get('size')}")
            check(f"index.asset.{name}.sha256", actual == asset.get("sha256"),
                  f"actual={actual} index={asset.get('sha256')}")
            if asset.get("role") == "historical-example":
                check(f"index.asset.{name}.historical_sha",
                      valid_sha(asset.get("source_sha")), str(asset.get("source_sha")))
                check(f"index.asset.{name}.historical_scope", bool(asset.get("scope")),
                      str(asset.get("scope")))
    expected_names = set(names) | {index_path.name}
    actual_sums = set(sums_names)
    check("index.sums_match_assets", expected_names == actual_sums,
          f"index={sorted(expected_names)} sums={sorted(actual_sums)}")
    known = expected_names | {SUMS_NAME}
    unexpected = sorted(path.name for path in assets_dir.iterdir()
                        if path.is_file() and path.name not in known)
    check("clean_directory.no_unexpected_files", not unexpected, f"unexpected={unexpected}")
    return _verification(checks, index)


def _verification(checks: list[dict], index: dict | None) -> dict:
    verdict = "PASS" if checks and all(item["status"] == "PASS" for item in checks) else "FAIL"
    return {"schema_version": 1, "verdict": verdict, "checks": checks,
            "candidate_sha": (index or {}).get("candidate_sha") if index else None,
            "tag": (index or {}).get("tag") if index else None}


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    build = sub.add_parser("build")
    build.add_argument("--input", required=True)
    build.add_argument("--assets-dir", required=True)
    build.add_argument("--out-dir", required=True)
    build.add_argument("--index-name", default="evidence-index.json")
    verify = sub.add_parser("verify")
    verify.add_argument("--index", required=True)
    verify.add_argument("--assets-dir", required=True)
    verify.add_argument("--expected-sha", default=None)
    verify.add_argument("--report", default=None)
    args = parser.parse_args()
    if args.action == "build":
        try:
            summary = build_index(Path(args.input), Path(args.assets_dir), Path(args.out_dir),
                                  args.index_name)
        except (ValueError, FileNotFoundError) as error:
            print(f"index build blocked: {error}")
            return 2
        print(json.dumps(summary, indent=2))
        return 0
    report = verify_index(Path(args.index), Path(args.assets_dir), args.expected_sha)
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"verdict": report["verdict"],
                      "failed": [item for item in report["checks"] if item["status"] != "PASS"]},
                     indent=2))
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
