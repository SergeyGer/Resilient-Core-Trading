#!/usr/bin/env python3
"""Start and verify the v1.4.1 recording interfaces (Kafka UI, ClickHouse SQL UI, Grafana).

The demo Compose overlay joins the v1 analytical project so the read-only interfaces connect to the
real broker and journal. The verification performs a clean stop/start, checks each interface and the
provisioned dashboard, and writes a run manifest that correlates the recorded incident with the
interface URLs and pinned image versions.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import common  # noqa: E402

V1 = ROOT / "deploy" / "compose" / "docker-compose.v1.yml"
DEMO = ROOT / "deploy" / "compose" / "docker-compose.demo.yml"
CH_URL = "http://127.0.0.1:8123"
PLAY_URL = CH_URL + "/play"
KAFKA_UI_URL = "http://127.0.0.1:18084/"
GRAFANA_URL = "http://127.0.0.1:18086/"
DASHBOARD_UID = "rct-operator-incident"
DASHBOARD_URL = (GRAFANA_URL + "d/" + DASHBOARD_UID +
                 "/resilient-core-trading-operator-incident?orgId=1&from=now-6h&to=now&kiosk")
TOPIC_URL = (KAFKA_UI_URL + "ui/clusters/rct/all-topics/executions.raw.v1/messages"
             "?page=1&perPage=25&sort=oldest")


def compose(*args: str, timeout: int = 900, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", "compose", "-f", str(V1), "-f", str(DEMO), *args],
                          cwd=str(ROOT), capture_output=True, text=True, timeout=timeout,
                          check=check)


def http_status(url: str, headers: dict[str, str] | None = None,
                timeout: float = 20) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()
    except Exception:  # noqa: BLE001 - the interface may still be starting
        return 0, b""


def wait_status(url: str, timeout: float, headers: dict[str, str] | None = None) -> int:
    deadline = time.monotonic() + timeout
    last = 0
    while time.monotonic() < deadline:
        last, _ = http_status(url, headers=headers, timeout=5)
        if last == 200:
            return last
        time.sleep(0.5)
    return last


def image_of(container: str) -> str:
    result = subprocess.run(["docker", "inspect", "--format", "{{.Config.Image}}", container],
                            capture_output=True, text=True, check=False, timeout=60)
    return (result.stdout or "").strip()


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-restart", action="store_true",
                        help="verify the currently running interfaces instead of a clean start")
    parser.add_argument("--out", default=str(ROOT / "evidence" / "examples" / "v1.4.1" /
                                             "interfaces.json"))
    args = parser.parse_args()
    checks: list[dict] = []
    output: dict = {"schema_version": 1, "git_sha": common.git_sha(),
                    "compose_files": [str(V1.relative_to(ROOT)), str(DEMO.relative_to(ROOT))],
                    "versions": {"kafka_ui": "provectuslabs/kafka-ui:v0.7.2",
                                 "grafana": "grafana/grafana:11.2.2",
                                 "clickhouse": "clickhouse/clickhouse-server:24.8-alpine"},
                    "urls": {"kafka_record_browser": TOPIC_URL, "kafka_ui": KAFKA_UI_URL,
                             "clickhouse_sql_ui": PLAY_URL, "grafana": DASHBOARD_URL},
                    "dashboard_uid": DASHBOARD_UID, "datasource_uid": "journal",
                    "checks": checks}
    try:
        replay = json.loads((ROOT / "deploy" / "demo" / "operator-replay.json").read_text())
        output["incident"] = {"run_id": replay.get("run_id"),
                              "session_id": replay.get("session_id"),
                              "buyer_id": replay.get("buyer_id"),
                              "command_id": replay.get("command_id"),
                              "order_id": replay.get("order_id")}
    except (OSError, json.JSONDecodeError):
        replay = {}
    if not args.no_restart:
        compose("down", "kafka-ui", "grafana", check=False, timeout=300)
        result = compose("up", "-d", "--wait", "kafka-ui", "grafana", check=False,
                         timeout=900)
        checks.append({"id": "clean_start", "status": "PASS" if result.returncode == 0 else "FAIL",
                       "detail": (result.stderr or result.stdout)[-500:]})
    basic = "Basic " + base64.b64encode(b"admin:resilient-local").decode()
    kafka = wait_status(KAFKA_UI_URL, 180)
    checks.append({"id": "kafka_ui", "status": "PASS" if kafka == 200 else "FAIL",
                   "detail": f"HTTP {kafka}"})
    play = wait_status(PLAY_URL, 60)
    checks.append({"id": "clickhouse_sql_ui", "status": "PASS" if play == 200 else "FAIL",
                   "detail": f"HTTP {play}"})
    grafana_health, _ = http_status(GRAFANA_URL + "api/health")
    checks.append({"id": "grafana_health", "status": "PASS" if grafana_health == 200 else "FAIL",
                   "detail": f"HTTP {grafana_health}"})
    dashboard_status, dashboard_body = http_status(
        GRAFANA_URL + "api/dashboards/uid/" + DASHBOARD_UID, headers={"Authorization": basic})
    checks.append({"id": "dashboard_provisioned",
                   "status": "PASS" if dashboard_status == 200 else "FAIL",
                   "detail": f"HTTP {dashboard_status} bytes {len(dashboard_body)}"})
    datasource_status, _ = http_status(GRAFANA_URL + "api/datasources/uid/journal",
                                       headers={"Authorization": basic})
    checks.append({"id": "datasource_provisioned",
                   "status": "PASS" if datasource_status == 200 else "FAIL",
                   "detail": f"HTTP {datasource_status}"})
    output["versions"]["kafka_ui_image"] = image_of("rct-kafka-ui")
    output["versions"]["grafana_image"] = image_of("rct-grafana")
    screenshots = ROOT / "evidence" / "examples" / "v1.4.1"
    output["screenshots"] = {}
    for name, path in (("kafka_record_browser", screenshots / "interface-kafka.png"),
                       ("clickhouse_sql_ui", screenshots / "interface-clickhouse.png"),
                       ("grafana", screenshots / "interface-grafana.png")):
        if path.exists():
            output["screenshots"][name] = {"path": str(path.relative_to(ROOT)),
                                           "sha256": sha256(path)}
    output["queries"] = {
        "clickhouse_reconciliation":
            "SELECT (SELECT count() FROM rct.executions_raw WHERE session_id='fx1') AS raw_deliveries, "
            "(SELECT uniqExact(execution_id) FROM rct.executions_raw WHERE session_id='fx1') AS "
            "unique_fills, (SELECT turnover_usd_cents FROM rct.turnover FINAL WHERE session_id='fx1') "
            "AS turnover_cents, (SELECT utilization_bps FROM rct.turnover FINAL WHERE "
            "session_id='fx1') AS utilization_bps",
        "grafana_leadership":
            "SELECT observed_at, kind, owner, epoch, role, label FROM journal_leadership "
            "WHERE session_id='fx1' ORDER BY observed_at",
    }
    output["verdict"] = "PASS" if all(item["status"] == "PASS" for item in checks) else "FAIL"
    target = Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(output, indent=2) + "\n")
    print(json.dumps(output, indent=2)[:2500])
    print(f"evidence: {target}")
    print(f"verdict: {output['verdict']}")
    return 0 if output["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
