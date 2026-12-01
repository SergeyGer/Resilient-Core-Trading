"""Tests for the CLI verifier, synthetic exported evidence and negative controls.

Run from the repository root::

    python3 -m unittest discover -s tests/verification -p 'test_*.py' -v
"""

from __future__ import annotations

import copy
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(HERE))
if HERE not in sys.path:  # pragma: no cover - discover already inserts the start directory
    sys.path.insert(0, HERE)

import synthetic  # noqa: E402  (local module)
import verifier  # noqa: E402  (local module)

TWO_FILL = os.path.join(REPO_ROOT, "fixtures", "two_fill.json")
ONE_FILL = os.path.join(REPO_ROOT, "fixtures", "one_fill.json")

TWO_FILL_BOOK_HASH = "6a073a87de5ac4c042e0858b45109fc73a02b1d393c23d243805b45a47dc1326"
ONE_FILL_BOOK_HASH = "d4877f4e9ba030dbabde8ea842093c3a21978b26230f10b2039c90d1ba80fd21"

VERDICT_KEYS = {
    "schema_version",
    "fixture_id",
    "fixture_path",
    "run_directory",
    "verdict",
    "exit_code",
    "checks",
    "differences",
    "canonical_executions",
    "turnover",
    "alerts",
    "source_positions",
    "client_intents",
    "first_mismatching_identifier",
}


def read_jsonl(path: str) -> list:
    with open(path, "r", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def write_jsonl(path: str, records: list) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n")


def read_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: str, payload: dict) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


class VerifierTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._temp = tempfile.TemporaryDirectory(prefix="rct-verifier-tests-")
        cls.addClassCleanup(cls._temp.cleanup)
        cls.root = cls._temp.name
        cls.two_fill_run = os.path.join(cls.root, "two-fill-run")
        cls.one_fill_run = os.path.join(cls.root, "one-fill-run")
        synthetic.build_synthetic_export(TWO_FILL, cls.two_fill_run)
        synthetic.build_synthetic_export(ONE_FILL, cls.one_fill_run)

    def run_verifier(
        self,
        fixture: str,
        run_dir: str,
        corrupt: str | None = None,
        *,
        out_dir: str | None = None,
    ) -> tuple[int, dict, str]:
        if out_dir is None:
            out_dir = tempfile.mkdtemp(dir=self.root, prefix="verdict-")
        argv = ["--fixture", fixture, "--run", run_dir, "--out", out_dir, "--quiet"]
        if corrupt:
            argv.extend(["--corrupt", corrupt])
        with redirect_stdout(io.StringIO()):
            code = verifier.main(argv)
        verdict_path = os.path.join(out_dir, "verdict.json")
        self.assertTrue(os.path.isfile(verdict_path), "verifier must write verdict.json")
        return code, read_json(verdict_path), verdict_path

    def copy_run(self, source: str) -> str:
        target = tempfile.mkdtemp(dir=self.root, prefix="run-copy-")
        destination = os.path.join(target, "run")
        shutil.copytree(source, destination)
        return destination

    @staticmethod
    def check(verdict: dict, name: str) -> dict:
        for check in verdict["checks"]:
            if check["name"] == name:
                return check
        raise AssertionError(f"check {name!r} not found in verdict")


