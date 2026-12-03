package com.resilientcore.relay;

import com.resilientcore.analytics.AnalyticsException;
import com.resilientcore.analytics.AvroRecords;
import com.resilientcore.analytics.AvroTopics;
import com.resilientcore.analytics.FaultPoint;
import com.resilientcore.analytics.SchemaRegistryClient;
import com.resilientcore.contracts.avro.v1.ReferenceLimitsV1;
import com.resilientcore.contracts.avro.v1.RunMarkersV1;
import com.resilientcore.domain.EventTypes;
import com.resilientcore.domain.Json;
import com.resilientcore.domain.TimingHistogram;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import org.apache.avro.specific.SpecificRecord;
import org.apache.kafka.clients.admin.AdminClient;
import org.apache.kafka.clients.admin.AdminClientConfig;
import org.apache.kafka.clients.admin.NewTopic;
import org.apache.kafka.clients.producer.KafkaProducer;
import org.apache.kafka.clients.producer.ProducerConfig;
import org.apache.kafka.clients.producer.ProducerRecord;
import org.apache.kafka.clients.producer.RecordMetadata;
import org.apache.kafka.common.serialization.ByteArraySerializer;
import org.apache.kafka.common.serialization.StringSerializer;

import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Single active outbox relay for one book.
 *
 * <p>Reads committed outbox rows in order, publishes each as a versioned Avro record, then records
 * its cursor only after the broker acknowledgement. A crash between the acknowledgement and the
 * cursor write can repeat publication; the analytical deduplication absorbs that repeat.</p>
 */
public final class RelayMain {
    private RelayMain() {
    }

    public static void main(String[] args) {
        String mode = args.length == 0 ? "run" : args[0];
        String[] remaining = args.length <= 1 ? new String[0]
                : java.util.Arrays.copyOfRange(args, 1, args.length);
        RelayConfig config = RelayConfig.fromEnvironment(remaining);
        Map<String, String> options = parseOptions(remaining);
        int exit;
        try {
            exit = switch (mode) {
                case "run" -> run(config);
                case "seed-limits" -> seedLimits(config);
                case "emit-marker" -> emitMarker(config, options);
                case "status" -> status(config);
                case "drain" -> drain(config, options);
                case "republish-execution" -> republishExecution(config, options, false);
                case "inject-conflict" -> republishExecution(config, options, true);
                default -> {
                    System.out.println(usage());
                    yield 1;
                }
            };
        } catch (AnalyticsException failure) {
            Map<String, Object> error = Json.object();
            error.put("event", "relay_error");
            error.put("error", failure.getMessage());
            System.err.println(Json.write(error));
            exit = 2;
        }
        System.exit(exit);
    }

    // ---------------------------------------------------------------- modes

    private static int run(RelayConfig config) {
        SchemaRegistryClient registry = new SchemaRegistryClient(config.schemaRegistryUrl());
        registry.awaitReady(120, 500);
        RelaySerializer serializer = new RelaySerializer(registry, config);
        ensureTopics(config);
        FaultPoint barrier = FaultPoint.fromEnvironment();
        OutboxStore store = new OutboxStore(config);
        try (Connection lockConnection = store.connect()) {
            store.ensureSchema(lockConnection);
            if (!store.tryAcquireRelayLock(lockConnection, "relay/" + config.bookId() + "/" + config.sessionId())) {
                throw new AnalyticsException("another relay already owns " + config.bookId()
                        + "/" + config.sessionId());
            }
            KafkaProducer<String, byte[]> producer = producer(config);
            AtomicLong published = new AtomicLong();
            TimingHistogram gatewayKafka = new TimingHistogram();
            AtomicLong gatewayKafkaSamples = new AtomicLong();
            long sampleEvery = Math.max(0, Long.parseLong(
                    System.getenv().getOrDefault("RELAY_KAFKA_LATENCY_EVERY", "16")));
            long cursor = store.readCursor(lockConnection);
            startStatusServer(config, store, published, cursor, lockConnection,
                    gatewayKafka, gatewayKafkaSamples, sampleEvery);
            Map<String, Object> started = Json.object();
            started.put("event", "relay_started");
            started.put("owner", config.relayOwner());
            started.put("book_id", config.bookId());
            started.put("session_id", config.sessionId());
            started.put("cursor", cursor);
            started.put("fault_barrier", barrierArmed());
            print(started);
            while (true) {
                List<OutboxStore.OutboxRow> batch = store.readBatch(lockConnection, cursor, config.batchSize());
                if (batch.isEmpty()) {
                    if (!sleep(config.pollMillis())) {
                        return 0;
                    }
                    continue;
                }
                java.util.Map<Long, Long> ingressByCommand =
                        ingressEpochByCommand(lockConnection, batch, sampleEvery);
                for (OutboxStore.OutboxRow row : batch) {
                    RelaySerializer.Publish publish = serializer.build(row);
                    barrier.hit(FaultPoint.BEFORE_PUBLISH, row.commandSeq(), row.eventType());
                    RecordMetadata metadata = send(producer, serializer.schemaId(publish.topic()), publish);
                    if (sampleEvery > 0 && EventTypes.TRADE_EXECUTED.equals(row.eventType())
                            && row.commandSeq() % sampleEvery == 0) {
                        Long ingress = ingressByCommand.get(row.commandSeq());
                        if (ingress != null) {
                            gatewayKafka.recordMicros(Math.max(0,
                                    System.currentTimeMillis() - ingress));
                            gatewayKafkaSamples.incrementAndGet();
                        }
                    }
                    barrier.hit(FaultPoint.AFTER_ACK_BEFORE_CURSOR, row.commandSeq(), row.eventType());
                    store.markPublished(lockConnection, row.outboxId(), publish.topic(),
                            metadata.partition(), metadata.offset());
                    cursor = row.outboxId();
                    published.incrementAndGet();
                }
            }
        } catch (java.sql.SQLException exception) {
            throw new AnalyticsException("relay lost its journal connection: " + exception.getMessage(), exception);
        }
    }

