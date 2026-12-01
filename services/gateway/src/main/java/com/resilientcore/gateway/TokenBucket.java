package com.resilientcore.gateway;

import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Per-client token bucket admission control.
 *
 * <p>Capacity bounds the burst a client can send; the refill rate bounds sustained traffic. A
 * client that exceeds the bucket is refused with RESOURCE_EXHAUSTED instead of being queued
 * without bound.</p>
 */
final class TokenBucket {
    private final double capacity;
    private final double refillPerSecond;
    private final Map<String, Bucket> buckets = new ConcurrentHashMap<>();

    TokenBucket(double capacity, double refillPerSecond) {
        this.capacity = capacity;
        this.refillPerSecond = refillPerSecond;
    }

    boolean tryAcquire(String clientId) {
        Bucket bucket = buckets.computeIfAbsent(clientId, ignored -> new Bucket(capacity));
        synchronized (bucket) {
            long now = System.nanoTime();
            double elapsedSeconds = (now - bucket.lastRefillNanos) / 1_000_000_000.0;
            bucket.tokens = Math.min(capacity, bucket.tokens + elapsedSeconds * refillPerSecond);
            bucket.lastRefillNanos = now;
            if (bucket.tokens < 1.0) {
                return false;
            }
            bucket.tokens -= 1.0;
            return true;
        }
    }

    private static final class Bucket {
        private double tokens;
        private long lastRefillNanos = System.nanoTime();

        private Bucket(double tokens) {
            this.tokens = tokens;
        }
    }
}
