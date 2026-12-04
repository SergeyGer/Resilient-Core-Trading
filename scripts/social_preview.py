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


def depth_ladder(canvas: "Canvas", x: int, y: int, rows: int) -> None:
    """Abstract limit-order-book ladder: asks above, bids below, no numbers."""
    for index in range(rows):
        width = 40 + ((index * 37) % 150)
        colour = (56, 189, 248) if index < rows // 2 else (45, 212, 191)
        canvas.rect(x, y + index * 14, width, 8, colour)
    canvas.rect(x - 6, y + (rows // 2) * 14 - 4, 230, 3, (148, 163, 184))


def option_a(_numbers: dict) -> Canvas:
    canvas = Canvas(WIDTH, HEIGHT, (8, 13, 30))
    canvas.gradient((8, 13, 30), (16, 30, 60))
    canvas.rect(0, 0, WIDTH, 6, (56, 189, 248))
    canvas.text(72, 58, "RESILIENT CORE TRADING", 5, (255, 255, 255))
    canvas.text(72, 130, "SPOT FX VENUE - LIMIT ORDER BOOK EXECUTION", 3, (125, 211, 252))
    canvas.text(72, 186, "IDEMPOTENT ORDER PROCESSING", 2, (226, 232, 240))
    canvas.text(72, 216, "AUTOMATIC FAILOVER", 2, (226, 232, 240))
    canvas.text(72, 246, "POST-TRADE RECONCILIATION", 2, (226, 232, 240))
    features = [
        ("LIMIT ORDER BOOK", "PRICE-TIME PRIORITY MATCHING"),
        ("FENCED SINGLE WRITER", "RECEIPT AFTER COMMIT - NO SPLIT BRAIN"),
        ("IDEMPOTENT ORDER FLOW", "RETRIES RETURN THE ORIGINAL BUSINESS RESULT"),
        ("DURABLE AUDIT JOURNAL", "REPLAY, RECONCILE, AND VERIFY INDEPENDENTLY"),
    ]
    for index, (headline, caption) in enumerate(features):
        y = 300 + index * 70
        canvas.rect(72, y + 6, 10, 10, (56, 189, 248))
        canvas.text(102, y, headline, 3, (255, 255, 255))
        canvas.text(102, y + 30, caption, 2, (148, 163, 184))
    depth_ladder(canvas, 940, 96, 14)
    canvas.rect(72, 600, 1136, 1, (30, 64, 120))
    canvas.text(72, 612, "SIMULATED SPOT FX VENUE - REPRODUCIBLE EVIDENCE - "
                 "GITHUB.COM/SERGEYGER/RESILIENT-CORE-TRADING", 2, (96, 165, 250))
    return canvas


def option_b(_numbers: dict) -> Canvas:
    canvas = Canvas(WIDTH, HEIGHT, (5, 9, 20))
    canvas.rect(0, 0, 628, HEIGHT, (12, 18, 36))
    canvas.rect(628, 0, 4, HEIGHT, (248, 113, 113))
    canvas.text(64, 64, "WHERE TRADING", 5, (255, 255, 255))
    canvas.text(64, 122, "VENUES BREAK", 5, (248, 113, 113))
    failures = ["LOST REPLIES", "SPLIT-BRAIN WRITERS", "DUPLICATE FILLS",
                "UNRECONCILED TRADES", "REPLAY GAPS"]
    for index, item in enumerate(failures):
        canvas.rect(64, 240 + index * 62, 492, 44, (20, 14, 24), border=1,
                    border_colour=(80, 40, 44))
        canvas.text(84, 252 + index * 62, "X", 3, (248, 113, 113))
        canvas.text(118, 252 + index * 62, item, 3, (226, 232, 240))
    canvas.text(668, 64, "RESILIENT CORE", 5, (255, 255, 255))
    canvas.text(668, 122, "TRADING", 5, (125, 211, 252))
    canvas.text(668, 186, "SPOT FX VENUE", 2, (148, 163, 184))
    guarantees = ["RECEIPT AFTER COMMIT", "IDEMPOTENT RETRIES", "FENCED SINGLE WRITER",
                  "AUTOMATIC FAILOVER", "POST-TRADE RECONCILIATION"]
    for index, item in enumerate(guarantees):
        canvas.rect(668, 240 + index * 62, 540, 44, (9, 18, 34), border=1,
                    border_colour=(30, 72, 120))
        canvas.text(688, 252 + index * 62, "+", 3, (45, 212, 191))
        canvas.text(722, 252 + index * 62, item, 3, (226, 232, 240))
    canvas.rect(64, 596, 1144, 1, (30, 58, 95))
    canvas.text(64, 608, "GITHUB.COM/SERGEYGER/RESILIENT-CORE-TRADING", 2,
                (96, 165, 250))
    canvas.text(668, 608, "DURABLE ORDER LIFECYCLE - INDEPENDENT VERIFICATION", 2,
                (148, 163, 184))
    return canvas


def option_c(_numbers: dict) -> Canvas:
    canvas = Canvas(WIDTH, HEIGHT, (6, 10, 22))
    canvas.rect(0, 0, WIDTH, 8, (56, 189, 248))
    canvas.text(64, 58, "RESILIENT CORE TRADING", 4, (255, 255, 255))
    canvas.text(64, 108, "SPOT FX VENUE - LIMIT ORDER BOOK - IDEMPOTENT ORDER PROCESSING",
                2, (148, 163, 184))
    stages = [
        ("ORDER", "ACCEPT", (56, 189, 248)),
        ("MATCH", "PRICE-TIME", (45, 212, 191)),
        ("COMMIT", "DURABLE LOG", (125, 211, 252)),
        ("PUBLISH", "OUTBOX RELAY", (96, 165, 250)),
        ("RECONCILE", "INDEPENDENT", (74, 222, 128)),
    ]
    box_width = 208
    for index, (title, caption, colour) in enumerate(stages):
        x = 64 + index * 232
        canvas.rect(x, 236, box_width, 150, (9, 16, 32), border=2,
                    border_colour=(30, 64, 110))
        canvas.rect(x, 236, box_width, 6, colour)
        canvas.text(x + 20, 270, title, 3, colour)
        canvas.text(x + 20, 326, caption, 2, (148, 163, 184))
        if index < len(stages) - 1:
            canvas.text(x + box_width + 3, 300, ">", 3, (96, 165, 250))
    canvas.text(64, 446, "FENCED LEADERSHIP - RECEIPT AFTER COMMIT - AUTOMATIC FAILOVER",
                3, (226, 232, 240))
    canvas.text(64, 500, "IDEMPOTENT RETRIES - IMMUTABLE POST-TRADE RECONCILIATION",
                3, (125, 211, 252))
    canvas.text(64, 560, "THE SAME ORDER PATH RUNS THE CERTIFICATION CAMPAIGN",
                2, (148, 163, 184))
    canvas.rect(64, 600, 1152, 1, (30, 64, 120))
    canvas.text(64, 612, "SIMULATED SPOT FX VENUE - GITHUB.COM/SERGEYGER/RESILIENT-CORE-TRADING",
                2, (96, 165, 250))
    return canvas


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "artifacts"))
    parser.add_argument("--finalize", choices=("a", "b", "c"), default=None,
                        help="write the chosen option as artifacts/social-preview-1280x640.png")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    numbers: dict = {}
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
