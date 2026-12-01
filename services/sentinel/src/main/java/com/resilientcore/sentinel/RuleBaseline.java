package com.resilientcore.sentinel;

/**
 * Rolling-rate rule baseline: fires when the short-window turnover velocity exceeds the session
 * median by the frozen multiplier, the utilization moved by the frozen number of basis points and
 * enough distinct taker orders arrived. It is the fallback signal when the model is disabled.
 */
final class RuleBaseline {
    private final Features.Thresholds thresholds;

    RuleBaseline(Features.Thresholds thresholds) {
        this.thresholds = thresholds;
    }

    boolean fire(FeatureSnapshot features) {
        boolean rateCondition = thresholds.ruleMinTurnoverRateCentsPerSec() > 0
                ? features.turnoverRateCentsPerSec() >= thresholds.ruleMinTurnoverRateCentsPerSec()
                : features.turnoverRateRatio() >= thresholds.ruleRateMultiplier();
        return rateCondition
                && features.utilizationChangeBps() >= thresholds.ruleUtilizationChangeBps()
                && features.distinctOrders() >= thresholds.ruleMinDistinctOrders();
    }
}
