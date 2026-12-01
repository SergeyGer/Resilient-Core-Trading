package com.resilientcore.gateway;

import io.grpc.Metadata;

import java.util.LinkedHashMap;
import java.util.Map;

/** Gateway configuration from flags and environment variables. */
record GatewayConfig(
        int grpcPort,
        String jwtSecret,
        String bookId,
        String sessionId,
        String jdbcUrl,
        String jdbcUser,
        String jdbcPassword,
        Map<String, String> engineEndpoints,
        long retryWindowMillis,
        double admissionRatePerSecond,
        double admissionBurst,
        int admissionMaxInflight) {

    static final Metadata.Key<String> AUTHORIZATION =
            Metadata.Key.of("authorization", Metadata.ASCII_STRING_MARSHALLER);

    static GatewayConfig fromEnvironment(String[] args) {
        Map<String, String> options = parse(args);
        Map<String, String> environment = System.getenv();
        Map<String, String> endpoints = parseEndpoints(environment.getOrDefault(
                "ENGINE_ENDPOINTS",
                "engine-a=http://127.0.0.1:7101,engine-b=http://127.0.0.1:7102"));
        return new GatewayConfig(
                Integer.parseInt(options.getOrDefault("port",
                        environment.getOrDefault("GATEWAY_PORT", "7200"))),
                environment.getOrDefault("LOCAL_JWT_SECRET", "local-development-secret"),
                options.getOrDefault("book", environment.getOrDefault("BOOK_ID", "EURUSD")),
                options.getOrDefault("session", environment.getOrDefault("SESSION_ID", "fx1")),
                environment.getOrDefault("JOURNAL_URL", "jdbc:postgresql://127.0.0.1:55432/resilient"),
                environment.getOrDefault("JOURNAL_USER", "resilient"),
                environment.getOrDefault("JOURNAL_PASSWORD", "resilient-local"),
                endpoints,
                Long.parseLong(environment.getOrDefault("GATEWAY_RETRY_WINDOW_MS", "8000")),
                Double.parseDouble(environment.getOrDefault("ADMISSION_RATE_PER_SEC", "400")),
                Double.parseDouble(environment.getOrDefault("ADMISSION_BURST", "800")),
                Integer.parseInt(environment.getOrDefault("ADMISSION_MAX_INFLIGHT", "128")));
    }

    static Map<String, String> parseEndpoints(String raw) {
        Map<String, String> endpoints = new LinkedHashMap<>();
        for (String entry : raw.split(",")) {
            String trimmed = entry.trim();
            if (trimmed.isEmpty()) {
                continue;
            }
            int index = trimmed.indexOf('=');
            if (index <= 0) {
                throw new IllegalArgumentException("invalid ENGINE_ENDPOINTS entry: " + trimmed);
            }
            endpoints.put(trimmed.substring(0, index), trimmed.substring(index + 1));
        }
        return endpoints;
    }

    private static Map<String, String> parse(String[] args) {
        Map<String, String> options = new LinkedHashMap<>();
        for (int index = 0; index < args.length; index++) {
            if (!args[index].startsWith("--")) {
                throw new IllegalArgumentException("unexpected argument: " + args[index]);
            }
            String name = args[index].substring(2);
            options.put(name, index + 1 < args.length ? args[++index] : "true");
        }
        return options;
    }
}
