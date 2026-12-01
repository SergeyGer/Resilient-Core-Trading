# Runbook: Stale writer

**Applies to:** v0.2 and later (fenced leadership with two engine processes).

A process that no longer owns the book is still running and may still try to write.

## Signal(s)

- An engine log reports a rejected write with a stale epoch or a lost lease.
- Two engine processes claim to be the writer, or the readiness output of the old process still
  reports leader readiness after promotion.
- The operator view shows an active epoch that differs from the epoch the old process reports.
- F05 evidence is being collected: old writer paused, standby promoted, old writer resumed.
- The gateway reports repeated leader changes or cyclic discovery retries.

## Read-only diagnostics

Each engine process takes its identity and lease from `ENGINE_OWNER` and `LEASE_SECONDS`.
`JOURNAL_DSN` and `ENGINE` are defined as in the lost-client-reply runbook.

```bash
# 1. The single source of truth for ownership.
psql "$JOURNAL_DSN" -c "
  SELECT owner, epoch, lease_expiry, last_sequence, last_book_hash
  FROM journal_book
  WHERE book_id = 'EURUSD' AND session_id = 'fx1';"

# 2. Which engine processes are alive, and what do they report?
docker ps --format '{{.ID}} {{.Names}} {{.Status}}' | grep -E 'engine|writer'
$ENGINE view --book EURUSD --session fx1

# 3. What is the old process claiming right now? Read its output; do not restart it.
docker logs <old-engine-container> --tail 200 | grep -Ei 'epoch|lease|owner|stale'

# 4. Are commits still landing, and is the sequence contiguous?
psql "$JOURNAL_DSN" -c "
  SELECT count(*) AS commands, min(command_seq) AS first_seq, max(command_seq) AS last_seq
  FROM journal_command
  WHERE book_id = 'EURUSD' AND session_id = 'fx1';"

# 5. Any lock waits that suggest a writer is blocked, not absent?
psql "$JOURNAL_DSN" -c "
  SELECT pid, state, wait_event_type, wait_event, xact_start
  FROM pg_stat_activity
  WHERE datname = current_database() AND state <> 'idle';"
```

Never update `journal_book` by hand, and never clear a lease to "unstick" a writer.

## Supported recovery action

1. Stop the stale process. It must rejoin as a reader; it is not allowed to write again in that
   epoch.
2. Let the lease expire naturally if the owner is dead. The standby reacquires ownership with a
   fresh, higher epoch.
3. Confirm that the gateway points at the current owner and retries discovery on a leader change
   with a bounded backoff and the original command IDs.
4. If the stale process is the only process that can serve, do not promote by editing the row.
   Start a fresh engine process with its own `ENGINE_OWNER` and let normal acquisition decide.

A promoted writer must catch up through the locked commit boundary before it serves new writes. If
it is serving before its watermark is current, that is a defect: stop it and escalate.

## Proof that recovery succeeded

- One writer accepts commands; the other process reports not-ready and reads only.
- A write attempt from the stale epoch is rejected at storage and leaves no rows.
- Command sequences are contiguous and no sequence was reused across epochs.
- Every command ID acknowledged before the stop is present after promotion (RPO = 0).
- `make verify RUN_ID=<run-id>` returns PASS, and the book hash matches the reference.
- The audit shows the epoch increased and the owner changed once, not repeatedly.

## Escalation and rollback

- If two processes commit under different epochs, fencing failed. Stop both writers, preserve the
  export, the PostgreSQL logs and the fault timeline, and escalate as an integrity incident. A
  fencing defect requires a new ADR before the release can proceed.
- Do not roll back the epoch or restore an older book position to hide the duplicate write.
- If the old process cannot be stopped, isolate it from the journal network path and treat the run
  as failed evidence.
