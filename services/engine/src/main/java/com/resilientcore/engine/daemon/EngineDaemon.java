package com.resilientcore.engine.daemon;

import com.resilientcore.domain.CancelOrderCommand;
import com.resilientcore.domain.Command;
import com.resilientcore.domain.Json;
import com.resilientcore.domain.PlaceLimitCommand;
import com.resilientcore.domain.Side;
import com.resilientcore.engine.EngineConfig;
import com.resilientcore.engine.EngineException;
import com.resilientcore.engine.JournalEngine;
import com.resilientcore.engine.NotLeaderException;
import com.resilientcore.engine.ReplayBlockedException;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Long-running engine process.
 *
 * <p>Any number of daemons may run against one journal. Each daemon maintains the write lease,
 * catches up its in-memory replica through the committed boundary and serves an internal control
 * API for the gateway. A process that loses the fence becomes a reader and cannot commit.</p>
 */
public final class EngineDaemon {
    private static final int MAX_BODY_BYTES = 64 * 1024;

    private final EngineConfig config;
    private final int port;
    private final long tickMillis;
    private final JournalEngine engine;
    private final AtomicBoolean running = new AtomicBoolean(true);
    private final AtomicReference<RoleState> state = new AtomicReference<>(RoleState.unknown());

    private EngineDaemon(EngineConfig config, int port, long tickMillis) {
        this.config = config;
        this.port = port;
        this.tickMillis = tickMillis;
        this.engine = JournalEngine.open(config);
    }

    public static void main(String[] args) throws IOException {
        Map<String, String> options = parse(args);
        EngineConfig base = EngineConfig.fromEnvironment();
        String owner = options.getOrDefault("owner", base.ownerId());
        long leaseSeconds = Long.parseLong(options.getOrDefault("lease-seconds",
                String.valueOf(base.leaseSeconds())));
        EngineConfig config = base
                .withNamespace(options.getOrDefault("book", base.bookId()),
                        options.getOrDefault("session", base.sessionId()))
                .withOwner(owner)
                .withLeaseSeconds(leaseSeconds);
        int port = Integer.parseInt(options.getOrDefault("port", "7101"));
        long tickMillis = Long.parseLong(options.getOrDefault("tick-ms", "200"));
        EngineDaemon daemon = new EngineDaemon(config, port, tickMillis);
        daemon.start();
    }

