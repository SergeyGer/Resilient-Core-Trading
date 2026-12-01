"""Unit tests for the independent reference oracle.

Run from the repository root::

    python3 -m unittest discover -s tests/verification -p 'test_*.py' -v
"""

from __future__ import annotations

import copy
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(HERE))
if HERE not in sys.path:  # pragma: no cover - discover already inserts the start directory
    sys.path.insert(0, HERE)

import oracle  # noqa: E402  (local module)

TWO_FILL = os.path.join(REPO_ROOT, "fixtures", "two_fill.json")
ONE_FILL = os.path.join(REPO_ROOT, "fixtures", "one_fill.json")

TWO_FILL_BOOK_HASH = "6a073a87de5ac4c042e0858b45109fc73a02b1d393c23d243805b45a47dc1326"
ONE_FILL_BOOK_HASH = "d4877f4e9ba030dbabde8ea842093c3a21978b26230f10b2039c90d1ba80fd21"

TWO_FILL_CANONICAL_TEXT = (
    '{"book_id":"EURUSD","session_id":"fx1","last_sequence":3,"orders":['
    '{"order_id":"fx1/1","account":"S1","side":"SELL","price_ticks":11000,'
    '"quantity_lots":300,"executed_lots":300,"cancelled_lots":0,"remaining_lots":0,'
    '"status":"FILLED","sequence":1},'
    '{"order_id":"fx1/2","account":"S2","side":"SELL","price_ticks":11000,'
    '"quantity_lots":700,"executed_lots":300,"cancelled_lots":0,"remaining_lots":400,'
    '"status":"PARTIALLY_FILLED","sequence":2},'
    '{"order_id":"fx1/3","account":"B","side":"BUY","price_ticks":11000,'
    '"quantity_lots":600,"executed_lots":600,"cancelled_lots":0,"remaining_lots":0,'
    '"status":"FILLED","sequence":3}]}'
)

ONE_FILL_CANONICAL_TEXT = (
    '{"book_id":"EURUSD","session_id":"fx2","last_sequence":2,"orders":['
    '{"order_id":"fx2/1","account":"S","side":"SELL","price_ticks":11000,'
    '"quantity_lots":1000,"executed_lots":600,"cancelled_lots":0,"remaining_lots":400,'
    '"status":"PARTIALLY_FILLED","sequence":1},'
    '{"order_id":"fx2/2","account":"B","side":"BUY","price_ticks":11000,'
    '"quantity_lots":600,"executed_lots":600,"cancelled_lots":0,"remaining_lots":0,'
    '"status":"FILLED","sequence":2}]}'
)


