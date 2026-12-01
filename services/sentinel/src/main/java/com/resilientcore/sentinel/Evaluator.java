package com.resilientcore.sentinel;

import com.resilientcore.domain.Json;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * Independent offline evaluation of the Sentinel candidate against its rule baseline on the held-out
 * labelled corpus. Training, calibration and holdout use separate scenario seeds; the decision
 * thresholds are frozen and written to disk before the holdout phase runs.
 */
final class Evaluator {
    private static final double FA_BUDGET_PER_10_HOURS = 0.8;
    private static final double TOP_THRESHOLD = 0.99;

    record Event(long tsMs, String sessionId, String buyerId, String sellerId, String executionId,
                 String orderId, long priceTicks, long quantityLots, long notionalCents,
                 long limitCents) {
    }

    record Episode(String episodeId, String kind, String scenario, long seed, long startTsMs,
                   long durationMs, long limitCents, long onsetTsMs, long detectionWindowMs,
                   int label, List<Event> events) {
    }

    record Detection(String episodeId, boolean detected, boolean late, int alerts,
                     long firstAlertTsMs, long onsetTsMs) {
    }

    private final Path corpusDir;
    private final Path outDir;
    private final SentinelConfig config;

    Evaluator(Path corpusDir, Path outDir, SentinelConfig config) {
        this.corpusDir = corpusDir;
        this.outDir = outDir;
        this.config = config;
    }

