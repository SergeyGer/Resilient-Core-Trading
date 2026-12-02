#!/usr/bin/env python3
"""Telemetry player for the v2.0 offline profile.

Serves the incident corpus as a Prometheus exposition endpoint and pushes the matching log lines
into Loki. Each scrape advances one incident, so Prometheus ingests the whole corpus quickly while
preserving the original timestamps. The assistant only sees the resulting telemetry; scenario
labels and expected causes never leave this file.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CORPUS_FILE = Path(os.environ.get("CORPUS_FILE", "/corpus/corpus-v1.json"))
LOKI_URL = os.environ.get("LOKI_URL", "http://loki:3100")
PORT = int(os.environ.get("TELEMETRY_PORT", "19100"))

STATE_LOCK = threading.Lock()
STATE = {"current_index": 0, "offset_ms": 0, "served_incident": None,
         "pushed_logs": set(), "anchor_t0_ms": None}
ANCHOR_OFFSET_MS = int(os.environ.get("ANCHOR_OFFSET_MS", "720000"))  # T0 sits twelve minutes back


def incident_by_id(incident_id: str) -> dict | None:
    for incident in INCIDENTS:
        if incident["incident_id"] == incident_id:
            return incident
    return None


def shift(value_ms: int) -> int:
    return int(value_ms + STATE["offset_ms"])


def serve_incident(incident_id: str) -> dict:
    with STATE_LOCK:
        incident = incident_by_id(incident_id)
        if incident is None:
            return {"error": "unknown incident"}
        now_ms = int(time.time() * 1000)
        STATE["offset_ms"] = (now_ms - ANCHOR_OFFSET_MS) - incident["t0_epoch_ms"]
        STATE["current_index"] = INCIDENTS.index(incident)
        STATE["served_incident"] = incident_id
        STATE["anchor_t0_ms"] = incident["t0_epoch_ms"] + STATE["offset_ms"]
        STATE["pushed_logs"].discard(incident_id)
        return {"served_incident": incident_id, "offset_ms": STATE["offset_ms"],
                "anchor_t0_ms": STATE["anchor_t0_ms"]}


def load_corpus() -> dict:
    return json.loads(CORPUS_FILE.read_text())


CORPUS = load_corpus()
INCIDENTS = CORPUS["incidents"]


def push_logs(incident: dict) -> None:
    if incident["incident_id"] in STATE["pushed_logs"]:
        return
    streams: dict[str, list[list[str]]] = {}
    for entry in incident.get("logs", []):
        labels = dict(entry.get("labels") or {})
        labels.setdefault("job", "rct")
        key = json.dumps(labels, sort_keys=True)
        streams.setdefault(key, []).append(
            [str(shift(entry["ts_ms"]) * 1_000_000), entry["line"]])
    if not streams:
        STATE["pushed_logs"].add(incident["incident_id"])
        return
    payload = {"streams": [{"stream": json.loads(key), "values": values}
                           for key, values in streams.items()]}
    request = urllib.request.Request(f"{LOKI_URL}/loki/api/v1/push",
                                     data=json.dumps(payload).encode(), method="POST")
    request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=30) as response:
        response.read()
    STATE["pushed_logs"].add(incident["incident_id"])


def render_metrics(incident: dict) -> str:
    lines: list[str] = []
    for series in incident.get("metrics", []):
        labels = series.get("labels") or {}
        label_text = ",".join(f'{key}="{value}"' for key, value in labels.items())
        name = series["name"]
        suffix = "{" + label_text + "}" if label_text else ""
        lines.append(f"# TYPE {name} gauge")
        for sample in series.get("samples", []):
            timestamp_ms, value = sample
            lines.append(f"{name}{suffix} {value} {shift(timestamp_ms)}")
    lines.append("# EOF")
    return "\n".join(lines) + "\n"


class Handler(BaseHTTPRequestHandler):
    server_version = "rct-telemetry/2.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("[telemetry] " + fmt % args + "\n")

    def _send(self, status: int, body: str, content_type: str) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/metrics"):
            with STATE_LOCK:
                incident = INCIDENTS[STATE["current_index"]]
                try:
                    push_logs(incident)
                except OSError as error:
                    sys.stderr.write(f"[telemetry] loki push failed: {error}\n")
            self._send(200, render_metrics(incident), "text/plain; version=0.0.4")
            return
        if parsed.path.startswith("/control/serve"):
            query = urllib.parse.parse_qs(parsed.query)
            result = serve_incident(query.get("incident_id", [""])[0])
            status = 200 if "error" not in result else 404
            self._send(status, json.dumps(result), "application/json")
            return
        if parsed.path.startswith("/control/status"):
            with STATE_LOCK:
                status = {
                    "event": "telemetry_status",
                    "incidents": len(INCIDENTS),
                    "served_incident": STATE["served_incident"],
                    "anchor_t0_ms": STATE["anchor_t0_ms"],
                    "offset_ms": STATE["offset_ms"],
                }
            self._send(200, json.dumps(status), "application/json")
            return
        if self.path.startswith("/control/corpus"):
            summary = [{"incident_id": incident["incident_id"]}
                       for incident in INCIDENTS]
            self._send(200, json.dumps({"incidents": summary}), "application/json")
            return
        if self.path.startswith("/health"):
            self._send(200, '{"status":"ok"}', "application/json")
            return
        self._send(404, '{"error":"not found"}', "application/json")


def main() -> int:
    print(json.dumps({"event": "telemetry_player_started", "port": PORT,
                      "corpus": str(CORPUS_FILE), "incidents": len(INCIDENTS)}), flush=True)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
