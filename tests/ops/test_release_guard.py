"""Unit checks for the tested-SHA release publication guard."""
import importlib.util
import unittest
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


def guard(runs, jobs_by_prefix=None, workflows=("CI", "Analytics E2E")):
    return release_guard.ReleaseGuard(repo=REPO, token="token", fetcher=FakeFetcher(runs, jobs_by_prefix or {}),
                                      workflows=workflows)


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


if __name__ == "__main__":
    unittest.main()
