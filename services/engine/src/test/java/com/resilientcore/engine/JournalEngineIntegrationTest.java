package com.resilientcore.engine;

import com.resilientcore.domain.Json;
import com.resilientcore.domain.PlaceLimitCommand;
import com.resilientcore.domain.Side;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.Statement;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * Durable journal integration tests. These run only when {@code JOURNAL_TEST_URL} points at a
 * PostgreSQL instance with the journal schema available (CI and the local core profile).
 */
class JournalEngineIntegrationTest {
    private static final String BOOK = "EURUSD";
    private static final String USER =
            System.getenv().getOrDefault("JOURNAL_USER", "resilient");
    private static final String PASSWORD =
            System.getenv().getOrDefault("JOURNAL_PASSWORD", "resilient-local");

    private static String baseUrl;
    private static String schema;
    private static String testUrl;

    /**
     * Isolates this test class in its own PostgreSQL schema.
     *
     * <p>CI points the suite at a fresh database; the production migration runs before any fixture
     * cleanup, otherwise the cleanup would query tables that do not exist yet. A per-class schema also
     * keeps shared identity rows away from other test classes and concurrent runs.</p>
     */
    @BeforeAll
    static void createIsolatedSchema() throws Exception {
        baseUrl = System.getenv("JOURNAL_TEST_URL");
        Assumptions.assumeTrue(baseUrl != null && !baseUrl.isBlank(),
                "JOURNAL_TEST_URL is not configured");
        schema = "journal_it_" + UUID.randomUUID().toString().replace("-", "").substring(0, 12);
        try (Connection connection = DriverManager.getConnection(baseUrl, USER, PASSWORD);
             Statement statement = connection.createStatement()) {
            statement.execute("create schema " + schema);
        }
        testUrl = withCurrentSchema(baseUrl, schema);
        JournalEngine.migrateSchema(config("it-bootstrap"));
    }

    @AfterAll
    static void dropIsolatedSchema() {
        dropSchema(baseUrl, schema);
    }

    private static String withCurrentSchema(String url, String currentSchema) {
        if (currentSchema == null || currentSchema.isBlank()) {
            return url;
        }
        return url + (url.contains("?") ? "&" : "?") + "currentSchema=" + currentSchema;
    }

    private static void dropSchema(String base, String name) {
        if (base == null || base.isBlank() || name == null || name.isBlank()) {
            return;
        }
        try (Connection connection = DriverManager.getConnection(base, USER, PASSWORD);
             Statement statement = connection.createStatement()) {
            statement.execute("drop schema if exists " + name + " cascade");
        } catch (Exception ignored) {
            // The test database may already be gone in a disposable CI environment.
        }
    }

    private static EngineConfig config(String session) {
        Assumptions.assumeTrue(testUrl != null, "JOURNAL_TEST_URL is not configured");
        return new EngineConfig(testUrl, USER, PASSWORD, BOOK, session, "it-engine", 30);
    }

    private static String freshSession(String prefix) {
        return prefix + "-" + UUID.randomUUID().toString().substring(0, 8);
    }

    private static Map<String, Object> fixture(String name) throws Exception {
        Path fixturesDir = Path.of(System.getProperty("fixtures.dir", "fixtures"));
        return Json.asObject(Json.parse(Files.readString(fixturesDir.resolve(name))));
    }

    @org.junit.jupiter.api.BeforeEach
    void clearRetainedCommandIdentity() throws Exception {
        if (testUrl == null) {
            return;
        }
        try (Connection connection = DriverManager.getConnection(testUrl, USER, PASSWORD);
             Statement statement = connection.createStatement()) {
            statement.execute("delete from journal_command_identity");
            statement.execute("delete from journal_command_identity_collision");
        }
    }

    private static PlaceLimitCommand place(EngineConfig config, long sequence, String client,
                                           Side side, long priceTicks, long lots) {
        return place(config, sequence, client, side, priceTicks, lots, "cmd-" + sequence);
    }

