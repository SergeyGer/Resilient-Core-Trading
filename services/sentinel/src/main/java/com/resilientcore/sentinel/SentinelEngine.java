package com.resilientcore.sentinel;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Deterministic scoring engine shared by the streaming service and the offline evaluator.
 *
 * <p>Every observation is scored before the model learns from it. Duplicate execution IDs are
 * ignored, late events follow the declared tolerance policy, and deterministic data-quality checks
 * run before scoring. Alerts are review signals with a per-window cooldown; they never block
 * trading or post-trade notifications.</p>
 */
final class SentinelEngine {
    static final long ALERT_COOLDOWN_MS = 30_000L;

    record AlertDecision(String alertId, String signal, long eventTsMs, long windowStartMs,
                         long windowEndMs, double score, double threshold,
                         FeatureSnapshot features, List<String> supportingExecutionIds) {
    }

    record ObservationResult(boolean duplicate, boolean late, boolean invalid,
                             String dataQualityDetail, FeatureSnapshot features,
                             double modelScore, boolean ruleFired, List<AlertDecision> alerts,
                             long scoreNanos) {
    }

    private final SentinelConfig config;
    private final HalfSpaceTrees model;
    private Features.Thresholds thresholds;
    private RuleBaseline rule;
    private final Map<String, WindowState> windows = new HashMap<>();
    private final Map<String, Long> limits = new HashMap<>();
    private final Set<String> seenExecutions = new LinkedHashSet<>();
    private final Map<String, Long> lastAlertAtMs = new HashMap<>();
    private long maxTsSeen = Long.MIN_VALUE;
    private final ArrayDeque<Boolean> missingHistory = new ArrayDeque<>();
    private int observationsSinceNullCheck;

    SentinelEngine(SentinelConfig config, Features.Thresholds thresholds, HalfSpaceTrees model) {
        this.config = config;
        this.thresholds = thresholds;
        this.rule = new RuleBaseline(thresholds);
        this.model = model;
    }

    static SentinelEngine create(SentinelConfig config) {
        return new SentinelEngine(config, Features.Thresholds.defaults(),
                new HalfSpaceTrees(config.seed()));
    }

    Features.Thresholds thresholds() {
        return thresholds;
    }

    void setThresholds(Features.Thresholds frozen) {
        this.thresholds = frozen;
        this.rule = new RuleBaseline(frozen);
    }

    HalfSpaceTrees model() {
        return model;
    }

    void setLimit(String key, long limitCents) {
        limits.put(key, limitCents);
    }

    void resetWindows() {
        windows.clear();
        seenExecutions.clear();
        lastAlertAtMs.clear();
        maxTsSeen = Long.MIN_VALUE;
        missingHistory.clear();
        observationsSinceNullCheck = 0;
    }

    ObservationResult process(Fill fill, boolean learn, boolean alerting) {
        long startNanos = System.nanoTime();
        if (isInvalid(fill)) {
            trackMissingFields(fill);
            SentinelStats.INVALID_EVENTS.incrementAndGet();
            return new ObservationResult(false, false, true,
                    dataQualityDetail(fill), null, 0.0, false, List.of(), System.nanoTime() - startNanos);
        }
        String windowKey = fill.sessionId() + "|" + fill.buyerId();
        String dedupeKey = fill.executionId();
        synchronized (seenExecutions) {
            if (seenExecutions.contains(dedupeKey)) {
                SentinelStats.DUPLICATES.incrementAndGet();
                return new ObservationResult(true, false, false, null, null, 0.0, false,
                        List.of(), System.nanoTime() - startNanos);
            }
        }
        if (maxTsSeen != Long.MIN_VALUE && maxTsSeen - fill.eventTsMs() > config.lateToleranceMs()) {
            SentinelStats.LATE_EVENTS.incrementAndGet();
            return new ObservationResult(false, true, false, "LATE_EVENT", null, 0.0, false,
                    List.of(), System.nanoTime() - startNanos);
        }
        maxTsSeen = Math.max(maxTsSeen, fill.eventTsMs());
        trackMissingFields(fill);
        long limitCents = fill.limitCents() > 0 ? fill.limitCents()
                : limits.getOrDefault(windowKey, config.defaultLimitCents());
        WindowState window = windows.computeIfAbsent(windowKey,
                ignored -> new WindowState(windowKey, limitCents));
        FeatureSnapshot features = window.observe(fill);
        synchronized (seenExecutions) {
            seenExecutions.add(dedupeKey);
            if (seenExecutions.size() > 200_000) {
                java.util.Iterator<String> iterator = seenExecutions.iterator();
                for (int index = 0; index < 50_000 && iterator.hasNext(); index++) {
                    iterator.next();
                    iterator.remove();
                }
            }
        }
        long scoringStarted = System.nanoTime();
        double modelScore = model.score(features.vector());
        boolean ruleFired = rule.fire(features);
        long scoreNanos = System.nanoTime() - scoringStarted;
        SentinelStats.SCORING_SAMPLES.incrementAndGet();
        SentinelStats.LAST_SCORE_NANOS.set(scoreNanos);
        SentinelStats.EVENTS.incrementAndGet();
        if (learn) {
            model.learn(features.vector());
            SentinelStats.MODEL_LEARNED_EVENTS.incrementAndGet();
        }
        boolean modelFired = config.modelEnabled()
                && model.learned() >= config.warmupEvents()
                && modelScore >= thresholds.modelThreshold();
        List<AlertDecision> alerts = new ArrayList<>();
        if (alerting && (modelFired || ruleFired)) {
            if (modelFired && cooldownAllows(windowKey, "MODEL", fill.eventTsMs())) {
                SentinelStats.MODEL_ALERTS.incrementAndGet();
                alerts.add(alert(windowKey, "MODEL", fill.eventTsMs(), modelScore,
                        thresholds.modelThreshold(), features, window));
            }
            if (ruleFired && cooldownAllows(windowKey, "RULE", fill.eventTsMs())) {
                SentinelStats.RULE_ALERTS.incrementAndGet();
                alerts.add(alert(windowKey, "RULE", fill.eventTsMs(), 1.0,
                        thresholds.ruleRateMultiplier(), features, window));
            }
        }
        return new ObservationResult(false, false, false, null, features, modelScore, ruleFired,
                alerts, scoreNanos);
    }

