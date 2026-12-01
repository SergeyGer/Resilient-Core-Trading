package com.resilientcore.streams;

import java.util.LinkedHashMap;
import java.util.Map;

/** Kafka Streams job configuration from flags and environment variables. */
record TopologyConfig(
        String kafkaBootstrap,
        String schemaRegistryUrl,
        String applicationId,
        String stateDir,
        int statusPort,
        long commitIntervalMs,
        int threads,
        String bookId,
        String sessionId) {

    static TopologyConfig fromEnvironment(String[] args) {
        Map<String, String> options = parse(args);
        Map<String, String> env = System.getenv();
        return new TopologyConfig(
                options.getOrDefault("kafka", env.getOrDefault("KAFKA_BOOTSTRAP_SERVERS", "127.0.0.1:9092")),
                env.getOrDefault("SCHEMA_REGISTRY_URL", "http://127.0.0.1:8081"),
                env.getOrDefault("STREAMS_APPLICATION_ID", "rct-analytics"),
                env.getOrDefault("STREAMS_STATE_DIR", "/tmp/rct-kafka-streams"),
                Integer.parseInt(env.getOrDefault("STREAMS_STATUS_PORT", "7302")),
                Long.parseLong(env.getOrDefault("STREAMS_COMMIT_MS", "200")),
                Integer.parseInt(env.getOrDefault("STREAMS_THREADS", "2")),
                env.getOrDefault("BOOK_ID", "EURUSD"),
                env.getOrDefault("SESSION_ID", "fx1"));
    }

    private static Map<String, String> parse(String[] args) {
        Map<String, String> options = new LinkedHashMap<>();
        for (int index = 0; index < args.length; index++) {
            if (!args[index].startsWith("--")) {
                continue;
            }
            String name = args[index].substring(2);
            options.put(name, index + 1 < args.length && !args[index + 1].startsWith("--")
                    ? args[++index] : "true");
        }
        return options;
    }
}