    private static PlaceLimitCommand place(EngineConfig config, long sequence, String client,
                                           Side side, long priceTicks, long lots,
                                           String commandId) {
        return new PlaceLimitCommand(config.bookId(), config.sessionId(), client,
                commandId, side, priceTicks, lots);
    }

    private static void execute(Connection connection, String statement) {
        try (Statement handle = connection.createStatement()) {
            handle.execute(statement);
        } catch (Exception exception) {
            throw new IllegalStateException(exception);
        }
    }

    @Test
    void retainedSessionIdentityConflictsAcrossSessionsAndAllowsAnotherClient() throws Exception {
        String client = "cross-" + UUID.randomUUID();
        String commandId = "cmd-cross-session";
        String sessionA = "fx-cross-a-" + UUID.randomUUID();
        String sessionB = "fx-cross-b-" + UUID.randomUUID();
        long executions;
        try (JournalEngine first = JournalEngine.open(config(sessionA))) {
            first.reset();
            Map<String, Object> accepted = first.submit(place(config(sessionA), 1, client,
                    Side.SELL, 11_000L, 300L, commandId));
            assertEquals("ACCEPTED", accepted.get("outcome"));
            executions = Json.asLong(accepted.get("executed_lots"));
        }
        try (JournalEngine second = JournalEngine.open(config(sessionB))) {
            second.reset();
            // Reusing the retained key in a new session is an explicit conflict; no state moves.
            Map<String, Object> conflict = second.submit(place(config(sessionB), 1, client,
                    Side.SELL, 11_000L, 300L, commandId));
            assertEquals("CONFLICT", conflict.get("outcome"));
            assertEquals("IDEMPOTENCY_CONFLICT", conflict.get("reason"));
            assertEquals(sessionA, conflict.get("existing_session_id"));
            assertEquals(0L, second.recoverySummary().get("last_sequence"));
            // A different client may reuse the same textual key.
            Map<String, Object> other = second.submit(place(config(sessionB), 1, client + "-2",
                    Side.SELL, 11_000L, 300L, commandId));
            assertEquals("ACCEPTED", other.get("outcome"));
            Map<String, Object> view = second.identityDiagnostics();
            assertEquals(0L, view.get("legacy_collision_keys"));
        }
    }

    @Test
    void retainedIdentityDuplicateAfterRestartPreservesBusinessFields() throws Exception {
        String client = "restart-" + UUID.randomUUID();
        String commandId = "cmd-restart";
        String session = "fx-restart-" + UUID.randomUUID();
        Map<String, Object> original;
        Map<String, Object> originalDelivery;
        try (JournalEngine first = JournalEngine.open(config(session))) {
            first.reset();
            original = first.submit(place(config(session), 1, client, Side.SELL, 11_000L, 300L,
                    commandId));
            assertEquals("ACCEPTED", original.get("outcome"));
            originalDelivery = Json.asObject(original.get("delivery"));
            assertEquals(1L, Json.asLong(originalDelivery.get("version")));
            assertEquals(false, originalDelivery.get("retry"));
        }
        try (JournalEngine reopened = JournalEngine.open(config(session))) {
            Map<String, Object> duplicate = reopened.submit(place(config(session), 1, client,
                    Side.SELL, 11_000L, 300L, commandId));
            assertEquals("DUPLICATE", duplicate.get("outcome"));
            for (String field : List.of("order_id", "executed_lots", "remaining_lots",
                    "cancelled_lots", "execution_ids", "reason")) {
                assertEquals(original.get(field), duplicate.get(field), field);
            }
            assertEquals("ACCEPTED", duplicate.get("business_outcome"));
            Map<String, Object> duplicateDelivery = Json.asObject(duplicate.get("delivery"));
            assertEquals(true, duplicateDelivery.get("retry"));
            assertEquals(true, duplicateDelivery.get("duplicate_delivery"));
            assertEquals(originalDelivery.get("served_by"), duplicateDelivery.get("served_by"));
            assertEquals(originalDelivery.get("epoch"), duplicateDelivery.get("epoch"));
            assertNotNull(duplicateDelivery.get("response_served_by"));
            assertNotNull(duplicateDelivery.get("response_epoch"));
            assertEquals(original.get("served_by"), duplicate.get("served_by"));
            assertEquals(1L, reopened.identityDiagnostics().get("session_commands"));
            Map<String, Object> stored = reopened.getCommand(client, commandId);
            assertNotNull(stored);
            assertEquals(original.get("order_id"),
                    Json.asObject(stored.get("receipt")).get("order_id"));
            assertEquals("ACCEPTED", Json.asObject(stored.get("receipt")).get("business_outcome"));
        }
    }

