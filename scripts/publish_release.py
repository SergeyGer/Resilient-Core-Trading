#!/usr/bin/env python3
"""Publish a tagged release with its evidence archive, checksums and demo media.

The repository tag must already exist. The release body is the English release note from
`releases/<tag>/README.md`; assets are attached from `artifacts/`. The script is idempotent:
an existing release for the tag is updated and assets are replaced.

Usage:
    python3 scripts/publish_release.py --tag v1.0.0 [--prerelease]
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import release_guard  # noqa: E402
REPO = "SergeyGer/Resilient-Core-Trading"


def load_token() -> str:
    token_file = ROOT / ".git-token"
    if token_file.exists():
        return token_file.read_text().strip()
    raise SystemExit("no token: provide .git-token")


class GitHub:
    def __init__(self, token: str) -> None:
        self.token = token

    def call(self, method: str, url: str, body: dict | None = None, raw: bytes | None = None,
             content_type: str = "application/json") -> tuple[int, object]:
        headers = {"Authorization": "Bearer " + self.token,
                   "Accept": "application/vnd.github+json"}
        data = None
        if raw is not None:
            data = raw
            headers["Content-Type"] = content_type
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, method=method)
        for key, value in headers.items():
            request.add_header(key, value)
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                content = response.read()
                return response.status, (json.loads(content) if content else None)
        except urllib.error.HTTPError as error:
            content = error.read()
            try:
                return error.code, json.loads(content)
            except Exception:
                return error.code, content.decode(errors="replace")[:500]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", required=True)
    parser.add_argument("--prerelease", action="store_true")
    parser.add_argument("--with-media", action="store_true",
                        help="attach the demonstration video and social preview")
    parser.add_argument("--branch", default="main", help="required candidate branch")
    parser.add_argument("--guard-out", default=None,
                        help="path for the machine-readable guard evidence")
    args = parser.parse_args()
    token = load_token()
    # Publication is bound to the tested commit: resolve the tag and require green required jobs
    # for exactly that SHA before creating or updating the public release.
    tag_sha = subprocess.run(["git", "rev-list", "-n", "1", args.tag], cwd=str(ROOT),
                             capture_output=True, text=True, check=False).stdout.strip()
    if not tag_sha:
        print(f"publication blocked: tag {args.tag} does not resolve to a commit")
        return 2
    guard = release_guard.ReleaseGuard(token=token, branch=args.branch)
    try:
        guard_report = guard.evaluate(tag_sha)
    except release_guard.GuardBlocked as error:
        print(f"publication blocked: {error}")
        return 2
    guard_path = pathlib.Path(args.guard_out) if args.guard_out else (
        ROOT / "artifacts" / f"release-guard-{tag_sha}.json")
    guard_path.parent.mkdir(parents=True, exist_ok=True)
    guard_path.write_text(json.dumps(guard_report, indent=2) + "\n")
    if guard_report["verdict"] != "PASS":
        print("publication blocked by the release guard; evidence: " + str(guard_path))
        for reason in guard_report["blocking_reasons"]:
            print("  - " + reason)
        return 2
    guard_rows = "\n".join(
        f"| {entry['name']} | [{entry.get('run_id')}]({entry.get('html_url')}) | "
        f"{entry.get('conclusion')} |"
        for entry in guard_report["workflows"])
    client = GitHub(token)
    notes_path = ROOT / "releases" / args.tag / "README.md"
    if not notes_path.exists():
        raise SystemExit(f"release notes missing: {notes_path}")
    body = notes_path.read_text()
    body += ("\n\n---\n\n## Publication guard\n\n"
             f"Candidate `{tag_sha}` on `{guard_report['required_branch']}`: **"
             f"{guard_report['verdict']}**. Required workflows:\n\n"
             "| Workflow | Run | Conclusion |\n| --- | --- | --- |\n" + guard_rows + "\n")
    asset_rows = [
        (f"`resilient-core-trading-{args.tag}-evidence.zip`",
         "Acceptance and gate run directories with the independent verdicts"),
        (f"`resilient-core-trading-{args.tag}-evidence.zip.sha256`",
         "Checksum of the evidence archive"),
    ]
    if args.with_media and (ROOT / "artifacts" / f"resilient-core-trading-{args.tag}-demo.mp4").exists():
        asset_rows.append((f"`resilient-core-trading-{args.tag}-demo.mp4`",
                           "English-voiced 1080p demonstration video"))
    if args.with_media and (ROOT / "artifacts" / "social-preview-1280x640.png").exists():
        asset_rows.append(("`social-preview-1280x640.png`",
                           "Social preview taken from a real run"))
    body += "\n\n---\n\n## Release assets\n\n| Asset | Content |\n| --- | --- |\n"
    for name, description in asset_rows:
        body += f"| {name} | {description} |\n"
    body += ("\nCommitted manifests, checksums and a compact evidence example live under\n"
             f"`releases/{args.tag}/` and `evidence/examples/{args.tag}/` in the tagged commit.\n")

    status, release = client.call("POST", f"https://api.github.com/repos/{REPO}/releases",
                                  {"tag_name": args.tag, "target_commitish": "main",
                                   "name": args.tag + " - " + args.tag.split(".")[0] + " release",
                                   "body": body, "draft": False,
                                   "prerelease": args.prerelease,
                                   "generate_release_notes": False})
    if status == 422:
        status, release = client.call("GET",
                                      f"https://api.github.com/repos/{REPO}/releases/tags/{args.tag}")
        if status == 200 and isinstance(release, dict):
            status, release = client.call("PATCH",
                                          f"https://api.github.com/repos/{REPO}/releases/{release['id']}",
                                          {"body": body, "prerelease": args.prerelease})
    if status >= 300 or not isinstance(release, dict):
        print(f"release creation failed: {status} {release}")
        return 1
    release_id = release["id"]
    print(f"release: {release['html_url']}")

    assets = [
        (f"resilient-core-trading-{args.tag}-evidence.zip", "application/zip"),
        (f"resilient-core-trading-{args.tag}-evidence.zip.sha256", "text/plain"),
    ]
    if args.with_media:
        assets += [
            (f"resilient-core-trading-{args.tag}-demo.mp4", "video/mp4"),
            ("social-preview-1280x640.png", "image/png"),
        ]
    for name, content_type in assets:
        path = ROOT / "artifacts" / name
        if not path.exists():
            print(f"skipping missing asset: {name}")
            continue
        # Replace an existing asset with the same name.
        status, existing = client.call(
            "GET", f"https://api.github.com/repos/{REPO}/releases/{release_id}/assets?per_page=100")
        if isinstance(existing, list):
            for asset in existing:
                if asset.get("name") == name:
                    client.call("DELETE",
                                f"https://api.github.com/repos/{REPO}/releases/assets/{asset['id']}")
        status, uploaded = client.call(
            "POST",
            f"https://uploads.github.com/repos/{REPO}/releases/{release_id}/assets?name={name}",
            raw=path.read_bytes(), content_type=content_type)
        print(f"asset {name}: HTTP {status}",
              (uploaded or {}).get("browser_download_url", ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
