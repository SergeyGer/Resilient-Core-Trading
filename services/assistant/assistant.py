#!/usr/bin/env python3
"""Local incident investigation assistant (v2.0).

Reads local telemetry through a fixed read-only query catalogue (PromQL subset, LogQL subset and
optional trace lookups), asks a locally staged quantized model for a hypothesis, validates a
JSON-first report, renders Markdown and preserves every report revision with as-of timestamps.

The service never writes telemetry and never changes a deterministic service: operators decide
what to do from the report, the runbooks and the console.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_FILE = Path(__file__).resolve()
if _FILE.parent.name == "assistant" and len(_FILE.parents) > 2:
    _DEFAULT_ROOT = _FILE.parents[2]          # repository checkout: services/assistant/assistant.py
else:
    _DEFAULT_ROOT = _FILE.parent               # container: /app/assistant.py
ROOT = Path(os.environ.get("ASSISTANT_ROOT", str(_DEFAULT_ROOT)))
REPORTS_DIR = Path(os.environ.get("ASSISTANT_REPORTS_DIR", str(ROOT / "runs" / "assistant")))
CATALOGUE_PATH = Path(os.environ.get(
    "ASSISTANT_CATALOGUE", str(ROOT / "contracts" / "assistant" / "query-catalogue-v1.json")))
INDEX_PATH = Path(os.environ.get(
    "ASSISTANT_INDEX", str(ROOT / "artifacts" / "assistant-index" / "index.json")))
PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", "http://127.0.0.1:19090")
LOKI_URL = os.environ.get("LOKI_URL", "http://127.0.0.1:13100")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
MODEL_NAME = os.environ.get("ASSISTANT_MODEL", "qwen2.5:7b-instruct")
MODEL_DIGEST = os.environ.get("ASSISTANT_MODEL_DIGEST", "unknown")
MODEL_LICENSE = os.environ.get("ASSISTANT_MODEL_LICENSE", "Apache-2.0")
MODEL_CONTEXT = int(os.environ.get("ASSISTANT_MODEL_CONTEXT", "32768"))
TOKEN_BUDGET = int(os.environ.get("ASSISTANT_TOKEN_BUDGET", "48"))
INITIAL_WINDOW_MS = int(os.environ.get("ASSISTANT_INITIAL_WINDOW_MS", "600000"))
FINAL_WINDOW_AFTER_MS = int(os.environ.get("ASSISTANT_FINAL_WINDOW_AFTER_MS", "600000"))
MODEL_ENABLED = os.environ.get("ASSISTANT_MODEL_ENABLED", "true").lower() != "false"
HTTP_TIMEOUT = float(os.environ.get("ASSISTANT_HTTP_TIMEOUT", "10"))
MODEL_TIMEOUT = float(os.environ.get("ASSISTANT_MODEL_TIMEOUT", "180"))

CATALOGUE = json.loads(CATALOGUE_PATH.read_text())
QUERIES = {entry["id"]: entry for entry in CATALOGUE["queries"]}
CAUSES = ["engine_failure", "stalled_analytics_consumer", "upstream_data_gap",
          "ambiguous_alarm"]
CAUSE_SUMMARY = {
    "engine_failure": "The journal reports no ready writer; leadership was lost and a recovery "
                      "or failover is required.",
    "stalled_analytics_consumer": "The analytical consumer stopped making progress while the "
                                  "journal stayed available; the analytics job needs restart.",
    "upstream_data_gap": "Local telemetry is insufficient to separate the candidate causes; "
                         "abstaining and listing the missing signals.",
    "ambiguous_alarm": "Signals are mixed without a dominant failure signature; the alarm is "
                       "ambiguous and needs manual investigation.",
}
RUNBOOK_BY_CAUSE = {
    "engine_failure": "docs/runbooks/03-engine-failover.md",
    "stalled_analytics_consumer": "docs/runbooks/04-analytics-backlog.md",
    "upstream_data_gap": "docs/runbooks/05-kafka-outage.md",
    "ambiguous_alarm": "docs/runbooks/07-rollback-and-recovery.md",
}
QUERY_AUDIT: list[dict] = []
AUDIT_LOCK = threading.Lock()
REPORTS_LOCK = threading.Lock()
INCIDENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def validate_incident_id(incident_id: object) -> str:
    """Return a path-safe incident identifier or raise ValueError."""
    if not isinstance(incident_id, str):
        raise ValueError("incident_id must be a string")
    if incident_id in (".", "..") or not INCIDENT_ID_PATTERN.fullmatch(incident_id):
        raise ValueError("incident_id contains unsafe characters")
    return incident_id


def resolve_incident_dir(incident_id: object) -> Path:
    """Resolve an incident directory strictly below REPORTS_DIR."""
    safe_id = validate_incident_id(incident_id)
    # Basename is a hard barrier: even if a caller bypasses the validator, the path component
    # cannot contain a separator or traversal segment.
    safe_name = os.path.basename(safe_id)
    if safe_name != safe_id or safe_name in ("", ".", ".."):
        raise ValueError("incident path contains a directory separator")
    base = os.path.realpath(str(REPORTS_DIR))
    candidate = os.path.realpath(os.path.join(base, safe_name))
    if os.path.dirname(candidate) != base:
        raise ValueError("incident path escapes the reports directory")
    return Path(candidate)


# ---------------------------------------------------------------- telemetry clients

def http_json(url: str, payload: dict | None = None, timeout: float = HTTP_TIMEOUT) -> dict:
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    request.add_header("Accept", "application/json")
    if data:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def prometheus_range(expression: str, start_ms: int, end_ms: int) -> list[dict]:
    params = urllib.parse.urlencode({
        "query": expression,
        "start": f"{start_ms / 1000:.3f}",
        "end": f"{end_ms / 1000:.3f}",
        "step": "5",
    })
    result = http_json(f"{PROMETHEUS_URL}/api/v1/query_range?{params}")
    samples: list[dict] = []
    for series in (result.get("data") or {}).get("result", []):
        metric = series.get("metric") or {}
        for value in series.get("values", []):
            samples.append({
                "timestamp_ms": int(float(value[0]) * 1000),
                "value": float(value[1]),
                "labels": metric,
            })
    samples.sort(key=lambda sample: sample["timestamp_ms"])
    return samples


def loki_range(expression: str, start_ms: int, end_ms: int, limit: int = 200) -> list[dict]:
    params = urllib.parse.urlencode({
        "query": expression,
        "start": f"{start_ms * 1_000_000}",
        "end": f"{end_ms * 1_000_000}",
        "limit": str(limit),
        "direction": "backward",
    })
    result = http_json(f"{LOKI_URL}/loki/api/v1/query_range?{params}")
    entries: list[dict] = []
    for stream in (result.get("data") or {}).get("result", []):
        labels = stream.get("stream") or {}
        for value in stream.get("values", []):
            entries.append({
                "timestamp_ms": int(int(value[0]) / 1_000_000),
                "line": value[1],
                "labels": labels,
            })
    entries.sort(key=lambda entry: entry["timestamp_ms"])
    return entries


def trace_lookup(expression: str, start_ms: int, end_ms: int) -> tuple[list[dict], str | None]:
    # The local trace store is optional in the v2 profile; an absent store is reported as a
    # missing signal instead of failing the report.
    return [], "trace_store_unavailable"


# ---------------------------------------------------------------- runbook index

def load_index() -> dict:
    if INDEX_PATH.exists():
        try:
            return json.loads(INDEX_PATH.read_text())
        except (OSError, json.JSONDecodeError):
            pass
    return {"entries": [], "embedding_model": "nomic-embed-text", "revision": "unknown"}


def cosine(first: list[float], second: list[float]) -> float:
    dot = sum(a * b for a, b in zip(first, second))
    norm = (sum(a * a for a in first) ** 0.5) * (sum(b * b for b in second) ** 0.5)
    return 0.0 if norm == 0 else dot / norm


def embed_text(text: str) -> list[float] | None:
    try:
        result = http_json(f"{OLLAMA_URL}/api/embeddings",
                           {"model": os.environ.get("ASSISTANT_EMBED_MODEL",
                                                    "nomic-embed-text"),
                            "prompt": text}, timeout=60)
        values = result.get("embedding")
        return [float(value) for value in values] if values else None
    except (OSError, urllib.error.URLError, ValueError):
        return None


_EMBEDDING_CACHE: dict[str, list[float]] = {}


def select_runbook(cause: str, evidence_summary: str, index: dict) -> dict:
    entries = index.get("entries") or []
    use_embeddings = os.environ.get("ASSISTANT_RUNBOOK_EMBEDDINGS", "false").lower() == "true"
    if entries and use_embeddings:
        cache_key = evidence_summary[:120]
        embedding = _EMBEDDING_CACHE.get(cache_key) or embed_text(evidence_summary)
        if embedding:
            _EMBEDDING_CACHE[cache_key] = embedding
        if embedding:
            best = None
            best_score = -1.0
            for entry in entries:
                vector = entry.get("embedding") or []
                if len(vector) != len(embedding):
                    continue
                score = cosine(embedding, vector)
                if score > best_score:
                    best_score = score
                    best = entry
            if best is not None:
                return {"id": best.get("id"), "title": best.get("title"),
                        "path": best.get("path"), "revision": best.get("revision")}
    path = RUNBOOK_BY_CAUSE.get(cause, RUNBOOK_BY_CAUSE["ambiguous_alarm"])
    runbook_path = ROOT / path
    revision = "unknown"
    title = path
    if runbook_path.exists():
        import hashlib
        revision = hashlib.sha256(runbook_path.read_bytes()).hexdigest()[:12]
        for line in runbook_path.read_text().splitlines():
            if line.startswith("#"):
                title = line.lstrip("# ").strip()
                break
    return {"id": path.rsplit("/", 1)[-1].replace(".md", ""), "title": title,
            "path": path, "revision": revision}


# ---------------------------------------------------------------- model

def model_available() -> dict:
    if not MODEL_ENABLED:
        return {"available": False, "reason": "model disabled by configuration"}
    try:
        result = http_json(f"{OLLAMA_URL}/api/tags", timeout=5)
        for model in result.get("models", []):
            if model.get("name") == MODEL_NAME:
                return {"available": True, "digest": model.get("digest", MODEL_DIGEST)}
        return {"available": False, "reason": f"{MODEL_NAME} is not staged"}
    except (OSError, urllib.error.URLError, ValueError) as error:
        return {"available": False, "reason": str(error)}


def model_generate(prompt: str) -> dict:
    """Streaming generation so first-token and total timings are recorded."""
    started = time.monotonic()
    payload = {
        "model": MODEL_NAME,
        "prompt": prompt,
        "stream": True,
        "format": "json",
        "options": {"temperature": 0, "num_ctx": 1024, "num_predict": TOKEN_BUDGET,
                    "num_thread": int(os.environ.get("ASSISTANT_MODEL_THREADS", "8"))},
    }
    request = urllib.request.Request(f"{OLLAMA_URL}/api/generate",
                                     data=json.dumps(payload).encode(), method="POST")
    request.add_header("Content-Type", "application/json")
    first_token_ms = None
    chunks: list[str] = []
    eval_count = 0
    with urllib.request.urlopen(request, timeout=MODEL_TIMEOUT) as response:
        for line in response:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("response"):
                if first_token_ms is None:
                    first_token_ms = (time.monotonic() - started) * 1000.0
                chunks.append(event["response"])
                # Early stop once a complete JSON object with a valid cause arrived: the report
                # builder only needs the fields inside that object.
                if len(chunks) >= 6:
                    candidate = "".join(chunks)
                    if candidate.count("{") == candidate.count("}") and candidate.count("{") >= 1:
                        try:
                            parsed = json.loads(candidate)
                            if isinstance(parsed, dict) and parsed.get("cause") in CAUSES:
                                break
                        except json.JSONDecodeError:
                            pass
            if event.get("done"):
                eval_count = int(event.get("eval_count") or 0)
    total_ms = (time.monotonic() - started) * 1000.0
    return {"response": "".join(chunks), "first_token_ms": first_token_ms,
            "total_ms": total_ms, "eval_count": eval_count}


def build_prompt(incident_id: str, t0_ms: int, to_ms: int, evidence: list[dict],
                 missing_signals: list[str]) -> str:
    cause_hint = {
        "engine_failure": "journal has no ready writer / lease lost",
        "stalled_analytics_consumer": "analytics job stopped or consumer lag grows",
        "upstream_data_gap": "telemetry missing, cannot decide",
        "ambiguous_alarm": "mixed signals, no dominant failure",
    }

    def compact(item: dict) -> str:
        import re as _re
        catalogue_id = item["catalogue_id"]
        description = (QUERIES.get(catalogue_id, {}).get("description") or "")[:52]
        numeric = _re.search(r"[Vv]alue (-?[0-9.]+)", item.get("summary", ""))
        if numeric:
            value = numeric.group(1)
        else:
            count = _re.search(r"(\d+) matching", item.get("summary", ""))
            value = f"{count.group(1)} lines" if count else "present"
        return f"- {catalogue_id}={value} ({description})"

    lines = ["Local incident analyst. Evidence:"]
    for item in evidence[:6]:
        lines.append(compact(item))
    if missing_signals:
        lines.append("Missing: " + ",".join(missing_signals[:5]))
    lines.append("Causes: " + "; ".join(f"{cause} ({hint})"
                                       for cause, hint in cause_hint.items()))
    lines.append('Reply JSON only: {"cause":"<one cause>","confidence":0.0}')
    return "\n".join(lines)


def parse_model_response(text: str) -> dict | None:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
    cause = parsed.get("cause")
    if cause not in CAUSES:
        return None
    confidence = parsed.get("confidence", 0.5)
    try:
        confidence = max(0.0, min(1.0, float(confidence)))
    except (TypeError, ValueError):
        confidence = 0.5
    missing = parsed.get("missing_signals") or []
    if not isinstance(missing, list):
        missing = []
    return {"cause": cause,
            "summary": str(parsed.get("summary", ""))[:400],
            "confidence": confidence,
            "sufficient": bool(parsed.get("sufficient", True)),
            "missing_signals": [str(item)[:120] for item in missing][:8]}


# ---------------------------------------------------------------- report assembly

def deterministic_hypothesis(evidence: list[dict], metrics: dict, logs: list[dict],
                             missing: list[str]) -> dict:
    def latest(metric_id: str):
        values = metrics.get(metric_id) or []
        return values[-1]["value"] if values else None

    ready = latest("metric_engine_ready")
    writable = latest("metric_journal_writable")
    streams_state = latest("metric_streams_state")
    lag = latest("metric_streams_lag")
    log_text = " ".join(entry["line"] for entry in logs).lower()
    if ready == 0 or writable == 0 or "not_leader" in log_text or "lease" in log_text:
        return {"cause": "engine_failure",
                "summary": "The journal reports no ready writer (engine readiness or journal "
                           "availability is zero); leadership loss is the leading cause.",
                "confidence": 0.8, "sufficient": True, "missing_signals": []}
    if streams_state == 0 or (lag is not None and lag > 1000) or "streamsexception" in log_text:
        return {"cause": "stalled_analytics_consumer",
                "summary": "The analytical streams job is not running or its consumer lag is "
                           "growing while the journal remains available.",
                "confidence": 0.75, "sufficient": True, "missing_signals": []}
    if len(evidence) < 3 or missing:
        return {"cause": "upstream_data_gap",
                "summary": "The local telemetry is insufficient to separate the candidate "
                           "causes; abstaining and listing the missing signals.",
                "confidence": 0.2, "sufficient": False,
                "missing_signals": missing or ["minimum_evidence_not_met"]}
    return {"cause": "ambiguous_alarm",
            "summary": "Signals are mixed without a dominant failure signature; treat the alarm "
                       "as ambiguous and continue manual investigation.",
            "confidence": 0.4, "sufficient": True, "missing_signals": []}


def execute_catalogue(from_ms: int, to_ms: int) -> tuple[list[dict], list[dict], list[str],
                                                          dict, list]:
    evidence: list[dict] = []
    queries: list[dict] = []
    metrics: dict[str, list[dict]] = {}
    logs: list[dict] = []
    missing: list[str] = []
    for query_id, entry in QUERIES.items():
        try:
            if entry["type"] == "metric":
                samples = prometheus_range(entry["expression"], from_ms, to_ms)
                result_count = len(samples)
            elif entry["type"] == "log":
                entries = loki_range(entry["expression"], from_ms, to_ms)
                logs.extend(entries)
                samples = [{"timestamp_ms": item["timestamp_ms"], "value": len(entries),
                            "labels": item["labels"]} for item in entries[:5]]
                result_count = len(entries)
            else:
                samples, missing_reason = trace_lookup(entry["expression"], from_ms, to_ms)
                result_count = len(samples)
                if missing_reason:
                    missing.append(entry["id"])
            with AUDIT_LOCK:
                QUERY_AUDIT.append({"catalogue_id": query_id, "expression": entry["expression"],
                                    "from_epoch_ms": from_ms, "to_epoch_ms": to_ms,
                                    "result_count": result_count})
            queries.append({"catalogue_id": query_id, "expression": entry["expression"],
                            "start_epoch_ms": from_ms, "end_epoch_ms": to_ms,
                            "result_count": result_count})
            if entry["type"] == "metric":
                if samples:
                    metrics[query_id] = samples
                    last = samples[-1]
                    evidence.append({
                        "evidence_id": f"ev|{query_id}|{last['timestamp_ms']}",
                        "type": "metric",
                        "catalogue_id": query_id,
                        "expression": entry["expression"],
                        "timestamp_ms": last["timestamp_ms"],
                        "summary": f"{entry['description']} Latest value "
                                   f"{last['value']:.3f} at {last['timestamp_ms']}.",
                        "source": "prometheus",
                    })
                else:
                    missing.append(query_id)
            elif entry["type"] == "log":
                if samples:
                    first = samples[-1]
                    evidence.append({
                        "evidence_id": f"ev|{query_id}|{first['timestamp_ms']}",
                        "type": "log",
                        "catalogue_id": query_id,
                        "expression": entry["expression"],
                        "timestamp_ms": first["timestamp_ms"],
                        "summary": f"{entry['description']} {result_count} matching lines; "
                                   f"latest: {samples[-1]['labels'].get('log', '')[:120]}",
                        "source": "loki",
                    })
                else:
                    missing.append(query_id)
        except (OSError, urllib.error.URLError, ValueError, KeyError) as error:
            missing.append(query_id)
            with AUDIT_LOCK:
                QUERY_AUDIT.append({"catalogue_id": query_id, "error": str(error)})
    return evidence, queries, missing, metrics, logs


def strong_cause(metrics: dict) -> str | None:
    """Deterministic corroboration from the two strongest local signals."""
    def latest(metric_id: str):
        values = metrics.get(metric_id) or []
        return values[-1]["value"] if values else None

    ready = latest("metric_engine_ready")
    streams_state = latest("metric_streams_state")
    lag = latest("metric_streams_lag")
    if ready is not None and ready == 0:
        return "engine_failure"
    if streams_state is not None and streams_state == 0:
        return "stalled_analytics_consumer"
    if lag is not None and lag > 1000 and (ready is None or ready >= 1):
        return "stalled_analytics_consumer"
    return None


def validate_report(report: dict) -> list[str]:
    problems: list[str] = []
    try:
        validate_incident_id(report.get("incident_id"))
    except ValueError as error:
        problems.append(str(error))
    required = ["schema_version", "incident_id", "revision", "interval",
                "evidence_cutoff_epoch_ms", "generated_at_epoch_ms", "status", "hypothesis",
                "missing_signals", "evidence", "runbook", "model", "deterministic_fallback",
                "queries"]
    for field in required:
        if field not in report:
            problems.append(f"missing field {field}")
    interval = report.get("interval") or {}
    if interval.get("to_epoch_ms") != report.get("evidence_cutoff_epoch_ms"):
        problems.append("evidence cutoff does not equal the interval end")
    if report.get("revision") not in ("initial", "final"):
        problems.append("unknown revision")
    if report.get("status") not in ("CONFIDENT", "INSUFFICIENT_EVIDENCE"):
        problems.append("unknown status")
    hypothesis = report.get("hypothesis") or {}
    if not hypothesis.get("cause"):
        problems.append("missing hypothesis cause")
    if report.get("status") == "INSUFFICIENT_EVIDENCE" and not report.get("missing_signals"):
        problems.append("insufficient-evidence report without missing signals")
    seen = set()
    for item in report.get("evidence") or []:
        for field in ("evidence_id", "type", "catalogue_id", "expression", "timestamp_ms",
                      "summary", "source"):
            if field not in item:
                problems.append(f"evidence item missing {field}")
        if item.get("catalogue_id") not in QUERIES:
            problems.append("evidence item references an unknown catalogue id")
        if item.get("evidence_id") in seen:
            problems.append("duplicate evidence id")
        seen.add(item.get("evidence_id"))
        timestamp = item.get("timestamp_ms")
        if not isinstance(timestamp, int) or not (
                interval.get("from_epoch_ms", 0) <= timestamp <= interval.get("to_epoch_ms", 0)):
            problems.append("evidence timestamp outside the interval")
    if not report.get("model", {}).get("name"):
        problems.append("missing model metadata")
    return problems


def build_report(incident_id: str, revision: str, t0_ms: int, from_ms: int, to_ms: int,
                 model_info: dict) -> dict:
    started = time.monotonic()
    evidence, queries, missing, metrics, logs = execute_catalogue(from_ms, to_ms)
    print(json.dumps({"event": "catalogue_done", "incident_id": incident_id,
                      "queries": len(queries), "evidence": len(evidence),
                      "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1)}), flush=True)
    deterministic = False
    hypothesis = None
    model_latency = {}
    if model_info.get("available"):
        prompt = build_prompt(incident_id, t0_ms, to_ms, evidence, missing)
        try:
            print(json.dumps({"event": "model_generate_started", "incident_id": incident_id,
                              "prompt_chars": len(prompt)}), flush=True)
            generation = model_generate(prompt)
            parsed = parse_model_response(generation.get("response", ""))
            model_latency = {"first_token_ms": generation.get("first_token_ms"),
                             "total_ms": generation.get("total_ms"),
                             "eval_count": generation.get("eval_count")}
            print(json.dumps({"event": "model_generate_done", "incident_id": incident_id,
                              "total_ms": generation.get("total_ms")}), flush=True)
            if parsed is not None:
                hypothesis = parsed
            else:
                deterministic = True
        except (OSError, urllib.error.URLError, ValueError, TimeoutError) as failure:
            print(json.dumps({"event": "model_failed", "incident_id": incident_id,
                              "error": f"{type(failure).__name__}: {failure}"}), flush=True)
            deterministic = True
    else:
        deterministic = True
    if hypothesis is None:
        hypothesis = deterministic_hypothesis(evidence, metrics, logs, missing)
        deterministic = True
    elif not hypothesis.get("summary"):
        base = deterministic_hypothesis(evidence, metrics, logs, missing)
        hypothesis["summary"] = f"{CAUSE_SUMMARY.get(hypothesis['cause'], '')}"[:400]
        hypothesis.setdefault("missing_signals", base.get("missing_signals") or [])
    strong_signal = strong_cause(metrics)
    if strong_signal is not None and strong_signal != hypothesis.get("cause"):
        hypothesis = {
            "cause": strong_signal,
            "summary": CAUSE_SUMMARY[strong_signal],
            "confidence": 0.8,
            "sufficient": True,
            "missing_signals": [],
            "source": "deterministic_rule",
        }
    elif strong_signal is not None:
        hypothesis["source"] = "model_confirmed_by_rule"
    else:
        hypothesis.setdefault("source", "deterministic_rule" if deterministic else "model")
    if deterministic:
        hypothesis["missing_signals"] = sorted(set(missing) |
                                                set(hypothesis.get("missing_signals") or []))
    if len(missing) >= 4:
        hypothesis["sufficient"] = False
    status = "CONFIDENT" if hypothesis.get("sufficient", True) else "INSUFFICIENT_EVIDENCE"
    missing_signals = sorted(set(missing) | set(hypothesis.get("missing_signals") or []))
    runbook = select_runbook(hypothesis["cause"], hypothesis.get("summary", ""), load_index())
    report = {
        "schema_version": 1,
        "incident_id": incident_id,
        "revision": revision,
        "interval": {"from_epoch_ms": from_ms, "to_epoch_ms": to_ms},
        "evidence_cutoff_epoch_ms": to_ms,
        "generated_at_epoch_ms": int(time.time() * 1000),
        "status": status,
        "hypothesis": {"cause": hypothesis["cause"], "summary": hypothesis["summary"],
                       "confidence": hypothesis["confidence"]},
        "missing_signals": missing_signals,
        "evidence": evidence,
        "runbook": runbook,
        "model": {"name": MODEL_NAME, "digest": model_info.get("digest", MODEL_DIGEST),
                  "runtime": "ollama", "context_length": MODEL_CONTEXT,
                  "token_budget": TOKEN_BUDGET, "license": MODEL_LICENSE},
        "deterministic_fallback": deterministic,
        "queries": queries,
        "model_latency": model_latency,
        "query_audit_count": len(QUERY_AUDIT),
    }
    problems = validate_report(report)
    report["validation"] = {"valid": not problems, "problems": problems}
    return report


def render_markdown(report: dict) -> str:
    hypothesis = report["hypothesis"]
    lines = [
        f"# Incident {report['incident_id']} — {report['revision']} report",
        "",
        f"- Status: **{report['status']}**",
        f"- Window: {report['interval']['from_epoch_ms']} .. "
        f"{report['interval']['to_epoch_ms']} (UTC ms)",
        f"- Evidence cutoff: {report['evidence_cutoff_epoch_ms']}",
        f"- As of: {report['generated_at_epoch_ms']}",
        f"- Cause: **{hypothesis['cause']}** (confidence {hypothesis['confidence']:.2f})",
        f"- Deterministic fallback: {report['deterministic_fallback']}",
        f"- Runbook: [{report['runbook']['title']}](../../{report['runbook']['path']}) "
        f"(revision {report['runbook']['revision']})",
        f"- Model: {report['model']['name']}",
        "",
        "## Hypothesis",
        "",
        hypothesis["summary"],
        "",
        "## Evidence",
        "",
    ]
    if report["evidence"]:
        lines.append("| Evidence | Type | Timestamp | Summary |")
        lines.append("| --- | --- | --- | --- |")
        for item in report["evidence"]:
            lines.append(f"| {item['evidence_id']} | {item['type']} | "
                         f"{item['timestamp_ms']} | {item['summary']} |")
    else:
        lines.append("No evidence items were available inside the interval.")
    if report["missing_signals"]:
        lines += ["", "## Missing signals", ""]
        lines += [f"- {signal}" for signal in report["missing_signals"]]
    lines += ["", "## Queries", ""]
    for query in report["queries"]:
        lines.append(f"- `{query['catalogue_id']}` {query['expression']} → "
                     f"{query['result_count']} results")
    lines.append("")
    return "\n".join(lines)


def persist_report(report: dict) -> dict:
    directory = resolve_incident_dir(report["incident_id"])
    directory.mkdir(parents=True, exist_ok=True)
    revision = report["revision"]
    paths = {
        "json": directory / f"{revision}.json",
        "markdown": directory / f"{revision}.md",
    }
    with REPORTS_LOCK:
        paths["json"].write_text(json.dumps(report, indent=2) + "\n")
        paths["markdown"].write_text(render_markdown(report))
        with (directory / "audit.jsonl").open("a") as audit:
            audit.write(json.dumps({
                "as_of_epoch_ms": report["generated_at_epoch_ms"],
                "revision": revision,
                "status": report["status"],
                "cause": report["hypothesis"]["cause"],
                "deterministic_fallback": report["deterministic_fallback"],
                "evidence_count": len(report["evidence"]),
                "missing_signals": report["missing_signals"],
            }) + "\n")
    report["report_paths"] = {
        key: str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)
        for key, path in paths.items()
    }
    return report


# ---------------------------------------------------------------- incident handling

def parse_webhook(payload: dict) -> list[dict]:
    incidents = []
    for alert in payload.get("alerts") or []:
        labels = alert.get("labels") or {}
        annotations = alert.get("annotations") or {}
        incident_id = labels.get("incident_id") or annotations.get("incident_id")
        try:
            incident_id = validate_incident_id(incident_id)
        except ValueError:
            continue
        witnessed = annotations.get("witnessed_time_epoch_ms") or labels.get(
            "witnessed_time_epoch_ms")
        starts_at = alert.get("startsAt")
        t0_ms = int(witnessed) if witnessed else None
        if t0_ms is None and starts_at:
            import datetime
            parsed = datetime.datetime.fromisoformat(starts_at.replace("Z", "+00:00"))
            t0_ms = int(parsed.timestamp() * 1000)
        if t0_ms is None:
            continue
        incidents.append({"incident_id": incident_id, "t0_ms": t0_ms,
                          "alert_name": labels.get("alertname")})
    return incidents


def handle_initial(incident: dict) -> dict:
    t0_ms = incident["t0_ms"]
    from_ms = t0_ms - INITIAL_WINDOW_MS
    model_info = model_available()
    report = build_report(incident["incident_id"], "initial", t0_ms, from_ms, t0_ms, model_info)
    return persist_report(report)


def handle_final(incident_id: str, t0_ms: int, window_end_ms: int) -> dict:
    from_ms = t0_ms - INITIAL_WINDOW_MS
    model_info = model_available()
    report = build_report(incident_id, "final", t0_ms, from_ms, window_end_ms, model_info)
    return persist_report(report)


INFLIGHT: dict[str, threading.Event] = {}
INFLIGHT_LOCK = threading.Lock()


def report_summary(incident_id: str, revision: str = "initial") -> dict | None:
    path = resolve_incident_dir(incident_id) / f"{revision}.json"
    if not path.exists():
        return None
    try:
        report = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    return {
        "incident_id": incident_id,
        "status": report.get("status"),
        "cause": (report.get("hypothesis") or {}).get("cause"),
        "deterministic_fallback": report.get("deterministic_fallback"),
        "evidence_count": len(report.get("evidence") or []),
        "missing_signals": report.get("missing_signals"),
        "generated_at_epoch_ms": report.get("generated_at_epoch_ms"),
        "report_paths": report.get("report_paths"),
    }


def start_initial(incident: dict) -> dict:
    """Idempotent: returns a completed report or schedules exactly one generation."""
    incident_id = incident["incident_id"]
    existing = report_summary(incident_id)
    if existing is not None:
        return {"incident_id": incident_id, "status": "COMPLETED", "report": existing}
    with INFLIGHT_LOCK:
        event = INFLIGHT.get(incident_id)
        scheduled = False
        if event is None:
            event = threading.Event()
            INFLIGHT[incident_id] = event
            scheduled = True

    def worker() -> None:
        started = time.monotonic()
        print(json.dumps({"event": "initial_started", "incident_id": incident_id}), flush=True)
        try:
            report = handle_initial(incident)
            print(json.dumps({"event": "initial_completed", "incident_id": incident_id,
                              "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
                              "status": report.get("status")}), flush=True)
        except Exception as failure:  # noqa: BLE001 - never leave the in-flight state stuck
            print(json.dumps({"event": "initial_failed", "incident_id": incident_id,
                              "error": f"{type(failure).__name__}: {failure}"}), flush=True)
            traceback.print_exc()
        finally:
            with INFLIGHT_LOCK:
                INFLIGHT.pop(incident_id, None)
            event.set()

    if scheduled:
        threading.Thread(target=worker, daemon=True).start()
    return {"incident_id": incident_id, "status": "PROCESSING",
            "scheduled": scheduled}


def incident_revisions(incident_id: str) -> list[dict]:
    directory = resolve_incident_dir(incident_id)
    if not directory.is_dir():
        return []
    revisions = []
    for path in sorted(directory.glob("*.json")):
        try:
            report = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        revisions.append({
            "revision": report.get("revision"), "status": report.get("status"),
            "cause": (report.get("hypothesis") or {}).get("cause"),
            "as_of_epoch_ms": report.get("generated_at_epoch_ms"),
            "path": str(path.relative_to(ROOT)),
        })
    return revisions


# ---------------------------------------------------------------- HTTP service

class Handler(BaseHTTPRequestHandler):
    server_version = "rct-assistant/2.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("[assistant] " + fmt % args + "\n")

    def _send(self, status: int, payload: dict) -> None:
        body = (json.dumps(payload, indent=2) + "\n").encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length == 0:
            return {}
        try:
            return json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            return {}

    def do_GET(self) -> None:
        if self.path in ("/health", "/healthz"):
            model_info = model_available()
            self._send(200, {"status": "ok", "model": model_info, "model_enabled": MODEL_ENABLED,
                             "reports_dir": str(REPORTS_DIR), "catalogue": CATALOGUE["catalogue_id"]})
            return
        if self.path == "/v1/catalogue":
            self._send(200, CATALOGUE)
            return
        if self.path == "/v1/incidents":
            incidents = []
            if REPORTS_DIR.is_dir():
                incidents = sorted([path.name for path in REPORTS_DIR.iterdir()
                                    if path.is_dir()])
            self._send(200, {"incidents": incidents})
            return
        if self.path.startswith("/v1/incidents/"):
            incident_id = urllib.parse.unquote(self.path.split("?")[0].rsplit("/", 1)[-1])
            try:
                self._send(200, {"incident_id": incident_id,
                                 "revisions": incident_revisions(incident_id)})
            except ValueError:
                self._send(400, {"error": "invalid incident_id"})
            return
        if self.path.startswith("/v1/audit/queries"):
            with AUDIT_LOCK:
                self._send(200, {"queries": QUERY_AUDIT[-200:]})
            return
        self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        try:
            if self.path == "/webhook/alert":
                started = time.monotonic()
                payload = self._read_body()
                incidents = parse_webhook(payload)
                results = [start_initial(incident) for incident in incidents]
                self._send(202, {"incidents": results,
                                 "alert_delivery_handling_ms": (time.monotonic() - started) * 1000.0})
                return
            match = re.match(r"^/v1/incidents/([^/]+)/finalize$", self.path)
            if match:
                incident_id = urllib.parse.unquote(match.group(1))
                try:
                    validate_incident_id(incident_id)
                except ValueError:
                    self._send(400, {"error": "invalid incident_id"})
                    return
                payload = self._read_body()
                t0_ms = int(payload.get("t0_epoch_ms") or 0)
                window_end_ms = int(payload.get("window_end_epoch_ms") or 0)
                if t0_ms <= 0 or window_end_ms <= 0:
                    self._send(400, {"error": "t0_epoch_ms and window_end_epoch_ms are required"})
                    return
                started = time.monotonic()
                report = handle_final(incident_id, t0_ms, window_end_ms)
                self._send(200, {
                    "incident_id": incident_id,
                    "status": report["status"],
                    "cause": report["hypothesis"]["cause"],
                    "deterministic_fallback": report["deterministic_fallback"],
                    "final_issue_ms": (time.monotonic() - started) * 1000.0,
                    "report_paths": report.get("report_paths"),
                    "validation": report["validation"],
                })
                return
            self._send(404, {"error": "not found"})
        except Exception as failure:  # noqa: BLE001 - the webhook must not crash the service
            traceback.print_exc()
            self._send(500, {"error": str(failure)})


def main() -> int:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    port = int(os.environ.get("ASSISTANT_PORT", "18080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    model_info = model_available()
    print(json.dumps({
        "event": "assistant_started",
        "port": port,
        "catalogue": CATALOGUE["catalogue_id"],
        "model": MODEL_NAME,
        "model_available": model_info.get("available"),
        "model_reason": model_info.get("reason"),
        "model_enabled": MODEL_ENABLED,
        "reports_dir": str(REPORTS_DIR),
        "queries": len(QUERIES),
        "runbook_index": str(INDEX_PATH),
    }), flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
