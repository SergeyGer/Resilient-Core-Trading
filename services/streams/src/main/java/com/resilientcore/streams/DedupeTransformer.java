package com.resilientcore.streams;

import com.resilientcore.contracts.avro.v1.ExecutionsCanonicalV1;
import com.resilientcore.contracts.avro.v1.ExecutionsRawV1;
import com.resilientcore.contracts.avro.v1.IntegrityAlertsV1;
import org.apache.kafka.streams.KeyValue;
import org.apache.kafka.streams.kstream.Transformer;
import org.apache.kafka.streams.processor.ProcessorContext;
import org.apache.kafka.streams.state.KeyValueStore;

/**
 * Business deduplication by stable execution ID.
 *
 * <p>The first digest per execution ID is retained for the full replay horizon and produces the
 * canonical record. An identical duplicate is counted and suppressed; a conflicting payload is
 * quarantined to the integrity topic and blocks certification.</p>
 */
final class DedupeTransformer implements Transformer<String, ExecutionsRawV1, KeyValue<String, DedupeResult>> {
    static final String STORE = "execution-dedupe";

    private ProcessorContext context;
    private KeyValueStore<String, String> store;

    @Override
    @SuppressWarnings("unchecked")
    public void init(ProcessorContext processorContext) {
        this.context = processorContext;
        this.store = (KeyValueStore<String, String>) processorContext.getStateStore(STORE);
    }

    @Override
    public KeyValue<String, DedupeResult> transform(String key, ExecutionsRawV1 raw) {
        String executionId = raw.getExecutionId().toString();
        String digest = raw.getPayloadDigest().toString();
        String previous = store.get(executionId);
        if (previous == null) {
            store.put(executionId, digest);
            StreamsStats.UNIQUE.incrementAndGet();
            StreamsStats.CANONICAL.incrementAndGet();
            return KeyValue.pair(executionId, DedupeResult.canonical(canonical(raw)));
        }
        if (previous.equals(digest)) {
            StreamsStats.DUPLICATES.incrementAndGet();
            return null;
        }
        StreamsStats.CONFLICTS.incrementAndGet();
        IntegrityAlertsV1 alert = IntegrityAlertsV1.newBuilder()
                .setSchemaVersion(1)
                .setAlertId("integrity|" + executionId)
                .setExecutionId(executionId)
                .setExpectedDigest(previous)
                .setObservedDigest(digest)
                .setSourceTopic(context.topic() == null ? "unknown" : context.topic())
                .setSourcePartition(context.partition())
                .setSourceOffset(context.offset())
                .setDetail("conflicting payload for an already canonicalized execution id")
                .build();
        return KeyValue.pair(executionId, DedupeResult.integrity(alert));
    }

    private ExecutionsCanonicalV1 canonical(ExecutionsRawV1 raw) {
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
                .setSourceTopic(context.topic() == null ? "unknown" : context.topic())
                .setSourcePartition(context.partition())
                .setSourceOffset(context.offset())
                .setPayloadDigest(raw.getPayloadDigest())
                .build();
    }

    @Override
    public void close() {
        // Nothing to close.
    }
}
