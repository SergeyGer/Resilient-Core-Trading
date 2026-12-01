package com.resilientcore.domain;

/** Stable reasons carried by receipts and order events. */
public enum RejectReason {
    SELF_MATCH,
    INVALID_PRICE_TICKS,
    INVALID_QUANTITY_LOTS,
    INVALID_SIDE,
    OUT_OF_RANGE,
    UNKNOWN_ORDER,
    NOT_ORDER_OWNER,
    ORDER_NOT_OPEN,
    IDEMPOTENCY_CONFLICT,
    UNSUPPORTED_OPERATION
}