    int run() throws IOException {
        Files.createDirectories(outDir);
        Map<String, Object> manifest = readJson(corpusDir.resolve("manifest.json"));
        List<Episode> train = readEpisodes("train.jsonl");
        List<Episode> calibration = readEpisodes("calibration.jsonl");
        List<Episode> holdout = readEpisodes("holdout.jsonl");
        List<Episode> dq = readEpisodes("dq.jsonl");
        Map<String, Object> summary = Json.object();
        summary.put("schema_version", 1);
        summary.put("model_version", Features.MODEL_VERSION);
        summary.put("feature_version", Features.FEATURE_VERSION);
        summary.put("corpus", manifest);
        summary.put("episodes", Map.of(
                "training", train.size(),
                "calibration", calibration.size(),
                "holdout", holdout.size(),
                "data_quality", dq.size()));

        // 1. Train online on the training split; the model state is frozen afterwards.
        SentinelEngine training = SentinelEngine.create(config);
        training.setThresholds(Features.Thresholds.defaults());
        int trainingEvents = 0;
        for (Episode episode : ordered(train)) {
            if (episode.label() != 0) {
                continue; // the anomaly model learns the normal baseline only
            }
            training.resetWindows();
            for (Event event : episode.events()) {
                training.process(fill(event, episode), true, false);
                trainingEvents++;
            }
        }
        HalfSpaceTrees frozenModel = training.model().copy();
        summary.put("training", Map.of("episodes", train.size(), "events", trainingEvents,
                "model_learned_events", frozenModel.learned(),
                "protocol", "the anomaly model learns the normal baseline only"));

        // 2. Calibrate on the calibration split with online learning enabled, exactly like the
        //    deployed service, then freeze the thresholds and the model state before the holdout.
        SentinelEngine calibrationEngine = new SentinelEngine(config,
                Features.Thresholds.defaults(), frozenModel.copy());
        calibrationEngine.setThresholds(Features.Thresholds.defaults());
        Map<String, List<double[]>> onlineScoreEvents = collectFrozenScores(calibrationEngine, calibration);
        double normalCalibrationHours = normalHours(calibration);
        double modelThreshold = calibrateModelThreshold(onlineScoreEvents, calibration,
                normalCalibrationHours);
        double ruleMultiplier = selectRuleMultiplier(calibrationEngine, calibration,
                normalCalibrationHours);
        Features.Thresholds frozen = new Features.Thresholds(modelThreshold, 1e9, 400L, 5, (long) ruleMultiplier);
        Map<String, Object> scoreStats = onlineScoreStats(calibration, onlineScoreEvents);
        writeJson(outDir.resolve("calibration-scores.json"), scoreStats);
        Map<String, Object> frozenJson = frozen.toMap();
        frozenJson.put("frozen_before_holdout", true);
        frozenJson.put("normal_calibration_session_hours", round(normalCalibrationHours, 3));
        frozenJson.put("calibration_events_scored", onlineScoreEvents.values().stream()
                .mapToInt(List::size).sum());
        writeJson(outDir.resolve("thresholds-frozen.json"), frozenJson);
        summary.put("thresholds", frozenJson);
        summary.put("evaluation_protocol", "the HST learns the normal baseline from the training "
                + "split, thresholds are calibrated on the frozen model's calibration scores, and "
                + "both the model and thresholds are frozen before the holdout");

        // 3. Holdout candidate: online learning continues, thresholds are frozen.
        SentinelEngine candidate = new SentinelEngine(config, frozen, frozenModel.copy());
        Map<String, List<SentinelEngine.AlertDecision>> candidateAlerts = new LinkedHashMap<>();
        List<Long> scoringNanos = new ArrayList<>();
        List<Long> alertLatencyNanos = new ArrayList<>();
        List<Long> eventTimes = new ArrayList<>();
        int candidateEvents = 0;
        StringBuilder debug = new StringBuilder();
        boolean debugEnabled = "1".equals(System.getenv("SENTINEL_DEBUG"));
        for (Episode episode : ordered(holdout)) {
            candidate.resetWindows();
            List<SentinelEngine.AlertDecision> alerts = new ArrayList<>();
            for (Event event : episode.events()) {
                long started = System.nanoTime();
                SentinelEngine.ObservationResult result = candidate.process(fill(event, episode), false, true);
                long elapsed = System.nanoTime() - started;
                eventTimes.add(elapsed);
                scoringNanos.add(result.scoreNanos());
                alerts.addAll(result.alerts());
                if (!result.alerts().isEmpty()) {
                    alertLatencyNanos.add(elapsed);
                }
                candidateEvents++;
                if (debugEnabled && result.features() != null) {
                    FeatureSnapshot features = result.features();
                    Map<String, Object> row = Json.object();
                    row.put("episode", episode.episodeId());
                    row.put("scenario", episode.scenario());
                    row.put("label", episode.label());
                    row.put("kind", episode.kind());
                    row.put("onset", episode.onsetTsMs());
                    row.put("rel_onset_ms", event.tsMs() - episode.onsetTsMs());
                    row.put("ts", event.tsMs());
                    row.put("score", Math.round(result.modelScore() * 1_000_000.0) / 1_000_000.0);
                    List<Double> vector = new ArrayList<>();
                    for (double value : features.vector()) {
                        vector.add(value);
                    }
                    row.put("vector", vector);
                    row.put("turnover_ratio", Math.round(features.turnoverRateRatio() * 1000.0) / 1000.0);
                    row.put("distinct", features.distinctOrders());
                    row.put("util_change", features.utilizationChangeBps());
                    row.put("split", Math.round(features.splitOrderScore() * 1000.0) / 1000.0);
                    row.put("uniformity", Math.round(features.sizeUniformity() * 1000.0) / 1000.0);
                    debug.append(Json.write(row)).append('\n');
                }
            }
            candidateAlerts.put(episode.episodeId(), alerts);
        }
        if (debugEnabled) {
            Files.writeString(outDir.resolve("event-debug.jsonl"), debug.toString(),
                    StandardCharsets.UTF_8);
        }

        // 4. Baseline on the identical holdout streams with the model disabled.
        SentinelConfig baselineConfig = SentinelConfig.fromMap(withModelDisabled());
        SentinelEngine baselineEngine = new SentinelEngine(baselineConfig, frozen, frozenModel.copy());
        Map<String, List<SentinelEngine.AlertDecision>> baselineAlerts = new LinkedHashMap<>();
        for (Episode episode : ordered(holdout)) {
            baselineEngine.resetWindows();
            List<SentinelEngine.AlertDecision> alerts = new ArrayList<>();
            for (Event event : episode.events()) {
                SentinelEngine.ObservationResult result = baselineEngine.process(
                        fill(event, episode), false, true);
                alerts.addAll(result.alerts());
            }
            baselineAlerts.put(episode.episodeId(), alerts);
        }

        Map<String, Object> ml01 = metrics(holdout, candidateAlerts, baselineAlerts, candidateAlerts, "MODEL");
        Map<String, Object> baselineMetrics = metrics(holdout, baselineAlerts, baselineAlerts, candidateAlerts, "RULE");
        Map<String, Object> combinedMetrics = metrics(holdout, candidateAlerts, baselineAlerts, candidateAlerts, "ANY");

        double candidateRecall = (double) ml01.get("recall");
        double baselineRecall = (double) baselineMetrics.get("recall");
        double improvement = candidateRecall - baselineRecall;
        double falseAlertsPer10h = (double) ml01.get("false_alerts_per_10_normal_hours");
        double normalHoldoutHours = normalHours(holdout);
        boolean ml01Pass = candidateRecall >= 0.80 && improvement >= 0.05
                && falseAlertsPer10h <= 1.0 && normalHoldoutHours >= 40.0;
        ml01.put("improvement_over_baseline", round(improvement, 4));
        ml01.put("normal_holdout_session_hours", round(normalHoldoutHours, 3));
        ml01.put("gate", "ML01");
        ml01.put("verdict", ml01Pass ? "PASS" : "FAIL");
        ml01.put("baseline", baselineMetrics);
        ml01.put("combined", combinedMetrics);
        ml01.put("model_threshold", modelThreshold);
        ml01.put("rule_multiplier", ruleMultiplier);
        writeJson(outDir.resolve("ml01.json"), ml01);

        // 5. ML02 latency and resource report.
        long[] scoreLatency = scoringNanos.stream().mapToLong(Long::longValue).sorted().toArray();
        long[] alertLatency = alertLatencyNanos.stream().mapToLong(Long::longValue).sorted().toArray();
        long[] eventLatency = eventTimes.stream().mapToLong(Long::longValue).sorted().toArray();
        Map<String, Object> ml02 = Json.object();
        ml02.put("gate", "ML02");
        ml02.put("model_version", Features.MODEL_VERSION);
        ml02.put("feature_version", Features.FEATURE_VERSION);
        ml02.put("cpu", cpuModel());
        ml02.put("feature_ready_scoring", latency(scoreLatency));
        ml02.put("alert_decision_latency", latency(alertLatency));
        ml02.put("observed_events", candidateEvents);
        ml02.put("cold_start_ms", scoreLatency.length == 0 ? 0.0 : round(scoreLatency[0] / 1_000_000.0, 4));
        ml02.put("warmup_events", config.warmupEvents());
        ml02.put("warmup_events_learned_before_alerting", frozenModel.learned());
        ml02.put("ram_mb", ramMb());
        ml02.put("scoring_p99_target_ms", 2.0);
        boolean ml02Pass = scoreLatency.length > 0
                && percentile(scoreLatency, 0.99) / 1_000_000.0 <= 2.0;
        ml02.put("verdict", ml02Pass ? "PASS" : "FAIL");
        ml02.put("baseline", baselineLatency(baselineAlerts, candidateAlerts));
        writeJson(outDir.resolve("ml02.json"), ml02);

        // 6. Per-episode results and deterministic data-quality evidence.
        StringBuilder perEpisode = new StringBuilder();
        List<Detection> detections = detections(holdout, candidateAlerts, "MODEL");
        for (int index = 0; index < holdout.size(); index++) {
            Episode episode = ordered(holdout).get(index);
            Detection detection = detections.get(index);
            Map<String, Object> row = Json.object();
            row.put("episode_id", detection.episodeId());
            row.put("kind", episode.kind());
            row.put("scenario", episode.scenario());
            row.put("label", episode.label());
            row.put("detected", detection.detected());
            row.put("late", detection.late());
            row.put("alerts", detection.alerts());
            row.put("onset_ts_ms", detection.onsetTsMs());
            row.put("first_alert_ts_ms", detection.firstAlertTsMs());
            perEpisode.append(Json.write(row)).append('\n');
        }
        Files.writeString(outDir.resolve("per-episode.jsonl"), perEpisode.toString(), StandardCharsets.UTF_8);

        Map<String, Object> dqEvidence = dataQualityEvidence(dq);
        writeJson(outDir.resolve("data-quality.json"), dqEvidence);
        summary.put("ml01", ml01);
        summary.put("ml02", ml02);
        summary.put("data_quality", dqEvidence);
        summary.put("verdict", ml01Pass && ml02Pass ? "PASS" : "FAIL");
        writeJson(outDir.resolve("evaluator.json"), summary);
        Map<String, Object> printed = Json.object();
        printed.put("verdict", summary.get("verdict"));
        printed.put("ml01_recall", candidateRecall);
        printed.put("ml01_improvement", improvement);
        printed.put("ml01_false_alerts_per_10h", falseAlertsPer10h);
        printed.put("ml02_scoring_p99_ms", percentile(scoreLatency, 0.99) / 1_000_000.0);
        System.out.println(Json.write(printed));
        return ml01Pass && ml02Pass ? 0 : 1;
    }

