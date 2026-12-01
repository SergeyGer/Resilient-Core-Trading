# Runbook: Corrupt snapshot

**Applies to:** v0.1 and later.

A snapshot failed verification, or the committed history cannot be proven from the available
snapshots and suffix. Recovery must not start on an unproven state.

## Signal(s)

- Startup or verification reports a snapshot checksum mismatch or a canonical book hash mismatch.
- Readiness is blocked and names the first failing sequence.
- `engine replay` reports `BLOCKED` and exits `2`.
- Verification exits `2` (BLOCKED) with an incomplete evidence reason.
- The F10 drill is open: the latest snapshot was damaged, or an unrecoverable journal gap exists
  on a disposable copy.

## Read-only diagnostics

`JOURNAL_DSN` and `ENGINE` are defined as in the lost-client-reply runbook. The engine writes an
export directory; verification reads it, never the engine internals.

```bash
# 1. Ask the engine to verify replay and read the exit code.
$ENGINE replay --book EURUSD --session fx1; echo "exit=$?"

# 2. Read the evidence of record for the run.
$ENGINE export --out <export-dir> --book EURUSD --session fx1
cat <export-dir>/snapshots.jsonl

# 3. Recompute the hash of the exported canonical state, byte for byte.
python3 -c "import hashlib,pathlib;print(hashlib.sha256(pathlib.Path('<export-dir>/state.json').read_bytes()).hexdigest())"
cat <export-dir>/book_hash.txt

# 4. What snapshots does the journal hold, newest first?
psql "$JOURNAL_DSN" -c "
  SELECT snapshot_seq, checksum, canonical_hash
  FROM journal_snapshot
  WHERE book_id = 'EURUSD' AND session_id = 'fx1'
  ORDER BY snapshot_seq DESC
  LIMIT 5;"

# 5. Is the committed suffix contiguous?
psql "$JOURNAL_DSN" -c "
  SELECT g.seq AS missing_sequence
  FROM generate_series(
         1,
         (SELECT max(command_seq) FROM journal_command
          WHERE book_id = 'EURUSD' AND session_id = 'fx1')
       ) AS g(seq)
  LEFT JOIN journal_command c
         ON c.command_seq = g.seq
        AND c.book_id = 'EURUSD'
        AND c.session_id = 'fx1'
  WHERE c.command_seq IS NULL;"
```

A hash mismatch is a fact, not a formatting problem. Do not reformat the document to make the
hash match.

## Supported recovery action

1. Do not start from the damaged snapshot. Identify the newest snapshot that verifies, and let
   recovery use that predecessor and apply the committed suffix in order.
2. If the newest snapshot is corrupt but a predecessor is valid, the supported path is the
   automatic fallback: restart recovery and confirm from the output that the predecessor was
   chosen and the suffix was applied.
3. If there is no valid predecessor, or if the suffix contains a genuine gap, do not start the
   engine. Preserve the volume, the snapshot rows and the export, and escalate. A gap in the only
   recoverable history is an unrecoverable-history condition.
4. Test the gap behaviour only on a disposable copy of the volume, never on the release dataset.

Do not delete snapshot rows, recompute a stored checksum, or restore a journal prefix by hand.

## Proof that recovery succeeded

- `engine replay` returns ready, having chosen a verified snapshot and applied the committed
  suffix, and exits `0`.
- The recovered canonical book hash equals the reference hash for the fixture; on a test copy it
  also equals the hash from a full replay.
- Fills and quantities match: `fx1/3/1` and `fx1/3/2` at 300 lots each, S2 resting at 400 lots,
  turnover 6,600,000 cents.
- The verifier returns 0 over the export, and the evidence names no first failing sequence.
- On a disposable copy with a genuine gap, readiness stays blocked, the exit code is `2` and the
  first missing sequence is reported — that is the passing behaviour for that trial.

## Escalation and rollback

- If no valid snapshot exists and full replay also fails to produce the reference hash, escalate
  as an integrity failure. Do not publish the run, and do not certify the release on that
  evidence.
- Restoring a volume from backup is a separate, recorded operation that must preserve the damaged
  evidence first. It is not a rollback of the decision to verify snapshots.
- Any change to the snapshot format or to the verification rule needs a new ADR; a corrupt
  snapshot is never a reason to weaken the check.
