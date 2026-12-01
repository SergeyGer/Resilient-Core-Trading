package com.resilientcore.domain;

import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;

class TurnoverCalculatorTest {
    private static Fill fill(String executionId, long sequence, long priceTicks, long lots) {
        return new Fill(executionId, "fx1/" + sequence, "fx1/1", "B", "S", priceTicks, lots, 1, sequence);
    }

    @Test
    void twoFillsProduceOneWarningAndZeroHundredPercentAlerts() {
        List<Fill> fills = List.of(fill("fx1/3/1", 3L, 11_000L, 300L), fill("fx1/3/2", 3L, 11_000L, 300L));
        TurnoverCalculator.Result result = TurnoverCalculator.compute(fills, "B", "fx1", 8_000_000L, 1L, 0L);
        assertEquals(6_600_000L, result.turnoverUsdCents());
        assertEquals(8_250L, result.utilizationBps());
        assertEquals(1, result.alerts().size());
        assertEquals(80L, result.alerts().get(0).thresholdPercent());
        assertEquals("fx1/3/2", result.alerts().get(0).triggerExecutionId());
    }

    @Test
    void thresholdsAreEmittedOnceInAscendingOrder() {
        // Limit 1,000 cents: the single fill of 12,000 cents crosses both 80% and 100%.
        List<Fill> fills = List.of(fill("fx1/2/1", 2L, 11_000L, 1L), new Fill("fx1/2/2", "fx1/2", "fx1/1",
                "B", "S", 12_000L, 1L, 2, 2L));
        TurnoverCalculator.Result result = TurnoverCalculator.compute(fills, "B", "fx1", 1_000L, 1L, 0L);
        assertEquals(2, result.alerts().size());
        assertEquals(80L, result.alerts().get(0).thresholdPercent());
        assertEquals(100L, result.alerts().get(1).thresholdPercent());
        // Both thresholds are crossed by the first fill, so both alerts cite it.
        assertEquals("fx1/2/1", result.alerts().get(0).triggerExecutionId());
        assertEquals("fx1/2/1", result.alerts().get(1).triggerExecutionId());
    }

    @Test
    void sellsAndOtherBuyersDoNotChangeTheTotal() {
        Fill sell = new Fill("fx1/4/1", "fx1/4", "fx1/1", "S", "B", 11_000L, 500L, 1, 4L);
        List<Fill> fills = List.of(sell, fill("fx1/3/1", 3L, 11_000L, 300L));
        TurnoverCalculator.Result result = TurnoverCalculator.compute(fills, "B", "fx1", 8_000_000L, 1L, 0L);
        assertEquals(3_300_000L, result.turnoverUsdCents());
        assertEquals(0, result.alerts().size());
    }
}
