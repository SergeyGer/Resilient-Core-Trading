package com.resilientcore.streams;

import com.resilientcore.contracts.avro.v1.RunMarkersV1;
import com.resilientcore.domain.Json;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.atomic.AtomicLong;

/** Process-local processing counters exposed for observability and marker enrichment. */
final class StreamsStats {
    static final AtomicLong UNIQUE = new AtomicLong();
    static final AtomicLong DUPLICATES = new AtomicLong();
    static final AtomicLong CONFLICTS = new AtomicLong();
    static final AtomicLong MISSING_LIMITS = new AtomicLong();
    static final AtomicLong ALERTS = new AtomicLong();
    static final AtomicLong CANONICAL = new AtomicLong();
    static final java.util.concurrent.atomic.AtomicReference<String> STATE =
            new java.util.concurrent.atomic.AtomicReference<>("CREATED");

    private StreamsStats() {
    }

    static RunMarkersV1 enrich(RunMarkersV1 marker, String stage) {
        return RunMarkersV1.newBuilder(marker)
                .setStage(stage)
                .setUniqueExecutions(UNIQUE.get())
                .setDuplicateDeliveries(DUPLICATES.get())
                .setIntegrityConflicts(CONFLICTS.get())
                .setEmittedAtEpochMs(System.currentTimeMillis())
                .build();
    }

    static Map<String, Object> snapshot() {
        Map<String, Object> values = new LinkedHashMap<>();
        values.put("unique_executions", UNIQUE.get());
        values.put("canonical_executions", CANONICAL.get());
        values.put("duplicate_deliveries", DUPLICATES.get());
        values.put("integrity_conflicts", CONFLICTS.get());
        values.put("missing_limits", MISSING_LIMITS.get());
        values.put("alerts", ALERTS.get());
        values.put("state", STATE.get());
        return values;
    }

    static String json() {
        return Json.write(snapshot());
    }
}