    private static int seedLimits(RelayConfig config) {
        SchemaRegistryClient registry = new SchemaRegistryClient(config.schemaRegistryUrl());
        registry.awaitReady(60, 500);
        RelaySerializer serializer = new RelaySerializer(registry, config);
        KafkaProducer<String, byte[]> producer = producer(config);
        OutboxStore store = new OutboxStore(config);
        int published = 0;
        try (Connection connection = store.connect()) {
            store.ensureSchema(connection);
            for (OutboxStore.LimitRow limit : store.readLimits(connection)) {
                ReferenceLimitsV1 record = ReferenceLimitsV1.newBuilder()
                        .setSchemaVersion(1)
                        .setBookId(config.bookId())
                        .setSessionId(config.sessionId())
                        .setBuyerId(limit.buyerId())
                        .setLimitUsdCents(limit.limitUsdCents())
                        .setLimitVersion(limit.limitVersion())
                        .build();
                // The limit monitor keys aggregates by session|buyer; keep the reference key identical.
                String key = config.sessionId() + "|" + limit.buyerId();
                RecordMetadata metadata = send(producer, serializer.schemaId(AvroTopics.REFERENCE_LIMITS),
                        new RelaySerializer.Publish(AvroTopics.REFERENCE_LIMITS, key, record));
                published++;
                printPosition("limits", key, metadata);
            }
        } catch (java.sql.SQLException exception) {
            throw new AnalyticsException("cannot seed limits: " + exception.getMessage(), exception);
        }
        Map<String, Object> report = Json.object();
        report.put("event", "limits_seeded");
        report.put("published", published);
        report.put("session_id", config.sessionId());
        print(report);
        return 0;
    }

    private static int emitMarker(RelayConfig config, Map<String, String> options) {
        SchemaRegistryClient registry = new SchemaRegistryClient(config.schemaRegistryUrl());
        registry.awaitReady(60, 500);
        RelaySerializer serializer = new RelaySerializer(registry, config);
        KafkaProducer<String, byte[]> producer = producer(config);
        RunMarkersV1 marker = RunMarkersV1.newBuilder()
                .setSchemaVersion(1)
                .setRunId(required(options, "run-id"))
                .setBookId(config.bookId())
                .setSessionId(config.sessionId())
                .setStage(required(options, "stage"))
                .setMarkerKind(options.getOrDefault("kind", "end-of-run"))
                .setCommandSequence(Long.parseLong(options.getOrDefault("command-seq", "0")))
                .setUniqueExecutions(Long.parseLong(options.getOrDefault("unique", "0")))
                .setDuplicateDeliveries(Long.parseLong(options.getOrDefault("duplicates", "0")))
                .setIntegrityConflicts(Long.parseLong(options.getOrDefault("conflicts", "0")))
                .setEmittedAtEpochMs(System.currentTimeMillis())
                .build();
        RecordMetadata metadata = send(producer, serializer.schemaId(AvroTopics.RUN_MARKERS),
                new RelaySerializer.Publish(AvroTopics.RUN_MARKERS,
                        marker.getRunId() + "|" + marker.getStage(), marker));
        Map<String, Object> report = Json.object();
        report.put("event", "marker_published");
        report.put("topic", metadata.topic());
        report.put("partition", metadata.partition());
        report.put("offset", metadata.offset());
        report.put("run_id", marker.getRunId());
        report.put("stage", marker.getStage());
        print(report);
        return 0;
    }

