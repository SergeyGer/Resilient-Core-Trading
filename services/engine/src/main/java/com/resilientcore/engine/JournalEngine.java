package com.resilientcore.engine;

import com.resilientcore.domain.CancelOrderCommand;
import com.resilientcore.domain.CanonicalBook;
import com.resilientcore.domain.Command;
import com.resilientcore.domain.EventTypes;
import com.resilientcore.domain.Fill;
import com.resilientcore.domain.Hashing;
import com.resilientcore.domain.Json;
import com.resilientcore.domain.Order;
import com.resilientcore.domain.OrderBook;
import com.resilientcore.domain.TimingHistogram;
import com.resilientcore.domain.OrderStatus;
import com.resilientcore.domain.PlaceLimitCommand;
import com.resilientcore.domain.Receipt;
import com.resilientcore.domain.RejectReason;
import com.resilientcore.domain.Side;
import com.resilientcore.domain.TurnoverCalculator;
import com.resilientcore.domain.Units;
import com.resilientcore.domain.Version;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.LongAdder;

/**
 * Single-writer journal engine.
 *
 * <p>The PostgreSQL transaction is the durable ACK: no receipt is returned and no in-memory state
 * is published before the transaction commits. Replay rebuilds state from the newest valid
 * snapshot plus the committed event suffix and verifies the canonical book hash.</p>
 */
public final class JournalEngine implements AutoCloseable {
    private static final String HISTORY_GENESIS = "rct-history-v1";

    private final EngineConfig config;
    private final Db db;
    private final FaultBarrier barrier;
    private final BlockingQueue<PendingCommand> pendingQueue;
    private final Thread writerThread;
    private final int batchSize;
    private final long batchDwellNanos;
    private final long submitTimeoutMillis;
    private final AtomicBoolean writerRunning = new AtomicBoolean(true);
    private final LongAdder queueFullCount = new LongAdder();
    private final LongAdder batchCount = new LongAdder();
    private final LongAdder batchCommandCount = new LongAdder();
    private OrderBook committed;
    private long lastSequence;
    private String committedHash;
    private long recoveryMillis;
    private long snapshotFallbacks;
    private Long snapshotSequenceUsed;

    private JournalEngine(EngineConfig config) {
        this.config = config;
        this.db = new Db(config);
        this.barrier = FaultBarrier.fromEnvironment();
        this.batchSize = Math.max(1, Integer.parseInt(
                System.getenv().getOrDefault("JOURNAL_BATCH_SIZE", "512")));
        this.batchDwellNanos = Math.max(0, Long.parseLong(
                System.getenv().getOrDefault("JOURNAL_BATCH_DWELL_MICROS", "500"))) * 1000L;
        int queueCapacity = Math.max(this.batchSize, Integer.parseInt(
                System.getenv().getOrDefault("JOURNAL_QUEUE_CAPACITY", "16384")));
        this.submitTimeoutMillis = Math.max(1000, Long.parseLong(
                System.getenv().getOrDefault("JOURNAL_SUBMIT_TIMEOUT_MS", "10000")));
        this.pendingQueue = new ArrayBlockingQueue<>(queueCapacity);
        this.writerThread = new Thread(this::writerLoop, "journal-batch-writer");
        this.writerThread.setDaemon(true);
    }

    /** Opens the engine, applies the idempotent schema and recovers committed state. */
    public static JournalEngine open(EngineConfig config) {
        JournalEngine engine = new JournalEngine(config);
        engine.db.migrate();
        engine.migrateCommandIdentity();
        engine.migrateBusinessOutcomeReceipts();
        engine.ensureBookRow();
        engine.recover();
        engine.writerThread.start();
        return engine;
    }

    /** Opens the engine and closes it at the end of the scope; no resources are held open. */
    public static JournalEngine openEngine(EngineConfig config) {
        return open(config);
    }

    /** Applies the journal schema without opening a book. */
    public static void migrateSchema(EngineConfig config) {
        new Db(config).migrate();
    }

    /** Console and CLI scopes do not hold connections; closing is a no-op for symmetry. */
    @Override
    public void close() {
        // Connections are opened per operation.
    }

    public EngineConfig config() {
        return config;
    }

    /** Committed sequence held in process memory. */
    public long localSequence() {
        return lastSequence;
    }

    /** Committed history-chain hash held in process memory (field name kept for compatibility). */
    public String localBookHash() {
        return committedHash;
    }

    public void migrate() {
        db.migrate();
        migrateCommandIdentity();
        migrateBusinessOutcomeReceipts();
    }

    /**
     * One-time migration of the retained-session command identity (WP02).
     *
     * <p>Keys that collide across sessions are inventoried with both sessions before the unique
     * identity is populated; those legacy keys stay unmappable and surface an explicit conflict
     * instead of silently defining a winner. The population is idempotent and guarded by a
     * migration marker so it is not re-run on every engine start.</p>
     */
    private void migrateCommandIdentity() {
        try (Connection connection = db.connect()) {
            try (PreparedStatement marker = connection.prepareStatement(
                    "select count(*) from journal_migration where name = 'command-identity-v1'")) {
                try (ResultSet result = marker.executeQuery()) {
                    result.next();
                    if (result.getLong(1) > 0) {
                        connection.commit();
                        return;
                    }
                }
            }
            try (Statement statement = connection.createStatement()) {
                statement.executeUpdate("""
                        insert into journal_command_identity_collision
                            (book_id, client_id, command_id, sessions, row_count)
                        select book_id, client_id, command_id,
                               jsonb_agg(distinct session_id)::jsonb, count(*)
                        from journal_command
                        group by book_id, client_id, command_id
                        having count(distinct session_id) > 1
                        on conflict (book_id, client_id, command_id) do update
                        set sessions = excluded.sessions,
                            row_count = excluded.row_count,
                            updated_at = now()
                        """);
                statement.executeUpdate("""
                        insert into journal_command_identity
                            (book_id, client_id, command_id, session_id, command_seq,
                             operation, request_digest)
                        select c.book_id, c.client_id, c.command_id, c.session_id, c.command_seq,
                               c.operation, c.request_digest
                        from journal_command c
                        where not exists (
                            select 1 from journal_command_identity_collision x
                            where x.book_id = c.book_id and x.client_id = c.client_id
                              and x.command_id = c.command_id)
                        on conflict (book_id, client_id, command_id) do nothing
                        """);
                statement.executeUpdate(
                        "insert into journal_migration (name) values ('command-identity-v1') "
                                + "on conflict (name) do nothing");
            }
            connection.commit();
        } catch (SQLException exception) {
            throw new EngineException("command identity migration failed: "
                    + exception.getMessage(), exception);
        }
    }

    /**
     * Additive receipt-contract migration: old receipts keep their legacy outcome and gain the
     * durable business decision. Rows whose legacy outcome is not a business decision stay
     * unmapped and surface as an explicit unknown business outcome on read.
     */
    private void migrateBusinessOutcomeReceipts() {
        try (Connection connection = db.connect()) {
            try (PreparedStatement marker = connection.prepareStatement(
                    "select count(*) from journal_migration "
                            + "where name = 'receipt-business-outcome-v1'")) {
                try (ResultSet result = marker.executeQuery()) {
                    result.next();
                    if (result.getLong(1) > 0) {
                        connection.commit();
                        return;
                    }
                }
            }
            try (Statement statement = connection.createStatement()) {
                statement.executeUpdate("""
                        update journal_command
                        set receipt = receipt || jsonb_build_object(
                                'business_outcome', receipt ->> 'outcome')
                        where receipt ? 'outcome'
                          and receipt ->> 'outcome' in ('ACCEPTED', 'REJECTED')
                          and not (receipt ? 'business_outcome')
                        """);
                statement.executeUpdate(
                        "insert into journal_migration (name) values ('receipt-business-outcome-v1') "
                                + "on conflict (name) do nothing");
            }
            connection.commit();
        } catch (SQLException exception) {
            throw new EngineException("receipt business-outcome migration failed: "
                    + exception.getMessage(), exception);
        }
    }

    /**
     * Normalises a stored receipt for the public contract. Unambiguous historical decisions are
     * derived from the legacy outcome; a row that cannot be classified is annotated rather than
     * guessed.
     */
    private static Map<String, Object> normalizedStoredReceipt(Map<String, Object> storedReceipt) {
        Map<String, Object> receipt = new LinkedHashMap<>(storedReceipt);
        Object businessOutcome = receipt.get("business_outcome");
        if (businessOutcome != null && !Json.asString(businessOutcome).isBlank()) {
            return receipt;
        }
        String legacyOutcome = Json.asString(receipt.get("outcome"));
        if ("ACCEPTED".equals(legacyOutcome) || "REJECTED".equals(legacyOutcome)) {
            receipt.put("business_outcome", legacyOutcome);
            receipt.put("business_outcome_source", "legacy_outcome");
            return receipt;
        }
        receipt.put("business_outcome", "UNKNOWN");
        receipt.put("business_outcome_unknown_reason",
                "LEGACY_RECEIPT_WITHOUT_BUSINESS_DECISION");
        return receipt;
    }

    /** Records a writer/epoch transition for the operator dashboard and recovery evidence. */
    public void recordLeadershipObservation(String role, long epoch, String owner,
                                            String leaderOwner, boolean ready, String label) {
        String sql = "insert into journal_leadership "
                + "(book_id, session_id, kind, owner, epoch, role, label, detail) "
                + "values (?, ?, 'leadership', ?, ?, ?, ?, cast(? as jsonb))";
        try (Connection connection = db.connect();
             PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            statement.setString(3, owner);
            statement.setLong(4, epoch);
            statement.setString(5, role);
            statement.setString(6, label);
            Map<String, Object> detail = Json.object();
            detail.put("leader_owner", leaderOwner);
            detail.put("ready", ready);
            detail.put("observed_at_epoch_ms", System.currentTimeMillis());
            statement.setString(7, Json.write(detail));
            statement.executeUpdate();
            connection.commit();
        } catch (SQLException exception) {
            throw new EngineException("cannot record leadership observation: "
                    + exception.getMessage(), exception);
        }
    }

    /** Counters and collision inventory for the retained-session identity evidence. */
    public Map<String, Object> identityDiagnostics() {
        Map<String, Object> report = Json.object();
        try (Connection connection = db.connect()) {
            try (Statement statement = connection.createStatement()) {
                try (ResultSet rows = statement.executeQuery(
                        "select count(*) from journal_command")) {
                    rows.next();
                    report.put("commands", rows.getLong(1));
                }
                try (ResultSet rows = statement.executeQuery(
                        "select count(*) from journal_command_identity")) {
                    rows.next();
                    report.put("identity_keys", rows.getLong(1));
                }
                try (ResultSet rows = statement.executeQuery(
                        "select count(*) from journal_command_identity_collision")) {
                    rows.next();
                    report.put("legacy_collision_keys", rows.getLong(1));
                }
                List<Map<String, Object>> collisions = new ArrayList<>();
                try (ResultSet rows = statement.executeQuery(
                        "select book_id, client_id, command_id, sessions, row_count "
                                + "from journal_command_identity_collision "
                                + "order by book_id, client_id, command_id limit 100")) {
                    while (rows.next()) {
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("book_id", rows.getString(1));
                        item.put("client_id", rows.getString(2));
                        item.put("command_id", rows.getString(3));
                        item.put("sessions", Json.parse(rows.getString(4)));
                        item.put("rows", rows.getLong(5));
                        collisions.add(item);
                    }
                }
                try (PreparedStatement sessionStatement = connection.prepareStatement(
                        "select count(*) from journal_command where book_id = ? and session_id = ?")) {
                    sessionStatement.setString(1, config.bookId());
                    sessionStatement.setString(2, config.sessionId());
                    try (ResultSet rows = sessionStatement.executeQuery()) {
                        rows.next();
                        report.put("session_commands", rows.getLong(1));
                    }
                }
                try (PreparedStatement identityStatement = connection.prepareStatement(
                        "select count(*) from journal_command_identity "
                                + "where book_id = ? and session_id = ?")) {
                    identityStatement.setString(1, config.bookId());
                    identityStatement.setString(2, config.sessionId());
                    try (ResultSet rows = identityStatement.executeQuery()) {
                        rows.next();
                        report.put("session_identity_keys", rows.getLong(1));
                    }
                }
                report.put("collisions", collisions);
                report.put("migration_marker", migrationMarker(connection));
            }
        } catch (SQLException exception) {
            throw new EngineException("identity diagnostics failed: "
                    + exception.getMessage(), exception);
        }
        return report;
    }

