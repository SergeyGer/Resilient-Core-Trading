# Runbook: Stopped relay

**Applies to:** v1.0 and later (the outbox relay ships with v1.0; the outbox table exists from
v0.1 so publication can be added without a breaking migration).

The journal is committing, but committed events are not reaching Kafka. Trading is unaffected;
analytics and the limit monitor are stale.

## Signal(s)

- Outbox age grows and the pending count does not drain.
- `executions.raw.v1` receives no new records, and Kafka lag for the stream job grows.
- The relay process is absent, crash-looping or repeatedly logging broker errors.
- The sink watermark stops advancing and the operator numbers show a stale source position.
- The F06 drill window is open: the relay was stopped before publishing, or stopped after broker
  acknowledgement and before the cursor was recorded.

## Read-only diagnostics

`JOURNAL_DSN` is the journal connection of the active profile. For v0.1 the relay is not yet
running, so the outbox is expected to accumulate; the query is the same one the v1.0 relay uses.

```bash
# 1. Backlog size and age, in committed order.
psql "$JOURNAL_DSN" -c "
  SELECT count(*)                     AS pending,
         min(command_seq)             AS first_pending,
         max(command_seq)             AS last_pending,
         now() - min(created_at)      AS oldest_age
  FROM journal_outbox
  WHERE published_at IS NULL;"

# 2. How far has publication got? The highest published record is the relay position.
psql "$JOURNAL_DSN" -c "
  SELECT max(command_seq) AS last_published_seq, count(*) AS published_records
  FROM journal_outbox
  WHERE published_at IS NOT NULL;"

# 3. Is the relay alive, and what is it saying?
docker ps -a --format '{{.Names}} {{.Status}}' | grep -i relay
docker logs <relay-container> --tail 200

# 4. Is the broker and the topic reachable?
kafka-topics.sh --bootstrap-server <broker> --describe --topic executions.raw.v1
kafka-get-offsets.sh --bootstrap-server <broker> --topic executions.raw.v1

# 5. Disk headroom against the documented high-water mark.
docker system df
df -h /var/lib/docker
```

## Supported recovery action

1. Fix the cause before restarting: broker availability, credentials, disk pressure. If the disk
   high-water mark is reached, free space first; the relay must not drop backlog to catch up.
2. Restart the relay. It resumes from its committed cursor and retries the next record; it does
   not reset the cursor and it does not skip records.
3. Keep exactly one active relay per book. Stop any duplicate before restarting.
4. Do not delete outbox rows, and do not set `published_at` by hand. A duplicate publication
   caused by a crash between broker acknowledgement and cursor persistence is expected and is
   handled by business deduplication, not by cursor surgery.

## Proof that recovery succeeded

- The pending count drains to zero and outbox age returns to its baseline.
- The highest published `command_seq` reaches the last committed sequence of the run.
- `executions.canonical.v1` still contains exactly two logical executions for `fx1`; the raw
  stream may contain three records, with the duplicate at a new offset.
- Buyer turnover remains 6,600,000 cents, with one 80 % alert and zero 100 % alerts.
- The end marker is present and `make verify RUN_ID=<run-id>` returns PASS.

## Escalation and rollback

- If the backlog does not drain after a restart, or if the canonical stream acquires a third
  logical execution, stop and escalate. That is a deduplication or identity failure, not a relay
  availability problem, and it blocks certification.
- Never rewind the cursor to "replay" a run. A rebuild is a separate, documented procedure into
  fresh analytical tables.
- If the broker is unavailable for longer than the retained disk budget, stop treating the
  condition as temporary: preserve the outbox, record the backlog and treat the run as BLOCKED.
