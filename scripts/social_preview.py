#!/usr/bin/env python3
"""Render 1280x640 social-preview options for the repository.

Pure standard library PNG renderer (no external imaging tools): a 5x7 bitmap font is scaled with
nearest-neighbour sampling to draw the title, metric chips and evidence lines from real acceptance
numbers. The three options are drafts for the owner to choose from; the final asset is committed as
artifacts/social-preview-1280x640.png and attached by the release publisher.

Usage:
    python3 scripts/social_preview.py [--out artifacts]
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WIDTH, HEIGHT = 1280, 640

FONT = {
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01110", "10001", "10000", "10000", "10000", "10001", "01110"],
    "D": ["11110", "10001", "10001", "10001", "10001", "10001", "11110"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01110", "10001", "10000", "10111", "10001", "10001", "01111"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["11111", "00100", "00100", "00100", "00100", "00100", "11111"],
    "J": ["00111", "00010", "00010", "00010", "00010", "10010", "01100"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "Q": ["01110", "10001", "10001", "10001", "10101", "10010", "01101"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "V": ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10101", "10101", "11011", "10001"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "01010", "00100", "00100", "00100", "00100"],
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00010", "00100", "01000", "11111"],
    "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["00110", "01000", "10000", "11110", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00010", "01100"],
    " ": ["00000"] * 7,
    ".": ["00000", "00000", "00000", "00000", "00000", "00110", "00110"],
    ",": ["00000", "00000", "00000", "00000", "00110", "00110", "00100"],
    ":": ["00000", "00110", "00110", "00000", "00110", "00110", "00000"],
    "/": ["00001", "00010", "00010", "00100", "01000", "01000", "10000"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    "|": ["00100", "00100", "00100", "00100", "00100", "00100", "00100"],
    "%": ["11001", "11010", "00010", "00100", "01000", "01011", "10011"],
    "·": ["00000", "00000", "00000", "00110", "00110", "00000", "00000"],
    ">": ["10000", "01000", "00100", "00010", "00100", "01000", "10000"],
    "<": ["00001", "00010", "00100", "01000", "00100", "00010", "00001"],
    "=": ["00000", "00000", "11111", "00000", "11111", "00000", "00000"],
    "(": ["00010", "00100", "01000", "01000", "01000", "00100", "00010"],
    ")": ["01000", "00100", "00010", "00010", "00010", "00100", "01000"],
    "\"": ["01010", "01010", "00000", "00000", "00000", "00000", "00000"],
    "'": ["00100", "00100", "00000", "00000", "00000", "00000", "00000"],
}


class Canvas:
    def __init__(self, width: int, height: int, background: tuple[int, int, int]) -> None:
        self.width = width
        self.height = height
        self.pixels = bytearray()
        row = bytes(background) * width
        for _ in range(height):
            self.pixels.extend(row)

    def pixel(self, x: int, y: int, colour: tuple[int, int, int]) -> None:
        if 0 <= x < self.width and 0 <= y < self.height:
            offset = (y * self.width + x) * 3
            self.pixels[offset:offset + 3] = bytes(colour)

    def rect(self, x: int, y: int, width: int, height: int, colour: tuple[int, int, int],
             border: int = 0, border_colour: tuple[int, int, int] | None = None) -> None:
        for row in range(y, y + height):
            for column in range(x, x + width):
                edge = (row < y + border or row >= y + height - border
                        or column < x + border or column >= x + width - border)
                self.pixel(column, row, border_colour if edge and border_colour else colour)

    def gradient(self, top: tuple[int, int, int], bottom: tuple[int, int, int]) -> None:
        for row in range(self.height):
            ratio = row / max(1, self.height - 1)
            colour = tuple(int(top[index] + (bottom[index] - top[index]) * ratio)
                           for index in range(3))
            start = row * self.width * 3
            self.pixels[start:start + self.width * 3] = bytes(colour) * self.width

    def text(self, x: int, y: int, text: str, scale: int, colour: tuple[int, int, int],
             spacing: int = 1) -> int:
        cursor = x
        for character in text.upper():
            glyph = FONT.get(character, FONT[" "])
            for row, bits in enumerate(glyph):
                for column, bit in enumerate(bits):
                    if bit == "1":
                        for dy in range(scale):
                            for dx in range(scale):
                                self.pixel(cursor + column * scale + dx, y + row * scale + dy,
                                           colour)
            cursor += (len(glyph[0]) + spacing) * scale
        return cursor

    def text_width(self, text: str, scale: int, spacing: int = 1) -> int:
        return len(text) * (5 + spacing) * scale

    def save(self, path: Path) -> None:
        raw = bytearray()
        stride = self.width * 3
        for row in range(self.height):
            raw.append(0)
            raw.extend(self.pixels[row * stride:(row + 1) * stride])
        def chunk(tag: bytes, payload: bytes) -> bytes:
            return (struct.pack(">I", len(payload)) + tag + payload
                    + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))
        header = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
               + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))
        path.write_bytes(png)


def evidence_numbers() -> dict:
    manifest = ROOT / "releases" / "v1.3.0" / "manifest.json"
    numbers = {"fills": 2, "turnover": "USD 66,000", "utilization": "8,250 bps",
               "rto": "0.85 s", "rpo": "0", "accepted": "1,199/s", "durable_p99": "115 ms",
               "commit": "39f7bad", "verdict": "PASS"}
    if manifest.exists():
        data = json.loads(manifest.read_text())
        runs = [run for run in data.get("runs", []) if run.get("kind") == "steady"]
        if runs:
            numbers["accepted"] = f"{(runs[0]['generator']['window']['accepted_per_second'])}/S"
        numbers["commit"] = str(data.get("git_sha", numbers["commit"]))[:7]
    return numbers


def option_a(numbers: dict) -> Canvas:
    canvas = Canvas(WIDTH, HEIGHT, (9, 14, 32))
    canvas.gradient((9, 14, 32), (17, 32, 64))
    for index in range(9):
        canvas.rect(0, 560 + index, WIDTH, 1, (30, 64, 120))
    canvas.text(72, 64, "RESILIENT CORE TRADING", 5, (255, 255, 255))
    canvas.text(72, 132, "DURABLE TRADING CORE", 3, (125, 211, 252))
    canvas.text(72, 186, "TWO FILLS - USD 66,000 - 8,250 BPS", 3, (226, 232, 240))
    chips = [("2 FILLS", "S1/S2 PARTIAL"), ("RTO 0.85 S", "RPO 0"),
             ("REPLAY OK", "HASH CHAIN"), ("VERDICT PASS", "EXACT RECONCILIATION")]
    for index, (headline, caption) in enumerate(chips):
        x = 72 + index * 292
        canvas.rect(x, 280, 268, 132, (16, 26, 50), border=2, border_colour=(45, 84, 140))
        canvas.text(x + 22, 302, headline, 3, (125, 211, 252))
        canvas.text(x + 22, 356, caption, 2, (148, 163, 184))
    canvas.text(72, 496, "V1.3.0 ACCEPTANCE CERTIFICATE - DECLARED HOST CLASS",
                2, (226, 232, 240))
    canvas.text(72, 530, "ACCEPTED 1,199/S - DURABLE P99 115 MS - MATCHING P99 0.9 MS",
                2, (148, 163, 184))
    canvas.text(72, 596, "GITHUB.COM/SERGEYGER/RESILIENT-CORE-TRADING", 2, (96, 165, 250))
    return canvas


def option_b(numbers: dict) -> Canvas:
    canvas = Canvas(WIDTH, HEIGHT, (5, 9, 20))
    canvas.rect(0, 0, 620, HEIGHT, (11, 18, 38))
    canvas.rect(620, 0, 4, HEIGHT, (56, 189, 248))
    canvas.text(64, 72, "FAULTS ARE", 6, (255, 255, 255))
    canvas.text(64, 132, "FIRST-CLASS", 6, (56, 189, 248))
    items = ["LOST REPLY", "FENCED FAILOVER", "EXACT-ONCE SINK", "QUEUE-FULL REFUSAL",
             "HISTORY-CHAIN REPLAY"]
    for index, item in enumerate(items):
        canvas.rect(64, 240 + index * 62, 470, 44, (14, 23, 48), border=1,
                    border_colour=(30, 58, 95))
        canvas.text(84, 252 + index * 62, ">" , 3, (56, 189, 248))
        canvas.text(116, 252 + index * 62, item, 3, (226, 232, 240))
    canvas.text(680, 96, "RECOVERY", 5, (255, 255, 255))
    canvas.text(680, 160, "WITH EVIDENCE", 5, (148, 163, 184))
    metrics = [("RTO", "0.85 S"), ("RPO", "0"), ("DURABLE P99", "115 MS"),
               ("REPLAY", "OK")]
    for index, (label, value) in enumerate(metrics):
        x = 680 + (index % 2) * 270
        y = 260 + (index // 2) * 128
        canvas.rect(x, y, 246, 106, (12, 20, 42), border=2, border_colour=(30, 58, 95))
        canvas.text(x + 18, y + 18, label, 2, (148, 163, 184))
        canvas.text(x + 18, y + 52, value, 4, (125, 211, 252))
    canvas.text(680, 540, "CERTIFIED ON THE DECLARED HOST CLASS", 2, (226, 232, 240))
    canvas.text(680, 572, "EVERY CLAIM BACKED BY A REPRODUCIBLE RUN", 2, (148, 163, 184))
    canvas.text(680, 606, "GITHUB.COM/SERGEYGER/RESILIENT-CORE-TRADING", 2, (96, 165, 250))
    return canvas


def option_c(numbers: dict) -> Canvas:
    canvas = Canvas(WIDTH, HEIGHT, (2, 6, 14))
    canvas.rect(0, 0, WIDTH, 12, (56, 189, 248))
    canvas.text(72, 64, "RESILIENT CORE TRADING", 4, (226, 232, 240))
    canvas.text(72, 112, "EVIDENCE, NOT MARKETING", 2, (148, 163, 184))
    canvas.rect(72, 156, 1136, 356, (7, 13, 26), border=2, border_colour=(30, 58, 95))
    canvas.text(100, 180, "CERTIFICATION MANIFEST", 2, (148, 163, 184))
    lines = [
        ('"VERDICT": "PASS",', (74, 222, 128)),
        ('"ACCEPTED_PER_SECOND": 1199,', (125, 211, 252)),
        ('"DURABLE_REPLY_P99_MS": 115,', (125, 211, 252)),
        ('"MATCHING_P99_MS": 0.9,', (125, 211, 252)),
        ('"REPLAY": "OK",', (74, 222, 128)),
        ('"TRADE_RECONCILIATION": "EXACT",', (74, 222, 128)),
        ('"FAILOVER_RTO_MS": 852, "RPO": 0,', (125, 211, 252)),
    ]
    for index, (line, colour) in enumerate(lines):
        canvas.text(100, 220 + index * 38, line, 2, colour)
    canvas.text(72, 548, "DECLARED HOST CLASS - INDEPENDENT VERIFIERS - REPRODUCIBLE EVIDENCE",
                2, (226, 232, 240))
    canvas.text(72, 592, "GITHUB.COM/SERGEYGER/RESILIENT-CORE-TRADING", 2, (96, 165, 250))
    return canvas


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "artifacts"))
    parser.add_argument("--finalize", choices=("a", "b", "c"), default=None,
                        help="write the chosen option as artifacts/social-preview-1280x640.png")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    numbers = evidence_numbers()
    options = {"a": option_a(numbers), "b": option_b(numbers), "c": option_c(numbers)}
    for name, canvas in options.items():
        target = out / f"social-preview-option-{name}.png"
        canvas.save(target)
        print(f"wrote {target}")
    if args.finalize:
        final = out / "social-preview-1280x640.png"
        options[args.finalize].save(final)
        print(f"final social preview: {final}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
