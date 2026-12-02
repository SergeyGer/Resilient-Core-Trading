package com.resilientcore.streams;

import com.resilientcore.contracts.avro.v1.AlertsV1;
import com.resilientcore.contracts.avro.v1.DataQualityV1;
import com.resilientcore.contracts.avro.v1.ExecutionsCanonicalV1;
import com.resilientcore.contracts.avro.v1.ReferenceLimitsV1;
import com.resilientcore.contracts.avro.v1.TurnoverV1;
import com.resilientcore.domain.Json;
import org.apache.kafka.streams.processor.api.Processor;
import org.apache.kafka.streams.processor.api.ProcessorContext;
import org.apache.kafka.streams.processor.api.Record;
import org.apache.kafka.streams.state.KeyValueStore;
import org.apache.kafka.streams.state.ValueAndTimestamp;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * Post-trade limit monitor.
 *
 * <p>Accumulates gross buy-side notional per session and buyer, applies the frozen limit version
 * from the reference global table and emits each threshold notification once, in ascending order,
 * when the documented crossing rule is satisfied. An absent limit produces a deterministic
 * data-quality event that blocks the run verdict.</p>
 */
final class TurnoverTransformer implements Processor<String, ExecutionsCanonicalV1, String, MonitorResult> {
    static final String STATE_STORE = "turnover-state";
    static final String LIMITS_STORE = "limits-store";

    private ProcessorContext<String, MonitorResult> context;
    private KeyValueStore<String, String> state;
    private KeyValueStore<String, ValueAndTimestamp<ReferenceLimitsV1>> limits;

    @Override
    public void init(ProcessorContext<String, MonitorResult> processorContext) {
        this.context = processorContext;
        this.state = processorContext.getStateStore(STATE_STORE);
        // Global tables are timestamped stores in the Kafka Streams processor API.
        this.limits = processorContext.getStateStore(LIMITS_STORE);
    }

    @Override
    public void process(Record<String, ExecutionsCanonicalV1> record) {
        ExecutionsCanonicalV1 fill = record.value();
        context.forward(new Record<>(monitoredKey(fill), monitor(fill), record.timestamp()));
    }

    private String monitoredKey(ExecutionsCanonicalV1 fill) {
        return fill.getSessionId() + "|" + fill.getBuyerId();
    }

    private MonitorResult monitor(ExecutionsCanonicalV1 fill) {
        String sessionId = fill.getSessionId().toString();
        String buyerId = fill.getBuyerId().toString();
        String aggregateKey = sessionId + "|" + buyerId;
        Aggregate aggregate = read(aggregateKey);
        ValueAndTimestamp<ReferenceLimitsV1> timestamped = limits.get(aggregateKey);
        ReferenceLimitsV1 limit = timestamped == null ? null : timestamped.value();
        if (limit == null) {
            StreamsStats.MISSING_LIMITS.incrementAndGet();
            DataQualityV1 event = DataQualityV1.newBuilder()
                    .setSchemaVersion(1)
                    .setEventId("data-quality|missing-limit|" + aggregateKey)
                    .setBookId(fill.getBookId())
                    .setSessionId(fill.getSessionId())
                    .setBuyerId(buyerId)
                    .setKind("MISSING_LIMIT")
                    .setDetail("no positive limit is seeded for session " + sessionId + " and buyer " + buyerId)
                    .setExecutionId(fill.getExecutionId())
                    .setObservedAtEpochMs(System.currentTimeMillis())
                    .build();
            return MonitorResult.dataQuality(event);
        }
        long limitCents = limit.getLimitUsdCents();
        long limitVersion = limit.getLimitVersion();
        long previous = aggregate.turnoverUsdCents();
        long current = Math.addExact(previous, fill.getNotionalUsdCents());
        List<AlertsV1> alerts = new ArrayList<>();
        long[] thresholds = {80L, 100L};
        boolean[] emitted = {aggregate.emitted80(), aggregate.emitted100()};
        for (int index = 0; index < thresholds.length; index++) {
            long threshold = thresholds[index];
            boolean crossed = 100L * previous < threshold * limitCents
                    && 100L * current >= threshold * limitCents;
            if (crossed && !emitted[index]) {
                emitted[index] = true;
                alerts.add(AlertsV1.newBuilder()
                        .setSchemaVersion(1)
                        .setAlertId("alert|" + aggregateKey + "|" + threshold)
                        .setBookId(fill.getBookId())
                        .setSessionId(fill.getSessionId())
                        .setBuyerId(buyerId)
                        .setThresholdPercent(threshold)
                        .setLimitVersion(limitVersion)
                        .setLimitUsdCents(limitCents)
                        .setTurnoverUsdCents(current)
                        .setTriggerExecutionId(fill.getExecutionId())
                        .setCommandSequence(fill.getCommandSeq())
                        .build());
                StreamsStats.ALERTS.incrementAndGet();
            }
        }
        long utilizationBps = limitCents <= 0 ? 0L : (current * 10_000L) / limitCents;
        TurnoverV1 turnover = TurnoverV1.newBuilder()
                .setSchemaVersion(1)
                .setBookId(fill.getBookId())
                .setSessionId(fill.getSessionId())
                .setBuyerId(buyerId)
                .setLimitVersion(limitVersion)
                .setLimitUsdCents(limitCents)
                .setTurnoverUsdCents(current)
                .setUtilizationBps(utilizationBps)
                .setLastExecutionId(fill.getExecutionId())
                .setCommandSequence(fill.getCommandSeq())
                .build();
        write(aggregateKey, new Aggregate(current, fill.getExecutionId().toString(),
                fill.getCommandSeq(), emitted[0], emitted[1]));
        return MonitorResult.of(turnover, alerts);
    }

    private Aggregate read(String key) {
        String stored = state.get(key);
        if (stored == null) {
            return new Aggregate(0L, "", 0L, false, false);
        }
        Map<String, Object> value = Json.asObject(Json.parse(stored));
        return new Aggregate(Json.asLong(value.get("turnover_usd_cents")),
                Json.stringOrNull(value.get("last_execution_id")),
                Json.asLong(value.get("command_sequence")),
                Boolean.TRUE.equals(value.get("emitted_80")),
                Boolean.TRUE.equals(value.get("emitted_100")));
    }

    private void write(String key, Aggregate aggregate) {
        Map<String, Object> value = Json.object();
        value.put("turnover_usd_cents", aggregate.turnoverUsdCents());
        value.put("last_execution_id", aggregate.lastExecutionId());
        value.put("command_sequence", aggregate.commandSequence());
        value.put("emitted_80", aggregate.emitted80());
        value.put("emitted_100", aggregate.emitted100());
        state.put(key, Json.write(value));
    }

    @Override
    public void close() {
        // Nothing to close.
    }

    private record Aggregate(long turnoverUsdCents, String lastExecutionId, long commandSequence,
                             boolean emitted80, boolean emitted100) {
    }
}
