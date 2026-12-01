package com.resilientcore.domain;

/**
 * Monetary units and bounds.
 *
 * <p>One price tick is 0.0001 USD per EUR. One lot is 100 EUR. Notional in USD cents is
 * {@code price_ticks * quantity_lots}. All arithmetic on amounts uses checked wide
 * intermediates; floating point is never used for money or quantities.</p>
 */
public final class Units {
    public static final long PRICE_TICK_USD_MICROS = 100L;
    public static final long LOT_EUR = 100L;
    public static final long MAX_PRICE_TICKS = 100_000_000L;
    public static final long MAX_QUANTITY_LOTS = 1_000_000_000L;
    public static final long MAX_NOTIONAL_USD_CENTS = MAX_PRICE_TICKS * MAX_QUANTITY_LOTS;

    private Units() {
    }

    /** Validates a positive integral price tick count. */
    public static boolean validPriceTicks(long priceTicks) {
        return priceTicks > 0 && priceTicks <= MAX_PRICE_TICKS;
    }

    /** Validates a positive integral lot quantity. */
    public static boolean validQuantityLots(long quantityLots) {
        return quantityLots > 0 && quantityLots <= MAX_QUANTITY_LOTS;
    }

    /** Parses a strict integer wire value; decimals, signs and whitespace are rejected. */
    public static long parseStrictLong(String text) {
        if (text == null || text.isEmpty()) {
            throw new NumberFormatException("empty");
        }
        for (int index = 0; index < text.length(); index++) {
            if (!Character.isDigit(text.charAt(index))) {
                throw new NumberFormatException("not an integral value: " + text);
            }
        }
        return Long.parseLong(text);
    }

    /** USD cents notional of a fill or an order at a price. */
    public static long notionalUsdCents(long priceTicks, long quantityLots) {
        return Math.multiplyExact(priceTicks, quantityLots);
    }

    /** Utilization in basis points, rounded down, with the limit validated positive. */
    public static long utilizationBps(long turnoverUsdCents, long limitUsdCents) {
        if (limitUsdCents <= 0) {
            throw new IllegalArgumentException("limit must be positive");
        }
        return Math.divideExact(Math.multiplyExact(turnoverUsdCents, 10_000L), limitUsdCents);
    }
}
