#!/usr/bin/env python3
"""Apply the repository's GitHub governance configuration.

The configuration is code so that a reviewer can audit and re-apply it. The script is
idempotent: running it again converges the repository to the declared state.

Usage:
    python3 scripts/tools/github_governance.py [--repo OWNER/NAME]

Authentication: a token is read from `.git-token` in the repository root (ignored by git),
from GITHUB_TOKEN, or from GH_TOKEN. Never print or commit the token.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import urllib.error
import urllib.request

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]

REPOSITORY = {
    "description": (
        "Synthetic EUR/USD execution venue proving exactly-once client receipts, "
        "fenced replay and post-trade reconciliation across retries and failures."
    ),
    "has_issues": True,
    "has_wiki": True,
    "has_projects": False,
    "allow_squash_merge": True,
    "allow_merge_commit": False,
    "allow_rebase_merge": False,
    "delete_branch_on_merge": True,
    "allow_update_branch": True,
}

TOPICS = [
    "trading",
    "matching-engine",
    "postgresql",
    "kafka",
    "clickhouse",
    "exactly-once",
    "idempotency",
    "java21",
    "reconciliation",
    "distributed-systems",
]

BRANCH_PROTECTION = {
    "required_status_checks": {
        "strict": True,
        "contexts": ["build-and-test"],
    },
    "enforce_admins": False,
    "required_pull_request_reviews": {
        "dismiss_stale_reviews": True,
        "require_code_owner_reviews": False,
        "required_approving_review_count": 1,
    },
    "restrictions": None,
    "required_linear_history": True,
    "allow_force_pushes": False,
    "allow_deletions": False,
    "allow_fork_syncing": False,
    "required_conversation_resolution": True,
    "lock_branch": False,
}

LABELS = [
    ("work-item", "1d76db", "Planned implementation slice with contract, tests and evidence"),
    ("defect", "d73a4a", "Incorrect behaviour against the specification"),
    ("infra", "5319e7", "Repository, CI, deployment or tooling work"),
    ("security", "b60205", "Security control, dependency or supply-chain work"),
    ("release", "0e8a16", "Release gate, tag or publication work"),
    ("verification", "fbca04", "Oracle, verifier, negative controls and evidence"),
    ("engine", "c5def5", "Matching engine and journal"),
    ("gateway", "c5def5", "Client API, gRPC gateway and receipts"),
    ("eventing", "bfd4f2", "Outbox relay, Kafka and schema contracts"),
    ("analytics", "bfd4f2", "ClickHouse projection, monitoring and reconciliation"),
    ("ml", "d4c5f9", "ML Sentinel extension"),
    ("assistant", "d4c5f9", "Local incident investigation assistant"),
    ("ci", "ededed", "Continuous integration and quality gates"),
    ("dependencies", "ededed", "Dependency updates and supply chain"),
    ("wiki", "ededed", "Documentation and wiki sources"),
]

MILESTONES = [
    ("Program Governance", "Repository, CI, security and documentation baseline."),
    ("v0.1 Core", "One book, durable journal, exact replay, minimal operator view and fixtures."),
    ("v0.2 Recovery", "Fenced journal, warm standby, client retries and lost-reply recovery."),
    ("v1.0 Post-Trade", "Kafka, ClickHouse, limit monitoring, console and public release."),
    ("v1.1 Sentinel", "Optional ML anomaly detection with held-out evaluation."),
    ("v2.0 Assistant", "Local read-only incident investigation assistant."),
]


class GitHub:
    def __init__(self, repo: str, token: str) -> None:
        self.repo = repo
        self.token = token
        self.base = "https://api.github.com"

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, object]:
        url = self.base + path
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Authorization", "Bearer " + self.token)
        request.add_header("Accept", "application/vnd.github+json")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
                return response.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                parsed: object = json.loads(raw)
            except Exception:
                parsed = raw.decode(errors="replace")[:500]
            return error.code, parsed


def load_token() -> str:
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        value = os.environ.get(name)
        if value:
            return value.strip()
    token_file = REPO_ROOT / ".git-token"
    if token_file.exists():
        return token_file.read_text().strip()
    raise SystemExit("no token: set GITHUB_TOKEN/GH_TOKEN or provide .git-token")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", default="SergeyGer/Resilient-Core-Trading")
    args = parser.parse_args()
    client = GitHub(args.repo, load_token())
    failures = 0

    def report(name: str, status: int, detail: object = None) -> None:
        nonlocal failures
        ok = 200 <= status < 300
        print(f"[{'ok' if ok else 'fail'}] {name}: HTTP {status}")
        if not ok:
            failures += 1
            print("       " + str(detail)[:400])

    status, detail = client.call("PATCH", f"/repos/{args.repo}", REPOSITORY)
    report("repository metadata", status, detail)

    status, detail = client.call("PUT", f"/repos/{args.repo}/topics", {"names": TOPICS})
    report("repository topics", status, detail)

    status, detail = client.call(
        "PUT",
        f"/repos/{args.repo}/actions/permissions/workflow",
        {"default_workflow_permissions": "read", "can_approve_pull_request_reviews": False},
    )
    report("default workflow permissions (read-only)", status, detail)

    status, detail = client.call(
        "PUT",
        f"/repos/{args.repo}/actions/permissions",
        {"enabled": True, "allowed_actions": "all", "sha_pinning_required": True},
    )
    report("actions must be pinned to commit SHAs", status, detail)

    status, detail = client.call("PUT", f"/repos/{args.repo}/branches/main/protection", BRANCH_PROTECTION)
    report("main branch protection", status, detail)

    status, detail = client.call("PUT", f"/repos/{args.repo}/private-vulnerability-reporting")
    report("private vulnerability reporting", status, detail)

    status, _ = client.call("PUT", f"/repos/{args.repo}/vulnerability-alerts")
    report("dependabot alerts", status)

    status, _ = client.call("PUT", f"/repos/{args.repo}/automated-security-fixes")
    report("dependabot security updates", status)

    # Malware alerts: no REST surface exists yet (github/rest-api-description issue 6251).
    # The attempt below is harmless and becomes effective if the API gains the field.
    status, detail = client.call(
        "PATCH",
        f"/repos/{args.repo}",
        {"security_and_analysis": {"dependabot_malware_alerts": {"status": "enabled"}}},
    )
    print(
        "[note] malware alerts toggle is UI-only today; API attempt returned "
        f"HTTP {status}. See docs/security/github-security-baseline.md."
    )

    if failures:
        print(f"{failures} governance step(s) failed")
        return 1
    print("governance configuration converged")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
