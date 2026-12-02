package com.resilientcore.streams;

import com.resilientcore.analytics.AvroSerde;
import com.resilientcore.analytics.AvroTopics;
import com.resilientcore.analytics.SchemaRegistryClient;
import com.resilientcore.contracts.avro.v1.AlertsV1;
import com.resilientcore.contracts.avro.v1.DataQualityV1;
import com.resilientcore.contracts.avro.v1.ExecutionsCanonicalV1;
import com.resilientcore.contracts.avro.v1.ExecutionsRawV1;
import com.resilientcore.contracts.avro.v1.IntegrityAlertsV1;
import com.resilientcore.contracts.avro.v1.ReferenceLimitsV1;
import com.resilientcore.contracts.avro.v1.RunMarkersV1;
import com.resilientcore.contracts.avro.v1.TurnoverV1;
import org.apache.kafka.common.serialization.Serdes;
import org.apache.kafka.common.utils.Bytes;
import org.apache.kafka.streams.KafkaStreams;
import org.apache.kafka.streams.StreamsBuilder;
import org.apache.kafka.streams.Topology;
import org.apache.kafka.streams.kstream.Consumed;
import org.apache.kafka.streams.kstream.KStream;
import org.apache.kafka.streams.kstream.Materialized;
import org.apache.kafka.streams.kstream.Named;
import org.apache.kafka.streams.kstream.Produced;
import org.apache.kafka.streams.kstream.Repartitioned;
import org.apache.kafka.streams.state.KeyValueStore;
import org.apache.kafka.streams.state.StoreBuilder;
import org.apache.kafka.streams.state.Stores;

import java.util.Properties;
import java.util.concurrent.CountDownLatch;

/** Kafka Streams topology: deduplication, canonical stream, limit monitor and run markers. */
final class StreamsTopology {
    private StreamsTopology() {
    }

    static Topology build(TopologyConfig config, SchemaRegistryClient registry) {
        AvroSerde<ExecutionsRawV1> rawSerde = AvroSerde.create(ExecutionsRawV1.class, registry,
                AvroTopics.EXECUTIONS_RAW);
        AvroSerde<ExecutionsCanonicalV1> canonicalSerde = AvroSerde.create(ExecutionsCanonicalV1.class,
                registry, AvroTopics.EXECUTIONS_CANONICAL);
        AvroSerde<TurnoverV1> turnoverSerde = AvroSerde.create(TurnoverV1.class, registry,
                AvroTopics.TURNOVER);
        AvroSerde<AlertsV1> alertsSerde = AvroSerde.create(AlertsV1.class, registry, AvroTopics.ALERTS);
        AvroSerde<IntegrityAlertsV1> integritySerde = AvroSerde.create(IntegrityAlertsV1.class, registry,
                AvroTopics.INTEGRITY_ALERTS);
        AvroSerde<DataQualityV1> dataQualitySerde = AvroSerde.create(DataQualityV1.class, registry,
                AvroTopics.DATA_QUALITY);
        AvroSerde<ReferenceLimitsV1> limitsSerde = AvroSerde.create(ReferenceLimitsV1.class, registry,
                AvroTopics.REFERENCE_LIMITS);
        AvroSerde<RunMarkersV1> markerSerde = AvroSerde.create(RunMarkersV1.class, registry,
                AvroTopics.RUN_MARKERS);

        StreamsBuilder builder = new StreamsBuilder();

        builder.addStateStore(Stores.keyValueStoreBuilder(
                Stores.persistentKeyValueStore(DedupeTransformer.STORE), Serdes.String(), Serdes.String()));

        builder.globalTable(AvroTopics.REFERENCE_LIMITS,
                Consumed.with(Serdes.String(), limitsSerde),
                Materialized.<String, ReferenceLimitsV1, KeyValueStore<Bytes, byte[]>>as(
                                TurnoverTransformer.LIMITS_STORE)
                        .withKeySerde(Serdes.String())
                        .withValueSerde(limitsSerde));

        builder.addStateStore(Stores.keyValueStoreBuilder(
                Stores.persistentKeyValueStore(TurnoverTransformer.STATE_STORE),
                Serdes.String(), Serdes.String()));

        KStream<String, ExecutionsRawV1> raw = builder.stream(AvroTopics.EXECUTIONS_RAW,
                Consumed.with(Serdes.String(), rawSerde));
        KStream<String, DedupeResult> deduped = raw.process(() -> new DedupeTransformer(),
                Named.as("execution-dedupe"), DedupeTransformer.STORE);

        KStream<String, ExecutionsCanonicalV1> canonical = deduped
                .filter((key, value) -> value.canonical() != null)
                .mapValues(DedupeResult::canonical);
        canonical.to(AvroTopics.EXECUTIONS_CANONICAL, Produced.with(Serdes.String(), canonicalSerde));
        deduped.filter((key, value) -> value.integrity() != null)
                .mapValues(DedupeResult::integrity)
                .to(AvroTopics.INTEGRITY_ALERTS, Produced.with(Serdes.String(), integritySerde));

        KStream<String, ExecutionsCanonicalV1> byBuyer = canonical
                .selectKey((key, fill) -> fill.getSessionId() + "|" + fill.getBuyerId())
                .repartition(Repartitioned.with(Serdes.String(), canonicalSerde).withName("turnover-repartition"));

        // Global stores are accessible from the processor context and must not be passed explicitly.
        KStream<String, MonitorResult> monitored = byBuyer.process(
                () -> new TurnoverTransformer(), Named.as("turnover-monitor"),
                TurnoverTransformer.STATE_STORE);
        monitored.filter((key, value) -> value.turnover() != null)
                .mapValues(MonitorResult::turnover)
                .to(AvroTopics.TURNOVER, Produced.with(Serdes.String(), turnoverSerde));
        monitored.flatMapValues(MonitorResult::alerts)
                .to(AvroTopics.ALERTS, Produced.with(Serdes.String(), alertsSerde));
        monitored.flatMapValues(MonitorResult::dataQuality)
                .to(AvroTopics.DATA_QUALITY, Produced.with(Serdes.String(), dataQualitySerde));

        KStream<String, RunMarkersV1> markers = builder.stream(AvroTopics.RUN_MARKERS,
                Consumed.with(Serdes.String(), markerSerde));
        markers.mapValues(marker -> StreamsStats.enrich(marker, "streams"))
                .to(AvroTopics.RUN_MARKERS_STREAMS, Produced.with(Serdes.String(), markerSerde));

        return builder.build();
    }

