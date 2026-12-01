package com.resilientcore.relay;

import java.util.LinkedHashMap;
import java.util.Map;

/** Relay configuration from flags and environment variables. */
record RelayConfig(
        String kafkaBootstrap,
        String schemaRegistryUrl,
        String jdbcUrl,
        String jdbcUser,
        String jdbcPassword,
        String bookId,
        String sessionId,
        int batchSize,
        long pollMillis,
        int partitions,
        int statusPort,
        String relayOwner) {

    static RelayConfig fromEnvironment(String[] args) {
        Map<String, String> options = parse(args);
        Map<String, String> env = System.getenv();
        return new RelayConfig(
                options.getOrDefault("kafka", env.getOrDefault("KAFKA_BOOTSTRAP_SERVERS", "127.0.0.1:9092")),
                env.getOrDefault("SCHEMA_REGISTRY_URL", "http://127.0.0.1:8081"),
                env.getOrDefault("JOURNAL_URL", "jdbc:postgresql://127.0.0.1:55432/resilient"),
                env.getOrDefault("JOURNAL_USER", "resilient"),
                env.getOrDefault("JOURNAL_PASSWORD", "resilient-local"),
                options.getOrDefault("book", env.getOrDefault("BOOK_ID", "EURUSD")),
                options.getOrDefault("session", env.getOrDefault("SESSION_ID", "fx1")),
                Integer.parseInt(env.getOrDefault("RELAY_BATCH_SIZE", "64")),
                Long.parseLong(env.getOrDefault("RELAY_POLL_MS", "50")),
                Integer.parseInt(env.getOrDefault("KAFKA_PARTITIONS", "3")),
                Integer.parseInt(env.getOrDefault("RELAY_STATUS_PORT", "7301")),
                env.getOrDefault("RELAY_OWNER", "relay-local"));
    }

    private static Map<String, String> parse(String[] args) {
        Map<String, String> options = new LinkedHashMap<>();
        for (int index = 0; index < args.length; index++) {
            if (!args[index].startsWith("--")) {
                throw new IllegalArgumentException("unexpected argument: " + args[index]);
            }
            String name = args[index].substring(2);
            options.put(name, index + 1 < args.length && !args[index + 1].startsWith("--")
                    ? args[++index] : "true");
        }
        return options;
    }
}
