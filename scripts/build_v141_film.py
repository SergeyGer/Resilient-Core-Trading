#!/usr/bin/env python3
"""Build the v1.4.1 two-minute primary film from the recorded evidence assets.

Inputs: the committed English narration segments under deploy/demo/voiceover-v141 and the interface
screenshots/console captures under evidence/examples/v1.4.1. Output: a 1920x1080 60 fps H.264/AAC film
with SRT/WebVTT captions. Requires ffmpeg and Node with puppeteer for the closing card.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VOICE = ROOT / "deploy" / "demo" / "voiceover-v141"
EVIDENCE = ROOT / "evidence" / "examples" / "v1.4.1"
WORK = ROOT / "artifacts" / "film-v141-work"
OUTPUT = ROOT / "artifacts" / "resilient-core-trading-v1.4.1-demo.mp4"
CAPTIONS = ROOT / "evidence" / "examples" / "v1.4.1" / "film"

SCENES = [
    ("open", 8.5), ("trade", 21.0), ("failover", 16.0), ("kafka", 20.0),
    ("clickhouse", 20.0), ("grafana", 20.0), ("close", 14.5),
]


def run(command: list[str], timeout: int = 900) -> subprocess.CompletedProcess:
    result = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True,
                            timeout=timeout)
    if result.returncode != 0:
        raise RuntimeError(f"{command[0]} failed: {(result.stderr or result.stdout)[-800:]}")
    return result


def prepare_image(source: Path, target: Path, crop: str | None = None) -> None:
    filter_chain = (crop + "," if crop else "") + (
        "scale=2880:1620:force_original_aspect_ratio=decrease:flags=lanczos,"
        "pad=2880:1620:(ow-iw)/2:(oh-ih)/2:color=0x0d1117")
    run(["ffmpeg", "-y", "-v", "error", "-i", str(source), "-vf", filter_chain,
         "-frames:v", "1", str(target)])


def close_card() -> Path:
    target = WORK / "close-card.png"
    html = WORK / "close-card.html"
    html.write_text("""<!doctype html><html><head><meta charset="utf-8"><style>
      html,body{margin:0;background:#0b1020;color:#e6edf3;width:1920px;height:1080px;
        font-family:ui-monospace,Consolas,monospace}
      .wrap{padding:120px 140px}.title{font-size:84px;color:#7dd3fc;letter-spacing:4px}
      .sub{font-size:38px;color:#8b949e;margin-top:28px}
      .cmd{font-size:46px;color:#3fb950;margin-top:60px}
      .url{font-size:34px;color:#d29922;margin-top:90px}
    </style></head><body><div class="wrap">
      <div class="title">RESILIENT CORE TRADING</div>
      <div class="sub">Simulated spot FX venue - tested reproduction</div>
      <div class="cmd">$ make demo-v1<br>$ make wp02-faults</div>
      <div class="url">github.com/SergeyGer/Resilient-Core-Trading</div>
    </div></body></html>""")
    node = subprocess.run(
        ["node", str(ROOT / "deploy" / "demo" / "video" / "capture.js"),
         "--html-file", str(html), "--out", str(target), "--wait", "500"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=300,
        env=dict(__import__("os").environ, NODE_PATH="/tmp/demo-video/node_modules"))
    if node.returncode != 0:
        raise RuntimeError(f"close card render failed: {node.stderr[-500:]}")
    return target


def build_audio(total: float) -> Path:
    durations = json.loads((VOICE / "segments.json").read_text())["segments"]
    parts: list[Path] = []
    cursor = 0.0
    silence_index = 0
    for (name, scene_duration), segment in zip(SCENES, durations):
        if abs(cursor - float(segment["duration_seconds"])) < 0:
            pass
        # Scene boundaries are the audio starts; narration is shorter than its scene.
        gap = WORK / f"silence-{silence_index}.wav"
        gap_duration = max(0.0, scene_duration - float(segment["duration_seconds"]))
        run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
             "anullsrc=channel_layout=stereo:sample_rate=48000", "-t",
             f"{gap_duration:.3f}", str(gap)])
        parts.append(gap)
        silence_index += 1
        wav = WORK / f"voice-{name}.wav"
        run(["ffmpeg", "-y", "-v", "error", "-i", str(VOICE / segment["file"]), "-ar", "48000",
             "-ac", "2", str(wav)])
        parts.append(wav)
        cursor += scene_duration
    if total > cursor:
        tail = WORK / "silence-tail.wav"
        run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
             "anullsrc=channel_layout=stereo:sample_rate=48000", "-t",
             f"{total - cursor:.3f}", str(tail)])
        parts.append(tail)
    listing = WORK / "audio.txt"
    listing.write_text("\n".join(f"file '{part.as_posix()}'" for part in parts) + "\n")
    output = WORK / "narration.wav"
    run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
         "-c", "copy", str(output)])
    return output


def write_captions(scene_starts: list[float]) -> None:
    CAPTIONS.mkdir(parents=True, exist_ok=True)
    segments = json.loads((VOICE / "segments.json").read_text())["segments"]
    srt_lines: list[str] = []
    vtt_lines = ["WEBVTT", ""]
    index = 1
    for (name, duration), segment in zip(SCENES, segments):
        start = scene_starts[SCENES.index((name, duration))]
        end = start + float(segment["duration_seconds"])
        srt_lines.append(f"{index}\n{_timestamp(start)} --> {_timestamp(end)}\n"
                         f"{segment['text']}\n")
        vtt_lines.append(f"{_timestamp(start, vtt=True)} --> {_timestamp(end, vtt=True)}")
        vtt_lines.append(segment["text"] + "\n")
        index += 1
    (CAPTIONS / "v1.4.1-film.srt").write_text("\n".join(srt_lines))
    (CAPTIONS / "v1.4.1-film.vtt").write_text("\n".join(vtt_lines))


def _timestamp(seconds: float, vtt: bool = False) -> str:
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    whole = int(seconds)
    millis = int(round((seconds - whole) * 1000))
    return f"{int(hours):02d}:{int(minutes):02d}:{whole:02d}{'.' if vtt else ','}{millis:03d}"


def main() -> int:
    WORK.mkdir(parents=True, exist_ok=True)
    CAPTIONS.mkdir(parents=True, exist_ok=True)
    source = {
        "open": EVIDENCE / "operator-console-live.png",
        "trade": EVIDENCE / "operator-console-live.png",
        "failover": EVIDENCE / "operator-console-live.png",
        "kafka": EVIDENCE / "interface-kafka.png",
        "clickhouse": EVIDENCE / "interface-clickhouse.png",
        "grafana": EVIDENCE / "interface-grafana.png",
        "close": close_card(),
    }
    crops = {
        "open": "crop=1920:500:0:45",
        "trade": "crop=1920:600:0:470",
        "failover": "crop=1920:470:0:45",
    }
    scene_files: list[Path] = []
    scene_starts: list[float] = []
    cursor = 0.0
    for name, duration in SCENES:
        scene_starts.append(cursor)
        image = WORK / f"scene-{name}.png"
        prepare_image(source[name], image, crops.get(name))
        segment = WORK / f"scene-{name}.mp4"
        if name in ("kafka", "clickhouse", "grafana"):
            video_filter = "scale=1920:1080:flags=lanczos,fps=60,format=yuv420p"
        else:
            video_filter = ("zoompan=z='min(1+0.00012*on,1.06)':d=1:"
                            "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1920x1080,"
                            "fps=60,format=yuv420p")
        run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-t", f"{duration:.3f}",
             "-i", str(image), "-vf", video_filter,
             "-c:v", "libx264", "-preset", "medium", "-crf", "20", str(segment)])
        scene_files.append(segment)
        cursor += duration
    total = cursor
    video_listing = WORK / "video.txt"
    video_listing.write_text("\n".join(f"file '{path.as_posix()}'" for path in scene_files) + "\n")
    silent = WORK / "film-silent.mp4"
    run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i",
         str(video_listing), "-c", "copy", str(silent)])
    audio = build_audio(total)
    run(["ffmpeg", "-y", "-v", "error", "-i", str(silent), "-i", str(audio), "-t",
         f"{total:.3f}", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", str(OUTPUT)])
    write_captions(scene_starts)
    probe = run(["ffprobe", "-v", "error", "-show_entries", "format=duration,size,bit_rate",
                 "-show_entries", "stream=codec_name,width,height,avg_frame_rate,sample_rate,channels",
                 "-of", "json", str(OUTPUT)])
    print(probe.stdout)
    print(f"film: {OUTPUT}")
    print(f"captions: {CAPTIONS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
