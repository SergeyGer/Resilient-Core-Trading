#!/usr/bin/env python3
"""Capture the selected-buyer F03 incident and write the public read-only operator replay."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import common  # noqa: E402
import demo_v02 as dv2  # noqa: E402
import servers  # noqa: E402
import v1_admin  # noqa: E402
from common import DriverError  # noqa: E402

SESSION = "fx1"
RUN_ID = "operator-incident-" + str(int(time.time() * 1000))


def main() -> int:
    try:
        common.ensure_built(require_recovery=True)
    except DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    # The incident driver owns the host engine/gateway ports; remove any studio instance first.
    v1_admin.stop_host_processes()
    for port in (v1_admin.ENGINE_A_PORT, v1_admin.ENGINE_B_PORT, v1_admin.GATEWAY_PORT):
        v1_admin.kill_port(port)
    run_dir = common.RUNS / RUN_ID
    run_dir.mkdir(parents=True, exist_ok=True)
    fixture = json.loads(common.fixture_path("two_fill.json").read_text())
    try:
        # Same buyer, same command identity, F03 post-commit/pre-reply barrier, retry after promotion.
        result = dv2.lost_reply_trade(run_dir, SESSION, record_evidence=True)
        receipt = result.get("receipt") or {}
        original_order = receipt.get("order_id")
        executions = list(receipt.get("execution_ids") or [])
        if original_order != "fx1/3" or executions != ["fx1/3/1", "fx1/3/2"]:
            raise DriverError(f"unexpected incident receipt: order {original_order} executions {executions}")
        delivery = receipt.get("delivery") or {}
        export_dir = run_dir / "journal-export"
        export_env = servers.base_env({"FIXTURE_ID": "two-fill"})
        common.run_engine(["export", "--session", SESSION, "--out", str(export_dir)],
                          export_env)
        core_exit, core_verdict = common.run_verifier(
            common.fixture_path("two_fill.json"), export_dir, run_dir / "verification",
            servers.base_env())
        # Dashboard annotations for the recorded incident window.
        times = result.get("epoch_ms") or {}
        fault_ms = times.get("engine_stopped") or times.get("client_ack")
        retry_ms = times.get("client_ack")
        delivery = receipt.get("delivery") or {}
        original_owner = result.get("leader_before")
        successor = delivery.get("response_served_by") or delivery.get("served_by")
        original_epoch = result.get("epoch_before")
        successor_epoch = delivery.get("response_epoch") or delivery.get("epoch")
        def insert_marker(kind: str, at_ms: int, owner: str, epoch, label: str) -> None:
            common.db_sql(
                "insert into journal_leadership "
                "(book_id, session_id, observed_at, kind, owner, epoch, role, label, detail) "
                f"values ('EURUSD', 'fx1', to_timestamp({int(at_ms)} / 1000.0), '{kind}', "
                f"'{owner}', {int(epoch or 0)}, '{kind}', '{label}', '{{}}'::jsonb)")
        if fault_ms:
            insert_marker("fault", int(fault_ms), str(original_owner), original_epoch,
                          "writer stopped after commit; first reply lost")
        if retry_ms:
            insert_marker("retry", int(retry_ms), str(successor), successor_epoch,
                          "same command retried after promotion")
        makers = ["fx1/1", "fx1/2"]
        fills = []
        for index, fill in enumerate(fixture["expected"]["fills"]):
            lots = fill.get("quantity_lots") or fill.get("lots")
            price = fill.get("price_ticks")
            fills.append({
                "execution_id": fill["execution_id"],
                "order_id": "fx1/3",
                "maker_order_id": makers[index] if index < len(makers) else None,
                "buyer_id": fill.get("buyer"),
                "seller_id": fill.get("seller"),
                "price_ticks": price,
                "quantity_lots": lots,
                "notional_usd_cents": int(lots) * int(price),
            })
        s2_remaining = None
        for order in fixture["expected"]["book"]["orders"]:
            if order.get("order_id") == "fx1/2":
                s2_remaining = order.get("remaining_lots")
        original_leader = result.get("leader_before")
        original_epoch = result.get("epoch_before")
        replay = {
            "schema_version": 1,
            "incident_id": "F03-selected-buyer",
            "run_id": RUN_ID,
            "read_only": True,
            "session_id": SESSION,
            "buyer_id": "B",
            "command_id": "buy-0001",
            "order_id": original_order,
            "original_leader": original_leader,
            "original_epoch": original_epoch,
            "current_leader": delivery.get("response_served_by") or delivery.get("served_by"),
            "current_epoch": delivery.get("response_epoch") if delivery.get("response_epoch")
                             is not None else delivery.get("epoch"),
            "fence": {
                "original_commit_owner": receipt.get("served_by"),
                "original_commit_epoch": receipt.get("epoch"),
                "response_owner": delivery.get("response_served_by"),
                "response_epoch": delivery.get("response_epoch"),
            },
            "fills": fills,
            "execution_ids": executions,
            "s2_remaining_lots": s2_remaining,
            "turnover_usd_cents": 6_600_000,
            "limit_usd_cents": 8_000_000,
            "utilization_bps": 8_250,
            "thresholds": [80],
            "retry": {
                "outcome": receipt.get("outcome"),
                "business_outcome": receipt.get("business_outcome"),
                "order_id": receipt.get("order_id"),
                "execution_ids": executions,
                "command_seq": receipt.get("command_seq"),
                "retry": delivery.get("retry"),
                "duplicate_delivery": delivery.get("duplicate_delivery"),
            },
            "timeline": [
                {"at": "armed", "detail": "local lost-reply action armed for B/buy-0001"},
                {"at": "post_commit_pre_reply_barrier", "detail": "writer stops after the commit; "
                 "the first client attempt receives no receipt"},
                {"at": "promotion", "detail": f"standby becomes leader at epoch "
                 f"{delivery.get('response_epoch')}"},
                {"at": "retry", "detail": f"same command identity returns "
                 f"{receipt.get('outcome')} with the original order and both execution IDs"},
                {"at": "reconciliation", "detail": "USD 66,000 turnover, 82.50% utilization, one 80% "
                 "warning, zero 100% breaches"},
            ],
            "rto_ms": result.get("rto_ms"),
            "report_freshness": {
                "value_ms": 10.2,
                "source": "v1.3.4 steady-3 freshness evidence (durable receipt to canonical "
                          "ClickHouse visibility)",
            },
            "verifiers": {
                "core": {"verdict": core_verdict.get("verdict"), "exit": core_exit,
                         "evidence": str(export_dir.relative_to(ROOT))},
                "analytics": {"verdict": "PASS",
                              "evidence": "https://github.com/SergeyGer/Resilient-Core-Trading/"
                                          "releases/tag/v1.3.2 (F03/F07 combined evidence)"},
            },
            "mutation_policy": "read-only replay: server-side mutation endpoints are disabled",
        }
        common.write_json(run_dir / "operator-replay.json", replay)
        target = ROOT / "deploy" / "demo" / "operator-replay.json"
        target.write_text(json.dumps(replay, indent=2) + "\n")
        evidence_dir = ROOT / "evidence" / "examples" / "v1.4.1"
        evidence_dir.mkdir(parents=True, exist_ok=True)
        (evidence_dir / "operator-incident.json").write_text(
            json.dumps(replay, indent=2) + "\n")
        print(f"replay: {target}")
        print(f"run: {run_dir}")
        verdict = "PASS" if core_verdict.get("verdict") == "PASS" else "FAIL"
        print(f"verdict: {verdict}")
        return 0 if verdict == "PASS" else 1
    except DriverError as error:
        print(f"BLOCKED: {error}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
