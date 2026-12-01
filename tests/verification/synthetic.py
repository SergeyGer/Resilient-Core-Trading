"""Build a valid synthetic journal export directory from a golden fixture.

The Java engine does not need to exist for the verifier and its negative controls to run.
This module replays the fixture through the independent :mod:`oracle` and writes the export
layout of ``docs/contracts/journal-export-v1.md``:

``manifest.json``, ``book_position.json``, ``receipts.jsonl``, ``events.jsonl``,
``commands.jsonl``, ``state.json``, ``book_hash.txt``, ``snapshots.jsonl`` and ``timings.json``.

The exported evidence is deterministic: no wall-clock timestamp, random value or host path is
embedded in the files, so two builds of the same fixture are byte-identical.

Usage::

    python3 tests/verification/synthetic.py \
        --fixture fixtures/two_fill.json --out /tmp/run-two-fill
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, Mapping

try:  # script execution (python3 tests/verification/synthetic.py)
    import oracle
except ImportError:  # pragma: no cover - package-style import
    from tests.verification import oracle  # type: ignore

EXPORT_SCHEMA_VERSION = 1
ENGINE_VERSION = "0.1.0-synthetic"
LEASE_EXPIRY_PLACEHOLDER = "1970-01-01T00:00:00Z"

EXPORT_FILES = (
    "manifest.json",
    "book_position.json",
    "receipts.jsonl",
    "events.jsonl",
    "commands.jsonl",
    "state.json",
    "book_hash.txt",
    "snapshots.jsonl",
    "timings.json",
)


def load_fixture(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        fixture = json.load(handle)
    if not isinstance(fixture, dict):
        raise ValueError(f"fixture {path!r} must contain a JSON object")
    for key in ("fixture_id", "book_id", "session_id", "commands", "expected"):
        if key not in fixture:
            raise ValueError(f"fixture {path!r} is missing required key {key!r}")
    return fixture


def _write_json(path: str, payload: Mapping[str, Any]) -> None:
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _write_jsonl(path: str, records: list) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, separators=(",", ":"), ensure_ascii=False))
            handle.write("\n")


def _write_text(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def build_synthetic_export(fixture_path: str, out_dir: str) -> Dict[str, Any]:
    """Replay ``fixture_path`` with the oracle and write an export directory.

    Returns a small metadata dictionary (paths, manifest and canonical hash) for callers.
    """

    fixture = load_fixture(fixture_path)
    reference = fixture.get("reference_data", {})
    oracle_run = oracle.Oracle.replay_fixture(fixture)

    os.makedirs(out_dir, exist_ok=True)
    document = oracle_run.canonical_book()
    state_text = oracle.canonical_book_text(document)
    book_hash = oracle.canonical_book_hash(document)

    manifest = {
        "export_schema_version": EXPORT_SCHEMA_VERSION,
        "book_id": fixture["book_id"],
        "session_id": fixture["session_id"],
        "engine_version": ENGINE_VERSION,
        "git_sha": "unknown",
        "fixture_id": fixture["fixture_id"],
        "last_sequence": oracle_run.last_sequence,
        "book_hash": book_hash,
        "command_count": len(oracle_run.commands),
        "event_count": len(oracle_run.events),
        "receipt_count": len(oracle_run.receipts),
        "snapshot_count": len(oracle_run.snapshots),
        "first_command_seq": 1 if oracle_run.commands else 0,
        "last_command_seq": oracle_run.last_sequence,
    }
    book_position = {
        "book_id": fixture["book_id"],
        "session_id": fixture["session_id"],
        "owner": "synthetic-oracle",
        "epoch": 1,
        "lease_expires_at": LEASE_EXPIRY_PLACEHOLDER,
        "last_sequence": oracle_run.last_sequence,
        "last_book_hash": book_hash,
    }
    timings = {
        "clock": "monotonic",
        "source": "synthetic-oracle",
        "command_count": len(oracle_run.commands),
        "total_elapsed_ns": 0,
        "per_command_elapsed_ns": [0 for _ in oracle_run.commands],
    }

    _write_json(os.path.join(out_dir, "manifest.json"), manifest)
    _write_json(os.path.join(out_dir, "book_position.json"), book_position)
    _write_jsonl(os.path.join(out_dir, "receipts.jsonl"), oracle_run.receipts)
    _write_jsonl(os.path.join(out_dir, "events.jsonl"), oracle_run.events)
    _write_jsonl(os.path.join(out_dir, "commands.jsonl"), oracle_run.commands)
    _write_text(os.path.join(out_dir, "state.json"), state_text)
    _write_text(os.path.join(out_dir, "book_hash.txt"), book_hash)
    _write_jsonl(os.path.join(out_dir, "snapshots.jsonl"), oracle_run.snapshots)
    _write_json(os.path.join(out_dir, "timings.json"), timings)

    return {
        "out_dir": os.path.abspath(out_dir),
        "fixture_path": os.path.abspath(fixture_path),
        "fixture_id": fixture["fixture_id"],
        "book_hash": book_hash,
        "last_sequence": oracle_run.last_sequence,
        "manifest": manifest,
        "oracle": oracle_run,
        "buyer_id": reference.get("buyer_id"),
    }


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build a synthetic journal export directory from a golden fixture."
    )
    parser.add_argument("--fixture", required=True, help="path to the golden fixture JSON")
    parser.add_argument("--out", required=True, help="directory to write the export into")
    args = parser.parse_args(argv)

    try:
        result = build_synthetic_export(args.fixture, args.out)
    except (OSError, ValueError, oracle.OracleError) as exc:
        print(f"synthetic export failed: {exc}", file=sys.stderr)
        return 1
    print(f"synthetic export written to {result['out_dir']}")
    print(f"fixture={result['fixture_id']} last_sequence={result['last_sequence']}")
    print(f"book_hash={result['book_hash']}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