def load(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def place(
    sequence: int,
    client_id: str,
    command_id: str,
    side: str,
    price_ticks: int,
    quantity_lots: int,
    *,
    session_id: str = "t",
    book_id: str = "EURUSD",
) -> dict:
    return {
        "command_seq": sequence,
        "operation": "PlaceLimit",
        "client_id": client_id,
        "command_id": command_id,
        "book_id": book_id,
        "session_id": session_id,
        "side": side,
        "price_ticks": price_ticks,
        "quantity_lots": quantity_lots,
    }


def cancel(
    sequence: int,
    client_id: str,
    command_id: str,
    order_id: str,
    *,
    session_id: str = "t",
    book_id: str = "EURUSD",
) -> dict:
    return {
        "command_seq": sequence,
        "operation": "CancelOrder",
        "client_id": client_id,
        "command_id": command_id,
        "book_id": book_id,
        "session_id": session_id,
        "order_id": order_id,
    }


class FixtureReplayTests(unittest.TestCase):
    def test_two_fill_fixture_matches_golden_economic_output(self) -> None:
        fixture = load(TWO_FILL)
        run = oracle.Oracle.replay_fixture(fixture)
        expected = fixture["expected"]

        self.assertEqual(run.last_sequence, 3)
        self.assertEqual(run.fills_for(expected["order_id"]), oracle.fixture_expected_fills(fixture))
        self.assertEqual(run.canonical_book(), oracle.fixture_expected_book_document(fixture))
        self.assertEqual(run.canonical_hash(), TWO_FILL_BOOK_HASH)
        self.assertEqual(oracle.fixture_expected_book_hash(fixture), TWO_FILL_BOOK_HASH)
        self.assertEqual(run.turnover["B"], expected["buyer_turnover_usd_cents"])
        self.assertEqual(run.utilization_bps_for("B"), expected["utilization_bps"])
        self.assertEqual(run.alerts_as_dicts(), expected["alerts"])
        self.assertEqual(run.invariant_errors(), [])

        buy_receipt = run.receipts[-1]
        self.assertEqual(buy_receipt["outcome"], oracle.OUTCOME_ACCEPTED)
        self.assertEqual(buy_receipt["order_id"], "fx1/3")
        self.assertEqual(buy_receipt["executed_lots"], 600)
        self.assertEqual(buy_receipt["remaining_lots"], 0)
        self.assertEqual(buy_receipt["execution_ids"], ["fx1/3/1", "fx1/3/2"])
        self.assertEqual(run.orders["fx1/1"].status, oracle.STATUS_FILLED)
        self.assertEqual(run.orders["fx1/2"].status, oracle.STATUS_PARTIALLY_FILLED)
        self.assertEqual(run.orders["fx1/2"].remaining_lots, 400)
        self.assertEqual(run.orders["fx1/3"].status, oracle.STATUS_FILLED)

        self.assertEqual(len(run.snapshots), len(fixture["commands"]))
        self.assertEqual(run.snapshots[-1]["snapshot_seq"], 3)
        self.assertEqual(run.snapshots[-1]["canonical_hash"], TWO_FILL_BOOK_HASH)
        self.assertEqual(run.snapshots[-1]["order_count"], 3)

    def test_one_fill_fixture_matches_golden_economic_output(self) -> None:
        fixture = load(ONE_FILL)
        run = oracle.Oracle.replay_fixture(fixture)
        expected = fixture["expected"]

        self.assertEqual(run.last_sequence, 2)
        self.assertEqual(run.fills_for(expected["order_id"]), oracle.fixture_expected_fills(fixture))
        self.assertEqual(run.canonical_book(), oracle.fixture_expected_book_document(fixture))
        self.assertEqual(run.canonical_hash(), ONE_FILL_BOOK_HASH)
        self.assertEqual(oracle.fixture_expected_book_hash(fixture), ONE_FILL_BOOK_HASH)
        self.assertEqual(run.turnover["B"], expected["buyer_turnover_usd_cents"])
        self.assertEqual(run.utilization_bps_for("B"), expected["utilization_bps"])
        self.assertEqual(run.alerts_as_dicts(), expected["alerts"])
        self.assertEqual(run.orders["fx2/1"].remaining_lots, 400)
        self.assertEqual(run.invariant_errors(), [])

    def test_canonical_text_and_hash_are_byte_stable(self) -> None:
        two = load(TWO_FILL)
        one = load(ONE_FILL)
        two_doc = oracle.fixture_expected_book_document(two)
        one_doc = oracle.fixture_expected_book_document(one)

        self.assertEqual(oracle.canonical_book_text(two_doc), TWO_FILL_CANONICAL_TEXT)
        self.assertEqual(oracle.canonical_book_text(one_doc), ONE_FILL_CANONICAL_TEXT)
        self.assertEqual(oracle.canonical_book_hash(two_doc), TWO_FILL_BOOK_HASH)
        self.assertEqual(oracle.canonical_book_hash(one_doc), ONE_FILL_BOOK_HASH)
        self.assertFalse(oracle.canonical_book_text(two_doc).endswith("\n"))
        self.assertEqual(json.loads(oracle.canonical_book_text(two_doc)), two_doc)
        self.assertRegex(TWO_FILL_BOOK_HASH, r"^[0-9a-f]{64}$")

        # Sorting is by sequence, independent of input order.
        shuffled = copy.deepcopy(two_doc)
        shuffled["orders"].reverse()
        self.assertEqual(oracle.canonical_book_text(shuffled), TWO_FILL_CANONICAL_TEXT)
        self.assertEqual(oracle.canonical_book_hash(shuffled), TWO_FILL_BOOK_HASH)

    def test_fixture_expected_hash_suggestion_is_used_when_present(self) -> None:
        fixture = load(TWO_FILL)
        with_suggestion = copy.deepcopy(fixture)
        with_suggestion["expected"]["book_hash"] = TWO_FILL_BOOK_HASH
        self.assertEqual(oracle.fixture_expected_book_hash(with_suggestion), TWO_FILL_BOOK_HASH)

    def test_canonical_serializer_rejects_invalid_order_fields(self) -> None:
        document = oracle.fixture_expected_book_document(load(TWO_FILL))
        cases = [
            ("quantity_lots", "300"),
            ("price_ticks", True),
            ("side", "HOLD"),
            ("status", "DONE"),
            ("remaining_lots", -1),
        ]
        for field, value in cases:
            with self.subTest(field=field):
                invalid = copy.deepcopy(document)
                invalid["orders"][0][field] = value
                with self.assertRaises(ValueError):
                    oracle.canonical_book_text(invalid)
        invalid = copy.deepcopy(document)
        invalid["last_sequence"] = "3"
        with self.assertRaises(ValueError):
            oracle.canonical_book_text(invalid)


class UnitConversionTests(unittest.TestCase):
    def test_notional_is_price_ticks_times_lots(self) -> None:
        self.assertEqual(oracle.EUR_PER_LOT, 100)
        self.assertEqual(oracle.TICKS_PER_USD, 10_000)
        self.assertEqual(oracle.notional_usd_cents(11_000, 300), 3_300_000)
        self.assertEqual(oracle.notional_usd_cents(11_000, 600), 6_600_000)
        self.assertEqual(oracle.notional_usd_cents(1, 1), 1)

    def test_utilization_uses_floor_integer_division(self) -> None:
        self.assertEqual(oracle.utilization_bps(6_600_000, 8_000_000), 8250)
        self.assertEqual(oracle.utilization_bps(1, 3), 3333)
        self.assertEqual(oracle.utilization_bps(0, 8_000_000), 0)
        self.assertEqual(oracle.utilization_bps(8_000_000, 8_000_000), 10_000)
        with self.assertRaises(ValueError):
            oracle.utilization_bps(-1, 8_000_000)
        with self.assertRaises(ValueError):
            oracle.utilization_bps(1, 0)

    def test_validation_rejects_non_positive_and_non_integer_values(self) -> None:
        for bad_price in (0, -1, 11_000.0, True, "11000", None):
            with self.subTest(price=bad_price):
                with self.assertRaises(oracle.ValidationError) as raised:
                    oracle.notional_usd_cents(bad_price, 1)
                self.assertEqual(raised.exception.reason, oracle.INVALID_PRICE_TICKS)
        for bad_lots in (0, -1, 1.5, True, "1", None):
            with self.subTest(lots=bad_lots):
                with self.assertRaises(oracle.ValidationError) as raised:
                    oracle.notional_usd_cents(11_000, bad_lots)
                self.assertEqual(raised.exception.reason, oracle.INVALID_QUANTITY_LOTS)
        with self.assertRaises(oracle.ValidationError) as raised:
            oracle.notional_usd_cents(1 << 62, 4)
        self.assertEqual(raised.exception.reason, oracle.OUT_OF_RANGE)


class MatchingRuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.oracle = oracle.Oracle(book_id="EURUSD", session_id="t")

    def submit(self, command: dict) -> dict:
        return self.oracle.submit(command, command_seq=command["command_seq"])

    def test_best_price_then_oldest_resting_order(self) -> None:
        self.submit(place(1, "S1", "s1", "SELL", 11_001, 100))
        self.submit(place(2, "S2", "s2", "SELL", 11_000, 100))
        self.submit(place(3, "B", "b1", "BUY", 11_000, 100))
        # 11,000 is the best ask, so S2 trades even though S1 arrived first.
        fill = self.oracle.fills_for("t/3")
        self.assertEqual(fill, [
            {"execution_id": "t/3/1", "seller": "S2", "buyer": "B", "price_ticks": 11_000, "lots": 100}
        ])
        self.assertEqual(self.oracle.depth("SELL"), [(11_001, ["t/1"])])
        self.assertEqual(self.oracle.orders["t/1"].status, oracle.STATUS_OPEN)
        self.assertEqual(self.oracle.orders["t/2"].status, oracle.STATUS_FILLED)

    def test_fifo_at_same_price_and_partial_fill_priority(self) -> None:
        self.submit(place(1, "S1", "s1", "SELL", 11_000, 100))
        self.submit(place(2, "S2", "s2", "SELL", 11_000, 100))
        self.submit(place(3, "B1", "b1", "BUY", 11_000, 50))
        self.assertEqual(self.oracle.depth("SELL"), [(11_000, ["t/1", "t/2"])])
        self.assertEqual(self.oracle.orders["t/1"].remaining_lots, 50)
        self.assertEqual(self.oracle.orders["t/1"].status, oracle.STATUS_PARTIALLY_FILLED)

        self.submit(place(4, "B2", "b2", "BUY", 11_000, 100))
        fills = self.oracle.fills_for("t/4")
        self.assertEqual(
            fills,
            [
                {"execution_id": "t/4/1", "seller": "S1", "buyer": "B2", "price_ticks": 11_000, "lots": 50},
                {"execution_id": "t/4/2", "seller": "S2", "buyer": "B2", "price_ticks": 11_000, "lots": 50},
            ],
        )
        self.assertEqual(self.oracle.orders["t/1"].status, oracle.STATUS_FILLED)
        self.assertEqual(self.oracle.orders["t/2"].remaining_lots, 50)
        self.assertEqual(self.oracle.depth("SELL"), [(11_000, ["t/2"])])

    def test_execution_price_is_the_resting_price(self) -> None:
        self.submit(place(1, "S", "s", "SELL", 11_000, 100))
        self.submit(place(2, "B", "b", "BUY", 11_005, 100))
        fill = self.oracle.fills_for("t/2")[0]
        self.assertEqual(fill["price_ticks"], 11_000)

    def test_unfilled_incoming_remainder_rests_at_limit_with_original_sequence(self) -> None:
        self.submit(place(1, "S", "s", "SELL", 11_000, 50))
        receipt = self.submit(place(2, "B", "b", "BUY", 11_001, 100))
        self.assertEqual(receipt["executed_lots"], 50)
        self.assertEqual(receipt["remaining_lots"], 50)
        self.assertEqual(self.oracle.depth("BUY"), [(11_001, ["t/2"])])
        resting = self.oracle.orders["t/2"]
        self.assertEqual((resting.sequence, resting.status, resting.remaining_lots), (2, "PARTIALLY_FILLED", 50))

        self.submit(place(3, "S2", "s2", "SELL", 11_001, 60))
        execution = self.oracle.executions_for("t/3")[0]
        self.assertEqual(execution.maker_order_id, "t/2")
        self.assertEqual(
            (execution.buyer, execution.seller, execution.price_ticks, execution.quantity_lots),
            ("B", "S2", 11_001, 50),
        )
        self.assertEqual(self.oracle.orders["t/2"].status, oracle.STATUS_FILLED)
        self.assertEqual(self.oracle.orders["t/3"].remaining_lots, 10)
        self.assertEqual(self.oracle.depth("SELL"), [(11_001, ["t/3"])])

    def test_sell_crosses_best_bid_in_price_order(self) -> None:
        self.submit(place(1, "B2", "b2", "BUY", 11_000, 100))
        self.submit(place(2, "B1", "b1", "BUY", 10_999, 100))
        self.submit(place(3, "S", "s", "SELL", 10_999, 150))
        fills = self.oracle.fills_for("t/3")
        self.assertEqual([fill["price_ticks"] for fill in fills], [11_000, 10_999])
        self.assertEqual([fill["buyer"] for fill in fills], ["B2", "B1"])
        self.assertEqual(self.oracle.depth("BUY"), [(10_999, ["t/2"])])
        self.assertEqual(self.oracle.orders["t/2"].remaining_lots, 50)

    def test_self_match_cancels_incoming_remainder_only(self) -> None:
        self.submit(place(1, "S1", "s1", "SELL", 11_000, 100))
        self.submit(place(2, "B", "own-sell", "SELL", 11_000, 50))
        receipt = self.submit(place(3, "B", "b", "BUY", 11_000, 200))

        self.assertEqual(receipt["outcome"], oracle.OUTCOME_ACCEPTED)
        self.assertEqual(receipt["reason"], oracle.SELF_MATCH)
        self.assertEqual(receipt["executed_lots"], 100)
        self.assertEqual(receipt["cancelled_lots"], 100)
        self.assertEqual(receipt["remaining_lots"], 0)
        self.assertEqual(receipt["execution_ids"], ["t/3/1"])
        self.assertEqual(self.oracle.fills_for("t/3"), [
            {"execution_id": "t/3/1", "seller": "S1", "buyer": "B", "price_ticks": 11_000, "lots": 100}
        ])
        incoming = self.oracle.orders["t/3"]
        self.assertEqual(incoming.status, oracle.STATUS_CANCELLED)
        self.assertEqual((incoming.executed_lots, incoming.cancelled_lots, incoming.remaining_lots), (100, 100, 0))
        # The earlier third-party fill stands and the own resting order keeps its position.
        own = self.oracle.orders["t/2"]
        self.assertEqual((own.status, own.quantity_lots, own.executed_lots, own.remaining_lots), ("OPEN", 50, 0, 50))
        self.assertEqual(self.oracle.depth("SELL"), [(11_000, ["t/2"])])
        events = [event["event_type"] for event in self.oracle.events if event["command_seq"] == 3]
        self.assertEqual(events, ["OrderAccepted", "TradeExecuted", "OrderCancelled"])

    def test_self_match_as_first_maker_cancels_without_a_fill(self) -> None:
        self.submit(place(1, "B", "own-sell", "SELL", 11_000, 100))
        receipt = self.submit(place(2, "B", "b", "BUY", 11_000, 100))
        self.assertEqual(receipt["reason"], oracle.SELF_MATCH)
        self.assertEqual((receipt["executed_lots"], receipt["cancelled_lots"], receipt["remaining_lots"]), (0, 100, 0))
        self.assertEqual(self.oracle.fills_for("t/2"), [])
        self.assertEqual(self.oracle.orders["t/2"].status, oracle.STATUS_CANCELLED)
        self.assertEqual(self.oracle.orders["t/1"].status, oracle.STATUS_OPEN)
        self.assertEqual(self.oracle.turnover.get("B", 0), 0)

    def test_cancel_ownership_and_terminal_rejections(self) -> None:
        self.submit(place(1, "S", "s", "SELL", 11_000, 100))
        not_owner = self.submit(cancel(2, "B", "c1", "t/1"))
        self.assertEqual(not_owner["outcome"], oracle.OUTCOME_REJECTED)
        self.assertEqual(not_owner["reason"], oracle.NOT_ORDER_OWNER)
        self.assertEqual(self.oracle.orders["t/1"].status, oracle.STATUS_OPEN)
        self.assertEqual(self.oracle.depth("SELL"), [(11_000, ["t/1"])])

        accepted = self.submit(cancel(3, "S", "c2", "t/1"))
        self.assertEqual(accepted["outcome"], oracle.OUTCOME_ACCEPTED)
        self.assertEqual(accepted["cancelled_lots"], 100)
        self.assertEqual(accepted["executed_lots"], 0)
        self.assertEqual(self.oracle.orders["t/1"].status, oracle.STATUS_CANCELLED)
        self.assertEqual(self.oracle.depth("SELL"), [])
        self.assertEqual(self.oracle.orders["t/1"].remaining_lots, 0)

        again = self.submit(cancel(4, "S", "c3", "t/1"))
        self.assertEqual(again["outcome"], oracle.OUTCOME_REJECTED)
        self.assertEqual(again["reason"], oracle.ORDER_NOT_OPEN)
        unknown = self.submit(cancel(5, "S", "c4", "t/999"))
        self.assertEqual(unknown["outcome"], oracle.OUTCOME_REJECTED)
        self.assertEqual(unknown["reason"], oracle.UNKNOWN_ORDER)

    def test_retransmitted_cancel_returns_original_receipt(self) -> None:
        self.submit(place(1, "S", "s", "SELL", 11_000, 100))
        original = self.submit(cancel(2, "S", "cancel-1", "t/1"))
        retried = self.submit(cancel(3, "S", "cancel-1", "t/1"))
        self.assertEqual(retried["outcome"], oracle.OUTCOME_DUPLICATE)
        self.assertEqual(retried["command_seq"], 3)
        self.assertEqual(retried["order_id"], original["order_id"])
        self.assertEqual(retried["cancelled_lots"], original["cancelled_lots"])
        self.assertEqual(retried["execution_ids"], [])
        self.assertEqual(self.oracle.orders["t/1"].status, oracle.STATUS_CANCELLED)
        self.assertEqual(len(self.oracle.orders), 1)

    def test_cancel_of_filled_order_is_rejected(self) -> None:
        self.submit(place(1, "S", "s", "SELL", 11_000, 100))
        self.submit(place(2, "B", "b", "BUY", 11_000, 100))
        receipt = self.submit(cancel(3, "S", "c", "t/1"))
        self.assertEqual(receipt["outcome"], oracle.OUTCOME_REJECTED)
        self.assertEqual(receipt["reason"], oracle.ORDER_NOT_OPEN)
        self.assertEqual(self.oracle.orders["t/1"].status, oracle.STATUS_FILLED)

    def test_idempotent_placement_and_payload_conflict(self) -> None:
        command = place(1, "B", "buy-1", "BUY", 10_000, 10)
        first = self.submit(command)
        self.assertEqual(first["outcome"], oracle.OUTCOME_ACCEPTED)
        self.assertEqual(first["order_id"], "t/1")

        duplicate = self.submit(copy.deepcopy(command) | {"command_seq": 2})
        self.assertEqual(duplicate["outcome"], oracle.OUTCOME_DUPLICATE)
        self.assertEqual(duplicate["order_id"], "t/1")
        self.assertEqual(duplicate["executed_lots"], first["executed_lots"])
        self.assertEqual(len(self.oracle.orders), 1)

        conflict = self.submit(copy.deepcopy(command) | {"command_seq": 3, "quantity_lots": 20})
        self.assertEqual(conflict["outcome"], oracle.OUTCOME_CONFLICT)
        self.assertEqual(conflict["reason"], oracle.IDEMPOTENCY_CONFLICT)
        self.assertEqual(len(self.oracle.orders), 1)
        self.assertEqual(self.oracle.orders["t/1"].quantity_lots, 10)

        duplicate_again = self.submit(copy.deepcopy(command) | {"command_seq": 4})
        self.assertEqual(duplicate_again["outcome"], oracle.OUTCOME_DUPLICATE)
        self.assertEqual(len(self.oracle.orders), 1)

    def test_idempotent_retry_replays_original_execution_ids(self) -> None:
        self.submit(place(1, "S", "s", "SELL", 11_000, 100))
        command = place(2, "B", "b", "BUY", 11_000, 100)
        first = self.submit(command)
        retried = self.submit(copy.deepcopy(command) | {"command_seq": 3})
        self.assertEqual(first["execution_ids"], ["t/2/1"])
        self.assertEqual(retried["outcome"], oracle.OUTCOME_DUPLICATE)
        self.assertEqual(retried["execution_ids"], ["t/2/1"])
        self.assertEqual(len(self.oracle.executions), 1)

    def test_bounds_reject_without_consuming_a_sequence(self) -> None:
        cases = [
            (place(1, "B", "b1", "BUY", 0, 10), oracle.INVALID_PRICE_TICKS),
            (place(1, "B", "b2", "BUY", 11_000, 0), oracle.INVALID_QUANTITY_LOTS),
            (place(1, "B", "b3", "BUY", 11_000, 1.5), oracle.INVALID_QUANTITY_LOTS),
            (place(1, "B", "b4", "HOLD", 11_000, 10), oracle.INVALID_SIDE),
            (place(1, "B", "b5", "BUY", 1 << 62, 4), oracle.OUT_OF_RANGE),
        ]
        for command, reason in cases:
            with self.subTest(reason=reason):
                with self.assertRaises(oracle.ValidationError) as raised:
                    self.oracle.submit(copy.deepcopy(command), command_seq=1)
                self.assertEqual(raised.exception.reason, reason)
                self.assertEqual(self.oracle.next_sequence, 1)
                self.assertEqual(self.oracle.orders, {})

        accepted = self.submit(place(1, "S", "s", "SELL", 11_000, 10))
        self.assertEqual(accepted["outcome"], oracle.OUTCOME_ACCEPTED)
        self.assertEqual(self.oracle.next_sequence, 2)

    def test_sequence_and_stream_validation(self) -> None:
        with self.assertRaises(oracle.SequenceError):
            self.oracle.submit(place(2, "B", "b", "BUY", 11_000, 10), command_seq=2)
        with self.assertRaises(oracle.ValidationError):
            self.oracle.submit(
                place(1, "B", "b", "BUY", 11_000, 10, book_id="OTHER"), command_seq=1
            )
        with self.assertRaises(oracle.ValidationError):
            self.oracle.submit(
                place(1, "B", "b", "BUY", 11_000, 10, session_id="other"), command_seq=1
            )

    def test_invariants_hold_after_every_operation(self) -> None:
        self.submit(place(1, "S1", "s1", "SELL", 11_000, 300))
        self.submit(place(2, "S2", "s2", "SELL", 11_000, 700))
        self.submit(place(3, "B", "b", "BUY", 11_000, 600))
        self.submit(cancel(4, "S2", "c", "t/2"))
        for order in self.oracle.orders.values():
            self.assertEqual(
                order.quantity_lots,
                order.executed_lots + order.cancelled_lots + order.remaining_lots,
            )
        self.assertEqual(self.oracle.invariant_errors(), [])
        self.assertEqual(self.oracle.orders["t/2"].status, oracle.STATUS_CANCELLED)
        self.assertEqual(self.oracle.depth("SELL"), [])


class PostTradeTests(unittest.TestCase):
    def test_threshold_crossing_rule_at_the_boundary(self) -> None:
        limit = 10_000_000
        self.assertTrue(oracle.threshold_crossed(7_999_999, 8_000_000, 80, limit))
        self.assertFalse(oracle.threshold_crossed(8_000_000, 9_000_000, 80, limit))
        self.assertFalse(oracle.threshold_crossed(7_999_999, 7_999_999, 80, limit))
        self.assertTrue(oracle.threshold_crossed(0, 10_000_000, 100, limit))
        self.assertFalse(oracle.threshold_crossed(0, 9_999_999, 100, limit))

    def test_one_fill_can_cross_both_thresholds_in_order(self) -> None:
        run = oracle.Oracle(
            session_id="t", limits={"B": 1_000_000}, initial_turnover={"B": 0}
        )
        run.submit(place(1, "S", "s", "SELL", 11_000, 1_000), command_seq=1)
        run.submit(place(2, "B", "b", "BUY", 11_000, 1_000), command_seq=2)
        alerts = run.alerts_as_dicts()
        self.assertEqual([alert["threshold_percent"] for alert in alerts], [80, 100])
        self.assertTrue(all(alert["trigger_execution_id"] == "t/2/1" for alert in alerts))
        self.assertTrue(all(alert["turnover_usd_cents"] == 11_000_000 for alert in alerts))
        self.assertEqual(run.utilization_bps_for("B"), 110_000)

    def test_alerts_are_emitted_once_per_buyer_and_session(self) -> None:
        run = oracle.Oracle(session_id="t", limits={"B": 8_000_000})
        run.submit(place(1, "S1", "s1", "SELL", 11_000, 1_000), command_seq=1)
        run.submit(place(2, "B", "b1", "BUY", 11_000, 600), command_seq=2)
        self.assertEqual([alert.threshold_percent for alert in run.alerts], [80])
        self.assertEqual(run.turnover["B"], 6_600_000)

        run.submit(place(3, "B", "b2", "BUY", 11_000, 200), command_seq=3)
        self.assertEqual([alert.threshold_percent for alert in run.alerts], [80, 100])
        self.assertEqual(run.alerts[1].trigger_execution_id, "t/3/1")
        self.assertEqual(run.turnover["B"], 8_800_000)

        run.submit(place(4, "B", "b3", "BUY", 11_000, 10), command_seq=4)
        self.assertEqual([alert.threshold_percent for alert in run.alerts], [80, 100])

    def test_alerts_are_per_buyer(self) -> None:
        run = oracle.Oracle(session_id="t", limits={"B1": 1_000_000, "B2": 1_000_000})
        run.submit(place(1, "S", "s", "SELL", 11_000, 1_000), command_seq=1)
        run.submit(place(2, "B1", "b1", "BUY", 11_000, 500), command_seq=2)
        run.submit(place(3, "B2", "b2", "BUY", 11_000, 500), command_seq=3)
        alerts = run.alerts_as_dicts()
        self.assertEqual(len(alerts), 4)
        self.assertEqual([alert["buyer_id"] for alert in alerts], ["B1", "B1", "B2", "B2"])
        self.assertEqual([alert["threshold_percent"] for alert in alerts], [80, 100, 80, 100])

    def test_sell_side_and_cancellations_do_not_change_buyer_turnover(self) -> None:
        run = oracle.Oracle(session_id="t", limits={"B": 8_000_000})
        run.submit(place(1, "B", "b", "BUY", 11_000, 100), command_seq=1)
        self.assertEqual(run.turnover.get("B"), 0)
        run.submit(place(2, "S", "s", "SELL", 11_000, 100), command_seq=2)
        self.assertEqual(run.turnover["B"], 1_100_000)
        run.submit(place(3, "B", "sell", "SELL", 11_000, 100), command_seq=3)
        run.submit(cancel(4, "B", "c", "t/3"), command_seq=4)
        self.assertEqual(run.turnover["B"], 1_100_000)

    def test_missing_limit_tracks_turnover_but_emits_no_alert(self) -> None:
        run = oracle.Oracle(session_id="t")
        run.submit(place(1, "S", "s", "SELL", 11_000, 100), command_seq=1)
        run.submit(place(2, "B", "b", "BUY", 11_000, 100), command_seq=2)
        self.assertEqual(run.turnover["B"], 1_100_000)
        self.assertEqual(run.alerts, [])
        self.assertIn("B", run.incomplete_buyers)
        self.assertIsNone(run.utilization_bps_for("B"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main(verbosity=2)
