package com.resilientcore.streams;

import com.resilientcore.contracts.avro.v1.ExecutionsCanonicalV1;
import com.resilientcore.contracts.avro.v1.ExecutionsRawV1;
import com.resilientcore.contracts.avro.v1.IntegrityAlertsV1;
import org.apache.kafka.streams.processor.api.Processor;
import org.apache.kafka.streams.processor.api.ProcessorContext;
import org.apache.kafka.streams.processor.api.Record;
import org.apache.kafka.streams.processor.api.RecordMetadata;
import org.apache.kafka.streams.state.KeyValueStore;

/**
 * Business deduplication by stable execution ID (processor API v2, Kafka 4 compatible).
 *
 * <p>The first digest per execution ID is retained for the full replay horizon and produces the
 * canonical record. An identical duplicate is counted and suppressed; a conflicting payload is
 * quarantined to the integrity topic and blocks certification.</p>
 */
final class DedupeTransformer implements Processor<String, ExecutionsRawV1, String, DedupeResult> {
    static final String STORE = "execution-dedupe";

    private ProcessorContext<String, DedupeResult> context;
    private KeyValueStore<String, String> store;

    @Override
    public void init(ProcessorContext<String, DedupeResult> processorContext) {
        this.context = processorContext;
        this.store = processorContext.getStateStore(STORE);
    }

    @Override
    public void process(Record<String, ExecutionsRawV1> record) {
        ExecutionsRawV1 raw = record.value();
        String executionId = raw.getExecutionId().toString();
        String digest = raw.getPayloadDigest().toString();
        String previous = store.get(executionId);
        RecordMetadata metadata = context.recordMetadata().orElse(null);
        if (previous == null) {
            store.put(executionId, digest);
            StreamsStats.UNIQUE.incrementAndGet();
            StreamsStats.CANONICAL.incrementAndGet();
            context.forward(new Record<>(executionId, DedupeResult.canonical(canonical(raw, metadata)),
                    record.timestamp()));
            return;
        }
        if (previous.equals(digest)) {
            StreamsStats.DUPLICATES.incrementAndGet();
            return;
        }
        StreamsStats.CONFLICTS.incrementAndGet();
        IntegrityAlertsV1 alert = IntegrityAlertsV1.newBuilder()
                .setSchemaVersion(1)
                .setAlertId("integrity|" + executionId)
                .setExecutionId(executionId)
                .setExpectedDigest(previous)
                .setObservedDigest(digest)
                .setSourceTopic(metadata == null ? "unknown" : metadata.topic())
                .setSourcePartition(metadata == null ? 0 : metadata.partition())
                .setSourceOffset(metadata == null ? 0L : metadata.offset())
                .setDetail("conflicting payload for an already canonicalized execution id")
                .build();
        context.forward(new Record<>(executionId, DedupeResult.integrity(alert), record.timestamp()));
    }

    private ExecutionsCanonicalV1 canonical(ExecutionsRawV1 raw, RecordMetadata metadata) {
        return ExecutionsCanonicalV1.newBuilder()
                .setSchemaVersion(1)
                .setBookId(raw.getBookId())
                .setSessionId(raw.getSessionId())
                .setExecutionId(raw.getExecutionId())
                .setOrderId(raw.getOrderId())
                .setMakerOrderId(raw.getMakerOrderId())
                .setBuyerId(raw.getBuyerId())
                .setSellerId(raw.getSellerId())
                .setPriceTicks(raw.getPriceTicks())
                .setQuantityLots(raw.getQuantityLots())
                .setNotionalUsdCents(raw.getNotionalUsdCents())
                .setFillOrdinal(raw.getFillOrdinal())
                .setCommandSeq(raw.getCommandSeq())
                .setSourceEventId(raw.getEventId())
                .setSourceTopic(metadata == null ? "unknown" : metadata.topic())
                .setSourcePartition(metadata == null ? 0 : metadata.partition())
                .setSourceOffset(metadata == null ? 0L : metadata.offset())
                .setPayloadDigest(raw.getPayloadDigest())
                .build();
    }
}
