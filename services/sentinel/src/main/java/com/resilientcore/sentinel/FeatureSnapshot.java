package com.resilientcore.sentinel;

import java.util.Arrays;

/** Feature values and boundaries of one scored observation. Units and window boundaries are versioned. */
public record FeatureSnapshot(long eventTsMs, long windowStartMs, long windowEndMs,
                              long turnoverRateCentsPerSec, double turnoverRateRatio,
                              int distinctOrders, double interArrivalRatio,
                              long utilizationBps, long utilizationChangeBps,
                              double splitOrderScore, double sizeUniformity,
                              double[] vector) {
    public FeatureSnapshot {
        vector = vector.clone();
    }

    @Override
    public double[] vector() {
        return vector.clone();
    }

    @Override
    public String toString() {
        return "FeatureSnapshot{" +
                "eventTsMs=" + eventTsMs +
                ", turnoverRateCentsPerSec=" + turnoverRateCentsPerSec +
                ", turnoverRateRatio=" + String.format(java.util.Locale.ROOT, "%.3f", turnoverRateRatio) +
                ", distinctOrders=" + distinctOrders +
                ", utilizationBps=" + utilizationBps +
                ", utilizationChangeBps=" + utilizationChangeBps +
                ", splitOrderScore=" + String.format(java.util.Locale.ROOT, "%.3f", splitOrderScore) +
                ", sizeUniformity=" + String.format(java.util.Locale.ROOT, "%.3f", sizeUniformity) +
                ", vector=" + Arrays.toString(vector) +
                '}';
    }
}
