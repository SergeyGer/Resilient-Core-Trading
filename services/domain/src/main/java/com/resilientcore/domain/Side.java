package com.resilientcore.domain;

/** Order side of a single instrument order. */
public enum Side {
    BUY,
    SELL;

    public Side opposite() {
        return this == BUY ? SELL : BUY;
    }
}