    private void start() throws IOException {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", port), 64);
        server.createContext("/health", this::handleHealth);
        server.createContext("/ready", this::handleReady);
        server.createContext("/v1/status", this::handleStatus);
        server.createContext("/v1/commands", this::handleCommand);
        server.createContext("/v1/commands/", this::handleGetCommand);
        server.createContext("/v1/orders", this::handleGetOrder);
        server.setExecutor(Executors.newFixedThreadPool(8));
        server.start();
        Thread leadership = new Thread(this::leadershipLoop, "leadership-" + config.ownerId());
        leadership.setDaemon(true);
        leadership.start();
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            running.set(false);
            server.stop(0);
        }, "shutdown-" + config.ownerId()));
        Map<String, Object> startup = Json.object();
        startup.put("event", "daemon_started");
        startup.put("owner", config.ownerId());
        startup.put("book_id", config.bookId());
        startup.put("session_id", config.sessionId());
        startup.put("port", port);
        startup.put("lease_seconds", config.leaseSeconds());
        startup.put("tick_ms", tickMillis);
        startup.put("pid", ProcessHandle.current().pid());
        System.out.println(Json.write(startup));
        System.out.flush();
        try {
            Thread.currentThread().join();
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        }
    }

    private void leadershipLoop() {
        while (running.get()) {
            try {
                Map<String, Object> result = engine.maintainLeadership();
                String role = Json.asString(result.get("role"));
                long epoch = Json.asLong(result.get("epoch"));
                String owner = Json.stringOrNull(result.get("owner"));
                JournalEngine.ReconcileResult reconcile = engine.reconcileFromStorage();
                boolean leaderReady = "LEADER".equals(role) && reconcile.lastSequence() == dbSequence();
                RoleState next = new RoleState(role, owner, epoch, leaderReady, true,
                        reconcile.lastSequence(), reconcile.bookHash(), System.currentTimeMillis());
                transition(next);
            } catch (ReplayBlockedException blocked) {
                transition(new RoleState("BLOCKED", null, 0, false, true, engine.localSequence(),
                        engine.localBookHash(), System.currentTimeMillis()));
            } catch (EngineException failure) {
                transition(new RoleState("UNAVAILABLE", null, 0, false, false, engine.localSequence(),
                        engine.localBookHash(), System.currentTimeMillis()));
            }
            try {
                Thread.sleep(tickMillis);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                return;
            }
        }
    }

    private long dbSequence() {
        try {
            return Json.asLong(engine.leadershipSnapshot().get("last_sequence"));
        } catch (EngineException failure) {
            return -1;
        }
    }

    private void transition(RoleState next) {
        RoleState previous = state.getAndSet(next);
        if (previous.role().equals(next.role()) && previous.epoch() == next.epoch()) {
            return;
        }
        Map<String, Object> event = Json.object();
        event.put("event", "leadership");
        event.put("owner", config.ownerId());
        event.put("role", next.role());
        event.put("epoch", next.epoch());
        event.put("leader_owner", next.owner());
        event.put("ready", next.leaderReady());
        event.put("journal_available", next.journalAvailable());
        event.put("last_sequence", next.lastSequence());
        event.put("book_hash", next.bookHash());
        event.put("witnessed_at_epoch_ms", next.changedAtEpochMillis());
        System.out.println(Json.write(event));
        System.out.flush();
    }

    // ---------------------------------------------------------------- handlers

    private void handleHealth(HttpExchange exchange) throws IOException {
        respond(exchange, 200, Json.write(Map.of("status", "ok")));
    }

    private void handleReady(HttpExchange exchange) throws IOException {
        RoleState current = state.get();
        if ("LEADER".equals(current.role()) && current.leaderReady()) {
            respond(exchange, 200, Json.write(current.toJson(config)));
        } else {
            respond(exchange, 503, Json.write(current.toJson(config)));
        }
    }

    private void handleStatus(HttpExchange exchange) throws IOException {
        RoleState current = state.get();
        Map<String, Object> status = current.toJson(config);
        status.put("pid", ProcessHandle.current().pid());
        status.put("tick_ms", tickMillis);
        respond(exchange, 200, Json.write(status));
    }

    private void handleCommand(HttpExchange exchange) throws IOException {
        if (!"POST".equalsIgnoreCase(exchange.getRequestMethod())) {
            respondError(exchange, 405, "METHOD_NOT_ALLOWED", "POST required", null, null);
            return;
        }
        RoleState current = state.get();
        if (!current.journalAvailable()) {
            respondError(exchange, 503, "JOURNAL_UNAVAILABLE", "journal is unavailable", null, null);
            return;
        }
        if (!"LEADER".equals(current.role())) {
            respondError(exchange, 503, "NOT_LEADER", "this process does not hold the write lease",
                    current.owner(), current.epoch());
            return;
        }
        try {
            Map<String, Object> request = Json.asObject(Json.parse(readBody(exchange)));
            Command command = toCommand(request);
            Map<String, Object> receipt = engine.submit(command);
            respond(exchange, 200, Json.write(receipt));
        } catch (NotLeaderException notLeader) {
            respondError(exchange, 503, "NOT_LEADER", notLeader.getMessage(),
                    notLeader.owner(), notLeader.epoch());
        } catch (EngineException failure) {
            respondError(exchange, 503, "JOURNAL_UNAVAILABLE", failure.getMessage(), null, null);
        } catch (IllegalArgumentException | Json.ParseException invalid) {
            respondError(exchange, 400, "INVALID_ARGUMENT", invalid.getMessage(), null, null);
        }
    }

    private void handleGetCommand(HttpExchange exchange) throws IOException {
        Map<String, String> query = query(exchange);
        String clientId = query.get("client_id");
        String commandId = query.get("command_id");
        if (clientId == null || commandId == null) {
            respondError(exchange, 400, "INVALID_ARGUMENT", "client_id and command_id are required",
                    null, null);
            return;
        }
        Map<String, Object> view = engine.getCommand(clientId, commandId);
        if (view == null) {
            respondError(exchange, 404, "NOT_FOUND", "command is not committed", null, null);
            return;
        }
        respond(exchange, 200, Json.write(view));
    }

    private void handleGetOrder(HttpExchange exchange) throws IOException {
        Map<String, String> query = query(exchange);
        String orderId = query.get("order_id");
        String clientId = query.get("client_id");
        String role = query.getOrDefault("role", "trader");
        if (orderId == null || clientId == null) {
            respondError(exchange, 400, "INVALID_ARGUMENT", "order_id and client_id are required", null, null);
            return;
        }
        Map<String, Object> view = engine.getOrder(clientId, orderId, role);
        if (view == null || !Boolean.TRUE.equals(view.get("found"))) {
            String reason = view == null ? "UNKNOWN_ORDER" : Json.stringOrNull(view.get("reason"));
            int status = "PERMISSION_DENIED".equals(reason) ? 403 : 404;
            respondError(exchange, status, reason == null ? "NOT_FOUND" : reason,
                    "order view unavailable", null, null);
            return;
        }
        respond(exchange, 200, Json.write(view));
    }

    // ---------------------------------------------------------------- helpers

    private Command toCommand(Map<String, Object> request) {
        String operation = Json.asString(request.get("operation"));
        String sessionId = Json.stringOrNull(request.get("session_id"));
        if (!config.sessionId().equals(sessionId)) {
            throw new IllegalArgumentException("session_id does not match this daemon namespace");
        }
        String clientId = Json.asString(request.get("client_id"));
        String commandId = Json.asString(request.get("command_id"));
        if ("PlaceLimit".equals(operation)) {
            Side side = Side.valueOf(Json.asString(request.get("side")));
            return new PlaceLimitCommand(config.bookId(), config.sessionId(), clientId, commandId, side,
                    Json.asLong(request.get("price_ticks")), Json.asLong(request.get("quantity_lots")));
        }
        if ("CancelOrder".equals(operation)) {
            return new CancelOrderCommand(config.bookId(), config.sessionId(), clientId, commandId,
                    Json.asString(request.get("order_id")));
        }
        throw new IllegalArgumentException("unsupported operation: " + operation);
    }

    private static String readBody(HttpExchange exchange) throws IOException {
        try (InputStream input = exchange.getRequestBody()) {
            byte[] body = input.readNBytes(MAX_BODY_BYTES + 1);
            if (body.length > MAX_BODY_BYTES) {
                throw new IllegalArgumentException("request body too large");
            }
            return new String(body, StandardCharsets.UTF_8);
        }
    }

    private static Map<String, String> query(HttpExchange exchange) {
        Map<String, String> values = new LinkedHashMap<>();
        String raw = exchange.getRequestURI().getRawQuery();
        if (raw == null || raw.isBlank()) {
            return values;
        }
        for (String pair : raw.split("&")) {
            int index = pair.indexOf('=');
            if (index > 0) {
                values.put(URLDecoder.decode(pair.substring(0, index), StandardCharsets.UTF_8),
                        URLDecoder.decode(pair.substring(index + 1), StandardCharsets.UTF_8));
            }
        }
        return values;
    }

    private static void respondError(HttpExchange exchange, int status, String error, String detail,
                                     String leaderOwner, Long leaderEpoch) throws IOException {
        Map<String, Object> body = Json.object();
        body.put("error", error);
        body.put("detail", detail);
        if (leaderOwner != null) {
            body.put("leader_owner", leaderOwner);
        }
        if (leaderEpoch != null) {
            body.put("leader_epoch", leaderEpoch);
        }
        respond(exchange, status, Json.write(body));
    }

    private static void respond(HttpExchange exchange, int status, String body) throws IOException {
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().add("Content-Type", "application/json");
        exchange.getResponseHeaders().add("Cache-Control", "no-store");
        exchange.sendResponseHeaders(status, bytes.length);
        try (OutputStream output = exchange.getResponseBody()) {
            output.write(bytes);
        }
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

    /** Current role of this daemon plus replica watermark. */
    public record RoleState(String role, String owner, long epoch, boolean leaderReady,
                            boolean journalAvailable, long lastSequence, String bookHash,
                            long changedAtEpochMillis) {

        static RoleState unknown() {
            return new RoleState("UNKNOWN", null, 0, false, false, 0, null, 0);
        }

        Map<String, Object> toJson(EngineConfig config) {
            Map<String, Object> status = Json.object();
            status.put("book_id", config.bookId());
            status.put("session_id", config.sessionId());
            status.put("process_owner", config.ownerId());
            status.put("role", role);
            status.put("leader_owner", owner);
            status.put("epoch", epoch);
            status.put("ready", leaderReady);
            status.put("journal_available", journalAvailable);
            status.put("last_sequence", lastSequence);
            status.put("replica_watermark", lastSequence);
            status.put("book_hash", bookHash);
            status.put("role_changed_at_epoch_ms", changedAtEpochMillis);
            return status;
        }
    }
}