    @Test
    void rejectedReceiptPreservesBusinessDecisionAndReasonOnRetry() throws Exception {
        String client = "reject-" + UUID.randomUUID();
        String commandId = "cmd-reject";
        String session = "fx-reject-" + UUID.randomUUID();
        try (JournalEngine engine = JournalEngine.open(config(session))) {
            engine.reset();
            Map<String, Object> first = engine.submit(place(config(session), 1, client,
                    Side.SELL, 0L, 100L, commandId));
            assertEquals("REJECTED", first.get("outcome"));
            assertEquals("REJECTED", first.get("business_outcome"));
            assertEquals("INVALID_PRICE_TICKS", first.get("reason"));
            Map<String, Object> retry = engine.submit(place(config(session), 1, client,
                    Side.SELL, 0L, 100L, commandId));
            assertEquals("DUPLICATE", retry.get("outcome"));
            assertEquals("REJECTED", retry.get("business_outcome"));
            assertEquals(first.get("reason"), retry.get("reason"));
            assertEquals(first.get("command_seq"), retry.get("command_seq"));
            assertEquals(0L, retry.get("executed_lots"));
            Map<String, Object> delivery = Json.asObject(retry.get("delivery"));
            assertEquals(true, delivery.get("retry"));
            Map<String, Object> stored = engine.getCommand(client, commandId);
            assertEquals("REJECTED",
                    Json.asObject(stored.get("receipt")).get("business_outcome"));
        }
    }

    @Test
    void ambiguousLegacyReceiptSurfacesUnknownBusinessOutcome() throws Exception {
        String client = "legacy-" + UUID.randomUUID();
        String commandId = "cmd-legacy";
        String session = "fx-legacy-" + UUID.randomUUID();
        try (JournalEngine engine = JournalEngine.open(config(session))) {
            engine.reset();
            Map<String, Object> accepted = engine.submit(place(config(session), 1, client,
                    Side.SELL, 11_000L, 300L, commandId));
            assertEquals("ACCEPTED", accepted.get("business_outcome"));
            try (Connection connection = DriverManager.getConnection(testUrl, USER, PASSWORD);
                 Statement statement = connection.createStatement()) {
                statement.executeUpdate("update journal_command set receipt = "
                        + "(receipt - 'business_outcome') || '{\"outcome\":\"DUPLICATE\"}'::jsonb "
                        + "where client_id = '" + client + "' and command_id = '" + commandId + "'");
            }
            Map<String, Object> view = engine.getCommand(client, commandId);
            Map<String, Object> receipt = Json.asObject(view.get("receipt"));
            assertEquals("UNKNOWN", receipt.get("business_outcome"));
            assertEquals("LEGACY_RECEIPT_WITHOUT_BUSINESS_DECISION",
                    receipt.get("business_outcome_unknown_reason"));
            Map<String, Object> retry = engine.submit(place(config(session), 1, client,
                    Side.SELL, 11_000L, 300L, commandId));
            assertEquals("DUPLICATE", retry.get("outcome"));
            assertEquals("UNKNOWN", retry.get("business_outcome"));
            assertEquals("LEGACY_RECEIPT_WITHOUT_BUSINESS_DECISION",
                    retry.get("business_outcome_unknown_reason"));
        }
    }