    private Map<String, Object> deliveryMetadata(Object servedBy, Object epoch) {
        return deliveryMetadata(servedBy, epoch, null, null, false, false);
    }

    private Map<String, Object> deliveryMetadata(Object servedBy, Object epoch,
                                                 Object responseServedBy, Object responseEpoch,
                                                 boolean retry, boolean duplicateDelivery) {
        Map<String, Object> delivery = Json.object();
        delivery.put("version", 1);
        delivery.put("served_by", servedBy);
        delivery.put("epoch", epoch);
        delivery.put("retry", retry);
        delivery.put("duplicate_delivery", duplicateDelivery);
        if (responseServedBy != null) {
            delivery.put("response_served_by", responseServedBy);
        }
        if (responseEpoch != null) {
            delivery.put("response_epoch", responseEpoch);
        }
        return delivery;
    }

    private boolean migrationMarker(Connection connection) throws SQLException {
        try (PreparedStatement statement = connection.prepareStatement(
                "select count(*) from journal_migration where name = 'command-identity-v1'")) {
            try (ResultSet result = statement.executeQuery()) {
                result.next();
                return result.getLong(1) > 0;
            }
        }
    }

    // ---------------------------------------------------------------- recovery

    private void ensureBookRow() {
        String sql = "insert into journal_book (book_id, session_id, owner, epoch, lease_expiry, last_sequence) "
                + "values (?, ?, null, 1, null, 0) on conflict (book_id, session_id) do nothing";
        try (Connection connection = db.connect();
             PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            statement.executeUpdate();
            connection.commit();
        } catch (SQLException exception) {
            throw new EngineException("cannot ensure book row: " + exception.getMessage(), exception);
        }
    }

    private void recover() {
        long started = System.nanoTime();
        try (Connection connection = db.connect()) {
            BookRow row = readBookRow(connection, false);
            Recovery recovery = rebuild(connection, row.lastSequence(), row.lastHistoryHash());
            this.committed = recovery.book();
            this.committedHash = recovery.hash();
            this.lastSequence = recovery.book().lastSequence();
            this.snapshotSequenceUsed = recovery.snapshotSeq() == 0 ? null : recovery.snapshotSeq();
            this.snapshotFallbacks = recovery.fallbacks();
            this.recoveryMillis = (System.nanoTime() - started) / 1_000_000L;
        } catch (SQLException exception) {
            throw new EngineException("recovery failed: " + exception.getMessage(), exception);
        }
    }

    /**
     * Rebuilds book state from durable evidence only: the newest valid snapshot plus the
     * committed event suffix, with continuous sequence and event-index checks.
     */
    private Recovery rebuild(Connection connection, long expectedLastSequence, String expectedHash)
            throws SQLException {
        List<SnapshotRow> snapshots = readSnapshots(connection);
        OrderBook book = null;
        long snapshotSequence = 0;
        long fallbacks = 0;
        for (SnapshotRow snapshot : snapshots) {
            try {
                if (!Hashing.sha256Hex(snapshot.payload()).equals(snapshot.checksum())) {
                    fallbacks++;
                    continue;
                }
                OrderBook candidate = restoreFromCanonicalDocument(snapshot.payload());
                if (!candidate.bookHash().equals(snapshot.canonicalHash())) {
                    fallbacks++;
                    continue;
                }
                book = candidate;
                snapshotSequence = snapshot.snapshotSeq();
                break;
            } catch (RuntimeException exception) {
                fallbacks++;
            }
        }
        if (book == null) {
            book = new OrderBook(config.bookId(), config.sessionId());
            if (!snapshots.isEmpty()) {
                fallbacks = snapshots.size();
            }
        }
        // Read the whole event log: the history chain is verified from genesis and the book is
        // advanced from the newest valid snapshot, so a snapshot stays an optimization only.
        List<EventRow> events = readEventsAfter(connection, 0);
        Map<Long, List<EventRow>> grouped = new LinkedHashMap<>();
        for (EventRow event : events) {
            grouped.computeIfAbsent(event.commandSeq(), ignored -> new ArrayList<>()).add(event);
        }
        String chain = Hashing.sha256Hex(HISTORY_GENESIS);
        long expected = 1;
        while (expected <= expectedLastSequence) {
            List<EventRow> rows = grouped.get(expected);
            if (rows == null || rows.isEmpty()) {
                throw new ReplayBlockedException(expected,
                        "missing committed events for sequence " + expected);
            }
            int expectedIndex = 1;
            for (EventRow event : rows) {
                if (event.eventIndex() != expectedIndex) {
                    throw new ReplayBlockedException(expected,
                            "event index gap at sequence " + expected + ": expected "
                                    + expectedIndex + " but found " + event.eventIndex());
                }
                chain = chainStep(chain, expected, event.eventType(), event.payload());
                if (expected > snapshotSequence) {
                    applyEvent(book, expected, event);
                }
                expectedIndex++;
            }
            if (expected > snapshotSequence) {
                book.advanceTo(Math.max(book.lastSequence(), expected));
            }
            expected++;
        }
        if (expectedHash != null && !chain.equals(expectedHash)
                && !expectedHash.equals(book.bookHash())) {
            throw new ReplayBlockedException(expectedLastSequence,
                    "history chain mismatch after replay at sequence " + expectedLastSequence);
        }
        return new Recovery(book, chain, snapshotSequence, fallbacks);
    }

    private String chainStep(String previous, long sequence, String eventType, Object payload) {
        Object normalized = payload instanceof String text ? Json.parse(text) : payload;
        return Hashing.sha256Hex(previous + "|" + sequence + "|" + eventType + "|"
                + Hashing.canonicalJson(normalized));
    }

    private String replayRange(Connection connection, OrderBook working, long fromSequence,
                               long toSequence, String startChain) throws SQLException {
        List<EventRow> suffix = readEventsAfter(connection, fromSequence - 1);
        Map<Long, List<EventRow>> grouped = new LinkedHashMap<>();
        for (EventRow event : suffix) {
            if (event.commandSeq() > toSequence) {
                continue;
            }
            grouped.computeIfAbsent(event.commandSeq(), ignored -> new ArrayList<>()).add(event);
        }
        for (long sequence = fromSequence; sequence <= toSequence; sequence++) {
            List<EventRow> events = grouped.get(sequence);
            if (events == null || events.isEmpty()) {
                throw new ReplayBlockedException(sequence,
                        "missing committed events for sequence " + sequence);
            }
            int expectedIndex = 1;
            for (EventRow event : events) {
                if (event.eventIndex() != expectedIndex) {
                    throw new ReplayBlockedException(sequence,
                            "event index gap at sequence " + sequence + ": expected "
                                    + expectedIndex + " but found " + event.eventIndex());
                }
                startChain = chainStep(startChain, sequence, event.eventType(), event.payload());
                applyEvent(working, sequence, event);
                expectedIndex++;
            }
            working.advanceTo(sequence);
        }
        return startChain;
    }

    private void applyEvent(OrderBook book, long commandSequence, EventRow event) {
        Map<String, Object> payload = Json.asObject(Json.parse(event.payload()));
        switch (event.eventType()) {
            case EventTypes.ORDER_ACCEPTED -> {
                Order order = new Order(
                        commandSequence,
                        Json.asString(payload.get("order_id")),
                        Json.asString(payload.get("account")),
                        Side.valueOf(Json.asString(payload.get("side"))),
                        Json.asLong(payload.get("price_ticks")),
                        Json.asLong(payload.get("quantity_lots")),
                        Json.stringOrNull(payload.get("client_id")),
                        Json.stringOrNull(payload.get("command_id")));
                book.replayAcceptedOrder(order);
            }
            case EventTypes.TRADE_EXECUTED -> book.replayTrade(
                    Json.asString(payload.get("order_id")),
                    Json.asString(payload.get("maker_order_id")),
                    Json.asLong(payload.get("quantity_lots")));
            case EventTypes.ORDER_CANCELLED -> book.replayCancel(
                    Json.asString(payload.get("order_id")),
                    Json.asLong(payload.get("cancelled_lots")));
            case EventTypes.ORDER_REJECTED -> {
                // Business rejections do not change book state.
            }
            default -> throw new ReplayBlockedException(commandSequence,
                    "unknown event type at sequence " + commandSequence + ": " + event.eventType());
        }
    }

    private OrderBook restoreFromCanonicalDocument(String document) {
        Map<String, Object> root = Json.asObject(Json.parse(document));
        OrderBook book = new OrderBook(Json.asString(root.get("book_id")), Json.asString(root.get("session_id")));
        book.restoreSequence(Json.asLong(root.get("last_sequence")));
        for (Object item : Json.asList(root.get("orders"))) {
            Map<String, Object> stored = Json.asObject(item);
            Order order = Order.restore(
                    Json.asLong(stored.get("sequence")),
                    Json.asString(stored.get("order_id")),
                    Json.asString(stored.get("account")),
                    Side.valueOf(Json.asString(stored.get("side"))),
                    Json.asLong(stored.get("price_ticks")),
                    Json.asLong(stored.get("quantity_lots")),
                    Json.asLong(stored.get("executed_lots")),
                    Json.asLong(stored.get("cancelled_lots")),
                    OrderStatus.valueOf(Json.asString(stored.get("status"))));
            book.replayAcceptedOrder(order);
        }
        return book;
    }

    // ---------------------------------------------------------------- commands

    /** Commits one command and returns its durable receipt. */
    private final Object submitLock = new Object();
    private volatile TimingHistogram queueWaitTiming = new TimingHistogram();
    private volatile TimingHistogram matchTiming = new TimingHistogram();
    private volatile TimingHistogram persistTiming = new TimingHistogram();
    private volatile TimingHistogram precheckTiming = new TimingHistogram();
    private volatile TimingHistogram copyTiming = new TimingHistogram();
    private volatile TimingHistogram applyTiming = new TimingHistogram();
    private volatile TimingHistogram sqlBatchTiming = new TimingHistogram();
    private volatile TimingHistogram commitTiming = new TimingHistogram();

    public Map<String, Object> submit(Command command) {
        return submit(command, null);
    }

    /**
     * Queues one command for the next durable batch and waits for its committed receipt.
     *
     * <p>The batch transaction is the durable ACK: receipts, events, outbox rows and the fence row
     * become visible together, and no caller receives a receipt before the commit. Callers that time
     * out keep the idempotent retry contract: a retry resolves either the committed receipt or the
     * explicit overload refusal.</p>
     */
    public Map<String, Object> submit(Command command, Long ingressEpochMs) {
        PendingCommand pending = new PendingCommand(command, ingressEpochMs, System.nanoTime());
        if (!pendingQueue.offer(pending)) {
            queueFullCount.increment();
            throw new EngineException("command queue full (capacity "
                    + pendingQueue.size() + "), retry after the backlog drains");
        }
        try {
            return pending.result.get(submitTimeoutMillis, TimeUnit.MILLISECONDS);
        } catch (TimeoutException timeout) {
            throw new EngineException("durable commit timed out after " + submitTimeoutMillis
                    + " ms; retry the command with the same identifiers");
        } catch (ExecutionException failure) {
            Throwable cause = failure.getCause() == null ? failure : failure.getCause();
            if (cause instanceof EngineException engineFailure) {
                throw engineFailure;
            }
            if (cause instanceof RuntimeException runtime) {
                throw runtime;
            }
            throw new EngineException("durable commit failed: " + cause.getMessage(), cause);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new EngineException("interrupted while waiting for the durable commit");
        }
    }

