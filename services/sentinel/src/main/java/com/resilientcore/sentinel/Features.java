package com.resilientcore.sentinel;

import com.resilientcore.domain.Json;

import java.util.Map;

/** Feature definition and the frozen thresholds of one Sentinel model version. */
public final class Features {
    public static final String FEATURE_VERSION = "sentinel-features-v1";
    public static final String MODEL_VERSION = "hst-ensemble-v1";

    /** Order of the feature vector; versioned together with the frozen model thresholds. */
    public static final String[] NAMES = {
            "turnover_rate_ratio",     // log-scaled short-window velocity versus the session median
            "distinct_orders_30s",     // distinct taker orders in the 30 second window, scaled by 15
            "utilization_change",      // absolute utilization change in basis points, scaled by 2000
            "split_order_score",       // distinct orders per fill over 30 seconds
            "inter_arrival_ratio",     // log-scaled arrival-rate acceleration
            "size_uniformity",         // uniformity of recent fill sizes
            "small_order_ratio",       // fraction of recent fills with lot sizes <= 12
            "large_order_ratio",       // fraction of recent fills with lot sizes >= 150
    };
    public static final int DIMENSIONS = NAMES.length;

    private Features() {
    }

    public static double[] vector(double turnoverRateRatio, int distinctOrders30s,
                                  long utilizationChangeBps, double splitOrderScore,
                                  double interArrivalRatio, double sizeUniformity,
                                  double smallOrderRatio, double largeOrderRatio) {
        return new double[]{
                clamp01(Math.log1p(Math.max(0.0, turnoverRateRatio)) / Math.log(21.0)),
                clamp01(distinctOrders30s / 15.0),
                clamp01(Math.abs(utilizationChangeBps) / 2000.0),
                clamp01(splitOrderScore),
                clamp01(Math.log1p(Math.max(0.0, interArrivalRatio)) / Math.log(21.0)),
                clamp01(sizeUniformity),
                clamp01(smallOrderRatio),
                clamp01(largeOrderRatio),
        };
    }

    public static double clamp01(double value) {
        if (Double.isNaN(value) || Double.isInfinite(value)) {
            return 0.0;
        }
        return Math.max(0.0, Math.min(1.0, value));
    }

    /** Frozen decision thresholds. Written by calibration before the holdout is evaluated. */
    public record Thresholds(double modelThreshold, double ruleRateMultiplier,
                             long ruleUtilizationChangeBps, int ruleMinDistinctOrders,
                             long ruleMinTurnoverRateCentsPerSec) {
        public static Thresholds defaults() {
            return new Thresholds(0.55, 4.0, 400L, 5, 0L);
        }

        public Map<String, Object> toMap() {
            Map<String, Object> map = Json.object();
            map.put("model_threshold", modelThreshold);
            map.put("rule_rate_multiplier", ruleRateMultiplier);
            map.put("rule_utilization_change_bps", ruleUtilizationChangeBps);
            map.put("rule_min_distinct_orders", ruleMinDistinctOrders);
            map.put("rule_min_turnover_rate_cents_per_sec", ruleMinTurnoverRateCentsPerSec);
            return map;
        }

        public static Thresholds fromJson(Map<String, Object> json) {
            if (json == null) {
                return defaults();
            }
            return new Thresholds(
                    toDouble(json.get("model_threshold"), 0.55),
                    toDouble(json.get("rule_rate_multiplier"), 4.0),
                    (long) toDouble(json.get("rule_utilization_change_bps"), 400.0),
                    (int) toDouble(json.get("rule_min_distinct_orders"), 5.0),
                    (long) toDouble(json.get("rule_min_turnover_rate_cents_per_sec"), 0.0));
        }

        private static double toDouble(Object value, double fallback) {
            if (value instanceof Number number) {
                return number.doubleValue();
            }
            if (value instanceof String text) {
                try {
                    return Double.parseDouble(text);
                } catch (NumberFormatException ignored) {
                    return fallback;
                }
            }
            return fallback;
        }
    }
}
