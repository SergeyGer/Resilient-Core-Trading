package com.resilientcore.domain;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class UnitsTest {
    @Test
    void notionalInUsdCentsUsesTicksTimesLots() {
        // 1.1000 USD/EUR = 11000 ticks; 600 lots of 100 EUR = 60,000 EUR -> USD 66,000 = 6,600,000 cents.
        assertEquals(6_600_000L, Units.notionalUsdCents(11_000L, 600L));
        assertEquals(3_300_000L, Units.notionalUsdCents(11_000L, 300L));
    }

    @Test
    void utilizationIsBasisPointsRoundedDown() {
        assertEquals(8_250L, Units.utilizationBps(6_600_000L, 8_000_000L));
        assertEquals(0L, Units.utilizationBps(0L, 8_000_000L));
        assertEquals(10_000L, Units.utilizationBps(8_000_000L, 8_000_000L));
        assertEquals(8_249L, Units.utilizationBps(6_599_999L, 8_000_000L));
    }

    @Test
    void boundsAcceptPositiveIntegralValuesOnly() {
        assertTrue(Units.validPriceTicks(1));
        assertTrue(Units.validPriceTicks(Units.MAX_PRICE_TICKS));
        assertFalse(Units.validPriceTicks(0));
        assertFalse(Units.validPriceTicks(-1));
        assertFalse(Units.validPriceTicks(Units.MAX_PRICE_TICKS + 1));
        assertTrue(Units.validQuantityLots(600));
        assertFalse(Units.validQuantityLots(0));
        assertFalse(Units.validQuantityLots(Units.MAX_QUANTITY_LOTS + 1));
    }

    @Test
    void strictLongRejectsOffGridWireValues() {
        assertEquals(11_000L, Units.parseStrictLong("11000"));
        assertThrows(NumberFormatException.class, () -> Units.parseStrictLong("1.1000"));
        assertThrows(NumberFormatException.class, () -> Units.parseStrictLong("+11000"));
        assertThrows(NumberFormatException.class, () -> Units.parseStrictLong(" 11000"));
        assertThrows(NumberFormatException.class, () -> Units.parseStrictLong(""));
    }

    @Test
    void notionalOverflowIsChecked() {
        assertThrows(ArithmeticException.class, () -> Units.notionalUsdCents(Long.MAX_VALUE, 2L));
    }
}
