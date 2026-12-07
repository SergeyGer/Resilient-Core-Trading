package com.resilientcore.engine.daemon;

import com.resilientcore.domain.CancelOrderCommand;
import com.resilientcore.domain.Command;
import com.resilientcore.domain.Json;
import com.resilientcore.domain.TimingHistogram;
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
    private final java.util.concurrent.atomic.AtomicLong roleChanges = new java.util.concurrent.atomic.AtomicLong();
    private final java.util.concurrent.atomic.AtomicLong blockedTransitions = new java.util.concurrent.atomic.AtomicLong();
    private final java.util.concurrent.atomic.AtomicLong reconciles = new java.util.concurrent.atomic.AtomicLong();
    private final java.util.concurrent.atomic.AtomicLong lastMaintainNanos = new java.util.concurrent.atomic.AtomicLong();
    private final java.util.concurrent.atomic.AtomicLong maxMaintainNanos = new java.util.concurrent.atomic.AtomicLong();
    private final java.util.concurrent.atomic.AtomicLong lastReconcileNanos = new java.util.concurrent.atomic.AtomicLong();
    private final java.util.concurrent.atomic.AtomicLong maxReconcileNanos = new java.util.concurrent.atomic.AtomicLong();
    private final java.util.concurrent.atomic.AtomicLong lastDbSequence = new java.util.concurrent.atomic.AtomicLong(-1);
    private final java.util.concurrent.atomic.AtomicLong lastBlockedAtEpochMs = new java.util.concurrent.atomic.AtomicLong();
    private volatile String lastBlockedReason = "";
    private volatile long lastBlockedSequence = -1;
    private volatile String lastDetail = "starting";
    private final TimingHistogram commandHandlerTiming = new TimingHistogram();
    private final java.util.concurrent.atomic.AtomicInteger activeCommandHandlers =
            new java.util.concurrent.atomic.AtomicInteger();
    private final java.util.concurrent.atomic.AtomicInteger maxActiveCommandHandlers =
            new java.util.concurrent.atomic.AtomicInteger();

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
        int httpThreads = Math.max(8, Integer.parseInt(
                System.getenv().getOrDefault("ENGINE_HTTP_THREADS", "512")));
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", port), 512);
        server.createContext("/health", this::handleHealth);
        server.createContext("/ready", this::handleReady);
        server.createContext("/v1/status", this::handleStatus);
        server.createContext("/v1/commands", this::handleCommand);
        server.createContext("/v1/commands/", this::handleGetCommand);
        server.createContext("/v1/orders", this::handleGetOrder);
        server.createContext("/v1/timings", this::handleTimings);
        server.createContext("/v1/timings/reset", this::handleTimingsReset);
        server.setExecutor(Executors.newFixedThreadPool(httpThreads, runnable -> {
            Thread thread = new Thread(runnable, "engine-http-" + config.ownerId());
            thread.setDaemon(true);
            return thread;
        }));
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
            String detail = "maintained";
            try {
                long maintainStarted = System.nanoTime();
                Map<String, Object> result = engine.maintainLeadership();
                long maintainNanos = System.nanoTime() - maintainStarted;
                recordMaintain(maintainNanos);
                String role = Json.asString(result.get("role"));
                long epoch = Json.asLong(result.get("epoch"));
                String owner = Json.stringOrNull(result.get("owner"));
                boolean acquired = Boolean.TRUE.equals(result.get("acquired"));
                long localSequence = engine.localSequence();
                String localHash = engine.localBookHash();
                boolean leaderReady = false;
                if ("LEADER".equals(role) || "FOLLOWER".equals(role)) {
                    // Followers catch up incrementally as readers so an obsolete writer keeps a
                    // visible, advanced replica watermark while remaining fenced from writes.
                    long reconcileStarted = System.nanoTime();
                    JournalEngine.ReconcileResult reconcile = engine.reconcileFromStorage();
                    long reconcileNanos = System.nanoTime() - reconcileStarted;
                    recordReconcile(reconcileNanos);
                    reconciles.incrementAndGet();
                    long dbSequence = dbSequence();
                    lastDbSequence.set(dbSequence);
                    localSequence = reconcile.lastSequence();
                    localHash = reconcile.bookHash();
                    leaderReady = "LEADER".equals(role) && localSequence == dbSequence;
                    detail = ("LEADER".equals(role) ? "leader epoch=" : "follower epoch=")
                            + epoch + ("LEADER".equals(role)
                            ? (leaderReady ? "" : " ready_false local=" + localSequence
                            + " db=" + dbSequence)
                            : " owner=" + owner);
                } else if ("FOLLOWER".equals(role)) {
                    detail = "follower owner=" + owner + " epoch=" + epoch;
                }
                RoleState next = new RoleState(role, owner, epoch, leaderReady, true,
                        localSequence, localHash, System.currentTimeMillis());
                transition(next, detail);
            } catch (ReplayBlockedException blocked) {
                blockedTransitions.incrementAndGet();
                lastBlockedReason = blocked.getMessage();
                lastBlockedSequence = blocked.firstFailingSequence();
                lastBlockedAtEpochMs.set(System.currentTimeMillis());
                detail = "replay_blocked sequence=" + blocked.firstFailingSequence()
                        + " reason=" + blocked.getMessage()
                        + " local_sequence=" + engine.localSequence()
                        + " db_sequence=" + lastDbSequence.get();
                transition(new RoleState("BLOCKED", null, 0, false, true, engine.localSequence(),
                        engine.localBookHash(), System.currentTimeMillis()), detail);
            } catch (EngineException failure) {
                detail = "engine_exception " + failure.getMessage();
                transition(new RoleState("UNAVAILABLE", null, 0, false, false, engine.localSequence(),
                        engine.localBookHash(), System.currentTimeMillis()), detail);
            }
            try {
                Thread.sleep(tickMillis);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                return;
            }
        }
    }

    private void recordMaintain(long nanos) {
        lastMaintainNanos.set(nanos);
        maxMaintainNanos.accumulateAndGet(nanos, Math::max);
    }

    private void recordReconcile(long nanos) {
        lastReconcileNanos.set(nanos);
        maxReconcileNanos.accumulateAndGet(nanos, Math::max);
    }

    private long dbSequence() {
        try {
            return Json.asLong(engine.leadershipSnapshot().get("last_sequence"));
        } catch (EngineException failure) {
            return -1;
        }
    }

    private void transition(RoleState next) {
        transition(next, "maintained");
    }

    private void transition(RoleState next, String detail) {
        RoleState previous = state.getAndSet(next);
        lastDetail = detail;
        if (previous.role().equals(next.role()) && previous.epoch() == next.epoch()) {
            return;
        }
        roleChanges.incrementAndGet();
        try {
            engine.recordLeadershipObservation(next.role(), next.epoch(), config.ownerId(),
                    next.owner(), next.leaderReady(), detail);
        } catch (RuntimeException ignored) {
            // Leadership telemetry must never block the fence loop.
        }
        Map<String, Object> event = Json.object();
        event.put("event", "leadership");
        event.put("detail", detail);
        event.put("previous_role", previous.role());
        event.put("maintain_ms", nanosToMillis(lastMaintainNanos.get()));
        event.put("maintain_max_ms", nanosToMillis(maxMaintainNanos.get()));
        event.put("reconcile_ms", nanosToMillis(lastReconcileNanos.get()));
        event.put("reconcile_max_ms", nanosToMillis(maxReconcileNanos.get()));
        event.put("db_sequence", lastDbSequence.get());
        event.put("local_sequence", engine.localSequence());
        event.put("role_changes", roleChanges.get());
        event.put("blocked_transitions", blockedTransitions.get());
        event.put("last_blocked_sequence", lastBlockedSequence);
        event.put("last_blocked_reason", lastBlockedReason);
        event.put("tick_ms", tickMillis);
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
        status.put("detail", lastDetail);
        status.put("last_db_sequence", lastDbSequence.get());
        status.put("role_changes", roleChanges.get());
        status.put("blocked_transitions", blockedTransitions.get());
        status.put("last_blocked_sequence", lastBlockedSequence);
        status.put("last_blocked_reason", lastBlockedReason);
        status.put("last_blocked_at_epoch_ms", lastBlockedAtEpochMs.get());
        status.put("reconciles", reconciles.get());
        status.put("last_maintain_ms", nanosToMillis(lastMaintainNanos.get()));
        status.put("max_maintain_ms", nanosToMillis(maxMaintainNanos.get()));
        status.put("last_reconcile_ms", nanosToMillis(lastReconcileNanos.get()));
        status.put("max_reconcile_ms", nanosToMillis(maxReconcileNanos.get()));
        status.put("timings", engine.timingSnapshot());
        status.put("command_handler", commandHandlerTiming.toJson());
        status.put("active_command_handlers", activeCommandHandlers.get());
        status.put("max_active_command_handlers", maxActiveCommandHandlers.get());
        respond(exchange, 200, Json.write(status));
    }

    private void handleTimings(HttpExchange exchange) throws IOException {
        Map<String, Object> timings = engine.timingSnapshot();
        timings.put("pid", ProcessHandle.current().pid());
        respond(exchange, 200, Json.write(timings));
    }

    private void handleTimingsReset(HttpExchange exchange) throws IOException {
        if (!"POST".equals(exchange.getRequestMethod())) {
            respond(exchange, 405, Json.write(Map.of("error", "method not allowed")));
            return;
        }
        engine.resetTiming();
        respond(exchange, 200, Json.write(Map.of("event", "timings_reset",
                "pid", ProcessHandle.current().pid())));
    }

    private static double nanosToMillis(long nanos) {
        return Math.round(nanos / 1000.0) / 1000.0;
    }

    private void handleCommand(HttpExchange exchange) throws IOException {
        long handlerStarted = System.nanoTime();
        int active = activeCommandHandlers.incrementAndGet();
        maxActiveCommandHandlers.accumulateAndGet(active, Math::max);
        try {
            handleCommandInner(exchange);
        } finally {
            commandHandlerTiming.recordNanos(System.nanoTime() - handlerStarted);
            activeCommandHandlers.decrementAndGet();
        }
    }

    private void handleCommandInner(HttpExchange exchange) throws IOException {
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
            Long ingressEpochMs = request.get("_ingress_epoch_ms") == null ? null
                    : Json.asLong(request.get("_ingress_epoch_ms"));
            Map<String, Object> receipt = engine.submit(command, ingressEpochMs);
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
