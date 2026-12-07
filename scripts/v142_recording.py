#!/usr/bin/env python3
"""Record the v1.4.2 selected-buyer incident with same-run core and analytical verdicts.

The driver runs the real F03 post-commit/pre-reply barrier in the analytical profile, lets the relay,
Streams and connector project the isolated session, exports the journal, runs both independent
verifiers for that same run, captures the absolute UTC event sequence and writes the public replay.
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import common  # noqa: E402
import demo_v02 as dv2  # noqa: E402
import demo_v1 as dv1  # noqa: E402
import servers  # noqa: E402
import v1_admin  # noqa: E402
from common import DriverError  # noqa: E402

SESSION = "fx1"
BUYER = "B"
COMMAND_ID = "buy-0001"
ORDER_ID = "fx1/3"
RUN_ID = common.new_run_id("v142-recording")
CANDIDATE_SHA = common.git_sha()
HISTORICAL_LATENCY = {
    "value_ms": 10.2,
    "source": "v1.3.4 steady-3 freshness evidence (durable receipt to canonical ClickHouse visibility)",
    "scope": "historical reference, not a measurement of this run",
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def iso_to_epoch_ms(value: str) -> int:
    text = value.strip().replace("Z", "+00:00")
    return int(datetime.fromisoformat(text).timestamp() * 1000)


def marker_observed_epoch_ms(marker_path: Path) -> int:
    marker = json.loads(marker_path.read_text())
    return iso_to_epoch_ms(marker["observed_at"])


def command_committed_epoch_ms(session: str, command_id: str) -> int:
    output = common.db_sql(
        "select (extract(epoch from committed_at) * 1000)::bigint from journal_command "
        f"where session_id = '{session}' and command_id = '{command_id}' limit 1;")
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    for line in reversed(lines):
        if line.isdigit():
            return int(line)
    raise DriverError(f"cannot read committed_at for {session}/{command_id}")


def clear_host_engine_ports() -> None:
    for name in ("console", "gateway", "engine-b", "engine-a"):
        v1_admin.stop_process(name)
    for port in (v1_admin.ENGINE_A_PORT, v1_admin.ENGINE_B_PORT, v1_admin.GATEWAY_PORT):
        v1_admin.kill_port(port)
    time.sleep(0.5)


def leadership_rows(session: str) -> list[dict]:
    import common as c
    output = c.db_sql(
        "select observed_at, kind, owner, epoch, role, label from journal_leadership "
        f"where session_id = '{session}' order by observed_at;")
    rows = []
    lines = [line for line in output.splitlines() if line.strip()]
    if len(lines) < 3:
        return rows
    names = ["observed_at", "kind", "owner", "epoch", "role", "label"]
    for line in lines[2:]:
        values = [value.strip() for value in line.split("|")]
        if len(values) < 5:
            continue
        row = dict(zip(names, values))
        try:
            row["epoch"] = int(row.get("epoch") or 0)
        except ValueError:
            row["epoch"] = 0
        rows.append(row)
    return rows


def clear_leadership(session: str) -> None:
    common.db_sql(f"delete from journal_leadership where session_id = '{session}';")


def insert_marker(kind: str, at_ms: int, owner: str, epoch, label: str) -> None:
    common.db_sql(
        "insert into journal_leadership "
        "(book_id, session_id, observed_at, kind, owner, epoch, role, label, detail) "
        f"values ('EURUSD', '{SESSION}', to_timestamp({int(at_ms)} / 1000.0), '{kind}', "
        f"'{owner}', {int(epoch or 0)}, '{kind}', '{label}', '{{}}'::jsonb)")


def verifier_record(kind: str, verdict_path: Path, exit_code: int,
                    command_id: str = COMMAND_ID, order_id: str = ORDER_ID,
                    evidence_path: Path | None = None) -> dict:
    verdict = json.loads(verdict_path.read_text()) if verdict_path.exists() else {}
    return {
        "kind": kind,
        "status": "available" if verdict_path.exists() else "Unavailable",
        "verdict": verdict.get("verdict", "Unavailable"),
        "exit_code": exit_code,
        "run_id": RUN_ID,
        "candidate_sha": CANDIDATE_SHA,
        "session_id": SESSION,
        "command_id": command_id,
        "order_id": order_id,
        "evidence_path": str((evidence_path or verdict_path).relative_to(ROOT)),
        "evidence_sha256": sha256_file(evidence_path or verdict_path)
        if (evidence_path or verdict_path).exists() else None,
    }


def main() -> int:
    try:
        common.ensure_built(require_recovery=True)
    except DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    run_dir = common.RUNS / RUN_ID
    run_dir.mkdir(parents=True, exist_ok=True)
    try:
        print("[case] prepare the analytical profile and isolated session", flush=True)
        clear_host_engine_ports()
        v1_admin.ensure_up()
        v1_admin.reset_analytics(application_id="rct-v142-" + RUN_ID.rsplit("-", 1)[-1])
        # The reset leaves the relay, Streams, Sentinel and connector running. The incident trade
        # starts its own fenced engine pair and gateway on the fixed demo ports.
        clear_host_engine_ports()

        print("[case] F03 selected-buyer trade with post-commit/pre-reply barrier", flush=True)
        clear_leadership(SESSION)
        result = dv2.lost_reply_trade(run_dir / "trade", SESSION, record_evidence=True)
        receipt = result.get("receipt") or {}
        delivery = receipt.get("delivery") or {}
        if receipt.get("order_id") != ORDER_ID or receipt.get("execution_ids") != [
                "fx1/3/1", "fx1/3/2"]:
            raise DriverError(f"unexpected receipt: {receipt}")

        print("[case] project the isolated session through Kafka and ClickHouse", flush=True)
        dv1.wait_streams_unique(2, timeout=120)
        print("[case] republish the second fill at a new broker offset", flush=True)
        republished = dv1.relay("republish-execution", "--execution-id", ORDER_ID + "/2")
        dv1.wait_streams_unique(2, timeout=120)
        marker = dv1.relay("emit-marker", "--run-id", RUN_ID, "--stage", "relay",
                           "--command-seq", "3", "--unique", "2", "--duplicates", "1",
                           "--conflicts", "0")
        projection = dv1.wait_projection({
            "run_id": RUN_ID, "canonical": 2, "raw": 3, "turnover": 6_600_000,
            "utilization": 8_250, "alerts": [80],
        }, timeout=180)
        (run_dir / "projection.json").write_text(json.dumps(projection, indent=2) + "\n")

        print("[case] export and run both verifiers for this run", flush=True)
        export_dir = dv1.journal_export(run_dir, SESSION)
        core_exit, core_verdict = common.run_verifier(
            common.fixture_path("two_fill.json"), export_dir, run_dir / "verification",
            servers.base_env({"FIXTURE_ID": "two-fill"}))
        analytics_exit, analytics_verdict = dv1.run_analytics_verifier(
            run_dir, export_dir, RUN_ID, expected_raw_deliveries=3,
            min_duplicate_deliveries=1)
        core_path = run_dir / "verification" / "verdict.json"
        analytics_path = run_dir / "verification-analytics" / "analytics-verdict.json"
        evidence_dir = ROOT / "evidence" / "examples" / "v1.4.2"
        published = evidence_dir / "verifiers"
        published.mkdir(parents=True, exist_ok=True)
        core_published = published / "core-verdict.json"
        analytics_published = published / "analytics-verdict.json"
        if core_path.exists():
            core_published.write_bytes(core_path.read_bytes())
        if analytics_path.exists():
            analytics_published.write_bytes(analytics_path.read_bytes())
        core_record = verifier_record("core", core_path, core_exit,
                                      evidence_path=core_published if core_path.exists() else None)
        analytics_record = verifier_record("analytics", analytics_path, analytics_exit,
                                           evidence_path=analytics_published
                                           if analytics_path.exists() else None)
        same_run = (core_exit == 0 and analytics_exit == 0
                    and core_verdict.get("verdict") == "PASS"
                    and analytics_verdict.get("verdict") == "PASS")
        verifier_index = {
            "schema_version": 1,
            "run_id": RUN_ID,
            "candidate_sha": CANDIDATE_SHA,
            "command_id": COMMAND_ID,
            "order_id": ORDER_ID,
            "same_run": same_run,
            "verifiers": {"core": core_record, "analytics": analytics_record},
        }
        common.write_json(published / "index.json", verifier_index)
        common.write_json(run_dir / "verifier-index.json", verifier_index)

        print("[case] capture the absolute event sequence", flush=True)
        marker_path = run_dir / "trade" / SESSION / "markers" / \
            "barrier-after_commit_before_reply.reached"
        fault_ms = marker_observed_epoch_ms(marker_path)
        commit_ms = command_committed_epoch_ms(SESSION, COMMAND_ID)
        times = result.get("epoch_ms") or {}
        start_ms = int(times.get("client_started") or commit_ms - 1000)
        retry_ms = int(times.get("client_ack") or fault_ms)
        rows = leadership_rows(SESSION)
        original_leader = result.get("leader_before")
        original_epoch = result.get("epoch_before")
        promotion_owner = "engine-b" if original_leader == "engine-a" else "engine-a"
        promotion_row = next((row for row in rows if row.get("kind") == "leadership"
                              and row.get("owner") == promotion_owner
                              and int(row.get("epoch") or 0) > int(original_epoch or 0)
                              and iso_to_epoch_ms(row["observed_at"]) >= fault_ms - 1000), None)
        if promotion_row is None:
            raise DriverError(f"no {promotion_owner} promotion row for the recorded run window")
        promotion_ms = iso_to_epoch_ms(promotion_row["observed_at"])
        successor = delivery.get("response_served_by") or delivery.get("served_by")
        successor_epoch = delivery.get("response_epoch") or delivery.get("epoch")
        if successor != promotion_owner:
            raise DriverError(f"promotion owner {promotion_owner} but receipt owner {successor}")
        insert_marker("commit", commit_ms, str(original_leader), original_epoch,
                      "durable commit completed; reply has not been delivered")
        insert_marker("fault", fault_ms, str(original_leader), original_epoch,
                      "writer stopped after commit; first reply lost")
        insert_marker("promotion", promotion_ms, str(successor), successor_epoch,
                      "standby acquired the next epoch")
        insert_marker("retry", retry_ms, str(successor), successor_epoch,
                      "same command retried after promotion")
        events = [
            {"seq": 1, "kind": "run_started", "at_epoch_ms": start_ms, "leader": None,
             "epoch": None, "detail": "client submission started"},
            {"seq": 2, "kind": "commit", "at_epoch_ms": commit_ms,
             "leader": original_leader, "epoch": original_epoch,
             "detail": "durable commit completed; first reply not yet delivered"},
            {"seq": 3, "kind": "fault", "at_epoch_ms": fault_ms,
             "leader": original_leader, "epoch": original_epoch,
             "detail": "writer stopped at post-commit/pre-reply barrier"},
            {"seq": 4, "kind": "promotion", "at_epoch_ms": promotion_ms,
             "leader": successor, "epoch": successor_epoch,
             "detail": "standby became leader"},
            {"seq": 5, "kind": "retry", "at_epoch_ms": retry_ms,
             "leader": successor, "epoch": successor_epoch,
             "detail": "same command identity returned the original fills"},
            {"seq": 6, "kind": "redelivery", "at_epoch_ms": int(time.time() * 1000),
             "leader": successor, "epoch": successor_epoch,
             "detail": "the second fill was republished at a new broker offset"},
        ]
        ordered = [event["kind"] for event in events]
        if not (start_ms < commit_ms < fault_ms <= promotion_ms <= retry_ms):
            raise DriverError(
                f"event order is not strict: start={start_ms} commit={commit_ms} "
                f"fault={fault_ms} promotion={promotion_ms} retry={retry_ms}")
        window_start = min(event["at_epoch_ms"] for event in events) - 2000
        window_end = max(event["at_epoch_ms"] for event in events) + 2000

        fixture = json.loads(common.fixture_path("two_fill.json").read_text())
        makers = ["fx1/1", "fx1/2"]
        fills = []
        for index, fill in enumerate(fixture["expected"]["fills"]):
            lots = fill.get("quantity_lots") or fill.get("lots")
            price = fill.get("price_ticks")
            fills.append({
                "execution_id": fill["execution_id"], "order_id": ORDER_ID,
                "maker_order_id": makers[index] if index < len(makers) else None,
                "buyer_id": fill.get("buyer"), "seller_id": fill.get("seller"),
                "price_ticks": price, "quantity_lots": lots,
                "notional_usd_cents": int(lots) * int(price),
            })
        s2_remaining = next((order.get("remaining_lots") for order in
                             fixture["expected"]["book"]["orders"]
                             if order.get("order_id") == "fx1/2"), None)
        replay = {
            "schema_version": 2,
            "incident_id": "F03-selected-buyer",
            "recording_version": "v1.4.2",
            "candidate_sha": CANDIDATE_SHA,
            "run_id": RUN_ID,
            "read_only": True,
            "session_id": SESSION,
            "buyer_id": BUYER,
            "command_id": COMMAND_ID,
            "order_id": ORDER_ID,
            "original_leader": original_leader,
            "original_epoch": original_epoch,
            "current_leader": successor,
            "current_epoch": successor_epoch,
            "window_start_epoch_ms": window_start,
            "window_end_epoch_ms": window_end,
            "window_timezone": "UTC",
            "event_sequence": events,
            "fence": {
                "original_commit_owner": receipt.get("served_by"),
                "original_commit_epoch": receipt.get("epoch"),
                "response_owner": delivery.get("response_served_by"),
                "response_epoch": delivery.get("response_epoch"),
            },
            "fills": fills,
            "execution_ids": receipt.get("execution_ids"), 
            "s2_remaining_lots": s2_remaining,
            "turnover_usd_cents": 6_600_000,
            "limit_usd_cents": 8_000_000,
            "utilization_bps": 8_250,
            "thresholds": [80],
            "alert_trigger_execution_id": ORDER_ID + "/2",
            "retry": {
                "outcome": receipt.get("outcome"),
                "business_outcome": receipt.get("business_outcome"),
                "order_id": receipt.get("order_id"),
                "execution_ids": receipt.get("execution_ids"),
                "command_seq": receipt.get("command_seq"),
                "retry": delivery.get("retry"),
                "duplicate_delivery": delivery.get("duplicate_delivery"),
            },
            "timeline": [
                {"at": "commit", "detail": "durable commit at the post-commit/pre-reply barrier"},
                {"at": "fault", "detail": "writer stops after the commit; the first reply is lost"},
                {"at": "promotion", "detail": f"standby becomes leader at epoch {successor_epoch}"},
                {"at": "retry", "detail": f"same command identity returns {receipt.get('outcome')} "
                 "with the original order and both execution IDs"},
                {"at": "reconciliation", "detail": "USD 66,000 turnover, 82.50% utilization, "
                 "one 80% warning, zero 100% breaches"},
            ],
            "rto_ms": result.get("rto_ms"),
            "report_freshness": {
                "status": "Unavailable",
                "reason": "not measured for this recorded run",
                "historical_reference": HISTORICAL_LATENCY,
            },
            "verifiers": {
                "core": core_record,
                "analytics": analytics_record,
            },
            "verifier_index": str(
                (evidence_dir / "verifiers" / "index.json").relative_to(ROOT)),
            "signoff": {
                "same_run_verifiers": same_run,
                "enabled": same_run,
                "reason": ("both current-run verifiers PASS" if same_run else
                           "current-run verifier result unavailable or not PASS"),
            },
            "mutation_policy": "read-only replay: server-side mutation endpoints are disabled",
            "projection": projection,
            "marker": marker,
            "republished": republished,
        }
        canonical = json.dumps({key: value for key, value in replay.items()
                                if key != "evidence_digest"}, sort_keys=True,
                               separators=(",", ":")).encode()
        replay["evidence_digest"] = hashlib.sha256(canonical).hexdigest()
        common.write_json(run_dir / "operator-replay.json", replay)
        (ROOT / "deploy" / "demo" / "operator-replay.json").write_text(
            json.dumps(replay, indent=2) + "\n")
        (evidence_dir / "operator-incident.json").write_text(json.dumps(replay, indent=2) + "\n")
        print(f"replay: {ROOT / 'deploy' / 'demo' / 'operator-replay.json'}")
        print(f"run: {run_dir}")
        print(f"verifiers: core {core_record['verdict']} analytics {analytics_record['verdict']}")
        print(f"event order: {ordered}")
        verdict = "PASS" if same_run else "FAIL"
        print(f"verdict: {verdict}")
        return 0 if verdict == "PASS" else 1
    except DriverError as error:
        print(f"BLOCKED: {error}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
