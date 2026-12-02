package com.resilientcore.domain;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.LongAdder;

/**
 * Log2-bucket latency histogram with microsecond input and interpolated percentiles.
 *
 * <p>Buckets are {@code [2^b, 2^(b+1)-1]} microseconds for {@code b = 0..62}. This keeps the
 * footprint small and the resolution proportional to the measurement, which is sufficient for the
 * acceptance boundaries (service times from a few microseconds to tens of seconds).</p>
 */
public final class TimingHistogram {
    private static final int BUCKETS = 63;
    private final LongAdder[] counts = new LongAdder[BUCKETS];
    private final LongAdder total = new LongAdder();
    private final AtomicLong min = new AtomicLong(Long.MAX_VALUE);
    private final AtomicLong max = new AtomicLong(Long.MIN_VALUE);
    private final LongAdder sumMicros = new LongAdder();

    public TimingHistogram() {
        for (int index = 0; index < BUCKETS; index++) {
            counts[index] = new LongAdder();
        }
    }

    /** Records a duration in nanoseconds. */
    public void recordNanos(long nanos) {
        recordMicros(Math.max(0, nanos / 1000));
    }

    /** Records a duration in microseconds. */
    public void recordMicros(long micros) {
        long value = Math.max(0, micros);
        int bucket = 63 - Long.numberOfLeadingZeros(Math.max(1, value));
        if (bucket >= BUCKETS) {
            bucket = BUCKETS - 1;
        }
        counts[bucket].increment();
        total.increment();
        sumMicros.add(value);
        min.accumulateAndGet(value, Math::min);
        max.accumulateAndGet(value, Math::max);
    }

    public long count() {
        return total.sum();
    }

    public long sumMicros() {
        return sumMicros.sum();
    }

    public double minMicros() {
        long value = min.get();
        return value == Long.MAX_VALUE ? 0.0 : value;
    }

    public double maxMicros() {
        long value = max.get();
        return value == Long.MIN_VALUE ? 0.0 : value;
    }

    /** Interpolated percentile in microseconds; returns 0 when the histogram is empty. */
    public double percentileMicros(double percentile) {
        long observations = total.sum();
        if (observations == 0) {
            return 0.0;
        }
        double clamped = Math.max(0.0, Math.min(1.0, percentile));
        long rank = Math.max(1, (long) Math.ceil(clamped * observations));
        long cumulative = 0;
        for (int bucket = 0; bucket < BUCKETS; bucket++) {
            long bucketCount = counts[bucket].sum();
            if (bucketCount == 0) {
                continue;
            }
            if (cumulative + bucketCount >= rank) {
                long low = bucket == 0 ? 0 : 1L << bucket;
                long high = (1L << (bucket + 1)) - 1;
                double fraction = (rank - cumulative) / (double) bucketCount;
                return low + (high - low) * fraction;
            }
            cumulative += bucketCount;
        }
        return maxMicros();
    }

    public Map<String, Object> toJson() {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("count", total.sum());
        result.put("min_us", round(minMicros()));
        result.put("max_us", round(maxMicros()));
        result.put("mean_us", total.sum() == 0 ? 0.0 : round(sumMicros.sum() / (double) total.sum()));
        result.put("p50_us", round(percentileMicros(0.50)));
        result.put("p95_us", round(percentileMicros(0.95)));
        result.put("p99_us", round(percentileMicros(0.99)));
        result.put("p999_us", round(percentileMicros(0.999)));
        return result;
    }

    private static double round(double value) {
        return Math.round(value * 1000.0) / 1000.0;
    }
}
