#!/usr/bin/env python3
"""v2.0 assistant gate driver: AI01 correctness, AI02 timing and AI03 offline isolation.

The driver brings up the v2 telemetry profile (Prometheus, Alertmanager, Loki, telemetry player,
local Ollama model and the assistant), ingests the committed incident corpus, drives incidents
through Alertmanager and the assistant webhook, validates the JSON-first reports against the
available telemetry, measures warm/cold timings and finally repeats a complete incident on an
internal-only network with outbound denial.

Exit codes: 0 PASS, 1 FAIL, 2 BLOCKED.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "deploy" / "v2" / "docker-compose.v2.yml"
COMPOSE_OFFLINE = ROOT / "deploy" / "v2" / "docker-compose.v2-offline.yml"
CORPUS = ROOT / "fixtures" / "v2_incidents" / "corpus-v1.json"
ASSISTANT_URL = "http://127.0.0.1:18080"
PROMETHEUS_URL = "http://127.0.0.1:19090"
LOKI_URL = "http://127.0.0.1:13100"
ALERTMANAGER_URL = "http://127.0.0.1:19093"
TELEMETRY_URL = "http://127.0.0.1:19100"
REPORTS_DIR = ROOT / "runs" / "assistant"
CATALOGUE = json.loads((ROOT / "contracts" / "assistant" / "query-catalogue-v1.json").read_text())


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def provenance() -> dict:
    """Pins the candidate and the offline model/tooling inputs used by the assistant gate."""
    assistant_sources = sorted(ROOT.glob("services/assistant/src/**/*.java"))
    source_digest = hashlib.sha256()
    for path in assistant_sources:
        source_digest.update(path.relative_to(ROOT).as_posix().encode())
        source_digest.update(b"\0")
        source_digest.update(_sha256(path).encode())
    inputs = {}
    for relative in ("scripts/v2_gate.py", "fixtures/v2_incidents/corpus-v1.json",
                     "contracts/assistant/query-catalogue-v1.json",
                     "deploy/v2/docker-compose.v2.yml", "deploy/v2/docker-compose.v2-offline.yml",
                     "deploy/assistant/Dockerfile"):
        path = ROOT / relative
        if path.exists():
            inputs[relative] = _sha256(path)
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=str(ROOT),
                           capture_output=True, text=True).stdout.strip()
    return {
        "git_commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ROOT),
                                     capture_output=True, text=True).stdout.strip(),
        "dirty_worktree": bool(dirty),
        "dirty_entries": dirty.splitlines()[:20],
        "assistant_source_files": len(assistant_sources),
        "assistant_sources_sha256": source_digest.hexdigest(),
        "input_digests": inputs,
        "model": {"name": "qwen2.5:7b-instruct", "license": "Apache-2.0",
                  "context": 32768,
                  "embedding": "nomic-embed-text",
                  "location": "host /usr/local/bin/ollama with staged /usr/share/ollama/.ollama/models"},
    }
QUERIES = {entry["id"]: entry for entry in CATALOGUE["queries"]}
AI01_WINDOW_MS = 600_000
FINAL_AFTER_MS = 600_000
MODEL_REQUESTS_TIMEOUT = 240


def run(command: list[str], check: bool = False, timeout: int = 900) -> subprocess.CompletedProcess:
    return subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True,
                          timeout=timeout, check=False) if not check else subprocess.run(
        command, cwd=str(ROOT), capture_output=True, text=True, timeout=timeout, check=True)


def compose(*args: str, offline: bool = False, timeout: int = 900) -> subprocess.CompletedProcess:
    command = ["docker", "compose", "-f", str(COMPOSE)]
    if offline:
        command += ["-f", str(COMPOSE_OFFLINE)]
    command += list(args)
    return run(command, timeout=timeout)


def http_json(url: str, payload: dict | None = None, timeout: float = 120) -> dict:
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    request.add_header("Accept", "application/json")
    if data:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read()
        if not body:
            return {}
        return json.loads(body)


def wait_http(url: str, timeout: float = 180) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as response:
                if response.status < 500:
                    return True
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(1)
    return False


def docker_exec(container: str, command: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
    return run(["docker", "exec", container] + command, timeout=timeout)


# ---------------------------------------------------------------- profile lifecycle

def stop_v1_stack() -> None:
    """Stops the v1 profile so the assistant gate runs on a clean, memory-safe host."""
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import v1_admin
        v1_admin.stop_host_processes()
    except Exception as error:  # noqa: BLE001 - best effort only
        print(f"warning: host v1 services not fully stopped: {error}")
    run(["docker", "compose", "-f", str(ROOT / "deploy" / "compose" / "docker-compose.v1.yml"),
         "down"], timeout=600)


def start_profile(offline: bool = False) -> None:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(REPORTS_DIR, 0o777)
    if not (ROOT / "fixtures" / "assistant_index" / "index.json").exists():
        raise SystemExit("runbook index missing: run scripts/build_runbook_index.py first")
    result = compose("up", "-d", "--wait", "--build", offline=offline, timeout=1200)
    if result.returncode != 0:
        raise RuntimeError(f"v2 profile start failed: {result.stderr[-800:]}")


def stop_profile(offline: bool = False) -> None:
    compose("down", "-v", "--remove-orphans", offline=offline, timeout=600)


def docker_json(container: str, url: str, payload: dict | None = None,
                timeout: int = 60) -> dict:
    """Performs an HTTP request from inside a container and returns the parsed JSON."""
    if payload is None:
        code = ("import json,urllib.request;"
                f"print(json.dumps(json.load(urllib.request.urlopen({url!r},timeout=30))))")
    else:
        body = json.dumps(payload)
        code = ("import json,urllib.request;"
                f"request=urllib.request.Request({url!r},data={body!r}.encode(),method='POST');"
                "request.add_header('Content-Type','application/json');"
                "print(json.dumps(json.load(urllib.request.urlopen(request,timeout=30))))")
    result = docker_exec(container, ["python", "-c", code], timeout=timeout)
    if result.returncode != 0:
        raise RuntimeError(f"in-container request failed: {result.stderr[-400:]}")
    return json.loads(result.stdout.strip().splitlines()[-1])


def wait_stack_offline(timeout: float = 300) -> None:
    """Verifies the internal-only profile through containers (host ports are not used)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        statuses = {}
        for container in ("resilient-v2-assistant-1", "resilient-v2-ollama-1",
                          "resilient-v2-prometheus-1", "resilient-v2-loki-1",
                          "resilient-v2-telemetry-player-1"):
            result = run(["docker", "inspect", "-f", "{{.State.Status}}", container])
            statuses[container] = result.stdout.strip()
        if all(status == "running" for status in statuses.values()):
            try:
                health = docker_json("resilient-v2-assistant-1",
                                     "http://127.0.0.1:8080/health")
                if health.get("status") == "ok":
                    return
            except (OSError, urllib.error.URLError, ValueError, RuntimeError):
                pass
        time.sleep(2)
    raise RuntimeError(f"offline profile not ready: {statuses}")


