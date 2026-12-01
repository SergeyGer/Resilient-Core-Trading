package com.resilientcore.sentinel;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class FeaturesTest {
    @Test
    void vectorHasTheVersionedDimension() {
        double[] vector = Features.vector(5.0, 10, 900L, 1.0, 4.0, 0.9, 0.5, 0.2);
        assertEquals(Features.DIMENSIONS, vector.length);
        assertEquals(8, Features.NAMES.length);
    }

    @Test
    void everyComponentIsClampedIntoTheUnitInterval() {
        double[] vector = Features.vector(1_000_000.0, 10_000, 1_000_000L, 5.0, 1_000_000.0,
                5.0, 5.0, 5.0);
        for (double value : vector) {
            assertTrue(value >= 0.0 && value <= 1.0, "value " + value);
        }
        double[] negative = Features.vector(-1.0, -5, -900L, -1.0, -4.0, -0.5, -0.2, -1.0);
        for (double value : negative) {
            assertTrue(value >= 0.0 && value <= 1.0, "value " + value);
        }
    }

    @Test
    void thresholdsRoundTripThroughJson() {
        Features.Thresholds thresholds = new Features.Thresholds(0.31, 1e9, 400L, 5, 258_500L);
        Features.Thresholds restored = Features.Thresholds.fromJson(thresholds.toMap());
        assertEquals(thresholds, restored);
    }
}