class CleanRunTests(VerifierTestBase):
    def test_two_fill_clean_run_passes(self) -> None:
        code, verdict, _ = self.run_verifier(TWO_FILL, self.two_fill_run)

        self.assertEqual(code, 0)
        self.assertEqual(verdict["verdict"], "PASS")
        self.assertEqual(verdict["exit_code"], 0)
        self.assertEqual(verdict["fixture_id"], "two-fill")
        self.assertEqual(verdict["run_directory"], self.two_fill_run)
        self.assertIsNone(verdict["first_mismatching_identifier"])
        self.assertNotIn("corrupted_with", verdict)
        self.assertTrue(VERDICT_KEYS.issubset(verdict), VERDICT_KEYS - set(verdict))
        for check in verdict["checks"]:
            self.assertEqual(check["status"], "PASS", check)
            self.assertIn("expected", check)
            self.assertIn("observed", check)
            self.assertIn("detail", check)

        fills = verdict["canonical_executions"]
        self.assertEqual([fill["execution_id"] for fill in fills], ["fx1/3/1", "fx1/3/2"])
        self.assertEqual([fill["seller"] for fill in fills], ["S1", "S2"])
        self.assertEqual([fill["buyer"] for fill in fills], ["B", "B"])
        self.assertEqual([fill["lots"] for fill in fills], [300, 300])
        self.assertEqual([fill["price_ticks"] for fill in fills], [11_000, 11_000])

        self.assertEqual(verdict["turnover"]["observed_usd_cents"], 6_600_000)
        self.assertEqual(verdict["turnover"]["expected_usd_cents"], 6_600_000)
        self.assertEqual(verdict["turnover"]["delta_usd_cents"], 0)
        self.assertEqual(verdict["turnover"]["utilization_bps_observed"], 8250)
        self.assertEqual(verdict["turnover"]["utilization_bps_expected"], 8250)
        self.assertEqual(verdict["alerts"]["observed_counts"], {"80": 1, "100": 0})
        self.assertEqual(verdict["alerts"]["expected_counts"], {"80": 1, "100": 0})
        self.assertEqual(
            verdict["alerts"]["observed"][0]["trigger_execution_id"], "fx1/3/2"
        )

        hash_check = self.check(verdict, "book.canonical_hash")
        self.assertEqual(hash_check["observed"]["book_hash"], TWO_FILL_BOOK_HASH)
        self.assertEqual(hash_check["expected"]["book_hash"], TWO_FILL_BOOK_HASH)
        self.assertEqual(
            self.check(verdict, "book.hash_evidence")["observed"]["book_hash.txt"],
            TWO_FILL_BOOK_HASH,
        )
        self.assertEqual(
            verdict["source_positions"]["observed"]["canonical_execution_count"], 2
        )
        self.assertEqual(verdict["source_positions"]["observed"]["raw_delivery_count"], 2)
        self.assertEqual(
            verdict["source_positions"]["observed"]["last_execution_id"], "fx1/3/2"
        )
        intents = verdict["client_intents"]
        self.assertEqual([intent["resolution"] for intent in intents], ["accepted", "accepted", "accepted"])
        self.assertEqual(intents[-1]["command_id"], "buy-0001")

    def test_one_fill_clean_run_passes(self) -> None:
        code, verdict, _ = self.run_verifier(ONE_FILL, self.one_fill_run)
        self.assertEqual(code, 0)
        self.assertEqual(verdict["verdict"], "PASS")
        self.assertEqual(verdict["fixture_id"], "one-fill")
        self.assertEqual(
            self.check(verdict, "book.canonical_hash")["observed"]["book_hash"],
            ONE_FILL_BOOK_HASH,
        )
        self.assertEqual(verdict["turnover"]["observed_usd_cents"], 6_600_000)
        self.assertEqual(verdict["turnover"]["utilization_bps_observed"], 8250)
        self.assertEqual([fill["execution_id"] for fill in verdict["canonical_executions"]], ["fx2/2/1"])
        self.assertEqual(verdict["canonical_executions"][0]["seller"], "S")
        self.assertEqual(verdict["alerts"]["observed_counts"], {"80": 1, "100": 0})

    def test_verdict_json_is_written_to_the_requested_out_directory(self) -> None:
        out_dir = os.path.join(self.root, "explicit-out")
        code, verdict, path = self.run_verifier(TWO_FILL, self.two_fill_run, out_dir=out_dir)
        self.assertEqual(code, 0)
        self.assertEqual(path, os.path.join(out_dir, "verdict.json"))
        on_disk = read_json(path)
        self.assertEqual(on_disk["verdict"], "PASS")
        self.assertEqual(on_disk["checks"], verdict["checks"])


