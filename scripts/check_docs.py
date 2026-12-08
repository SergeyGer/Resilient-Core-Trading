#!/usr/bin/env python3
"""Documentation and evidence-format checks used by CI.

- The seven wiki sources exist and match the documented source-to-page mapping.
- Repository Markdown links resolve to existing files (wiki pages use absolute URLs).
- Documentation contains no current dates (years or month-day pairs) outside the binding
  specification, which is a verbatim attachment.
- The issue manifest parses and every issue declares its milestone, labels and body.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

WIKI_PAGES = [
    ("01-Overview-and-Streaming-Demo.md", "Overview-and-Streaming-Demo.md"),
    ("02-Domain-and-Units.md", "Domain-and-Units.md"),
    ("03-Architecture-and-Contracts.md", "Architecture-and-Contracts.md"),
    ("04-Architecture-Decisions.md", "Architecture-Decisions.md"),
    ("05-Analyst-and-AI-Extensions.md", "Analyst-and-AI-Extensions.md"),
    ("06-SRE-and-Failure-Drills.md", "SRE-and-Failure-Drills.md"),
    ("07-Deployment-and-Releases.md", "Deployment-and-Releases.md"),
]

DOC_DIRS = [ROOT / "docs" / "wiki", ROOT / "docs" / "adr", ROOT / "docs" / "runbooks",
            ROOT / "docs" / "releases", ROOT / "docs" / "security"]
DOC_FILES = [ROOT / "README.md", ROOT / "SECURITY.md", ROOT / "CONTRIBUTING.md",
             ROOT / "docs" / "README.md"]

DATE_PATTERNS = [
    re.compile(r"\b(?:19|20)\d{2}\b"),
    re.compile(r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\b"),
]
DATE_EXEMPT = re.compile(r"(?i)copyright|licen[cs]e|Apache|SPDX")

LINK_PATTERN = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
MAKE_REFERENCE = re.compile(r"`make\s+([a-z][a-z0-9-]*)[^`]*`|^\s*make\s+([a-z][a-z0-9-]*)")


class Report:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.checked = 0

    def fail(self, message: str) -> None:
        self.errors.append(message)

    def ok(self) -> None:
        self.checked += 1


def check_wiki(report: Report) -> None:
    for source_name, target_name in WIKI_PAGES:
        source = ROOT / "docs" / "wiki" / source_name
        if not source.exists():
            report.fail(f"missing wiki source: {source.relative_to(ROOT)}")
            continue
        text = source.read_text()
        if len(text.split()) < 150:
            report.fail(f"wiki source too short: {source.relative_to(ROOT)}")
        escape = "(" + re.escape(target_name) + ")"
        if not re.search(escape, (ROOT / "docs" / "wiki" / "README.md").read_text()):
            report.fail(f"wiki README does not map {source_name} to a page")
        report.ok()


def check_links(report: Report) -> None:
    files = DOC_FILES + [path for directory in DOC_DIRS for path in directory.rglob("*.md")]
    for path in files:
        text = path.read_text()
        for target in LINK_PATTERN.findall(text):
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            link = target.split("#", 1)[0]
            if not link:
                continue
            resolved = (path.parent / link).resolve()
            if not resolved.exists() and (ROOT / link).resolve().exists():
                resolved = (ROOT / link).resolve()
            if not resolved.exists():
                report.fail(f"broken link in {path.relative_to(ROOT)}: {target}")
            report.ok()
    # Wiki pages must not depend on repository-relative links.
    for source_name, _ in WIKI_PAGES:
        text = (ROOT / "docs" / "wiki" / source_name).read_text()
        for target in LINK_PATTERN.findall(text):
            if target.startswith("("):
                continue
            if not target.startswith(("http://", "https://", "#")):
                report.fail(f"wiki page uses a relative link: {source_name}: {target}")


def check_dates(report: Report) -> None:
    files = DOC_FILES + [path for directory in DOC_DIRS for path in directory.rglob("*.md")]
    for path in files:
        relative = path.relative_to(ROOT).as_posix()
        for line_number, line in enumerate(path.read_text().splitlines(), start=1):
            if DATE_EXEMPT.search(line):
                continue
            for pattern in DATE_PATTERNS:
                if pattern.search(line):
                    report.fail(f"date found in {relative}:{line_number}: {line.strip()[:120]}")
                    break
        report.ok()


def check_make_targets(report: Report) -> None:
    """Every `make <target>` instruction in the documentation must name a real Makefile target."""
    makefile = ROOT / "Makefile"
    if not makefile.exists():
        report.fail("Makefile is missing")
        return
    targets = set()
    for line in makefile.read_text().splitlines():
        if line.startswith(".PHONY:"):
            targets.update(line.split(":", 1)[1].split())
            continue
        match = re.match(r"^([A-Za-z0-9_.-]+):", line)
        if match and not match.group(1).startswith("."):
            targets.add(match.group(1))
    files = DOC_FILES + [path for directory in DOC_DIRS for path in directory.rglob("*.md")]
    for path in files:
        relative = path.relative_to(ROOT).as_posix()
        for line_number, line in enumerate(path.read_text().splitlines(), start=1):
            for groups in MAKE_REFERENCE.findall(line):
                target = groups[0] or groups[1]
                if target not in targets:
                    report.fail(f"unknown make target '{target}' in {relative}:{line_number}")
                    break
        report.ok()


def check_issue_manifest(report: Report) -> None:
    manifest_path = ROOT / "docs" / "issues" / "issue-manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, json.JSONDecodeError) as error:
        report.fail(f"issue manifest unreadable: {error}")
        return
    for key in ("milestones", "labels", "issues"):
        if not manifest.get(key):
            report.fail(f"issue manifest missing {key}")
    milestones = {item["title"] for item in manifest.get("milestones", [])}
    labels = {item["name"] for item in manifest.get("labels", [])}
    for issue in manifest.get("issues", []):
        for field in ("key", "title", "milestone", "labels", "body"):
            if field not in issue or not issue[field]:
                report.fail(f"issue {issue.get('key', '?')} missing {field}")
        if issue.get("milestone") not in milestones:
            report.fail(f"issue {issue.get('key')} references unknown milestone {issue.get('milestone')}")
        unknown = [label for label in issue.get("labels", []) if label not in labels]
        if unknown:
            report.fail(f"issue {issue.get('key')} uses undeclared labels {unknown}")
        report.ok()


def check_landing_page(report: Report) -> None:
    """The README is the landing page; the Wiki carries the detailed explanation."""
    readme = (ROOT / "README.md").read_text()
    wiki = "https://github.com/SergeyGer/Resilient-Core-Trading/wiki/"
    for anchor in ("Simulated spot FX execution venue", "## Watch, replay, verify",
                   "## Architecture at a glance", "## Project status", "## Start here",
                   "https://youtu.be/HN2BBbGp4Uo", "SECURITY.md", "LICENSE"):
        if anchor not in readme:
            report.fail(f"README landing page missing: {anchor}")
        else:
            report.ok()
    if re.search(r"\bv\d+\.\d+", readme):
        report.fail("README contains release version numbers; keep version details in the Wiki")
    else:
        report.ok()
    for page in ("Market-Context", "Overview-and-Streaming-Demo", "Domain-and-Units", "Architecture-and-Contracts",
                 "Architecture-Decisions", "Analyst-and-AI-Extensions", "SRE-and-Failure-Drills",
                 "Deployment-and-Releases"):
        if wiki + page not in readme:
            report.fail(f"README does not link the Wiki page {page}")
        else:
            report.ok()
    figure_dir = ROOT / "docs" / "wiki" / "images"
    source_dir = ROOT / "deploy" / "diagrams"
    for name in ("d1-runtime-deployment", "d2-order-recovery", "d3-post-trade-flow",
                 "d4-sink-failure", "d5-observability-evidence"):
        for path in (figure_dir / (name + ".png"), figure_dir / (name + ".svg"),
                     source_dir / (name + ".mmd")):
            if not path.exists():
                report.fail(f"missing figure asset {path.relative_to(ROOT)}")
            else:
                report.ok()
    architecture = (ROOT / "docs" / "wiki" / "03-Architecture-and-Contracts.md").read_text()
    sre = (ROOT / "docs" / "wiki" / "06-SRE-and-Failure-Drills.md").read_text()
    overview = (ROOT / "docs" / "wiki" / "01-Overview-and-Streaming-Demo.md").read_text()
    if "Illustrated architecture" not in architecture:
        report.fail("architecture guide is missing the illustrated architecture section")
    if "Illustrated failure and audit paths" not in sre:
        report.fail("SRE guide is missing the illustrated failure section")
    if "Visual index" not in overview:
        report.fail("Wiki overview is missing the visual index")
    for name in ("d1-runtime-deployment", "d2-order-recovery", "d3-post-trade-flow"):
        if name + ".png" not in architecture:
            report.fail(f"architecture guide does not embed {name}")
        report.ok()
    for name in ("d4-sink-failure", "d5-observability-evidence"):
        if name + ".png" not in sre:
            report.fail(f"SRE guide does not embed {name}")
        report.ok()
    for name in ("d1-runtime-deployment", "d2-order-recovery", "d3-post-trade-flow",
                 "d4-sink-failure", "d5-observability-evidence"):
        if name + ".png" not in overview:
            report.fail(f"Visual index does not link {name}")
        report.ok()


def main() -> int:
    report = Report()
    check_wiki(report)
    check_links(report)
    check_dates(report)
    check_make_targets(report)
    check_issue_manifest(report)
    check_landing_page(report)
    if report.errors:
        for error in report.errors:
            print(f"FAIL: {error}")
        print(f"{len(report.errors)} documentation check(s) failed")
        return 1
    print(f"documentation checks passed ({report.checked} checks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