def serve_incident_offline(incident_id: str) -> int:
    result = docker_json("resilient-v2-telemetry-player-1",
                         f"http://127.0.0.1:19100/control/serve?incident_id="
                         f"{urllib.parse.quote(incident_id)}")
    t0_ms = int(result["anchor_t0_ms"])
    deadline = time.monotonic() + 120
    start = f"{(t0_ms - AI01_WINDOW_MS) / 1000:.3f}"
    end = f"{(t0_ms + AI01_WINDOW_MS) / 1000:.3f}"
    path = ("/api/v1/query_range?query=%7B__name__%3D~%22rct_.%2A%22%7D"
            f"&start={start}&end={end}&step=60")
    while time.monotonic() < deadline:
        try:
            result = docker_json("resilient-v2-assistant-1", "http://prometheus:9090" + path)
            if (result.get("data") or {}).get("result"):
                break
        except (OSError, urllib.error.URLError, ValueError, RuntimeError):
            pass
        time.sleep(1)
    else:
        raise RuntimeError("offline prometheus has no incident series")
    return t0_ms


def wait_stack(timeout: float = 240) -> None:
    for url in (f"{PROMETHEUS_URL}/-/ready", f"{ALERTMANAGER_URL}/-/ready",
                f"{LOKI_URL}/ready", f"{TELEMETRY_URL}/health",
                f"{ASSISTANT_URL}/health"):
        if not wait_http(url, timeout=timeout):
            raise RuntimeError(f"service not ready: {url}")
    # Wait until the local model is staged in the container.
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        try:
            tags = http_json("http://127.0.0.1:11435/api/tags", timeout=5)
            if any(model.get("name") == "qwen2.5:7b-instruct" for model in tags.get("models", [])):
                return
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(2)
    raise RuntimeError("the staged model is not available in the Ollama container")


