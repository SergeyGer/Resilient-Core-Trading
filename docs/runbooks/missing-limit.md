# Runbook: Missing limit

**Applies to:** v1.0 and later for the limit monitor; the reference-data check applies from v0.1,
where the fixture seeder writes the limit.

A buyer has no usable session limit, so the turnover percentage cannot be computed and the run
cannot receive a verdict.

## Signal(s)

- The monitor emits a data-quality event for the buyer and session.
- The projection reports itself incomplete; the operator view shows turnover without a limit or a
  utilization field marked unknown.
- The run verdict is not PASS and the reason names the incomplete projection or the missing
  reference data.
- Alert records are absent even though fills exist, because there is no limit to cross.

## Read-only diagnostics

`JOURNAL_DSN` is the journal connection of the active profile.

```bash
# 1. What limit is seeded for this buyer and session?
psql "$JOURNAL_DSN" -c "
  SELECT buyer_id, session_id, limit_usd_cents, limit_version
  FROM reference_limit
  WHERE buyer_id = 'B' AND session_id = 'fx1';"

# 2. Which limit version is attached to the book position?
psql "$JOURNAL_DSN" -c "
  SELECT book_id, session_id, limit_version, last_sequence
  FROM journal_book
  WHERE book_id = 'EURUSD' AND session_id = 'fx1';"

# 3. What did the monitor record as incomplete, and from which position? (v1.0 projection)
$CLICKHOUSE_CLIENT --query "
  SELECT session_id, buyer_id, reason, source_position, observed_at
  FROM analytics.data_quality_events
  ORDER BY observed_at DESC
  LIMIT 20;"

# 4. Independent turnover from the journal's canonical trades, without any limit.
psql "$JOURNAL_DSN" -c "
  SELECT count(*) AS unique_executions,
         sum((payload->>'price_ticks')::bigint * (payload->>'quantity_lots')::bigint) AS turnover_cents
  FROM journal_event
  WHERE book_id = 'EURUSD' AND session_id = 'fx1'
    AND event_type = 'TradeExecuted'
    AND payload->>'buyer' = 'B';"

# 5. What is the verdict and why?
make verify RUN_ID=<run-id>; echo "exit=$?"
```

Exit code `2` is BLOCKED: a missing dependency or incomplete evidence, not a violated invariant.

## Supported recovery action

1. Seed the positive limit in USD cents for the buyer before opening the session. The fixture
   seeder writes it to `reference_limit`; a missing limit is not a zero limit, and there is no
   default.
2. Freeze the limit version for the session and carry it on every calculation. The version is
   recorded on the book position and on each alert.
3. Replay the projection from the recorded position. Do not patch turnover or alert rows by hand,
   and do not re-run the trade in an existing namespace.
4. If the reference data was changed during a session, the frozen version remains authoritative
   for that session. Record a new version for a new session; never rewrite a frozen version
   retroactively.

## Proof that recovery succeeded

- `reference_limit` holds one positive row for `(B, fx1)`, and `journal_book.limit_version`
  matches the version cited by the alerts.
- The projection is complete, with no data-quality event for the buyer and session.
- Turnover is 6,600,000 cents over exactly two unique executions.
- Utilization is 8,250 bps against the 8,000,000-cent limit, with the limit version carried on
  the calculation.
- Exactly one 80 % alert, with `limit_version` equal to the frozen version, and zero 100 % alerts.
- `make verify RUN_ID=<run-id>` returns PASS rather than BLOCKED.

## Escalation and rollback

- If the limit is present and frozen, but turnover or utilization still disagrees with the
  independent calculation, stop and escalate as a verification discrepancy. Adding a limit is not
  a fix for a wrong sum.
- Do not insert a limit record with a fabricated version to make the run pass; the manifest and
  the alert identity would then cite a version that never applied to the session.
- If the reference data cannot be restored, keep the run as BLOCKED and preserve the evidence.
  A blocked run is a valid, honest outcome; a passing run with a missing limit is not.
