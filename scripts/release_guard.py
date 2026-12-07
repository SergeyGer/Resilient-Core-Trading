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
import hashlib
import io
import json
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import f07_witness  # noqa: E402
REPO = "SergeyGer/Resilient-Core-Trading"
API = "https://api.github.com"
DEFAULT_WORKFLOWS = ("CI", "Analytics E2E")
DEFAULT_BRANCH = "main"
F07_WITNESS_ARTIFACT = "f07-publication-witness"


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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def api_download(url: str, token: str, timeout: int = 300) -> tuple[int, bytes]:
    """Downloads an API resource, following a redirect without forwarding the token.

    GitHub artifact downloads return a short-lived signed blob redirect. Forwarding the bearer token
    to that host produces HTTP 401, so the redirect is followed explicitly with an anonymous request.
    """
    request = urllib.request.Request(
        url,
        headers={"Authorization": "Bearer " + token,
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        if error.code in (301, 302, 303, 307, 308):
            location = error.headers.get("Location")
            if location:
                redirect = urllib.request.Request(location, headers={"Accept": "*/*"})
                try:
                    with urllib.request.urlopen(redirect, timeout=timeout) as response:
                        return response.status, response.read()
                except urllib.error.HTTPError as redirect_error:
                    return redirect_error.code, (redirect_error.read() or b"")[:500]
        return error.code, (error.read() or b"")[:500]


def default_artifact_loader(repo: str, token: str, run_id: int, artifact_name: str) -> bytes | None:
    """Returns the ZIP bytes of a named workflow artifact, or None when it is absent."""
    status, payload = api_get(f"/repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100", token)
    if status != 200 or not isinstance(payload, dict):
        raise GuardBlocked(f"cannot list artifacts for run {run_id}: HTTP {status}")
    artifacts = payload.get("artifacts") or []
    match = next((item for item in artifacts if item.get("name") == artifact_name), None)
    if match is None:
        return None
    download = match.get("archive_download_url")
    if not download:
        raise GuardBlocked(f"artifact {artifact_name} in run {run_id} has no download URL")
    status, payload = api_download(download, token)
    if status != 200:
        raise GuardBlocked(f"cannot download artifact {artifact_name} from run {run_id}: HTTP {status}")
    return payload


def witness_from_artifact(archive: bytes, candidate_sha: str) -> tuple[dict, dict]:
    """Extracts and validates the F07 publication witness from an Actions artifact ZIP."""
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            matches = [name for name in bundle.namelist()
                       if name.rsplit("/", 1)[-1] == "f07-publication-witness.json"]
            if not matches:
                raise GuardBlocked("F07 witness artifact has no f07-publication-witness.json")
            raw = bundle.read(matches[0])
    except zipfile.BadZipFile as error:
        raise GuardBlocked(f"F07 witness artifact is not a ZIP: {error}") from error
    try:
        witness = json.loads(raw)
    except json.JSONDecodeError as error:
        raise GuardBlocked(f"F07 witness is not valid JSON: {error}") from error
    validation = f07_witness.validate_witness(witness, candidate_sha)
    return witness, validation


class ReleaseGuard:
    """Checks required GitHub Actions runs for one candidate commit."""

    def __init__(self, repo: str = REPO, token: str = "", fetcher=None,
                 workflows: tuple[str, ...] = DEFAULT_WORKFLOWS,
                 branch: str = DEFAULT_BRANCH, artifact_loader=None,
                 require_f07_witness: bool = True):
        self.repo = repo
        self.token = token
        self.fetch = fetcher or (lambda path: api_get(path, token))
        self.workflows = tuple(workflows)
        self.branch = branch
        self.require_f07_witness = require_f07_witness
        self.artifact_loader = artifact_loader or (
            lambda run_id, name: default_artifact_loader(repo, token, run_id, name))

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
        if self.require_f07_witness:
            self._attach_f07_witness(report, sha, by_name)
        report["verdict"] = "PASS" if not report["blocking_reasons"] else "BLOCKED"
        return report

    def _attach_f07_witness(self, report: dict, sha: str, by_name: dict) -> None:
        analytics = [run for run in by_name.get("Analytics E2E", [])
                     if run.get("head_sha") == sha and run.get("head_branch") == self.branch]
        analytics.sort(key=lambda run: run.get("run_number") or run.get("id") or 0, reverse=True)
        entry = {"artifact": F07_WITNESS_ARTIFACT, "run_id": None, "status": "MISSING",
                 "validation": None, "witness": None}
        report["f07_witness"] = entry
        if not analytics:
            report["blocking_reasons"].append("F07 witness: no Analytics E2E candidate run")
            entry["reason"] = "no candidate Analytics E2E run"
            return
        run = analytics[0]
        entry["run_id"] = run.get("id")
        try:
            archive = self.artifact_loader(int(run["id"]), F07_WITNESS_ARTIFACT)
        except GuardBlocked as error:
            report["blocking_reasons"].append(f"F07 witness: {error}")
            entry["reason"] = str(error)
            return
        if archive is None:
            report["blocking_reasons"].append(
                f"F07 witness: artifact {F07_WITNESS_ARTIFACT} is missing from Analytics E2E "
                f"run {run.get('id')}")
            entry["reason"] = "artifact missing"
            return
        entry["artifact_sha256"] = hashlib.sha256(archive).hexdigest()
        try:
            witness, validation = witness_from_artifact(archive, sha)
        except GuardBlocked as error:
            report["blocking_reasons"].append(f"F07 witness: {error}")
            entry["reason"] = str(error)
            return
        entry["witness"] = witness
        entry["validation"] = validation
        entry["status"] = validation.get("verdict")
        if validation.get("verdict") != "PASS":
            failed = [item for item in validation.get("checks", [])
                      if item.get("status") != "PASS"]
            detail = ", ".join(f"{item['name']} ({item['detail']})" for item in failed[:6])
            report["blocking_reasons"].append(
                f"F07 witness: validation {validation.get('verdict')}: {detail}")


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
