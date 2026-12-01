package com.resilientcore.domain;

/**
 * A single execution between a taker order and a resting maker order.
 *
 * <p>The execution ID is derived from the session, the taker command sequence and the fill
 * ordinal, so it is stable across retries, leader changes and replays.</p>
 */
public record Fill(
        String executionId,
        String takerOrderId,
        String makerOrderId,
        String buyerId,
        String sellerId,
        long priceTicks,
        long quantityLots,
        int fillOrdinal,
        long takerSequence) {

    public long notionalUsdCents() {
        return Units.notionalUsdCents(priceTicks, quantityLots);
    }
}