    private static int status(RelayConfig config) {
        OutboxStore store = new OutboxStore(config);
        try (Connection connection = store.connect()) {
            store.ensureSchema(connection);
            long cursor = store.readCursor(connection);
            Map<String, Object> status = store.backlog(connection, cursor);
            status.put("book_id", config.bookId());
            status.put("session_id", config.sessionId());
            status.put("relay_owner", config.relayOwner());
            status.put("positions", store.positions(connection));
            print(status);
            return 0;
        } catch (java.sql.SQLException exception) {
            throw new AnalyticsException("status failed: " + exception.getMessage(), exception);
        }
    }

    private static int drain(RelayConfig config, Map<String, String> options) {
        long timeoutMillis = Long.parseLong(options.getOrDefault("timeout-ms", "60000"));
        OutboxStore store = new OutboxStore(config);
        long deadline = System.nanoTime() + timeoutMillis * 1_000_000L;
        try (Connection connection = store.connect()) {
            store.ensureSchema(connection);
            while (System.nanoTime() < deadline) {
                long cursor = store.readCursor(connection);
                Map<String, Object> status = store.backlog(connection, cursor);
                if (Json.asLong(status.get("backlog_rows")) == 0) {
                    status.put("event", "relay_drained");
                    status.put("positions", store.positions(connection));
                    print(status);
                    return 0;
                }
                try {
                    Thread.sleep(50);
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                    break;
                }
            }
        } catch (java.sql.SQLException exception) {
            throw new AnalyticsException("drain failed: " + exception.getMessage(), exception);
        }
        Map<String, Object> failure = Json.object();
        failure.put("event", "relay_drain_timeout");
        failure.put("timeout_ms", timeoutMillis);
        print(failure);
        return 1;
    }

    /**
     * Replays an already committed execution as a new raw delivery at a new Kafka offset, or
     * injects a conflicting payload under the same execution ID for the F08 quarantine gate.
     */
    private static int republishExecution(RelayConfig config, Map<String, String> options,
                                          boolean conflicting) {
        String executionId = required(options, "execution-id");
        SchemaRegistryClient registry = new SchemaRegistryClient(config.schemaRegistryUrl());
        registry.awaitReady(60, 500);
        RelaySerializer serializer = new RelaySerializer(registry, config);
        KafkaProducer<String, byte[]> producer = producer(config);
        OutboxStore store = new OutboxStore(config);
        int published = 0;
        try (Connection connection = store.connect()) {
            List<OutboxStore.OutboxRow> rows = store.readExecutionEvents(connection, executionId);
            if (rows.isEmpty()) {
                throw new AnalyticsException("execution not found in the journal: " + executionId);
            }
            for (OutboxStore.OutboxRow row : rows) {
                Map<String, Object> payload = Json.asObject(Json.parse(row.payloadJson()));
                if (conflicting) {
                    long delta = Long.parseLong(options.getOrDefault("quantity-delta", "1"));
                    long quantity = Json.asLong(payload.get("quantity_lots")) + delta;
                    long price = Json.asLong(payload.get("price_ticks"));
                    payload.put("quantity_lots", quantity);
                    payload.put("notional_usd_cents", price * quantity);
                    payload.put("detail", "conflicting economic terms injected for the F08 gate");
                }
                OutboxStore.OutboxRow candidate = new OutboxStore.OutboxRow(row.outboxId(),
                        row.commandSeq(), row.eventIndex(), row.eventId(), row.eventType(),
                        row.topic(), Json.write(payload), row.committedAtEpochMs());
                RelaySerializer.Publish publish = serializer.build(candidate);
                RecordMetadata metadata = send(producer, serializer.schemaId(publish.topic()), publish);
                published++;
                Map<String, Object> event = Json.object();
                event.put("event", conflicting ? "conflict_injected" : "execution_republished");
                event.put("execution_id", executionId);
                event.put("topic", metadata.topic());
                event.put("partition", metadata.partition());
                event.put("offset", metadata.offset());
                print(event);
            }
        } catch (java.sql.SQLException exception) {
            throw new AnalyticsException("cannot replay the execution: " + exception.getMessage(), exception);
        }
        Map<String, Object> report = Json.object();
        report.put("event", conflicting ? "conflict_injected_summary" : "republish_summary");
        report.put("published", published);
        report.put("execution_id", executionId);
        print(report);
        return 0;
    }