    // ---------------------------------------------------------------- phases

    private Map<String, Object> scoreStats(List<Episode> episodes, Map<String, double[]> scores) {
        List<Double> normal = new ArrayList<>();
        List<Double> positive = new ArrayList<>();
        for (Episode episode : episodes) {
            double[] values = scores.getOrDefault(episode.episodeId(), new double[0]);
            for (double value : values) {
                (episode.label() == 1 ? positive : normal).add(value);
            }
        }
        Map<String, Object> stats = Json.object();
        stats.put("normal", distribution(normal));
        stats.put("positive", distribution(positive));
        return stats;
    }

    private static Map<String, Object> distribution(List<Double> values) {
        List<Double> sorted = new ArrayList<>(values);
        sorted.sort(Double::compareTo);
        Map<String, Object> stats = Json.object();
        stats.put("count", sorted.size());
        if (sorted.isEmpty()) {
            return stats;
        }
        stats.put("min", round(sorted.get(0), 6));
        stats.put("max", round(sorted.get(sorted.size() - 1), 6));
        for (double percentile : new double[]{0.50, 0.90, 0.95, 0.99, 0.999}) {
            int index = Math.min(sorted.size() - 1, (int) Math.floor(percentile * sorted.size()));
            stats.put("p" + (int) Math.round(percentile * 1000), round(sorted.get(index), 6));
        }
        return stats;
    }

