"""Unit checks for the detached release evidence index and clean-directory verifier."""
import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("evidence_index", ROOT / "scripts" / "evidence_index.py")
evidence_index = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evidence_index)

SHA = "a" * 40
OLD = "b" * 40
INDEX = "evidence-index.json"


def make_fixture(root: Path) -> Path:
    assets = root / "staging"
    assets.mkdir()
    (assets / "film.mp4").write_bytes(b"film")
    (assets / "captions.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nA trade\n")
    (assets / "guard.json").write_text(json.dumps({"candidate_sha": SHA}))
    (assets / "old-guard.json").write_text(json.dumps({"candidate_sha": OLD}))
    data = {
        "tag": "v1.4.2", "candidate_sha": SHA,
        "runs": [{"workflow": "CI", "run_id": 1, "html_url": "https://example/1",
                  "head_sha": SHA, "conclusion": "success"},
                 {"workflow": "Analytics E2E", "run_id": 2, "html_url": "https://example/2",
                  "head_sha": SHA, "conclusion": "success"}],
        "gates": [{"id": "R1", "verdict": "PASS", "evidence": ["x"]}],
        "assets": [{"name": "film.mp4", "role": "film"},
                   {"name": "captions.srt", "role": "captions"},
                   {"name": "guard.json", "role": "guard"},
                   {"name": "old-guard.json", "role": "historical-example",
                    "source_sha": OLD, "scope": "historical release"}],
    }
    (root / "input.json").write_text(json.dumps(data))
    evidence_index.build_index(root / "input.json", assets, assets, INDEX)
    return assets


class EvidenceIndexTest(unittest.TestCase):
    def test_clean_directory_passes(self):
        with tempfile.TemporaryDirectory() as temporary:
            assets = make_fixture(Path(temporary))
            report = evidence_index.verify_index(assets / INDEX, assets, SHA)
            self.assertEqual("PASS", report["verdict"], report["checks"])

    def test_corrupted_byte_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            assets = make_fixture(Path(temporary))
            (assets / "film.mp4").write_bytes(b"filmx")
            report = evidence_index.verify_index(assets / INDEX, assets, SHA)
            self.assertEqual("FAIL", report["verdict"])

    def test_missing_asset_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            assets = make_fixture(Path(temporary))
            (assets / "captions.srt").unlink()
            report = evidence_index.verify_index(assets / INDEX, assets, SHA)
            self.assertEqual("FAIL", report["verdict"])

    def test_unindexed_file_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            assets = make_fixture(Path(temporary))
            (assets / "extra.txt").write_text("extra")
            report = evidence_index.verify_index(assets / INDEX, assets, SHA)
            self.assertEqual("FAIL", report["verdict"])

    def test_wrong_expected_candidate_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            assets = make_fixture(Path(temporary))
            report = evidence_index.verify_index(assets / INDEX, assets, "c" * 40)
            self.assertEqual("FAIL", report["verdict"])

    def test_self_referential_index_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            assets = make_fixture(root)
            data = json.loads((root / "input.json").read_text())
            data["assets"].append({"name": INDEX, "role": "guard"})
            (root / "circular.json").write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                evidence_index.build_index(root / "circular.json", assets, assets, INDEX)

    def test_historical_example_needs_source_sha_and_scope(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            assets = make_fixture(root)
            data = json.loads((root / "input.json").read_text())
            data["assets"] = [{"name": "old-guard.json", "role": "historical-example"}]
            (root / "bad.json").write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                evidence_index.build_index(root / "bad.json", assets, assets, INDEX)


if __name__ == "__main__":
    unittest.main()
