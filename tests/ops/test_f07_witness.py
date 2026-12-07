"""Unit checks for the F07 publication witness projection and validation."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("f07_witness", ROOT / "scripts" / "f07_witness.py")
f07 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(f07)

SHA = "a" * 40


def evidence(verdict="PASS"):
    checks = [{"id": name, "status": "PASS"} for name in f07.REQUIRED_CHECKS]
    return {
        "schema_version": 1,
        "run_id": "v141-sink-crash-test",
        "git_sha": SHA,
        "topic": "executions.raw.v1",
        "target_execution_id": "fx1/3/2",
        "group": "connect-analytics-sink",
        "group_same": True,
        "baseline": {"target": {"topic_partition": "executions.raw.v1:2", "offset": 1}},
        "first_insert": {"committed_offsets": {}},
        "crash": {"committed_offsets": {}},
        "recovery": {"raw_execution_rows_before": 1, "raw_execution_rows_after": 2,
                     "committed_after_normal_flush": {"2": 2}},
        "layers": {"source_deliveries": 3, "same_offset_delivery_attempts": 2,
                   "unique_executions": 2, "turnover_usd_cents": 6_600_000},
        "verifiers": {"core": {"verdict": "PASS"}, "analytics": {"verdict": "PASS"}},
        "checks": checks,
        "verdict": verdict,
    }


class F07WitnessTest(unittest.TestCase):
    def test_complete_witness_passes(self):
        witness = f07.build_witness(evidence())
        report = f07.validate_witness(witness, SHA)
        self.assertEqual("PASS", report["verdict"], report["checks"])

    def test_wrong_candidate_sha_blocks(self):
        witness = f07.build_witness(evidence())
        report = f07.validate_witness(witness, "b" * 40)
        self.assertEqual("BLOCKED", report["verdict"])

    def test_uncommitted_offset_proof_required(self):
        source = evidence()
        for item in source["checks"]:
            if item["id"] == "F07.offset_not_committed":
                item["status"] = "FAIL"
        witness = f07.build_witness(source)
        report = f07.validate_witness(witness, SHA)
        self.assertEqual("BLOCKED", report["verdict"])

    def test_same_group_proof_required(self):
        source = evidence()
        source["group_same"] = False
        witness = f07.build_witness(source)
        report = f07.validate_witness(witness, SHA)
        self.assertEqual("BLOCKED", report["verdict"])

    def test_verifier_failure_blocks(self):
        source = evidence()
        source["verifiers"]["analytics"]["verdict"] = "FAIL"
        witness = f07.build_witness(source)
        report = f07.validate_witness(witness, SHA)
        self.assertEqual("BLOCKED", report["verdict"])

    def test_witness_file_round_trip(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "sink-crash-evidence.json"
            source.write_text(json.dumps(evidence()))
            witness = f07.extract_witness(source)
            target = root / "witness.json"
            target.write_text(json.dumps(witness))
            loaded = json.loads(target.read_text())
            self.assertEqual("PASS", f07.validate_witness(loaded, SHA)["verdict"])
            self.assertEqual(f07.sha256_file(source), witness["source_evidence_sha256"])


if __name__ == "__main__":
    unittest.main()