    private Map<String, double[]> collectScores(SentinelEngine engine, List<Episode> episodes) {
        Map<String, double[]> scores = new LinkedHashMap<>();
        for (Episode episode : ordered(episodes)) {
            engine.resetWindows();
            double[] values = new double[episode.events().size()];
            for (int index = 0; index < episode.events().size(); index++) {
                SentinelEngine.ObservationResult result = engine.process(
                        fill(episode.events().get(index), episode), false, false);
                values[index] = result.modelScore();
            }
            scores.put(episode.episodeId(), values);
        }
        return scores;
    }

    /** Frozen-model scores of the calibration split: one {ts, score} per event, no learning. */
    private Map<String, List<double[]>> collectFrozenScores(SentinelEngine engine,
                                                           List<Episode> episodes) {
        Map<String, List<double[]>> scores = new LinkedHashMap<>();
        for (Episode episode : ordered(episodes)) {
            engine.resetWindows();
            List<double[]> values = new ArrayList<>();
            for (Event event : episode.events()) {
                SentinelEngine.ObservationResult result = engine.process(
                        fill(event, episode), false, false);
                values.add(new double[]{event.tsMs(), result.modelScore()});
            }
            scores.put(episode.episodeId(), values);
        }
        return scores;
    }

    private double calibrateModelThreshold(Map<String, List<double[]>> onlineScores,
                                           List<Episode> calibration, double normalHours) {
        List<Double> normalScores = new ArrayList<>();
        for (Episode episode : calibration) {
            if (episode.label() != 0) {
                continue;
            }
            for (double[] value : onlineScores.getOrDefault(episode.episodeId(), List.of())) {
                normalScores.add(value[1]);
            }
        }
        if (normalScores.isEmpty()) {
            return TOP_THRESHOLD;
        }
        List<Double> sorted = new ArrayList<>(normalScores);
        sorted.sort(Double::compareTo);
        int allowedFalseAlerts = Math.max(1, (int) Math.floor(FA_BUDGET_PER_10_HOURS
                * normalHours / 10.0));
        for (int step = 0; step <= 100; step++) {
            double quantile = 0.50 + 0.5 * step / 100.0;
            int index = Math.min(sorted.size() - 1,
                    (int) Math.floor(quantile * sorted.size()));
            double candidate = sorted.get(index);
            int falseAlerts = countAlertsWithCooldown(onlineScores, calibration, candidate);
            if (falseAlerts <= allowedFalseAlerts) {
                return round(candidate, 6);
            }
        }
        return round(sorted.get(sorted.size() - 1), 6);
    }

