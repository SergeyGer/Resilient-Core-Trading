# Incident ai01-engine-failure-02 — initial report

- Status: **CONFIDENT**
- Window: 1796206202667 .. 1796206802667 (UTC ms)
- Evidence cutoff: 1796206802667
- As of: 1796207524721
- Cause: **engine_failure** (confidence 0.00)
- Deterministic fallback: False
- Runbook: [docs/runbooks/03-engine-failover.md](../../docs/runbooks/03-engine-failover.md) (revision unknown)
- Model: qwen2.5:7b-instruct

## Hypothesis

The journal reports no ready writer; leadership was lost and a recovery or failover is required.

## Evidence

| Evidence | Type | Timestamp | Summary |
| --- | --- | --- | --- |
| ev|metric_engine_ready|1796206802667 | metric | 1796206802667 | Whether any engine process reports a ready leader (1) or none (0). Latest value 0.000 at 1796206802667. |
| ev|metric_engine_epoch|1796206802667 | metric | 1796206802667 | Write-lease epoch per engine process; a drop or a gap indicates a leadership change. Latest value 0.000 at 1796206802667. |
| ev|metric_journal_writable|1796206802667 | metric | 1796206802667 | Journal availability reported by the engines (1 available, 0 unavailable). Latest value 1.000 at 1796206802667. |
| ev|metric_relay_backlog|1796206802667 | metric | 1796206802667 | Outbox rows waiting for the analytical relay. Latest value 40.000 at 1796206802667. |
| ev|metric_streams_state|1796206802667 | metric | 1796206802667 | Streams job state: 1 RUNNING, 0 not running. Latest value 1.000 at 1796206802667. |
| ev|metric_streams_lag|1796206802667 | metric | 1796206802667 | Analytical consumer lag in records. Latest value 15.000 at 1796206802667. |
| ev|metric_gateway_errors|1796206802667 | metric | 1796206802667 | Gateway rejection rate over five minutes. Latest value 0.800 at 1796206802667. |
| ev|metric_turnover_velocity|1796206802667 | metric | 1796206802667 | Post-trade turnover velocity observed by the limit monitor. Latest value 1000.000 at 1796206802667. |
| ev|log_engine_lease|1796206743984 | log | 1796206743984 | Engine log lines about the write lease. 1 matching lines; latest:  |
| ev|log_no_leader|1796206778984 | log | 1796206778984 | Gateway or client log lines showing a not-leader response. 1 matching lines; latest:  |

## Missing signals

- log_consumer_rebalance
- log_streams_error
- trace_engine_commit

## Queries

- `metric_engine_ready` max(rct_engine_ready) → 121 results
- `metric_engine_epoch` rct_engine_epoch → 121 results
- `metric_journal_writable` min(rct_journal_writable) → 121 results
- `metric_relay_backlog` max(rct_relay_backlog_rows) → 121 results
- `metric_streams_state` max(rct_streams_state) → 121 results
- `metric_streams_lag` max(rct_consumer_lag_records) → 121 results
- `metric_gateway_errors` sum(rate(rct_gateway_rejections_total[5m])) → 121 results
- `metric_turnover_velocity` max(rct_turnover_velocity_cents_per_sec) → 121 results
- `log_engine_lease` {job="rct"} |= "lease" → 1 results
- `log_no_leader` {job="rct"} |= "NOT_LEADER" → 1 results
- `log_streams_error` {job="rct"} |= "StreamsException" → 0 results
- `log_consumer_rebalance` {job="rct"} |= "rebalance" → 0 results
- `trace_engine_commit` { service.name = "engine" && name = "journal.commit" } → 0 results
