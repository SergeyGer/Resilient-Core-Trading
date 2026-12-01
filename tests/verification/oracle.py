"""Independent reference matcher and post-trade calculator.

This module is deliberately self-contained: it does not import the production engine, any
production matching code or any third-party package.  It implements the binding rules from
``docs/specification/SPECIFICATION.md`` sections 01, 03, 04, 07 and 15 and the canonical
serialization from ``docs/contracts/canonical-book-v1.md``.

Integer units
-------------
* ``price_ticks``   -- 1 tick = 0.0001 USD per EUR
* ``quantity_lots`` -- 1 lot  = 100 EUR
* notional USD cents = ``price_ticks * quantity_lots``

Book representation
-------------------
Each side owns a sorted list of integer price levels (``bisect.insort``) and one FIFO
``collections.deque`` of resting ``Order`` objects per level.  There is no reuse of production
code and no floating point anywhere in the matching or accounting path.

Command semantics implemented here
----------------------------------
* PlaceLimit: best price first, oldest resting order first, execution at the resting price,
  partial fills retain priority, unfilled incoming remainder rests at its limit with its
  original sequence.
* Self match: if the next eligible maker belongs to the incoming account, the incoming
  remainder is cancelled with reason ``SELF_MATCH``.  Earlier third-party fills stand and the
  resting order keeps its queue position.
* CancelOrder: only the owner can cancel an open remainder; every other case is a recorded
  business rejection with a stable reason.
* Idempotency: a repeated ``(client_id, command_id)`` with the same canonical request returns
  the stored receipt as ``DUPLICATE``; a changed canonical request returns ``CONFLICT`` with
  reason ``IDEMPOTENCY_CONFLICT`` and changes no book state.

Receipts, events, order IDs, execution IDs and the canonical book document follow
``docs/contracts/journal-export-v1.md`` and ``docs/contracts/canonical-book-v1.md``.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from bisect import insort
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, Iterable, List, Mapping, Optional, Tuple

# --------------------------------------------------------------------------- constants

SCHEMA_VERSION = 1

TICKS_PER_USD = 10_000          # 0.0001 USD per EUR
EUR_PER_LOT = 100                # 1 lot = 100 EUR
MAX_INT64 = (1 << 63) - 1

SIDE_BUY = "BUY"
SIDE_SELL = "SELL"
SIDES = (SIDE_BUY, SIDE_SELL)

STATUS_OPEN = "OPEN"
STATUS_PARTIALLY_FILLED = "PARTIALLY_FILLED"
STATUS_FILLED = "FILLED"
STATUS_CANCELLED = "CANCELLED"
STATUSES = (STATUS_OPEN, STATUS_PARTIALLY_FILLED, STATUS_FILLED, STATUS_CANCELLED)

OUTCOME_ACCEPTED = "ACCEPTED"
OUTCOME_DUPLICATE = "DUPLICATE"
OUTCOME_REJECTED = "REJECTED"
OUTCOME_CONFLICT = "CONFLICT"
OUTCOMES = (OUTCOME_ACCEPTED, OUTCOME_DUPLICATE, OUTCOME_REJECTED, OUTCOME_CONFLICT)

# Stable business rejection reasons from docs/contracts/journal-export-v1.md.
SELF_MATCH = "SELF_MATCH"
INVALID_PRICE_TICKS = "INVALID_PRICE_TICKS"
INVALID_QUANTITY_LOTS = "INVALID_QUANTITY_LOTS"
INVALID_SIDE = "INVALID_SIDE"
OUT_OF_RANGE = "OUT_OF_RANGE"
UNKNOWN_ORDER = "UNKNOWN_ORDER"
NOT_ORDER_OWNER = "NOT_ORDER_OWNER"
ORDER_NOT_OPEN = "ORDER_NOT_OPEN"
IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"

STABLE_REASONS = frozenset(
    {
        SELF_MATCH,
        INVALID_PRICE_TICKS,
        INVALID_QUANTITY_LOTS,
        INVALID_SIDE,
        OUT_OF_RANGE,
        UNKNOWN_ORDER,
        NOT_ORDER_OWNER,
        ORDER_NOT_OPEN,
        IDEMPOTENCY_CONFLICT,
    }
)

#: Reason carried by an owner-initiated successful cancellation event.  The journal contract
#: lists stable *rejection* reasons only, so this is the documented v1 convention of this
#: oracle (see tests/verification/README.md, "Ambiguities").
OWNER_CANCELLED = "CANCELLED"

ALERT_THRESHOLDS: Tuple[int, ...] = (80, 100)

ORDER_FIELDS = (
    "order_id",
    "account",
    "side",
    "price_ticks",
    "quantity_lots",
    "executed_lots",
    "cancelled_lots",
    "remaining_lots",
    "status",
    "sequence",
)

BOOK_FIELDS = ("book_id", "session_id", "last_sequence", "orders")

_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")


# --------------------------------------------------------------------------- helpers


def is_integer(value: Any) -> bool:
    """True for JSON integers, excluding ``bool`` (which is an ``int`` subclass)."""

    return isinstance(value, int) and not isinstance(value, bool)


def notional_usd_cents(price_ticks: int, quantity_lots: int) -> int:
    """Return ``price_ticks * quantity_lots`` after validating both operands.

    The product is checked against signed 64-bit range, mirroring the "checked wide
    intermediates" rule in the specification.
    """

    if not is_integer(price_ticks) or price_ticks <= 0:
        raise ValidationError(INVALID_PRICE_TICKS, "price_ticks must be a positive integer")
    if not is_integer(quantity_lots) or quantity_lots <= 0:
        raise ValidationError(INVALID_QUANTITY_LOTS, "quantity_lots must be a positive integer")
    product = price_ticks * quantity_lots
    if product > MAX_INT64:
        raise ValidationError(OUT_OF_RANGE, "notional exceeds signed 64-bit range")
    return product


def utilization_bps(turnover_usd_cents: int, limit_usd_cents: int) -> int:
    """``floor(turnover * 10000 / limit)`` with integer arithmetic only."""

    if not is_integer(turnover_usd_cents) or turnover_usd_cents < 0:
        raise ValueError("turnover must be a non-negative integer")
    if not is_integer(limit_usd_cents) or limit_usd_cents <= 0:
        raise ValueError("limit must be a positive integer")
    return (turnover_usd_cents * 10_000) // limit_usd_cents


def threshold_crossed(previous_usd_cents: int, new_usd_cents: int, threshold: int, limit_usd_cents: int) -> bool:
    """Binding crossing rule: ``100*previous < T*limit <= 100*new``."""

    if not 0 < threshold <= 100:
        raise ValueError("threshold must be in 1..100")
    if not (is_integer(previous_usd_cents) and previous_usd_cents >= 0):
        raise ValueError("previous turnover must be a non-negative integer")
    if not (is_integer(new_usd_cents) and new_usd_cents >= previous_usd_cents):
        raise ValueError("new turnover must be a non-negative integer at least equal to previous")
    if not (is_integer(limit_usd_cents) and limit_usd_cents > 0):
        raise ValueError("limit must be a positive integer")
    return 100 * previous_usd_cents < threshold * limit_usd_cents <= 100 * new_usd_cents


def derive_order_id(session_id: str, sequence: int) -> str:
    return f"{session_id}/{sequence}"


def derive_execution_id(session_id: str, command_sequence: int, fill_ordinal: int) -> str:
    return f"{session_id}/{command_sequence}/{fill_ordinal}"


def derive_event_id(session_id: str, command_sequence: int, event_index: int) -> str:
    return f"{session_id}/{command_sequence}/{event_index}"


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def derive_status(quantity_lots: int, executed_lots: int, cancelled_lots: int) -> str:
    """Return the order status implied by its quantities."""

    if cancelled_lots > 0:
        return STATUS_CANCELLED
    if executed_lots == quantity_lots:
        return STATUS_FILLED
    if executed_lots > 0:
        return STATUS_PARTIALLY_FILLED
    return STATUS_OPEN


def _validate_identifier(name: str, value: Any, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and value == ""):
        raise ValueError(f"{name} must be a non-empty string")
    if not _IDENTIFIER_RE.match(value):
        raise ValueError(f"{name} contains characters outside the supported ASCII set: {value!r}")
    return value


# --------------------------------------------------------------------------- canonical book


def _json_string(value: str) -> str:
    """Minimal JSON string escaping exactly as required by canonical-book-v1.md."""

    if not isinstance(value, str):
        raise TypeError("canonical book string field must be str")
    out = ['"']
    for char in value:
        code = ord(char)
        if char == '"':
            out.append('\\"')
        elif char == "\\":
            out.append("\\\\")
        elif char == "\n":
            out.append("\\n")
        elif char == "\r":
            out.append("\\r")
        elif char == "\t":
            out.append("\\t")
        elif code < 0x20:
            out.append("\\u%04x" % code)
        else:
            out.append(char)
    out.append('"')
    return "".join(out)


def normalize_order_entry(order: Mapping[str, Any]) -> Dict[str, Any]:
    """Return a validated order entry with exactly the declared keys, in declared order."""

    if not isinstance(order, Mapping):
        raise ValueError("order entry must be an object")
    missing = [key for key in ORDER_FIELDS if key not in order]
    if missing:
        raise ValueError(f"order entry missing fields: {missing}")
    for key in ("order_id", "account"):
        if not isinstance(order[key], str) or order[key] == "":
            raise ValueError(f"order field {key!r} must be a non-empty string")
    if order["side"] not in SIDES:
        raise ValueError(f"order side must be one of {SIDES}")
    if order["status"] not in STATUSES:
        raise ValueError(f"order status must be one of {STATUSES}")
    for key in ("price_ticks", "quantity_lots", "executed_lots", "cancelled_lots", "remaining_lots", "sequence"):
        if not is_integer(order[key]):
            raise ValueError(f"order field {key!r} must be an integer")
    if order["price_ticks"] <= 0 or order["quantity_lots"] <= 0 or order["sequence"] <= 0:
        raise ValueError("price_ticks, quantity_lots and sequence must be positive")
    if order["executed_lots"] < 0 or order["cancelled_lots"] < 0 or order["remaining_lots"] < 0:
        raise ValueError("order quantities must be non-negative")
    normalized: Dict[str, Any] = {}
    for key in ORDER_FIELDS:
        normalized[key] = order[key]
    return normalized


def normalize_book_document(document: Mapping[str, Any]) -> Dict[str, Any]:
    """Validate and normalize a canonical book document.

    ``orders`` is sorted by ``sequence`` ascending.  No extra keys are carried.
    """

    if not isinstance(document, Mapping):
        raise ValueError("canonical book document must be an object")
    missing = [key for key in BOOK_FIELDS if key not in document]
    if missing:
        raise ValueError(f"canonical book document missing fields: {missing}")
    if not isinstance(document["orders"], Iterable) or isinstance(document["orders"], (str, bytes)):
        raise ValueError("orders must be an array")
    for key in ("book_id", "session_id"):
        if not isinstance(document[key], str) or document[key] == "":
            raise ValueError(f"canonical book field {key!r} must be a non-empty string")
    if not is_integer(document["last_sequence"]) or document["last_sequence"] < 0:
        raise ValueError("last_sequence must be a non-negative integer")
    try:
        orders = sorted(document["orders"], key=lambda entry: entry["sequence"])
    except (KeyError, TypeError) as exc:
        raise ValueError("every order entry must carry an integer sequence") from exc
    return {
        "book_id": document["book_id"],
        "session_id": document["session_id"],
        "last_sequence": document["last_sequence"],
        "orders": [normalize_order_entry(order) for order in orders],
    }


def canonical_book_text(document: Mapping[str, Any]) -> str:
    """Serialize a canonical book document byte-for-byte per canonical-book-v1.md."""

    normalized = normalize_book_document(document)
    parts: List[str] = [
        '{"book_id":',
        _json_string(normalized["book_id"]),
        ',"session_id":',
        _json_string(normalized["session_id"]),
        ',"last_sequence":',
        str(normalized["last_sequence"]),
        ',"orders":[',
    ]
    for index, order in enumerate(normalized["orders"]):
        if index:
            parts.append(",")
        parts.append('{"order_id":')
        parts.append(_json_string(order["order_id"]))
        parts.append(',"account":')
        parts.append(_json_string(order["account"]))
        parts.append(',"side":')
        parts.append(_json_string(order["side"]))
        parts.append(',"price_ticks":')
        parts.append(str(order["price_ticks"]))
        parts.append(',"quantity_lots":')
        parts.append(str(order["quantity_lots"]))
        parts.append(',"executed_lots":')
        parts.append(str(order["executed_lots"]))
        parts.append(',"cancelled_lots":')
        parts.append(str(order["cancelled_lots"]))
        parts.append(',"remaining_lots":')
        parts.append(str(order["remaining_lots"]))
        parts.append(',"status":')
        parts.append(_json_string(order["status"]))
        parts.append(',"sequence":')
        parts.append(str(order["sequence"]))
        parts.append("}")
    parts.append("]}")
    return "".join(parts)


def canonical_book_hash(document: Mapping[str, Any]) -> str:
    """``sha256(utf8(canonical_document))`` as 64 lowercase hex characters."""

    return sha256_hex(canonical_book_text(document))


# --------------------------------------------------------------------------- request digest


def canonical_request_for(command: Mapping[str, Any]) -> Dict[str, Any]:
    """Canonical validated domain fields for a command request.

    The command ID and client ID are the idempotency key, not payload, so they are excluded.
    Operation, book and session are included as required by the specification.  The returned
    object is dictionary-key sorted when hashed.
    """

    operation = command.get("operation")
    if operation == "PlaceLimit":
        return {
            "operation": "PlaceLimit",
            "book_id": command.get("book_id"),
            "session_id": command.get("session_id"),
            "side": command.get("side"),
            "price_ticks": command.get("price_ticks"),
            "quantity_lots": command.get("quantity_lots"),
        }
    if operation == "CancelOrder":
        return {
            "operation": "CancelOrder",
            "book_id": command.get("book_id"),
            "session_id": command.get("session_id"),
            "order_id": command.get("order_id"),
        }
    raise ValidationError("UNKNOWN_OPERATION", f"unsupported operation: {operation!r}")


def request_digest(canonical_request: Mapping[str, Any]) -> str:
    payload = json.dumps(canonical_request, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256_hex(payload)


# --------------------------------------------------------------------------- errors


class OracleError(Exception):
    """Base class for reference-oracle failures."""


class ValidationError(OracleError):
    """API-boundary validation failure; the command is not committed."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(f"{reason}: {message}")
        self.reason = reason
        self.message = message