class CorruptionTests(VerifierTestBase):
    def test_missing_fill_fails_and_reports_33000(self) -> None:
        code, verdict, _ = self.run_verifier(
            TWO_FILL, self.two_fill_run, corrupt="missing_fill"
        )
        self.assertEqual(code, 1)
        self.assertEqual(verdict["verdict"], "FAIL")
        self.assertEqual(verdict["corrupted_with"], "missing_fill")
        self.assertEqual(verdict["turnover"]["observed_usd_cents"], 3_300_000)
        self.assertEqual(verdict["turnover"]["expected_usd_cents"], 6_600_000)
        self.assertEqual(verdict["turnover"]["delta_usd_cents"], -3_300_000)
        self.assertEqual(verdict["first_mismatching_identifier"], "fx1/3/2")
        self.assertEqual(verdict["alerts"]["observed_counts"], {"80": 0, "100": 0})
        turnover_check = self.check(verdict, "turnover.buyer_turnover")
        self.assertEqual(turnover_check["status"], "FAIL")
        self.assertEqual(turnover_check["observed"], 3_300_000)
        fields = {difference["field"]: difference for difference in verdict["differences"]}
        self.assertIn("turnover.buyer_turnover_usd_cents", fields)
        self.assertEqual(fields["turnover.buyer_turnover_usd_cents"]["observed"], 3_300_000)
        self.assertIn("turnover.utilization_bps", fields)
        self.assertIn("alerts.counts.80", fields)

    def test_double_count_fails_and_reports_99000(self) -> None:
        code, verdict, _ = self.run_verifier(
            TWO_FILL, self.two_fill_run, corrupt="double_count"
        )
        self.assertEqual(code, 1)
        self.assertEqual(verdict["verdict"], "FAIL")
        self.assertEqual(verdict["corrupted_with"], "double_count")
        self.assertEqual(verdict["turnover"]["observed_usd_cents"], 9_900_000)
        self.assertEqual(verdict["turnover"]["expected_usd_cents"], 6_600_000)
        self.assertEqual(verdict["turnover"]["delta_usd_cents"], 3_300_000)
        self.assertEqual(verdict["first_mismatching_identifier"], "fx1/3/3")
        self.assertEqual(verdict["alerts"]["observed_counts"], {"80": 1, "100": 1})
        self.assertEqual(verdict["alerts"]["expected_counts"], {"80": 1, "100": 0})
        self.assertIn("fx1/3/3", [fill["execution_id"] for fill in verdict["canonical_executions"]])

    def test_swap_sellers_fails_identity_not_money(self) -> None:
        code, verdict, _ = self.run_verifier(
            TWO_FILL, self.two_fill_run, corrupt="swap_sellers"
        )
        self.assertEqual(code, 1)
        self.assertEqual(verdict["verdict"], "FAIL")
        self.assertEqual(verdict["corrupted_with"], "swap_sellers")
        self.assertEqual(verdict["turnover"]["observed_usd_cents"], 6_600_000)
        self.assertEqual(verdict["turnover"]["expected_usd_cents"], 6_600_000)
        self.assertEqual(verdict["turnover"]["delta_usd_cents"], 0)
        self.assertEqual(verdict["first_mismatching_identifier"], "fx1/3/1")
        self.assertEqual(self.check(verdict, "turnover.buyer_turnover")["status"], "PASS")
        self.assertEqual(self.check(verdict, "alerts.expected_and_counts")["status"], "PASS")
        self.assertEqual(self.check(verdict, "executions.format_and_consistency")["status"], "FAIL")
        sellers = [
            (difference["field"], difference["expected"], difference["observed"])
            for difference in verdict["differences"]
            if ".seller" in difference["field"]
        ]
        self.assertTrue(sellers)
        self.assertEqual(sellers[0][1], "S1")
        self.assertEqual(sellers[0][2], "S2")

    def test_corruption_does_not_modify_the_run_directory(self) -> None:
        before = {}
        for name in verifier.REQUIRED_EXPORT_FILES:
            with open(os.path.join(self.two_fill_run, name), "rb") as handle:
                before[name] = handle.read()
        for mode in ("missing_fill", "double_count", "swap_sellers"):
            self.run_verifier(TWO_FILL, self.two_fill_run, corrupt=mode)
        for name in verifier.REQUIRED_EXPORT_FILES:
            with open(os.path.join(self.two_fill_run, name), "rb") as handle:
                self.assertEqual(handle.read(), before[name], f"{name} changed on disk")


class FixtureConsistencyTests(VerifierTestBase):
    def test_fixture_with_wrong_book_hash_fails_verification(self) -> None:
        fixture = read_json(TWO_FILL)
        fixture["expected"]["book_hash"] = "0" * 64
        fixture_path = os.path.join(self.root, "two-fill-wrong-hash.json")
        write_json(fixture_path, fixture)

        code, verdict, _ = self.run_verifier(fixture_path, self.two_fill_run)
        self.assertEqual(code, 1)
        self.assertEqual(verdict["verdict"], "FAIL")
        self.assertEqual(self.check(verdict, "fixture.oracle_reconciliation")["status"], "FAIL")
        self.assertEqual(self.check(verdict, "book.canonical_hash")["status"], "FAIL")
        self.assertEqual(verdict["turnover"]["observed_usd_cents"], 6_600_000)