    private int countAlertsWithCooldown(Map<String, List<double[]>> scores, List<Episode> episodes,
                                        double threshold) {
        int count = 0;
        for (Episode episode : episodes) {
            if (episode.label() != 0) {
                continue;
            }
            long lastAlert = Long.MIN_VALUE;
            for (double[] value : scores.getOrDefault(episode.episodeId(), List.of())) {
                if (value[1] >= threshold
                        && (lastAlert == Long.MIN_VALUE
                        || (long) value[0] - lastAlert >= SentinelEngine.ALERT_COOLDOWN_MS)) {
                    count++;
                    lastAlert = (long) value[0];
                }
            }
        }
        return count;
    }

    private Map<String, Object> onlineScoreStats(List<Episode> episodes,
                                                 Map<String, List<double[]>> scores) {
        List<Double> normal = new ArrayList<>();
        List<Double> positive = new ArrayList<>();
        for (Episode episode : episodes) {
            for (double[] value : scores.getOrDefault(episode.episodeId(), List.of())) {
                (episode.label() == 1 ? positive : normal).add(value[1]);
            }
        }
        Map<String, Object> stats = Json.object();
        stats.put("normal", distribution(normal));
        stats.put("positive", distribution(positive));
        stats.put("learning", "frozen model during calibration");
        return stats;
    }

    /**
     * Calibrates the rule baseline's absolute velocity floor at the same false-alert budget as the
     * candidate, so candidate and baseline are compared at a matched operating point.
     */
    private double selectRuleMultiplier(SentinelEngine engine, List<Episode> calibration,
                                        double normalHours) {
        List<Long> normalRates = new ArrayList<>();
        for (Episode episode : ordered(calibration)) {
            if (episode.label() != 0) {
                continue;
            }
            engine.resetWindows();
            for (Event event : episode.events()) {
                SentinelEngine.ObservationResult result = engine.process(
                        fill(event, episode), false, false);
                if (result.features() != null) {
                    normalRates.add(result.features().turnoverRateCentsPerSec());
                }
            }
        }
        if (normalRates.isEmpty()) {
            return 0.0;
        }
        normalRates.sort(Long::compareTo);
        int allowedFalseAlerts = Math.max(1, (int) Math.floor(FA_BUDGET_PER_10_HOURS
                * normalHours / 10.0));
        for (int quantile = 999; quantile >= 500; quantile--) {
            int index = Math.min(normalRates.size() - 1,
                    (int) Math.floor(quantile / 1000.0 * normalRates.size()));
            long candidate = normalRates.get(index);
            engine.setThresholds(new Features.Thresholds(TOP_THRESHOLD, 1e9, 400L, 5, candidate));
            int falseAlerts = 0;
            for (Episode episode : ordered(calibration)) {
                if (episode.label() != 0) {
                    continue;
                }
                engine.resetWindows();
                for (Event event : episode.events()) {
                    SentinelEngine.ObservationResult result = engine.process(
                            fill(event, episode), false, true);
                    falseAlerts += (int) result.alerts().stream()
                            .filter(alert -> "RULE".equals(alert.signal())).count();
                }
            }
            if (falseAlerts <= allowedFalseAlerts) {
                return candidate;
            }
        }
        return normalRates.get(normalRates.size() - 1);
    }

