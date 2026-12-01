package com.resilientcore.analytics;

import org.apache.avro.specific.SpecificRecord;

import java.util.LinkedHashMap;
import java.util.Map;

/** Topic catalogue and the generated Avro record bound to each topic. */
public final class AvroTopics {
    public static final String EXECUTIONS_RAW = "executions.raw.v1";
    public static final String EXECUTIONS_CANONICAL = "executions.canonical.v1";
    public static final String ORDER_EVENTS = "orders.events.v1";
    public static final String TURNOVER = "turnover.v1";
    public static final String ALERTS = "alerts.v1";
    public static final String REFERENCE_LIMITS = "reference.limits.v1";
    public static final String RUN_MARKERS = "run.markers.v1";
    public static final String RUN_MARKERS_STREAMS = "run.markers.streams.v1";
    public static final String INTEGRITY_ALERTS = "integrity.alerts.v1";
    public static final String DATA_QUALITY = "data_quality.v1";
    public static final String SENTINEL_ALERTS = "sentinel.alerts.v1";

    private static final Map<String, Class<? extends SpecificRecord>> TYPES = new LinkedHashMap<>();

    static {
        TYPES.put(EXECUTIONS_RAW, com.resilientcore.contracts.avro.v1.ExecutionsRawV1.class);
        TYPES.put(EXECUTIONS_CANONICAL, com.resilientcore.contracts.avro.v1.ExecutionsCanonicalV1.class);
        TYPES.put(ORDER_EVENTS, com.resilientcore.contracts.avro.v1.OrderEventsV1.class);
        TYPES.put(TURNOVER, com.resilientcore.contracts.avro.v1.TurnoverV1.class);
        TYPES.put(ALERTS, com.resilientcore.contracts.avro.v1.AlertsV1.class);
        TYPES.put(REFERENCE_LIMITS, com.resilientcore.contracts.avro.v1.ReferenceLimitsV1.class);
        TYPES.put(RUN_MARKERS, com.resilientcore.contracts.avro.v1.RunMarkersV1.class);
        TYPES.put(RUN_MARKERS_STREAMS, com.resilientcore.contracts.avro.v1.RunMarkersV1.class);
        TYPES.put(INTEGRITY_ALERTS, com.resilientcore.contracts.avro.v1.IntegrityAlertsV1.class);
        TYPES.put(DATA_QUALITY, com.resilientcore.contracts.avro.v1.DataQualityV1.class);
        TYPES.put(SENTINEL_ALERTS, com.resilientcore.contracts.avro.v1.SentinelAlertsV1.class);
    }

    private AvroTopics() {
    }

    public static Class<? extends SpecificRecord> typeFor(String topic) {
        Class<? extends SpecificRecord> type = TYPES.get(topic);
        if (type == null) {
            throw new IllegalArgumentException("no Avro record bound to topic " + topic);
        }
        return type;
    }

    public static String subjectFor(String topic) {
        return topic + "-value";
    }

    public static Map<String, Class<? extends SpecificRecord>> catalogue() {
        return Map.copyOf(TYPES);
    }
}
