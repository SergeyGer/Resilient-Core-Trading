package com.resilientcore.analytics;

import org.apache.avro.Schema;
import org.apache.avro.specific.SpecificData;
import org.apache.avro.specific.SpecificRecord;


/** Confluent-compatible Avro wire format (magic byte 0, four-byte schema ID, Avro binary). */
public final class AvroRecords {
    private static final byte MAGIC_BYTE = 0;
    private static final int MAGIC_AND_ID_BYTES = 5;

    private AvroRecords() {
    }

    public static String schemaJson(Class<? extends SpecificRecord> type) {
        return SpecificData.get().getSchema(type).toString();
    }

    public static byte[] serialize(SpecificRecord record, int schemaId) {
        try {
            Schema schema = SpecificData.get().getSchema(record.getClass());
            java.io.ByteArrayOutputStream output = new java.io.ByteArrayOutputStream();
            org.apache.avro.io.BinaryEncoder encoder = org.apache.avro.io.EncoderFactory.get()
                    .binaryEncoder(output, null);
            org.apache.avro.specific.SpecificDatumWriter<SpecificRecord> writer =
                    new org.apache.avro.specific.SpecificDatumWriter<>(schema);
            writer.write(record, encoder);
            encoder.flush();
            byte[] payload = output.toByteArray();
            byte[] wire = new byte[MAGIC_AND_ID_BYTES + payload.length];
            wire[0] = MAGIC_BYTE;
            wire[1] = (byte) ((schemaId >>> 24) & 0xff);
            wire[2] = (byte) ((schemaId >>> 16) & 0xff);
            wire[3] = (byte) ((schemaId >>> 8) & 0xff);
            wire[4] = (byte) (schemaId & 0xff);
            System.arraycopy(payload, 0, wire, MAGIC_AND_ID_BYTES, payload.length);
            return wire;
        } catch (java.io.IOException | RuntimeException failure) {
            throw new AnalyticsException("cannot serialize " + record.getClass().getSimpleName(), failure);
        }
    }

    public static int schemaId(byte[] wire) {
        if (wire == null || wire.length < MAGIC_AND_ID_BYTES) {
            throw new AnalyticsException("record is shorter than the Avro wire header");
        }
        if (wire[0] != MAGIC_BYTE) {
            throw new AnalyticsException("unsupported Avro wire magic byte " + wire[0]);
        }
        return ((wire[1] & 0xff) << 24) | ((wire[2] & 0xff) << 16)
                | ((wire[3] & 0xff) << 8) | (wire[4] & 0xff);
    }

    public static <T extends SpecificRecord> T deserialize(byte[] wire, Class<T> type,
                                                          SchemaRegistryClient registry) {
        int id = schemaId(wire);
        String writerSchemaJson = registry.schemaById(id);
        Schema writerSchema = new Schema.Parser().parse(writerSchemaJson);
        Schema readerSchema = SpecificData.get().getSchema(type);
        try {
            org.apache.avro.io.DatumReader<T> reader = new org.apache.avro.specific.SpecificDatumReader<>(
                    writerSchema, readerSchema, SpecificData.get());
            org.apache.avro.io.BinaryDecoder decoder = org.apache.avro.io.DecoderFactory.get()
                    .binaryDecoder(wire, MAGIC_AND_ID_BYTES, wire.length - MAGIC_AND_ID_BYTES, null);
            return reader.read(null, decoder);
        } catch (java.io.IOException failure) {
            throw new AnalyticsException("cannot decode " + type.getSimpleName(), failure);
        }
    }
}