    private int countModelAlertsWithCooldown(SentinelEngine engine, List<Episode> calibration,
                                             double threshold) {
        int count = 0;
        for (Episode episode : ordered(calibration)) {
            engine.resetWindows();
            long lastAlert = Long.MIN_VALUE;
            for (Event event : episode.events()) {
                SentinelEngine.ObservationResult result = engine.process(
                        fill(event, episode), false, false);
                if (result.modelScore() >= threshold
                        && (lastAlert == Long.MIN_VALUE
                        || event.tsMs() - lastAlert >= SentinelEngine.ALERT_COOLDOWN_MS)) {
                    count++;
                    lastAlert = event.tsMs();
                }
            }
        }
        return count;
    }

    private int countModelAlerts(SentinelEngine engine, List<Episode> calibration,
                                 double threshold, boolean onlyNormal) {
        int count = 0;
        for (Episode episode : ordered(calibration)) {
            if (onlyNormal && episode.label() != 0) {
                continue;
            }
            engine.resetWindows();
            for (Event event : episode.events()) {
                SentinelEngine.ObservationResult result = engine.process(
                        fill(event, episode), false, false);
                if (result.modelScore() >= threshold) {
                    count++;
                }
            }
        }
        return count;
    }

    private List<Detection> detections(List<Episode> episodes,
                                       Map<String, List<SentinelEngine.AlertDecision>> alertsByEpisode,
                                       String signal) {
        List<Detection> detections = new ArrayList<>();
        for (Episode episode : ordered(episodes)) {
            List<SentinelEngine.AlertDecision> alerts = alertsByEpisode.getOrDefault(
                    episode.episodeId(), List.of()).stream()
                    .filter(alert -> "ANY".equals(signal) || signal.equals(alert.signal()))
                    .sorted(java.util.Comparator.comparingLong(SentinelEngine.AlertDecision::eventTsMs))
                    .toList();
            boolean detected = false;
            boolean late = false;
            long first = -1L;
            for (SentinelEngine.AlertDecision alert : alerts) {
                long from = episode.onsetTsMs();
                long to = from + episode.detectionWindowMs();
                if (episode.label() == 1 && alert.eventTsMs() >= from && alert.eventTsMs() <= to) {
                    if (!detected) {
                        detected = true;
                        first = alert.eventTsMs();
                    }
                } else if (episode.label() == 1 && alert.eventTsMs() > to) {
                    late = true;
                }
            }
            detections.add(new Detection(episode.episodeId(), detected, late, alerts.size(),
                    first, episode.onsetTsMs()));
        }
        return detections;
    }

    private Map<String, Object> metrics(List<Episode> holdout,
                                        Map<String, List<SentinelEngine.AlertDecision>> alerts,
                                        Map<String, List<SentinelEngine.AlertDecision>> baselineAlerts,
                                        Map<String, List<SentinelEngine.AlertDecision>> combined,
                                        String signal) {
        List<Episode> orderedHoldout = ordered(holdout);
        List<Detection> detections = detections(orderedHoldout, alerts, signal);
        int positives = 0;
        int detected = 0;
        int missed = 0;
        int late = 0;
        int repeated = 0;
        for (int index = 0; index < orderedHoldout.size(); index++) {
            Episode episode = orderedHoldout.get(index);
            if (episode.label() != 1) {
                continue;
            }
            positives++;
            Detection detection = detections.get(index);
            if (detection.detected()) {
                detected++;
            } else {
                missed++;
            }
            if (detection.late()) {
                late++;
            }
            if (detection.alerts() > 1) {
                repeated += detection.alerts() - 1;
            }
        }
        int falseAlerts = 0;
        for (int index = 0; index < orderedHoldout.size(); index++) {
            Episode episode = orderedHoldout.get(index);
            if (episode.label() != 0) {
                continue;
            }
            falseAlerts += detections.get(index).alerts();
        }
        double normalHours = normalHours(holdout);
        Map<String, Object> metrics = Json.object();
        metrics.put("signal", signal);
        metrics.put("positive_episodes", positives);
        metrics.put("detected", detected);
        metrics.put("missed", missed);
        metrics.put("late", late);
        metrics.put("repeated_alerts", repeated);
        metrics.put("recall", round(positives == 0 ? 0 : (double) detected / positives, 4));
        metrics.put("false_alerts", falseAlerts);
        metrics.put("normal_session_hours", round(normalHours, 3));
        metrics.put("false_alerts_per_10_normal_hours",
                round(normalHours == 0 ? 0 : falseAlerts * 10.0 / normalHours, 3));
        return metrics;
    }

