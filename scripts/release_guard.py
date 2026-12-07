#!/usr/bin/env python3
"""Guard a GitHub release against the tested commit.

Publication is allowed only when every required workflow has a successful run whose ``head_sha`` is
exactly the candidate commit, and every job of that run completed successfully. Missing, queued,
in-progress, failed, cancelled or skipped required work blocks the release.

Usage:
    python3 scripts/release_guard.py --tag v1.4.1
    python3 scripts/release_guard.py --sha <full-sha> --out artifacts/release-guard.json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = "SergeyGer/Resilient-Core-Trading"
API = "https://api.github.com"
DEFAULT_WORKFLOWS = ("CI", "Analytics E2E")
DEFAULT_BRANCH = "main"


class GuardBlocked(RuntimeError):
    """Raised when publication must not proceed."""


def load_token(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    import os
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token.strip()
    token_file = ROOT / ".git-token"
    if token_file.exists():
        return token_file.read_text().strip()
    raise GuardBlocked("no GitHub token: set GITHUB_TOKEN or provide .git-token")


def resolve_tag_sha(tag: str) -> str:
    result = subprocess.run(["git", "rev-list", "-n", "1", tag], cwd=str(ROOT),
                            capture_output=True, text=True, check=False, timeout=60)
    sha = (result.stdout or "").strip()
    if result.returncode != 0 or not sha:
        raise GuardBlocked(f"cannot resolve tag {tag} to a commit: {result.stderr.strip()[:200]}")
    return sha


def api_get(path: str, token: str, timeout: int = 120) -> tuple[int, object]:
    request = urllib.request.Request(
        API + path,
        headers={"Authorization": "Bearer " + token,
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            return response.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as error:
        payload = error.read()
        try:
            return error.code, json.loads(payload)
        except Exception:
            return error.code, {"message": payload.decode(errors="replace")[:500]}


class ReleaseGuard:
    """Checks required GitHub Actions runs for one candidate commit."""

    def __init__(self, repo: str = REPO, token: str = "", fetcher=None,
                 workflows: tuple[str, ...] = DEFAULT_WORKFLOWS,
                 branch: str = DEFAULT_BRANCH):
        self.repo = repo
        self.token = token
        self.fetch = fetcher or (lambda path: api_get(path, token))
        self.workflows = tuple(workflows)
        self.branch = branch

    def _runs(self, sha: str) -> list[dict]:
        status, payload = self.fetch(
            f"/repos/{self.repo}/actions/runs?"
            + urllib.parse.urlencode({"head_sha": sha, "per_page": 100}))
        if status != 200 or not isinstance(payload, dict):
            raise GuardBlocked(f"cannot read workflow runs for {sha}: HTTP {status} "
                               f"{str(payload)[:300]}")
        return payload.get("workflow_runs") or []

    def _jobs(self, run_id: int) -> list[dict]:
        status, payload = self.fetch(
            f"/repos/{self.repo}/actions/runs/{run_id}/jobs?per_page=100")
        if status != 200 or not isinstance(payload, dict):
            raise GuardBlocked(f"cannot read jobs for run {run_id}: HTTP {status}")
        return payload.get("jobs") or []

    def evaluate(self, sha: str) -> dict:
        sha = (sha or "").strip()
        if len(sha) != 40:
            raise GuardBlocked(f"candidate must be a full 40-character Git SHA, got {sha!r}")
        runs = self._runs(sha)
        report = {"schema_version": 1, "repo": self.repo, "candidate_sha": sha,
                  "required_branch": self.branch, "required_workflows": list(self.workflows),
                  "workflows": [], "blocking_reasons": [], "verdict": "BLOCKED"}
        by_name: dict[str, list[dict]] = {}
        for run in runs:
            by_name.setdefault(run.get("name") or run.get("workflow_name") or "", []).append(run)
        for name in self.workflows:
            candidates = [run for run in by_name.get(name, [])
                          if run.get("head_sha") == sha
                          and run.get("head_branch") == self.branch]
            candidates.sort(key=lambda run: run.get("run_number") or run.get("id") or 0,
                            reverse=True)
            entry = {"name": name, "run": None, "jobs": [], "status": "MISSING"}
            if not candidates:
                report["blocking_reasons"].append(
                    f"{name}: no run for candidate SHA {sha} on branch {self.branch}")
                report["workflows"].append(entry)
                continue
            run = candidates[0]
            entry.update({
                "run_id": run.get("id"), "run_number": run.get("run_number"),
                "html_url": run.get("html_url"), "head_sha": run.get("head_sha"),
                "head_branch": run.get("head_branch"), "event": run.get("event"),
                "status": run.get("status"), "conclusion": run.get("conclusion"),
            })
            if run.get("status") != "completed":
                report["blocking_reasons"].append(
                    f"{name}: run {run.get('id')} is {run.get('status')}, not completed")
            elif run.get("conclusion") != "success":
                report["blocking_reasons"].append(
                    f"{name}: run {run.get('id')} concluded {run.get('conclusion')}")
            jobs = self._jobs(int(run["id"]))
            for job in jobs:
                job_entry = {"name": job.get("name"), "status": job.get("status"),
                             "conclusion": job.get("conclusion"), "html_url": job.get("html_url")}
                entry["jobs"].append(job_entry)
                if job.get("status") != "completed":
                    report["blocking_reasons"].append(
                        f"{name}: job {job.get('name')} is {job.get('status')}")
                elif job.get("conclusion") in (None, "failure", "cancelled", "timed_out",
                                               "action_required", "skipped", "stale"):
                    report["blocking_reasons"].append(
                        f"{name}: job {job.get('name')} concluded {job.get('conclusion')}")
            report["workflows"].append(entry)
        report["verdict"] = "PASS" if not report["blocking_reasons"] else "BLOCKED"
        return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", help="release tag to resolve to a commit")
    parser.add_argument("--sha", help="candidate full Git SHA")
    parser.add_argument("--repo", default=REPO)
    parser.add_argument("--token", default=None)
    parser.add_argument("--branch", default=DEFAULT_BRANCH)
    parser.add_argument("--out", default=None)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()
    try:
        sha = args.sha or resolve_tag_sha(args.tag)
    except GuardBlocked as error:
        print(f"BLOCKED: {error}")
        return 2
    try:
        guard = ReleaseGuard(repo=args.repo, token=load_token(args.token), branch=args.branch)
        report = guard.evaluate(sha)
    except GuardBlocked as error:
        print(f"BLOCKED: {error}")
        return 2
    out = Path(args.out) if args.out else ROOT / "artifacts" / f"release-guard-{sha}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n")
    if not args.quiet:
        print(json.dumps(report, indent=2))
    print(f"guard evidence: {out} | verdict={report['verdict']} | candidate={sha}")
    return 0 if report["verdict"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
