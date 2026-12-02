# Incident ai01-stalled-analytics-consumer-03 — initial report

- Status: **CONFIDENT**
- Window: 1796206329601 .. 1796206929601 (UTC ms)
- Evidence cutoff: 1796206929601
- As of: 1796207652631
- Cause: **stalled_analytics_consumer** (confidence 0.80)
- Deterministic fallback: False
- Runbook: [docs/runbooks/04-analytics-backlog.md](../../docs/runbooks/04-analytics-backlog.md) (revision unknown)
- Model: qwen2.5:7b-instruct

## Hypothesis

The analytical consumer stopped making progress while the journal stayed available; the analytics job needs restart.

## Evidence

| Evidence | Type | Timestamp | Summary |
| --- | --- | --- | --- |
| ev|metric_engine_ready|1796206929601 | metric | 1796206929601 | Whether any engine process reports a ready leader (1) or none (0). Latest value 1.000 at 1796206929601. |
| ev|metric_engine_epoch|1796206929601 | metric | 1796206929601 | Write-lease epoch per engine process; a drop or a gap indicates a leadership change. Latest value 2.000 at 1796206929601. |
| ev|metric_journal_writable|1796206929601 | metric | 1796206929601 | Journal availability reported by the engines (1 available, 0 unavailable). Latest value 1.000 at 1796206929601. |
| ev|metric_relay_backlog|1796206929601 | metric | 1796206929601 | Outbox rows waiting for the analytical relay. Latest value 800.000 at 1796206929601. |
| ev|metric_streams_state|1796206929601 | metric | 1796206929601 | Streams job state: 1 RUNNING, 0 not running. Latest value 0.000 at 1796206929601. |
| ev|metric_streams_lag|1796206929601 | metric | 1796206929601 | Analytical consumer lag in records. Latest value 25000.000 at 1796206929601. |
| ev|metric_gateway_errors|1796206929601 | metric | 1796206929601 | Gateway rejection rate over five minutes. Latest value 1.090 at 1796206929601. |
| ev|metric_turnover_velocity|1796206929601 | metric | 1796206929601 | Post-trade turnover velocity observed by the limit monitor. Latest value 1000.000 at 1796206929601. |
| ev|log_streams_error|1796206899601 | log | 1796206899601 | Analytics streams exceptions. 1 matching lines; latest:  |
| ev|log_consumer_rebalance|1796206919601 | log | 1796206919601 | Consumer group rebalance log lines. 1 matching lines; latest:  |

## Missing signals

- log_engine_lease
- log_no_leader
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
- `log_engine_lease` {job="rct"} |= "lease" → 0 results
- `log_no_leader` {job="rct"} |= "NOT_LEADER" → 0 results
- `log_streams_error` {job="rct"} |= "StreamsException" → 1 results
- `log_consumer_rebalance` {job="rct"} |= "rebalance" → 1 results
- `trace_engine_commit` { service.name = "engine" && name = "journal.commit" } → 0 results
