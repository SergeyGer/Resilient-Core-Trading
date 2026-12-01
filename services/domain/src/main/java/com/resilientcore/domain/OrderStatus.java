package com.resilientcore.domain;

/** Lifecycle of an accepted order. */
public enum OrderStatus {
    OPEN,
    PARTIALLY_FILLED,
    FILLED,
    CANCELLED
}
