#!/usr/bin/env python3
"""Build the English-voiced v1.0 demonstration video and social preview from real evidence.

The operator console is captured from the running local stack (Playwright/Chromium headless), the
narration is synthesized with espeak-ng and burned-in English captions are generated from the same
segment script. The output is a 1920x1080 H.264/AAC MP4 intended for the GitHub release, plus a
1280x640 social preview taken from a real run and a WebVTT caption track.

Usage:
    python3 scripts/make_demo_video.py --out artifacts/v1.0.0-video

Exit codes: 0 built, 2 BLOCKED (console or tooling unavailable).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

CONSOLE_URL = "http://127.0.0.1:18080/"
NODE_MODULES = Path("/tmp/video-tools/node_modules")

SEGMENTS = [
    ("cover",
     "What happens if a trade completes, but the buyer never receives a reply?"),
    ("console",
     "Two sellers offer euros at the same price. The buyer takes sixty thousand euros and the "
     "engine records two separate fills."),
    ("console",
     "The active engine stops before the client sees its receipt. The client retries with the "
     "same command identifier. After promotion the new leader returns the original order and "
     "both execution identifiers."),
    ("console",
     "One execution arrives in analytics a second time. Both genuine fills still count. The "
     "repeated delivery is counted and suppressed, and it never adds money."),
    ("console",
     "The independent check confirms sixty-six thousand dollars, eighty-two point five percent "
     "of the limit, and one eighty-percent warning. The operator console shows the money and the "
     "evidence on the same screen."),
    ("end",
     "Replay the same test from the GitHub release."),
]

COVER_HTML = """<!doctype html><html><body style="margin:0;width:1920px;height:1080px;
background:linear-gradient(135deg,#0d1117,#161b22);color:#e6edf3;
font-family:ui-monospace,Menlo,Consolas,monospace;display:flex;flex-direction:column;
justify-content:center;padding:120px;box-sizing:border-box">
<div style="font-size:22px;color:#8b949e;letter-spacing:.2em">RESILIENT CORE TRADING</div>
<div style="font-size:88px;font-weight:700;margin:28px 0;line-height:1.1">v1.0 Post-Trade</div>
<div style="font-size:34px;color:#8b949e;max-width:1400px;line-height:1.5">
A retried client order, its original fills, and the buyer's session turnover.</div>
<div style="margin-top:56px;font-size:24px;color:#3fb950">
github.com/SergeyGer/Resilient-Core-Trading</div></body></html>"""

END_HTML = """<!doctype html><html><body style="margin:0;width:1920px;height:1080px;
background:#0d1117;color:#e6edf3;font-family:ui-monospace,Menlo,Consolas,monospace;
display:flex;flex-direction:column;justify-content:center;padding:120px;box-sizing:border-box">
<div style="font-size:72px;font-weight:700">Replay the same test</div>
<div style="font-size:34px;color:#8b949e;margin-top:32px;line-height:1.7">
make up-v1<br>make demo-v1<br>make verify<br>make chaos-v1</div>
<div style="margin-top:56px;font-size:26px;color:#3fb950">
Release v1.0.0 - evidence attached to the tag</div></body></html>"""

CAPTURE_JS = """const { chromium } = require('playwright-core');
(async () => {
  const out = process.argv[2];
  const browser = await chromium.launch({args: ['--no-sandbox']});
  const page = await browser.newPage({viewport: {width: 1440, height: 1100}, deviceScaleFactor: 1});
  await page.goto('http://127.0.0.1:18080/', {waitUntil: 'networkidle'});
  await page.waitForTimeout(3500);
  await page.screenshot({path: out + '/console.png', fullPage: true});
  await page.setViewportSize({width: 1920, height: 1080});
  await page.setContent(process.argv[3]);
  await page.screenshot({path: out + '/cover.png'});
  await page.setContent(process.argv[4]);
  await page.screenshot({path: out + '/end.png'});
  await browser.close();
})();"""


def wait_console(timeout: float = 180) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(CONSOLE_URL + "health", timeout=2) as response:
                if response.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(0.5)
    return False


def run(args: list[str], check: bool = True, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, check=check, timeout=timeout)


def audio_duration(path: Path) -> float:
    result = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                  "-of", "default=noprint_wrappers=1:nokey=1", str(path)])
    return float(result.stdout.strip())


def build_srt(timings: list[tuple[float, float]], texts: list[str], path: Path) -> None:
    lines = []
    for index, ((start, end), text) in enumerate(zip(timings, texts), start=1):
        def stamp(value: float) -> str:
            hours = int(value // 3600)
            minutes = int(value % 3600 // 60)
            seconds = value % 60
            return f"{hours:02d}:{minutes:02d}:{seconds:06.3f}".replace(".", ",")
        wrapped = text if len(text) <= 78 else "\n".join(
            text[i:i + 78] for i in range(0, len(text), 78))
        lines.append(f"{index}\n{stamp(start)} --> {stamp(end)}\n{wrapped}\n")
    path.write_text("\n".join(lines), encoding="utf-8")


def build_vtt(timings: list[tuple[float, float]], texts: list[str], path: Path) -> None:
    def stamp(value: float) -> str:
        hours = int(value // 3600)
        minutes = int(value % 3600 // 60)
        seconds = value % 60
        return f"{hours:02d}:{minutes:02d}:{seconds:06.3f}"
    lines = ["WEBVTT", ""]
    for index, ((start, end), text) in enumerate(zip(timings, texts), start=1):
        lines.append(f"{stamp(start)} --> {stamp(end)}")
        lines.append(text)
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(common.ROOT / "artifacts" / "v1.0.0-video"))
    args = parser.parse_args()
    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = (common.ROOT / out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    for tool in ("ffmpeg", "ffprobe", "espeak-ng", "node"):
        if shutil.which(tool) is None:
            print(f"BLOCKED: {tool} is not available")
            return 2
    if not (NODE_MODULES / "playwright-core").exists():
        print(f"BLOCKED: playwright-core is not installed at {NODE_MODULES}")
        return 2
    if not wait_console():
        print("BLOCKED: the operator console is not reachable; start the stack with make up-v1")
        return 2

    capture_js = out_dir / "capture.js"
    capture_js.write_text(CAPTURE_JS)
    result = subprocess.run(
        ["node", str(capture_js), str(out_dir), COVER_HTML, END_HTML],
        capture_output=True, text=True, timeout=180,
        env={**os.environ, "NODE_PATH": str(NODE_MODULES)})
    if result.returncode != 0:
        print(f"BLOCKED: console capture failed: {result.stderr[-800:]}")
        return 2

    texts = [text for _, text in SEGMENTS]
    audio_files = []
    timings = []
    start = 0.0
    for index, text in enumerate(texts, start=1):
        wav = out_dir / f"segment-{index}.wav"
        run(["espeak-ng", "-v", "en-gb", "-s", "158", "-p", "35", "-w", str(wav), text], timeout=60)
        duration = audio_duration(wav) + 0.45
        timings.append((start + 0.25, start + duration - 0.2))
        start += duration
        audio_files.append(wav)
    build_srt(timings, texts, out_dir / "captions.srt")
    build_vtt(timings, texts, out_dir / "captions.vtt")

    # Concatenate narration.
    listing = out_dir / "audio-list.txt"
    listing.write_text("\n".join(f"file '{wav.resolve()}'" for wav in audio_files) + "\n")
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
         "-c", "copy", str(out_dir / "narration.wav")], timeout=120)

    # Video segments: cover, console views, end card.
    images = ["cover.png", "console.png", "console.png", "console.png", "console.png", "end.png"]
    durations = [timings[0][1] - timings[0][0] + 0.4] + [
        (timings[i][1] - timings[i][0]) + 0.4 for i in range(1, len(timings) - 1)
    ] + [timings[-1][1] - timings[-1][0] + 1.2]
    filters = []
    concat_inputs = []
    for index, (image, duration) in enumerate(zip(images, durations)):
        filters.append(
            f"[{index}:v]scale=1920:1080:force_original_aspect_ratio=decrease,"
            f"pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=0x0d1117,fps=30,"
            f"trim=duration={duration:.3f},setpts=PTS-STARTPTS[v{index}]")
        concat_inputs.append(f"[v{index}]")
    filter_complex = ";".join(filters) + ";" + "".join(concat_inputs) + \
        f"concat=n={len(images)}:v=1:a=0[vid]"
    command = ["ffmpeg", "-y"]
    for image, duration in zip(images, durations):
        command += ["-loop", "1", "-t", f"{duration:.3f}", "-i", str(out_dir / image)]
    command += ["-i", str(out_dir / "narration.wav")]
    filter_complex += f";[vid]subtitles={out_dir / 'captions.srt'}:force_style=" \
                      "'FontName=DejaVu Sans Mono,FontSize=20,PrimaryColour=&H00E6EDF3," \
                      "OutlineColour=&H00000000,BorderStyle=1,Outline=1,Shadow=0,MarginV=36'[vout]"
    command += ["-filter_complex", filter_complex, "-map", "[vout]", "-map", f"{len(images)}:a",
                "-c:v", "libx264", "-preset", "medium", "-crf", "21", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k", "-shortest",
                str(out_dir / "resilient-core-trading-v1.0-demo.mp4")]
    result = run(command, check=False, timeout=900)
    if result.returncode != 0:
        print(f"BLOCKED: video assembly failed: {result.stderr[-1200:]}")
        return 2

    # Social preview taken from the real run console capture.
    run(["ffmpeg", "-y", "-i", str(out_dir / "console.png"), "-vf",
         "scale=1280:640:force_original_aspect_ratio=increase,crop=1280:640",
         str(out_dir / "social-preview-1280x640.png")], timeout=120)

    manifest = {
        "schema_version": 1,
        "release": "v1.0.0",
        "video": "resilient-core-trading-v1.0-demo.mp4",
        "captions": ["captions.vtt", "captions.srt"],
        "social_preview": "social-preview-1280x640.png",
        "duration_seconds": round(durations[-1] + sum(durations[:-1]), 2),
        "resolution": "1920x1080",
        "codec": "H.264/AAC",
        "narration": "synthesized English narration (en-gb) from the demonstration script",
        "screens": ["cover", "operator console from a real run", "end card"],
        "console_capture": "headless Chromium screenshot of the local operator console",
        "source_run": "operator console rendered from the committed analytical evidence run",
    }
    (out_dir / "video-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps({"video": str(out_dir / manifest["video"]),
                      "social_preview": str(out_dir / manifest["social_preview"]),
                      "duration_seconds": manifest["duration_seconds"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