    @Test
    void concurrentIdenticalCommandsConvergeToOneEffectInOneBatch() throws Exception {
        String client = "race-" + UUID.randomUUID();
        String commandId = "cmd-race";
        String session = "fx-race-" + UUID.randomUUID();
        try (JournalEngine engine = JournalEngine.open(config(session))) {
            engine.reset();
            java.util.concurrent.ExecutorService pool =
                    java.util.concurrent.Executors.newFixedThreadPool(2);
            try {
                java.util.concurrent.Future<Map<String, Object>> first = pool.submit(
                        () -> engine.submit(place(config(session), 1, client, Side.SELL,
                                11_000L, 300L, commandId)));
                java.util.concurrent.Future<Map<String, Object>> second = pool.submit(
                        () -> engine.submit(place(config(session), 1, client, Side.SELL,
                                11_000L, 300L, commandId)));
                Map<String, Object> firstResult = first.get();
                Map<String, Object> secondResult = second.get();
                List<Object> outcomes = List.of(firstResult.get("outcome"),
                        secondResult.get("outcome"));
                assertTrue(outcomes.contains("ACCEPTED"), outcomes.toString());
                assertEquals(1, outcomes.stream().filter(value -> "ACCEPTED".equals(value)).count());
                assertEquals(firstResult.get("order_id"), secondResult.get("order_id"));
                for (Map<String, Object> result : List.of(firstResult, secondResult)) {
                    assertEquals("ACCEPTED", result.get("business_outcome"));
                    Map<String, Object> delivery = Json.asObject(result.get("delivery"));
                    assertNotNull(delivery);
                    assertTrue(delivery.containsKey("duplicate_delivery"));
                }
                assertEquals(1L, engine.identityDiagnostics().get("session_commands"));
                assertEquals(1L, engine.identityDiagnostics().get("session_identity_keys"));
            } finally {
                pool.shutdownNow();
            }
        }
    }

    @Test
    void recoveryAcceptsASnapshotAtTheLastCommittedSequence() throws Exception {
        EngineConfig config = config("fx-recovery");
        JournalEngine.migrateSchema(config);
        try (JournalEngine engine = JournalEngine.open(config)) {
            engine.reset();
            engine.submit(place(config, 1, "S1", Side.SELL, 11_000L, 300L));
            Map<String, Object> snapshot = engine.snapshot();
            assertEquals(1L, snapshot.get("snapshot_seq"));
        }
        // Reopening replays only the committed suffix; the snapshot sequence itself is already part
        // of the book state and must not be advanced again during history verification.
        try (JournalEngine reopened = JournalEngine.open(config)) {
            Map<String, Object> summary = reopened.recoverySummary();
            assertEquals(1L, summary.get("snapshot_seq_used"));
            assertEquals("OK", reopened.verifyReplay().get("status"));
        }
    }