    // ---------------------------------------------------------------- infrastructure

    private static void ensureTopics(RelayConfig config) {
        Properties properties = new Properties();
        properties.put(AdminClientConfig.BOOTSTRAP_SERVERS_CONFIG, config.kafkaBootstrap());
        properties.put(AdminClientConfig.REQUEST_TIMEOUT_MS_CONFIG, "10000");
        try (AdminClient admin = AdminClient.create(properties)) {
            java.util.Set<String> existing = admin.listTopics().names().get(30, TimeUnit.SECONDS);
            List<NewTopic> topics = new ArrayList<>();
            for (String topic : AvroTopics.catalogue().keySet()) {
                if (existing.contains(topic)) {
                    continue;
                }
                NewTopic newTopic = new NewTopic(topic, config.partitions(), (short) 1);
                Map<String, String> topicConfigs = new LinkedHashMap<>();
                if (AvroTopics.REFERENCE_LIMITS.equals(topic)) {
                    topicConfigs.put("cleanup.policy", "compact");
                }
                newTopic.configs(topicConfigs);
                topics.add(newTopic);
            }
            if (!topics.isEmpty()) {
                admin.createTopics(topics).all().get(30, TimeUnit.SECONDS);
                Map<String, Object> event = Json.object();
                event.put("event", "topics_created");
                List<String> names = new ArrayList<>();
                topics.forEach(topic -> names.add(topic.name()));
                event.put("topics", names);
                print(event);
            }
        } catch (Exception exception) {
            throw new AnalyticsException("cannot ensure Kafka topics: " + exception.getMessage(), exception);
        }
    }

    private static KafkaProducer<String, byte[]> producer(RelayConfig config) {
        Properties properties = new Properties();
        properties.put(ProducerConfig.BOOTSTRAP_SERVERS_CONFIG, config.kafkaBootstrap());
        properties.put(ProducerConfig.KEY_SERIALIZER_CLASS_CONFIG, StringSerializer.class.getName());
        properties.put(ProducerConfig.VALUE_SERIALIZER_CLASS_CONFIG, ByteArraySerializer.class.getName());
        properties.put(ProducerConfig.ACKS_CONFIG, "all");
        properties.put(ProducerConfig.ENABLE_IDEMPOTENCE_CONFIG, "true");
        properties.put(ProducerConfig.MAX_IN_FLIGHT_REQUESTS_PER_CONNECTION, "5");
        properties.put(ProducerConfig.RETRIES_CONFIG, "10");
        properties.put(ProducerConfig.DELIVERY_TIMEOUT_MS_CONFIG, "30000");
        properties.put(ProducerConfig.LINGER_MS_CONFIG, "0");
        return new KafkaProducer<>(properties);
    }

    private static RecordMetadata send(KafkaProducer<String, byte[]> producer, int schemaId,
                                       RelaySerializer.Publish publish) {
        byte[] value = AvroRecords.serialize(publish.record(), schemaId);
        try {
            return producer.send(new ProducerRecord<>(publish.topic(), publish.key(), value))
                    .get(30, TimeUnit.SECONDS);
        } catch (Exception exception) {
            throw new AnalyticsException("publish failed for " + publish.topic() + ": " + exception.getMessage(), exception);
        }
    }

