package com.resilientcore.sentinel;

/** One canonical execution as consumed by the Sentinel feature windows. */
public record Fill(long eventTsMs, String sessionId, String buyerId, String sellerId,
                   String executionId, String orderId, long priceTicks, long quantityLots,
                   long notionalUsdCents, long limitCents) {
}
