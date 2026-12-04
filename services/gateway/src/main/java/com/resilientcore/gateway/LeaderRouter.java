package com.resilientcore.gateway;

import com.resilientcore.domain.Json;
import com.resilientcore.domain.TimingHistogram;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.Duration;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.ThreadLocalRandom;

/**
 * Routes client commands to the process that currently holds the write lease.
 *
 * <p>Discovery reads the fence row directly from the durable journal, then the command is sent to
 * the owning engine over its internal control API. On NOT_LEADER, connection failure or an
 * unavailable journal the router re-discovers with bounded backoff inside a fixed window, always
 * preserving the original client command ID.</p>
 */
final class LeaderRouter {
    private final GatewayConfig config;
    private final HttpClient http;
    private final HikariDataSource pool;
    private final TimingHistogram discoveryTiming = new TimingHistogram();
    private final TimingHistogram engineCallTiming = new TimingHistogram();
    private final long discoveryTtlNanos;
    private volatile Discovery cachedDiscovery;
    private volatile long cachedAtNanos;

    LeaderRouter(GatewayConfig config) {
        this.config = config;
        this.http = HttpClient.newBuilder()
                .connectTimeout(Duration.ofMillis(400))
                .version(HttpClient.Version.HTTP_1_1)
                .executor(java.util.concurrent.Executors.newFixedThreadPool(512, runnable -> {
                    Thread thread = new Thread(runnable, "gateway-http-client");
                    thread.setDaemon(true);
                    return thread;
                }))
                .build();
        this.discoveryTtlNanos = Math.max(0, Long.parseLong(
                System.getenv().getOrDefault("GATEWAY_DISCOVERY_TTL_MS", "150"))) * 1_000_000L;
        HikariConfig pooled = new HikariConfig();
        pooled.setJdbcUrl(config.jdbcUrl());
        pooled.setUsername(config.jdbcUser());
        pooled.setPassword(config.jdbcPassword());
        pooled.setMaximumPoolSize(32);
        pooled.setMinimumIdle(1);
        pooled.setAutoCommit(true);
        pooled.setConnectionTimeout(10_000);
        pooled.setInitializationFailTimeout(-1);
        pooled.setPoolName("gateway-discovery");
        this.pool = new HikariDataSource(pooled);
    }

    record Discovery(String owner, long epoch, boolean leaseExpired, long lastSequence, String bookHash) {
    }

    static final class RouterException extends RuntimeException {
        private final int httpStatus;
        private final Map<String, Object> body;

        RouterException(String message, int httpStatus, Map<String, Object> body) {
            super(message);
            this.httpStatus = httpStatus;
            this.body = body;
        }

        int httpStatus() {
            return httpStatus;
        }

        Map<String, Object> body() {
            return body;
        }
    }

    Discovery discover() {
        String sql = "select owner, epoch, (lease_expiry is null or lease_expiry < now()) as lease_expired, "
                + "last_sequence, last_book_hash from journal_book where book_id = ? and session_id = ?";
        try (Connection connection = pool.getConnection();
             PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            try (ResultSet result = statement.executeQuery()) {
                if (!result.next()) {
                    throw new SQLException("book row missing");
                }
                return new Discovery(result.getString(1), result.getLong(2), result.getBoolean(3),
                        result.getLong(4), result.getString(5));
            }
        } catch (SQLException exception) {
            throw new RouterException("journal discovery failed: " + exception.getMessage(), 503, Map.of());
        }
    }

    private Discovery cachedOrDiscover() {
        long now = System.nanoTime();
        Discovery cached = cachedDiscovery;
        if (cached != null && now - cachedAtNanos < discoveryTtlNanos) {
            return cached;
        }
        long started = System.nanoTime();
        Discovery discovered = discover();
        discoveryTiming.recordNanos(System.nanoTime() - started);
        cachedDiscovery = discovered;
        cachedAtNanos = System.nanoTime();
        return discovered;
    }

    private void invalidateDiscovery() {
        cachedDiscovery = null;
        cachedAtNanos = 0;
    }

    Map<String, Object> diagnostics() {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("discovery", discoveryTiming.toJson());
        result.put("engine_call", engineCallTiming.toJson());
        Discovery cached = cachedDiscovery;
        if (cached != null) {
            result.put("cached_owner", cached.owner());
            result.put("cached_epoch", cached.epoch());
            result.put("cached_lease_expired", cached.leaseExpired());
        }
        result.put("discovery_ttl_ms", discoveryTtlNanos / 1_000_000L);
        return result;
    }

