# Incident ai01-ambiguous-alarm-02 — initial report

- Status: **INSUFFICIENT_EVIDENCE**
- Window: 1796206394095 .. 1796206994095 (UTC ms)
- Evidence cutoff: 1796206994095
- As of: 1796207716580
- Cause: **ambiguous_alarm** (confidence 0.00)
- Deterministic fallback: False
- Runbook: [docs/runbooks/07-rollback-and-recovery.md](../../docs/runbooks/07-rollback-and-recovery.md) (revision unknown)
- Model: qwen2.5:7b-instruct

## Hypothesis

Signals are mixed without a dominant failure signature; the alarm is ambiguous and needs manual investigation.

## Evidence

| Evidence | Type | Timestamp | Summary |
| --- | --- | --- | --- |
| ev|metric_relay_backlog|1796206994095 | metric | 1796206994095 | Outbox rows waiting for the analytical relay. Latest value 3.000 at 1796206994095. |
| ev|metric_gateway_errors|1796206994095 | metric | 1796206994095 | Gateway rejection rate over five minutes. Latest value 0.017 at 1796206994095. |

## Missing signals

- log_consumer_rebalance
- log_engine_lease
- log_no_leader
- log_streams_error
- metric_engine_epoch
- metric_engine_ready
- metric_journal_writable
- metric_streams_lag
- metric_streams_state
- metric_turnover_velocity
- trace_engine_commit

## Queries

- `metric_engine_ready` max(rct_engine_ready) → 0 results
- `metric_engine_epoch` rct_engine_epoch → 0 results
- `metric_journal_writable` min(rct_journal_writable) → 0 results
- `metric_relay_backlog` max(rct_relay_backlog_rows) → 121 results
- `metric_streams_state` max(rct_streams_state) → 0 results
- `metric_streams_lag` max(rct_consumer_lag_records) → 0 results
- `metric_gateway_errors` sum(rate(rct_gateway_rejections_total[5m])) → 121 results
- `metric_turnover_velocity` max(rct_turnover_velocity_cents_per_sec) → 0 results
- `log_engine_lease` {job="rct"} |= "lease" → 0 results
- `log_no_leader` {job="rct"} |= "NOT_LEADER" → 0 results
- `log_streams_error` {job="rct"} |= "StreamsException" → 0 results
- `log_consumer_rebalance` {job="rct"} |= "rebalance" → 0 results
- `trace_engine_commit` { service.name = "engine" && name = "journal.commit" } → 0 results
