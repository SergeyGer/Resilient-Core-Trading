package com.resilientcore.sentinel;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class RuleBaselineTest {
    private static FeatureSnapshot snapshot(long rate, long utilizationChange, int distinct) {
        double[] vector = Features.vector(1.0, distinct, utilizationChange, 0.5, 1.0, 0.5, 0.0, 0.0);
        return new FeatureSnapshot(1L, 0L, 1L, rate, 1.0, distinct, 1.0, 100L,
                utilizationChange, 0.5, 0.5, vector);
    }

    @Test
    void firesWhenEveryConfiguredConditionHolds() {
        RuleBaseline baseline = new RuleBaseline(new Features.Thresholds(0.5, 1e9, 400L, 5, 300_000L));
        assertTrue(baseline.fire(snapshot(350_000L, 800L, 6)));
    }

    @Test
    void doesNotFireBelowTheVelocityFloor() {
        RuleBaseline baseline = new RuleBaseline(new Features.Thresholds(0.5, 1e9, 400L, 5, 300_000L));
        assertFalse(baseline.fire(snapshot(200_000L, 800L, 6)));
    }

    @Test
    void doesNotFireWithoutEnoughDistinctOrders() {
        RuleBaseline baseline = new RuleBaseline(new Features.Thresholds(0.5, 1e9, 400L, 5, 300_000L));
        assertFalse(baseline.fire(snapshot(350_000L, 800L, 3)));
    }

    @Test
    void doesNotFireWithoutUtilizationMovement() {
        RuleBaseline baseline = new RuleBaseline(new Features.Thresholds(0.5, 1e9, 400L, 5, 300_000L));
        assertFalse(baseline.fire(snapshot(350_000L, 120L, 6)));
    }
}
