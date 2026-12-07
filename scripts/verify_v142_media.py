#!/usr/bin/env python3
"""Measure the exported v1.4.2 film and validate M1/M2 media acceptance rules."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SILENCE_RE = re.compile(r"silence_(start|end): ([0-9.]+)")
SRT_TIME = re.compile(r"^(\d{2}):(\d{2}):(\d{2})[,.](\d{3})$")


def run(command: list[str], timeout: int = 600) -> subprocess.CompletedProcess:
    result = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True,
                            timeout=timeout)
    if result.returncode != 0:
        raise RuntimeError(f"{command[0]} failed: {(result.stderr or result.stdout)[-1000:]}")
    return result


def probe(path: Path) -> dict:
    loaded = json.loads(run(["ffprobe", "-v", "error", "-show_entries",
                             "format=duration:stream=codec_type,codec_name,width,height,avg_frame_rate",
                             "-of", "json", str(path)]).stdout)
    streams = {stream["codec_type"]: stream for stream in loaded["streams"]}
    return {"duration": float(loaded["format"]["duration"]),
            "video": streams.get("video"), "audio": streams.get("audio")}


def detect_silence(path: Path) -> dict:
    completed = subprocess.run(
        ["ffmpeg", "-v", "info", "-i", str(path), "-map", "0:a:0", "-af",
         "silencedetect=noise=-40dB:d=0.25", "-f", "null", "-"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=900)
    silences = []
    current = None
    for line in (completed.stderr or "").splitlines():
        match = SILENCE_RE.search(line)
        if not match:
            continue
        kind, value = match.group(1), float(match.group(2))
        if kind == "start":
            current = {"start": value}
        elif current is not None:
            current["end"] = value
            silences.append(current)
            current = None
    if current is not None:
        current["end"] = probe(path)["duration"]
        silences.append(current)
    total = probe(path)["duration"]
    speech = []
    cursor = 0.0
    for silence in silences:
        if silence["start"] > cursor:
            speech.append({"start": cursor, "end": silence["start"]})
        cursor = max(cursor, silence["end"])
    if cursor < total:
        speech.append({"start": cursor, "end": total})
    return {"total": total, "silences": silences, "speech": speech}


def srt_seconds(value: str) -> float:
    match = SRT_TIME.match(value.strip())
    if not match:
        raise ValueError(value)
    hours, minutes, seconds, millis = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(millis) / 1000


def read_captions(path: Path) -> list[dict]:
    cues = []
    for block in path.read_text().replace("\r\n", "\n").split("\n\n"):
        lines = [line for line in block.splitlines() if line.strip()]
        if len(lines) < 3 or "-->" not in lines[1]:
            continue
        start, end = [part.strip() for part in lines[1].split("-->")]
        cues.append({"start": srt_seconds(start), "end": srt_seconds(end),
                     "text": " ".join(lines[2:]).strip(), "lines": len(lines) - 2})
    return cues


def verify(master: Path, timeline_report: Path, captions: Path) -> dict:
    info = probe(master)
    report = json.loads(timeline_report.read_text())
    scenes = report["scenes"]
    cues = read_captions(captions)
    silence = detect_silence(master)
    checks: list[dict] = []

    def check(identifier: str, passed: bool, detail: str, expected=None, observed=None):
        checks.append({"id": identifier, "status": "PASS" if passed else "FAIL",
                       "detail": detail, "expected": expected, "observed": observed})
        print(f"  [{'PASS' if passed else 'FAIL'}] {identifier}: {detail}", flush=True)

    video = info["video"] or {}; audio = info["audio"] or {}
    check("master.container", video.get("codec_name") == "h264" and audio.get("codec_name") == "aac",
          f"video={video.get('codec_name')} audio={audio.get('codec_name')}")
    check("master.resolution", video.get("width") == 1920 and video.get("height") == 1080,
          f"{video.get('width')}x{video.get('height')}")
    check("master.fps", video.get("avg_frame_rate") == "60/1", str(video.get("avg_frame_rate")))
    check("master.duration", 115.0 <= info["duration"] <= 125.0, f"{info['duration']:.3f}s")
    speech = silence["speech"]
    check("speech.starts_at_zero", bool(speech) and speech[0]["start"] <= 0.30,
          f"first speech start {speech[0]['start'] if speech else 'none'}")
    check("speech.ends_near_end", bool(speech) and speech[-1]["end"] >= info["duration"] - 0.50,
          f"last speech end {speech[-1]['end'] if speech else 'none'} of {info['duration']:.3f}")
    gaps = [round(speech[index + 1]["start"] - speech[index]["end"], 3)
            for index in range(len(speech) - 1)]
    check("speech.continuous", all(gap <= 1.0 for gap in gaps),
          f"max narration gap {max(gaps) if gaps else 0:.3f}s", 1.0, gaps)
    cut_checks = []
    for scene in scenes:
        cut = scene["start_seconds"]
        starts = [interval for interval in speech if interval["end"] > cut]
        onset = starts[0]["start"] if starts else None
        ok = onset is not None and onset - cut <= 0.30
        cut_checks.append({"scene": scene["id"], "cut": cut, "speech_onset": onset,
                           "delta": None if onset is None else round(onset - cut, 3),
                           "status": "PASS" if ok else "FAIL"})
        check(f"speech.cut.{scene['id']}", ok,
              f"scene {scene['id']} onset {onset} cut {cut}")
    interface_names = {"kafka": "Kafka", "clickhouse": "ClickHouse", "grafana": "Grafana"}
    for scene in scenes:
        product = interface_names.get(scene["id"])
        if not product:
            continue
        scene_cues = [cue for cue in cues if scene["start_seconds"] - 1e-6 <= cue["start"] <
                      scene["end_seconds"]]
        first = scene_cues[0] if scene_cues else None
        check(f"captions.product.{scene['id']}",
              first is not None and product.lower() in first["text"].lower()
              and first["start"] - scene["start_seconds"] <= 1.0,
              f"first caption {first['text'] if first else 'none'}")
    check("captions.no_overlap", all(cues[index]["end"] <= cues[index + 1]["start"] + 1e-3
                                     for index in range(len(cues) - 1)),
          f"{len(cues)} cues")
    check("captions.two_lines", all(cue["lines"] <= 2 for cue in cues),
          f"max lines {max((cue['lines'] for cue in cues), default=0)}")
    check("captions.bounds", bool(cues) and cues[0]["start"] >= 0.0
          and cues[-1]["end"] <= info["duration"] + 1e-3,
          f"first={cues[0]['start'] if cues else None} last={cues[-1]['end'] if cues else None}")
    for scene in scenes:
        scene_cues = [cue for cue in cues if scene["start_seconds"] - 1e-6 <= cue["start"] <
                      scene["end_seconds"]]
        if not scene_cues:
            check(f"captions.scene.{scene['id']}", False, "no cues")
            continue
        check(f"captions.scene.{scene['id']}",
              scene_cues[0]["start"] - scene["start_seconds"] <= 0.30,
              f"first cue offset {scene_cues[0]['start'] - scene['start_seconds']:.3f}s")
    verdict = "PASS" if all(item["status"] == "PASS" for item in checks) else "FAIL"
    return {"schema_version": 1, "master": str(master.relative_to(ROOT)),
            "master_sha256": __import__("hashlib").sha256(master.read_bytes()).hexdigest(),
            "media": {"duration": info["duration"],
                      "video": {key: video.get(key) for key in ("codec_name", "width", "height", "avg_frame_rate")},
                      "audio": {key: audio.get(key) for key in ("codec_name", "sample_rate", "channels")}},
            "silences": silence["silences"],
            "speech_intervals": speech, "gaps": gaps, "cut_checks": cut_checks,
            "caption_count": len(cues), "checks": checks, "verdict": verdict}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--master", default=str(ROOT / "artifacts" / "resilient-core-trading-v1.4.2-demo.mp4"))
    parser.add_argument("--timeline-report", default=str(ROOT / "evidence" / "examples" / "v1.4.2" / "film" / "timeline-report.json"))
    parser.add_argument("--captions", default=str(ROOT / "evidence" / "examples" / "v1.4.2" / "film" / "v1.4.2-film.srt"))
    parser.add_argument("--out", default=str(ROOT / "evidence" / "examples" / "v1.4.2" / "film" / "media-acceptance.json"))
    parser.add_argument("--negative-control", action="store_true")
    args = parser.parse_args()
    master = Path(args.master)
    result = verify(master, Path(args.timeline_report), Path(args.captions))
    if args.negative_control:
        negative = ROOT / "artifacts" / "film-v142-work" / "delayed-control.mp4"
        negative.parent.mkdir(parents=True, exist_ok=True)
        run(["ffmpeg", "-y", "-v", "error", "-i", str(master), "-af",
             "adelay=1200|1200", "-c:v", "copy", "-c:a", "aac", str(negative)])
        negative_result = verify(negative, Path(args.timeline_report), Path(args.captions))
        result["negative_control"] = {"path": str(negative.relative_to(ROOT)),
                                      "verdict": negative_result["verdict"],
                                      "failed": [item for item in negative_result["checks"]
                                                 if item["status"] != "PASS"]}
        if negative_result["verdict"] != "FAIL":
            result["verdict"] = "FAIL"
            result["checks"].append({"id": "negative_control", "status": "FAIL",
                                     "detail": "delayed copy was not rejected"})
        else:
            result["checks"].append({"id": "negative_control", "status": "PASS",
                                     "detail": "deliberately delayed copy rejected"})
        result["verdict"] = "PASS" if all(item["status"] == "PASS"
                                          for item in result["checks"]) else "FAIL"
    target = Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"verdict": result["verdict"],
                      "failed": [item for item in result["checks"] if item["status"] != "PASS"]},
                     indent=2))
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
