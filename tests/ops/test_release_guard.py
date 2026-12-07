"""Unit checks for the tested-SHA release publication guard."""
import importlib.util
import io
import json
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("release_guard", ROOT / "scripts" / "release_guard.py")
release_guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release_guard)

SHA = "a" * 40
REPO = "example/repo"


def run(workflow, run_id, conclusion="success", status="completed", branch="main"):
    return {"name": workflow, "id": run_id, "run_number": run_id, "html_url": f"https://example/{run_id}",
            "head_sha": SHA, "head_branch": branch, "event": "push", "status": status,
            "conclusion": conclusion}


def jobs(prefix, conclusion="success", status="completed"):
    return {"jobs": [{"name": f"{prefix}-job", "status": status, "conclusion": conclusion,
                      "html_url": f"https://example/{prefix}"}]}


class FakeFetcher:
    def __init__(self, runs, jobs_by_prefix):
        self.runs = runs
        self.jobs_by_prefix = jobs_by_prefix

    def __call__(self, path):
        if path.startswith("/repos/example/repo/actions/runs?"):
            return 200, {"workflow_runs": self.runs}
        if "/actions/runs/" in path and path.endswith("/jobs?per_page=100"):
            run_id = path.split("/actions/runs/")[1].split("/")[0]
            prefix = f"job-{run_id}"
            data = self.jobs_by_prefix.get(int(run_id), jobs(prefix))
            return 200, data
        return 404, {"message": "not found"}


def valid_witness(sha=SHA):
    return {
        "schema_version": 1,
        "type": "F07_SAME_OFFSET_SINK_CRASH",
        "candidate_sha": sha,
        "run_id": "v141-sink-crash-test",
        "topic": "executions.raw.v1",
        "partition": 2,
        "target_offset": 1,
        "target_execution_id": "fx1/3/2",
        "consumer_group": "connect-analytics-sink",
        "same_consumer_group": True,
        "insert_before_commit": True,
        "committed_next_offset_before_crash": None,
        "committed_next_offset_at_crash": None,
        "committed_next_offset_after_recovery": 2,
        "same_offset_delivery_attempts": 2,
        "physical_rows_before_recovery": 1,
        "physical_rows_after_recovery": 2,
        "unique_executions": 2,
        "turnover_usd_cents": 6600000,
        "source_deliveries": 3,
        "verifiers": {"core": "PASS", "analytics": "PASS"},
        "required_checks_present": True,
        "required_checks": ["F07.insert_visible_before_commit"],
        "verdict": "PASS",
    }


def artifact_zip(witness):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        bundle.writestr("f07-publication-witness.json", json.dumps(witness))
    return buffer.getvalue()


class FakeArtifactLoader:
    def __init__(self, archive=None, missing=False):
        self.archive = archive if archive is not None else artifact_zip(valid_witness())
        self.missing = missing

    def __call__(self, run_id, name):
        if self.missing:
            return None
        if self.archive == "not-a-zip":
            return b"not a zip"
        return self.archive


def guard(runs, jobs_by_prefix=None, workflows=("CI", "Analytics E2E"), artifact_loader=None):
    return release_guard.ReleaseGuard(
        repo=REPO, token="token", fetcher=FakeFetcher(runs, jobs_by_prefix or {}),
        workflows=workflows, artifact_loader=artifact_loader or FakeArtifactLoader())