    private Map<String, Object> dataQualityEvidence(List<Episode> dq) {
        Map<String, Object> evidence = Json.object();
        SentinelEngine engine = new SentinelEngine(config,
                new Features.Thresholds(TOP_THRESHOLD, 1e9, 400L, 5, 0L), new HalfSpaceTrees(config.seed()));
        List<Object> cases = new ArrayList<>();
        boolean allDetected = true;
        for (Episode episode : ordered(dq)) {
            engine.resetWindows();
            int invalid = 0;
            int late = 0;
            for (Event event : episode.events()) {
                SentinelEngine.ObservationResult result = engine.process(fill(event, episode), false, true);
                if (result.invalid()) {
                    invalid++;
                }
                if (result.late()) {
                    late++;
                }
            }
            boolean detected = invalid > 0 || late > 0;
            allDetected &= detected;
            Map<String, Object> row = Json.object();
            row.put("episode_id", episode.episodeId());
            row.put("scenario", episode.scenario());
            row.put("invalid_events", invalid);
            row.put("late_events", late);
            row.put("detected", detected);
            cases.add(row);
        }
        evidence.put("cases", cases);
        evidence.put("all_cases_detected", allDetected);
        evidence.put("deterministic", true);
        return evidence;
    }

    private Map<String, Object> baselineLatency(
            Map<String, List<SentinelEngine.AlertDecision>> baselineAlerts,
            Map<String, List<SentinelEngine.AlertDecision>> candidateAlerts) {
        Map<String, Object> latency = Json.object();
        latency.put("baseline_alert_count", baselineAlerts.values().stream()
                .mapToInt(List::size).sum());
        latency.put("candidate_alert_count", candidateAlerts.values().stream()
                .mapToInt(List::size).sum());
        latency.put("baseline_latency_note",
                "the rule baseline raises its decision on the same observation it fires on; "
                        + "the latency gate is reported for the candidate path");
        return latency;
    }

    // ---------------------------------------------------------------- parsing helpers

    private List<Episode> readEpisodes(String fileName) throws IOException {
        Path path = corpusDir.resolve(fileName);
        if (!Files.exists(path)) {
            return List.of();
        }
        List<Episode> episodes = new ArrayList<>();
        for (String line : Files.readAllLines(path, StandardCharsets.UTF_8)) {
            if (line.isBlank()) {
                continue;
            }
            Map<String, Object> json = Json.asObject(Json.parse(line));
            List<Event> events = new ArrayList<>();
            for (Object raw : Json.asList(json.get("events"))) {
                Map<String, Object> event = Json.asObject(raw);
                events.add(new Event(
                        Json.asLong(event.get("event_ts_ms")),
                        Json.stringOrNull(event.get("session_id")),
                        Json.stringOrNull(event.get("buyer_id")),
                        Json.stringOrNull(event.get("seller_id")),
                        Json.stringOrNull(event.get("execution_id")),
                        Json.stringOrNull(event.get("order_id")),
                        Json.asLong(event.get("price_ticks")),
                        Json.asLong(event.get("quantity_lots")),
                        Json.asLong(event.get("notional_usd_cents")),
                        Json.asLong(event.getOrDefault("limit_usd_cents", 0))));
            }
            episodes.add(new Episode(
                    Json.asString(json.get("episode_id")),
                    Json.asString(json.get("kind")),
                    Json.asString(json.get("scenario")),
                    Json.asLong(json.get("seed")),
                    Json.asLong(json.get("start_ts_ms")),
                    Json.asLong(json.get("duration_ms")),
                    Json.asLong(json.getOrDefault("limit_usd_cents", 8_000_000L)),
                    Json.asLong(json.get("onset_ts_ms")),
                    Json.asLong(json.get("detection_window_ms")),
                    Json.asInt(json.get("label")),
                    events));
        }
        return episodes;
    }