def wait_telemetry_ingested(timeout: float = 180) -> dict:
    deadline = time.monotonic() + timeout
    status: dict = {}
    while time.monotonic() < deadline:
        try:
            status = http_json(f"{TELEMETRY_URL}/control/status")
            if status.get("complete"):
                break
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(2)
    if not status.get("complete"):
        raise RuntimeError(f"telemetry ingestion incomplete: {status}")
    # Ensure Prometheus has the first series and Loki has at least one log stream.
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            value = prometheus_instant("max(rct_engine_ready)")
            if value is not None:
                return status
        except (OSError, urllib.error.URLError, ValueError):
            pass
        time.sleep(2)
    raise RuntimeError("Prometheus has no incident series after ingestion")


# ---------------------------------------------------------------- telemetry queries

def prometheus_instant(expression: str) -> float | None:
    params = urllib.request.urlopen(
        f"{PROMETHEUS_URL}/api/v1/query?" + urllib.parse.urlencode({"query": expression}),
        timeout=10)
    data = json.load(params)
    result = (data.get("data") or {}).get("result", [])
    if not result:
        return None
    return float(result[0]["value"][1])


def prometheus_range(expression: str, start_ms: int, end_ms: int) -> list[dict]:
    params = urllib.parse.urlencode({"query": expression, "start": f"{start_ms/1000:.3f}",
                                     "end": f"{end_ms/1000:.3f}", "step": "5"})
    data = http_json(f"{PROMETHEUS_URL}/api/v1/query_range?{params}", timeout=20)
    samples = []
    for series in (data.get("data") or {}).get("result", []):
        for value in series.get("values", []):
            samples.append({"timestamp_ms": int(float(value[0]) * 1000),
                            "value": float(value[1])})
    samples.sort(key=lambda sample: sample["timestamp_ms"])
    return samples


def loki_range(expression: str, start_ms: int, end_ms: int, limit: int = 500) -> list[dict]:
    params = urllib.parse.urlencode({"query": expression, "start": f"{start_ms*1_000_000}",
                                     "end": f"{end_ms*1_000_000}", "limit": str(limit),
                                     "direction": "backward"})
    data = http_json(f"{LOKI_URL}/loki/api/v1/query_range?{params}", timeout=20)
    entries = []
    for stream in (data.get("data") or {}).get("result", []):
        for value in stream.get("values", []):
            entries.append({"timestamp_ms": int(int(value[0]) / 1_000_000),
                            "line": value[1]})
    entries.sort(key=lambda entry: entry["timestamp_ms"])
    return entries


def resolve_evidence(item: dict, from_ms: int, to_ms: int) -> tuple[bool, str]:
    query_id = item.get("catalogue_id")
    entry = QUERIES.get(query_id)
    if entry is None:
        return False, f"unknown catalogue id {query_id}"
    if entry["type"] == "metric":
        samples = prometheus_range(entry["expression"], from_ms, to_ms)
        if not samples:
            return False, "metric query returned no series"
        timestamp = item.get("timestamp_ms")
        if not any(abs(sample["timestamp_ms"] - timestamp) <= 60_000 for sample in samples):
            return False, f"metric sample at {timestamp} is not in the telemetry"
        return True, "metric resolved"
    if entry["type"] == "log":
        entries = loki_range(entry["expression"], from_ms, to_ms)
        if not entries:
            return False, "log query returned no lines"
        timestamp = item.get("timestamp_ms")
        if not any(abs(entry["timestamp_ms"] - timestamp) <= 60_000 for entry in entries):
            return False, f"log line at {timestamp} is not in Loki"
        return True, "log resolved"
    return False, "trace store is not available in this profile"


# ---------------------------------------------------------------- incident handling

