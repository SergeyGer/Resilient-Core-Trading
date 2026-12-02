#!/usr/bin/env python3
"""Build the local runbook/ADR embedding index used by the v2.0 assistant.

The index is produced from the versioned runbooks and architecture decision records with the
locally staged embedding model. The resulting JSON (titles, paths, file digests and vectors) is the
offline search index; it is committed as a fixture and attached to the release evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OLLAMA_URL = "http://127.0.0.1:11434"
EMBED_MODEL = "nomic-embed-text"


def embed(text: str) -> list[float]:
    request = urllib.request.Request(
        f"{OLLAMA_URL}/api/embeddings",
        data=json.dumps({"model": EMBED_MODEL, "prompt": text}).encode(), method="POST")
    request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=120) as response:
        return [float(value) for value in json.load(response)["embedding"]]


def title_of(path: Path) -> str:
    for line in path.read_text().splitlines():
        if line.startswith("#"):
            return line.lstrip("# ").strip()
    return path.stem


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "artifacts" / "assistant-index" / "index.json"))
    parser.add_argument("--fixture-out", default=str(ROOT / "fixtures" / "assistant_index" / "index.json"))
    args = parser.parse_args()
    sources = sorted((ROOT / "docs" / "runbooks").glob("*.md")) + \
              sorted((ROOT / "docs" / "adr").glob("*.md"))
    entries = []
    for path in sources:
        text = path.read_text()
        payload = f"{title_of(path)}\n{text[:4000]}"
        try:
            vector = embed(payload)
        except OSError as error:
            print(f"BLOCKED: embeddings unavailable: {error}")
            return 2
        entries.append({
            "id": path.stem,
            "title": title_of(path),
            "path": path.relative_to(ROOT).as_posix(),
            "kind": "runbook" if "runbooks" in path.parts else "adr",
            "revision": hashlib.sha256(path.read_bytes()).hexdigest()[:12],
            "embedding": [round(value, 6) for value in vector],
        })
    index = {
        "schema_version": 1,
        "index_id": "assistant-runbook-index-v1",
        "embedding_model": EMBED_MODEL,
        "dimensions": len(entries[0]["embedding"]) if entries else 0,
        "entries": entries,
    }
    for target in (Path(args.out), Path(args.fixture_out)):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(index, separators=(",", ":")) + "\n")
    print(json.dumps({"entries": len(entries), "dimensions": index["dimensions"],
                      "out": args.out, "fixture": args.fixture_out}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
