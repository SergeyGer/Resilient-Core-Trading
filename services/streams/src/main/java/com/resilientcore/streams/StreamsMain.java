package com.resilientcore.streams;

import com.resilientcore.analytics.AnalyticsException;
import com.resilientcore.domain.Json;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.Map;

/** Entry point for the Kafka Streams analytics job plus its observability endpoint. */
public final class StreamsMain {
    private StreamsMain() {
    }

    public static void main(String[] args) throws Exception {
        TopologyConfig config = TopologyConfig.fromEnvironment(args);
        startStatusServer(config);
        try {
            StreamsTopology.run(args);
        } catch (AnalyticsException failure) {
            Map<String, Object> error = Json.object();
            error.put("event", "streams_error");
            error.put("error", failure.getMessage());
            System.err.println(Json.write(error));
            System.exit(2);
        }
    }

    private static void startStatusServer(TopologyConfig config) throws IOException {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", config.statusPort()), 8);
        server.createContext("/status", exchange -> {
            Map<String, Object> status = Json.object();
            status.put("event", "streams_status");
            status.put("state", StreamsStats.STATE.get());
            status.put("stats", StreamsStats.snapshot());
            respond(exchange, 200, Json.write(status));
        });
        server.createContext("/health", exchange -> respond(exchange, 200, "{\"status\":\"ok\"}"));
        server.setExecutor(java.util.concurrent.Executors.newFixedThreadPool(4));
        server.start();
    }

    private static void respond(HttpExchange exchange, int status, String body) throws IOException {
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().add("Content-Type", "application/json");
        exchange.sendResponseHeaders(status, bytes.length);
        try (OutputStream output = exchange.getResponseBody()) {
            output.write(bytes);
        }
    }
}
