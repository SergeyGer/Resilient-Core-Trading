package com.resilientcore.gateway;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class TokenBucketTest {
    @Test
    void burstIsBoundedThenRefilled() throws InterruptedException {
        TokenBucket bucket = new TokenBucket(3, 100);
        assertTrue(bucket.tryAcquire("trader"));
        assertTrue(bucket.tryAcquire("trader"));
        assertTrue(bucket.tryAcquire("trader"));
        assertFalse(bucket.tryAcquire("trader"));
        Thread.sleep(30);
        assertTrue(bucket.tryAcquire("trader"));
    }

    @Test
    void clientsAreIsolated() {
        TokenBucket bucket = new TokenBucket(1, 1);
        assertTrue(bucket.tryAcquire("A"));
        assertFalse(bucket.tryAcquire("A"));
        assertTrue(bucket.tryAcquire("B"));
    }
}
