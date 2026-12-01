package com.resilientcore.sentinel;

import java.util.LinkedHashMap;
import java.util.Map;

/** Environment-driven configuration for the Sentinel service and the offline evaluator. */
public final class SentinelConfig {
    private final String kafkaBootstrap;
    private final String schemaRegistryUrl;
    private final String bookId;
    private final String sessionId;
    private final int statusPort;
    private final int warmupEvents;
    private final long lateToleranceMs;
    private final long defaultLimitCents;
    private final boolean modelEnabled;
    private final long seed;

    private SentinelConfig(Map<String, String> env) {
        this.kafkaBootstrap = env.getOrDefault("SENTINEL_BOOTSTRAP", "127.0.0.1:9092");
        this.schemaRegistryUrl = env.getOrDefault("SENTINEL_SCHEMA_REGISTRY", "http://127.0.0.1:8081");
        this.bookId = env.getOrDefault("SENTINEL_BOOK", "EURUSD");
        this.sessionId = env.getOrDefault("SENTINEL_SESSION", "fx1");
        this.statusPort = Integer.parseInt(env.getOrDefault("SENTINEL_STATUS_PORT", "7401"));
        this.warmupEvents = Integer.parseInt(env.getOrDefault("SENTINEL_WARMUP_EVENTS", "20"));
        this.lateToleranceMs = Long.parseLong(env.getOrDefault("SENTINEL_LATE_TOLERANCE_MS", "5000"));
        this.defaultLimitCents = Long.parseLong(env.getOrDefault("SENTINEL_LIMIT_CENTS", "8000000"));
        this.modelEnabled = !"false".equalsIgnoreCase(env.getOrDefault("SENTINEL_MODEL_ENABLED", "true"));
        this.seed = Long.parseLong(env.getOrDefault("SENTINEL_SEED", "7"));
    }

    public static SentinelConfig fromEnvironment() {
        Map<String, String> inherited = new LinkedHashMap<>(System.getenv());
        return new SentinelConfig(inherited);
    }

    public static SentinelConfig fromMap(Map<String, String> env) {
        return new SentinelConfig(env);
    }

    public String kafkaBootstrap() { return kafkaBootstrap; }
    public String schemaRegistryUrl() { return schemaRegistryUrl; }
    public String bookId() { return bookId; }
    public String sessionId() { return sessionId; }
    public int statusPort() { return statusPort; }
    public int warmupEvents() { return warmupEvents; }
    public long lateToleranceMs() { return lateToleranceMs; }
    public long defaultLimitCents() { return defaultLimitCents; }
    public boolean modelEnabled() { return modelEnabled; }
    public long seed() { return seed; }
}