class ReleaseGuardTest(unittest.TestCase):
    def test_passing_candidate_is_accepted(self):
        report = guard([run("CI", 1), run("Analytics E2E", 2)]).evaluate(SHA)
        self.assertEqual("PASS", report["verdict"], report["blocking_reasons"])
        self.assertEqual(2, len(report["workflows"]))

    def test_missing_required_workflow_blocks(self):
        report = guard([run("CI", 1)]).evaluate(SHA)
        self.assertEqual("BLOCKED", report["verdict"])
        self.assertTrue(any("no run" in reason for reason in report["blocking_reasons"]))

    def test_failed_workflow_blocks(self):
        report = guard([run("CI", 1, conclusion="failure"), run("Analytics E2E", 2)]).evaluate(SHA)
        self.assertEqual("BLOCKED", report["verdict"])

    def test_cancelled_workflow_blocks(self):
        report = guard([run("CI", 1, conclusion="cancelled"), run("Analytics E2E", 2)]).evaluate(SHA)
        self.assertEqual("BLOCKED", report["verdict"])

    def test_in_progress_workflow_blocks(self):
        report = guard([run("CI", 1, conclusion=None, status="in_progress"),
                        run("Analytics E2E", 2)]).evaluate(SHA)
        self.assertEqual("BLOCKED", report["verdict"])

    def test_failed_job_blocks_even_when_run_is_green(self):
        jobs_by_prefix = {1: jobs("ci", conclusion="failure")}
        report = guard([run("CI", 1), run("Analytics E2E", 2)], jobs_by_prefix).evaluate(SHA)
        self.assertEqual("BLOCKED", report["verdict"])

    def test_skipped_job_blocks(self):
        jobs_by_prefix = {1: jobs("ci", conclusion="skipped")}
        report = guard([run("CI", 1), run("Analytics E2E", 2)], jobs_by_prefix).evaluate(SHA)
        self.assertEqual("BLOCKED", report["verdict"])

    def test_short_sha_is_rejected(self):
        with self.assertRaises(release_guard.GuardBlocked):
            guard([run("CI", 1), run("Analytics E2E", 2)]).evaluate("abc123")

    def test_run_from_another_branch_is_not_a_candidate(self):
        report = guard([run("CI", 1, branch="feature"), run("Analytics E2E", 2)]).evaluate(SHA)
        self.assertEqual("BLOCKED", report["verdict"])

    def test_missing_f07_witness_blocks_green_workflows(self):
        report = guard([run("CI", 1), run("Analytics E2E", 2)],
                       artifact_loader=FakeArtifactLoader(missing=True)).evaluate(SHA)
        self.assertEqual("BLOCKED", report["verdict"])
        self.assertTrue(any("F07 witness" in reason and "missing" in reason
                            for reason in report["blocking_reasons"]))

    def test_failed_f07_witness_blocks_green_workflows(self):
        witness = valid_witness()
        witness["verdict"] = "FAIL"
        report = guard([run("CI", 1), run("Analytics E2E", 2)],
                       artifact_loader=FakeArtifactLoader(artifact_zip(witness))).evaluate(SHA)
        self.assertEqual("BLOCKED", report["verdict"])
        self.assertEqual("BLOCKED", report["f07_witness"]["status"])

    def test_f07_witness_for_wrong_sha_blocks(self):
        witness = valid_witness(sha="b" * 40)
        report = guard([run("CI", 1), run("Analytics E2E", 2)],
                       artifact_loader=FakeArtifactLoader(artifact_zip(witness))).evaluate(SHA)
        self.assertEqual("BLOCKED", report["verdict"])
        self.assertTrue(any("candidate_sha" in item["name"]
                            for item in report["f07_witness"]["validation"]["checks"]
                            if item["status"] != "PASS"))

    def test_corrupt_f07_witness_archive_blocks(self):
        report = guard([run("CI", 1), run("Analytics E2E", 2)],
                       artifact_loader=FakeArtifactLoader("not-a-zip")).evaluate(SHA)
        self.assertEqual("BLOCKED", report["verdict"])
        self.assertIn("not a ZIP", report["f07_witness"]["reason"])


if __name__ == "__main__":
    unittest.main()


class ArtifactDownloadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        received = {}
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/api/artifact":
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{self.server.server_address[1]}/blob")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                received["authorization"] = self.headers.get("Authorization")
                body = b"artifact-bytes"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *args):
                pass
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.received = received
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/api/artifact"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def test_download_follows_redirect_without_forwarding_token(self):
        status, body = release_guard.api_download(self.url, "secret-token")
        self.assertEqual(200, status)
        self.assertEqual(b"artifact-bytes", body)
        self.assertIsNone(self.received.get("authorization"))
