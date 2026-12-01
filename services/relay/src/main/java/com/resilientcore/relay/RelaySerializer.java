package com.resilientcore.relay;

import com.resilientcore.analytics.AnalyticsException;
import com.resilientcore.analytics.AvroRecords;
import com.resilientcore.analytics.AvroTopics;
import com.resilientcore.analytics.SchemaRegistryClient;
import com.resilientcore.contracts.avro.v1.ExecutionsRawV1;
import com.resilientcore.contracts.avro.v1.OrderEventsV1;
import com.resilientcore.domain.Hashing;
import com.resilientcore.domain.Json;
import com.resilientcore.domain.Units;
import org.apache.avro.specific.SpecificRecord;

import java.util.LinkedHashMap;
import java.util.Map;

/** Maps committed outbox events to versioned Avro records and stable business digests. */
final class RelaySerializer {
    record Publish(String topic, String key, SpecificRecord record) {
    }

    private final SchemaRegistryClient registry;
    private final RelayConfig config;
    private final Map<String, Integer> schemaIds = new LinkedHashMap<>();

    RelaySerializer(SchemaRegistryClient registry, RelayConfig config) {
        this.registry = registry;
        this.config = config;
        for (Map.Entry<String, Class<? extends SpecificRecord>> entry : AvroTopics.catalogue().entrySet()) {
            String topic = entry.getKey();
            registry.configureBackwardCompatibility(topic);
            int schemaId = registry.register(topic, AvroRecords.schemaJson(entry.getValue()));
            schemaIds.put(topic, schemaId);
        }
    }

    int schemaId(String topic) {
        Integer id = schemaIds.get(topic);
        if (id == null) {
            throw new AnalyticsException("schema not registered for topic " + topic);
        }
        return id;
    }

    Publish build(OutboxStore.OutboxRow row) {
        Map<String, Object> payload = Json.asObject(Json.parse(row.payloadJson()));
        return switch (row.eventType()) {
            case "TradeExecuted" -> execution(row, payload);
            case "OrderAccepted", "OrderCancelled", "OrderRejected" -> orderEvent(row, payload);
            default -> throw new AnalyticsException("unsupported outbox event type " + row.eventType());
        };
    }

    private Publish execution(OutboxStore.OutboxRow row, Map<String, Object> payload) {
        String executionId = Json.asString(payload.get("execution_id"));
        long priceTicks = Json.asLong(payload.get("price_ticks"));
        long quantityLots = Json.asLong(payload.get("quantity_lots"));
        String digest = Hashing.sha256Hex(Json.write(canonicalExecution(executionId, payload, priceTicks, quantityLots)));
        ExecutionsRawV1 record = ExecutionsRawV1.newBuilder()
                .setSchemaVersion(1)
                .setBookId(rowTopicBook(row))
                .setSessionId(sessionOf(row))
                .setCommandSeq(row.commandSeq())
                .setEventIndex(row.eventIndex())
                .setEventId(row.eventId())
                .setExecutionId(executionId)
                .setOrderId(Json.asString(payload.get("order_id")))
                .setMakerOrderId(Json.asString(payload.get("maker_order_id")))
                .setBuyerId(Json.asString(payload.get("buyer")))
                .setSellerId(Json.asString(payload.get("seller")))
                .setPriceTicks(priceTicks)
                .setQuantityLots(quantityLots)
                .setNotionalUsdCents(Units.notionalUsdCents(priceTicks, quantityLots))
                .setFillOrdinal(Json.asInt(payload.get("fill_ordinal")))
                .setPayloadDigest(digest)
                .setCommittedAtEpochMs(row.committedAtEpochMs())
                .build();
        return new Publish(AvroTopics.EXECUTIONS_RAW, executionId, record);
    }

    private Publish orderEvent(OutboxStore.OutboxRow row, Map<String, Object> payload) {
        Map<String, Object> canonical = new LinkedHashMap<>();
        canonical.put("account_id", payload.get("account"));
        canonical.put("command_seq", row.commandSeq());
        canonical.put("event_index", row.eventIndex());
        canonical.put("event_type", row.eventType());
        canonical.put("order_id", payload.get("order_id"));
        canonical.put("price_ticks", payload.get("price_ticks"));
        canonical.put("quantity_lots", payload.get("quantity_lots"));
        canonical.put("reason", payload.get("reason"));
        String digest = Hashing.sha256Hex(Json.write(canonical));
        OrderEventsV1.Builder builder = OrderEventsV1.newBuilder()
                .setSchemaVersion(1)
                .setBookId(rowTopicBook(row))
                .setSessionId(sessionOf(row))
                .setCommandSeq(row.commandSeq())
                .setEventIndex(row.eventIndex())
                .setEventId(row.eventId())
                .setEventType(row.eventType())
                .setPayloadDigest(digest)
                .setCommittedAtEpochMs(row.committedAtEpochMs());
        if (payload.get("order_id") != null) {
            builder.setOrderId(Json.asString(payload.get("order_id")));
        }
        if (payload.get("account") != null) {
            builder.setAccountId(Json.asString(payload.get("account")));
        }
        if (payload.get("side") != null) {
            builder.setSide(Json.asString(payload.get("side")));
        }
        if (payload.get("price_ticks") != null) {
            builder.setPriceTicks(Json.asLong(payload.get("price_ticks")));
        }
        if (payload.get("quantity_lots") != null) {
            builder.setQuantityLots(Json.asLong(payload.get("quantity_lots")));
        }
        if (payload.get("reason") != null) {
            builder.setReason(Json.asString(payload.get("reason")));
        }
        String key = payload.get("order_id") == null
                ? sessionOf(row) + "/" + row.commandSeq()
                : Json.asString(payload.get("order_id"));
        return new Publish(AvroTopics.ORDER_EVENTS, key, builder.build());
    }

    private static Map<String, Object> canonicalExecution(String executionId, Map<String, Object> payload,
                                                          long priceTicks, long quantityLots) {
        Map<String, Object> canonical = new LinkedHashMap<>();
        canonical.put("buyer_id", payload.get("buyer"));
        canonical.put("execution_id", executionId);
        canonical.put("fill_ordinal", payload.get("fill_ordinal"));
        canonical.put("maker_order_id", payload.get("maker_order_id"));
        canonical.put("order_id", payload.get("order_id"));
        canonical.put("price_ticks", priceTicks);
        canonical.put("quantity_lots", quantityLots);
        canonical.put("seller_id", payload.get("seller"));
        return canonical;
    }

    private String rowTopicBook(OutboxStore.OutboxRow row) {
        return config.bookId();
    }

    private String sessionOf(OutboxStore.OutboxRow row) {
        return config.sessionId();
    }
}
