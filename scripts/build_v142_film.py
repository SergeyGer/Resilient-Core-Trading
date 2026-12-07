#!/usr/bin/env python3
"""Build the v1.4.2 primary film from one validated edit timeline."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FPS = 60
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
TIME_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2})[,.](\d{3})$")


def run(command: list[str], timeout: int = 1800) -> subprocess.CompletedProcess:
    result = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True,
                            timeout=timeout)
    if result.returncode != 0:
        raise RuntimeError(f"{command[0]} failed: {(result.stderr or result.stdout)[-1200:]}")
    if "Stray %" in (result.stderr or ""):
        raise RuntimeError(f"{command[0]} emitted an unescaped drawtext percent: "
                           f"{(result.stderr or '')[-500:]}")
    return result


def duration(path: Path) -> float:
    return float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                      "-of", "csv=p=0", str(path)]).stdout.strip())


def srt_time(value: str) -> float:
    match = TIME_RE.match(value.strip())
    if not match:
        raise ValueError(f"invalid SRT timestamp {value!r}")
    hours, minutes, seconds, millis = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(millis) / 1000


def trim_info(path: Path) -> dict:
    """Measure leading/trailing silence so the voice starts and ends on a word."""
    total = duration(path)
    completed = subprocess.run(
        ["ffmpeg", "-v", "info", "-i", str(path), "-af",
         "silencedetect=noise=-40dB:d=0.05", "-f", "null", "-"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=600)
    silences = []
    current = None
    for line in (completed.stderr or "").splitlines():
        match = re.search(r"silence_(start|end): ([0-9.]+)", line)
        if not match:
            continue
        if match.group(1) == "start":
            current = float(match.group(2))
        elif current is not None:
            silences.append((current, float(match.group(2))))
            current = None
    lead = silences[0][1] if silences and silences[0][0] <= 0.02 else 0.0
    tail = total - silences[-1][0] if silences and silences[-1][1] >= total - 0.05 else 0.0
    return {"total": total, "lead": lead, "tail": tail,
            "trimmed": max(0.0, total - lead - tail)}


def read_srt(path: Path) -> list[dict]:
    blocks = [block for block in path.read_text().replace("\r\n", "\n").split("\n\n")
              if block.strip()]
    cues = []
    for block in blocks:
        lines = [line for line in block.splitlines() if line.strip()]
        if len(lines) < 3:
            continue
        if "-->" not in lines[1]:
            continue
        start_text, end_text = [part.strip() for part in lines[1].split("-->")]
        cues.append({"start": srt_time(start_text), "end": srt_time(end_text),
                     "text": " ".join(lines[2:]).strip()})
    return cues


def timestamp(seconds: float, vtt: bool = False) -> str:
    millis = int(round(seconds * 1000))
    hours, remainder = divmod(millis, 3600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole, millis = divmod(remainder, 1000)
    separator = "." if vtt else ","
    return f"{hours:02d}:{minutes:02d}:{whole:02d}{separator}{millis:03d}"


def load(timeline_path: Path) -> tuple[dict, dict]:
    timeline = json.loads(timeline_path.read_text())
    voice_path = ROOT / timeline["voiceover"]
    voice = json.loads(voice_path.read_text())
    return timeline, voice


def validate(timeline: dict, voice: dict) -> dict:
    scenes = timeline.get("scenes") or []
    if len(scenes) < 5:
        raise ValueError("timeline needs at least five scenes")
    total = float(timeline.get("duration_seconds") or scenes[-1]["end_seconds"])
    if not (115.0 <= total <= 125.0):
        raise ValueError(f"master duration {total}s must be within 115-125s")
    if timeline.get("fps") != FPS:
        raise ValueError(f"timeline fps must be {FPS}")
    ids = [scene.get("id") for scene in scenes]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate scene ids: {ids}")
    if abs(scenes[0]["start_seconds"]) > 1e-6:
        raise ValueError("timeline must start at zero")
    if abs(scenes[-1]["end_seconds"] - total) > 1e-6:
        raise ValueError("timeline must end at the declared master duration")
    for index, scene in enumerate(scenes):
        if scene["end_seconds"] <= scene["start_seconds"]:
            raise ValueError(f"scene {scene['id']} has non-positive duration")
        if index and abs(scene["start_seconds"] - scenes[index - 1]["end_seconds"]) > 1e-6:
            raise ValueError(f"scene {scene['id']} does not start at the previous end")
        source = ROOT / scene["source"]
        if not source.exists():
            raise ValueError(f"scene {scene['id']} source missing: {source}")
        if scene.get("kind") == "opening-card" and abs(
                scene["end_seconds"] - scene["start_seconds"] - 5.0) > 1e-6:
            raise ValueError("opening card must be five seconds")
        if scene.get("kind") == "closing-card" and abs(
                scene["end_seconds"] - scene["start_seconds"] - 5.0) > 1e-6:
            raise ValueError("closing card must be five seconds")
        if scene.get("kind") == "interface" and scene["end_seconds"] - scene["start_seconds"] < 20.0:
            raise ValueError(f"interface scene {scene['id']} must be at least 20 seconds")
    segments = {segment["name"]: segment for segment in voice.get("segments", [])}
    names = [scene["narration"] for scene in scenes]
    if set(names) != set(segments):
        raise ValueError(f"narration names do not match timeline: {names} vs {sorted(segments)}")
    report_scenes = []
    for scene in scenes:
        segment = segments[scene["narration"]]
        audio = ROOT / "deploy" / "demo" / "voiceover-v142" / segment["file"]
        subtitles = audio.with_suffix(".srt")
        if not audio.exists() or not subtitles.exists():
            raise ValueError(f"missing narration or subtitle for {scene['id']}")
        audio_duration = duration(audio)
        scene_duration = scene["end_seconds"] - scene["start_seconds"]
        trim = trim_info(audio)
        trimmed = trim["trimmed"]
        if trimmed > scene_duration + 1e-3:
            raise ValueError(
                f"speech overlong in scene {scene['id']} after edge trimming: "
                f"{trimmed:.3f}s > {scene_duration:.3f}s")
        gap = scene_duration - trimmed
        if gap > 1.0 + 1e-6:
            raise ValueError(
                f"unplanned narration gap in scene {scene['id']} after trimming: "
                f"{trimmed:.3f}s voice -> {gap:.3f}s gap")
        cues = read_srt(subtitles)
        if not cues:
            raise ValueError(f"no captions for scene {scene['id']}")
        report_scenes.append({
            "id": scene["id"], "kind": scene["kind"], "product": scene.get("product"),
            "start_seconds": scene["start_seconds"], "end_seconds": scene["end_seconds"],
            "in_frame": round(scene["start_seconds"] * FPS),
            "out_frame": round(scene["end_seconds"] * FPS),
            "source": scene["source"], "narration": scene["narration"],
            "spoken": scene["spoken"], "audio_file": str(audio.relative_to(ROOT)),
            "source_audio_seconds": round(audio_duration, 3),
            "lead_trim_seconds": round(trim["lead"], 3),
            "tail_trim_seconds": round(trim["tail"], 3),
            "audio_duration_seconds": round(trimmed, 3),
            "audio_onset_seconds": scene["start_seconds"],
            "audio_end_seconds": round(scene["start_seconds"] + trimmed, 3),
            "gap_after_seconds": round(gap, 3),
            "caption_count": len(cues),
            "highlight": scene.get("highlight"),
            "highlights": scene.get("highlights"),
        })
    return {"total_seconds": total, "scenes": report_scenes}


def build_captions(report: dict, target: Path) -> dict:
    cues_out: list[dict] = []
    max_lines = 0
    for scene in report["scenes"]:
        segment = scene["narration"]
        subtitle = (ROOT / "deploy" / "demo" / "voiceover-v142" / (segment + ".srt"))
        cues = read_srt(subtitle)
        lead = float(scene.get("lead_trim_seconds") or 0.0)
        for cue in cues:
            start = scene["start_seconds"] + max(0.0, cue["start"] - lead)
            end = scene["start_seconds"] + max(0.0, cue["end"] - lead)
            end = min(end, scene["start_seconds"] + float(
                scene.get("audio_duration_seconds") or scene["end_seconds"] - scene["start_seconds"]))
            if end <= start:
                continue
            text = cue["text"]
            lines = text.count("\n") + 1
            max_lines = max(max_lines, lines)
            cues_out.append({"start": start, "end": end, "text": text,
                             "scene": scene["id"]})
    cues_out.sort(key=lambda item: (item["start"], item["end"]))
    for index, cue in enumerate(cues_out[:-1]):
        if cue["end"] > cues_out[index + 1]["start"]:
            cue["end"] = cues_out[index + 1]["start"]
    target.parent.mkdir(parents=True, exist_ok=True)
    srt_lines = []
    vtt_lines = ["WEBVTT", ""]
    for index, cue in enumerate(cues_out, start=1):
        srt_lines.append(f"{index}\n{timestamp(cue['start'])} --> "
                         f"{timestamp(cue['end'])}\n{cue['text']}\n")
        vtt_lines.append(f"{timestamp(cue['start'], vtt=True)} --> "
                         f"{timestamp(cue['end'], vtt=True)}\n{cue['text']}\n")
    (target.parent / (target.name + ".srt")).write_text("\n".join(srt_lines))
    (target.parent / (target.name + ".vtt")).write_text("\n".join(vtt_lines))
    return {"count": len(cues_out), "max_lines": max_lines, "cues": cues_out}


def image_filter(scene: dict) -> str:
    filters = ["scale=1920:1080:force_original_aspect_ratio=decrease",
               "pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=0x0d1117"]
    highlight = scene.get("highlight")
    highlights = list(scene.get("highlights") or [])
    if highlight:
        highlights.append(highlight)
    for highlight in highlights:
        x, y, w, h = (int(highlight["x"]), int(highlight["y"]),
                      int(highlight["w"]), int(highlight["h"]))
        filters.append(f"drawbox=x={x}:y={y}:w={w}:h={h}:color=0xf0b429@0.9:t=3")
        label = str(highlight.get("label", "")).replace("'", "\u2019").replace(":", "\\:")
        if label:
            label_y = y - 30 if y >= 60 else y + h + 8
            filters.append(
                f"drawtext=fontfile={FONT}:text='{label}':x={max(4, x)}:y={max(4, label_y)}:"
                f"fontsize=20:fontcolor=0xf0b429:box=1:boxcolor=0x0d1117@0.8:boxborderw=4")
    filters.append("fps=60")
    filters.append("format=yuv420p")
    return ",".join(filters)


def build(timeline_path: Path, out_path: Path, report_path: Path,
          validate_only: bool = False) -> int:
    timeline, voice = load(timeline_path)
    report = validate(timeline, voice)
    captions_target = ROOT / timeline.get("captions", "evidence/examples/v1.4.2/film/v1.4.2-film")
    captions = build_captions(report, captions_target)
    report["captions"] = {"count": captions["count"], "max_lines": captions["max_lines"]}
    report["title"] = timeline.get("title")
    report["run_manifest"] = timeline.get("run_manifest")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2) + "\n")
    if validate_only:
        print(json.dumps({"verdict": "PASS", "scenes": len(report["scenes"]),
                          "captions": captions["count"], "max_lines": captions["max_lines"]}, indent=2))
        return 0
    work = ROOT / "artifacts" / "film-v142-work"
    work.mkdir(parents=True, exist_ok=True)
    video_segments = []
    audio_parts: list[Path] = []
    for scene in report["scenes"]:
        segment = next(item for item in voice["segments"] if item["name"] == scene["narration"])
        image = ROOT / scene["source"]
        video = work / f"scene-{scene['id']}.mp4"
        run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-t",
             f"{scene['end_seconds'] - scene['start_seconds']:.3f}", "-i", str(image),
             "-vf", image_filter({**scene, "highlight": scene.get("highlight"),
                                  "highlights": scene.get("highlights")}),
             "-r", "60", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
             "-pix_fmt", "yuv420p", str(video)])
        video_segments.append(video)
        voice_wav = work / f"voice-{scene['id']}.wav"
        lead = float(scene.get("lead_trim_seconds") or 0.0)
        tail = float(scene.get("tail_trim_seconds") or 0.0)
        source_seconds = float(scene.get("source_audio_seconds") or 0.0)
        run(["ffmpeg", "-y", "-v", "error", "-i",
             str(ROOT / "deploy" / "demo" / "voiceover-v142" / segment["file"]),
             "-af", f"atrim=start={lead:.3f}:end={max(lead + 0.1, source_seconds - tail):.3f},"
             "asetpts=PTS-STARTPTS", "-ar", "48000", "-ac", "2", str(voice_wav)])
        audio_parts.append(voice_wav)
        gap = scene["gap_after_seconds"]
        if gap > 1e-6:
            gap_wav = work / f"gap-{scene['id']}.wav"
            run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                 "anullsrc=channel_layout=stereo:sample_rate=48000", "-t", f"{gap:.3f}",
                 str(gap_wav)])
            audio_parts.append(gap_wav)
    video_list = work / "video.txt"
    video_list.write_text("\n".join(f"file '{path.as_posix()}'" for path in video_segments) + "\n")
    silent = work / "silent.mp4"
    run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i",
         str(video_list), "-c", "copy", str(silent)])
    audio_list = work / "audio.txt"
    audio_list.write_text("\n".join(f"file '{path.as_posix()}'" for path in audio_parts) + "\n")
    narration = work / "narration.wav"
    run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i",
         str(audio_list), "-c", "copy", str(narration)])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    run(["ffmpeg", "-y", "-v", "error", "-i", str(silent), "-i", str(narration),
         "-t", f"{report['total_seconds']:.3f}", "-c:v", "copy", "-c:a", "aac",
         "-b:a", "192k", "-movflags", "+faststart", str(out_path)])
    report["master"] = str(out_path.relative_to(ROOT))
    report["master_sha256"] = __import__("hashlib").sha256(out_path.read_bytes()).hexdigest()
    report_path.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"verdict": "PASS", "master": report["master"],
                      "sha256": report["master_sha256"], "scenes": len(report["scenes"]),
                      "captions": captions["count"]}, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeline", default=str(ROOT / "deploy" / "demo" / "v142-film-timeline.json"))
    parser.add_argument("--out", default=str(ROOT / "artifacts" / "resilient-core-trading-v1.4.2-demo.mp4"))
    parser.add_argument("--report", default=str(ROOT / "evidence" / "examples" / "v1.4.2" / "film" / "timeline-report.json"))
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()
    try:
        return build(Path(args.timeline), Path(args.out), Path(args.report), args.validate_only)
    except (ValueError, RuntimeError) as error:
        print(f"film build blocked: {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
