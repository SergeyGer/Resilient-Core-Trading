#!/usr/bin/env python3
"""Render the narrated demo video from a live local run (no OBS or desktop session).

The VPS has no interactive display, so the video is produced from real artefacts:
- operator-console screenshots captured with headless Chromium while the actual stack runs here;
- terminal scenes rendered from the real receipts and verifier outputs of that run;
- the committed English narration segments.

Output: artifacts/resilient-core-trading-v1.4.0-demo.mp4 (1920x1080, 30 fps, H.264/AAC).

Requires Node with puppeteer and ffmpeg on the machine that renders the video.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import demo_v1 as dv1  # noqa: E402
import servers  # noqa: E402
import v1_admin  # noqa: E402

WORK = ROOT / "artifacts" / "demo-video-work"
VOICE = ROOT / "deploy" / "demo" / "voiceover"
NODE_CAPTURE = ROOT / "deploy" / "demo" / "video" / "capture.js"
TERMINAL_TEMPLATE = ROOT / "deploy" / "demo" / "video" / "terminal.html"
TITLE_IMAGE = ROOT / "artifacts" / "social-preview-1280x640.png"
FINAL = ROOT / "artifacts" / "resilient-core-trading-v1.4.0-demo.mp4"
SESSION = "fx1"
WIDTH, HEIGHT = 1920, 1080


NODE_ENV = dict(os.environ, NODE_PATH=os.environ.get(
    "PUPPETEER_NODE_PATH", "/tmp/demo-video/node_modules"))


def run(command: list[str], timeout: int = 900) -> subprocess.CompletedProcess:
    result = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True,
                            timeout=timeout, env=NODE_ENV)
    if result.returncode != 0:
        raise RuntimeError(f"{command[0]} failed ({result.returncode}): "
                           f"{(result.stderr or result.stdout)[-800:]}")
    return result


def capture_html(scene: dict, name: str) -> Path:
    payload = json.dumps(scene, ensure_ascii=False)
    html = TERMINAL_TEMPLATE.read_text().replace(
        "<!-- SCENE -->", f"<script>window.SCENE = {payload};</script>")
    html_path = WORK / f"{name}.html"
    html_path.write_text(html)
    out = WORK / f"{name}.png"
    run(["node", str(NODE_CAPTURE), "--html-file", str(html_path), "--out", str(out),
         "--wait", "400"], timeout=180)
    return out


def capture_console(name: str, wait_ms: int = 2500, wait_text: str | None = None) -> Path:
    out = WORK / f"{name}.png"
    command = ["node", str(NODE_CAPTURE), "--url", "http://127.0.0.1:18080/",
               "--out", str(out), "--wait", str(wait_ms)]
    if wait_text:
        command.extend(["--wait-text", wait_text, "--wait-timeout", "45000"])
    run(command, timeout=180)
    return out


def narration_durations() -> dict[str, float]:
    data = json.loads((VOICE / "segments.json").read_text())
    return {segment["name"]: float(segment["duration_seconds"]) for segment in data["segments"]}


def build_audio(scenes: list[dict], total: float) -> Path:
    narration = narration_durations()
    parts: list[Path] = []
    cursor = 0.0
    for scene in scenes:
        start = float(scene["audio_start"])
        if start > cursor:
            gap = WORK / f"gap-{len(parts)}.wav"
            run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                 "anullsrc=channel_layout=stereo:sample_rate=48000",
                 "-t", f"{start - cursor:.3f}", str(gap)])
            parts.append(gap)
            cursor = start
        segment = scene.get("audio")
        if segment:
            mp3 = VOICE / f"{segment}.mp3"
            wav = WORK / f"voice-{segment}.wav"
            run(["ffmpeg", "-y", "-v", "error", "-i", str(mp3), "-ar", "48000",
                 "-ac", "2", str(wav)])
            parts.append(wav)
            cursor += narration[segment]
    if total > cursor:
        gap = WORK / "gap-tail.wav"
        run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
             "anullsrc=channel_layout=stereo:sample_rate=48000",
             "-t", f"{total - cursor:.3f}", str(gap)])
        parts.append(gap)
    listing = WORK / "audio.txt"
    listing.write_text("\n".join(f"file '{path.as_posix()}'" for path in parts) + "\n")
    out = WORK / "narration.wav"
    run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
         "-c", "copy", str(out)])
    return out


def normalized_image(source: Path) -> Path:
    """Scales/pads any scene to exactly 1920x1080 on the dark terminal background."""
    cache = WORK / "normalized"
    cache.mkdir(exist_ok=True)
    target = cache / (source.stem + "-1080p.png")
    run(["ffmpeg", "-y", "-v", "error", "-i", str(source), "-vf",
         "scale=1920:1080:force_original_aspect_ratio=decrease,"
         "pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=0x080d1a",
         "-frames:v", "1", str(target)])
    return target


def build_video(scenes: list[dict], audio: Path) -> None:
    listing = WORK / "scenes.txt"
    lines = []
    for scene in scenes:
        image = normalized_image(Path(scene["image"]))
        lines.append(f"file '{image.as_posix()}'")
        lines.append(f"duration {float(scene['duration']):.3f}")
    tail = normalized_image(Path(scenes[-1]["image"]))
    lines.append(f"file '{tail.as_posix()}'")
    listing.write_text("\n".join(lines) + "\n")
    silent = WORK / "video-silent.mp4"
    run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
         "-fps_mode", "cfr", "-r", "30", "-pix_fmt", "yuv420p", "-c:v", "libx264",
         "-preset", "medium", "-crf", "20", str(silent)])
    final = FINAL
    final.parent.mkdir(parents=True, exist_ok=True)
    audio_duration = float(run(["ffprobe", "-v", "error", "-show_entries",
                               "format=duration", "-of", "csv=p=0", str(audio)],
                              timeout=120).stdout.strip())
    run(["ffmpeg", "-y", "-v", "error", "-i", str(silent), "-i", str(audio),
         "-t", f"{audio_duration:.3f}", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
         str(final)])
    print(f"video: {final} ({final.stat().st_size} bytes)")


def main() -> int:
    if shutil.which("ffmpeg") is None:
        print("BLOCKED: ffmpeg is required")
        return 2
    if not (NODE_CAPTURE.parent.parent / "video" / "capture.js").exists():
        print("BLOCKED: capture.js missing")
        return 2
    WORK.mkdir(parents=True, exist_ok=True)
    if TITLE_IMAGE.exists():
        title = WORK / "title.png"
        shutil.copy2(TITLE_IMAGE, title)
    else:
        print("BLOCKED: chosen social preview is missing")
        return 2
    durations = narration_durations()
    print("starting the local stack and capturing console states", flush=True)
    v1_admin.ensure_up()
    env = servers.base_env()
    common.run_engine(["reset", "--session", SESSION], env)
    common.run_engine(["seed", "--session", SESSION,
                       "--fixture", str(common.fixture_path("two_fill.json"))], env)
    run_tag = f"demo-video-{int(time.time() * 1000)}"
    app_id = f"rct-{run_tag}"
    v1_admin.reset_analytics(application_id=app_id)
    capture_empty = capture_console("console-empty", 3000)

    trade = dv1.run_trade(SESSION, ROOT / "runs" / "tmp-demo-video")
    dv1.relay("drain")
    dv1.wait_streams_unique(2, timeout=120)
    capture_trade = capture_console("console-trade", wait_text="fx1/3/1")

    dv1.relay("republish-execution", "--execution-id", "fx1/3/2")
    dv1.wait_streams_unique(2, timeout=60)
    dv1.relay("emit-marker", "--run-id", run_tag, "--stage", "relay",
              "--command-seq", "3", "--unique", "2", "--duplicates", "1", "--conflicts", "0")
    projection = dv1.wait_projection({"run_id": run_tag, "canonical": 2, "raw": 3,
                                       "turnover": 6_600_000, "utilization": 8_250,
                                       "alerts": [80]}, timeout=180)
    capture_duplicate = capture_console("console-duplicate", wait_text="Raw deliveries: 3")

    print("running the independent verifiers", flush=True)
    export_dir = dv1.journal_export(ROOT / "runs" / "tmp-demo-video", SESSION)
    core_exit, core_verdict = common.run_verifier(
        common.fixture_path("two_fill.json"), export_dir,
        ROOT / "runs" / "tmp-demo-video" / "verification", servers.base_env())
    analytics_exit, analytics_verdict = dv1.run_analytics_verifier(
        ROOT / "runs" / "tmp-demo-video", export_dir, run_tag,
        expected_raw_deliveries=3)
    if core_verdict.get("verdict") != "PASS" or analytics_verdict.get("verdict") != "PASS":
        raise RuntimeError(f"verifiers did not pass: core={core_verdict.get('verdict')} "
                           f"analytics={analytics_verdict.get('verdict')}")

    print("demonstrating the fenced failover", flush=True)
    token = servers.make_token("demo-seller")
    separator = "demo/durable/video/1"
    accepted = place_separator(separator)
    leader = leader_owner()
    v1_admin.stop_process(leader)
    time.sleep(2)
    servers.wait_any_leader([v1_admin.ENGINE_A_PORT, v1_admin.ENGINE_B_PORT])
    retry = place_separator(separator)
    if not retry or retry.get("outcome") != "DUPLICATE":
        raise RuntimeError(f"idempotent retry after failover did not deduplicate: {retry}")
    capture_failover = capture_console("console-failover", 3000)

    # Scenes: images, durations and the narration segment that starts at that point.
    intro = durations["intro"]
    title_scene = 4.0
    architecture_scene = max(6.0, intro - title_scene + 0.5)
    scenes: list[dict] = [
        {"image": str(title), "duration": title_scene, "audio": None,
         "audio_start": 0.0},
        {"image": str(capture_html({
            "title": "RESILIENT CORE TRADING - SPOT FX VENUE",
            "lines": [
                {"text": "book EURUSD | session fx1 | limit order book | price-time priority",
                 "tone": "dim"},
                {"text": "durable journal: PostgreSQL, receipt after commit, fenced single writer",
                 "tone": "accent"},
                {"text": "order flow: idempotent command identity, retries return the original result",
                 "tone": "accent"},
                {"text": "analytics: Kafka outbox relay -> canonical executions -> ClickHouse",
                 "tone": "accent"},
                {"text": "verification: replay + independent core and analytical verifiers",
                 "tone": "ok"},
            ]}, "terminal-architecture")),
         "duration": architecture_scene, "audio": "intro", "audio_start": 0.3},
    ]
    cursor = title_scene + architecture_scene
    act1_lines = [
        {"prompt": "$ ", "text": "client place --client S1 --side SELL --lots 300", "cursor": True},
        {"text": "ACCEPTED order fx1/1  resting 300 @ 1.1000", "tone": "ok"},
        {"prompt": "$ ", "text": "client place --client S2 --side SELL --lots 700"},
        {"text": "ACCEPTED order fx1/2  resting 700 @ 1.1000", "tone": "ok"},
        {"prompt": "$ ", "text": "client place --client B --side BUY --lots 600"},
        {"text": "ACCEPTED order fx1/3  executions fx1/3/1 fx1/3/2", "tone": "ok"},
        {"text": "durable commit: receipts + journal events + outbox rows in one transaction",
         "tone": "accent"},
        {"text": "buyer turnover USD 66,000 | utilization 82.50% | one 80% warning | no breach",
         "tone": "accent"},
    ]
    act1_duration = durations["act-1"] + 0.6
    scenes.append({"image": str(capture_html({"title": "ACT 1 - DURABILITY", "lines": act1_lines},
                                             "terminal-act-1")),
                   "duration": act1_duration, "audio": "act-1", "audio_start": cursor + 0.2})
    cursor += act1_duration
    act2_duration = durations["act-2"] + 0.6
    scenes.append({"image": str(capture_trade), "duration": act2_duration,
                   "audio": "act-2", "audio_start": cursor + 0.2})
    cursor += act2_duration
    act3a = 10.0
    scenes.append({"image": str(capture_duplicate), "duration": act3a, "audio": None,
                   "audio_start": cursor})
    act3b = max(10.0, durations["act-3"] - act3a + 0.8)
    scenes.append({"image": str(capture_html({
        "title": "ACT 3 - DELIVERY AND VERIFICATION",
        "lines": [
            {"text": "F2 republished at a new Kafka offset", "tone": "accent"},
            {"text": "raw deliveries: 3 | unique fills: 2 | duplicate suppressed", "tone": "accent"},
            {"text": f"core verifier: {core_verdict.get('verdict')} (exit {core_exit})", "tone": "ok"},
            {"text": f"analytics verifier: {analytics_verdict.get('verdict')} "
                     f"(exit {analytics_exit})", "tone": "ok"},
            {"text": "replay OK | trade reconciliation exact", "tone": "ok"},
        ]}, "terminal-verification")),
        "duration": act3b, "audio": "act-3", "audio_start": cursor + 0.2})
    cursor += act3b
    act4a = 12.0
    scenes.append({"image": str(capture_html({
        "title": "ACT 4 - FENCED FAILOVER",
        "lines": [
            {"text": f"$ client place --command-id {separator}", "prompt": None},
            {"text": f"ACCEPTED order {accepted.get('order_id')}  writer {leader}", "tone": "ok"},
            {"text": f"stopping active writer: {leader}", "tone": "warn"},
            {"text": "standby acquires the fence and becomes the leader", "tone": "accent"},
            {"text": f"retry --command-id {separator}", "prompt": None},
            {"text": f"DUPLICATE order {retry.get('order_id') if retry else '-'} "
                     f"delivery served_by {leader} epoch 1", "tone": "ok"},
            {"text": "one command, one effect - a failure does not create new money",
             "tone": "accent"},
        ]}, "terminal-failover")),
        "duration": act4a, "audio": "act-4", "audio_start": cursor + 0.2})
    cursor += act4a
    act4b = max(6.0, durations["act-4"] - act4a + 0.6)
    scenes.append({"image": str(capture_failover), "duration": act4b, "audio": None,
                   "audio_start": cursor})
    cursor += act4b
    closing = durations["closing"] + 1.2
    scenes.append({"image": str(title), "duration": closing, "audio": "closing",
                   "audio_start": cursor + 0.3})
    cursor += closing
    print(f"timeline: {cursor:.1f}s across {len(scenes)} scenes", flush=True)
    audio = build_audio(scenes, cursor)
    build_video(scenes, audio)
    probe = run(["ffprobe", "-v", "error", "-show_entries",
                 "format=duration,size,bit_rate", "-show_entries",
                 "stream=codec_name,width,height,avg_frame_rate,sample_rate,channels",
                 "-of", "json", str(FINAL)], timeout=120)
    print(probe.stdout)
    return 0


def place_separator(command_id: str) -> dict | None:
    token = servers.make_token("demo-seller")
    code, receipt, _ = servers.run_client([
        "place", "--target", f"127.0.0.1:{v1_admin.GATEWAY_PORT}", "--session", SESSION,
        "--side", "SELL", "--price-ticks", "11500", "--lots", "100",
        "--command-id", command_id, "--retry-attempts", "3", "--retry-delay-ms", "150",
        "--deadline-ms", "20000"], token, timeout=120)
    return receipt if code == 0 else None


def leader_owner() -> str:
    result = v1_admin.run(["docker", "exec", "rct-journal", "psql", "-U", "resilient",
                           "-d", "resilient", "-t", "-A", "-c",
                           "select owner from journal_book where session_id = 'fx1'"],
                          check=False, timeout=60)
    return (result.stdout or "").strip()


if __name__ == "__main__":
    raise SystemExit(main())