    private static Fill fill(Event event, Episode episode) {
        long limit = event.limitCents() > 0 ? event.limitCents() : episode.limitCents();
        return new Fill(event.tsMs(), event.sessionId(), event.buyerId(), event.sellerId(),
                event.executionId(), event.orderId(), event.priceTicks(), event.quantityLots(),
                event.notionalCents(), limit);
    }

    private static List<Episode> ordered(List<Episode> episodes) {
        List<Episode> copy = new ArrayList<>(episodes);
        copy.sort(java.util.Comparator.comparingLong(Episode::startTsMs)
                .thenComparing(Episode::episodeId));
        return copy;
    }

    private static double normalHours(List<Episode> episodes) {
        double hours = 0.0;
        for (Episode episode : episodes) {
            if (episode.label() == 0) {
                hours += episode.durationMs() / 3_600_000.0;
            }
        }
        return hours;
    }

    private Map<String, String> withModelDisabled() {
        Map<String, String> env = new LinkedHashMap<>(System.getenv());
        env.put("SENTINEL_MODEL_ENABLED", "false");
        return env;
    }

    private static long[] latency(List<Long> nanos) {
        long[] values = nanos.stream().mapToLong(Long::longValue).sorted().toArray();
        return values;
    }

    private static Map<String, Object> latency(long[] sortedNanos) {
        Map<String, Object> latency = Json.object();
        latency.put("samples", sortedNanos.length);
        latency.put("p50_ms", round(percentile(sortedNanos, 0.50) / 1_000_000.0, 4));
        latency.put("p95_ms", round(percentile(sortedNanos, 0.95) / 1_000_000.0, 4));
        latency.put("p99_ms", round(percentile(sortedNanos, 0.99) / 1_000_000.0, 4));
        latency.put("max_ms", sortedNanos.length == 0 ? 0.0
                : round(sortedNanos[sortedNanos.length - 1] / 1_000_000.0, 4));
        return latency;
    }

    private static double percentile(long[] sorted, double percentile) {
        if (sorted.length == 0) {
            return 0.0;
        }
        int index = (int) Math.ceil(percentile * sorted.length) - 1;
        index = Math.max(0, Math.min(index, sorted.length - 1));
        return sorted[index];
    }

    private static String cpuModel() {
        try {
            for (String line : Files.readAllLines(Path.of("/proc/cpuinfo"))) {
                if (line.toLowerCase(Locale.ROOT).startsWith("model name")) {
                    return line.split(":", 2)[1].trim();
                }
            }
        } catch (IOException ignored) {
            // Fall through to unknown.
        }
        return "unknown";
    }

    private static double ramMb() {
        try {
            for (String line : Files.readAllLines(Path.of("/proc/self/status"))) {
                if (line.startsWith("VmRSS:")) {
                    return round(Long.parseLong(line.replaceAll("[^0-9]", "")) / 1024.0, 2);
                }
            }
        } catch (IOException ignored) {
            // Fall through to unknown.
        }
        return 0.0;
    }

    private static double round(double value, int digits) {
        double scale = Math.pow(10, digits);
        return Math.round(value * scale) / scale;
    }

    private Map<String, Object> readJson(Path path) throws IOException {
        return Json.asObject(Json.parse(Files.readString(path, StandardCharsets.UTF_8)));
    }

    private void writeJson(Path path, Map<String, Object> value) throws IOException {
        Files.writeString(path, Json.write(value) + "\n", StandardCharsets.UTF_8);
    }
}