    @Test
    void twoFillFixtureCommitsReplaysAndIsIdempotent() throws Exception {
        Map<String, Object> golden = fixture("two_fill.json");
        Map<String, Object> expected = Json.asObject(golden.get("expected"));
        EngineConfig config = config("fx1");
        JournalEngine.migrateSchema(config);
        try (JournalEngine engine = JournalEngine.open(config)) {
            engine.reset();
            long sequence = 1;
            engine.submit(place(config, sequence++, "S1", Side.SELL, 11_000L, 300L));
            engine.submit(place(config, sequence++, "S2", Side.SELL, 11_000L, 700L));
            Map<String, Object> buy = engine.submit(place(config, sequence, "B", Side.BUY, 11_000L, 600L));
            assertEquals("ACCEPTED", buy.get("outcome"));
            assertEquals(Json.asString(expected.get("order_id")), buy.get("order_id"));
            assertEquals(List.of("fx1/3/1", "fx1/3/2"), buy.get("execution_ids"));

            Path exportDir = Files.createTempDirectory("journal-export");
            Map<String, Object> manifest = engine.export(exportDir);
            assertEquals(3L, manifest.get("command_count"));
            assertEquals(expected.get("book_hash"), manifest.get("book_hash"));
            assertEquals(Json.asString(expected.get("book_hash")),
                    Files.readString(exportDir.resolve("book_hash.txt")).trim());

            // Replay from the journal reproduces the committed state.
            Map<String, Object> replay = engine.verifyReplay();
            assertEquals("OK", replay.get("status"));
            assertEquals(expected.get("book_hash"), replay.get("book_hash"));

            // A snapshot plus the committed suffix reproduces the same hash.
            Map<String, Object> snapshot = engine.snapshot();
            assertEquals(3L, snapshot.get("snapshot_seq"));
            Map<String, Object> replayWithSnapshot = engine.verifyReplay();
            assertEquals("OK", replayWithSnapshot.get("status"));
            assertEquals(3L, replayWithSnapshot.get("snapshot_seq"));
            assertEquals(expected.get("book_hash"), replayWithSnapshot.get("book_hash"));

            // Same command and payload returns the stored receipt with the original executions.
            Map<String, Object> duplicate = engine.submit(place(config, 3, "B", Side.BUY, 11_000L, 600L));
            assertEquals("DUPLICATE", duplicate.get("outcome"));
            assertEquals(buy.get("execution_ids"), duplicate.get("execution_ids"));
            assertEquals(buy.get("order_id"), duplicate.get("order_id"));

            // Same key with a changed payload is a conflict and changes nothing.
            Map<String, Object> conflict = engine.submit(place(config, 3, "B", Side.BUY, 11_000L, 100L));
            assertEquals("CONFLICT", conflict.get("outcome"));
            assertEquals("IDEMPOTENCY_CONFLICT", conflict.get("reason"));
            assertEquals(expected.get("book_hash"), engine.recoverySummary().get("book_hash"));

            // Status lookup reads committed storage.
            Map<String, Object> commandView = engine.getCommand("B", "cmd-3");
            assertNotNull(commandView);
            Map<String, Object> receipt = Json.asObject(commandView.get("receipt"));
            assertEquals(List.of("fx1/3/1", "fx1/3/2"), receipt.get("execution_ids"));
            Map<String, Object> orderView = engine.getOrder("B", "fx1/3", "trader");
            assertEquals(true, orderView.get("found"));
            assertEquals("FILLED", orderView.get("status"));
            assertEquals(2, Json.asList(orderView.get("fills")).size());
            Map<String, Object> hidden = engine.getOrder("OTHER", "fx1/3", "trader");
            assertEquals("PERMISSION_DENIED", hidden.get("reason"));
        }
    }

    @Test
    void eventGapBlocksReadinessAndNamesTheSequence() throws Exception {
        EngineConfig config = config(freshSession("it-gap"));
        JournalEngine.migrateSchema(config);
        try (JournalEngine engine = JournalEngine.open(config)) {
            engine.reset();
            engine.submit(place(config, 1, "S1", Side.SELL, 11_000L, 300L));
            engine.submit(place(config, 2, "B", Side.BUY, 11_000L, 100L));
        }
        try (Connection connection = DriverManager.getConnection(testUrl, USER, PASSWORD)) {
            try (PreparedStatement statement = connection.prepareStatement(
                    "delete from journal_event where book_id = ? and session_id = ? "
                            + "and command_seq = 2 and event_index = 1")) {
                statement.setString(1, BOOK);
                statement.setString(2, config.sessionId());
                statement.executeUpdate();
            }
        }
        ReplayBlockedException blocked = assertThrows(ReplayBlockedException.class,
                () -> JournalEngine.open(config));
        assertEquals(2L, blocked.firstFailingSequence());
    }

