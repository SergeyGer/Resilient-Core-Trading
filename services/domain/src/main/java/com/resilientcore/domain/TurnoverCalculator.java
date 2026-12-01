package com.resilientcore.domain;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Post-trade buyer turnover and threshold alerts from canonical fills.
 *
 * <p>The monitor measures gross executed buy-side notional in USD cents for one buyer and one
 * session. Crossing threshold T happens when {@code 100 * previous < T * limit} and
 * {@code 100 * current >= T * limit}. Each threshold is emitted once per buyer and session, in
 * ascending order if one fill crosses both. Sells and cancellations do not change the total.</p>
 */
public final class TurnoverCalculator {
    private TurnoverCalculator() {
    }

    public static Result compute(
            List<Fill> canonicalFills,
            String buyerId,
            String sessionId,
            long limitUsdCents,
            long limitVersion,
            long initialTurnoverUsdCents) {
        if (limitUsdCents <= 0) {
            throw new IllegalArgumentException("limit must be positive");
        }
        long turnover = initialTurnoverUsdCents;
        List<Alert> alerts = new ArrayList<>();
        for (Fill fill : canonicalFills) {
            if (!fill.buyerId().equals(buyerId)) {
                continue;
            }
            long previous = turnover;
            long contribution = fill.notionalUsdCents();
            turnover = Math.addExact(turnover, contribution);
            for (long threshold : new long[] {80L, 100L}) {
                boolean crossed = Math.multiplyExact(100L, previous) < Math.multiplyExact(threshold, limitUsdCents)
                        && Math.multiplyExact(100L, turnover) >= Math.multiplyExact(threshold, limitUsdCents);
                if (crossed) {
                    alerts.add(new Alert(buyerId, sessionId, threshold, turnover, limitUsdCents,
                            limitVersion, fill.executionId(), fill.takerSequence()));
                }
            }
        }
        long utilizationBps = Units.utilizationBps(turnover, limitUsdCents);
        return new Result(turnover, utilizationBps, List.copyOf(alerts));
    }

    public record Result(long turnoverUsdCents, long utilizationBps, List<Alert> alerts) {
    }

    public record Alert(
            String buyerId,
            String sessionId,
            long thresholdPercent,
            long turnoverUsdCents,
            long limitUsdCents,
            long limitVersion,
            String triggerExecutionId,
            long commandSequence) {

        public Map<String, Object> toJsonMap() {
            Map<String, Object> map = new LinkedHashMap<>();
            map.put("buyer_id", buyerId);
            map.put("session_id", sessionId);
            map.put("threshold_percent", thresholdPercent);
            map.put("turnover_usd_cents", turnoverUsdCents);
            map.put("limit_usd_cents", limitUsdCents);
            map.put("limit_version", limitVersion);
            map.put("trigger_execution_id", triggerExecutionId);
            map.put("command_sequence", commandSequence);
            return map;
        }
    }
}
