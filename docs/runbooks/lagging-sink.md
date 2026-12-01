# Runbook: Lagging sink

**Applies to:** v1.0 and later (Kafka Connect and the ClickHouse projection).

Kafka holds the executions, but the ClickHouse projection is behind the stream. The numbers on
the operator screen are stale, not necessarily wrong.

## Signal(s)

- The sink watermark lags the topic end offsets and does not close.
- Report freshness shows unknown or stale, with the last successful timestamp.
- The connector or one of its tasks reports `FAILED` or `RESTARTING` in Kafka Connect.
- The limit monitor has not processed the declared cut, so the run waits and then reports an
  incomplete projection.
- F07 is being exercised: the sink was stopped after insertion but before the offset advanced.

## Read-only diagnostics

Names below follow the v1 profile configuration; the authoritative mapping is
`deploy/compose`. `CLICKHOUSE_CLIENT` is the client invocation of the active profile.

```bash
# 1. Connector and task state.
curl -s http://<connect-host>:8083/connectors/<connector-name>/status

# 2. Topic end offsets versus the last committed source position.
kafka-get-offsets.sh --bootstrap-server <broker> --topic executions.canonical.v1
$CLICKHOUSE_CLIENT --query "
  SELECT max(source_offset) AS projected_offset,
         max(ingested_at)  AS last_ingest
  FROM analytics.executions_canonical;"

# 3. Are duplicates already present, or only delayed?
$CLICKHOUSE_CLIENT --query "
  SELECT execution_id, count() AS rows
  FROM analytics.executions_canonical
  GROUP BY execution_id
  HAVING rows > 1;"

# 4. Is the deduplication window and table engine the tested configuration?
curl -s http://<connect-host>:8083/connectors/<connector-name>/config
$CLICKHOUSE_CLIENT --query "SHOW CREATE TABLE analytics.executions_canonical;"

# 5. What does the sink log say about offsets and retries?
docker logs <connect-container> --tail 200 | grep -Ei 'offset|retry|error'
```

## Supported recovery action

1. Restart the connector task, not the tables. The connector resumes from its committed offset;
   the tested restart case is a stop after insertion and before the offset advances, and the same
   business fills must survive it.
2. Confirm the pinned connector version, the exactly-once settings, the table engine and the
   deduplication window are unchanged from the recorded working configuration. Do not "fix"
   lagging by widening the deduplication window.
3. Let the projection catch up to the cut and wait for the finite timeout. Do not declare a run
   complete on partial data.
4. If a table was rebuilt, run the documented rebuild into fresh tables. Never truncate the
   evidence table in place.

## Proof that recovery succeeded

- The connector and its task report `RUNNING`, and the projected offset reaches the topic end
  offset for the cut.
- `executions.canonical.v1` contributes exactly two rows for `fx1`, and the duplicate query
  returns no rows.
- Buyer turnover is 6,600,000 cents, utilization is 8,250 bps, one 80 % alert and zero 100 %
  alerts.
- The end marker is present and `make verify RUN_ID=<run-id>` returns PASS.

## Escalation and rollback

- If the projection reaches the offsets but the money differs, stop. That is a data or
  deduplication failure, not lag; preserve the table, the connector configuration and the offset
  positions, and block certification.
- Never truncate ClickHouse tables, restart the broker or reset consumer group offsets to force a
  catch-up. A second record at a new offset is handled by business deduplication; a manual offset
  reset hides whether that works.
- If the connector cannot be pinned to its tested configuration, treat the run as BLOCKED rather
  than publishing numbers from an untested sink.
