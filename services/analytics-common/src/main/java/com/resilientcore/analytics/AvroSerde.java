package com.resilientcore.analytics;

import org.apache.avro.specific.SpecificRecord;
import org.apache.kafka.common.serialization.Deserializer;
import org.apache.kafka.common.serialization.Serde;
import org.apache.kafka.common.serialization.Serializer;

/** Kafka Serde for generated Avro records using the registered schema IDs. */
public final class AvroSerde<T extends SpecificRecord> implements Serde<T> {
    private final Class<T> type;
    private final SchemaRegistryClient registry;
    private final int schemaId;

    private AvroSerde(Class<T> type, SchemaRegistryClient registry, int schemaId) {
        this.type = type;
        this.registry = registry;
        this.schemaId = schemaId;
    }

    public static <T extends SpecificRecord> AvroSerde<T> create(Class<T> type,
                                                                 SchemaRegistryClient registry,
                                                                 String topic) {
        int schemaId = registry.register(topic, AvroRecords.schemaJson(type));
        return new AvroSerde<>(type, registry, schemaId);
    }

    @Override
    public Serializer<T> serializer() {
        return (topic, record) -> record == null ? null : AvroRecords.serialize(record, schemaId);
    }

    @Override
    public Deserializer<T> deserializer() {
        return (topic, data) -> data == null ? null : AvroRecords.deserialize(data, type, registry);
    }
}