    public Map<String, Object> timingSnapshot() {
        Map<String, Object> timings = new LinkedHashMap<>();
        timings.put("queue_wait", queueWaitTiming.toJson());
        timings.put("match", matchTiming.toJson());
        timings.put("persist", persistTiming.toJson());
        timings.put("precheck", precheckTiming.toJson());
        timings.put("copy", copyTiming.toJson());
        timings.put("apply", applyTiming.toJson());
        timings.put("sql_batch", sqlBatchTiming.toJson());
        timings.put("commit", commitTiming.toJson());
        OrderBook state = committed;
        timings.put("book_orders", state == null ? 0 : state.orders().size());
        timings.putAll(batchDiagnostics());
        return timings;
    }

    public void resetTiming() {
        queueWaitTiming = new TimingHistogram();
        matchTiming = new TimingHistogram();
        persistTiming = new TimingHistogram();
        precheckTiming = new TimingHistogram();
        copyTiming = new TimingHistogram();
        applyTiming = new TimingHistogram();
        sqlBatchTiming = new TimingHistogram();
        commitTiming = new TimingHistogram();
        queueFullCount.reset();
        batchCount.reset();
        batchCommandCount.reset();
    }

    public Map<String, Object> batchDiagnostics() {
        Map<String, Object> diagnostics = new LinkedHashMap<>();
        diagnostics.put("batch_size_limit", batchSize);
        diagnostics.put("batch_dwell_micros", batchDwellNanos / 1000);
        diagnostics.put("queue_capacity", pendingQueue.size() + pendingQueue.remainingCapacity());
        diagnostics.put("queue_depth", pendingQueue.size());
        diagnostics.put("queue_full_rejections", queueFullCount.sum());
        diagnostics.put("batches_committed", batchCount.sum());
        diagnostics.put("batched_commands", batchCommandCount.sum());
        return diagnostics;
    }

    private void writerLoop() {
        while (writerRunning.get()) {
            PendingCommand first;
            try {
                first = pendingQueue.poll(100, TimeUnit.MILLISECONDS);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                return;
            }
            if (first == null) {
                continue;
            }
            List<PendingCommand> batch = new ArrayList<>(batchSize);
            batch.add(first);
            long deadline = System.nanoTime() + batchDwellNanos;
            while (batch.size() < batchSize) {
                long remaining = deadline - System.nanoTime();
                PendingCommand next;
                try {
                    next = remaining > 0 ? pendingQueue.poll(remaining, TimeUnit.NANOSECONDS)
                            : pendingQueue.poll();
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                    return;
                }
                if (next == null) {
                    break;
                }
                batch.add(next);
            }
            commitBatch(batch);
        }
    }

    private void commitBatch(List<PendingCommand> batch) {
        // Serialize batch publication with the leader's replica reconciliation: both publish
        // committed state, and a maintenance rebuild must never install an older replica between
        // the fence check and the copy used to apply a batch.
        synchronized (this) {
            commitBatchLocked(batch);
        }
    }

    private void commitBatchLocked(List<PendingCommand> batch) {
        long queueWaitMax = 0;
        for (PendingCommand pending : batch) {
            long waited = System.nanoTime() - pending.enqueuedNanos;
            queueWaitMax = Math.max(queueWaitMax, waited);
            queueWaitTiming.recordNanos(waited);
        }
        try (Connection connection = db.connect()) {
            try {
                BookRow row = lockBookRow(connection);
                long epoch = acquireOwnership(connection, row);
                row = ensureReplicaConsistent(connection, row);
                long precheckStarted = System.nanoTime();
                Map<String, Map<String, Object>> existingById =
                        findExistingBatch(connection, batch);
                Map<String, Map<String, Object>> identityById =
                        findExistingIdentities(connection, batch);
                Map<String, Map<String, Object>> collisionById =
                        findCollisionIdentities(connection, batch);
                List<PendingCommand> fresh = new ArrayList<>();
                Map<String, PendingCommand> inBatch = new LinkedHashMap<>();
                for (PendingCommand pending : batch) {
                    String key = pending.command.clientId() + "\u0000"
                            + pending.command.commandId();
                    Map<String, Object> identity = identityById.get(key);
                    if (identity != null) {
                        pending.result.complete(duplicateOrConflict(pending.command,
                                pending.command.requestDigest(), identity,
                                Json.stringOrNull(identity.get("session_id")),
                                Json.asLong(identity.get("command_seq")), epoch));
                        continue;
                    }
                    Map<String, Object> collision = collisionById.get(key);
                    if (collision != null) {
                        pending.result.complete(legacyCollision(pending.command, collision));
                        continue;
                    }
                    Map<String, Object> legacy = existingById.get(key);
                    if (legacy != null) {
                        pending.result.complete(duplicateOrConflict(pending.command,
                                pending.command.requestDigest(), legacy, null, null, epoch));
                        continue;
                    }
                    PendingCommand first = inBatch.get(key);
                    if (first != null) {
                        if (first.command.requestDigest().equals(pending.command.requestDigest())) {
                            pending.duplicateOf = first;
                        } else {
                            pending.result.complete(conflictReceipt(pending.command,
                                    pending.command.requestDigest(), null, null, false));
                        }
                        continue;
                    }
                    inBatch.put(key, pending);
                    fresh.add(pending);
                }
                precheckTiming.recordNanos(System.nanoTime() - precheckStarted);
                if (fresh.isEmpty()) {
                    connection.commit();
                    return;
                }
                long sequence = row.lastSequence();
                long copyStarted = System.nanoTime();
                OrderBook working = committed;
                copyTiming.recordNanos(System.nanoTime() - copyStarted);
                String chain = committedHash != null ? committedHash
                        : Hashing.sha256Hex(HISTORY_GENESIS);
                long matchStarted = System.nanoTime();
                for (PendingCommand pending : fresh) {
                    sequence++;
                    pending.sequence = sequence;
                    AppliedCommand applied = applyCommand(working, pending.command, sequence);
                    working.advanceTo(sequence);
                    pending.applied = applied;
                }
                long applyNanos = System.nanoTime() - matchStarted;
                applyTiming.recordNanos(applyNanos);
                matchTiming.recordNanos(applyNanos);
                for (PendingCommand pending : fresh) {
                    for (EventSpec spec : pending.applied.events()) {
                        chain = chainStep(chain, pending.sequence, spec.eventType(), spec.payload());
                    }
                }
                String newHash = chain;
                for (PendingCommand pending : fresh) {
                    barrier.hit(FaultBarrier.BEFORE_COMMIT, pending.sequence);
                }
                long persistStarted = System.nanoTime();
                long sqlBatchStarted = persistStarted;
                persistBatchInner(connection, fresh, epoch, sequence, chain, sqlBatchStarted);
                persistTiming.recordNanos(System.nanoTime() - persistStarted);
                long commitStarted = System.nanoTime();
                connection.commit();
                commitTiming.recordNanos(System.nanoTime() - commitStarted);
                batchCount.increment();
                batchCommandCount.add(fresh.size());
                this.lastSequence = sequence;
                this.committedHash = chain;
                for (PendingCommand pending : fresh) {
                    barrier.hit(FaultBarrier.AFTER_COMMIT_BEFORE_REPLY, pending.sequence);
                    Map<String, Object> response =
                            new LinkedHashMap<>(pending.applied.receipt());
                    response.put("_served_by", config.ownerId());
                    response.put("_epoch", epoch);
                    response.put("_response_served_by", config.ownerId());
                    response.put("_response_epoch", epoch);
                    response.put("delivery", deliveryMetadata(config.ownerId(), epoch,
                            config.ownerId(), epoch, false, false));
                    pending.result.complete(response);
                }
                for (PendingCommand pending : batch) {
                    if (pending.duplicateOf != null) {
                        Map<String, Object> duplicate =
                                new LinkedHashMap<>(normalizedStoredReceipt(
                                        pending.duplicateOf.applied.receipt()));
                        duplicate.put("outcome", Receipt.Outcome.DUPLICATE.name());
                        duplicate.put("_retry", false);
                        duplicate.put("_duplicate_delivery", true);
                        duplicate.put("_served_by", config.ownerId());
                        duplicate.put("_epoch", epoch);
                        duplicate.put("_response_served_by", config.ownerId());
                        duplicate.put("_response_epoch", epoch);
                        duplicate.put("delivery", deliveryMetadata(config.ownerId(), epoch,
                                config.ownerId(), epoch, false, true));
                        pending.result.complete(duplicate);
                    }
                }
            } catch (SQLException exception) {
                rollbackQuietly(connection);
                restoreReplica();
                failBatch(batch, new EngineException("command commit failed: "
                        + exception.getMessage(), exception));
            } catch (RuntimeException exception) {
                rollbackQuietly(connection);
                restoreReplica();
                failBatch(batch, exception);
            }
        } catch (SQLException exception) {
            failBatch(batch, new EngineException("cannot open journal connection: "
                    + exception.getMessage(), exception));
        }
    }

    private void restoreReplica() {
        try (Connection connection = db.connect()) {
            BookRow row = readBookRow(connection, false);
            Recovery recovery = rebuild(connection, row.lastSequence(), row.lastHistoryHash());
            this.committed = recovery.book();
            this.committedHash = recovery.hash();
            this.lastSequence = recovery.book().lastSequence();
        } catch (RuntimeException | SQLException failure) {
            throw new EngineException("replica restore failed after a rolled back batch: "
                    + failure.getMessage(), failure);
        }
    }

    private void failBatch(List<PendingCommand> batch, RuntimeException failure) {
        for (PendingCommand pending : batch) {
            pending.result.completeExceptionally(failure);
        }
    }

