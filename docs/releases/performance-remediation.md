# Performance remediation: leadership diagnosis and measurement defects

This page records the first accepted-remediation checkpoint (work package WP01 in issue #21). The
binding acceptance specification requires the measurement methodology to be repaired and the first
cause of the `BLOCKED` / `LEADER` oscillation to be established before bounded durable batching is
implemented.

## Observed failure

The full reference-protocol attempt on the declared host (see
[`reference-host.md`](reference-host.md)) left the journal in a state that could not be replayed.
The preserved evidence in `runs/remediation-baseline/` records:

| Observation | Value |
| --- | --- |
| `journal_command` rows | 19,897 |
| `journal_event` rows | 19,916 |
| `journal_book.last_sequence` | 19,818 |
| `journal_book.last_book_hash` | `a8d1b8fdf442ade8af9226d63a3372588f1d18d5777daa712a06ad85992c34c6` |
| Daemon restart result | `ReplayBlockedException: canonical book hash mismatch after replay at sequence 19818` |
| Earlier occurrence | the same class of mismatch was already recorded at sequence 3074 |

The hash stored in the fence row did not correspond to the event history, so every restart and every
leadership reconciliation raised `ReplayBlockedException`. A process that cannot replay its history
stays `BLOCKED`; the daemons alternated between `BLOCKED` and `LEADER` while no writer could serve
durable receipts. That is the oscillation observed during the full-protocol attempt.

## First cause

The single writer extended the committed history without verifying that the fence row still
described its in-memory replica:

- `JournalEngine.submit` locked the fence row and computed the new sequence from the row, but never
  checked that `row.last_sequence` and `row.last_book_hash` matched the local `lastSequence` and
  `committedHash`. If the namespace was reset, seeded or promoted between two commands, the writer
  could apply a command on a stale book while assigning the next fenced sequence. The committed event
  history and the stored book hash then diverge, and every later replay fails.
- `reconcileFromStorage` published `committed`, `committedHash` and `lastSequence` from the
  leadership thread without synchronising with `submit`, so the maintenance and writer paths could
  publish replica state concurrently.

The maintenance operations exercised by the benchmark prologue (a namespace reset through a separate
engine process while the daemons kept in-memory state) and leadership changes under sustained load
are exactly the situations that expose this gap. A forced-failover experiment without maintenance was
clean, which confirms that the corruption requires the stale-replica window rather than the failover
path alone.

## Fix and verification

`JournalEngine.submit` now verifies the fence row against the replica after locking it; on any
sequence or hash mismatch it rebuilds from storage before extending the history. A writer can no
longer commit a chain that does not match the event history. `reconcileFromStorage` is serialised with
the single writer so the maintenance path cannot publish an older replica after a successful commit.

Adversarial verification (single fresh dataset, no manual stack restart afterwards):

1. Start the v1 stack and a scheduled client load at 3,000 offered placements/s.
2. While the load is running, reset the disposable namespace through a separate engine process.
3. While the load continues, kill the active writer and let the standby promote.
4. After the load, replay the journal and inspect both daemons.

Result: replay `OK` (`last_sequence=1852`, runtime hash equals the canonical hash), the surviving
daemon reports `LEADER`, `ready=true`, `epoch=2`, zero `blocked_transitions`; the load completed with
52.96 accepted placements/s and durable-reply p99 606 ms. The low throughput is the separate
capacity problem addressed by the bounded group-commit work package; the integrity failure is fixed.

## Remaining WP01 deliverables

- Certification-grade arrival generator (schedule-driven, asynchronous, bounded in-flight, separate
  scheduled/sent/unique-accepted rates, per-run histograms).
- Grading command with per-run verdicts and negative grader tests; missing instruments are `BLOCKED`,
  measured misses are `FAIL`.
- Instrumentation boundaries for matching/queue, gateway-to-Kafka outbox acknowledgement, freshness
  and recovery; per-run archives with raw counters and clock bounds.
- Corrected baseline on the declared host (three steady runs, normal, burst) including the first
  documented BLOCKED cause above.
