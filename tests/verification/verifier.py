#!/usr/bin/env python3
"""Independent verifier for a Resilient Core Trading journal export.

The verifier reads a fixture (the golden expectation) and an export directory produced by the
engine or by :mod:`synthetic`.  It recomputes fills, money and alerts with integer arithmetic
from the independent :mod:`oracle`, compares every execution identity and counterparty, checks
the canonical book hash, and reconciles every client command to a durable receipt.

Exit code contract (``docs/specification/SPECIFICATION.md`` section 14):

* ``0`` PASS     -- every mandatory check passed.
* ``1`` FAIL     -- a violated invariant, identity mismatch or monetary mismatch was observed.
* ``2`` BLOCKED  -- evidence is missing, incomplete or unreadable; no verdict is possible.

Usage::

    python3 tests/verification/verifier.py \
        --fixture fixtures/two_fill.json --run <export_dir> [--out <dir>] \
        [--corrupt missing_fill|double_count|swap_sellers]

The verifier writes ``verdict.json``.  Corruption modes are applied to a disposable in-memory
copy of the observed evidence only; the files on disk are never modified.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

try:  # script execution (python3 tests/verification/verifier.py)
    import oracle
except ImportError:  # pragma: no cover - package-style import
    from tests.verification import oracle  # type: ignore

VERDICT_SCHEMA_VERSION = 1

STATUS_PASS = "PASS"
STATUS_FAIL = "FAIL"
STATUS_BLOCKED = "BLOCKED"

VERDICT_PASS = "PASS"
VERDICT_FAIL = "FAIL"
VERDICT_BLOCKED = "BLOCKED"

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_BLOCKED = 2

REQUIRED_EXPORT_FILES: Tuple[str, ...] = (
    "manifest.json",
    "book_position.json",
    "receipts.jsonl",
    "events.jsonl",
    "commands.jsonl",
    "state.json",
    "book_hash.txt",
    "snapshots.jsonl",
    "timings.json",
)

CORRUPTION_MODES: Tuple[str, ...] = ("missing_fill", "double_count", "swap_sellers")

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_MISSING = object()


class EvidenceError(Exception):
    """The export is absent, incomplete or structurally unreadable."""

    def __init__(self, message: str, *, missing_files: Optional[Sequence[str]] = None) -> None:
        super().__init__(message)
        self.message = message
        self.missing_files = list(missing_files or [])


# --------------------------------------------------------------------------- small helpers


def _delta(expected: Any, observed: Any) -> Optional[int]:
    if (
        isinstance(expected, int)
        and not isinstance(expected, bool)
        and isinstance(observed, int)
        and not isinstance(observed, bool)
    ):
        return observed - expected
    return None


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8", newline="") as handle:
        return handle.read()


def _read_json(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _read_jsonl(path: str) -> List[Any]:
    records: List[Any] = []
    with open(path, "r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if line.strip() == "":
                raise ValueError(f"{os.path.basename(path)}:{line_number}: blank line in JSONL")
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"{os.path.basename(path)}:{line_number}: invalid JSON ({exc.msg})"
                ) from exc
    return records


def _flat_object_diffs(prefix: str, expected: Mapping[str, Any], observed: Mapping[str, Any]) -> List[Tuple[str, Any, Any]]:
    diffs: List[Tuple[str, Any, Any]] = []
    for key, expected_value in expected.items():
        if key not in observed:
            diffs.append((f"{prefix}.{key}", expected_value, None))
        elif observed[key] != expected_value:
            diffs.append((f"{prefix}.{key}", expected_value, observed[key]))
    for key, observed_value in observed.items():
        if key not in expected:
            diffs.append((f"{prefix}.{key}", None, observed_value))
    return diffs


def _book_diffs(prefix: str, expected: Mapping[str, Any], observed: Mapping[str, Any]) -> List[Tuple[str, Any, Any]]:
    diffs: List[Tuple[str, Any, Any]] = []
    for key in ("book_id", "session_id", "last_sequence"):
        if expected.get(key) != observed.get(key):
            diffs.append((f"{prefix}.{key}", expected.get(key), observed.get(key)))

    expected_orders = {order["order_id"]: order for order in expected.get("orders", [])}
    observed_orders = {order["order_id"]: order for order in observed.get("orders", [])}
    for order_id, expected_order in expected_orders.items():
        observed_order = observed_orders.get(order_id)
        if observed_order is None:
            diffs.append((f"{prefix}.orders.{order_id}", expected_order, None))
        else:
            diffs.extend(
                _flat_object_diffs(f"{prefix}.orders.{order_id}", expected_order, observed_order)
            )
    for order_id, observed_order in observed_orders.items():
        if order_id not in expected_orders:
            diffs.append((f"{prefix}.orders.{order_id}", None, observed_order))
    return diffs


def _alert_diffs(prefix: str, expected: Sequence[Mapping[str, Any]], observed: Sequence[Mapping[str, Any]]) -> List[Tuple[str, Any, Any]]:
    diffs: List[Tuple[str, Any, Any]] = []
    for index in range(min(len(expected), len(observed))):
        diffs.extend(_flat_object_diffs(f"{prefix}[{index}]", expected[index], observed[index]))
    for index in range(len(observed), len(expected)):
        diffs.append((f"{prefix}[{index}]", expected[index], None))
    for index in range(len(expected), len(observed)):
        diffs.append((f"{prefix}[{index}]", None, observed[index]))
    return diffs


def _normalize_alert(alert: Mapping[str, Any]) -> Dict[str, Any]:
    keys = (
        "buyer_id",
        "session_id",
        "threshold_percent",
        "turnover_usd_cents",
        "limit_usd_cents",
        "limit_version",
        "trigger_execution_id",
        "command_sequence",
    )
    return {key: alert.get(key) for key in keys}


class Report:
    """Collects checks, differences and the first mismatching identifier."""

    def __init__(self) -> None:
        self.checks: List[Dict[str, Any]] = []
        self.differences: List[Dict[str, Any]] = []
        self.first_mismatching_identifier: Optional[str] = None
        self.client_intents: List[Dict[str, Any]] = []

    def add_check(
        self,
        name: str,
        status: str,
        expected: Any,
        observed: Any,
        detail: str = "",
        *,
        identifier: Optional[str] = None,
    ) -> None:
        self.checks.append(
            {
                "name": name,
                "status": status,
                "expected": expected,
                "observed": observed,
                "detail": detail,
            }
        )
        if status != STATUS_PASS and self.first_mismatching_identifier is None and identifier:
            self.first_mismatching_identifier = identifier

    def add_difference(self, field: str, expected: Any, observed: Any) -> None:
        self.differences.append(
            {
                "field": field,
                "expected": expected,
                "observed": observed,
                "delta": _delta(expected, observed),
            }
        )

    def add_diffs(self, diffs: Iterable[Tuple[str, Any, Any]]) -> None:
        for field, expected, observed in diffs:
            self.add_difference(field, expected, observed)

    def record_diffs(
        self,
        name: str,
        diffs: List[Tuple[str, Any, Any]],
        expected: Any,
        observed: Any,
        detail: str,
        *,
        identifier: Optional[str] = None,
    ) -> None:
        status = STATUS_PASS if not diffs else STATUS_FAIL
        if diffs:
            self.add_diffs(diffs)
        self.add_check(name, status, expected, observed, detail, identifier=identifier)

    @property
    def verdict(self) -> str:
        statuses = {check["status"] for check in self.checks}
        if STATUS_FAIL in statuses:
            return VERDICT_FAIL
        if STATUS_BLOCKED in statuses or not self.checks:
            return VERDICT_BLOCKED
        return VERDICT_PASS

    @property
    def exit_code(self) -> int:
        return {VERDICT_PASS: EXIT_PASS, VERDICT_FAIL: EXIT_FAIL, VERDICT_BLOCKED: EXIT_BLOCKED}[
            self.verdict
        ]


# --------------------------------------------------------------------------- fixture loading


def load_fixture(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        fixture = json.load(handle)
    if not isinstance(fixture, dict):
        raise ValueError("fixture must be a JSON object")
    for key in ("fixture_id", "book_id", "session_id", "commands", "expected"):
        if key not in fixture:
            raise ValueError(f"fixture is missing required key {key!r}")
    if not isinstance(fixture["commands"], list):
        raise ValueError("fixture.commands must be an array")
    if not isinstance(fixture["expected"], dict):
        raise ValueError("fixture.expected must be an object")
    return fixture


def _prepare_expected(fixture: Mapping[str, Any]) -> Dict[str, Any]:
    """Replay the fixture through the oracle and derive every expected value."""

    reference = fixture.get("reference_data", {})
    buyer_id = reference.get("buyer_id")
    if not isinstance(buyer_id, str) or not buyer_id:
        raise ValueError("fixture.reference_data.buyer_id is required")
    limit = reference.get("buyer_limit_usd_cents")
    if not oracle.is_integer(limit) or limit <= 0:
        raise ValueError("fixture.reference_data.buyer_limit_usd_cents must be a positive integer")

    expected = fixture["expected"]
    expected_fills = oracle.fixture_expected_fills(fixture)
    expected_document = oracle.fixture_expected_book_document(fixture)
    expected_hash = oracle.fixture_expected_book_hash(fixture)
    expected_alerts = [_normalize_alert(alert) for alert in expected.get("alerts", [])]
    expected_turnover = expected.get("buyer_turnover_usd_cents")
    expected_utilization = expected.get("utilization_bps")
    if not oracle.is_integer(expected_turnover):
        raise ValueError("fixture.expected.buyer_turnover_usd_cents is required")
    if not oracle.is_integer(expected_utilization):
        expected_utilization = oracle.utilization_bps(expected_turnover, limit)
    expected_counts = {
        "80": expected.get("alerts_80", sum(1 for alert in expected_alerts if alert.get("threshold_percent") == 80)),
        "100": expected.get("alerts_100", sum(1 for alert in expected_alerts if alert.get("threshold_percent") == 100)),
    }

    oracle_run = oracle.Oracle.replay_fixture(fixture)
    oracle_document = oracle_run.canonical_book()
    oracle_hash = oracle_run.canonical_hash()
    oracle_fills = [execution.as_fill() for execution in oracle_run.executions]
    oracle_turnover = oracle_run.turnover.get(buyer_id, 0)
    oracle_utilization = oracle_run.utilization_bps_for(buyer_id)
    oracle_alerts = oracle_run.alerts_as_dicts()

    # Fixture self-consistency: the golden file must agree with the independent oracle.
    issues: List[Tuple[str, Any, Any]] = []
    issues.extend(_book_diffs("fixture.book", expected_document, oracle_document))
    if expected_fills != oracle_fills:
        for index in range(min(len(expected_fills), len(oracle_fills))):
            if expected_fills[index] != oracle_fills[index]:
                issues.extend(
                    _flat_object_diffs(
                        f"fixture.executions[{index}]", expected_fills[index], oracle_fills[index]
                    )
                )
        for index in range(len(oracle_fills), len(expected_fills)):
            issues.append((f"fixture.executions[{index}]", expected_fills[index], None))
        for index in range(len(expected_fills), len(oracle_fills)):
            issues.append((f"fixture.executions[{index}]", None, oracle_fills[index]))
    if expected_turnover != oracle_turnover:
        issues.append(("fixture.turnover.buyer_turnover_usd_cents", expected_turnover, oracle_turnover))
    if expected_utilization != oracle_utilization:
        issues.append(("fixture.turnover.utilization_bps", expected_utilization, oracle_utilization))
    if expected_alerts != oracle_alerts:
        issues.extend(_alert_diffs("fixture.alerts", expected_alerts, oracle_alerts))
    if expected_hash != oracle_hash:
        issues.append(("fixture.book_hash", expected_hash, oracle_hash))
    declared_hash = expected.get("book_hash")
    if declared_hash is not None and declared_hash != oracle_hash:
        issues.append(("fixture.expected.book_hash", declared_hash, oracle_hash))
    declared_counts = {
        "80": expected.get("alerts_80"),
        "100": expected.get("alerts_100"),
    }
    for threshold, declared in declared_counts.items():
        actual = sum(1 for alert in expected_alerts if alert.get("threshold_percent") == int(threshold))
        if declared is not None and declared != actual:
            issues.append((f"fixture.expected.alerts_{threshold}", declared, actual))

    # Declared open-lot remainders in expected.book must match the expected order entries.
    expected_open_by_account: Dict[str, int] = {}
    for order in expected_document["orders"]:
        if order["remaining_lots"]:
            expected_open_by_account[order["account"]] = (
                expected_open_by_account.get(order["account"], 0) + order["remaining_lots"]
            )
    for key, declared in expected.get("book", {}).items():
        if not key.endswith("_open_lots"):
            continue
        account = key[: -len("_open_lots")].upper()
        actual = expected_open_by_account.get(account, 0)
        if declared != actual:
            issues.append((f"fixture.expected.book.{key}", declared, actual))

    return {
        "fixture": fixture,
        "buyer_id": buyer_id,
        "limit_usd_cents": limit,
        "limit_version": 1,
        "expected_fills": expected_fills,
        "expected_document": expected_document,
        "expected_hash": expected_hash,
        "expected_alerts": expected_alerts,
        "expected_turnover": expected_turnover,
        "expected_utilization": expected_utilization,
        "expected_counts": expected_counts,
        "expected_open_by_account": expected_open_by_account,
        "expected_order_id": expected.get("order_id"),
        "oracle_run": oracle_run,
        "oracle_document": oracle_document,
        "oracle_hash": oracle_hash,
        "oracle_fills": oracle_fills,
        "oracle_turnover": oracle_turnover,
        "oracle_utilization": oracle_utilization,
        "oracle_alerts": oracle_alerts,
        "fixture_issues": issues,
    }


# --------------------------------------------------------------------------- evidence loading


def load_evidence(run_dir: str) -> Dict[str, Any]:
    directory = os.path.abspath(run_dir)
    if not os.path.isdir(directory):
        raise EvidenceError(f"run directory not found: {directory}")
    missing = [name for name in REQUIRED_EXPORT_FILES if not os.path.isfile(os.path.join(directory, name))]
    if missing:
        raise EvidenceError(
            f"missing export files: {', '.join(missing)}", missing_files=missing
        )

    try:
        manifest = _read_json(os.path.join(directory, "manifest.json"))
        book_position = _read_json(os.path.join(directory, "book_position.json"))
        timings = _read_json(os.path.join(directory, "timings.json"))
        receipts = _read_jsonl(os.path.join(directory, "receipts.jsonl"))
        events = _read_jsonl(os.path.join(directory, "events.jsonl"))
        commands = _read_jsonl(os.path.join(directory, "commands.jsonl"))
        snapshots = _read_jsonl(os.path.join(directory, "snapshots.jsonl"))
        state_text = _read_text(os.path.join(directory, "state.json"))
        book_hash_text = _read_text(os.path.join(directory, "book_hash.txt"))
        state = json.loads(state_text)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"cannot read export evidence: {exc}") from exc

    if not isinstance(manifest, dict):
        raise EvidenceError("manifest.json must contain a JSON object")
    required_manifest = (
        "export_schema_version",
        "book_id",
        "session_id",
        "fixture_id",
        "last_sequence",
        "book_hash",
        "command_count",
        "event_count",
        "receipt_count",
        "snapshot_count",
    )
    missing_manifest = [key for key in required_manifest if key not in manifest]
    if missing_manifest:
        raise EvidenceError(f"manifest.json missing fields: {', '.join(missing_manifest)}")
    if not isinstance(book_position, dict):
        raise EvidenceError("book_position.json must contain a JSON object")
    # The contract names the content but not every key.  Accept the two conventional spellings
    # used by implementations and normalize them for the checks.
    position_sequence = book_position.get("last_sequence", book_position.get("last_committed_sequence"))
    position_hash = book_position.get("last_book_hash", book_position.get("book_hash"))
    if not oracle.is_integer(position_sequence):
        raise EvidenceError("book_position.json is missing last_sequence/last_committed_sequence")
    if not isinstance(position_hash, str) or position_hash == "":
        raise EvidenceError("book_position.json is missing last_book_hash/book_hash")
    book_position = dict(book_position)
    book_position["last_sequence"] = position_sequence
    book_position["last_book_hash"] = position_hash
    if not isinstance(timings, dict):
        raise EvidenceError("timings.json must contain a JSON object")
    for name, records in (
        ("receipts.jsonl", receipts),
        ("events.jsonl", events),
        ("commands.jsonl", commands),
        ("snapshots.jsonl", snapshots),
    ):
        if any(not isinstance(record, dict) for record in records):
            raise EvidenceError(f"{name} contains a non-object JSON record")
    if not isinstance(state, dict):
        raise EvidenceError("state.json must contain a JSON object")
    for key in ("book_id", "session_id", "last_sequence", "orders"):
        if key not in state:
            raise EvidenceError(f"state.json missing field {key!r}")
    if not isinstance(state["orders"], list):
        raise EvidenceError("state.json orders must be an array")

    return {
        "run_directory": directory,
        "manifest": manifest,
        "book_position": book_position,
        "timings": timings,
        "receipts": receipts,
        "events": events,
        "commands": commands,
        "snapshots": snapshots,
        "state_text": state_text,
        "state": state,
        "book_hash_text": book_hash_text,
    }


# --------------------------------------------------------------------------- corruption


def _apply_corruption(evidence: Dict[str, Any], mode: str) -> Tuple[bool, str]:
    """Corrupt the disposable in-memory evidence.  Return ``(applied, detail)``."""

    events = evidence["events"]
    trade_positions = [
        index for index, event in enumerate(events) if event.get("event_type") == "TradeExecuted"
    ]
    if mode == "missing_fill":
        if len(trade_positions) < 2:
            return False, "fewer than two TradeExecuted events; cannot drop the second fill"
        victim = events[trade_positions[1]]
        execution_id = (victim.get("payload") or {}).get("execution_id")
        del events[trade_positions[1]]
        evidence["manifest"]["event_count"] = len(events)
        return True, f"dropped TradeExecuted event for {execution_id}"

    if mode == "double_count":
        if len(trade_positions) < 2:
            return False, "fewer than two TradeExecuted events; cannot duplicate a contribution"
        source_position = trade_positions[1]
        source = events[source_position]
        command_seq = source.get("command_seq")
        session_id = evidence["manifest"]["session_id"]
        same_command = [event for event in events if event.get("command_seq") == command_seq]
        next_index = max((event.get("event_index", 0) for event in same_command), default=0) + 1
        ordinals = [
            (event.get("payload") or {}).get("fill_ordinal", 0)
            for event in same_command
            if event.get("event_type") == "TradeExecuted"
        ]
        next_ordinal = max(ordinals, default=0) + 1
        execution_id = oracle.derive_execution_id(session_id, command_seq, next_ordinal)
        cloned = json.loads(json.dumps(source))
        payload = dict(cloned.get("payload") or {})
        payload["execution_id"] = execution_id
        payload["fill_ordinal"] = next_ordinal
        cloned["payload"] = payload
        cloned["event_index"] = next_index
        cloned["event_id"] = oracle.derive_event_id(session_id, command_seq, next_index)
        insert_at = max(
            index for index, event in enumerate(events) if event.get("command_seq") == command_seq
        ) + 1
        events.insert(insert_at, cloned)
        evidence["manifest"]["event_count"] = len(events)
        return True, (
            f"injected a repeated economic contribution as {execution_id} "
            f"(clone of {(source.get('payload') or {}).get('execution_id')})"
        )

    if mode == "swap_sellers":
        if len(trade_positions) < 2:
            return False, "fewer than two TradeExecuted events; cannot swap sellers"
        first = events[trade_positions[0]].get("payload") or {}
        second = events[trade_positions[1]].get("payload") or {}
        first_id, second_id = first.get("execution_id"), second.get("execution_id")
        first["seller"], second["seller"] = second.get("seller"), first.get("seller")
        return True, f"swapped seller identities on {first_id} and {second_id}"

    return False, f"unknown corruption mode {mode!r}"


# --------------------------------------------------------------------------- execution extraction


def _event_execution(event: Mapping[str, Any], session_id: str) -> Dict[str, Any]:
    payload = event.get("payload") or {}
    return {
        "execution_id": payload.get("execution_id"),
        "order_id": payload.get("order_id"),
        "maker_order_id": payload.get("maker_order_id"),
        "buyer": payload.get("buyer"),
        "seller": payload.get("seller"),
        "price_ticks": payload.get("price_ticks"),
        "lots": payload.get("quantity_lots"),
        "fill_ordinal": payload.get("fill_ordinal"),
        "command_sequence": event.get("command_seq"),
        "event_id": event.get("event_id"),
    }


def _same_execution(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    keys = (
        "execution_id",
        "order_id",
        "maker_order_id",
        "buyer",
        "seller",
        "price_ticks",
        "lots",
        "fill_ordinal",
        "command_sequence",
    )
    return all(left.get(key) == right.get(key) for key in keys)


def _extract_executions(events: Sequence[Mapping[str, Any]], session_id: str) -> Dict[str, Any]:
    rows: List[Dict[str, Any]] = []
    issues: List[str] = []
    seen: Dict[str, Dict[str, Any]] = {}
    seen_event_ids: set = set()
    raw_deliveries = 0
    duplicate_deliveries = 0

    for position, event in enumerate(events):
        if not isinstance(event, dict):
            issues.append(f"event {position}: not a JSON object")
            continue
        event_id = event.get("event_id")
        command_seq = event.get("command_seq")
        event_index = event.get("event_index")
        if isinstance(event_id, str):
            if event_id in seen_event_ids:
                issues.append(f"duplicate event_id {event_id!r} in events.jsonl")
            seen_event_ids.add(event_id)
        if isinstance(command_seq, int) and isinstance(event_index, int):
            expected_event_id = oracle.derive_event_id(session_id, command_seq, event_index)
            if event_id != expected_event_id:
                issues.append(
                    f"event identity {event_id!r} does not match derived id {expected_event_id!r}"
                )
        else:
            issues.append(f"event {position}: command_seq and event_index must be integers")
        if event.get("event_type") != "TradeExecuted":
            continue

        raw_deliveries += 1
        row = _event_execution(event, session_id)
        execution_id = row["execution_id"]
        if not isinstance(execution_id, str):
            issues.append(f"TradeExecuted event {event.get('event_id')!r} has no execution_id")
            continue
        if execution_id in seen:
            duplicate_deliveries += 1
            if not _same_execution(seen[execution_id], row):
                issues.append(
                    f"conflicting duplicate execution_id {execution_id!r}: "
                    "at-least-once identity reused with different economics"
                )
            continue
        seen[execution_id] = row
        rows.append(row)

    return {
        "rows": rows,
        "issues": issues,
        "raw_deliveries": raw_deliveries,
        "duplicate_deliveries": duplicate_deliveries,
    }


# --------------------------------------------------------------------------- observed accounting


def _observed_accounting(
    rows: Sequence[Mapping[str, Any]],
    buyer_id: str,
    limit_usd_cents: int,
    limit_version: int,
    session_id: str,
) -> Dict[str, Any]:
    ordered = sorted(
        rows,
        key=lambda row: (
            row.get("command_sequence") if isinstance(row.get("command_sequence"), int) else 1 << 62,
            row.get("fill_ordinal") if isinstance(row.get("fill_ordinal"), int) else 1 << 62,
        ),
    )
    turnover = 0
    alerts: List[Dict[str, Any]] = []
    emitted: set = set()
    for row in ordered:
        if row.get("buyer") != buyer_id:
            continue
        price_ticks = row.get("price_ticks")
        lots = row.get("lots")
        if not oracle.is_integer(price_ticks) or not oracle.is_integer(lots):
            continue
        if price_ticks <= 0 or lots <= 0:
            continue
        amount = price_ticks * lots
        previous = turnover
        turnover += amount
        for threshold in oracle.ALERT_THRESHOLDS:
            if threshold in emitted:
                continue
            if oracle.threshold_crossed(previous, turnover, threshold, limit_usd_cents):
                emitted.add(threshold)
                alerts.append(
                    {
                        "buyer_id": buyer_id,
                        "session_id": session_id,
                        "threshold_percent": threshold,
                        "turnover_usd_cents": turnover,
                        "limit_usd_cents": limit_usd_cents,
                        "limit_version": limit_version,
                        "trigger_execution_id": row.get("execution_id"),
                        "command_sequence": row.get("command_sequence"),
                    }
                )
    utilization = oracle.utilization_bps(turnover, limit_usd_cents)
    return {
        "turnover_usd_cents": turnover,
        "alerts": alerts,
        "utilization_bps": utilization,
        "counts": {
            "80": sum(1 for alert in alerts if alert["threshold_percent"] == 80),
            "100": sum(1 for alert in alerts if alert["threshold_percent"] == 100),
        },
    }


# --------------------------------------------------------------------------- check helpers


def _state_orders(state: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    orders = state.get("orders")
    if not isinstance(orders, list):
        return {}
    return {
        order["order_id"]: order
        for order in orders
        if isinstance(order, dict) and isinstance(order.get("order_id"), str)
    }


def _check_fixture_consistency(report: Report, expected: Mapping[str, Any]) -> None:
    issues = expected["fixture_issues"]
    diffs = list(issues)
    report.record_diffs(
        "fixture.oracle_reconciliation",
        diffs,
        "fixture equals independent oracle",
        "fixture equals independent oracle" if not diffs else f"{len(diffs)} disagreement(s)",
        "The golden fixture must agree with the independent oracle; a disagreement blocks a "
        "trustworthy verdict even if the export matches the fixture.",
        identifier="fixture",
    )


def _check_evidence_identity(report: Report, fixture: Mapping[str, Any], evidence: Mapping[str, Any]) -> None:
    manifest = evidence["manifest"]
    diffs: List[Tuple[str, Any, Any]] = []
    comparisons = {
        "book_id": (fixture["book_id"], manifest.get("book_id")),
        "session_id": (fixture["session_id"], manifest.get("session_id")),
        "fixture_id": (fixture["fixture_id"], manifest.get("fixture_id")),
        "export_schema_version": (1, manifest.get("export_schema_version")),
    }
    for field, (expected_value, observed_value) in comparisons.items():
        if expected_value != observed_value:
            diffs.append((f"manifest.{field}", expected_value, observed_value))
    report.record_diffs(
        "evidence.identity",
        diffs,
        {key: value[0] for key, value in comparisons.items()},
        {key: value[1] for key, value in comparisons.items()},
        "Run identity must match the fixture.",
        identifier=diffs[0][0] if diffs else None,
    )


def _check_counts(report: Report, evidence: Mapping[str, Any]) -> None:
    manifest = evidence["manifest"]
    commands = evidence["commands"]
    receipts = evidence["receipts"]
    events = evidence["events"]
    snapshots = evidence["snapshots"]
    observed = {
        "command_count": len(commands),
        "receipt_count": len(receipts),
        "event_count": len(events),
        "snapshot_count": len(snapshots),
        "last_sequence": max(
            (command.get("command_seq") for command in commands if isinstance(command.get("command_seq"), int)),
            default=0,
        ),
    }
    expected = {
        "command_count": manifest.get("command_count"),
        "receipt_count": manifest.get("receipt_count"),
        "event_count": manifest.get("event_count"),
        "snapshot_count": manifest.get("snapshot_count"),
        "last_sequence": manifest.get("last_sequence"),
    }
    diffs: List[Tuple[str, Any, Any]] = []
    for key in observed:
        if expected[key] != observed[key]:
            diffs.append((f"manifest.{key}", expected[key], observed[key]))
    incomplete = any(
        isinstance(expected[key], int)
        and not isinstance(expected[key], bool)
        and isinstance(observed[key], int)
        and observed[key] < expected[key]
        for key in ("command_count", "receipt_count", "event_count", "snapshot_count")
    )
    if not diffs:
        report.add_check(
            "evidence.counts",
            STATUS_PASS,
            expected,
            observed,
            "Manifest counts describe the files actually exported.",
        )
    else:
        report.add_diffs(diffs)
        report.add_check(
            "evidence.counts",
            STATUS_BLOCKED if incomplete else STATUS_FAIL,
            expected,
            observed,
            "Fewer records were exported than the manifest declares; evidence is incomplete."
            if incomplete
            else "Manifest counts disagree with the exported files.",
            identifier=diffs[0][0],
        )


def _check_receipts(
    report: Report,
    fixture: Mapping[str, Any],
    evidence: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
) -> None:
    commands = evidence["commands"]
    receipts = evidence["receipts"]
    session_id = fixture["session_id"]
    state_orders = _state_orders(evidence["state"])

    commands_by_seq: Dict[int, Mapping[str, Any]] = {}
    duplicate_command_seqs: List[int] = []
    for command in commands:
        sequence = command.get("command_seq")
        if not isinstance(sequence, int):
            continue
        if sequence in commands_by_seq:
            duplicate_command_seqs.append(sequence)
        else:
            commands_by_seq[sequence] = command

    receipts_by_seq: Dict[int, Mapping[str, Any]] = {}
    duplicate_receipt_seqs: List[int] = []
    for receipt in receipts:
        sequence = receipt.get("command_seq")
        if not isinstance(sequence, int):
            continue
        if sequence in receipts_by_seq:
            duplicate_receipt_seqs.append(sequence)
        else:
            receipts_by_seq[sequence] = receipt

    rows_by_command: Dict[int, List[Mapping[str, Any]]] = {}
    for row in rows:
        sequence = row.get("command_sequence")
        rows_by_command.setdefault(sequence, []).append(row)

    diffs: List[Tuple[str, Any, Any]] = []
    missing_receipts: List[str] = []
    intents: List[Dict[str, Any]] = []

    for sequence in sorted(commands_by_seq):
        command = commands_by_seq[sequence]
        receipt = receipts_by_seq.get(sequence)
        command_id = command.get("command_id")
        if receipt is None:
            missing_receipts.append(str(command_id))
            intents.append(
                {
                    "command_seq": sequence,
                    "command_id": command_id,
                    "operation": command.get("operation"),
                    "outcome": None,
                    "resolution": "unresolved",
                }
            )
            continue

        outcome = receipt.get("outcome")
        resolution = {
            oracle.OUTCOME_ACCEPTED: "accepted",
            oracle.OUTCOME_REJECTED: "rejected",
            oracle.OUTCOME_DUPLICATE: "duplicate",
            oracle.OUTCOME_CONFLICT: "conflict",
        }.get(outcome, "unresolved")
        intents.append(
            {
                "command_seq": sequence,
                "command_id": command_id,
                "operation": command.get("operation"),
                "outcome": outcome,
                "resolution": resolution,
                "order_id": receipt.get("order_id"),
            }
        )

        if outcome not in oracle.OUTCOMES:
            diffs.append((f"receipts.{command_id}.outcome", list(oracle.OUTCOMES), outcome))
            continue
        if receipt.get("operation") != command.get("operation"):
            diffs.append(
                (
                    f"receipts.{command_id}.operation",
                    command.get("operation"),
                    receipt.get("operation"),
                )
            )
        if receipt.get("client_id") != command.get("client_id"):
            diffs.append(
                (f"receipts.{command_id}.client_id", command.get("client_id"), receipt.get("client_id"))
            )

        listed_ids = receipt.get("execution_ids")
        if not isinstance(listed_ids, list):
            diffs.append((f"receipts.{command_id}.execution_ids", "array", listed_ids))
            listed_ids = []

        if command.get("operation") == "PlaceLimit" and outcome == oracle.OUTCOME_ACCEPTED:
            order_id = receipt.get("order_id")
            if order_id not in state_orders:
                diffs.append((f"receipts.{command_id}.order_id", "existing order", order_id))
            observed_ids = [
                row.get("execution_id")
                for row in rows_by_command.get(sequence, [])
                if row.get("order_id") == order_id
            ]
            if listed_ids != observed_ids:
                first_missing = next(
                    (execution_id for execution_id in listed_ids if execution_id not in observed_ids),
                    None,
                )
                first_extra = next(
                    (execution_id for execution_id in observed_ids if execution_id not in listed_ids),
                    None,
                )
                diffs.append((f"receipts.{command_id}.execution_ids", listed_ids, observed_ids))
                if first_missing is not None:
                    report.first_mismatching_identifier = report.first_mismatching_identifier or first_missing
                elif first_extra is not None:
                    report.first_mismatching_identifier = report.first_mismatching_identifier or first_extra
            observed_executed = 0
            for row in rows_by_command.get(sequence, []):
                if row.get("order_id") == order_id and oracle.is_integer(row.get("lots")):
                    observed_executed += row["lots"]
            if receipt.get("executed_lots") != observed_executed:
                diffs.append(
                    (
                        f"receipts.{command_id}.executed_lots",
                        receipt.get("executed_lots"),
                        observed_executed,
                    )
                )
        elif command.get("operation") == "PlaceLimit" and outcome == oracle.OUTCOME_DUPLICATE:
            for execution_id in listed_ids:
                if execution_id not in {row.get("execution_id") for row in rows}:
                    diffs.append(
                        (f"receipts.{command_id}.execution_ids", "existing execution", execution_id)
                    )
        elif command.get("operation") == "CancelOrder" and outcome == oracle.OUTCOME_ACCEPTED:
            if not oracle.is_integer(receipt.get("cancelled_lots")) or receipt.get("cancelled_lots") < 0:
                diffs.append(
                    (f"receipts.{command_id}.cancelled_lots", "non-negative integer", receipt.get("cancelled_lots"))
                )
        elif outcome == oracle.OUTCOME_REJECTED:
            if receipt.get("reason") not in oracle.STABLE_REASONS:
                diffs.append(
                    (f"receipts.{command_id}.reason", sorted(oracle.STABLE_REASONS), receipt.get("reason"))
                )
        elif outcome == oracle.OUTCOME_CONFLICT:
            if receipt.get("reason") != oracle.IDEMPOTENCY_CONFLICT:
                diffs.append(
                    (f"receipts.{command_id}.reason", oracle.IDEMPOTENCY_CONFLICT, receipt.get("reason"))
                )

        if outcome in (oracle.OUTCOME_REJECTED, oracle.OUTCOME_CONFLICT):
            if rows_by_command.get(sequence):
                diffs.append(
                    (
                        f"receipts.{command_id}.executions",
                        "no executions for a rejected/conflicting command",
                        [row.get("execution_id") for row in rows_by_command.get(sequence, [])],
                    )
                )

    for sequence in sorted(receipts_by_seq):
        if sequence not in commands_by_seq:
            diffs.append((f"receipts[{sequence}]", "matching command", "orphan receipt"))
    for sequence in duplicate_command_seqs:
        diffs.append((f"commands[{sequence}]", 1, "duplicate command sequence"))
    for sequence in duplicate_receipt_seqs:
        diffs.append((f"receipts[{sequence}]", 1, "duplicate receipt sequence"))

    # Every observed execution must be claimed by an accepted placement receipt.
    for row in rows:
        sequence = row.get("command_sequence")
        receipt = receipts_by_seq.get(sequence)
        if receipt is None or receipt.get("outcome") != oracle.OUTCOME_ACCEPTED:
            diffs.append(
                (
                    f"executions.{row.get('execution_id')}.command_sequence",
                    "accepted placement receipt",
                    sequence,
                )
            )

    report.client_intents = intents
    if missing_receipts:
        report.add_diffs(diffs)
        report.add_check(
            "receipts.reconciliation",
            STATUS_BLOCKED,
            "one durable receipt per client intent",
            f"missing receipts for {missing_receipts}",
            "Client intents could not be reconciled because command receipts are absent; "
            "this is incomplete evidence, not a clean pass.",
            identifier=missing_receipts[0],
        )
    else:
        report.record_diffs(
            "receipts.reconciliation",
            diffs,
            {
                "intent_count": len(commands_by_seq),
                "outcomes": ["ACCEPTED", "REJECTED", "DUPLICATE", "CONFLICT"],
            },
            intents,
            "Every client intent resolves to exactly one durable outcome and its execution IDs "
            "match the canonical executions.",
            identifier=intents[0].get("command_id") if diffs and intents else None,
        )


def _check_request_digests(
    report: Report, fixture: Mapping[str, Any], evidence: Mapping[str, Any]
) -> None:
    commands = evidence["commands"]
    receipts_by_seq = {
        receipt.get("command_seq"): receipt
        for receipt in evidence["receipts"]
        if isinstance(receipt.get("command_seq"), int)
    }
    diffs: List[Tuple[str, Any, Any]] = []
    for command in commands:
        command_id = command.get("command_id")
        canonical_request = command.get("canonical_request")
        if not isinstance(canonical_request, dict):
            diffs.append((f"commands.{command_id}.canonical_request", "object", canonical_request))
            continue
        try:
            digest = oracle.request_digest(canonical_request)
        except (TypeError, ValueError) as exc:
            diffs.append((f"commands.{command_id}.canonical_request", "hashable object", str(exc)))
            continue
        if command.get("request_digest") != digest:
            diffs.append(
                (f"commands.{command_id}.request_digest", digest, command.get("request_digest"))
            )
        receipt = receipts_by_seq.get(command.get("command_seq"))
        if receipt is not None and receipt.get("request_digest") != digest:
            diffs.append(
                (f"receipts.{command_id}.request_digest", digest, receipt.get("request_digest"))
            )
        if canonical_request.get("operation") != command.get("operation"):
            diffs.append(
                (
                    f"commands.{command_id}.canonical_request.operation",
                    command.get("operation"),
                    canonical_request.get("operation"),
                )
            )
        if canonical_request.get("session_id") != fixture["session_id"]:
            diffs.append(
                (
                    f"commands.{command_id}.canonical_request.session_id",
                    fixture["session_id"],
                    canonical_request.get("session_id"),
                )
            )
        if canonical_request.get("book_id") != fixture["book_id"]:
            diffs.append(
                (
                    f"commands.{command_id}.canonical_request.book_id",
                    fixture["book_id"],
                    canonical_request.get("book_id"),
                )
            )
    report.record_diffs(
        "receipts.request_digest",
        diffs,
        "sha256 of each canonical request",
        "recomputed digests",
        "Canonical request digests bind idempotency keys to their payloads.",
        identifier="request_digest" if diffs else None,
    )


def _check_executions(
    report: Report,
    fixture: Mapping[str, Any],
    evidence: Mapping[str, Any],
    extraction: Mapping[str, Any],
) -> None:
    rows = extraction["rows"]
    issues = list(extraction["issues"])
    state_orders = _state_orders(evidence["state"])
    session_id = fixture["session_id"]
    diffs: List[Tuple[str, Any, Any]] = []
    identifier: Optional[str] = None

    for issue in issues:
        diffs.append((f"executions.format: {issue}", "valid execution evidence", issue))
        identifier = identifier or "executions"

    by_taker: Dict[str, List[Mapping[str, Any]]] = {}
    for row in rows:
        execution_id = row.get("execution_id")
        command_sequence = row.get("command_sequence")
        fill_ordinal = row.get("fill_ordinal")
        if not isinstance(execution_id, str):
            diffs.append(("executions.execution_id", "string", execution_id))
            identifier = identifier or "executions"
            continue
        if not oracle.is_integer(command_sequence) or command_sequence <= 0:
            diffs.append((f"executions.{execution_id}.command_sequence", "positive integer", command_sequence))
            identifier = identifier or execution_id
        if not oracle.is_integer(fill_ordinal) or fill_ordinal <= 0:
            diffs.append((f"executions.{execution_id}.fill_ordinal", "positive integer", fill_ordinal))
            identifier = identifier or execution_id
        if oracle.is_integer(command_sequence) and oracle.is_integer(fill_ordinal):
            derived = oracle.derive_execution_id(session_id, command_sequence, fill_ordinal)
            if execution_id != derived:
                diffs.append((f"executions.{execution_id}.identity", derived, execution_id))
                identifier = identifier or execution_id
        for key in ("price_ticks", "lots"):
            value = row.get(key)
            if not oracle.is_integer(value) or value <= 0:
                diffs.append((f"executions.{execution_id}.{key}", "positive integer", value))
                identifier = identifier or execution_id
        if not isinstance(row.get("buyer"), str) or not row.get("buyer"):
            diffs.append((f"executions.{execution_id}.buyer", "non-empty string", row.get("buyer")))
            identifier = identifier or execution_id
        if not isinstance(row.get("seller"), str) or not row.get("seller"):
            diffs.append((f"executions.{execution_id}.seller", "non-empty string", row.get("seller")))
            identifier = identifier or execution_id

        taker_order = state_orders.get(row.get("order_id"))
        maker_order = state_orders.get(row.get("maker_order_id"))
        if taker_order is None:
            diffs.append((f"executions.{execution_id}.order_id", "existing order", row.get("order_id")))
            identifier = identifier or execution_id
        if maker_order is None:
            diffs.append(
                (f"executions.{execution_id}.maker_order_id", "existing order", row.get("maker_order_id"))
            )
            identifier = identifier or execution_id
        if taker_order is not None and maker_order is not None:
            if taker_order.get("side") == oracle.SIDE_BUY:
                expected_taker_account, expected_maker_account = row.get("buyer"), row.get("seller")
            elif taker_order.get("side") == oracle.SIDE_SELL:
                expected_taker_account, expected_maker_account = row.get("seller"), row.get("buyer")
            else:
                expected_taker_account, expected_maker_account = None, None
                diffs.append(
                    (f"executions.{execution_id}.order_id", "BUY or SELL order", taker_order.get("side"))
                )
                identifier = identifier or execution_id
            if taker_order.get("account") != expected_taker_account:
                diffs.append(
                    (
                        f"executions.{execution_id}.taker_account",
                        taker_order.get("account"),
                        expected_taker_account,
                    )
                )
                identifier = identifier or execution_id
            if maker_order.get("account") != expected_maker_account:
                diffs.append(
                    (
                        f"executions.{execution_id}.seller" if taker_order.get("side") == oracle.SIDE_BUY else f"executions.{execution_id}.buyer",
                        maker_order.get("account"),
                        expected_maker_account,
                    )
                )
                identifier = identifier or execution_id

        by_taker.setdefault(str(row.get("order_id")), []).append(row)

    for order_id, order_rows in by_taker.items():
        ordinals = [row.get("fill_ordinal") for row in order_rows]
        expected_ordinals = list(range(1, len(order_rows) + 1))
        if ordinals != expected_ordinals:
            diffs.append((f"executions.{order_id}.fill_ordinals", expected_ordinals, ordinals))
            identifier = identifier or order_id

    report.record_diffs(
        "executions.format_and_consistency",
        diffs,
        "execution identity, counterparties and order references are consistent",
        {
            "canonical_execution_count": len(rows),
            "raw_delivery_count": extraction["raw_deliveries"],
            "duplicate_deliveries": extraction["duplicate_deliveries"],
        },
        "Each execution ID is session/command_seq/fill_ordinal and both counterparties match "
        "the owning orders.",
        identifier=identifier,
    )


def _check_execution_match(
    report: Report,
    expected: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
) -> None:
    expected_fills = expected["expected_fills"]
    expected_map = {fill["execution_id"]: fill for fill in expected_fills}
    observed_map: Dict[str, Mapping[str, Any]] = {}
    for row in rows:
        execution_id = row.get("execution_id")
        if isinstance(execution_id, str) and execution_id not in observed_map:
            observed_map[execution_id] = row

    diffs: List[Tuple[str, Any, Any]] = []
    identifier: Optional[str] = None
    for fill in expected_fills:
        execution_id = fill["execution_id"]
        observed = observed_map.get(execution_id)
        if observed is None:
            diffs.append((f"executions.{execution_id}", fill, None))
            identifier = identifier or execution_id
            continue
        for key in ("seller", "buyer", "price_ticks", "lots"):
            if observed.get(key) != fill[key]:
                diffs.append((f"executions.{execution_id}.{key}", fill[key], observed.get(key)))
                identifier = identifier or execution_id
    for execution_id, observed in observed_map.items():
        if execution_id not in expected_map:
            diffs.append((f"executions.{execution_id}", None, observed))
            identifier = identifier or execution_id

    expected_order = [fill["execution_id"] for fill in expected_fills]
    observed_order = [row.get("execution_id") for row in rows if isinstance(row.get("execution_id"), str)]
    if expected_order != observed_order:
        diffs.append(("executions.order", expected_order, observed_order))
        identifier = identifier or (expected_order[0] if expected_order else "executions.order")

    report.record_diffs(
        "executions.match_expected",
        diffs,
        expected_fills,
        [
            {
                "execution_id": row.get("execution_id"),
                "seller": row.get("seller"),
                "buyer": row.get("buyer"),
                "price_ticks": row.get("price_ticks"),
                "lots": row.get("lots"),
            }
            for row in rows
        ],
        "Every fill identity, seller, buyer, price and quantity must match the fixture.",
        identifier=identifier,
    )


def _check_book_state(
    report: Report,
    expected: Mapping[str, Any],
    evidence: Mapping[str, Any],
) -> Optional[Dict[str, Any]]:
    try:
        observed_document = oracle.normalize_book_document(evidence["state"])
    except (TypeError, ValueError, KeyError) as exc:
        report.add_check(
            "book.state",
            STATUS_FAIL,
            expected["expected_document"],
            evidence["state"],
            f"state.json is not a valid canonical book document: {exc}",
            identifier="state.json",
        )
        return None

    diffs = _book_diffs("book", expected["expected_document"], observed_document)
    first_order_id = None
    for field, _, _ in diffs:
        match = re.search(r"\.orders\.([^.]*)", field)
        if match:
            first_order_id = match.group(1)
            break
    report.record_diffs(
        "book.state",
        diffs,
        expected["expected_document"],
        observed_document,
        "Final accepted order book must match the fixture, including terminal orders.",
        identifier=first_order_id or ("book" if diffs else None),
    )
    return observed_document


def _check_book_invariants(
    report: Report,
    observed_document: Optional[Mapping[str, Any]],
) -> None:
    if observed_document is None:
        report.add_check(
            "book.invariant",
            STATUS_BLOCKED,
            "original = executed + cancelled + open for every order",
            "state.json could not be normalized",
            "Invariant cannot be checked on an invalid canonical document.",
            identifier="state.json",
        )
        return
    diffs: List[Tuple[str, Any, Any]] = []
    identifier: Optional[str] = None
    for order in observed_document["orders"]:
        order_id = order["order_id"]
        quantity = order["quantity_lots"]
        executed = order["executed_lots"]
        cancelled = order["cancelled_lots"]
        remaining = order["remaining_lots"]
        if any(
            not oracle.is_integer(value) or value < 0
            for value in (quantity, executed, cancelled, remaining)
        ):
            diffs.append((f"book.orders.{order_id}.quantities", "non-negative integers", order))
            identifier = identifier or order_id
            continue
        if remaining != quantity - executed - cancelled:
            diffs.append(
                (
                    f"book.orders.{order_id}.invariant",
                    quantity,
                    executed + cancelled + remaining,
                )
            )
            identifier = identifier or order_id
        expected_status = oracle.derive_status(quantity, executed, cancelled)
        if order["status"] != expected_status:
            diffs.append((f"book.orders.{order_id}.status", expected_status, order["status"]))
            identifier = identifier or order_id
    report.record_diffs(
        "book.invariant",
        diffs,
        "original = executed + cancelled + open; status reflects quantities",
        "checked",
        "Quantity conservation holds for every accepted order.",
        identifier=identifier,
    )


def _check_book_execution_reconciliation(
    report: Report,
    observed_document: Optional[Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
) -> None:
    if observed_document is None:
        report.add_check(
            "book.executions_reconcile",
            STATUS_BLOCKED,
            "book executed lots equal the sum of canonical executions",
            "state.json could not be normalized",
            "The book cannot be reconciled to executions.",
            identifier="state.json",
        )
        return
    state_orders = {
        order["order_id"]: order for order in observed_document["orders"]
    }
    totals: Dict[str, int] = {}
    diffs: List[Tuple[str, Any, Any]] = []
    identifier: Optional[str] = None
    for row in rows:
        lots = row.get("lots")
        if not oracle.is_integer(lots):
            continue
        for key in ("order_id", "maker_order_id"):
            order_id = row.get(key)
            if not isinstance(order_id, str) or order_id not in state_orders:
                diffs.append((f"executions.{row.get('execution_id')}.{key}", "existing order", order_id))
                identifier = identifier or str(row.get("execution_id"))
                continue
            totals[order_id] = totals.get(order_id, 0) + lots
    for order_id, order in state_orders.items():
        observed_executed = totals.get(order_id, 0)
        if order.get("executed_lots") != observed_executed:
            diffs.append((f"book.orders.{order_id}.executed_lots", order.get("executed_lots"), observed_executed))
            identifier = identifier or order_id
    report.record_diffs(
        "book.executions_reconcile",
        diffs,
        "book executed lots equal the sum of canonical executions",
        {order_id: totals.get(order_id, 0) for order_id in state_orders},
        "The persisted book must agree with the fills in the journal export.",
        identifier=identifier,
    )


def _check_book_hash(
    report: Report,
    expected: Mapping[str, Any],
    evidence: Mapping[str, Any],
    observed_document: Optional[Mapping[str, Any]],
) -> None:
    if observed_document is None:
        report.add_check(
            "book.canonical_hash",
            STATUS_BLOCKED,
            expected["expected_hash"],
            "state.json could not be normalized",
            "The canonical hash cannot be computed.",
            identifier="book_hash",
        )
        report.add_check(
            "book.hash_evidence",
            STATUS_BLOCKED,
            "book_hash.txt, manifest and book_position agree",
            "state.json could not be normalized",
            "Hash evidence cannot be checked.",
            identifier="book_hash",
        )
        return

    observed_text = evidence["state_text"].rstrip("\n")
    canonical_text = oracle.canonical_book_text(observed_document)
    observed_hash = oracle.canonical_book_hash(observed_document)
    diffs: List[Tuple[str, Any, Any]] = []
    identifier: Optional[str] = None

    if observed_text != canonical_text:
        diffs.append(("book.canonical_text", "canonical bytes", observed_text))
        identifier = identifier or "state.json"
    if observed_hash != expected["expected_hash"]:
        diffs.append(("book.book_hash", expected["expected_hash"], observed_hash))
        identifier = identifier or "book_hash"
    report.record_diffs(
        "book.canonical_hash",
        diffs,
        {"book_hash": expected["expected_hash"], "canonical_text": canonical_text},
        {"book_hash": observed_hash, "canonical_text": observed_text},
        "sha256 of the canonical book document must equal the fixture expectation.",
        identifier=identifier,
    )

    hash_diffs: List[Tuple[str, Any, Any]] = []
    hash_identifier: Optional[str] = None
    raw_hash_text = evidence["book_hash_text"]
    stripped = raw_hash_text.strip()
    if raw_hash_text != stripped:
        hash_diffs.append(("book_hash.txt.format", "64 hex characters, no newline", raw_hash_text))
        hash_identifier = hash_identifier or "book_hash.txt"
    if not _HEX64_RE.match(stripped):
        hash_diffs.append(("book_hash.txt", "64 lowercase hex characters", stripped))
        hash_identifier = hash_identifier or "book_hash.txt"
    elif stripped != observed_hash:
        hash_diffs.append(("book_hash.txt", observed_hash, stripped))
        hash_identifier = hash_identifier or "book_hash.txt"

    manifest_hash = evidence["manifest"].get("book_hash")
    if manifest_hash != observed_hash:
        hash_diffs.append(("manifest.book_hash", observed_hash, manifest_hash))
        hash_identifier = hash_identifier or "manifest.book_hash"
    position_hash = evidence["book_position"].get("last_book_hash")
    if position_hash != observed_hash:
        hash_diffs.append(("book_position.last_book_hash", observed_hash, position_hash))
        hash_identifier = hash_identifier or "book_position.last_book_hash"
    if evidence["manifest"].get("last_sequence") != observed_document["last_sequence"]:
        hash_diffs.append(
            (
                "manifest.last_sequence",
                observed_document["last_sequence"],
                evidence["manifest"].get("last_sequence"),
            )
        )
        hash_identifier = hash_identifier or "manifest.last_sequence"
    if evidence["book_position"].get("last_sequence") != observed_document["last_sequence"]:
        hash_diffs.append(
            (
                "book_position.last_sequence",
                observed_document["last_sequence"],
                evidence["book_position"].get("last_sequence"),
            )
        )
        hash_identifier = hash_identifier or "book_position.last_sequence"

    snapshots = evidence["snapshots"]
    previous_snapshot_seq: Optional[int] = None
    for index, snapshot in enumerate(snapshots):
        snapshot_seq = snapshot.get("snapshot_seq")
        if not oracle.is_integer(snapshot_seq) or snapshot_seq <= 0:
            hash_diffs.append(
                (f"snapshots[{index}].snapshot_seq", "positive integer", snapshot_seq)
            )
            hash_identifier = hash_identifier or f"snapshots[{index}].snapshot_seq"
        elif previous_snapshot_seq is not None and snapshot_seq <= previous_snapshot_seq:
            hash_diffs.append(
                (
                    f"snapshots[{index}].snapshot_seq",
                    f"> {previous_snapshot_seq}",
                    snapshot_seq,
                )
            )
            hash_identifier = hash_identifier or f"snapshots[{index}].snapshot_seq"
        if oracle.is_integer(snapshot_seq):
            previous_snapshot_seq = snapshot_seq
        if not _HEX64_RE.match(str(snapshot.get("canonical_hash"))):
            hash_diffs.append(
                (f"snapshots[{index}].canonical_hash", "64 lowercase hex characters", snapshot.get("canonical_hash"))
            )
            hash_identifier = hash_identifier or f"snapshots[{index}].canonical_hash"
        if not _HEX64_RE.match(str(snapshot.get("checksum"))):
            hash_diffs.append(
                (f"snapshots[{index}].checksum", "64 lowercase hex characters", snapshot.get("checksum"))
            )
            hash_identifier = hash_identifier or f"snapshots[{index}].checksum"

    final_snapshot = snapshots[-1] if snapshots else None
    if final_snapshot is not None:
        final_seq = final_snapshot.get("snapshot_seq")
        if oracle.is_integer(final_seq) and final_seq == observed_document["last_sequence"]:
            if final_snapshot.get("canonical_hash") != observed_hash:
                hash_diffs.append(
                    ("snapshots[-1].canonical_hash", observed_hash, final_snapshot.get("canonical_hash"))
                )
                hash_identifier = hash_identifier or "snapshots[-1].canonical_hash"
            if final_snapshot.get("order_count") != len(observed_document["orders"]):
                hash_diffs.append(
                    (
                        "snapshots[-1].order_count",
                        len(observed_document["orders"]),
                        final_snapshot.get("order_count"),
                    )
                )
                hash_identifier = hash_identifier or "snapshots[-1].order_count"
        elif oracle.is_integer(final_seq) and final_seq > observed_document["last_sequence"]:
            hash_diffs.append(
                (
                    "snapshots[-1].snapshot_seq",
                    f"<= {observed_document['last_sequence']}",
                    final_seq,
                )
            )
            hash_identifier = hash_identifier or "snapshots[-1].snapshot_seq"

    report.record_diffs(
        "book.hash_evidence",
        hash_diffs,
        "book_hash.txt = manifest.book_hash = book_position.last_book_hash; "
        "a snapshot at the final sequence must agree with the final canonical hash",
        {
            "book_hash.txt": stripped,
            "manifest.book_hash": manifest_hash,
            "book_position.last_book_hash": position_hash,
            "final_snapshot": final_snapshot,
        },
        "Every exported hash artefact must agree with the canonical book.",
        identifier=hash_identifier,
    )
    return


def _check_turnover(
    report: Report,
    expected: Mapping[str, Any],
    observed_accounting: Mapping[str, Any],
) -> None:
    expected_turnover = expected["expected_turnover"]
    observed_turnover = observed_accounting["turnover_usd_cents"]
    diffs: List[Tuple[str, Any, Any]] = []
    if observed_turnover != expected_turnover:
        diffs.append(
            ("turnover.buyer_turnover_usd_cents", expected_turnover, observed_turnover)
        )
    report.record_diffs(
        "turnover.buyer_turnover",
        diffs,
        expected_turnover,
        observed_turnover,
        "Buyer turnover is the sum of price_ticks * quantity_lots over unique buy-side executions.",
        identifier="turnover.buyer_turnover_usd_cents" if diffs else None,
    )

    expected_utilization = expected["expected_utilization"]
    observed_utilization = observed_accounting["utilization_bps"]
    utilization_diffs: List[Tuple[str, Any, Any]] = []
    if observed_utilization != expected_utilization:
        utilization_diffs.append(
            ("turnover.utilization_bps", expected_utilization, observed_utilization)
        )
    report.record_diffs(
        "turnover.utilization",
        utilization_diffs,
        expected_utilization,
        observed_utilization,
        "Utilization bps = floor(turnover * 10000 / limit).",
        identifier="turnover.utilization_bps" if utilization_diffs else None,
    )


def _check_alerts(
    report: Report,
    expected: Mapping[str, Any],
    observed_accounting: Mapping[str, Any],
) -> None:
    expected_alerts = expected["expected_alerts"]
    observed_alerts = observed_accounting["alerts"]
    diffs = _alert_diffs("alerts", expected_alerts, observed_alerts)
    expected_counts = expected["expected_counts"]
    observed_counts = observed_accounting["counts"]
    for threshold in ("80", "100"):
        if expected_counts.get(threshold) != observed_counts.get(threshold):
            diffs.append(
                (f"alerts.counts.{threshold}", expected_counts.get(threshold), observed_counts.get(threshold))
            )
    identifier = None
    if diffs:
        for alert in expected_alerts:
            if alert.get("trigger_execution_id"):
                identifier = alert["trigger_execution_id"]
                break
        if identifier is None and observed_alerts:
            identifier = observed_alerts[0].get("trigger_execution_id")
    report.record_diffs(
        "alerts.expected_and_counts",
        diffs,
        {"alerts": expected_alerts, "counts": expected_counts},
        {"alerts": observed_alerts, "counts": observed_counts},
        "Threshold 80 and 100 alerts are emitted once per buyer/session in ascending order "
        "with the triggering execution identity.",
        identifier=identifier,
    )


def _check_resting_remainders(
    report: Report,
    expected: Mapping[str, Any],
    observed_document: Optional[Mapping[str, Any]],
) -> None:
    if observed_document is None:
        report.add_check(
            "resting.remainders",
            STATUS_BLOCKED,
            expected["expected_open_by_account"],
            "state.json could not be normalized",
            "Resting remainders cannot be compared.",
            identifier="state.json",
        )
        return
    observed_open: Dict[str, int] = {}
    for order in observed_document["orders"]:
        if order["remaining_lots"]:
            observed_open[order["account"]] = observed_open.get(order["account"], 0) + order["remaining_lots"]
    expected_open = expected["expected_open_by_account"]
    diffs: List[Tuple[str, Any, Any]] = []
    first_account = None
    for account in sorted(set(expected_open) | set(observed_open)):
        if expected_open.get(account, 0) != observed_open.get(account, 0):
            diffs.append(
                (
                    f"resting.{account}.open_lots",
                    expected_open.get(account, 0),
                    observed_open.get(account, 0),
                )
            )
            first_account = first_account or account
    report.record_diffs(
        "resting.remainders",
        diffs,
        expected_open,
        observed_open,
        "Resting remainders per account must match the fixture.",
        identifier=f"resting.{first_account}.open_lots" if first_account else None,
    )


# --------------------------------------------------------------------------- verdict assembly


def _observed_positions(
    evidence: Optional[Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    raw_deliveries: int,
) -> Dict[str, Any]:
    if evidence is None:
        return {}
    events = evidence["events"]
    return {
        "last_sequence": evidence["manifest"].get("last_sequence"),
        "command_count": len(evidence["commands"]),
        "receipt_count": len(evidence["receipts"]),
        "event_count": len(events),
        "snapshot_count": len(evidence["snapshots"]),
        "canonical_execution_count": len(rows),
        "raw_delivery_count": raw_deliveries,
        "last_event_id": events[-1].get("event_id") if events else None,
        "last_execution_id": rows[-1].get("execution_id") if rows else None,
    }


def _expected_positions(expected: Mapping[str, Any], fixture: Mapping[str, Any]) -> Dict[str, Any]:
    oracle_run = expected["oracle_run"]
    return {
        "last_sequence": oracle_run.last_sequence,
        "command_count": len(fixture.get("commands", [])),
        "receipt_count": len(oracle_run.receipts),
        "event_count": len(oracle_run.events),
        "snapshot_count": len(oracle_run.snapshots),
        "canonical_execution_count": len(expected["expected_fills"]),
        "raw_delivery_count": len(expected["expected_fills"]),
        "last_event_id": oracle_run.events[-1].get("event_id") if oracle_run.events else None,
        "last_execution_id": expected["expected_fills"][-1]["execution_id"] if expected["expected_fills"] else None,
    }


def _build_verdict(
    *,
    fixture_id: str,
    fixture_path: str,
    run_directory: str,
    report: Report,
    expected: Optional[Mapping[str, Any]],
    evidence: Optional[Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    extraction: Mapping[str, Any],
    observed_accounting: Optional[Mapping[str, Any]],
    corrupted_with: Optional[str],
    corruption_detail: Optional[str],
) -> Dict[str, Any]:
    expected_turnover = expected["expected_turnover"] if expected else None
    expected_utilization = expected["expected_utilization"] if expected else None
    expected_limit = expected["limit_usd_cents"] if expected else None
    expected_alerts = expected["expected_alerts"] if expected else []
    expected_counts = expected["expected_counts"] if expected else {}
    observed_turnover = (
        observed_accounting["turnover_usd_cents"] if observed_accounting is not None else None
    )
    observed_utilization = (
        observed_accounting["utilization_bps"] if observed_accounting is not None else None
    )
    observed_alerts = observed_accounting["alerts"] if observed_accounting is not None else []
    observed_counts = observed_accounting["counts"] if observed_accounting is not None else {}

    verdict: Dict[str, Any] = {
        "schema_version": VERDICT_SCHEMA_VERSION,
        "fixture_id": fixture_id,
        "fixture_path": os.path.abspath(fixture_path),
        "run_directory": run_directory,
        "verdict": report.verdict,
        "exit_code": report.exit_code,
        "checks": report.checks,
        "differences": report.differences,
        "canonical_executions": [dict(row) for row in rows],
        "turnover": {
            "buyer_id": expected["buyer_id"] if expected else None,
            "limit_usd_cents": expected_limit,
            "limit_version": expected["limit_version"] if expected else None,
            "observed_usd_cents": observed_turnover,
            "expected_usd_cents": expected_turnover,
            "delta_usd_cents": _delta(expected_turnover, observed_turnover)
            if expected_turnover is not None and observed_turnover is not None
            else None,
            "utilization_bps_observed": observed_utilization,
            "utilization_bps_expected": expected_utilization,
        },
        "alerts": {
            "observed": observed_alerts,
            "expected": expected_alerts,
            "observed_counts": observed_counts,
            "expected_counts": expected_counts,
        },
        "source_positions": {
            "observed": _observed_positions(evidence, rows, extraction["raw_deliveries"]),
            "expected": _expected_positions(expected, expected["fixture"]) if expected else {},
            "compared": [
                "manifest.last_sequence",
                "commands.jsonl",
                "receipts.jsonl",
                "events.jsonl",
                "snapshots.jsonl",
                "state.json",
                "book_hash.txt",
            ],
        },
        "client_intents": report.client_intents,
        "first_mismatching_identifier": report.first_mismatching_identifier,
    }
    if corrupted_with is not None:
        verdict["corrupted_with"] = corrupted_with
        verdict["corruption_detail"] = corruption_detail
    return verdict


def _blocked_verdict(
    *,
    fixture_id: str,
    fixture_path: str,
    run_directory: str,
    report: Report,
    expected: Optional[Mapping[str, Any]],
    corrupted_with: Optional[str],
    corruption_detail: Optional[str],
) -> Dict[str, Any]:
    return _build_verdict(
        fixture_id=fixture_id,
        fixture_path=fixture_path,
        run_directory=run_directory,
        report=report,
        expected=expected,
        evidence=None,
        rows=[],
        extraction={"raw_deliveries": 0, "duplicate_deliveries": 0, "issues": []},
        observed_accounting=None,
        corrupted_with=corrupted_with,
        corruption_detail=corruption_detail,
    )


# --------------------------------------------------------------------------- public API


def verify(
    fixture_path: str,
    run_dir: str,
    corrupt: Optional[str] = None,
) -> Dict[str, Any]:
    """Verify ``run_dir`` against ``fixture_path`` and return a verdict dictionary."""

    run_directory = os.path.abspath(run_dir)
    report = Report()
    corrupted_with = corrupt if corrupt else None
    corruption_detail: Optional[str] = None

    # 1. Fixture.
    try:
        fixture = load_fixture(fixture_path)
        fixture_id = str(fixture.get("fixture_id"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        report.add_check(
            "fixture.available",
            STATUS_BLOCKED,
            os.path.abspath(fixture_path),
            str(exc),
            "The golden fixture could not be loaded; no expected values are available.",
            identifier="fixture",
        )
        return _blocked_verdict(
            fixture_id=os.path.splitext(os.path.basename(fixture_path))[0],
            fixture_path=fixture_path,
            run_directory=run_directory,
            report=report,
            expected=None,
            corrupted_with=corrupted_with,
            corruption_detail=corruption_detail,
        )

    try:
        expected = _prepare_expected(fixture)
    except (ValueError, KeyError, TypeError, oracle.OracleError) as exc:
        report.add_check(
            "fixture.replayable",
            STATUS_BLOCKED,
            "fixture can be replayed by the independent oracle",
            str(exc),
            "The fixture is incomplete or inconsistent; no trustworthy expected values are available.",
            identifier="fixture",
        )
        return _blocked_verdict(
            fixture_id=fixture_id,
            fixture_path=fixture_path,
            run_directory=run_directory,
            report=report,
            expected=None,
            corrupted_with=corrupted_with,
            corruption_detail=corruption_detail,
        )

    # 2. Evidence.
    try:
        evidence = load_evidence(run_dir)
    except EvidenceError as exc:
        report.add_check(
            "evidence.export_files_present",
            STATUS_BLOCKED,
            list(REQUIRED_EXPORT_FILES),
            {"missing_files": exc.missing_files, "error": exc.message},
            "The run directory is missing required export evidence or is unreadable; "
            "a PASS is impossible, so the verdict is BLOCKED.",
            identifier=exc.missing_files[0] if exc.missing_files else "run_directory",
        )
        return _blocked_verdict(
            fixture_id=fixture_id,
            fixture_path=fixture_path,
            run_directory=run_directory,
            report=report,
            expected=expected,
            corrupted_with=corrupted_with,
            corruption_detail=corruption_detail,
        )

    report.add_check(
        "evidence.export_files_present",
        STATUS_PASS,
        list(REQUIRED_EXPORT_FILES),
        "all required files present",
        "Every file named by docs/contracts/journal-export-v1.md is present.",
    )

    # 3. Optional negative-control injection, on the disposable in-memory evidence only.
    if corrupt:
        applied, corruption_detail = _apply_corruption(evidence, corrupt)
        report.add_check(
            "negative_control.injection_applied",
            STATUS_PASS if applied else STATUS_FAIL,
            corrupt,
            corruption_detail,
            "Corruption is applied to a disposable in-memory copy of the observed evidence; "
            "the run directory is never modified.",
            identifier="negative_control" if not applied else None,
        )
    elif corruption_detail is not None:
        corruption_detail = None

    extraction = _extract_executions(evidence["events"], fixture["session_id"])
    rows = extraction["rows"]
    observed_accounting = _observed_accounting(
        rows,
        expected["buyer_id"],
        expected["limit_usd_cents"],
        expected["limit_version"],
        fixture["session_id"],
    )

    # 4. Checks.  A failure is a real result; a blocked check means evidence is incomplete.
    _check_fixture_consistency(report, expected)
    _check_evidence_identity(report, fixture, evidence)
    _check_counts(report, evidence)
    _check_receipts(report, fixture, evidence, rows)
    _check_request_digests(report, fixture, evidence)
    _check_executions(report, fixture, evidence, extraction)
    _check_execution_match(report, expected, rows)
    observed_document = _check_book_state(report, expected, evidence)
    _check_book_invariants(report, observed_document)
    _check_book_execution_reconciliation(report, observed_document, rows)
    _check_book_hash(report, expected, evidence, observed_document)
    _check_turnover(report, expected, observed_accounting)
    _check_alerts(report, expected, observed_accounting)
    _check_resting_remainders(report, expected, observed_document)

    # A missing buyer-order identity is part of the expected fixture contract.
    expected_order_id = expected.get("expected_order_id")
    if expected_order_id is not None:
        receipt = next(
            (
                receipt
                for receipt in evidence["receipts"]
                if receipt.get("command_id") == fixture["expected"].get("command_id")
            ),
            None,
        )
        if receipt is None:
            report.add_check(
                "receipts.buy_order_identity",
                STATUS_BLOCKED,
                expected_order_id,
                None,
                "No durable receipt was exported for the fixture's buy command; the intent is unresolved.",
                identifier=expected_order_id,
            )
        else:
            order_id_diffs: List[Tuple[str, Any, Any]] = []
            if receipt.get("order_id") != expected_order_id:
                order_id_diffs.append(
                    ("receipts.buy_order.order_id", expected_order_id, receipt.get("order_id"))
                )
            report.record_diffs(
                "receipts.buy_order_identity",
                order_id_diffs,
                expected_order_id,
                receipt.get("order_id"),
                "The buy command must resolve to the fixture order identity.",
                identifier=expected_order_id if order_id_diffs else None,
            )

    return _build_verdict(
        fixture_id=fixture_id,
        fixture_path=fixture_path,
        run_directory=evidence["run_directory"],
        report=report,
        expected=expected,
        evidence=evidence,
        rows=rows,
        extraction=extraction,
        observed_accounting=observed_accounting,
        corrupted_with=corrupted_with,
        corruption_detail=corruption_detail,
    )


def write_verdict(verdict: Mapping[str, Any], out_dir: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "verdict.json")
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(verdict, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    return path


def _default_out_dir(run_dir: str) -> str:
    if os.path.isdir(run_dir):
        return run_dir
    return os.getcwd()


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify a Resilient Core Trading journal export against a golden fixture."
    )
    parser.add_argument("--fixture", required=True, help="path to the golden fixture JSON")
    parser.add_argument("--run", required=True, help="path to the engine export directory")
    parser.add_argument(
        "--corrupt",
        choices=CORRUPTION_MODES,
        help="negative-control corruption applied to the in-memory observed evidence",
    )
    parser.add_argument("--out", help="directory for verdict.json (default: the run directory)")
    parser.add_argument("--quiet", action="store_true", help="suppress the summary on stdout")
    args = parser.parse_args(argv)

    try:
        verdict = verify(args.fixture, args.run, corrupt=args.corrupt)
    except Exception as exc:  # pragma: no cover - defensive CLI boundary
        report = Report()
        report.add_check(
            "verifier.internal_error",
            STATUS_BLOCKED,
            "verification completes",
            f"{type(exc).__name__}: {exc}",
            "The verifier could not complete; evidence is effectively unavailable.",
            identifier="verifier",
        )
        verdict = _blocked_verdict(
            fixture_id=os.path.splitext(os.path.basename(args.fixture))[0],
            fixture_path=args.fixture,
            run_directory=os.path.abspath(args.run),
            report=report,
            expected=None,
            corrupted_with=args.corrupt,
            corruption_detail=None,
        )

    out_dir = args.out or _default_out_dir(args.run)
    try:
        verdict_path = write_verdict(verdict, out_dir)
    except OSError as exc:
        print(f"verifier: cannot write verdict.json: {exc}", file=sys.stderr)
        return EXIT_BLOCKED

    if not args.quiet:
        counts = {STATUS_PASS: 0, STATUS_FAIL: 0, STATUS_BLOCKED: 0}
        for check in verdict["checks"]:
            counts[check["status"]] = counts.get(check["status"], 0) + 1
        print(f"verdict={verdict['verdict']} exit={verdict['exit_code']} fixture={verdict['fixture_id']}")
        print(
            f"checks={len(verdict['checks'])} pass={counts[STATUS_PASS]} "
            f"fail={counts[STATUS_FAIL]} blocked={counts[STATUS_BLOCKED]}"
        )
        turnover = verdict["turnover"]
        print(
            "turnover_usd_cents: observed="
            f"{turnover['observed_usd_cents']} expected={turnover['expected_usd_cents']} "
            f"delta={turnover['delta_usd_cents']}"
        )
        print(f"first_mismatching_identifier={verdict['first_mismatching_identifier']}")
        if verdict.get("corrupted_with"):
            print(f"corrupted_with={verdict['corrupted_with']}")
        print(f"verdict written to {verdict_path}")

    return verdict["exit_code"]


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