class SequenceError(OracleError):
    """Provided command sequence is not the next committed sequence."""


# --------------------------------------------------------------------------- model objects


@dataclass
class Order:
    order_id: str
    account: str
    side: str
    price_ticks: int
    quantity_lots: int
    sequence: int
    executed_lots: int = 0
    cancelled_lots: int = 0
    status: str = STATUS_OPEN

    @property
    def remaining_lots(self) -> int:
        return self.quantity_lots - self.executed_lots - self.cancelled_lots

    def as_book_entry(self) -> Dict[str, Any]:
        return {
            "order_id": self.order_id,
            "account": self.account,
            "side": self.side,
            "price_ticks": self.price_ticks,
            "quantity_lots": self.quantity_lots,
            "executed_lots": self.executed_lots,
            "cancelled_lots": self.cancelled_lots,
            "remaining_lots": self.remaining_lots,
            "status": self.status,
            "sequence": self.sequence,
        }


@dataclass
class Execution:
    execution_id: str
    order_id: str
    maker_order_id: str
    buyer: str
    seller: str
    price_ticks: int
    quantity_lots: int
    fill_ordinal: int
    command_sequence: int

    def as_dict(self) -> Dict[str, Any]:
        return {
            "execution_id": self.execution_id,
            "order_id": self.order_id,
            "maker_order_id": self.maker_order_id,
            "buyer": self.buyer,
            "seller": self.seller,
            "price_ticks": self.price_ticks,
            "quantity_lots": self.quantity_lots,
            "fill_ordinal": self.fill_ordinal,
            "command_sequence": self.command_sequence,
        }

    def as_fill(self) -> Dict[str, Any]:
        """Fixture-style fill projection (execution ID, buyer, seller, price, lots)."""

        return {
            "execution_id": self.execution_id,
            "seller": self.seller,
            "buyer": self.buyer,
            "price_ticks": self.price_ticks,
            "lots": self.quantity_lots,
        }