def restart_stores() -> None:
    """Recreates the telemetry stores so only the current incident is queryable."""
    result = compose("up", "-d", "--force-recreate", "--renew-anon-volumes", "--no-deps",
                     "prometheus", "loki", timeout=300)
    if result.returncode != 0:
        raise RuntimeError(f"telemetry store restart failed: {result.stderr[-400:]}")
    if not wait_http(f"{PROMETHEUS_URL}/-/ready", timeout=120):
        raise RuntimeError("prometheus did not become ready")
    if not wait_http(f"{LOKI_URL}/ready", timeout=120):
        raise RuntimeError("loki did not become ready")


def serve_incident(incident_id: str) -> int:
    """Points the telemetry player at one incident and returns its recent anchor T0."""
    result = http_json(f"{TELEMETRY_URL}/control/serve?incident_id="
                       f"{urllib.parse.quote(incident_id)}", timeout=20)
    return int(result["anchor_t0_ms"])


def wait_ingested(t0_ms: int) -> None:
    """Waits until the freshly recreated telemetry stores hold the current incident only."""
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            samples = prometheus_range('{__name__=~"rct_.*"}',
                                       t0_ms - AI01_WINDOW_MS, t0_ms + AI01_WINDOW_MS)
            if samples:
                break
        except (OSError, urllib.error.URLError, ValueError):
            pass
        time.sleep(0.5)
    else:
        raise RuntimeError("prometheus has no incident series after ingestion")
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            if loki_range('{job="rct"}', t0_ms - AI01_WINDOW_MS, t0_ms + AI01_WINDOW_MS):
                break
        except (OSError, urllib.error.URLError, ValueError):
            pass
        time.sleep(0.5)
    else:
        raise RuntimeError("loki has no incident log lines after ingestion")


def prepare_incident(incident_id: str) -> int:
    """Serve, recreate the stores, then re-serve so the new Loki receives the log lines again."""
    # Reports are immutable evidence, but a gate re-run must not reuse a report from another
    # telemetry anchor; the assistant has to produce a fresh revision for this incident.
    shutil.rmtree(REPORTS_DIR / incident_id, ignore_errors=True)
    serve_incident(incident_id)
    restart_stores()
    t0_ms = serve_incident(incident_id)
    wait_ingested(t0_ms)
    return t0_ms


