package com.resilientcore.sentinel;

import com.resilientcore.analytics.AnalyticsException;
import com.resilientcore.analytics.AvroRecords;
import com.resilientcore.analytics.AvroTopics;
import com.resilientcore.analytics.SchemaRegistryClient;
import com.resilientcore.contracts.avro.v1.ExecutionsCanonicalV1;
import com.resilientcore.contracts.avro.v1.ReferenceLimitsV1;
import com.resilientcore.contracts.avro.v1.SentinelAlertsV1;
import com.resilientcore.domain.Json;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import org.apache.kafka.clients.consumer.ConsumerConfig;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.apache.kafka.clients.consumer.ConsumerRecords;
import org.apache.kafka.clients.consumer.KafkaConsumer;
import org.apache.kafka.clients.producer.KafkaProducer;
import org.apache.kafka.clients.producer.ProducerConfig;
import org.apache.kafka.clients.producer.ProducerRecord;
import org.apache.kafka.common.serialization.ByteArrayDeserializer;
import org.apache.kafka.common.serialization.ByteArraySerializer;
import org.apache.kafka.common.serialization.StringDeserializer;
import org.apache.kafka.common.serialization.StringSerializer;

import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * ML Sentinel entry point.
 *
 * <p>{@code run} consumes canonical executions and reference limits, scores utilization velocity
 * with the online model plus the rule baseline, and publishes review signals to
 * {@code sentinel.alerts.v1}. {@code eval} runs the offline labelled-corpus evaluation used for the
 * ML01/ML02 release gate. The service is optional: core execution and post-trade notifications
 * continue when it is offline.</p>
 */
public final class SentinelMain {
    private static final AtomicBoolean RUNNING = new AtomicBoolean(true);

    private SentinelMain() {
    }

    public static void main(String[] args) {
        try {
            String mode = args.length == 0 ? "run" : args[0];
            switch (mode) {
                case "run" -> run();
                case "eval" -> System.exit(eval(args));
                case "version" -> System.out.println(Json.write(Map.of(
                        "model_version", Features.MODEL_VERSION,
                        "feature_version", Features.FEATURE_VERSION,
                        "engine_version", com.resilientcore.domain.Version.VERSION)));
                default -> {
                    System.err.println("usage: run | eval --corpus DIR --out DIR | version");
                    System.exit(1);
                }
            }
        } catch (Exception failure) {
            Map<String, Object> error = Json.object();
            error.put("event", "sentinel_error");
            error.put("error", failure.getMessage());
            System.err.println(Json.write(error));
            System.exit(2);
        }
    }

    // ---------------------------------------------------------------- streaming mode

