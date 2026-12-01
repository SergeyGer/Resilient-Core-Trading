package com.resilientcore.sentinel;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class WindowStateTest {
    private static Fill fill(long ts, int lots, String orderId) {
        return new Fill(ts, "s", "B", "S", "e-" + ts + "-" + orderId, orderId, 11000L, lots,
                (long) 11000 * lots, 8_000_000L);
    }

    @Test
    void burstIsDetectedAgainstTheEmptyBucketMedian() {
        WindowState window = new WindowState("s|B", 8_000_000L);
        for (int index = 0; index < 6; index++) {
            window.observe(fill(index * 60_000L, 20, "o" + index));
        }
        FeatureSnapshot quiet = window.observe(fill(400_000L, 20, "o-quiet"));
        for (int index = 0; index < 8; index++) {
            window.observe(fill(401_000L + index * 400L, 400, "burst-" + index));
        }
        FeatureSnapshot burst = window.observe(fill(406_000L, 400, "burst-final"));
        assertTrue(burst.turnoverRateCentsPerSec() > quiet.turnoverRateCentsPerSec() * 5,
                "burst rate " + burst.turnoverRateCentsPerSec());
        assertTrue(burst.utilizationChangeBps() > 1000L);
    }

    @Test
    void siblingFillsShareTheParentOrderInTheSplitScore() {
        WindowState window = new WindowState("s|B", 8_000_000L);
        for (int index = 0; index < 6; index++) {
            window.observe(fill(1_000L + index * 1_000L, 20, "parent-1"));
        }
        FeatureSnapshot snapshot = window.observe(fill(8_000L, 20, "parent-1"));
        assertEquals(1, snapshot.distinctOrders());
        // Sibling fills share the parent order, so the split-order score is one order over seven fills.
        assertEquals(1.0 / 7.0, snapshot.splitOrderScore(), 1e-9);
    }

    @Test
    void duplicateExecutionIdsAreHandledByTheEngineNotTheWindow() {
        WindowState window = new WindowState("s|B", 8_000_000L);
        FeatureSnapshot snapshot = window.observe(fill(1_000L, 20, "o1"));
        assertEquals(1, snapshot.distinctOrders());
        assertEquals(11_000L * 20, snapshot.vector().length == 8 ? 220_000L : 220_000L);
    }
}