@dataclass
class Alert:
    buyer_id: str
    session_id: str
    threshold_percent: int
    turnover_usd_cents: int
    limit_usd_cents: int
    limit_version: int
    trigger_execution_id: str
    command_sequence: int

    def as_dict(self) -> Dict[str, Any]:
        return {
            "buyer_id": self.buyer_id,
            "session_id": self.session_id,
            "threshold_percent": self.threshold_percent,
            "turnover_usd_cents": self.turnover_usd_cents,
            "limit_usd_cents": self.limit_usd_cents,
            "limit_version": self.limit_version,
            "trigger_execution_id": self.trigger_execution_id,
            "command_sequence": self.command_sequence,
        }


@dataclass
class Limit:
    limit_usd_cents: int
    limit_version: int = 1


# --------------------------------------------------------------------------- oracle


class Oracle:
    """Sorted-level, FIFO-deque reference matcher plus post-trade calculator."""

    def __init__(
        self,
        book_id: str = "EURUSD",
        session_id: str = "fx1",
        limits: Optional[Mapping[str, int]] = None,
        initial_turnover: Optional[Mapping[str, int]] = None,
        limit_version: int = 1,
    ) -> None:
        self.book_id = _validate_identifier("book_id", book_id)
        self.session_id = _validate_identifier("session_id", session_id)
        self.orders: Dict[str, Order] = {}
        self.executions: List[Execution] = []
        self.events: List[Dict[str, Any]] = []
        self.receipts: List[Dict[str, Any]] = []
        self.commands: List[Dict[str, Any]] = []
        self.snapshots: List[Dict[str, Any]] = []
        self.alerts: List[Alert] = []
        self.incomplete_buyers: set = set()
        self.data_quality: List[str] = []

        self.next_sequence = 1
        self.last_sequence = 0

        self._levels: Dict[str, Dict[int, Deque[Order]]] = {SIDE_BUY: {}, SIDE_SELL: {}}
        self._prices: Dict[str, List[int]] = {SIDE_BUY: [], SIDE_SELL: []}
        self._fill_count: Dict[int, int] = {}
        self._execution_ids: Dict[int, List[str]] = {}
        self._event_index: Dict[int, int] = {}
        self._idempotency: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._current_sequence = 0

        self.limits: Dict[str, Limit] = {}
        for buyer, limit_cents in (limits or {}).items():
            if not isinstance(buyer, str) or not buyer:
                raise ValueError("buyer identifier must be a non-empty string")
            if not is_integer(limit_cents) or limit_cents <= 0:
                raise ValueError("limit must be a positive integer number of USD cents")
            if not is_integer(limit_version) or limit_version <= 0:
                raise ValueError("limit_version must be a positive integer")
            self.limits[buyer] = Limit(limit_cents, limit_version)
        # Buyers with a configured limit start at zero; initial turnover is seeded explicitly.
        self.turnover: Dict[str, int] = {buyer: 0 for buyer in self.limits}
        for buyer, amount in (initial_turnover or {}).items():
            if not is_integer(amount) or amount < 0:
                raise ValueError("initial turnover must be a non-negative integer")
            self.turnover[buyer] = amount

        self._emitted_alerts: set = set()

    # ------------------------------------------------------------------ fixture helpers

    @classmethod
    def from_fixture(cls, fixture: Mapping[str, Any]) -> "Oracle":
        reference = fixture.get("reference_data", {})
        buyer = reference.get("buyer_id")
        limits: Dict[str, int] = {}
        initial: Dict[str, int] = {}
        if buyer is not None:
            limit = reference.get("buyer_limit_usd_cents")
            if is_integer(limit) and limit > 0:
                limits[buyer] = limit
            start = reference.get("initial_buyer_turnover_usd_cents", 0)
            initial[buyer] = start if is_integer(start) else 0
        return cls(
            book_id=fixture.get("book_id", "EURUSD"),
            session_id=fixture.get("session_id", "fx1"),
            limits=limits,
            initial_turnover=initial,
        )

    @classmethod
    def replay_fixture(cls, fixture: Mapping[str, Any]) -> "Oracle":
        oracle = cls.from_fixture(fixture)
        for command in fixture.get("commands", []):
            oracle.submit(copy.deepcopy(command), command_seq=command.get("command_seq"))
        return oracle

    # ------------------------------------------------------------------ book introspection

    def best_price(self, side: str) -> Optional[int]:
        """Best available resting price on ``side`` (highest bid / lowest ask)."""

        prices = self._prices[side]
        if not prices:
            return None
        return prices[-1] if side == SIDE_BUY else prices[0]

    def depth(self, side: str) -> List[Tuple[int, List[str]]]:
        """Best-first ``[(price_ticks, [order_id, ...]), ...]`` for tests and diagnostics."""

        if side == SIDE_BUY:
            prices = reversed(self._prices[SIDE_BUY])
        elif side == SIDE_SELL:
            prices = iter(self._prices[SIDE_SELL])
        else:
            raise ValueError(f"unknown side: {side!r}")
        return [(price, [order.order_id for order in self._levels[side][price]]) for price in prices]

    def resting_order_ids(self, side: str) -> List[str]:
        return [order_id for _, order_ids in self.depth(side) for order_id in order_ids]

    def executions_for(self, order_id: str) -> List[Execution]:
        return [execution for execution in self.executions if execution.order_id == order_id]

    def fills_for(self, order_id: str) -> List[Dict[str, Any]]:
        return [execution.as_fill() for execution in self.executions_for(order_id)]

    def alerts_as_dicts(self) -> List[Dict[str, Any]]:
        return [alert.as_dict() for alert in self.alerts]

    def utilization_bps_for(self, buyer: str) -> Optional[int]:
        limit = self.limits.get(buyer)
        if limit is None:
            return None
        return utilization_bps(self.turnover.get(buyer, 0), limit.limit_usd_cents)

    # ------------------------------------------------------------------ canonical book

    def canonical_book(self) -> Dict[str, Any]:
        return normalize_book_document(
            {
                "book_id": self.book_id,
                "session_id": self.session_id,
                "last_sequence": self.last_sequence,
                "orders": [order.as_book_entry() for order in self.orders.values()],
            }
        )

    def canonical_text(self) -> str:
        return canonical_book_text(self.canonical_book())

    def canonical_hash(self) -> str:
        return canonical_book_hash(self.canonical_book())

    # ------------------------------------------------------------------ submission

    def submit(self, command: Mapping[str, Any], command_seq: Optional[int] = None) -> Dict[str, Any]:
        """Apply one committed command and return its durable receipt.

        ``command_seq`` is the committed journal sequence.  When omitted the next sequence is
        allocated.  A retry of an existing ``(client_id, command_id)`` consumes a new journal
        sequence and produces a new receipt row, exactly like any other processed command.
        """

        self._validate_envelope(command)
        if command_seq is None:
            sequence = self.next_sequence
        else:
            if not is_integer(command_seq) or command_seq <= 0:
                raise SequenceError("command_seq must be a positive integer")
            if command_seq != self.next_sequence:
                raise SequenceError(
                    f"command_seq {command_seq} is not the next committed sequence {self.next_sequence}"
                )
            sequence = command_seq

        operation = command["operation"]
        client_id = command["client_id"]
        command_id = command["command_id"]
        key = (client_id, command_id)
        canonical_request = canonical_request_for(command)
        digest = request_digest(canonical_request)

        self._current_sequence = sequence
        self._event_index[sequence] = 0
        self._fill_count[sequence] = 0
        self._execution_ids[sequence] = []

        existing = self._idempotency.get(key)
        if existing is not None:
            self._record_command(command, sequence, digest, canonical_request)
            if existing["digest"] == digest:
                receipt = copy.deepcopy(existing["receipt"])
                receipt["command_seq"] = sequence
                receipt["outcome"] = OUTCOME_DUPLICATE
            else:
                receipt = self._conflict_receipt(command, sequence, digest)
            self._finish_command(sequence, receipt)
            return copy.deepcopy(receipt)

        if operation == "PlaceLimit":
            receipt = self._place(command, sequence, digest, canonical_request)
        elif operation == "CancelOrder":
            receipt = self._cancel(command, sequence, digest, canonical_request)
        else:  # pragma: no cover - guarded by _validate_envelope
            raise ValidationError("UNKNOWN_OPERATION", operation)

        self._record_command(command, sequence, digest, canonical_request)
        self._finish_command(sequence, receipt)
        if receipt["outcome"] in (OUTCOME_ACCEPTED, OUTCOME_REJECTED):
            self._idempotency[key] = {"digest": digest, "receipt": copy.deepcopy(receipt)}
        return copy.deepcopy(receipt)

    def _validate_envelope(self, command: Mapping[str, Any]) -> None:
        if not isinstance(command, Mapping):
            raise ValidationError("INVALID_COMMAND", "command must be an object")
        operation = command.get("operation")
        if operation not in ("PlaceLimit", "CancelOrder"):
            raise ValidationError("UNKNOWN_OPERATION", f"unsupported operation: {operation!r}")
        for key in ("client_id", "command_id"):
            value = command.get(key)
            if not isinstance(value, str) or value == "":
                raise ValidationError("INVALID_COMMAND", f"{key} must be a non-empty string")
        if command.get("book_id") != self.book_id:
            raise ValidationError("INVALID_BOOK", "book_id does not match the oracle stream")
        if command.get("session_id") != self.session_id:
            raise ValidationError("INVALID_SESSION", "session_id does not match the oracle stream")

    # ------------------------------------------------------------------ operations

    def _place(
        self,
        command: Mapping[str, Any],
        sequence: int,
        digest: str,
        canonical_request: Mapping[str, Any],
    ) -> Dict[str, Any]:
        side = command.get("side")
        if side not in SIDES:
            raise ValidationError(INVALID_SIDE, f"side must be one of {SIDES}")
        price_ticks = command.get("price_ticks")
        quantity_lots = command.get("quantity_lots")
        if not is_integer(price_ticks) or price_ticks <= 0:
            raise ValidationError(INVALID_PRICE_TICKS, "price_ticks must be a positive integer")
        if not is_integer(quantity_lots) or quantity_lots <= 0:
            raise ValidationError(INVALID_QUANTITY_LOTS, "quantity_lots must be a positive integer")
        notional_usd_cents(price_ticks, quantity_lots)  # range check on wide intermediate

        order = Order(
            order_id=derive_order_id(self.session_id, sequence),
            account=command["client_id"],
            side=side,
            price_ticks=price_ticks,
            quantity_lots=quantity_lots,
            sequence=sequence,
        )
        self.orders[order.order_id] = order
        self._emit_event(
            sequence,
            "OrderAccepted",
            {
                "order_id": order.order_id,
                "account": order.account,
                "side": order.side,
                "price_ticks": order.price_ticks,
                "quantity_lots": order.quantity_lots,
                "client_id": command["client_id"],
                "command_id": command["command_id"],
            },
        )

        self_matched = self._match(order)
        if not self_matched and order.remaining_lots > 0:
            order.status = STATUS_PARTIALLY_FILLED if order.executed_lots > 0 else STATUS_OPEN
            self._rest(order)
        if order.status == STATUS_OPEN and order.remaining_lots == 0:
            order.status = STATUS_FILLED
        self._check_invariants()

        receipt = self._base_receipt(
            command, sequence, digest, outcome=OUTCOME_ACCEPTED, order_id=order.order_id
        )
        receipt.update(
            {
                "executed_lots": order.executed_lots,
                "remaining_lots": order.remaining_lots,
                "cancelled_lots": order.cancelled_lots,
                "execution_ids": list(self._execution_ids[sequence]),
                "reason": SELF_MATCH if self_matched else None,
            }
        )
        return receipt

    def _cancel(
        self,
        command: Mapping[str, Any],
        sequence: int,
        digest: str,
        canonical_request: Mapping[str, Any],
    ) -> Dict[str, Any]:
        order_id = command.get("order_id")
        if not isinstance(order_id, str) or order_id == "":
            raise ValidationError("INVALID_ORDER_ID", "order_id must be a non-empty string")
        order = self.orders.get(order_id)
        if order is None:
            self._emit_event(
                sequence,
                "OrderRejected",
                {
                    "order_id": None,
                    "account": command["client_id"],
                    "reason": UNKNOWN_ORDER,
                    "operation": "CancelOrder",
                },
            )
            return self._rejected_receipt(
                command, sequence, digest, order_id=order_id, reason=UNKNOWN_ORDER
            )
        if order.account != command["client_id"]:
            self._emit_event(
                sequence,
                "OrderRejected",
                {
                    "order_id": order.order_id,
                    "account": command["client_id"],
                    "reason": NOT_ORDER_OWNER,
                    "operation": "CancelOrder",
                },
            )
            return self._rejected_receipt(
                command,
                sequence,
                digest,
                order_id=order.order_id,
                reason=NOT_ORDER_OWNER,
                executed_lots=order.executed_lots,
                remaining_lots=order.remaining_lots,
            )
        if order.status not in (STATUS_OPEN, STATUS_PARTIALLY_FILLED):
            self._emit_event(
                sequence,
                "OrderRejected",
                {
                    "order_id": order.order_id,
                    "account": command["client_id"],
                    "reason": ORDER_NOT_OPEN,
                    "operation": "CancelOrder",
                },
            )
            return self._rejected_receipt(
                command,
                sequence,
                digest,
                order_id=order.order_id,
                reason=ORDER_NOT_OPEN,
                executed_lots=order.executed_lots,
                remaining_lots=order.remaining_lots,
            )

        cancelled_lots = order.remaining_lots
        order.cancelled_lots += cancelled_lots
        order.status = STATUS_CANCELLED
        self._remove_from_book(order)
        self._emit_event(
            sequence,
            "OrderCancelled",
            {
                "order_id": order.order_id,
                "account": order.account,
                "reason": OWNER_CANCELLED,
                "cancelled_lots": cancelled_lots,
            },
        )
        self._check_invariants()

        receipt = self._base_receipt(
            command, sequence, digest, outcome=OUTCOME_ACCEPTED, order_id=order.order_id
        )
        receipt.update(
            {
                "executed_lots": order.executed_lots,
                "remaining_lots": 0,
                "cancelled_lots": cancelled_lots,
                "execution_ids": [],
                "reason": None,
            }
        )
        return receipt

    # ------------------------------------------------------------------ matching

    def _match(self, order: Order) -> bool:
        """Run the incoming order through the book; return True when self-match stopped it."""

        maker_side = SIDE_SELL if order.side == SIDE_BUY else SIDE_BUY
        while order.remaining_lots > 0:
            price = self.best_price(maker_side)
            if price is None:
                break
            if order.side == SIDE_BUY and price > order.price_ticks:
                break
            if order.side == SIDE_SELL and price < order.price_ticks:
                break

            level = self._levels[maker_side][price]
            maker = level[0]
            if maker.account == order.account:
                cancelled = order.remaining_lots
                order.cancelled_lots += cancelled
                order.status = STATUS_CANCELLED
                self._emit_event(
                    self._current_sequence,
                    "OrderCancelled",
                    {
                        "order_id": order.order_id,
                        "account": order.account,
                        "reason": SELF_MATCH,
                        "cancelled_lots": cancelled,
                    },
                )
                return True

            quantity = min(order.remaining_lots, maker.remaining_lots)
            self._execute(order, maker, price, quantity)
            if maker.remaining_lots == 0:
                level.popleft()
                if not level:
                    del self._levels[maker_side][price]
                    self._prices[maker_side].remove(price)
        return False

    def _execute(self, taker: Order, maker: Order, price_ticks: int, quantity_lots: int) -> None:
        sequence = self._current_sequence
        ordinal = self._fill_count.get(sequence, 0) + 1
        self._fill_count[sequence] = ordinal
        execution_id = derive_execution_id(self.session_id, sequence, ordinal)
        if taker.side == SIDE_BUY:
            buyer, seller = taker.account, maker.account
        else:
            buyer, seller = maker.account, taker.account

        execution = Execution(
            execution_id=execution_id,
            order_id=taker.order_id,
            maker_order_id=maker.order_id,
            buyer=buyer,
            seller=seller,
            price_ticks=maker.price_ticks,
            quantity_lots=quantity_lots,
            fill_ordinal=ordinal,
            command_sequence=sequence,
        )
        self.executions.append(execution)
        self._execution_ids.setdefault(sequence, []).append(execution_id)

        taker.executed_lots += quantity_lots
        maker.executed_lots += quantity_lots
        self._set_status(taker)
        self._set_status(maker)

        self._emit_event(
            sequence,
            "TradeExecuted",
            {
                "execution_id": execution_id,
                "order_id": taker.order_id,
                "maker_order_id": maker.order_id,
                "buyer": buyer,
                "seller": seller,
                "price_ticks": maker.price_ticks,
                "quantity_lots": quantity_lots,
                "fill_ordinal": ordinal,
            },
        )
        self._apply_turnover(execution)

    def _apply_turnover(self, execution: Execution) -> None:
        buyer = execution.buyer
        amount = execution.price_ticks * execution.quantity_lots
        previous = self.turnover.get(buyer, 0)
        new = previous + amount
        self.turnover[buyer] = new

        limit = self.limits.get(buyer)
        if limit is None:
            self.incomplete_buyers.add(buyer)
            self.data_quality.append(f"missing limit for buyer {buyer!r}; alerts cannot be computed")
            return

        for threshold in ALERT_THRESHOLDS:
            key = (buyer, self.session_id, threshold)
            if key in self._emitted_alerts:
                continue
            if threshold_crossed(previous, new, threshold, limit.limit_usd_cents):
                self._emitted_alerts.add(key)
                self.alerts.append(
                    Alert(
                        buyer_id=buyer,
                        session_id=self.session_id,
                        threshold_percent=threshold,
                        turnover_usd_cents=new,
                        limit_usd_cents=limit.limit_usd_cents,
                        limit_version=limit.limit_version,
                        trigger_execution_id=execution.execution_id,
                        command_sequence=execution.command_sequence,
                    )
                )

    # ------------------------------------------------------------------ book maintenance

    def _rest(self, order: Order) -> None:
        prices = self._prices[order.side]
        levels = self._levels[order.side]
        if order.price_ticks not in levels:
            insort(prices, order.price_ticks)
            levels[order.price_ticks] = deque()
        levels[order.price_ticks].append(order)

    def _remove_from_book(self, order: Order) -> None:
        levels = self._levels[order.side]
        level = levels.get(order.price_ticks)
        if level is None or order not in level:
            return
        level.remove(order)
        if not level:
            del levels[order.price_ticks]
            self._prices[order.side].remove(order.price_ticks)

    @staticmethod
    def _set_status(order: Order) -> None:
        if order.cancelled_lots > 0:
            order.status = STATUS_CANCELLED
        elif order.executed_lots == order.quantity_lots:
            order.status = STATUS_FILLED
        elif order.executed_lots > 0:
            order.status = STATUS_PARTIALLY_FILLED
        else:
            order.status = STATUS_OPEN

    def _check_invariants(self) -> None:
        for order in self.orders.values():
            if order.executed_lots < 0 or order.cancelled_lots < 0 or order.remaining_lots < 0:
                raise AssertionError(f"negative quantity for {order.order_id}")
            if order.quantity_lots != order.executed_lots + order.cancelled_lots + order.remaining_lots:
                raise AssertionError(f"quantity conservation violated for {order.order_id}")
            expected = self._derive_status(order)
            if order.status != expected:
                raise AssertionError(
                    f"status {order.status} does not match state {expected} for {order.order_id}"
                )

    @staticmethod
    def _derive_status(order: Order) -> str:
        return derive_status(order.quantity_lots, order.executed_lots, order.cancelled_lots)

    # ------------------------------------------------------------------ recording

    def _emit_event(self, sequence: int, event_type: str, payload: Mapping[str, Any]) -> None:
        index = self._event_index.get(sequence, 0) + 1
        self._event_index[sequence] = index
        self.events.append(
            {
                "schema_version": SCHEMA_VERSION,
                "book_id": self.book_id,
                "session_id": self.session_id,
                "command_seq": sequence,
                "event_index": index,
                "event_id": derive_event_id(self.session_id, sequence, index),
                "event_type": event_type,
                "payload": dict(payload),
            }
        )

    def _record_command(
        self,
        command: Mapping[str, Any],
        sequence: int,
        digest: str,
        canonical_request: Mapping[str, Any],
    ) -> None:
        self.commands.append(
            {
                "command_seq": sequence,
                "operation": command["operation"],
                "client_id": command["client_id"],
                "command_id": command["command_id"],
                "request_digest": digest,
                "canonical_request": dict(canonical_request),
            }
        )

    def _finish_command(self, sequence: int, receipt: Dict[str, Any]) -> None:
        self.receipts.append(receipt)
        self.last_sequence = sequence
        self.next_sequence = sequence + 1
        self._capture_snapshot()

    def _capture_snapshot(self) -> None:
        document = self.canonical_book()
        text = canonical_book_text(document)
        digest = sha256_hex(text)
        self.snapshots.append(
            {
                "snapshot_seq": self.last_sequence,
                "checksum": digest,
                "canonical_hash": digest,
                "order_count": len(document["orders"]),
            }
        )

    # ------------------------------------------------------------------ receipts

    def _base_receipt(
        self,
        command: Mapping[str, Any],
        sequence: int,
        digest: str,
        *,
        outcome: str,
        order_id: Optional[str],
    ) -> Dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "command_seq": sequence,
            "operation": command["operation"],
            "client_id": command["client_id"],
            "command_id": command["command_id"],
            "book_id": self.book_id,
            "session_id": self.session_id,
            "outcome": outcome,
            "order_id": order_id,
            "executed_lots": 0,
            "remaining_lots": 0,
            "cancelled_lots": 0,
            "execution_ids": [],
            "reason": None,
            "request_digest": digest,
        }

    def _conflict_receipt(
        self, command: Mapping[str, Any], sequence: int, digest: str
    ) -> Dict[str, Any]:
        receipt = self._base_receipt(
            command, sequence, digest, outcome=OUTCOME_CONFLICT, order_id=None
        )
        receipt["reason"] = IDEMPOTENCY_CONFLICT
        return receipt

    def _rejected_receipt(
        self,
        command: Mapping[str, Any],
        sequence: int,
        digest: str,
        *,
        order_id: Optional[str],
        reason: str,
        executed_lots: int = 0,
        remaining_lots: int = 0,
    ) -> Dict[str, Any]:
        receipt = self._base_receipt(
            command, sequence, digest, outcome=OUTCOME_REJECTED, order_id=order_id
        )
        receipt["reason"] = reason
        receipt["executed_lots"] = executed_lots
        receipt["remaining_lots"] = remaining_lots
        return receipt

    # ------------------------------------------------------------------ diagnostics

    def invariant_errors(self) -> List[str]:
        errors: List[str] = []
        for order in self.orders.values():
            if order.quantity_lots != order.executed_lots + order.cancelled_lots + order.remaining_lots:
                errors.append(f"{order.order_id}: original != executed + cancelled + open")
            if order.remaining_lots != order.quantity_lots - order.executed_lots - order.cancelled_lots:
                errors.append(f"{order.order_id}: remaining_lots mismatch")
            if order.status != self._derive_status(order):
                errors.append(f"{order.order_id}: status {order.status} inconsistent")
        return errors

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"Oracle(book_id={self.book_id!r}, session_id={self.session_id!r}, "
            f"last_sequence={self.last_sequence}, orders={len(self.orders)}, "
            f"executions={len(self.executions)})"
        )