    /** Sends a command to the current leader, retrying inside the configured window. */
    Map<String, Object> submit(Map<String, Object> command) {
        long deadline = System.nanoTime() + config.retryWindowMillis() * 1_000_000L;
        int attempt = 0;
        String lastError = "no leader discovered";
        while (System.nanoTime() < deadline) {
            attempt++;
            Discovery discovery;
            try {
                discovery = cachedOrDiscover();
            } catch (RouterException failure) {
                lastError = failure.getMessage();
                sleepBackoff(attempt);
                continue;
            }
            if (discovery.leaseExpired() || discovery.owner() == null) {
                lastError = "write lease is not currently held";
                sleepBackoff(attempt);
                continue;
            }
            String baseUrl = config.engineEndpoints().get(discovery.owner());
            if (baseUrl == null) {
                lastError = "leader " + discovery.owner() + " is not a known engine endpoint";
                sleepBackoff(attempt);
                continue;
            }
            Map<String, Object> enriched = new LinkedHashMap<>(command);
            long engineStarted = System.nanoTime();
            Map<String, Object> response = postJson(baseUrl + "/v1/commands", enriched);
            engineCallTiming.recordNanos(System.nanoTime() - engineStarted);
            int status = (int) (long) Json.asLong(response.get("_http_status"));
            response.remove("_http_status");
            if (status != 200) {
                invalidateDiscovery();
            }
            if (status == 200) {
                Map<String, Object> receipt = new LinkedHashMap<>(response);
                // Engine responses carry the durable delivery metadata; only fill the serving
                // node/epoch when the engine could not (for example a legacy receipt).
                receipt.putIfAbsent("_epoch", discovery.epoch());
                receipt.putIfAbsent("_served_by", discovery.owner());
                return receipt;
            }
            if (status == 409) {
                throw new RouterException("idempotency conflict", 409, response);
            }
            lastError = Json.stringOrNull(response.get("error")) + ": "
                    + Json.stringOrNull(response.get("detail"));
            if (status == 400) {
                throw new RouterException("invalid command: " + lastError, 400, response);
            }
            sleepBackoff(attempt);
        }
        Map<String, Object> body = Json.object();
        body.put("error", "UNAVAILABLE");
        body.put("detail", lastError + " (retry window exhausted after " + attempt + " attempts)");
        throw new RouterException("no leader accepted the command", 503, body);
    }

    Map<String, Object> get(String path, String query) {
        long deadline = System.nanoTime() + config.retryWindowMillis() * 1_000_000L;
        int attempt = 0;
        String lastError = "leader unavailable";
        while (System.nanoTime() < deadline) {
            attempt++;
            Discovery discovery;
            try {
                discovery = cachedOrDiscover();
            } catch (RouterException failure) {
                lastError = failure.getMessage();
                sleepBackoff(attempt);
                continue;
            }
            String baseUrl = config.engineEndpoints().get(discovery.owner());
            if (baseUrl == null) {
                lastError = "unknown leader endpoint " + discovery.owner();
                sleepBackoff(attempt);
                continue;
            }
            Map<String, Object> response = getJson(baseUrl + path + "?" + query);
            int status = (int) (long) Json.asLong(response.get("_http_status"));
            response.remove("_http_status");
            if (status == 200) {
                return response;
            }
            if (status == 404 || status == 403) {
                throw new RouterException(status == 404 ? "not found" : "permission denied", status, response);
            }
            lastError = Json.stringOrNull(response.get("error"));
            sleepBackoff(attempt);
        }
        throw new RouterException(lastError, 503, Map.of());
    }

    Map<String, Object> status() {
        Map<String, Object> body = Json.object();
        Discovery discovery = discover();
        body.put("book_id", config.bookId());
        body.put("session_id", config.sessionId());
        body.put("owner", discovery.owner());
        body.put("epoch", discovery.epoch());
        body.put("lease_expired", discovery.leaseExpired());
        body.put("last_sequence", discovery.lastSequence());
        body.put("book_hash", discovery.bookHash());
        body.put("journal_state", "AVAILABLE");
        body.put("leader_ready", false);
        body.put("replica_watermark", discovery.lastSequence());
        String baseUrl = discovery.owner() == null ? null : config.engineEndpoints().get(discovery.owner());
        if (baseUrl != null) {
            try {
                Map<String, Object> response = getJson(baseUrl + "/v1/status");
                int status = (int) (long) Json.asLong(response.get("_http_status"));
                response.remove("_http_status");
                if (status == 200) {
                    body.put("leader_ready", Boolean.TRUE.equals(response.get("ready")));
                    body.put("replica_watermark", response.get("replica_watermark"));
                }
            } catch (RuntimeException ignored) {
                body.put("leader_ready", false);
            }
        }
        return body;
    }

    private Map<String, Object> postJson(String url, Map<String, Object> payload) {
        HttpRequest request = HttpRequest.newBuilder(URI.create(url))
                .timeout(Duration.ofMillis(5000))
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString(Json.write(payload), StandardCharsets.UTF_8))
                .build();
        return send(request);
    }

    private Map<String, Object> getJson(String url) {
        HttpRequest request = HttpRequest.newBuilder(URI.create(url))
                .timeout(Duration.ofMillis(5000))
                .GET()
                .build();
        return send(request);
    }

    private Map<String, Object> send(HttpRequest request) {
        try {
            HttpResponse<String> response = http.send(request, HttpResponse.BodyHandlers.ofString());
            Map<String, Object> body;
            try {
                body = Json.asObject(Json.parse(response.body()));
            } catch (Json.ParseException invalid) {
                body = Json.object();
                body.put("error", "INVALID_ENGINE_RESPONSE");
                body.put("detail", response.body());
            }
            body.put("_http_status", (long) response.statusCode());
            return body;
        } catch (java.io.IOException | InterruptedException failure) {
            if (failure instanceof InterruptedException) {
                Thread.currentThread().interrupt();
            }
            Map<String, Object> body = Json.object();
            body.put("error", "ENGINE_UNREACHABLE");
            body.put("detail", failure.getMessage());
            body.put("_http_status", 503L);
            return body;
        }
    }

    private static void sleepBackoff(int attempt) {
        long base = Math.min(400L, 40L * attempt);
        long jitter = ThreadLocalRandom.current().nextLong(0, 25);
        try {
            Thread.sleep(base + jitter);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        }
    }
}