    private static void run() throws Exception {
        SentinelConfig config = SentinelConfig.fromEnvironment();
        SentinelStats.MODEL_ENABLED.set(config.modelEnabled());
        SchemaRegistryClient registry = new SchemaRegistryClient(config.schemaRegistryUrl());
        registry.awaitReady(60, 500);
        SentinelEngine engine = SentinelEngine.create(config);
        Features.Thresholds thresholds = thresholdsFromEnvironment();
        engine.setThresholds(thresholds);
        SentinelStats.STATE.set(1);
        startStatusServer(config, engine);
        Map<String, Object> started = Json.object();
        started.put("event", "sentinel_started");
        started.put("model_version", Features.MODEL_VERSION);
        started.put("feature_version", Features.FEATURE_VERSION);
        started.put("model_enabled", config.modelEnabled());
        started.put("book_id", config.bookId());
        started.put("session_id", config.sessionId());
        started.put("status_port", config.statusPort());
        started.put("thresholds", thresholds.toMap());
        System.out.println(Json.write(started));
        System.out.flush();

        int schemaId = registry.register(AvroTopics.SENTINEL_ALERTS,
                AvroRecords.schemaJson(SentinelAlertsV1.class));
        registry.configureBackwardCompatibility(AvroTopics.SENTINEL_ALERTS);
        KafkaProducer<String, byte[]> producer = producer(config);
        try (KafkaConsumer<String, byte[]> consumer = consumer(config)) {
            consumer.subscribe(List.of(AvroTopics.EXECUTIONS_CANONICAL, AvroTopics.REFERENCE_LIMITS));
            while (RUNNING.get()) {
                ConsumerRecords<String, byte[]> records = consumer.poll(Duration.ofMillis(400));
                for (ConsumerRecord<String, byte[]> record : records) {
                    if (AvroTopics.EXECUTIONS_CANONICAL.equals(record.topic())) {
                        ExecutionsCanonicalV1 execution = AvroRecords.deserialize(
                                record.value(), ExecutionsCanonicalV1.class, registry);
                        Fill fill = new Fill(record.timestamp(), execution.getSessionId().toString(),
                                execution.getBuyerId().toString(), execution.getSellerId().toString(),
                                execution.getExecutionId().toString(), execution.getOrderId().toString(),
                                execution.getPriceTicks(), execution.getQuantityLots(),
                                execution.getNotionalUsdCents(), 0L);
                        SentinelEngine.ObservationResult result = engine.process(fill, true, true);
                        for (SentinelEngine.AlertDecision alert : result.alerts()) {
                            publish(producer, schemaId, execution, alert);
                            SentinelStats.ALERTS_PUBLISHED.incrementAndGet();
                        }
                    } else if (AvroTopics.REFERENCE_LIMITS.equals(record.topic())) {
                        ReferenceLimitsV1 limit = AvroRecords.deserialize(
                                record.value(), ReferenceLimitsV1.class, registry);
                        engine.setLimit(limit.getSessionId() + "|" + limit.getBuyerId(),
                                limit.getLimitUsdCents());
                    }
                }
                consumer.commitSync();
            }
        }
        producer.close();
    }

    private static void publish(KafkaProducer<String, byte[]> producer, int schemaId,
                                ExecutionsCanonicalV1 execution,
                                SentinelEngine.AlertDecision alert) {
        List<CharSequence> supporting = new ArrayList<>();
        for (String executionId : alert.supportingExecutionIds()) {
            supporting.add(executionId);
        }
        FeatureSnapshot features = alert.features();
        SentinelAlertsV1 record = SentinelAlertsV1.newBuilder()
                .setSchemaVersion(1)
                .setAlertId(alert.alertId())
                .setAlertKind("REVIEW_SIGNAL")
                .setSignal(alert.signal())
                .setModelVersion(Features.MODEL_VERSION)
                .setFeatureVersion(Features.FEATURE_VERSION)
                .setSessionId(execution.getSessionId())
                .setBuyerId(execution.getBuyerId())
                .setEventTsMs(alert.eventTsMs())
                .setWindowStartMs(alert.windowStartMs())
                .setWindowEndMs(alert.windowEndMs())
                .setScore(alert.score())
                .setThreshold(alert.threshold())
                .setTurnoverRateCentsPerSec(features.turnoverRateCentsPerSec())
                .setTurnoverRateRatio(features.turnoverRateRatio())
                .setDistinctOrders(features.distinctOrders())
                .setUtilizationBps(features.utilizationBps())
                .setUtilizationChangeBps(features.utilizationChangeBps())
                .setSplitOrderScore(features.splitOrderScore())
                .setSiblingGrouped(features.splitOrderScore() < 0.6)
                .setDataQualityOk(true)
                .setSupportingExecutionIds(supporting)
                .build();
        String key = execution.getSessionId() + "|" + execution.getBuyerId();
        try {
            producer.send(new ProducerRecord<>(AvroTopics.SENTINEL_ALERTS, key.toString(),
                    AvroRecords.serialize(record, schemaId))).get();
        } catch (Exception failure) {
            throw new AnalyticsException("cannot publish a sentinel alert: " + failure.getMessage(), failure);
        }
    }