    /** Reads the gateway ingress timestamp for sampled execution commands of one batch. */
    private static java.util.Map<Long, Long> ingressEpochByCommand(Connection connection,
                                                                   List<OutboxStore.OutboxRow> batch,
                                                                   long sampleEvery) {
        java.util.Map<Long, Long> result = new LinkedHashMap<>();
        if (sampleEvery <= 0) {
            return result;
        }
        List<Long> sequences = new ArrayList<>();
        for (OutboxStore.OutboxRow row : batch) {
            if (EventTypes.TRADE_EXECUTED.equals(row.eventType())
                    && row.commandSeq() % sampleEvery == 0) {
                sequences.add(row.commandSeq());
            }
        }
        if (sequences.isEmpty()) {
            return result;
        }
        String sql = "select command_seq, ingress_epoch_ms from journal_command "
                + "where book_id = ? and session_id = ? and command_seq = any (?) "
                + "and ingress_epoch_ms is not null";
        try (java.sql.PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, "EURUSD");
            statement.setString(2, "fx1");
            statement.setArray(3, connection.createArrayOf("bigint",
                    sequences.toArray(new Long[0])));
            try (java.sql.ResultSet rows = statement.executeQuery()) {
                while (rows.next()) {
                    result.put(rows.getLong(1), rows.getLong(2));
                }
            }
        } catch (java.sql.SQLException ignored) {
            // Latency evidence is optional; never let it interrupt the relay.
        }
        return result;
    }

    private static void startStatusServer(RelayConfig config, OutboxStore store, AtomicLong published,
                                          long initialCursor, Connection lockConnection,
                                          TimingHistogram gatewayKafka,
                                          AtomicLong gatewayKafkaSamples, long sampleEvery) {
        try {
            HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", config.statusPort()), 8);
            server.createContext("/status", exchange -> {
                Map<String, Object> status = new LinkedHashMap<>();
                try {
                    long cursor = store.readCursor(lockConnection);
                    status = store.backlog(lockConnection, cursor);
                    status.put("event", "relay_status");
                    status.put("state", "RUNNING");
                } catch (RuntimeException failure) {
                    status.put("event", "relay_status");
                    status.put("state", "DEGRADED");
                    status.put("error", failure.getMessage());
                }
                status.put("book_id", config.bookId());
                status.put("session_id", config.sessionId());
                status.put("relay_owner", config.relayOwner());
                status.put("published_this_process", published.get());
                java.util.Map<String, Object> kafka = gatewayKafka.toJson();
                kafka.put("sample_every", sampleEvery);
                kafka.put("sampled", gatewayKafkaSamples.get());
                kafka.put("clock_source", "System.currentTimeMillis");
                status.put("gateway_kafka", kafka);
                respond(exchange, 200, Json.write(status));
            });
            server.createContext("/health", exchange -> respond(exchange, 200, "{\"status\":\"ok\"}"));
            server.setExecutor(java.util.concurrent.Executors.newFixedThreadPool(4));
            server.start();
        } catch (IOException exception) {
            throw new AnalyticsException("cannot start relay status server: " + exception.getMessage(), exception);
        }
    }

    private static void respond(HttpExchange exchange, int status, String body) throws IOException {
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().add("Content-Type", "application/json");
        exchange.sendResponseHeaders(status, bytes.length);
        try (OutputStream output = exchange.getResponseBody()) {
            output.write(bytes);
        }
    }

    private static void printPosition(String kind, String key, RecordMetadata metadata) {
        Map<String, Object> event = Json.object();
        event.put("event", kind + "_published");
        event.put("key", key);
        event.put("topic", metadata.topic());
        event.put("partition", metadata.partition());
        event.put("offset", metadata.offset());
        print(event);
    }

    private static void print(Map<String, Object> value) {
        System.out.println(Json.write(value));
        System.out.flush();
    }

    private static String required(Map<String, String> options, String name) {
        String value = options.get(name);
        if (value == null || value.isBlank()) {
            throw new AnalyticsException("missing required option --" + name);
        }
        return value;
    }

    private static boolean sleep(long millis) {
        try {
            Thread.sleep(millis);
            return true;
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            return false;
        }
    }

    private static String barrierArmed() {
        String armed = System.getenv("FAULT_BARRIER");
        return armed == null ? "none" : armed;
    }

    private static Map<String, String> parseOptions(String[] args) {
        Map<String, String> options = new LinkedHashMap<>();
        for (int index = 0; index < args.length; index++) {
            String token = args[index];
            if (!token.startsWith("--")) {
                continue;
            }
            String name = token.substring(2);
            options.put(name, index + 1 < args.length && !args[index + 1].startsWith("--")
                    ? args[++index] : "true");
        }
        return options;
    }

    private static String usage() {
        return """
                Resilient Core Trading outbox relay

                Modes:
                  run                          single active relay loop with a status server
                  seed-limits                  publish reference limits to the compacted topic
                  emit-marker --run-id --stage [--kind --command-seq --unique --duplicates --conflicts]
                  status                       print backlog, cursor and source positions
                  drain [--timeout-ms]         wait until the outbox backlog is published
                  republish-execution --execution-id ID
                                               replay a committed fill as a new raw delivery
                  inject-conflict --execution-id ID [--quantity-delta N]
                                               publish conflicting economic terms under the same ID

                Environment: KAFKA_BOOTSTRAP_SERVERS, SCHEMA_REGISTRY_URL, JOURNAL_URL/JOURNAL_USER/
                JOURNAL_PASSWORD, BOOK_ID, SESSION_ID, RELAY_STATUS_PORT, KAFKA_PARTITIONS,
                RELAY_OWNER. Fault barriers: FAULT_BARRIER=before_publish|after_ack_before_cursor
                with FAULT_BARRIER_SEQUENCE and FAULT_MARKER_DIR.
                """;
    }
}
