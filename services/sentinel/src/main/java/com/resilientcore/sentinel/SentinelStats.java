package com.resilientcore.sentinel;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;

/** Process-wide counters exposed on the Sentinel status endpoint and in evaluation evidence. */
public final class SentinelStats {
    public static final AtomicBoolean MODEL_ENABLED = new AtomicBoolean(true);
    public static final AtomicLong EVENTS = new AtomicLong();
    public static final AtomicLong DUPLICATES = new AtomicLong();
    public static final AtomicLong LATE_EVENTS = new AtomicLong();
    public static final AtomicLong INVALID_EVENTS = new AtomicLong();
    public static final AtomicLong DATA_QUALITY_EVENTS = new AtomicLong();
    public static final AtomicLong MODEL_ALERTS = new AtomicLong();
    public static final AtomicLong RULE_ALERTS = new AtomicLong();
    public static final AtomicLong ALERTS_PUBLISHED = new AtomicLong();
    public static final AtomicLong MODEL_LEARNED_EVENTS = new AtomicLong();
    public static final AtomicLong SCORING_SAMPLES = new AtomicLong();
    public static final AtomicLong LAST_SCORE_NANOS = new AtomicLong();
    public static final AtomicLong STATE = new AtomicLong(0);

    private SentinelStats() {
    }

    public static Map<String, Object> snapshot() {
        Map<String, Object> stats = new LinkedHashMap<>();
        stats.put("state", STATE.get() == 1 ? "RUNNING" : "STARTING");
        stats.put("model_enabled", MODEL_ENABLED.get());
        stats.put("events", EVENTS.get());
        stats.put("duplicates", DUPLICATES.get());
        stats.put("late_events", LATE_EVENTS.get());
        stats.put("invalid_events", INVALID_EVENTS.get());
        stats.put("data_quality_events", DATA_QUALITY_EVENTS.get());
        stats.put("model_alerts", MODEL_ALERTS.get());
        stats.put("rule_alerts", RULE_ALERTS.get());
        stats.put("alerts_published", ALERTS_PUBLISHED.get());
        stats.put("model_learned_events", MODEL_LEARNED_EVENTS.get());
        stats.put("scoring_samples", SCORING_SAMPLES.get());
        stats.put("last_score_nanos", LAST_SCORE_NANOS.get());
        return stats;
    }
}