    private static Features.Thresholds thresholdsFromEnvironment() {
        Map<String, String> env = System.getenv();
        double modelThreshold = Double.parseDouble(env.getOrDefault("SENTINEL_MODEL_THRESHOLD", "0.55"));
        double ruleMultiplier = Double.parseDouble(env.getOrDefault("SENTINEL_RULE_MULTIPLIER", "4.0"));
        long ruleUtil = Long.parseLong(env.getOrDefault("SENTINEL_RULE_UTILIZATION_BPS", "400"));
        int ruleOrders = Integer.parseInt(env.getOrDefault("SENTINEL_RULE_MIN_ORDERS", "5"));
        long ruleRateFloor = Long.parseLong(env.getOrDefault(
                "SENTINEL_RULE_MIN_RATE_CENTS_PER_SEC", "0"));
        return new Features.Thresholds(modelThreshold, ruleMultiplier, ruleUtil, ruleOrders,
                ruleRateFloor);
    }

    private static KafkaProducer<String, byte[]> producer(SentinelConfig config) {
        Properties properties = new Properties();
        properties.put(ProducerConfig.BOOTSTRAP_SERVERS_CONFIG, config.kafkaBootstrap());
        properties.put(ProducerConfig.KEY_SERIALIZER_CLASS_CONFIG, StringSerializer.class.getName());
        properties.put(ProducerConfig.VALUE_SERIALIZER_CLASS_CONFIG, ByteArraySerializer.class.getName());
        properties.put(ProducerConfig.ACKS_CONFIG, "all");
        properties.put(ProducerConfig.ENABLE_IDEMPOTENCE_CONFIG, "true");
        properties.put(ProducerConfig.RETRIES_CONFIG, "5");
        return new KafkaProducer<>(properties);
    }

    private static KafkaConsumer<String, byte[]> consumer(SentinelConfig config) {
        Properties properties = new Properties();
        properties.put(ConsumerConfig.BOOTSTRAP_SERVERS_CONFIG, config.kafkaBootstrap());
        properties.put(ConsumerConfig.GROUP_ID_CONFIG,
                "rct-sentinel-" + config.sessionId() + "-" + config.seed());
        properties.put(ConsumerConfig.KEY_DESERIALIZER_CLASS_CONFIG, StringDeserializer.class.getName());
        properties.put(ConsumerConfig.VALUE_DESERIALIZER_CLASS_CONFIG,
                ByteArrayDeserializer.class.getName());
        properties.put(ConsumerConfig.AUTO_OFFSET_RESET_CONFIG, "earliest");
        properties.put(ConsumerConfig.ENABLE_AUTO_COMMIT_CONFIG, "false");
        properties.put(ConsumerConfig.ISOLATION_LEVEL_CONFIG, "read_committed");
        properties.put(ConsumerConfig.MAX_POLL_RECORDS_CONFIG, "500");
        return new KafkaConsumer<>(properties);
    }

    // ---------------------------------------------------------------- evaluation mode

    private static int eval(String[] args) throws IOException {
        Path corpus = null;
        Path out = null;
        for (int index = 1; index < args.length; index++) {
            String argument = args[index];
            if ("--corpus".equals(argument) && index + 1 < args.length) {
                corpus = Path.of(args[++index]);
            } else if ("--out".equals(argument) && index + 1 < args.length) {
                out = Path.of(args[++index]);
            }
        }
        if (corpus == null || out == null) {
            System.err.println("usage: eval --corpus DIR --out DIR");
            return 1;
        }
        SentinelConfig config = SentinelConfig.fromEnvironment();
        return new Evaluator(corpus, out, config).run();
    }

    // ---------------------------------------------------------------- status endpoint

    private static void startStatusServer(SentinelConfig config, SentinelEngine engine) throws IOException {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", config.statusPort()), 8);
        server.createContext("/status", exchange -> {
            Map<String, Object> status = Json.object();
            status.put("event", "sentinel_status");
            status.put("model_version", Features.MODEL_VERSION);
            status.put("feature_version", Features.FEATURE_VERSION);
            status.put("thresholds", engine.thresholds().toMap());
            status.put("stats", SentinelStats.snapshot());
            status.put("data_quality", SentinelEngine.dataQualitySummary());
            respond(exchange, 200, Json.write(status));
        });
        server.createContext("/health", exchange -> respond(exchange, 200, "{\"status\":\"ok\"}"));
        server.setExecutor(java.util.concurrent.Executors.newFixedThreadPool(4));
        server.start();
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            RUNNING.set(false);
            server.stop(1);
        }));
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
