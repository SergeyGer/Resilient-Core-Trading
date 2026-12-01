package com.resilientcore.engine;

import java.util.Map;

/** Engine configuration resolved from flags and environment variables. */
public record EngineConfig(
        String jdbcUrl,
        String jdbcUser,
        String jdbcPassword,
        String bookId,
        String sessionId,
        String ownerId,
        long leaseSeconds) {

    public static final String DEFAULT_URL = "jdbc:postgresql://127.0.0.1:55432/resilient";
    public static final String DEFAULT_USER = "resilient";
    public static final String DEFAULT_PASSWORD = "resilient-local";

    public static EngineConfig fromEnvironment() {
        Map<String, String> env = System.getenv();
        return new EngineConfig(
                env.getOrDefault("JOURNAL_URL", DEFAULT_URL),
                env.getOrDefault("JOURNAL_USER", DEFAULT_USER),
                env.getOrDefault("JOURNAL_PASSWORD", DEFAULT_PASSWORD),
                env.getOrDefault("BOOK_ID", "EURUSD"),
                env.getOrDefault("SESSION_ID", "fx1"),
                env.getOrDefault("ENGINE_OWNER", "engine-local"),
                Long.parseLong(env.getOrDefault("LEASE_SECONDS", "30")));
    }

    public EngineConfig withNamespace(String newBookId, String newSessionId) {
        return new EngineConfig(jdbcUrl, jdbcUser, jdbcPassword, newBookId, newSessionId, ownerId, leaseSeconds);
    }

    public EngineConfig withOwner(String newOwnerId) {
        return new EngineConfig(jdbcUrl, jdbcUser, jdbcPassword, bookId, sessionId, newOwnerId, leaseSeconds);
    }

    public EngineConfig withLeaseSeconds(long newLeaseSeconds) {
        return new EngineConfig(jdbcUrl, jdbcUser, jdbcPassword, bookId, sessionId, ownerId, newLeaseSeconds);
    }
}
