package com.resilientcore.sentinel;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Rolling feature windows for one session and buyer.
 *
 * <p>Boundaries are frozen in {@link Features#FEATURE_VERSION}: a 10 second short window, a five
 * minute long window, five second buckets for the baseline median and a ten second utilization
 * lookback. The utilization is computed from the frozen buyer limit.</p>
 */
final class WindowState {
    static final long SHORT_WINDOW_MS = 10_000L;
    static final long MEDIUM_WINDOW_MS = 30_000L;
    static final long LONG_WINDOW_MS = 300_000L;
    static final long BUCKET_MS = 5_000L;
    static final long UTILIZATION_LOOKBACK_MS = 10_000L;

    private final String key;
    private final long limitCents;
    private final ArrayDeque<Fill> shortFills = new ArrayDeque<>();
    private final ArrayDeque<Fill> mediumFills = new ArrayDeque<>();
    private final ArrayDeque<Fill> longFills = new ArrayDeque<>();
    private final ArrayDeque<long[]> buckets = new ArrayDeque<>(); // [bucketStart, turnover]
    private final ArrayDeque<long[]> cumulativePoints = new ArrayDeque<>(); // [ts, cumulative]
    private long cumulativeTurnoverCents;
    private int eventCount;

    WindowState(String key, long limitCents) {
        this.key = key;
        this.limitCents = Math.max(1L, limitCents);
    }

    String key() {
        return key;
    }

    int eventCount() {
        return eventCount;
    }

    List<String> recentExecutionIds(int limit) {
        List<String> ids = new ArrayList<>();
        for (Fill fill : longFills) {
            ids.add(fill.executionId());
            if (ids.size() >= limit) {
                break;
            }
        }
        return ids;
    }

    /** Adds the fill and returns features computed with the new observation included. */
    FeatureSnapshot observe(Fill fill) {
        eventCount++;
        long ts = fill.eventTsMs();
        shortFills.addLast(fill);
        mediumFills.addLast(fill);
        longFills.addLast(fill);
        cumulativeTurnoverCents += fill.notionalUsdCents();
        cumulativePoints.addLast(new long[]{ts, cumulativeTurnoverCents});
        long bucketStart = (ts / BUCKET_MS) * BUCKET_MS;
        if (!buckets.isEmpty()) {
            // Materialise empty buckets so the baseline median is a rate over the full long
            // window instead of a median over busy buckets only.
            long expected = buckets.peekLast()[0] + BUCKET_MS;
            int guard = 0;
            while (expected < bucketStart && guard++ < 100) {
                buckets.addLast(new long[]{expected, 0L});
                expected += BUCKET_MS;
            }
        }
        if (!buckets.isEmpty() && buckets.peekLast()[0] == bucketStart) {
            buckets.peekLast()[1] += fill.notionalUsdCents();
        } else {
            buckets.addLast(new long[]{bucketStart, fill.notionalUsdCents()});
        }
        prune(ts);

        long shortTurnover = 0L;
        for (Fill shortFill : shortFills) {
            shortTurnover += shortFill.notionalUsdCents();
        }
        double shortRate = shortTurnover / (SHORT_WINDOW_MS / 1000.0);
        double medianBucket = medianTurnover();
        double medianRate = Math.max(1.0, medianBucket / (BUCKET_MS / 1000.0));
        double ratio = shortRate / medianRate;
        double interArrival = (shortFills.size() / (SHORT_WINDOW_MS / 1000.0))
                / Math.max(0.01, longFills.size() / (LONG_WINDOW_MS / 1000.0));
        Set<String> mediumOrders = new HashSet<>();
        int smallOrders = 0;
        int largeOrders = 0;
        double sizesSum = 0.0;
        for (Fill mediumFill : mediumFills) {
            mediumOrders.add(mediumFill.orderId());
            sizesSum += mediumFill.quantityLots();
            if (mediumFill.quantityLots() <= 12) {
                smallOrders++;
            }
            if (mediumFill.quantityLots() >= 150) {
                largeOrders++;
            }
        }
        double splitOrderScore = mediumFills.isEmpty() ? 0.0
                : (double) mediumOrders.size() / mediumFills.size();
        double meanSize = sizesSum / Math.max(1, mediumFills.size());
        double variance = 0.0;
        for (Fill mediumFill : mediumFills) {
            variance += Math.pow(mediumFill.quantityLots() - meanSize, 2);
        }
        variance /= Math.max(1, mediumFills.size());
        double uniformity = meanSize <= 0 ? 0.0
                : Features.clamp01(1.0 - Math.sqrt(variance) / (meanSize * 3.0));
        double smallOrderRatio = mediumFills.isEmpty() ? 0.0
                : (double) smallOrders / mediumFills.size();
        double largeOrderRatio = mediumFills.isEmpty() ? 0.0
                : (double) largeOrders / mediumFills.size();
        long utilizationBps = Math.round(cumulativeTurnoverCents * 10_000.0 / limitCents);
        long previousUtilizationBps = utilizationAt(ts - UTILIZATION_LOOKBACK_MS);
        long utilizationChange = utilizationBps - previousUtilizationBps;
        double[] vector = Features.vector(ratio, mediumOrders.size(), utilizationChange,
                splitOrderScore, interArrival, uniformity, smallOrderRatio, largeOrderRatio);
        long windowStart = Math.max(ts - LONG_WINDOW_MS, firstTimestamp());
        return new FeatureSnapshot(ts, windowStart, ts, Math.round(shortRate), ratio,
                mediumOrders.size(), interArrival, utilizationBps, utilizationChange,
                splitOrderScore, uniformity, vector);
    }

    private long firstTimestamp() {
        return longFills.isEmpty() ? 0L : longFills.peekFirst().eventTsMs();
    }

    private void prune(long ts) {
        while (!shortFills.isEmpty() && ts - shortFills.peekFirst().eventTsMs() > SHORT_WINDOW_MS) {
            shortFills.pollFirst();
        }
        while (!mediumFills.isEmpty() && ts - mediumFills.peekFirst().eventTsMs() > MEDIUM_WINDOW_MS) {
            mediumFills.pollFirst();
        }
        while (!longFills.isEmpty() && ts - longFills.peekFirst().eventTsMs() > LONG_WINDOW_MS) {
            longFills.pollFirst();
        }
        while (!buckets.isEmpty() && ts - buckets.peekFirst()[0] > LONG_WINDOW_MS) {
            buckets.pollFirst();
        }
        while (!cumulativePoints.isEmpty() && ts - cumulativePoints.peekFirst()[0] > LONG_WINDOW_MS) {
            cumulativePoints.pollFirst();
        }
    }

    private double medianTurnover() {
        if (buckets.isEmpty()) {
            return 0.0;
        }
        List<Long> values = new ArrayList<>(buckets.size());
        for (long[] bucket : buckets) {
            values.add(bucket[1]);
        }
        values.sort(Long::compareTo);
        int middle = values.size() / 2;
        if (values.size() % 2 == 1) {
            return values.get(middle);
        }
        return (values.get(middle - 1) + values.get(middle)) / 2.0;
    }

    private long utilizationAt(long targetTs) {
        long result = 0L;
        for (long[] point : cumulativePoints) {
            if (point[0] <= targetTs) {
                result = point[1];
            } else {
                break;
            }
        }
        return Math.round(result * 10_000.0 / limitCents);
    }
}