    static void run(String[] args) throws Exception {
        TopologyConfig config = TopologyConfig.fromEnvironment(args);
        SchemaRegistryClient registry = new SchemaRegistryClient(config.schemaRegistryUrl());
        registry.awaitReady(120, 500);
        Topology topology = build(config, registry);
        Properties properties = new Properties();
        properties.put(org.apache.kafka.streams.StreamsConfig.APPLICATION_ID_CONFIG, config.applicationId());
        properties.put(org.apache.kafka.streams.StreamsConfig.BOOTSTRAP_SERVERS_CONFIG, config.kafkaBootstrap());
        properties.put(org.apache.kafka.streams.StreamsConfig.PROCESSING_GUARANTEE_CONFIG,
                org.apache.kafka.streams.StreamsConfig.EXACTLY_ONCE_V2);
        properties.put(org.apache.kafka.streams.StreamsConfig.DEFAULT_KEY_SERDE_CLASS_CONFIG, Serdes.String().getClass().getName());
        properties.put(org.apache.kafka.streams.StreamsConfig.STATE_DIR_CONFIG, config.stateDir());
        properties.put(org.apache.kafka.streams.StreamsConfig.COMMIT_INTERVAL_MS_CONFIG, config.commitIntervalMs());
        properties.put(org.apache.kafka.streams.StreamsConfig.NUM_STREAM_THREADS_CONFIG, config.threads());
        properties.put("auto.offset.reset", "earliest");

        KafkaStreams streams = new KafkaStreams(topology, properties);
        streams.setStateListener((newState, oldState) -> StreamsStats.STATE.set(newState.name()));
        Runtime.getRuntime().addShutdownHook(new Thread(streams::close));
        streams.start();
        System.out.println(com.resilientcore.domain.Json.write(startup(config)));
        System.out.flush();
        new CountDownLatch(1).await();
    }

    private static java.util.Map<String, Object> startup(TopologyConfig config) {
        java.util.Map<String, Object> value = com.resilientcore.domain.Json.object();
        value.put("event", "streams_started");
        value.put("application_id", config.applicationId());
        value.put("schema_registry", config.schemaRegistryUrl());
        value.put("kafka_bootstrap", config.kafkaBootstrap());
        value.put("processing_guarantee", org.apache.kafka.streams.StreamsConfig.EXACTLY_ONCE_V2);
        value.put("status_port", config.statusPort());
        return value;
    }
}