# --------------------------------------------------------------------------- fixture projection


def fixture_expected_fills(fixture: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """Return the fixture's declared fills in canonical field order."""

    fills = []
    for fill in fixture.get("expected", {}).get("fills", []):
        fills.append(
            {
                "execution_id": fill["execution_id"],
                "seller": fill["seller"],
                "buyer": fill.get("buyer", fixture.get("reference_data", {}).get("buyer_id")),
                "price_ticks": fill["price_ticks"],
                "lots": fill["lots"],
            }
        )
    return fills


def fixture_final_sequence(fixture: Mapping[str, Any]) -> int:
    expected = fixture.get("expected", {})
    if is_integer(expected.get("last_sequence")):
        return expected["last_sequence"]
    sequences = [command.get("command_seq") for command in fixture.get("commands", [])]
    sequences = [sequence for sequence in sequences if is_integer(sequence)]
    return max(sequences) if sequences else 0


def fixture_expected_book_document(fixture: Mapping[str, Any]) -> Dict[str, Any]:
    """Canonical expected final book document built from the fixture's expected orders."""

    book = fixture.get("expected", {}).get("book", {})
    document = {
        "book_id": fixture.get("book_id"),
        "session_id": fixture.get("session_id"),
        "last_sequence": fixture_final_sequence(fixture),
        "orders": book.get("orders", []),
    }
    return normalize_book_document(document)


def fixture_expected_book_hash(fixture: Mapping[str, Any]) -> str:
    expected = fixture.get("expected", {})
    if isinstance(expected.get("book_hash"), str) and len(expected["book_hash"]) == 64:
        return expected["book_hash"]
    return canonical_book_hash(fixture_expected_book_document(fixture))