    private AlertDecision alert(String windowKey, String signal, long eventTsMs, double score,
                                double threshold, FeatureSnapshot features, WindowState window) {
        String alertId = "sentinel|" + signal + "|" + windowKey + "|" + eventTsMs;
        return new AlertDecision(alertId, signal, eventTsMs, features.windowStartMs(),
                features.windowEndMs(), score, threshold, features,
                window.recentExecutionIds(5));
    }

    private boolean cooldownAllows(String windowKey, String signal, long eventTsMs) {
        String key = windowKey + "|" + signal;
        Long last = lastAlertAtMs.get(key);
        if (last != null && eventTsMs - last < ALERT_COOLDOWN_MS) {
            return false;
        }
        lastAlertAtMs.put(key, eventTsMs);
        return true;
    }

    private boolean isInvalid(Fill fill) {
        return fill.sessionId() == null || fill.sessionId().isBlank()
                || fill.buyerId() == null || fill.buyerId().isBlank()
                || fill.executionId() == null || fill.executionId().isBlank()
                || fill.orderId() == null || fill.orderId().isBlank()
                || fill.eventTsMs() <= 0
                || fill.priceTicks() <= 0
                || fill.quantityLots() <= 0
                || fill.notionalUsdCents() <= 0;
    }

    private String dataQualityDetail(Fill fill) {
        if (fill.buyerId() == null || fill.buyerId().isBlank()) {
            return "MISSING_FIELD buyer_id";
        }
        if (fill.executionId() == null || fill.executionId().isBlank()) {
            return "MISSING_FIELD execution_id";
        }
        if (fill.orderId() == null || fill.orderId().isBlank()) {
            return "MISSING_FIELD order_id";
        }
        if (fill.priceTicks() <= 0 || fill.quantityLots() <= 0 || fill.notionalUsdCents() <= 0) {
            return "SCHEMA_INCONSISTENT non-positive price, quantity or notional";
        }
        return "SCHEMA_INCONSISTENT event_ts_ms is missing or not positive";
    }

    private void trackMissingFields(Fill fill) {
        boolean missing = fill.buyerId() == null || fill.buyerId().isBlank()
                || fill.executionId() == null || fill.executionId().isBlank()
                || fill.orderId() == null || fill.orderId().isBlank();
        missingHistory.addLast(missing);
        if (missingHistory.size() > 200) {
            missingHistory.pollFirst();
        }
        observationsSinceNullCheck++;
        if (observationsSinceNullCheck >= 100 && missingHistory.size() == 200) {
            int missingCount = 0;
            for (Boolean value : missingHistory) {
                if (Boolean.TRUE.equals(value)) {
                    missingCount++;
                }
            }
            if (missingCount > 4) {
                SentinelStats.DATA_QUALITY_EVENTS.incrementAndGet();
                observationsSinceNullCheck = 0;
            }
        }
    }

    /** Data-quality events are counted deterministically and reported in evaluation evidence. */
    static Map<String, Object> dataQualitySummary() {
        Map<String, Object> summary = new LinkedHashMap<>();
        summary.put("invalid_events", SentinelStats.INVALID_EVENTS.get());
        summary.put("late_events", SentinelStats.LATE_EVENTS.get());
        summary.put("null_rate_shift_events", SentinelStats.DATA_QUALITY_EVENTS.get());
        return summary;
    }
}