    private void persistBatchInner(Connection connection, List<PendingCommand> commands, long epoch,
                                   long lastSequence, String newHash, long startedNanos)
            throws SQLException {
        List<Map<String, Object>> commandRows = new ArrayList<>(commands.size());
        List<Map<String, Object>> identityRows = new ArrayList<>(commands.size());
        List<Map<String, Object>> eventRows = new ArrayList<>(commands.size() * 3);
        List<Map<String, Object>> outboxRows = new ArrayList<>(commands.size() * 3);
        for (PendingCommand pending : commands) {
            Map<String, Object> commandRow = new LinkedHashMap<>();
            commandRow.put("book_id", config.bookId());
            commandRow.put("session_id", config.sessionId());
            commandRow.put("command_seq", pending.sequence);
            commandRow.put("operation", pending.command.operation());
            commandRow.put("client_id", pending.command.clientId());
            commandRow.put("command_id", pending.command.commandId());
            commandRow.put("request_digest", pending.command.requestDigest());
            commandRow.put("canonical_request", pending.command.canonicalRequest());
            commandRow.put("receipt", pending.applied.receipt());
            commandRow.put("ingress_epoch_ms", pending.ingressEpochMs);
            commandRow.put("serving_owner", config.ownerId());
            commandRow.put("serving_epoch", epoch);
            commandRows.add(commandRow);
            Map<String, Object> identityRow = new LinkedHashMap<>();
            identityRow.put("book_id", config.bookId());
            identityRow.put("client_id", pending.command.clientId());
            identityRow.put("command_id", pending.command.commandId());
            identityRow.put("session_id", config.sessionId());
            identityRow.put("command_seq", pending.sequence);
            identityRow.put("operation", pending.command.operation());
            identityRow.put("request_digest", pending.command.requestDigest());
            identityRows.add(identityRow);
            int eventIndex = 1;
            for (EventSpec spec : pending.applied.events()) {
                String eventId = config.sessionId() + "/" + pending.sequence + "/" + eventIndex;
                Map<String, Object> eventRow = new LinkedHashMap<>();
                eventRow.put("book_id", config.bookId());
                eventRow.put("session_id", config.sessionId());
                eventRow.put("command_seq", pending.sequence);
                eventRow.put("event_index", eventIndex);
                eventRow.put("event_id", eventId);
                eventRow.put("event_type", spec.eventType());
                eventRow.put("payload", spec.payload());
                eventRows.add(eventRow);
                Map<String, Object> outboxRow = new LinkedHashMap<>(eventRow);
                outboxRow.put("topic", EventTypes.topicFor(spec.eventType()));
                outboxRows.add(outboxRow);
                eventIndex++;
            }
        }
        String commandSql = "insert into journal_command (book_id, session_id, command_seq, operation, "
                + "client_id, command_id, request_digest, canonical_request, receipt, ingress_epoch_ms, "
                + "serving_owner, serving_epoch) "
                + "select book_id, session_id, command_seq, operation, client_id, command_id, "
                + "request_digest, canonical_request, receipt, ingress_epoch_ms, serving_owner, "
                + "serving_epoch "
                + "from jsonb_to_recordset(cast(? as jsonb)) as r(book_id text, session_id text, "
                + "command_seq bigint, operation text, client_id text, command_id text, "
                + "request_digest text, canonical_request jsonb, receipt jsonb, "
                + "ingress_epoch_ms bigint, serving_owner text, serving_epoch bigint)";
        insertRows(connection, commandSql, commandRows);
        String identitySql = "insert into journal_command_identity (book_id, client_id, command_id, "
                + "session_id, command_seq, operation, request_digest) "
                + "select book_id, client_id, command_id, session_id, command_seq, operation, "
                + "request_digest from jsonb_to_recordset(cast(? as jsonb)) as r(book_id text, "
                + "client_id text, command_id text, session_id text, command_seq bigint, "
                + "operation text, request_digest text)";
        insertRows(connection, identitySql, identityRows);
        String eventSql = "insert into journal_event (book_id, session_id, command_seq, event_index, "
                + "event_id, event_type, schema_version, payload) select book_id, session_id, "
                + "command_seq, event_index, event_id, event_type, 1, payload "
                + "from jsonb_to_recordset(cast(? as jsonb)) as r(book_id text, session_id text, "
                + "command_seq bigint, event_index int, event_id text, event_type text, payload jsonb)";
        insertRows(connection, eventSql, eventRows);
        String outboxSql = "insert into journal_outbox (book_id, session_id, command_seq, event_index, "
                + "event_id, schema_version, topic, payload) select book_id, session_id, command_seq, "
                + "event_index, event_id, 1, topic, payload "
                + "from jsonb_to_recordset(cast(? as jsonb)) as r(book_id text, session_id text, "
                + "command_seq bigint, event_index int, event_id text, topic text, payload jsonb)";
        insertRows(connection, outboxSql, outboxRows);
        String updateBook = "update journal_book set last_sequence = ?, last_history_hash = ?, "
                + "owner = ?, epoch = ?, lease_expiry = now() + (? * interval '1 second'), "
                + "updated_at = now() where book_id = ? and session_id = ? and epoch = ?";
        try (PreparedStatement statement = connection.prepareStatement(updateBook)) {
            statement.setLong(1, lastSequence);
            statement.setString(2, newHash);
            statement.setString(3, config.ownerId());
            statement.setLong(4, epoch);
            statement.setLong(5, config.leaseSeconds());
            statement.setString(6, config.bookId());
            statement.setString(7, config.sessionId());
            statement.setLong(8, epoch);
            int updated = statement.executeUpdate();
            if (updated != 1) {
                throw new EngineException("stale epoch rejected at storage (sequence "
                        + lastSequence + ")");
            }
        }
        sqlBatchTiming.recordNanos(System.nanoTime() - startedNanos);
    }

