#!/usr/bin/env python3
"""Interactive operator-console walkthrough for the OBS demo recording.

The script prepares a fresh v1 analytical namespace, drives the acceptance trade, the duplicated
delivery at a new offset, the independent verifiers and a live fenced-failover idempotent retry, and
pauses at each act so the presenter can narrate. It prints the screen the owner should show; it never
records anything itself (OBS does that).

Usage:
    python3 scripts/demo_recording.py --tag v1.4.0 [--non-interactive] [--open-console]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import demo_v1 as dv1  # noqa: E402
import host_cleanup  # noqa: E402
import servers  # noqa: E402
import v1_admin  # noqa: E402

SESSION = "fx1"
CONSOLE_URL = "http://127.0.0.1:18080/"
VOICEOVER_DIR = ROOT / "deploy" / "demo" / "voiceover"


def load_voiceover() -> dict:
    path = VOICEOVER_DIR / "segments.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    return {segment["name"]: segment for segment in data.get("segments", [])}


def play_voiceover(segment: dict | None, enabled: bool) -> None:
    """Plays one narration segment through the default output (captured by OBS desktop audio)."""
    if not enabled or segment is None:
        if segment is None and enabled:
            print("[voiceover] segment missing; read the narration text manually", flush=True)
        return
    path = VOICEOVER_DIR / segment["file"]
    if not path.exists():
        print(f"[voiceover] missing {path}", flush=True)
        return
    duration = float(segment.get("duration_seconds", 0)) + 0.4
    print(f"[voiceover] playing {path.name} ({duration:.1f}s) - do not mute Desktop Audio",
          flush=True)
    if sys.platform.startswith("win"):
        uri = path.resolve().as_posix()
        if not uri.startswith("/"):
            uri = "/" + uri
        script = ("Add-Type -AssemblyName presentationCore; "
                  "$player = New-Object System.Windows.Media.MediaPlayer; "
                  f"$player.Open([Uri]::new('file:///{uri.lstrip('/')}')); "
                  "$player.Play(); "
                  f"Start-Sleep -Milliseconds {int(duration * 1000)}; "
                  "$player.Close()")
        try:
            subprocess.run(["powershell", "-NoProfile", "-WindowStyle", "Hidden",
                            "-Command", script], capture_output=True, text=True,
                           timeout=duration + 60)
        except (OSError, subprocess.SubprocessError) as error:
            print(f"[voiceover] playback failed: {error}; read the narration text manually",
                  flush=True)
    else:
        print("[voiceover] audio playback is only automated on Windows; play the segment "
              "manually if needed", flush=True)


def pause(prompt: str, interactive: bool) -> None:
    if not interactive:
        print(f"[auto] {prompt}")
        return
    try:
        input(f"\n>>> {prompt} (Enter to continue) ")
    except EOFError:
        pass


def clean_stale_hosts() -> None:
    """Terminates leftover project Java processes and frees journal backends before recording."""
    processes = host_cleanup.java_processes()
    if processes:
        print(f"cleaning {len(processes)} stale project Java processes:", flush=True)
        for pid, command in processes:
            okay, _ = host_cleanup.kill(pid)
            print(f"  {'killed' if okay else 'failed'} {pid}: {command[:110]}", flush=True)
    freed = host_cleanup.terminate_journal_backends()
    print(f"journal after cleanup: {host_cleanup.journal_connections()} "
          f"(freed backends: {freed})", flush=True)


def leader_owner() -> str:
    result = v1_admin.run(["docker", "exec", "rct-journal", "psql", "-U", "resilient",
                           "-d", "resilient", "-t", "-A", "-c",
                           "select owner from journal_book where session_id = 'fx1'"],
                          check=False, timeout=60)
    return (result.stdout or "").strip()


def place_separator(command_id: str) -> dict | None:
    token = servers.make_token("demo-seller")
    code, receipt, _ = servers.run_client([
        "place", "--target", f"127.0.0.1:{v1_admin.GATEWAY_PORT}", "--session", SESSION,
        "--side", "SELL", "--price-ticks", "11500", "--lots", "100",
        "--command-id", command_id, "--retry-attempts", "3", "--retry-delay-ms", "150",
        "--deadline-ms", "20000"], token, timeout=120)
    return receipt if code == 0 else None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", default="v1.4.0", help="release tag used for the asset file name")
    parser.add_argument("--non-interactive", action="store_true")
    parser.add_argument("--open-console", action="store_true")
    parser.add_argument("--skip-trade", action="store_true")
    parser.add_argument("--clean-hosts", action="store_true",
                        help="terminate old project Java processes first (only when needed)")
    parser.add_argument("--no-voiceover", action="store_true",
                        help="do not play the generated English narration through the speakers")
    args = parser.parse_args()
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass
    print("=== demo recording driver ===", flush=True)
    if args.clean_hosts:
        clean_stale_hosts()
    interactive = not args.non_interactive
    voiceover = load_voiceover()
    narration_enabled = not args.no_voiceover
    try:
        common.ensure_built(require_recovery=True)
        v1_admin.ensure_up()
        run_dir = common.RUNS / common.new_run_id("demo-recording")
        run_dir.mkdir(parents=True, exist_ok=True)
        fixture = common.fixture_path("two_fill.json")
        env = servers.base_env()
        common.run_engine(["reset", "--session", SESSION], env)
        common.run_engine(["seed", "--session", SESSION, "--fixture", str(fixture)], env)
        v1_admin.reset_analytics(application_id="rct-demo-" + str(int(time.time())))
    except SystemExit as exit_error:  # e.g. missing build artifacts from v1_admin.ensure_built
        print(f"BLOCKED: {exit_error}", flush=True)
        return 2
    except Exception as error:  # noqa: BLE001 - a broken stack is a blocked recording
        print(f"BLOCKED: {error}", flush=True)
        return 2
    print("=" * 78)
    print("DEMO RECORDING WALKTHROUGH")
    print(f"tag: {args.tag} | console: {CONSOLE_URL}")
    print("Start OBS before the first act (F9). Keep this terminal and the browser visible.")
    print("=" * 78)

    print("\n[ACT 1] durability and the acceptance trade")
    play_voiceover(voiceover.get("intro"), narration_enabled)
    pause("Show the terminal and let the intro finish", interactive)
    play_voiceover(voiceover.get("act-1"), narration_enabled)
    trade = None
    if not args.skip_trade:
        try:
            trade = dv1.run_trade(SESSION, run_dir)
        except RuntimeError as error:
            print(f"BLOCKED: trade failed: {error}")
            return 2
        buy = trade["buy_receipt"]
        print(f"buy order {buy.get('order_id')} fills {buy.get('execution_ids')} "
              f"turnover USD {(buy.get('executed_lots') or 0) * 110}", flush=True)
        print("durable commit: receipts, journal events and outbox rows are one transaction")
    else:
        print("trade skipped (diagnostic mode): acts that need fills are not run")
        print("=== demo recording diagnostic finished ===", flush=True)
        return 0

    print("\n[ACT 2] operator console")
    pause("Switch to the browser tab with the operator console", interactive)
    if args.open_console and sys.platform.startswith("win"):
        try:
            os.startfile(CONSOLE_URL)  # type: ignore[attr-defined]
        except OSError:
            pass
    print(f"console: {CONSOLE_URL}")
    print("show: session/book/leader, two fills with seller and execution id, resting 400 S2,")
    print("      buyer turnover 66,000, limit 80,000, utilization 82.5%, one 80% alert, zero 100%")
    play_voiceover(voiceover.get("act-2"), narration_enabled)
    pause("Show the console, then continue", interactive)

    print("\n[ACT 3] repeated delivery at a new Kafka offset and independent verification")
    pause("Switch back to the terminal", interactive)
    try:
        dv1.relay("drain")
        dv1.wait_streams_unique(2, timeout=120)
        republish = dv1.relay("republish-execution", "--execution-id", "fx1/3/2")
        dv1.wait_streams_unique(2, timeout=60)
        dv1.relay("emit-marker", "--run-id", run_dir.name, "--stage", "relay",
                  "--command-seq", "3", "--unique", "2", "--duplicates", "1", "--conflicts", "0")
    except Exception as error:  # noqa: BLE001
        message = str(error)
        if "too many clients" in message:
            print("BLOCKED: PostgreSQL connection limit reached. Run:")
            print("  python scripts/v1_admin.py down && python scripts/v1_admin.py up")
            print("  python scripts/record_preflight.py   # expect max_connections >= 200")
        else:
            print(f"BLOCKED: repeated delivery failed: {message}")
        return 2
    projection = dv1.wait_projection({"run_id": run_dir.name, "canonical": 2, "raw": 3,
                                       "turnover": 6_600_000, "utilization": 8_250,
                                       "alerts": [80]}, timeout=180)
    print(f"repeated delivery published at a new offset: {json.dumps(republish)[:160]}")
    print(f"cut projection: {json.dumps(projection)}")
    export_dir = dv1.journal_export(run_dir, SESSION)
    core_exit, core_verdict = common.run_verifier(fixture, export_dir, run_dir / "verification",
                                                  servers.base_env())
    analytics_exit, analytics_verdict = dv1.run_analytics_verifier(
        run_dir, export_dir, run_dir.name, expected_raw_deliveries=3)
    print(f"core verifier: {core_verdict.get('verdict')} (exit {core_exit})")
    print(f"analytics verifier: {analytics_verdict.get('verdict')} (exit {analytics_exit})")
    print("show: three raw deliveries, two unique fills, exact reconciliation, replay OK")
    play_voiceover(voiceover.get("act-3"), narration_enabled)
    pause("Show the verification output, then continue", interactive)

    print("\n[ACT 4] live fenced failover with an idempotent retry")
    pause("Show the terminal and mention the active writer node", interactive)
    receipt = place_separator("demo/durable/1")
    print(f"accepted before the fault: order {receipt.get('order_id')} "
          f"outcome {receipt.get('outcome')}")
    owner = leader_owner()
    print(f"active writer: {owner}; stopping it now")
    try:
        v1_admin.stop_process(owner)
    except Exception as error:  # noqa: BLE001
        print(f"BLOCKED: could not stop {owner}: {error}")
        return 2
    time.sleep(2)
    servers.wait_any_leader([v1_admin.ENGINE_A_PORT, v1_admin.ENGINE_B_PORT])
    time.sleep(1)
    retry = place_separator("demo/durable/1")
    print(f"retry after promotion: outcome {retry.get('outcome') if retry else 'missing'} "
          f"order {retry.get('order_id') if retry else '-'}")
    print("show: one durable effect, same order id, duplicate delivery metadata with original node")
    play_voiceover(voiceover.get("act-4"), narration_enabled)
    pause("Show the retry result, then continue", interactive)

    print("\n[ACT 5] closing")
    play_voiceover(voiceover.get("closing"), narration_enabled)
    print(f"Stop OBS (F9), save the recording as artifacts/")
    print(f"  resilient-core-trading-{args.tag}-demo.mp4")
    print("Then choose the social preview option and finalize it with:")
    print("  python3 scripts/social_preview.py --finalize a|b|c")
    print(f"recording evidence: {run_dir}")
    return 0


if __name__ == "__main__":
    try:
        exit_code = main()
    except BaseException:  # noqa: BLE001 - never exit silently on the recording host
        import traceback
        traceback.print_exc()
        exit_code = 1
    raise SystemExit(exit_code)
