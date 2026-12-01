#!/usr/bin/env python3
"""Seed labels, milestones and issues declared in docs/issues/issue-manifest.json.

Idempotent: existing labels are updated, existing milestones are reused by title, and
issues are created only when an issue with the same title does not already exist.

Usage:
    python3 scripts/tools/seed_github_issues.py [--repo OWNER/NAME] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import urllib.error
import urllib.parse
import urllib.request

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
MANIFEST = REPO_ROOT / "docs" / "issues" / "issue-manifest.json"


class GitHub:
    def __init__(self, repo: str, token: str) -> None:
        self.repo = repo
        self.token = token
        self.base = "https://api.github.com"

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, object]:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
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
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    manifest = json.loads(MANIFEST.read_text())
    client = GitHub(args.repo, load_token())

    for label in manifest["labels"]:
        status, detail = client.call("POST", f"/repos/{args.repo}/labels", label)
        if status == 422:
            status, detail = client.call(
                "PATCH",
                f"/repos/{args.repo}/labels/{urllib.parse.quote(label['name'])}",
                {"new_name": label["name"], "color": label["color"], "description": label["description"]},
            )
        print(f"label {label['name']}: HTTP {status}")

    existing_milestones: dict[str, int] = {}
    status, milestones = client.call("GET", f"/repos/{args.repo}/milestones?state=all&per_page=100")
    if status == 200 and isinstance(milestones, list):
        existing_milestones = {item["title"]: item["number"] for item in milestones}
    for milestone in manifest["milestones"]:
        if milestone["title"] in existing_milestones:
            number = existing_milestones[milestone["title"]]
            status, _ = client.call(
                "PATCH", f"/repos/{args.repo}/milestones/{number}", {"description": milestone["description"]}
            )
            print(f"milestone {milestone['title']}: existing #{number} (HTTP {status})")
            continue
        status, detail = client.call(
            "POST",
            f"/repos/{args.repo}/milestones",
            {"title": milestone["title"], "description": milestone["description"]},
        )
        if status == 201 and isinstance(detail, dict):
            existing_milestones[milestone["title"]] = detail["number"]
        print(f"milestone {milestone['title']}: HTTP {status}")

    existing_issues: dict[str, int] = {}
    status, issues = client.call("GET", f"/repos/{args.repo}/issues?state=all&per_page=100")
    if status == 200 and isinstance(issues, list):
        existing_issues = {item["title"]: item["number"] for item in issues}
    created: list[tuple[str, int]] = []
    for issue in manifest["issues"]:
        if issue["title"] in existing_issues:
            print(f"issue exists #{existing_issues[issue['title']]}: {issue['title']}")
            continue
        payload = {
            "title": issue["title"],
            "body": issue["body"],
            "labels": issue["labels"],
            "milestone": existing_milestones.get(issue["milestone"]),
        }
        if args.dry_run:
            print(f"would create: {issue['title']}")
            continue
        status, detail = client.call("POST", f"/repos/{args.repo}/issues", payload)
        number = detail.get("number") if isinstance(detail, dict) else None
        print(f"issue {'#' + str(number) if number else 'ERROR'}: HTTP {status} {issue['title']}")
        if number:
            created.append((issue["key"], int(number)))

    if created:
        print("\ncreated issues:")
        for key, number in created:
            print(f"  {key}: #{number}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