    @Test
    void freshSchemaBootstrapsThroughMigrationAndSurvivesASecondRun() throws Exception {
        String fresh = "journal_it_fresh_" + UUID.randomUUID().toString().replace("-", "");
        try (Connection connection = DriverManager.getConnection(baseUrl, USER, PASSWORD);
             Statement statement = connection.createStatement()) {
            statement.execute("create schema " + fresh);
        }
        EngineConfig bootConfig = new EngineConfig(withCurrentSchema(baseUrl, fresh), USER, PASSWORD,
                BOOK, freshSession("it-fresh"), "it-engine", 30);
        try {
            // First boot: the production migration path creates the schema before any fixture is used.
            JournalEngine.migrateSchema(bootConfig);
            try (JournalEngine engine = JournalEngine.open(bootConfig)) {
                engine.reset();
                Map<String, Object> accepted = engine.submit(place(bootConfig, 1, "S1", Side.SELL,
                        11_000L, 300L));
                assertEquals("ACCEPTED", accepted.get("outcome"));
            }
            // Second run against the same schema: migration is idempotent and recovery stays exact.
            JournalEngine.migrateSchema(bootConfig);
            try (JournalEngine engine = JournalEngine.open(bootConfig)) {
                Map<String, Object> replay = engine.verifyReplay();
                assertEquals("OK", replay.get("status"));
                assertTrue((long) engine.recoverySummary().get("last_sequence") >= 1L);
            }
        } finally {
            dropSchema(baseUrl, fresh);
        }
    }

    @Test
    void damagedNewestSnapshotFallsBackToValidPredecessor() throws Exception {
        EngineConfig config = config(freshSession("it-fallback"));
        JournalEngine.migrateSchema(config);
        String hashBefore;
        try (JournalEngine engine = JournalEngine.open(config)) {
            engine.reset();
            engine.submit(place(config, 1, "S1", Side.SELL, 11_000L, 300L));
            engine.snapshot();
            engine.submit(place(config, 2, "B", Side.BUY, 11_000L, 100L));
            engine.snapshot();
            hashBefore = String.valueOf(engine.recoverySummary().get("book_hash"));
        }
        try (Connection connection = DriverManager.getConnection(testUrl, USER, PASSWORD)) {
            execute(connection, "update journal_snapshot set checksum = 'damaged' where book_id = '"
                    + BOOK + "' and session_id = '" + config.sessionId() + "' and snapshot_seq = 2");
        }
        try (JournalEngine reopened = JournalEngine.open(config)) {
            Map<String, Object> summary = reopened.recoverySummary();
            assertEquals(hashBefore, summary.get("book_hash"));
            assertEquals(1L, summary.get("snapshot_seq_used"));
            assertTrue((long) summary.get("snapshot_fallbacks") >= 1);
            Map<String, Object> replay = reopened.verifyReplay();
            assertEquals("OK", replay.get("status"));
            assertEquals(hashBefore, replay.get("book_hash"));
        }
    }

    @Test
    void cancelKeepsPreviousFillsAndTerminalCancelIsRejected() throws Exception {
        EngineConfig config = config(freshSession("it-cancel"));
        JournalEngine.migrateSchema(config);
        try (JournalEngine engine = JournalEngine.open(config)) {
            engine.reset();
            Map<String, Object> accepted = engine.submit(place(config, 1, "S1", Side.SELL, 11_000L, 500L));
            assertEquals("ACCEPTED", accepted.get("outcome"));
            Map<String, Object> cancelling = engine.submit(new com.resilientcore.domain.CancelOrderCommand(
                    config.bookId(), config.sessionId(), "S1", "cancel-1", config.sessionId() + "/1"));
            assertEquals("ACCEPTED", cancelling.get("outcome"));
            assertEquals(500L, cancelling.get("cancelled_lots"));
            Map<String, Object> again = engine.submit(new com.resilientcore.domain.CancelOrderCommand(
                    config.bookId(), config.sessionId(), "S1", "cancel-2", config.sessionId() + "/1"));
            assertEquals("REJECTED", again.get("outcome"));
            assertEquals("ORDER_NOT_OPEN", again.get("reason"));
            Map<String, Object> notOwner = engine.submit(new com.resilientcore.domain.CancelOrderCommand(
                    config.bookId(), config.sessionId(), "OTHER", "cancel-3", config.sessionId() + "/1"));
            assertEquals("NOT_ORDER_OWNER", notOwner.get("reason"));
        }
    }
}
