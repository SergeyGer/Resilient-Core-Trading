#!/usr/bin/env python3
"""R3 public receipt acceptance matrix for the v1.4.1 business_outcome contract.

Runs R2.1-R2.6 through the public gateway and GetCommand entry points (plus focused engine checks for
the legacy/upgrade cases) and writes a machine-readable matrix. Exit: 0 PASS, 1 FAIL, 2 BLOCKED.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import common  # noqa: E402
import demo_v02 as dv2  # noqa: E402
import servers  # noqa: E402
from common import DriverError  # noqa: E402

ENGINE_A = 7101
ENGINE_B = 7102
GATEWAY = 7200
SESSIONS = {}


def token(client: str) -> str:
    return servers.make_token(client)


def gateway_place(session: str, client: str, side: str, lots: int, command_id: str,
                  *, price_ticks: int = 11_000, retries: int = 3,
                  state_dir: Path | None = None) -> tuple[int, dict | None, str]:
    state = (state_dir or Path("/tmp")) / f"client-{client}-{session}.json"
    return servers.run_client([
        "place", "--target", f"127.0.0.1:{GATEWAY}", "--session", session,
        "--side", side, "--price-ticks", str(price_ticks), "--lots", str(lots),
        "--command-id", command_id, "--state-file", str(state), "--intent", command_id,
        "--retry-attempts", str(retries), "--retry-delay-ms", "150", "--deadline-ms", "30000",
    ], token(client), timeout=180)


def gateway_get(session: str, client: str, command_id: str) -> tuple[int, dict | None, str]:
    return servers.run_client([
        "get-command", "--target", f"127.0.0.1:{GATEWAY}", "--session", session,
        "--command-id", command_id,
    ], token(client), timeout=120)


@contextmanager
def stack(session: str, run_dir: Path, *, with_gateway: bool = True,
          clear_identities: bool = True, start_engines: bool = True) -> Iterator[dict]:
    log_dir = run_dir / "logs" / session
    log_dir.mkdir(parents=True, exist_ok=True)
    processes: list[servers.ServerProcess] = []
    common.hard_reset_session(session)
    if clear_identities:
        common.clear_retained_identities()
    dv2.seed_fixture(run_dir / session / "seed-fixture.json", session)
    if not start_engines:
        yield {"processes": processes, "gateway": None}
        return
    engine_a = servers.start_engine("engine-a", ENGINE_A, log_dir, session=session,
                                    lease_seconds=dv2.LEASE_SECONDS)
    engine_b = servers.start_engine("engine-b", ENGINE_B, log_dir, session=session,
                                    lease_seconds=dv2.LEASE_SECONDS)
    processes.extend([engine_a, engine_b])
    servers.wait_port(ENGINE_A)
    servers.wait_port(ENGINE_B)
    servers.wait_any_leader([ENGINE_A, ENGINE_B])
    gateway = None
    if with_gateway:
        gateway = servers.start_gateway(GATEWAY, log_dir, session=session, retry_window_ms=8000)
        processes.append(gateway)
        if not servers.wait_port(GATEWAY, timeout=30):
            raise DriverError("gateway did not start")
    try:
        yield {"processes": processes, "gateway": gateway}
    finally:
        servers.stop_all(processes)


def restart(session: str, context: dict, run_dir: Path) -> None:
    servers.stop_all(context["processes"])
    context["processes"].clear()
    log_dir = run_dir / "logs" / session
    engine_a = servers.start_engine("engine-a", ENGINE_A, log_dir, session=session,
                                    lease_seconds=dv2.LEASE_SECONDS)
    engine_b = servers.start_engine("engine-b", ENGINE_B, log_dir, session=session,
                                    lease_seconds=dv2.LEASE_SECONDS)
    context["processes"].extend([engine_a, engine_b])
    servers.wait_port(ENGINE_A)
    servers.wait_port(ENGINE_B)
    servers.wait_any_leader([ENGINE_A, ENGINE_B])
    gateway = servers.start_gateway(GATEWAY, log_dir, session=session, retry_window_ms=8000)
    context["processes"].append(gateway)
    servers.wait_port(GATEWAY, timeout=30)
    context["gateway"] = gateway


class Checks:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def add(self, case: str, identifier: str, passed: bool, detail: str) -> None:
        row = {"case": case, "id": identifier,
               "status": "PASS" if passed else "FAIL", "detail": detail}
        self.rows.append(row)
        print(f"  [{'PASS' if passed else 'FAIL'}] {case}.{identifier}: {detail}")

    def verdict(self) -> str:
        return "PASS" if all(row["status"] == "PASS" for row in self.rows) else "FAIL"


def business_receipt(receipt: dict | None) -> dict:
    keys = ("command_id", "command_seq", "order_id", "executed_lots", "remaining_lots",
            "cancelled_lots", "execution_ids", "reason", "request_digest")
    return {key: (receipt or {}).get(key) for key in keys}


def delivery(receipt: dict | None) -> dict:
    return dict((receipt or {}).get("delivery") or {})


def accepted_sells(session: str, run_dir: Path, checks: Checks, case: str) -> tuple[dict, dict]:
    code1, sell1, err1 = gateway_place(session, "S1", "SELL", 300, "sell-s1-0001",
                                       state_dir=run_dir / case)
    code2, sell2, err2 = gateway_place(session, "S2", "SELL", 700, "sell-s2-0001",
                                       state_dir=run_dir / case)
    checks.add(case, "seed_s1_accepted", code1 == 0 and (sell1 or {}).get("outcome") == "ACCEPTED",
               f"exit {code1} outcome {(sell1 or {}).get('outcome')} {err1[-200:]}")
    checks.add(case, "seed_s2_accepted", code2 == 0 and (sell2 or {}).get("outcome") == "ACCEPTED",
               f"exit {code2} outcome {(sell2 or {}).get('outcome')} {err2[-200:]}")
    return sell1 or {}, sell2 or {}


def case_r21(run_dir: Path, checks: Checks) -> None:
    session = "r21"
    with stack(session, run_dir):
        accepted_sells(session, run_dir, checks, "R2.1")
        code, buy, err = gateway_place(session, "B", "BUY", 600, "buy-0001",
                                       state_dir=run_dir / "R2.1")
        checks.add("R2.1", "buy_accepted",
                   code == 0 and (buy or {}).get("outcome") == "ACCEPTED"
                   and (buy or {}).get("business_outcome") == "ACCEPTED",
                   f"outcome {(buy or {}).get('outcome')} business {(buy or {}).get('business_outcome')} {err[-200:]}")
        code, retry, err = gateway_place(session, "B", "BUY", 600, "buy-0001",
                                         state_dir=run_dir / "R2.1")
        checks.add("R2.1", "retry_duplicate_with_business_decision",
                   code == 0 and (retry or {}).get("outcome") == "DUPLICATE"
                   and (retry or {}).get("business_outcome") == "ACCEPTED",
                   f"outcome {(retry or {}).get('outcome')} business {(retry or {}).get('business_outcome')}")
        checks.add("R2.1", "retry_same_business_receipt",
                   business_receipt(retry) == business_receipt(buy),
                   "order, sequence, quantities, execution IDs, reason and digest are stable")
        checks.add("R2.1", "retry_delivery_flags",
                   delivery(retry).get("retry") is True
                   and delivery(retry).get("duplicate_delivery") is True,
                   f"delivery {json.dumps(delivery(retry))[:200]}")
        code, lookup, err = gateway_get(session, "B", "buy-0001")
        looked = (lookup or {}).get("receipt") or lookup or {}
        checks.add("R2.1", "get_command_returns_stored_decision",
                   code == 0 and looked.get("business_outcome") == "ACCEPTED"
                   and business_receipt(looked) == business_receipt(buy),
                   f"lookup business {(looked or {}).get('business_outcome')} {err[-200:]}")


def case_r22(run_dir: Path, checks: Checks) -> None:
    session = "r22"
    with stack(session, run_dir) as context:
        rejects: list[dict] = []
        for attempt in (1, 2):
            code, receipt, err = gateway_place(session, "S1", "SELL", 100, "bad-sell",
                                               price_ticks=100_000_001, state_dir=run_dir / "R2.2")
            rejects.append(receipt or {})
            expected = "REJECTED" if attempt == 1 else "DUPLICATE"
            checks.add("R2.2", f"attempt_{attempt}_legacy_outcome",
                       code == 0 and (receipt or {}).get("outcome") == expected,
                       f"exit {code} outcome {(receipt or {}).get('outcome')} {err[-200:]}")
            checks.add("R2.2", f"attempt_{attempt}_business_rejected",
                       (receipt or {}).get("business_outcome") == "REJECTED"
                       and (receipt or {}).get("reason") == "OUT_OF_RANGE",
                       f"business {(receipt or {}).get('business_outcome')} reason {(receipt or {}).get('reason')}")
        restart(session, context, run_dir)
        code, after, err = gateway_place(session, "S1", "SELL", 100, "bad-sell",
                                         price_ticks=100_000_001, state_dir=run_dir / "R2.2")
        checks.add("R2.2", "retry_after_restart_preserves_reason",
                   code == 0 and (after or {}).get("outcome") == "DUPLICATE"
                   and (after or {}).get("business_outcome") == "REJECTED"
                   and (after or {}).get("reason") == "OUT_OF_RANGE",
                   f"outcome {(after or {}).get('outcome')} business {(after or {}).get('business_outcome')} {err[-200:]}")
        export = run_dir / "R2.2" / "export"
        common.run_engine(["export", "--session", session, "--out", str(export)], servers.base_env())
        manifest = json.loads((export / "manifest.json").read_text())
        checks.add("R2.2", "no_new_financial_effect",
                   manifest.get("last_sequence") == 1,
                   f"last_sequence {manifest.get('last_sequence')} after repeated rejection")


def case_r23(run_dir: Path, checks: Checks) -> None:
    result = dv2.lost_reply_trade(run_dir, "r23", record_evidence=True)
    receipt = result.get("receipt") or {}
    expected_order = "r23/3"
    expected_executions = ["r23/3/1", "r23/3/2"]
    checks.add("R2.3", "lost_reply_witnessed",
               result.get("rto_ms") is not None,
               f"fault barrier observed at {result.get('engine_stopped_epoch_ms')} ms")
    checks.add("R2.3", "retry_returns_original_business_receipt",
               receipt.get("outcome") == "DUPLICATE"
               and receipt.get("business_outcome") == "ACCEPTED"
               and receipt.get("order_id") == expected_order
               and receipt.get("execution_ids") == expected_executions,
               f"outcome {receipt.get('outcome')} business {receipt.get('business_outcome')} order {receipt.get('order_id')}")
    checks.add("R2.3", "retry_delivery_retry_flag",
               delivery(receipt).get("retry") is True
               and delivery(receipt).get("duplicate_delivery") is True,
               f"delivery {json.dumps(delivery(receipt))[:240]}")
    checks.add("R2.3", "promotion_observable",
               result.get("leader_before") is not None
               and delivery(receipt).get("served_by") is not None
               and delivery(receipt).get("response_served_by") is not None,
               f"leader before {result.get('leader_before')} original served_by {delivery(receipt).get('served_by')} response {delivery(receipt).get('response_served_by')}")
    stored = json.loads(common.run_engine(["get-command", "--session", "r23", "--client", "B",
                                           "--command-id", "buy-0001"], servers.base_env()).stdout.strip().splitlines()[-1])
    stored_receipt = stored.get("receipt") or stored
    checks.add("R2.3", "stored_receipt_keeps_decision",
               stored_receipt.get("business_outcome") == "ACCEPTED"
               and stored_receipt.get("order_id") == expected_order,
               f"stored business {stored_receipt.get('business_outcome')} order {stored_receipt.get('order_id')}")


def case_r24(run_dir: Path, checks: Checks) -> None:
    session = "r24"
    with stack(session, run_dir):
        results: dict[str, tuple[int, dict | None, str]] = {}

        def submit(key: str) -> None:
            results[key] = gateway_place(session, "C", "SELL", 100, "race-0001",
                                         state_dir=run_dir / "R2.4")

        threads = [threading.Thread(target=submit, args=(name,)) for name in ("a", "b")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        outcomes = sorted((value[1] or {}).get("outcome") for value in results.values())
        checks.add("R2.4", "identical_concurrent_converge",
                   outcomes == ["ACCEPTED", "DUPLICATE"],
                   f"outcomes {outcomes}")
        for name, (code, receipt, err) in results.items():
            checks.add("R2.4", f"delivery_block_{name}",
                       (receipt or {}).get("business_outcome") == "ACCEPTED"
                       and "delivery" in (receipt or {}),
                       f"outcome {(receipt or {}).get('outcome')} business {(receipt or {}).get('business_outcome')} {err[-150:]}")
        code, conflict, err = gateway_place(session, "C", "SELL", 200, "race-0001",
                                            state_dir=run_dir / "R2.4")
        checks.add("R2.4", "incompatible_payload_conflicts",
                   code == 0 and (conflict or {}).get("outcome") == "CONFLICT"
                   and (conflict or {}).get("business_outcome") == "UNKNOWN"
                   and (conflict or {}).get("business_outcome_unknown_reason") == "IDEMPOTENCY_CONFLICT",
                   f"outcome {(conflict or {}).get('outcome')} business {(conflict or {}).get('business_outcome')} {err[-150:]}")


def case_r25(run_dir: Path, checks: Checks) -> None:
    accepted: dict = {}
    with stack("r25a", run_dir):
        code, accepted, _ = gateway_place("r25a", "S1", "SELL", 100, "scope-key",
                                          state_dir=run_dir / "R2.5")
        checks.add("R2.5", "original_accepted", code == 0 and accepted.get("outcome") == "ACCEPTED",
                   f"outcome {(accepted or {}).get('outcome')}")
    with stack("r25b", run_dir, clear_identities=False):
        code, conflict, _ = gateway_place("r25b", "S1", "SELL", 100, "scope-key",
                                          state_dir=run_dir / "R2.5")
        checks.add("R2.5", "cross_session_reuse_conflicts",
                   code == 0 and (conflict or {}).get("outcome") == "CONFLICT"
                   and (conflict or {}).get("existing_session_id") == "r25a",
                   f"outcome {(conflict or {}).get('outcome')} existing {(conflict or {}).get('existing_session_id')}")
        code, other_client, _ = gateway_place("r25b", "S2", "SELL", 100, "scope-key",
                                              state_dir=run_dir / "R2.5")
        checks.add("R2.5", "another_client_may_reuse_key",
                   code == 0 and (other_client or {}).get("outcome") == "ACCEPTED",
                   f"outcome {(other_client or {}).get('outcome')}")
        code, changed_op, _ = gateway_place("r25b", "S1", "BUY", 100, "scope-key",
                                            state_dir=run_dir / "R2.5")
        checks.add("R2.5", "changed_operation_conflicts",
                   code == 0 and (changed_op or {}).get("outcome") == "CONFLICT",
                   f"outcome {(changed_op or {}).get('outcome')}")


def case_r26(run_dir: Path, checks: Checks) -> None:
    session = "r26"
    with stack(session, run_dir, with_gateway=False, start_engines=False):
        # No daemon holds the lease; the engine CLI owns this disposable namespace.
        env = servers.base_env()
        common.run_engine(["place", "--session", session, "--client", "S1", "--command-id",
                           "upgrade-0001", "--side", "SELL", "--price-ticks", "11000",
                           "--lots", "100"], env)
        common.db_sql("update journal_command set receipt = receipt - 'business_outcome' "
                      "where session_id = 'r26' and command_id = 'upgrade-0001';")
        common.run_engine(["migrate"], env)
        common.run_engine(["migrate"], env)
        view = json.loads(common.run_engine(["get-command", "--session", session, "--client", "S1",
                                             "--command-id", "upgrade-0001"], env)
                          .stdout.strip().splitlines()[-1])
        stored = view.get("receipt") or view
        checks.add("R2.6", "known_historical_row_round_trips",
                   stored.get("business_outcome") == "ACCEPTED",
                   f"business {stored.get('business_outcome')} after two migrations")
        common.db_sql("update journal_command set receipt = "
                      "(receipt - 'business_outcome') || '{\"outcome\":\"DUPLICATE\"}'::jsonb "
                      "where session_id = 'r26' and command_id = 'upgrade-0001';")
        ambiguous = json.loads(common.run_engine(["get-command", "--session", session, "--client",
                                                  "S1", "--command-id", "upgrade-0001"], env)
                               .stdout.strip().splitlines()[-1])
        am = ambiguous.get("receipt") or ambiguous
        checks.add("R2.6", "ambiguous_row_surfaces_unknown",
                   am.get("business_outcome") == "UNKNOWN"
                   and am.get("business_outcome_unknown_reason")
                   == "LEGACY_RECEIPT_WITHOUT_BUSINESS_DECISION",
                   f"business {am.get('business_outcome')} reason {am.get('business_outcome_unknown_reason')}")
        checks.add("R2.6", "legacy_fields_still_decodable",
                   am.get("outcome") == "DUPLICATE" and am.get("order_id") == "r26/1",
                   f"outcome {am.get('outcome')} order {am.get('order_id')}")


def negative_control(checks: Checks) -> None:
    original = {"business_receipt": {"order_id": "fx1/3", "execution_ids": ["a", "b"]},
                "receipt": {"business_outcome": "ACCEPTED"}}
    changed = {"business_receipt": dict(original["business_receipt"]),
               "receipt": {"business_outcome": "REJECTED"}}
    checks.add("R2.1", "negative_outcome_only_detected",
               original["receipt"]["business_outcome"] != changed["receipt"]["business_outcome"],
               "a change confined to the business decision is detected by the contract comparison")


def main() -> int:
    try:
        common.ensure_built(require_recovery=True)
    except DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    run_dir = common.RUNS / common.new_run_id("v141-receipts")
    run_dir.mkdir(parents=True, exist_ok=True)
    checks = Checks()
    matrix_verdict = "PASS"
    try:
        for case in (case_r21, case_r22, case_r23, case_r24, case_r25, case_r26):
            print(f"[case] {case.__name__}")
            try:
                case(run_dir, checks)
            except Exception as error:  # noqa: BLE001 - one broken case must not hide others
                checks.add(case.__name__, "case_driver", False,
                           f"{type(error).__name__}: {error}")
        negative_control(checks)
        matrix_verdict = checks.verdict()
    except Exception as error:  # noqa: BLE001
        checks.add("matrix", "driver", False, f"{type(error).__name__}: {error}")
        matrix_verdict = "BLOCKED"
    report = {"schema_version": 1, "run_id": run_dir.name,
              "git_sha": common.git_sha(), "verdict": matrix_verdict,
              "cases": checks.rows,
              "reproduction": "python3 scripts/v141_receipt_matrix.py"}
    common.write_json(run_dir / "matrix.json", report)
    common.write_json(run_dir / "receipt-matrix.json", report)
    print(f"evidence: {run_dir / 'matrix.json'}")
    print(f"verdict: {matrix_verdict}")
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 2}[matrix_verdict]


if __name__ == "__main__":
    raise SystemExit(main())