    private void insertRows(Connection connection, String sql, List<Map<String, Object>> rows)
            throws SQLException {
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, Json.write(rows));
            statement.executeUpdate();
        }
    }

    private static final class PendingCommand {
        private final Command command;
        private final Long ingressEpochMs;
        private final long enqueuedNanos;
        private final CompletableFuture<Map<String, Object>> result = new CompletableFuture<>();
        private long sequence;
        private AppliedCommand applied;
        private PendingCommand duplicateOf;

        private PendingCommand(Command command, Long ingressEpochMs, long enqueuedNanos) {
            this.command = command;
            this.ingressEpochMs = ingressEpochMs;
            this.enqueuedNanos = enqueuedNanos;
        }
    }

    private Map<String, Object> duplicateOrConflict(Command command, String digest,
                                                   Map<String, Object> existing,
                                                   String existingSessionId,
                                                   Long existingCommandSeq,
                                                   long responseEpoch) {
        String storedDigest = Json.asString(existing.get("request_digest"));
        boolean sameSession = existingSessionId == null
                || existingSessionId.equals(command.sessionId());
        if (sameSession && storedDigest.equals(digest)) {
            Map<String, Object> storedReceipt =
                    normalizedStoredReceipt(Json.asObject(existing.get("receipt")));
            Map<String, Object> duplicate = new LinkedHashMap<>(storedReceipt);
            duplicate.put("outcome", Receipt.Outcome.DUPLICATE.name());
            duplicate.put("_retry", true);
            duplicate.put("_duplicate_delivery", true);
            duplicate.put("_served_by", existing.get("serving_owner"));
            duplicate.put("_epoch", existing.get("serving_epoch"));
            duplicate.put("_response_served_by", config.ownerId());
            duplicate.put("_response_epoch", responseEpoch);
            Map<String, Object> delivery = deliveryMetadata(existing.get("serving_owner"),
                    existing.get("serving_epoch"), config.ownerId(), responseEpoch,
                    true, true);
            duplicate.put("delivery", delivery);
            return duplicate;
        }
        return conflictReceipt(command, digest, existingSessionId, existingCommandSeq, false);
    }

    private Map<String, Object> conflictReceipt(Command command, String digest,
                                                String existingSessionId,
                                                Long existingCommandSeq,
                                                boolean legacyCollision) {
        Map<String, Object> conflict = new LinkedHashMap<>();
        conflict.put("schema_version", 1);
        conflict.put("command_seq", 0L);
        conflict.put("operation", command.operation());
        conflict.put("client_id", command.clientId());
        conflict.put("command_id", command.commandId());
        conflict.put("book_id", config.bookId());
        conflict.put("session_id", config.sessionId());
        conflict.put("outcome", Receipt.Outcome.CONFLICT.name());
        conflict.put("business_outcome", "UNKNOWN");
        conflict.put("business_outcome_unknown_reason", "IDEMPOTENCY_CONFLICT");
        conflict.put("order_id", null);
        conflict.put("executed_lots", 0L);
        conflict.put("remaining_lots", 0L);
        conflict.put("cancelled_lots", 0L);
        conflict.put("execution_ids", List.of());
        conflict.put("reason", RejectReason.IDEMPOTENCY_CONFLICT.name());
        conflict.put("request_digest", digest);
        if (existingSessionId != null) {
            conflict.put("existing_session_id", existingSessionId);
        }
        if (existingCommandSeq != null) {
            conflict.put("existing_command_seq", existingCommandSeq);
        }
        if (legacyCollision) {
            conflict.put("legacy_collision", true);
        }
        return conflict;
    }

    private Map<String, Object> legacyCollision(Command command, Map<String, Object> collision) {
        Map<String, Object> conflict = conflictReceipt(command, command.requestDigest(),
                null, null, true);
        conflict.put("collision_sessions", collision.get("sessions"));
        return conflict;
    }

    private Map<String, Map<String, Object>> findExistingIdentities(
            Connection connection, List<PendingCommand> batch) throws SQLException {
        Map<String, Map<String, Object>> result = new LinkedHashMap<>();
        if (batch.isEmpty()) {
            return result;
        }
        Map<String, List<String>> idsByClient = new LinkedHashMap<>();
        for (PendingCommand pending : batch) {
            idsByClient.computeIfAbsent(pending.command.clientId(), ignored -> new ArrayList<>())
                    .add(pending.command.commandId());
        }
        String sql = "select i.client_id, i.command_id, i.session_id, i.command_seq, "
                + "i.request_digest, c.receipt::text, c.serving_owner, c.serving_epoch "
                + "from journal_command_identity i join journal_command c "
                + "on c.book_id = i.book_id and c.session_id = i.session_id "
                + "and c.command_seq = i.command_seq "
                + "where i.book_id = ? and i.client_id = ? and i.command_id = any (?)";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            for (Map.Entry<String, List<String>> entry : idsByClient.entrySet()) {
                statement.setString(1, config.bookId());
                statement.setString(2, entry.getKey());
                statement.setArray(3, connection.createArrayOf("text",
                        entry.getValue().toArray(new String[0])));
                try (ResultSet rows = statement.executeQuery()) {
                    while (rows.next()) {
                        Map<String, Object> row = new LinkedHashMap<>();
                        row.put("session_id", rows.getString("session_id"));
                        row.put("command_seq", rows.getLong("command_seq"));
                        row.put("request_digest", rows.getString("request_digest"));
                        row.put("receipt", Json.parse(rows.getString(6)));
                        row.put("serving_owner", rows.getString(7));
                        row.put("serving_epoch", rows.getObject(8));
                        result.put(rows.getString("client_id") + "\u0000"
                                + rows.getString("command_id"), row);
                    }
                }
            }
        }
        return result;
    }

    private Map<String, Map<String, Object>> findCollisionIdentities(
            Connection connection, List<PendingCommand> batch) throws SQLException {
        Map<String, Map<String, Object>> result = new LinkedHashMap<>();
        if (batch.isEmpty()) {
            return result;
        }
        Map<String, List<String>> idsByClient = new LinkedHashMap<>();
        for (PendingCommand pending : batch) {
            idsByClient.computeIfAbsent(pending.command.clientId(), ignored -> new ArrayList<>())
                    .add(pending.command.commandId());
        }
        String sql = "select client_id, command_id, sessions::text "
                + "from journal_command_identity_collision "
                + "where book_id = ? and client_id = ? and command_id = any (?)";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            for (Map.Entry<String, List<String>> entry : idsByClient.entrySet()) {
                statement.setString(1, config.bookId());
                statement.setString(2, entry.getKey());
                statement.setArray(3, connection.createArrayOf("text",
                        entry.getValue().toArray(new String[0])));
                try (ResultSet rows = statement.executeQuery()) {
                    while (rows.next()) {
                        Map<String, Object> row = new LinkedHashMap<>();
                        row.put("sessions", Json.parse(rows.getString("sessions")));
                        result.put(rows.getString("client_id") + "\u0000"
                                + rows.getString("command_id"), row);
                    }
                }
            }
        }
        return result;
    }

    private AppliedCommand applyCommand(OrderBook book, Command command, long sequence) {
        if (command instanceof PlaceLimitCommand place) {
            return applyPlace(book, place, sequence);
        }
        if (command instanceof CancelOrderCommand cancel) {
            return applyCancel(book, cancel, sequence);
        }
        throw new EngineException("unsupported command: " + command.operation());
    }

    private AppliedCommand applyPlace(OrderBook book, PlaceLimitCommand command, long sequence) {
        String digest = command.requestDigest();
        String rejection = null;
        if (!Units.validPriceTicks(command.priceTicks())) {
            rejection = command.priceTicks() <= 0
                    ? RejectReason.INVALID_PRICE_TICKS.name()
                    : RejectReason.OUT_OF_RANGE.name();
        } else if (!Units.validQuantityLots(command.quantityLots())) {
            rejection = command.quantityLots() <= 0
                    ? RejectReason.INVALID_QUANTITY_LOTS.name()
                    : RejectReason.OUT_OF_RANGE.name();
        }
        if (rejection != null) {
            Map<String, Object> payload = Json.object();
            payload.put("order_id", null);
            payload.put("account", command.clientId());
            payload.put("reason", rejection);
            payload.put("operation", command.operation());
            Receipt receipt = new Receipt(sequence, command.operation(), command.clientId(), command.commandId(),
                    config.bookId(), config.sessionId(), Receipt.Outcome.REJECTED, null, 0L, 0L, 0L,
                    List.of(), rejection, digest);
            return new AppliedCommand(receipt.toJsonMap(),
                    List.of(new EventSpec(EventTypes.ORDER_REJECTED, payload)));
        }
        OrderBook.PlaceResult result = book.placeLimit(command, sequence);
        List<EventSpec> events = new ArrayList<>();
        Map<String, Object> accepted = Json.object();
        accepted.put("order_id", result.orderId());
        accepted.put("account", command.clientId());
        accepted.put("side", command.side().name());
        accepted.put("price_ticks", command.priceTicks());
        accepted.put("quantity_lots", command.quantityLots());
        accepted.put("client_id", command.clientId());
        accepted.put("command_id", command.commandId());
        events.add(new EventSpec(EventTypes.ORDER_ACCEPTED, accepted));
        List<String> executionIds = new ArrayList<>();
        for (Fill fill : result.fills()) {
            Map<String, Object> payload = Json.object();
            payload.put("execution_id", fill.executionId());
            payload.put("order_id", fill.takerOrderId());
            payload.put("maker_order_id", fill.makerOrderId());
            payload.put("buyer", fill.buyerId());
            payload.put("seller", fill.sellerId());
            payload.put("price_ticks", fill.priceTicks());
            payload.put("quantity_lots", fill.quantityLots());
            payload.put("fill_ordinal", fill.fillOrdinal());
            events.add(new EventSpec(EventTypes.TRADE_EXECUTED, payload));
            executionIds.add(fill.executionId());
        }
        if (result.reason() != null) {
            Map<String, Object> payload = Json.object();
            payload.put("order_id", result.orderId());
            payload.put("account", command.clientId());
            payload.put("reason", result.reason());
            payload.put("cancelled_lots", result.cancelledLots());
            events.add(new EventSpec(EventTypes.ORDER_CANCELLED, payload));
        }
        Receipt receipt = new Receipt(sequence, command.operation(), command.clientId(), command.commandId(),
                config.bookId(), config.sessionId(), Receipt.Outcome.ACCEPTED, result.orderId(),
                result.executedLots(), result.remainingLots(), result.cancelledLots(), executionIds,
                result.reason(), digest);
        return new AppliedCommand(receipt.toJsonMap(), events);
    }

    private AppliedCommand applyCancel(OrderBook book, CancelOrderCommand command, long sequence) {
        String digest = command.requestDigest();
        OrderBook.CancelResult result = book.cancelOrder(command, sequence);
        if (result.reason() != null) {
            Map<String, Object> payload = Json.object();
            payload.put("order_id", command.orderId());
            payload.put("account", command.clientId());
            payload.put("reason", result.reason());
            payload.put("operation", command.operation());
            Receipt receipt = new Receipt(sequence, command.operation(), command.clientId(), command.commandId(),
                    config.bookId(), config.sessionId(), Receipt.Outcome.REJECTED, command.orderId(),
                    0L, 0L, 0L, List.of(), result.reason(), digest);
            return new AppliedCommand(receipt.toJsonMap(),
                    List.of(new EventSpec(EventTypes.ORDER_REJECTED, payload)));
        }
        Map<String, Object> payload = Json.object();
        payload.put("order_id", command.orderId());
        payload.put("account", command.clientId());
        payload.put("reason", "CLIENT_CANCEL");
        payload.put("cancelled_lots", result.cancelledLots());
        Receipt receipt = new Receipt(sequence, command.operation(), command.clientId(), command.commandId(),
                config.bookId(), config.sessionId(), Receipt.Outcome.ACCEPTED, command.orderId(),
                0L, 0L, result.cancelledLots(), List.of(), null, digest);
        return new AppliedCommand(receipt.toJsonMap(),
                List.of(new EventSpec(EventTypes.ORDER_CANCELLED, payload)));
    }

    private void persistCommand(Connection connection, Command command, AppliedCommand applied,
                                long epoch, long sequence, String newHash, Long ingressEpochMs)
            throws SQLException {
        String insertCommand = "insert into journal_command (book_id, session_id, command_seq, operation, "
                + "client_id, command_id, request_digest, canonical_request, receipt, ingress_epoch_ms) "
                + "values (?, ?, ?, ?, ?, ?, ?, cast(? as jsonb), cast(? as jsonb), ?)";
        try (PreparedStatement statement = connection.prepareStatement(insertCommand)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            statement.setLong(3, sequence);
            statement.setString(4, command.operation());
            statement.setString(5, command.clientId());
            statement.setString(6, command.commandId());
            statement.setString(7, command.requestDigest());
            statement.setString(8, Json.write(command.canonicalRequest()));
            statement.setString(9, Json.write(applied.receipt()));
            if (ingressEpochMs == null) {
                statement.setNull(10, java.sql.Types.BIGINT);
            } else {
                statement.setLong(10, ingressEpochMs);
            }
            statement.executeUpdate();
        }
        int eventIndex = 1;
        for (EventSpec spec : applied.events()) {
            String eventId = config.sessionId() + "/" + sequence + "/" + eventIndex;
            String payloadJson = Json.write(spec.payload());
            try (PreparedStatement statement = connection.prepareStatement(
                    "insert into journal_event (book_id, session_id, command_seq, event_index, event_id, "
                            + "event_type, schema_version, payload) values (?, ?, ?, ?, ?, ?, 1, cast(? as jsonb))")) {
                statement.setString(1, config.bookId());
                statement.setString(2, config.sessionId());
                statement.setLong(3, sequence);
                statement.setInt(4, eventIndex);
                statement.setString(5, eventId);
                statement.setString(6, spec.eventType());
                statement.setString(7, payloadJson);
                statement.executeUpdate();
            }
            try (PreparedStatement statement = connection.prepareStatement(
                    "insert into journal_outbox (book_id, session_id, command_seq, event_index, event_id, "
                            + "schema_version, topic, payload) values (?, ?, ?, ?, ?, 1, ?, cast(? as jsonb))")) {
                statement.setString(1, config.bookId());
                statement.setString(2, config.sessionId());
                statement.setLong(3, sequence);
                statement.setInt(4, eventIndex);
                statement.setString(5, eventId);
                statement.setString(6, EventTypes.topicFor(spec.eventType()));
                statement.setString(7, payloadJson);
                statement.executeUpdate();
            }
            eventIndex++;
        }
        String updateBook = "update journal_book set last_sequence = ?, last_book_hash = ?, owner = ?, epoch = ?, "
                + "lease_expiry = now() + (? * interval '1 second'), updated_at = now() "
                + "where book_id = ? and session_id = ? and epoch = ?";
        try (PreparedStatement statement = connection.prepareStatement(updateBook)) {
            statement.setLong(1, sequence);
            statement.setString(2, newHash);
            statement.setString(3, config.ownerId());
            statement.setLong(4, epoch);
            statement.setLong(5, config.leaseSeconds());
            statement.setString(6, config.bookId());
            statement.setString(7, config.sessionId());
            statement.setLong(8, epoch);
            int updated = statement.executeUpdate();
            if (updated != 1) {
                throw new EngineException("stale epoch rejected at storage (sequence " + sequence + ")");
            }
        }
    }

    private List<SnapshotRow> readSnapshots(Connection connection) throws SQLException {
        List<SnapshotRow> rows = new ArrayList<>();
        String sql = "select snapshot_seq, checksum, canonical_hash, payload from journal_snapshot "
                + "where book_id = ? and session_id = ? order by snapshot_seq desc";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            try (ResultSet result = statement.executeQuery()) {
                while (result.next()) {
                    rows.add(new SnapshotRow(result.getLong(1), result.getString(2),
                            result.getString(3), result.getString(4)));
                }
            }
        }
        return rows;
    }

    private List<EventRow> readEventsAfter(Connection connection, long afterSequence) throws SQLException {
        List<EventRow> rows = new ArrayList<>();
        String sql = "select command_seq, event_index, event_id, event_type, payload::text "
                + "from journal_event where book_id = ? and session_id = ? and command_seq > ? "
                + "order by command_seq, event_index";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            statement.setLong(3, afterSequence);
            try (ResultSet result = statement.executeQuery()) {
                while (result.next()) {
                    rows.add(new EventRow(result.getLong(1), result.getInt(2), result.getString(3),
                            result.getString(4), result.getString(5)));
                }
            }
        }
        return rows;
    }

    // ---------------------------------------------------------------- queries

    private BookRow lockBookRow(Connection connection) throws SQLException {
        return readBookRow(connection, true);
    }

    private BookRow readBookRow(Connection connection, boolean forUpdate) throws SQLException {
        String sql = "select owner, epoch, (lease_expiry is null or lease_expiry < now()) as lease_expired, "
                + "last_sequence, last_book_hash, last_history_hash, limit_version from journal_book "
                + "where book_id = ? and session_id = ?" + (forUpdate ? " for update" : "");
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            try (ResultSet result = statement.executeQuery()) {
                if (!result.next()) {
                    throw new EngineException("book row missing for " + config.bookId() + "/" + config.sessionId());
                }
                return new BookRow(result.getString("owner"), result.getLong("epoch"),
                        result.getBoolean("lease_expired"), result.getLong("last_sequence"),
                        result.getString("last_book_hash"), result.getString("last_history_hash"),
                        result.getLong("limit_version"));
            }
        }
    }

    /**
     * Verifies the fence row describes the in-memory replica before a new command is applied.
     * A writer whose replica is stale must rebuild from storage; otherwise it would extend a hash
     * chain that does not match the committed event history.
     */
    private BookRow ensureReplicaConsistent(Connection connection, BookRow row) throws SQLException {
        String expectedHash = row.lastHistoryHash();
        boolean sequenceMatches = row.lastSequence() == lastSequence;
        boolean hashMatches = committedHash != null && expectedHash != null
                && expectedHash.equals(committedHash);
        if (sequenceMatches && hashMatches) {
            return row;
        }
        Recovery recovery = rebuild(connection, row.lastSequence(), expectedHash);
        this.committed = recovery.book();
        this.committedHash = recovery.hash();
        this.lastSequence = recovery.book().lastSequence();
        this.snapshotSequenceUsed = recovery.snapshotSeq() == 0 ? null : recovery.snapshotSeq();
        this.snapshotFallbacks = recovery.fallbacks();
        BookRow refreshed = lockBookRow(connection);
        return refreshed;
    }

    private long acquireOwnership(Connection connection, BookRow row) throws SQLException {
        boolean mustAcquire = row.owner() == null || row.leaseExpired();
        if (!mustAcquire && !row.owner().equals(config.ownerId())) {
            throw new NotLeaderException("write lease for " + config.bookId() + "/" + config.sessionId()
                    + " is held by " + row.owner() + " with a live lease", row.owner(), row.epoch());
        }
        if (!mustAcquire) {
            try (PreparedStatement statement = connection.prepareStatement(
                    "update journal_book set lease_expiry = now() + (? * interval '1 second'), updated_at = now() "
                            + "where book_id = ? and session_id = ? and owner = ? and epoch = ?")) {
                statement.setLong(1, config.leaseSeconds());
                statement.setString(2, config.bookId());
                statement.setString(3, config.sessionId());
                statement.setString(4, config.ownerId());
                statement.setLong(5, row.epoch());
                statement.executeUpdate();
            }
            return row.epoch();
        }
        long epoch = row.owner() == null ? row.epoch() : row.epoch() + 1;
        try (PreparedStatement statement = connection.prepareStatement(
                "update journal_book set owner = ?, epoch = ?, "
                        + "lease_expiry = now() + (? * interval '1 second'), updated_at = now() "
                        + "where book_id = ? and session_id = ? and epoch = ?")) {
            statement.setString(1, config.ownerId());
            statement.setLong(2, epoch);
            statement.setLong(3, config.leaseSeconds());
            statement.setString(4, config.bookId());
            statement.setString(5, config.sessionId());
            statement.setLong(6, row.epoch());
            int updated = statement.executeUpdate();
            if (updated != 1) {
                throw new EngineException("leadership changed while acquiring the write lease");
            }
        }
        return epoch;
    }

    private Map<String, Map<String, Object>> findExistingBatch(
            Connection connection, List<PendingCommand> batch) throws SQLException {
        Map<String, Map<String, Object>> result = new LinkedHashMap<>();
        if (batch.isEmpty()) {
            return result;
        }
        Map<String, List<String>> idsByClient = new LinkedHashMap<>();
        for (PendingCommand pending : batch) {
            idsByClient.computeIfAbsent(pending.command.clientId(), ignored -> new ArrayList<>())
                    .add(pending.command.commandId());
        }
        String sql = "select client_id, command_id, request_digest, receipt, serving_owner, "
                + "serving_epoch from journal_command "
                + "where book_id = ? and session_id = ? and client_id = ? and command_id = any (?)";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            for (Map.Entry<String, List<String>> entry : idsByClient.entrySet()) {
                statement.setString(1, config.bookId());
                statement.setString(2, config.sessionId());
                statement.setString(3, entry.getKey());
                statement.setArray(4, connection.createArrayOf("text",
                        entry.getValue().toArray(new String[0])));
                try (ResultSet rows = statement.executeQuery()) {
                    while (rows.next()) {
                        Map<String, Object> row = new LinkedHashMap<>();
                        row.put("request_digest", rows.getString("request_digest"));
                        row.put("receipt", normalizedStoredReceipt(
                                Json.asObject(Json.parse(rows.getString("receipt")))));
                        row.put("serving_owner", rows.getString("serving_owner"));
                        row.put("serving_epoch", rows.getObject("serving_epoch"));
                        result.put(rows.getString("client_id") + "\u0000"
                                + rows.getString("command_id"), row);
                    }
                }
            }
        }
        return result;
    }

    private Map<String, Object> findCommand(Connection connection, String clientId, String commandId)
            throws SQLException {
        String sql = "select request_digest, receipt::text from journal_command "
                + "where book_id = ? and session_id = ? and client_id = ? and command_id = ?";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            statement.setString(3, clientId);
            statement.setString(4, commandId);
            try (ResultSet result = statement.executeQuery()) {
                if (!result.next()) {
                    return null;
                }
                Map<String, Object> stored = Json.object();
                stored.put("request_digest", result.getString(1));
                stored.put("receipt", Json.parse(result.getString(2)));
                return stored;
            }
        }
    }

    /** Returns the stored command receipt, or null when the command is not known. */
    public Map<String, Object> getCommand(String clientId, String commandId) {
        try (Connection connection = db.connect()) {
            String sql = "select receipt::text, canonical_request::text from journal_command "
                    + "where book_id = ? and session_id = ? and client_id = ? and command_id = ?";
            try (PreparedStatement statement = connection.prepareStatement(sql)) {
                statement.setString(1, config.bookId());
                statement.setString(2, config.sessionId());
                statement.setString(3, clientId);
                statement.setString(4, commandId);
                try (ResultSet result = statement.executeQuery()) {
                    if (result.next()) {
                        Map<String, Object> view = Json.object();
                        view.put("receipt", normalizedStoredReceipt(
                                Json.asObject(Json.parse(result.getString(1)))));
                        view.put("canonical_request", Json.parse(result.getString(2)));
                        return view;
                    }
                }
                String identitySql = "select c.receipt::text, c.canonical_request::text, "
                        + "i.session_id, c.serving_owner, c.serving_epoch "
                        + "from journal_command_identity i join journal_command c "
                        + "on c.book_id = i.book_id and c.session_id = i.session_id "
                        + "and c.command_seq = i.command_seq "
                        + "where i.book_id = ? and i.client_id = ? and i.command_id = ?";
                try (PreparedStatement identity = connection.prepareStatement(identitySql)) {
                    identity.setString(1, config.bookId());
                    identity.setString(2, clientId);
                    identity.setString(3, commandId);
                    try (ResultSet result = identity.executeQuery()) {
                        if (!result.next()) {
                            return null;
                        }
                        Map<String, Object> view = Json.object();
                        view.put("receipt", normalizedStoredReceipt(
                                Json.asObject(Json.parse(result.getString(1)))));
                        view.put("canonical_request", Json.parse(result.getString(2)));
                        view.put("session_id", result.getString(3));
                        view.put("cross_session", true);
                        view.put("delivery", deliveryMetadata(result.getString(4),
                                result.getObject(5)));
                        return view;
                    }
                }
            }
        } catch (SQLException exception) {
            throw new EngineException("get-command failed: " + exception.getMessage(), exception);
        }
    }

    /** Returns the latest committed order view from durable evidence. */
    public Map<String, Object> getOrder(String clientId, String orderId, String role) {
        try (Connection connection = db.connect()) {
            String sql = "select command_seq, event_type, payload::text from journal_event "
                    + "where book_id = ? and session_id = ? and "
                    + "(payload ->> 'order_id' = ? or payload ->> 'maker_order_id' = ?) "
                    + "order by command_seq, event_index";
            List<EventRow> rows = new ArrayList<>();
            try (PreparedStatement statement = connection.prepareStatement(sql)) {
                statement.setString(1, config.bookId());
                statement.setString(2, config.sessionId());
                statement.setString(3, orderId);
                statement.setString(4, orderId);
                try (ResultSet result = statement.executeQuery()) {
                    while (result.next()) {
                        rows.add(new EventRow(result.getLong(1), 0, null, result.getString(2), result.getString(3)));
                    }
                }
            }
            Map<String, Object> accepted = null;
            long sequence = 0;
            long executed = 0;
            long cancelled = 0;
            List<Map<String, Object>> fills = new ArrayList<>();
            for (EventRow row : rows) {
                Map<String, Object> payload = Json.asObject(Json.parse(row.payload()));
                if (EventTypes.ORDER_ACCEPTED.equals(row.eventType())
                        && orderId.equals(Json.stringOrNull(payload.get("order_id")))) {
                    accepted = payload;
                    sequence = row.commandSeq();
                }
            }
            if (accepted == null) {
                Map<String, Object> missing = Json.object();
                missing.put("found", false);
                missing.put("reason", RejectReason.UNKNOWN_ORDER.name());
                return missing;
            }
            String account = Json.asString(accepted.get("account"));
            boolean privileged = "viewer".equals(role) || "operator".equals(role);
            if (!clientId.equals(account) && !privileged) {
                Map<String, Object> denied = Json.object();
                denied.put("found", false);
                denied.put("reason", "PERMISSION_DENIED");
                return denied;
            }
            for (EventRow row : rows) {
                Map<String, Object> payload = Json.asObject(Json.parse(row.payload()));
                if (EventTypes.TRADE_EXECUTED.equals(row.eventType())) {
                    String executionId = Json.asString(payload.get("execution_id"));
                    String takerId = Json.asString(payload.get("order_id"));
                    String makerId = Json.asString(payload.get("maker_order_id"));
                    long lots = Json.asLong(payload.get("quantity_lots"));
                    if (orderId.equals(takerId)) {
                        executed += lots;
                    }
                    if (orderId.equals(makerId)) {
                        executed += lots;
                    }
                    Map<String, Object> fill = Json.object();
                    fill.put("execution_id", executionId);
                    fill.put("role", orderId.equals(takerId) ? "taker" : "maker");
                    long price = Json.asLong(payload.get("price_ticks"));
                    fill.put("price_ticks", price);
                    fill.put("quantity_lots", lots);
                    fill.put("notional_usd_cents", Units.notionalUsdCents(price, lots));
                    fills.add(fill);
                }
                if (EventTypes.ORDER_CANCELLED.equals(row.eventType())
                        && orderId.equals(Json.stringOrNull(payload.get("order_id")))) {
                    cancelled += Json.asLong(payload.get("cancelled_lots"));
                }
            }
            long quantity = Json.asLong(accepted.get("quantity_lots"));
            long remaining = quantity - executed - cancelled;
            OrderStatus status;
            if (remaining == 0) {
                status = executed > 0 ? OrderStatus.FILLED : OrderStatus.CANCELLED;
            } else if (executed > 0) {
                status = OrderStatus.PARTIALLY_FILLED;
            } else {
                status = OrderStatus.OPEN;
            }
            Map<String, Object> view = Json.object();
            view.put("found", true);
            view.put("order_id", orderId);
            view.put("sequence", sequence);
            view.put("account", account);
            view.put("side", Json.asString(accepted.get("side")));
            view.put("price_ticks", Json.asLong(accepted.get("price_ticks")));
            view.put("quantity_lots", quantity);
            view.put("executed_lots", executed);
            view.put("cancelled_lots", cancelled);
            view.put("remaining_lots", remaining);
            view.put("status", status.name());
            view.put("fills", fills);
            return view;
        } catch (SQLException exception) {
            throw new EngineException("get-order failed: " + exception.getMessage(), exception);
        }
    }

    // ---------------------------------------------------------------- leadership

    /** Read-only snapshot of the shared fence and this process's view of it; takes no locks. */
    public Map<String, Object> leadershipSnapshot() {
        long started = System.nanoTime();
        try (Connection connection = db.connect()) {
            BookRow row = readBookRow(connection, false);
            Map<String, Object> status = Json.object();
            status.put("book_id", config.bookId());
            status.put("session_id", config.sessionId());
            status.put("owner", row.owner());
            status.put("epoch", row.epoch());
            status.put("lease_expired", row.leaseExpired());
            status.put("last_sequence", row.lastSequence());
            status.put("last_book_hash", row.lastBookHash());
            status.put("limit_version", row.limitVersion());
            status.put("local_sequence", lastSequence);
            status.put("local_book_hash", committedHash);
            status.put("is_owner", config.ownerId().equals(row.owner()));
            status.put("journal_available", true);
            status.put("observed_in_ms", (System.nanoTime() - started) / 1_000_000L);
            return status;
        } catch (SQLException exception) {
            throw new EngineException("leadership snapshot failed: " + exception.getMessage(), exception);
        }
    }

    /**
     * Renews the lease when this process owns it, acquires a fresh epoch when the lease expired
     * or is unowned, and otherwise reports the current holder as follower.
     */
    public Map<String, Object> maintainLeadership() {
        try (Connection connection = db.connect()) {
            BookRow row = lockBookRow(connection);
            boolean ownedBySelf = config.ownerId().equals(row.owner());
            Map<String, Object> result = Json.object();
            if (ownedBySelf && !row.leaseExpired()) {
                try (PreparedStatement statement = connection.prepareStatement(
                        "update journal_book set lease_expiry = now() + (? * interval '1 second'), "
                                + "updated_at = now() where book_id = ? and session_id = ? and owner = ? and epoch = ?")) {
                    statement.setLong(1, config.leaseSeconds());
                    statement.setString(2, config.bookId());
                    statement.setString(3, config.sessionId());
                    statement.setString(4, config.ownerId());
                    statement.setLong(5, row.epoch());
                    statement.executeUpdate();
                }
                connection.commit();
                result.put("role", "LEADER");
                result.put("epoch", row.epoch());
                result.put("owner", config.ownerId());
                result.put("acquired", false);
                result.put("last_sequence", row.lastSequence());
                return result;
            }
            if (row.owner() == null || row.leaseExpired()) {
                long epoch = row.owner() == null ? row.epoch() : row.epoch() + 1;
                try (PreparedStatement statement = connection.prepareStatement(
                        "update journal_book set owner = ?, epoch = ?, "
                                + "lease_expiry = now() + (? * interval '1 second'), updated_at = now() "
                                + "where book_id = ? and session_id = ? and epoch = ?")) {
                    statement.setString(1, config.ownerId());
                    statement.setLong(2, epoch);
                    statement.setLong(3, config.leaseSeconds());
                    statement.setString(4, config.bookId());
                    statement.setString(5, config.sessionId());
                    statement.setLong(6, row.epoch());
                    int updated = statement.executeUpdate();
                    if (updated != 1) {
                        connection.rollback();
                        throw new EngineException("leadership changed while acquiring the write lease");
                    }
                }
                connection.commit();
                // Catch up through the committed boundary before serving new writes.
                ReconcileResult reconcile = reconcileFromStorage();
                result.put("role", "LEADER");
                result.put("epoch", epoch);
                result.put("owner", config.ownerId());
                result.put("acquired", true);
                result.put("caught_up", reconcile.synced());
                result.put("last_sequence", reconcile.lastSequence());
                return result;
            }
            connection.commit();
            result.put("role", "FOLLOWER");
            result.put("epoch", row.epoch());
            result.put("owner", row.owner());
            result.put("acquired", false);
            result.put("last_sequence", row.lastSequence());
            return result;
        } catch (SQLException exception) {
            throw new EngineException("leadership maintenance failed: " + exception.getMessage(), exception);
        }
    }

    /** Copies committed state from the journal into process memory when it advanced. */
    public synchronized ReconcileResult reconcileFromStorage() {
        try (Connection connection = db.connect()) {
            BookRow row = readBookRow(connection, false);
            long expected = row.lastSequence();
            String expectedHash = row.lastHistoryHash();
            if (expected == lastSequence && committedHash != null
                    && expectedHash != null && expectedHash.equals(committedHash)) {
                return new ReconcileResult(false, lastSequence, lastSequence, committedHash);
            }
            long previous = lastSequence;
            if (expected > lastSequence && expectedHash != null) {
                // Reader catch-up is incremental: replay only the committed suffix that this replica
                // has not observed yet and verify the resulting canonical hash against the fence row.
                try {
                    OrderBook working = committed.copy();
                    String chain = replayRange(connection, working, lastSequence + 1, expected,
                            committedHash);
                    if (chain.equals(expectedHash)) {
                        String hash = chain;
                        this.committed = working;
                        this.committedHash = hash;
                        this.lastSequence = expected;
                        return new ReconcileResult(true, previous, expected, hash);
                    }
                } catch (RuntimeException incrementalFailure) {
                    // fall through to the full rebuild, which produces a precise blocked diagnosis
                }
            }
            Recovery recovery = rebuild(connection, expected, row.lastBookHash());
            this.committed = recovery.book();
            this.committedHash = recovery.hash();
            this.lastSequence = recovery.book().lastSequence();
            this.snapshotSequenceUsed = recovery.snapshotSeq() == 0 ? null : recovery.snapshotSeq();
            this.snapshotFallbacks = recovery.fallbacks();
            return new ReconcileResult(true, previous, lastSequence, committedHash);
        } catch (SQLException exception) {
            throw new EngineException("reconcile failed: " + exception.getMessage(), exception);
        }
    }

    /** Result of catching up the in-memory replica from durable evidence. */
    public record ReconcileResult(boolean synced, long previousSequence, long lastSequence, String bookHash) {
    }

    // ---------------------------------------------------------------- evidence

    /** Writes a versioned immutable snapshot of the committed book at the current sequence. */
    public Map<String, Object> snapshot() {
        try (Connection connection = db.connect()) {
            BookRow row = lockBookRow(connection);
            // A snapshot is a storage write: it must not compete for the engine write lease.
            Recovery recovery = rebuild(connection, row.lastSequence(), row.lastHistoryHash());
            String document = recovery.book().canonicalDocument();
            String checksum = Hashing.sha256Hex(document);
            String hash = checksum;
            try (PreparedStatement statement = connection.prepareStatement(
                    "insert into journal_snapshot (book_id, session_id, snapshot_seq, checksum, canonical_hash, payload) "
                            + "values (?, ?, ?, ?, ?, ?) on conflict (book_id, session_id, snapshot_seq) "
                            + "do update set checksum = excluded.checksum, canonical_hash = excluded.canonical_hash, "
                            + "payload = excluded.payload")) {
                statement.setString(1, config.bookId());
                statement.setString(2, config.sessionId());
                statement.setLong(3, recovery.book().lastSequence());
                statement.setString(4, checksum);
                statement.setString(5, hash);
                statement.setString(6, document);
                statement.executeUpdate();
            }
            connection.commit();
            Map<String, Object> report = Json.object();
            report.put("snapshot_seq", recovery.book().lastSequence());
            report.put("checksum", checksum);
            report.put("canonical_hash", hash);
            report.put("history_hash", recovery.hash());
            report.put("order_count", recovery.book().orders().size());
            return report;
        } catch (SQLException exception) {
            throw new EngineException("snapshot failed: " + exception.getMessage(), exception);
        }
    }

    /** Replays the journal from durable storage and reports whether state is reproducible. */
    public Map<String, Object> verifyReplay() {
        Map<String, Object> report = Json.object();
        long started = System.nanoTime();
        try (Connection connection = db.connect()) {
            BookRow row = readBookRow(connection, false);
            Recovery recovery = rebuild(connection, row.lastSequence(),
                    row.lastHistoryHash());
            long elapsed = (System.nanoTime() - started) / 1_000_000L;
            boolean matchesRuntime = recovery.hash().equals(committedHash);
            String canonical = recovery.book().bookHash();
            report.put("status", matchesRuntime ? "OK" : "BLOCKED");
            report.put("last_sequence", recovery.book().lastSequence());
            report.put("book_hash", canonical);
            report.put("runtime_hash", committed == null ? null : committed.bookHash());
            report.put("history_hash", recovery.hash());
            report.put("runtime_history_hash", committedHash);
            report.put("snapshot_seq", recovery.snapshotSeq());
            report.put("snapshot_fallbacks", recovery.fallbacks());
            report.put("snapshot_count", snapshotCount(connection));
            report.put("elapsed_ms", elapsed);
            report.put("first_failing_sequence", null);
            report.put("detail", matchesRuntime
                    ? "replay reproduced the committed history chain and canonical book state"
                    : "replay history chain differs from the runtime state");
        } catch (ReplayBlockedException blocked) {
            report.put("status", "BLOCKED");
            report.put("first_failing_sequence", blocked.firstFailingSequence());
            report.put("detail", blocked.getMessage());
            report.put("elapsed_ms", (System.nanoTime() - started) / 1_000_000L);
        } catch (SQLException exception) {
            throw new EngineException("replay verification failed: " + exception.getMessage(), exception);
        }
        return report;
    }

    private long snapshotCount(Connection connection) throws SQLException {
        try (PreparedStatement statement = connection.prepareStatement(
                "select count(*) from journal_snapshot where book_id = ? and session_id = ?")) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            try (ResultSet result = statement.executeQuery()) {
                result.next();
                return result.getLong(1);
            }
        }
    }

    /** Exports the run directory defined by docs/contracts/journal-export-v1.md. */
    public Map<String, Object> export(Path directory) {
        long started = System.nanoTime();
        try {
            Files.createDirectories(directory);
            try (Connection connection = db.connect()) {
                BookRow row = readBookRow(connection, false);
                Recovery recovery = rebuild(connection, row.lastSequence(), row.lastHistoryHash());
                String document = recovery.book().canonicalDocument();
                String hash = recovery.book().bookHash();
                String historyHash = recovery.hash();
                List<String> receipts = readJsonLines(connection,
                        "select receipt::text from journal_command where book_id = ? and session_id = ? "
                                + "order by command_seq");
                List<String> commands = readCanonicalCommands(connection);
                List<String> events = readEventLines(connection);
                List<String> snapshots = readSnapshotLines(connection);
                write(directory.resolve("receipts.jsonl"), String.join("\n", receipts) + (receipts.isEmpty() ? "" : "\n"));
                write(directory.resolve("commands.jsonl"), String.join("\n", commands) + (commands.isEmpty() ? "" : "\n"));
                write(directory.resolve("events.jsonl"), String.join("\n", events) + (events.isEmpty() ? "" : "\n"));
                write(directory.resolve("snapshots.jsonl"), String.join("\n", snapshots) + (snapshots.isEmpty() ? "" : "\n"));
                write(directory.resolve("state.json"), document + "\n");
                write(directory.resolve("book_hash.txt"), hash);
                Map<String, Object> position = Json.object();
                position.put("book_id", config.bookId());
                position.put("session_id", config.sessionId());
                position.put("owner", row.owner());
                position.put("epoch", row.epoch());
                position.put("lease_expired", row.leaseExpired());
                position.put("last_sequence", row.lastSequence());
                // The verifier contract requires the canonical hash in the book position; the
                // fenced chain hash stays available separately (ADR 0011).
                position.put("last_book_hash", hash);
                position.put("history_hash", historyHash);
                position.put("fence_history_hash", row.lastHistoryHash());
                position.put("limit_version", row.limitVersion());
                write(directory.resolve("book_position.json"), Json.write(position) + "\n");
                long elapsed = (System.nanoTime() - started) / 1_000_000L;
                Map<String, Object> manifest = Json.object();
                manifest.put("export_schema_version", 1);
                manifest.put("book_id", config.bookId());
                manifest.put("session_id", config.sessionId());
                manifest.put("engine_version", Version.VERSION);
                manifest.put("git_sha", System.getenv().getOrDefault("GIT_SHA", "unknown"));
                manifest.put("fixture_id", System.getenv().getOrDefault("FIXTURE_ID", "unknown"));
                manifest.put("last_sequence", recovery.book().lastSequence());
                manifest.put("book_hash", hash);
                manifest.put("history_hash", historyHash);
                manifest.put("command_count", (long) commands.size());
                manifest.put("event_count", (long) events.size());
                manifest.put("receipt_count", (long) receipts.size());
                manifest.put("snapshot_count", (long) snapshots.size());
                manifest.put("first_command_seq", commands.isEmpty() ? 0L : firstCommandSequence(connection));
                manifest.put("last_command_seq", commands.isEmpty() ? 0L : lastCommandSequence(connection));
                manifest.put("snapshot_seq_used", recovery.snapshotSeq());
                manifest.put("snapshot_fallbacks", recovery.fallbacks());
                manifest.put("recovery_ms", recoveryMillis);
                manifest.put("export_ms", elapsed);
                write(directory.resolve("manifest.json"), Json.write(manifest) + "\n");
                Map<String, Object> timings = Json.object();
                timings.put("engine_open_recovery_ms", recoveryMillis);
                timings.put("export_ms", elapsed);
                write(directory.resolve("timings.json"), Json.write(timings) + "\n");
                return manifest;
            }
        } catch (SQLException | IOException exception) {
            throw new EngineException("export failed: " + exception.getMessage(), exception);
        }
    }

    private long firstCommandSequence(Connection connection) throws SQLException {
        return commandSequenceBound(connection, true);
    }

    private long lastCommandSequence(Connection connection) throws SQLException {
        return commandSequenceBound(connection, false);
    }

    private long commandSequenceBound(Connection connection, boolean first) throws SQLException {
        String sql = "select " + (first ? "min" : "max") + "(command_seq) from journal_command "
                + "where book_id = ? and session_id = ?";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            try (ResultSet result = statement.executeQuery()) {
                result.next();
                return result.getLong(1);
            }
        }
    }

    private List<String> readJsonLines(Connection connection, String sql) throws SQLException {
        List<String> lines = new ArrayList<>();
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            try (ResultSet result = statement.executeQuery()) {
                while (result.next()) {
                    lines.add(result.getString(1));
                }
            }
        }
        return lines;
    }

    private List<String> readCanonicalCommands(Connection connection) throws SQLException {
        List<String> lines = new ArrayList<>();
        String sql = "select command_seq, operation, client_id, command_id, request_digest, canonical_request::text "
                + "from journal_command where book_id = ? and session_id = ? order by command_seq";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            try (ResultSet result = statement.executeQuery()) {
                while (result.next()) {
                    Map<String, Object> line = Json.object();
                    line.put("command_seq", result.getLong(1));
                    line.put("operation", result.getString(2));
                    line.put("client_id", result.getString(3));
                    line.put("command_id", result.getString(4));
                    line.put("request_digest", result.getString(5));
                    line.put("canonical_request", Json.parse(result.getString(6)));
                    lines.add(Json.write(line));
                }
            }
        }
        return lines;
    }

    private List<String> readEventLines(Connection connection) throws SQLException {
        List<String> lines = new ArrayList<>();
        String sql = "select command_seq, event_index, event_id, event_type, payload::text "
                + "from journal_event where book_id = ? and session_id = ? order by command_seq, event_index";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            try (ResultSet result = statement.executeQuery()) {
                while (result.next()) {
                    Map<String, Object> line = Json.object();
                    line.put("schema_version", 1);
                    line.put("book_id", config.bookId());
                    line.put("session_id", config.sessionId());
                    line.put("command_seq", result.getLong(1));
                    line.put("event_index", result.getInt(2));
                    line.put("event_id", result.getString(3));
                    line.put("event_type", result.getString(4));
                    line.put("payload", Json.parse(result.getString(5)));
                    lines.add(Json.write(line));
                }
            }
        }
        return lines;
    }

    private List<String> readSnapshotLines(Connection connection) throws SQLException {
        List<String> lines = new ArrayList<>();
        String sql = "select snapshot_seq, checksum, canonical_hash, payload from journal_snapshot "
                + "where book_id = ? and session_id = ? order by snapshot_seq";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            try (ResultSet result = statement.executeQuery()) {
                while (result.next()) {
                    Map<String, Object> line = Json.object();
                    line.put("snapshot_seq", result.getLong(1));
                    line.put("checksum", result.getString(2));
                    line.put("canonical_hash", result.getString(3));
                    Map<String, Object> document = Json.asObject(Json.parse(result.getString(4)));
                    line.put("order_count", (long) Json.asList(document.get("orders")).size());
                    lines.add(Json.write(line));
                }
            }
        }
        return lines;
    }

    private static void write(Path file, String content) throws IOException {
        Files.writeString(file, content, StandardCharsets.UTF_8);
    }

    // ---------------------------------------------------------------- console view

    /** Read model for the operator console: committed state, receipts, executions and turnover. */
    public Map<String, Object> viewState(String buyerId) {
        try (Connection connection = db.connect()) {
            BookRow row = readBookRow(connection, false);
            Recovery recovery = rebuild(connection, row.lastSequence(), row.lastBookHash());
            OrderBook book = recovery.book();
            List<Map<String, Object>> receipts = queryJsonMaps(connection,
                    "select receipt::text from journal_command where book_id = ? and session_id = ? "
                            + "order by command_seq");
            List<Map<String, Object>> executions = queryJsonMaps(connection,
                    "select payload::text from journal_event where book_id = ? and session_id = ? "
                            + "and event_type = 'TradeExecuted' order by command_seq, event_index");
            List<Fill> uniqueFills = new ArrayList<>();
            Set<String> seen = new LinkedHashSet<>();
            for (Map<String, Object> execution : executions) {
                String executionId = Json.asString(execution.get("execution_id"));
                if (!seen.add(executionId)) {
                    continue;
                }
                uniqueFills.add(new Fill(executionId,
                        Json.asString(execution.get("order_id")),
                        Json.asString(execution.get("maker_order_id")),
                        Json.asString(execution.get("buyer")),
                        Json.asString(execution.get("seller")),
                        Json.asLong(execution.get("price_ticks")),
                        Json.asLong(execution.get("quantity_lots")),
                        Json.asInt(execution.get("fill_ordinal")),
                        Json.asLong(Json.asObject(execution).getOrDefault("command_sequence", 0L))));
            }
            Map<String, Object> state = Json.object();
            state.put("book_id", config.bookId());
            state.put("session_id", config.sessionId());
            state.put("last_sequence", book.lastSequence());
            state.put("book_hash", recovery.hash());
            state.put("epoch", row.epoch());
            state.put("owner", row.owner());
            state.put("recovery_ms", recoveryMillis);
            state.put("snapshot_seq_used", recovery.snapshotSeq());
            state.put("snapshot_fallbacks", recovery.fallbacks());
            List<Map<String, Object>> orders = new ArrayList<>();
            for (Order order : book.orders()) {
                orders.add(order.toCanonicalMap());
            }
            state.put("orders", orders);
            state.put("best_bid_ticks", book.bids().isEmpty() ? null : book.bids().firstKey());
            state.put("best_ask_ticks", book.asks().isEmpty() ? null : book.asks().firstKey());
            state.put("receipts", receipts);
            state.put("raw_delivery_count", executions.size());
            state.put("unique_execution_count", uniqueFills.size());
            List<Map<String, Object>> fillViews = new ArrayList<>();
            for (Fill fill : uniqueFills) {
                Map<String, Object> view = Json.object();
                view.put("execution_id", fill.executionId());
                view.put("order_id", fill.takerOrderId());
                view.put("maker_order_id", fill.makerOrderId());
                view.put("buyer", fill.buyerId());
                view.put("seller", fill.sellerId());
                view.put("price_ticks", fill.priceTicks());
                view.put("quantity_lots", fill.quantityLots());
                view.put("notional_usd_cents", fill.notionalUsdCents());
                fillViews.add(view);
            }
            state.put("fills", fillViews);
            Map<String, Object> limit = queryLimit(connection, buyerId);
            state.put("limit", limit);
            if (limit != null) {
                long limitCents = Json.asLong(limit.get("limit_usd_cents"));
                long limitVersion = Json.asLong(limit.get("limit_version"));
                TurnoverCalculator.Result turnover = TurnoverCalculator.compute(
                        uniqueFills, buyerId, config.sessionId(), limitCents, limitVersion, 0L);
                Map<String, Object> projection = Json.object();
                projection.put("buyer_id", buyerId);
                projection.put("turnover_usd_cents", turnover.turnoverUsdCents());
                projection.put("utilization_bps", turnover.utilizationBps());
                List<Map<String, Object>> alerts = new ArrayList<>();
                for (TurnoverCalculator.Alert alert : turnover.alerts()) {
                    alerts.add(alert.toJsonMap());
                }
                projection.put("alerts", alerts);
                state.put("turnover", projection);
            }
            return state;
        } catch (SQLException exception) {
            throw new EngineException("console view failed: " + exception.getMessage(), exception);
        }
    }

    private List<Map<String, Object>> queryJsonMaps(Connection connection, String sql) throws SQLException {
        List<Map<String, Object>> values = new ArrayList<>();
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            try (ResultSet result = statement.executeQuery()) {
                while (result.next()) {
                    values.add(Json.asObject(Json.parse(result.getString(1))));
                }
            }
        }
        return values;
    }

    private Map<String, Object> queryLimit(Connection connection, String buyerId) throws SQLException {
        try (PreparedStatement statement = connection.prepareStatement(
                "select limit_usd_cents, limit_version from reference_limit "
                        + "where buyer_id = ? and session_id = ?")) {
            statement.setString(1, buyerId);
            statement.setString(2, config.sessionId());
            try (ResultSet result = statement.executeQuery()) {
                if (!result.next()) {
                    return null;
                }
                Map<String, Object> limit = Json.object();
                limit.put("buyer_id", buyerId);
                limit.put("limit_usd_cents", result.getLong(1));
                limit.put("limit_version", result.getLong(2));
                return limit;
            }
        }
    }

    // ---------------------------------------------------------------- operations

    /** Seeds synthetic principals and the buyer limit from a fixture definition. */
    public Map<String, Object> seed(Path fixturePath) {
        try {
            Map<String, Object> fixture = Json.asObject(Json.parse(Files.readString(fixturePath)));
            Map<String, Object> reference = Json.asObject(fixture.get("reference_data"));
            String buyerId = Json.asString(reference.get("buyer_id"));
            long limitCents = Json.asLong(reference.get("buyer_limit_usd_cents"));
            Set<String> clients = new LinkedHashSet<>();
            clients.add(buyerId);
            for (Object item : Json.asList(fixture.get("commands"))) {
                clients.add(Json.asString(Json.asObject(item).get("client_id")));
            }
            try (Connection connection = db.connect()) {
                for (String client : clients) {
                    try (PreparedStatement statement = connection.prepareStatement(
                            "insert into reference_principal (client_id, role) values (?, 'trader') "
                                    + "on conflict (client_id) do update set role = excluded.role")) {
                        statement.setString(1, client);
                        statement.executeUpdate();
                    }
                }
                for (String role : List.of("viewer", "operator")) {
                    try (PreparedStatement statement = connection.prepareStatement(
                            "insert into reference_principal (client_id, role) values (?, ?) "
                                    + "on conflict (client_id) do update set role = excluded.role")) {
                        statement.setString(1, role + "-local");
                        statement.setString(2, role);
                        statement.executeUpdate();
                    }
                }
                try (PreparedStatement statement = connection.prepareStatement(
                        "insert into reference_limit (buyer_id, session_id, limit_usd_cents, limit_version) "
                                + "values (?, ?, ?, 1) on conflict (buyer_id, session_id) do update "
                                + "set limit_usd_cents = excluded.limit_usd_cents, "
                                + "limit_version = excluded.limit_version")) {
                    statement.setString(1, buyerId);
                    statement.setString(2, config.sessionId());
                    statement.setLong(3, limitCents);
                    statement.executeUpdate();
                }
                try (PreparedStatement statement = connection.prepareStatement(
                        "update journal_book set limit_version = 1 where book_id = ? and session_id = ?")) {
                    statement.setString(1, config.bookId());
                    statement.setString(2, config.sessionId());
                    statement.executeUpdate();
                }
                connection.commit();
            }
            Map<String, Object> report = Json.object();
            report.put("buyer_id", buyerId);
            report.put("limit_usd_cents", limitCents);
            report.put("principal_count", clients.size() + 2);
            return report;
        } catch (SQLException | IOException exception) {
            throw new EngineException("seed failed: " + exception.getMessage(), exception);
        }
    }

    /** Explicit reset of an identified demo namespace only. */
    public Map<String, Object> reset() {
        try (Connection connection = db.connect()) {
            int deleted = 0;
            for (String table : List.of("journal_outbox", "journal_event", "journal_command",
                    "journal_command_identity", "journal_snapshot", "reference_limit",
                    "journal_book")) {
                String sql = "delete from " + table + " where book_id = ? and session_id = ?";
                if ("reference_limit".equals(table)) {
                    sql = "delete from reference_limit where session_id = ? and ? <> ''";
                }
                try (PreparedStatement statement = connection.prepareStatement(sql)) {
                    if ("reference_limit".equals(table)) {
                        statement.setString(1, config.sessionId());
                        statement.setString(2, config.bookId());
                    } else {
                        statement.setString(1, config.bookId());
                        statement.setString(2, config.sessionId());
                    }
                    deleted += statement.executeUpdate();
                }
            }
            try (PreparedStatement statement = connection.prepareStatement(
                    "delete from journal_command_identity_collision "
                            + "where book_id = ? and sessions @> cast(? as jsonb)")) {
                statement.setString(1, config.bookId());
                statement.setString(2, "[\"" + config.sessionId().replace("\"", "\\\"")
                        + "\"]");
                deleted += statement.executeUpdate();
            }
            connection.commit();
            ensureBookRow();
            recover();
            Map<String, Object> report = Json.object();
            report.put("book_id", config.bookId());
            report.put("session_id", config.sessionId());
            report.put("deleted_rows", deleted);
            return report;
        } catch (SQLException exception) {
            throw new EngineException("reset failed: " + exception.getMessage(), exception);
        }
    }

    /** Export of the committed state summary for console startup diagnostics. */
    public Map<String, Object> recoverySummary() {
        Map<String, Object> summary = Json.object();
        summary.put("book_id", config.bookId());
        summary.put("session_id", config.sessionId());
        summary.put("last_sequence", lastSequence);
        summary.put("book_hash", committed == null ? null : committed.bookHash());
        summary.put("history_hash", committedHash);
        summary.put("recovery_ms", recoveryMillis);
        summary.put("snapshot_seq_used", snapshotSequenceUsed);
        summary.put("snapshot_fallbacks", snapshotFallbacks);
        summary.put("committed_orders", committed == null ? 0 : committed.orders().size());
        return summary;
    }

    // ---------------------------------------------------------------- internal types

    private record BookRow(String owner, long epoch, boolean leaseExpired, long lastSequence,
                           String lastBookHash, String lastHistoryHash, long limitVersion) {
    }

    private record SnapshotRow(long snapshotSeq, String checksum, String canonicalHash, String payload) {
    }

    private record EventRow(long commandSeq, int eventIndex, String eventId, String eventType, String payload) {
    }

    private record Recovery(OrderBook book, String hash, long snapshotSeq, long fallbacks) {
    }

    private record EventSpec(String eventType, Map<String, Object> payload) {
    }

    private record AppliedCommand(Map<String, Object> receipt, List<EventSpec> events) {
    }

    private static void rollbackQuietly(Connection connection) {
        try {
            connection.rollback();
        } catch (SQLException ignored) {
            // The connection is being discarded.
        }
    }
}
