#!/usr/bin/env python3
"""Extract the development specification DOCX into reviewable Markdown.

The DOCX remains the binding document. This script produces a faithful,
readable Markdown transcription (headings, paragraphs, tables, lists) so that
the specification can be reviewed and diffed inside the repository.

Usage:
    python3 scripts/tools/extract_spec.py <input.docx> <output.md>
"""
from __future__ import annotations

import hashlib
import sys
import zipfile
import xml.etree.ElementTree as ET

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def text_of(element: ET.Element) -> str:
    """Collect visible text from a paragraph-like element."""
    parts: list[str] = []
    for node in element.iter():
        if node.tag == W + "t" and node.text:
            parts.append(node.text)
        elif node.tag == W + "tab":
            parts.append("\t")
        elif node.tag in (W + "br", W + "cr"):
            parts.append("\n")
    return "".join(parts).strip()


def paragraph_style(paragraph: ET.Element) -> str:
    style = paragraph.find(W + "pPr/" + W + "pStyle")
    if style is None:
        return ""
    return style.get(W + "val", "")


def is_list_paragraph(paragraph: ET.Element) -> bool:
    return paragraph.find(W + "pPr/" + W + "numPr") is not None


def cell_text(cell: ET.Element) -> str:
    blocks = [text_of(p) for p in cell.findall(W + "p")]
    return " ".join(b for b in blocks if b).strip()


def render_table(table: ET.Element) -> list[str]:
    rows: list[list[str]] = []
    for row in table.findall(W + "tr"):
        cells = [cell_text(c) for c in row.findall(W + "tc")]
        if any(cells):
            rows.append(cells)
    if not rows:
        return []
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    header, body = rows[0], rows[1:]
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(["---"] * width) + " |"]
    for r in body:
        lines.append("| " + " | ".join(c.replace("|", "\\|") for c in r) + " |")
    return lines + [""]


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    src, dst = sys.argv[1], sys.argv[2]
    with zipfile.ZipFile(src) as archive:
        xml = archive.read("word/document.xml")
    digest = hashlib.sha256(open(src, "rb").read()).hexdigest()

    root = ET.fromstring(xml)
    body = root.find(W + "body")
    if body is None:
        raise SystemExit("document body not found")

    out: list[str] = []
    out.append("# Resilient Core Trading — Development and Acceptance Specification")
    out.append("")
    out.append("> Reviewable Markdown transcription generated from "
               "`Resilient_Core_Trading_Development_Specification_EN.docx`.")
    out.append("> The DOCX file is the binding source.")
    out.append(">")
    out.append(f"> DOCX SHA-256: `{digest}`")
    out.append("")

    for element in body:
        if element.tag == W + "p":
            text = text_of(element)
            if not text:
                continue
            style = paragraph_style(element).lower()
            if style.startswith("heading") or style.startswith("title"):
                level = "".join(ch for ch in style if ch.isdigit()) or "1"
                level = min(int(level) + (0 if style.startswith("heading") else 0), 4)
                out.append("#" * max(level, 1) + " " + text)
                out.append("")
            elif is_list_paragraph(element):
                out.append("- " + text)
            else:
                out.append(text)
                out.append("")
        elif element.tag == W + "tbl":
            out.extend(render_table(element))

    # Normalise excessive blank lines.
    cleaned: list[str] = []
    for line in out:
        if line == "" and cleaned and cleaned[-1] == "":
            continue
        cleaned.append(line)
    with open(dst, "w", encoding="utf-8") as handle:
        handle.write("\n".join(cleaned).rstrip() + "\n")
    print(f"wrote {dst}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