class BlockedEvidenceTests(VerifierTestBase):
    def test_missing_export_file_is_blocked(self) -> None:
        run_dir = self.copy_run(self.two_fill_run)
        os.remove(os.path.join(run_dir, "events.jsonl"))
        code, verdict, _ = self.run_verifier(TWO_FILL, run_dir)
        self.assertEqual(code, 2)
        self.assertEqual(verdict["verdict"], "BLOCKED")
        self.assertEqual(verdict["exit_code"], 2)
        check = self.check(verdict, "evidence.export_files_present")
        self.assertEqual(check["status"], "BLOCKED")
        self.assertIn("events.jsonl", check["observed"]["missing_files"])
        self.assertEqual(verdict["first_mismatching_identifier"], "events.jsonl")
        self.assertIsNone(verdict["turnover"]["observed_usd_cents"])

    def test_missing_command_receipt_is_blocked(self) -> None:
        run_dir = self.copy_run(self.two_fill_run)
        receipts_path = os.path.join(run_dir, "receipts.jsonl")
        records = read_jsonl(receipts_path)
        write_jsonl(receipts_path, records[:-1])
        code, verdict, _ = self.run_verifier(TWO_FILL, run_dir)
        self.assertEqual(code, 2)
        self.assertEqual(verdict["verdict"], "BLOCKED")
        check = self.check(verdict, "receipts.reconciliation")
        self.assertEqual(check["status"], "BLOCKED")
        self.assertTrue(
            any(intent["resolution"] == "unresolved" for intent in verdict["client_intents"])
        )

    def test_missing_run_directory_is_blocked(self) -> None:
        code, verdict, _ = self.run_verifier(
            TWO_FILL, os.path.join(self.root, "does-not-exist")
        )
        self.assertEqual(code, 2)
        self.assertEqual(verdict["verdict"], "BLOCKED")

    def test_missing_fixture_is_blocked(self) -> None:
        code, verdict, _ = self.run_verifier(
            os.path.join(self.root, "missing-fixture.json"), self.two_fill_run
        )
        self.assertEqual(code, 2)
        self.assertEqual(verdict["verdict"], "BLOCKED")
        self.assertEqual(self.check(verdict, "fixture.available")["status"], "BLOCKED")


class DuplicateDeliveryTests(VerifierTestBase):
    def _append_duplicate_fill(self, run_dir: str, *, change_lots: int | None = None) -> None:
        events_path = os.path.join(run_dir, "events.jsonl")
        events = read_jsonl(events_path)
        trades = [event for event in events if event["event_type"] == "TradeExecuted"]
        duplicate = copy.deepcopy(trades[1])
        duplicate["event_index"] = 4
        duplicate["event_id"] = "fx1/3/4"
        if change_lots is not None:
            duplicate["payload"]["quantity_lots"] = change_lots
        events.append(duplicate)
        write_jsonl(events_path, events)
        manifest_path = os.path.join(run_dir, "manifest.json")
        manifest = read_json(manifest_path)
        manifest["event_count"] += 1
        write_json(manifest_path, manifest)

    def test_identical_duplicate_delivery_is_suppressed(self) -> None:
        run_dir = self.copy_run(self.two_fill_run)
        self._append_duplicate_fill(run_dir)
        code, verdict, _ = self.run_verifier(TWO_FILL, run_dir)
        self.assertEqual(code, 0, verdict["checks"])
        self.assertEqual(verdict["verdict"], "PASS")
        self.assertEqual(verdict["turnover"]["observed_usd_cents"], 6_600_000)
        self.assertEqual(len(verdict["canonical_executions"]), 2)
        self.assertEqual(verdict["source_positions"]["observed"]["raw_delivery_count"], 3)
        self.assertEqual(
            verdict["source_positions"]["observed"]["canonical_execution_count"], 2
        )

    def test_conflicting_duplicate_delivery_fails(self) -> None:
        run_dir = self.copy_run(self.two_fill_run)
        self._append_duplicate_fill(run_dir, change_lots=301)
        code, verdict, _ = self.run_verifier(TWO_FILL, run_dir)
        self.assertEqual(code, 1)
        self.assertEqual(verdict["verdict"], "FAIL")
        self.assertEqual(self.check(verdict, "executions.format_and_consistency")["status"], "FAIL")
        self.assertEqual(verdict["turnover"]["observed_usd_cents"], 6_600_000)


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