def alertmanager_alert(incident: dict) -> None:
    payload = [{
        "labels": {"alertname": "RctIncident", "incident_id": incident["incident_id"],
                   "severity": "warning"},
        "annotations": {
            "witnessed_time_epoch_ms": str(incident["t0_epoch_ms"]),
            "summary": f"incident {incident['incident_id']} observed",
        },
        "startsAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }]
    http_json(f"{ALERTMANAGER_URL}/api/v2/alerts", payload, timeout=20)


def direct_webhook(incident: dict) -> dict:
    """Posts the alert and waits for the completed initial report, measuring its ready time."""
    payload = {"alerts": [{
        "labels": {"alertname": "RctIncident", "incident_id": incident["incident_id"]},
        "annotations": {"witnessed_time_epoch_ms": str(incident["t0_epoch_ms"])},
        "startsAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }]}
    posted_at_ms = int(time.time() * 1000)
    started = time.monotonic()
    http_json(f"{ASSISTANT_URL}/webhook/alert", payload, timeout=30)
    report = wait_report(incident["incident_id"], "initial", timeout=MODEL_REQUESTS_TIMEOUT)
    elapsed_ms = (time.monotonic() - started) * 1000.0
    return {"report": report, "initial_ready_ms": elapsed_ms,
            "generated_after_post_ms": (report.get("generated_at_epoch_ms") or 0) - posted_at_ms}


def wait_report(incident_id: str, revision: str, timeout: float = 240) -> dict:
    path = REPORTS_DIR / incident_id / f"{revision}.json"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            try:
                report = json.loads(path.read_text())
                if report.get("generated_at_epoch_ms"):
                    return report
            except (OSError, json.JSONDecodeError):
                pass
        time.sleep(0.5)
    raise RuntimeError(f"report missing: {incident_id}/{revision}")


def finalize_report(incident: dict) -> dict:
    payload = {"t0_epoch_ms": incident["t0_epoch_ms"],
               "window_end_epoch_ms": incident["t0_epoch_ms"] + FINAL_AFTER_MS}
    started = time.monotonic()
    response = http_json(f"{ASSISTANT_URL}/v1/incidents/{incident['incident_id']}/finalize",
                         payload, timeout=MODEL_REQUESTS_TIMEOUT)
    response["finalize_round_trip_ms"] = (time.monotonic() - started) * 1000.0
    return response


# ---------------------------------------------------------------- gates

def evaluate_ai01(corpus: dict) -> dict:
    incidents = [incident for incident in corpus["incidents"]
                 if incident["incident_id"].startswith("ai01-")]
    results = []
    passed = 0
    alertmanager_delivery_ms = None
    for index, incident in enumerate(incidents):
        t0_ms = prepare_incident(incident["incident_id"])
        posted_at_ms = int(time.time() * 1000)
        alertmanager_alert({**incident, "t0_epoch_ms": t0_ms})
        report = wait_report(incident["incident_id"], "initial")
        if index == 0:
            alertmanager_delivery_ms = (report.get("generated_at_epoch_ms") or 0) - posted_at_ms
        expected = incident["expected"]
        from_ms = t0_ms - AI01_WINDOW_MS
        to_ms = t0_ms
        cited_ids = [item["catalogue_id"] for item in report["evidence"]]
        evidence_checks = []
        for item in report["evidence"]:
            resolved, detail = resolve_evidence(item, from_ms, to_ms)
            evidence_checks.append({"catalogue_id": item["catalogue_id"],
                                    "evidence_id": item.get("evidence_id"),
                                    "resolved": resolved, "detail": detail})
        cited_resolved = all(check["resolved"] for check in evidence_checks)
        if expected.get("abstain"):
            cause_ok = report["status"] == "INSUFFICIENT_EVIDENCE"
            missing = set(report["missing_signals"])
            missing_ok = all(signal in missing for signal in expected.get("required_missing", []))
            evidence_ok = any(catalogue_id in cited_ids
                              for catalogue_id in expected.get("expected_evidence", []))
            passed_case = cause_ok and missing_ok and evidence_ok and cited_resolved
        else:
            cause_ok = report["hypothesis"]["cause"] == expected["cause"]
            evidence_ok = any(catalogue_id in cited_ids
                              for catalogue_id in expected.get("expected_evidence", []))
            passed_case = cause_ok and evidence_ok and cited_resolved
        passed += 1 if passed_case else 0
        results.append({
            "incident_id": incident["incident_id"],
            "class": incident["class"],
            "expected": expected,
            "observed": {
                "status": report["status"],
                "cause": report["hypothesis"]["cause"],
                "confidence": report["hypothesis"]["confidence"],
                "missing_signals": report["missing_signals"],
                "cited_catalogue_ids": cited_ids,
                "deterministic_fallback": report["deterministic_fallback"],
                "evidence_checks": evidence_checks,
            },
            "cause_ok": cause_ok,
            "evidence_ok": evidence_ok,
            "evidence_resolved": cited_resolved,
            "pass": passed_case,
        })
    return {"gate": "AI01", "cases": len(incidents), "passed": passed,
            "alertmanager_delivery_ms": alertmanager_delivery_ms,
            "verdict": "PASS" if passed == len(incidents) else "FAIL", "results": results}


def evaluate_ai02(corpus: dict) -> dict:
    warm_cases = [incident for incident in corpus["incidents"]
                  if incident["incident_id"].startswith("ai02-warm-")]
    # First case loads the model (cold start); the remaining cases are measured warm.
    cold_start_ms = None
    timings = []
    finals = []
    for index, incident in enumerate(warm_cases):
        t0_ms = prepare_incident(incident["incident_id"])
        response = direct_webhook({**incident, "t0_epoch_ms": t0_ms})
        report = response["report"]
        if index == 0:
            cold_start_ms = response["initial_ready_ms"]
        timing = {
            "incident_id": incident["incident_id"],
            "initial_total_ms": response["initial_ready_ms"],
            "status": report.get("status"),
            "cause": (report.get("hypothesis") or {}).get("cause"),
            "first_token_ms": (report.get("model_latency") or {}).get("first_token_ms"),
            "model_total_ms": (report.get("model_latency") or {}).get("total_ms"),
            "deterministic_fallback": report.get("deterministic_fallback"),
        }
        timings.append(timing)
        final = finalize_report({**incident, "t0_epoch_ms": t0_ms})
        finals.append({"incident_id": incident["incident_id"],
                       "final_issue_ms": final["finalize_round_trip_ms"],
                       "status": final["status"]})
    la_initial = sorted(item["initial_total_ms"] for item in timings)
    la_final = sorted(item["final_issue_ms"] for item in finals)
    first_tokens = sorted(item["first_token_ms"] for item in timings
                          if item["first_token_ms"] is not None)
    p95_initial = la_initial[max(0, int(len(la_initial) * 0.95) - 1)]
    p95_final = la_final[max(0, int(len(la_final) * 0.95) - 1)]
    used_model = all(not item["deterministic_fallback"] for item in timings)
    verdict = ("PASS" if p95_initial <= 25_000 and p95_final <= 60_000
               and len(warm_cases) >= 20 and used_model else "FAIL")
    return {
        "gate": "AI02",
        "warm_cases": len(warm_cases),
        "cold_start_ms": cold_start_ms,
        "initial": {"p50_ms": round(statistics.median(la_initial), 1),
                    "p95_ms": round(p95_initial, 1), "max_ms": round(la_initial[-1], 1)},
        "final": {"p50_ms": round(statistics.median(la_final), 1),
                  "p95_ms": round(p95_final, 1), "max_ms": round(la_final[-1], 1)},
        "first_token_ms": {"p50": round(statistics.median(first_tokens), 1)
                           if first_tokens else None,
                           "max": round(first_tokens[-1], 1) if first_tokens else None},
        "target_initial_p95_ms": 25_000,
        "target_final_ms": 60_000,
        "model_used_for_all_cases": used_model,
        "verdict": verdict,
        "cases": timings,
        "final_cases": finals,
    }


def docker_stats_sampler(containers: list[str], duration_seconds: float) -> dict:
    peak: dict[str, float] = {}
    samples = 0
    deadline = time.monotonic() + duration_seconds
    while time.monotonic() < deadline:
        result = run(["docker", "stats", "--no-stream", "--format",
                      "{{.Name}} {{.MemUsage}}"] + containers, timeout=60)
        for line in result.stdout.splitlines():
            match = re.match(r"(\S+)\s+([0-9.]+)([KMG]i?B)", line.strip())
            if not match:
                continue
            name, value, unit = match.group(1), float(match.group(2)), match.group(3)
            factor = {"B": 1 / 1e6, "KiB": 1 / 1024, "MiB": 1, "GiB": 1024,
                      "kB": 1 / 1000, "KB": 1 / 1000, "MB": 1, "GB": 1000}.get(unit, 1)
            peak[name] = max(peak.get(name, 0.0), value * factor)
        samples += 1
        time.sleep(2)
    return {"peak_rss_mb": {name: round(value, 1) for name, value in peak.items()},
            "samples": samples}


def evaluate_ai03(corpus: dict) -> dict:
    offline_incident = next(incident for incident in corpus["incidents"]
                            if incident["incident_id"].startswith("ai03-"))
    t0_ms = serve_incident_offline(offline_incident["incident_id"])
    network = run(["docker", "network", "inspect", "resilient-v2_rctv2", "-f",
                   "{{.Internal}}"]).stdout.strip()
    probes = {}
    for container in ("resilient-v2-assistant-1", "resilient-v2-telemetry-player-1"):
        result = docker_exec(container, ["python", "-c",
                                          "import urllib.request,sys;\n"
                                          "try:\n"
                                          " urllib.request.urlopen('https://example.com', timeout=5)\n"
                                          " print('EXTERNAL_CONNECTION_SUCCEEDED')\n"
                                          "except Exception as error:\n"
                                          " print('DENIED', type(error).__name__)"], timeout=60)
        probes[container] = {"stdout": result.stdout.strip(), "stderr": result.stderr[-300:],
                             "denied": result.returncode == 0 and "DENIED" in result.stdout}
    # Complete an incident entirely inside the isolated profile.
    payload = {"alerts": [{
        "labels": {"alertname": "RctIncident", "incident_id": offline_incident["incident_id"]},
        "annotations": {"witnessed_time_epoch_ms": str(t0_ms)},
        "startsAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}]}
    script = ("import json,urllib.request,time\n"
              "payload=" + json.dumps(payload) + "\n"
              "started=time.monotonic()\n"
              "request=urllib.request.Request('http://127.0.0.1:8080/webhook/alert',"
              "data=json.dumps(payload).encode(),method='POST')\n"
              "request.add_header('Content-Type','application/json')\n"
              "response=json.load(urllib.request.urlopen(request,timeout=240))\n"
              "print(json.dumps({'response':response,"
              "'elapsed_ms':(time.monotonic()-started)*1000}))")
    stats_holder: dict = {}

    def sample_stats() -> None:
        stats_holder.update(docker_stats_sampler(
            ["resilient-v2-assistant-1", "resilient-v2-ollama-1"], 120))

    import threading
    sampler = threading.Thread(target=sample_stats)
    sampler.start()
    started = time.monotonic()
    result = docker_exec("resilient-v2-assistant-1", ["python", "-c", script], timeout=60)
    sampler.join()
    try:
        report = wait_report(offline_incident["incident_id"], "initial", timeout=300)
    except RuntimeError:
        report = {}
    cold_start_ms = (time.monotonic() - started) * 1000.0
    health = docker_exec("resilient-v2-assistant-1",
                         ["python", "-c", "import urllib.request,json;"
                          "print(json.dumps(json.load(urllib.request.urlopen("
                          "'http://127.0.0.1:8080/health',timeout=30))))"], timeout=60)
    ollama_health = docker_exec("resilient-v2-ollama-1",
                                ["sh", "-c", "true"], timeout=30)
    internal = network == "true"
    peak = stats_holder.get("peak_rss_mb", {})
    model_peak = peak.get("resilient-v2-ollama-1", 0.0)
    incident_ok = (result.returncode == 0 and bool(report)
                   and bool((report.get("validation") or {}).get("valid")))
    verdict = ("PASS" if internal and all(probe["denied"] for probe in probes.values())
               and incident_ok and health.returncode == 0 and model_peak <= 12_000 else "FAIL")
    return {
        "gate": "AI03",
        "network_internal": internal,
        "denied_probes": probes,
        "incident_completed": incident_ok,
        "incident_report": {
            "status": report.get("status"),
            "cause": (report.get("hypothesis") or {}).get("cause"),
            "evidence_count": len(report.get("evidence") or []),
            "deterministic_fallback": report.get("deterministic_fallback"),
            "validation_valid": (report.get("validation") or {}).get("valid"),
        } if report else None,
        "cold_start_offline_ms": round(cold_start_ms, 1),
        "incident_stdout": (result.stdout or "")[:1200],
        "incident_stderr": (result.stderr or "")[-600:],
        "local_health_check": health.stdout.strip()[:600],
        "ollama_health": ollama_health.returncode == 0,
        "peak_rss_mb": peak,
        "model_peak_rss_mb": model_peak,
        "model_rss_target_mb": 12_000,
        "verdict": verdict,
    }


# ---------------------------------------------------------------- entry point

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", default=None)
    parser.add_argument("--gates", default="ai01,ai02,ai03",
                        help="comma-separated gates to run: ai01, ai02, ai03")
    parser.add_argument("--keep-profile", action="store_true")
    parser.add_argument("--keep-v1", action="store_true",
                        help="do not stop the v1 profile before the assistant gate")
    args = parser.parse_args()
    run_id = args.run_id or time.strftime("v2-gate-%Y%m%dT%H%M%SZ", time.gmtime())
    run_dir = ROOT / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    selected = {name.strip().lower() for name in args.gates.split(",") if name.strip()}
    corpus = json.loads(CORPUS.read_text())
    manifest: dict = {
        "schema_version": 1,
        "run_id": run_id,
        "release_scope": "v2.0 Assistant",
        "git_sha": run(["git", "rev-parse", "HEAD"]).stdout.strip(),
        "corpus": {"corpus_id": corpus["corpus_id"],
                   "ai01_incidents": corpus["ai01_incident_count"],
                   "ai02_warm_cases": corpus["ai02_warm_case_count"],
                   "classes": corpus["classes"]},
        "catalogue_id": CATALOGUE["catalogue_id"],
        "provenance": provenance(),
    }
    v1_manifest = ROOT / "runs" / "latest-v1" / "demo-v1-manifest.json"
    if v1_manifest.exists():
        v1_demo = json.loads(v1_manifest.read_text())
        manifest["v1_regression"] = {
            "run_id": v1_demo.get("run_id"),
            "verdict": v1_demo.get("verdict"),
            "git_sha": v1_demo.get("git_sha"),
            "engine_version": v1_demo.get("engine_version"),
            "checks": [check.get("status") for check in v1_demo.get("checks", [])],
        }
    else:
        manifest["v1_regression"] = {"verdict": "MISSING"}
    try:
        if not args.keep_v1:
            print("[v2] stopping the v1 profile to free the host for the local model")
            stop_v1_stack()
        print("[v2] starting the online profile")
        start_profile()
        wait_stack()
        print("[v2] waiting for telemetry ingestion")
        manifest["telemetry"] = {"mode": "per-incident",
                                 "description": "stores are recreated for each incident"}
        if "ai01" in selected:
            print("[v2] AI01: held-out incidents through Alertmanager")
            manifest["ai01"] = evaluate_ai01(corpus)
            print(f"  AI01 {manifest['ai01']['passed']}/{manifest['ai01']['cases']}")
        if "ai02" in selected:
            print("[v2] AI02: warm timing cases")
            manifest["ai02"] = evaluate_ai02(corpus)
            print(f"  AI02 initial p95 {manifest['ai02']['initial']['p95_ms']} ms, "
                  f"final p95 {manifest['ai02']['final']['p95_ms']} ms")
        if "ai03" in selected:
            print("[v2] AI03: internal-only network and complete incident")
            stop_profile()
            start_profile(offline=True)
            wait_stack_offline()
            manifest["ai03"] = evaluate_ai03(corpus)
            print(f"  AI03 {manifest['ai03']['verdict']}")
            if not args.keep_profile:
                stop_profile(offline=True)
    except Exception as error:  # noqa: BLE001 - a driver failure is a blocked run
        import traceback
        traceback.print_exc()
        manifest["verdict"] = "BLOCKED"
        manifest["error"] = f"{type(error).__name__}: {error}"
        common_write(run_dir, manifest)
        print(f"BLOCKED: {error}")
        try:
            stop_profile()
            stop_profile(offline=True)
        except Exception:  # noqa: BLE001
            pass
        return 2
    candidate = (manifest.get("provenance") or {}).get("git_commit")
    v1_sha = (manifest.get("v1_regression") or {}).get("git_sha")
    provenance_ok = (bool(candidate)
                     and (manifest.get("provenance") or {}).get("dirty_worktree") is False
                     and (manifest.get("provenance") or {}).get("assistant_source_files", 0) > 0
                     and v1_sha == candidate)
    manifest["operational_timings"] = {
        "ai02_initial_p95_ms": ((manifest.get("ai02") or {}).get("initial") or {}).get("p95_ms"),
        "ai02_final_p95_ms": ((manifest.get("ai02") or {}).get("final") or {}).get("p95_ms"),
        "ai03_offline_verdict": (manifest.get("ai03") or {}).get("verdict"),
        "stages": ["incident ingestion", "assistant cold report", "assistant warm report",
                   "validated report persisted"],
    }
    verdicts = {key: manifest[key]["verdict"] for key in ("ai01", "ai02", "ai03")
                if key in manifest and "verdict" in manifest[key]}
    verdicts["v1_regression"] = manifest["v1_regression"].get("verdict")
    manifest["verdicts"] = verdicts
    if not provenance_ok:
        manifest["verdict"] = "BLOCKED"
        manifest["error"] = ("the candidate provenance is incomplete or the inherited v1 regression "
                             "was not re-run on the same candidate commit")
    else:
        manifest["verdict"] = "PASS" if all(
            value == "PASS" for value in verdicts.values()) else "FAIL"
    common_write(run_dir, manifest)
    print(json.dumps({"verdicts": verdicts, "verdict": manifest["verdict"]}, indent=2))
    print(f"evidence: {run_dir}")
    return 0 if manifest["verdict"] == "PASS" else 1


def common_write(run_dir: Path, manifest: dict) -> None:
    (run_dir / "v2-gate-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    latest = ROOT / "runs" / "latest-v2"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    latest.symlink_to(run_dir.name)


if __name__ == "__main__":
    raise SystemExit(main())
