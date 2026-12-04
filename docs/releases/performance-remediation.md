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


## Certification-grade measurement tooling and corrected baseline

The measurement method is now split into a schedule-driven generator and an independent grader so
that a capacity miss cannot hide behind an arrival-rate miss:

- `tests/certify` (Java) schedules arrivals on a monotonic clock independently of reply latency and
  dispatches them asynchronously with a bounded in-flight window. It records the scheduled and send
  times, separates warm-up from measured cohorts, classifies every attempt (accepted, rejected,
  duplicate, conflict, capacity rejection, deadline, transport failure) and re-resolves transport
  failures against the durable journal. It reports separate sent and unique-accepted rates, durable
  reply and send-lag histograms, per-second accepted counts, error codes and generator CPU.
- `tests/certification/grader.py` grades every measured window on its own denominators. Missing
  instruments and empty histograms are `BLOCKED`, measured misses are `FAIL`, and one failed
  repetition fails the bundle. Boundary checks are strict (a value equal to a limit fails). Negative
  grader vectors cover empty samples, missing instruments, warm-up-only archives, capacity
  rejections, missing commands, boundary equality and failed repetitions.
- `scripts/certify.py` starts a fresh disposable namespace for every repetition, resets the engine
  timing histograms, runs the generator and archives the raw run files, host record and grading
  result under `runs/certify-<run-id>/` (with a `runs/latest-certify` pointer). It also runs the
  normal profile and forced-failover trials with RTO and journal-authoritative RPO measurement.

### Corrected baseline (quick profile, declared host, kernel 6.8.0, 8 vCPU, 16 GB)

The quick profile demonstrates grading semantics rather than capacity certification:

| Measurement | Observed | Grading |
| --- | --- | --- |
| Steady accepted rate (3 repetitions) | 120, 120, 119 placements/s at 120/s offered | `FAIL` vs 5,000/s |
| Durable-reply p99 | 1.01-1.03 s | `FAIL` vs 10 ms |
| Engine matching p99 | 485 us | `PASS` vs 5 ms |
| Missing commands / capacity rejections | 0 / 0 | `PASS` |
| Gateway-to-Kafka acknowledgement | instrument not yet wired | `BLOCKED` |
| Report freshness | not yet measured | `BLOCKED` |
| Process failover | RTO 7.6 s, RPO 0 | `FAIL` vs 3 s, `PASS` RPO |

The bundle verdict is `BLOCKED` because mandatory instruments are still missing, while the observed
capacity and failover misses stay visible as `FAIL`. The blocking throughput gap is the
per-command canonical book hash and per-command transaction; the bounded group-commit work package
(WP03) and the remaining instrumentation (gateway-to-Kafka acknowledgement and report freshness) are
the next slice. No numerical target is claimed yet.

## Bounded durable group commit (WP03 first implementation)

The single writer now commits a bounded batch of commands in one PostgreSQL transaction while every
caller still waits for the committed receipt:

- A bounded queue feeds one writer thread. The batch is limited by `JOURNAL_BATCH_SIZE` (default 512)
  and `JOURNAL_BATCH_DWELL_MICROS` (default 500); the queue is bounded
  (`JOURNAL_QUEUE_CAPACITY`, default 65536) and a full queue is refused explicitly with a retryable
  overload error before any durable acceptance.
- Once per batch the writer locks and fences the book row, verifies the fence sequence/hash against
  the replica (rebuilding from storage on mismatch), copies the book once, applies all commands in
  deterministic order, computes the canonical book hash once, and writes commands, events, outbox
  rows and the fence update in a single transaction. `synchronous_commit` and `fsync` stay enabled.
- Receipts are completed only after a successful commit; the in-memory replica is published before
  any caller observes the receipt. On rollback no receipt is issued and every caller gets a retryable
  failure. Idempotency is resolved in the same transaction (batch lookup grouped per client); a
  duplicate returns the original stored business outcome with duplicate delivery metadata, a
  conflicting reuse returns the conflict outcome, and an intra-batch duplicate resolves to the first
  command's receipt.
- State publication is serialized with leadership reconciliation: a delayed rebuild can no longer
  install an older replica between the fence check and the batch publication. Followers no longer
  rebuild their full history on every leadership tick; they catch up once when they acquire the
  lease. This removed the pathological rebuild storms and the resulting lease churn observed during
  the first batching probes.
- Rollback to per-command mode is a configuration change (`JOURNAL_BATCH_SIZE=1`, dwell 0); no schema
  migration is required.

### Measured effect and remaining gaps (declared host)

Probe runs on the declared host (8 vCPU, 16 GB, kernel 6.8.0, `fsync=on`,
`synchronous_commit=on`, WAL fsync measured at 1.2-1.6 ms):

| Observation | Before batching | After group commit |
| --- | --- | --- |
| Offered/accepted at 1,000 placements/s | ~120 accepted/s | **1,000 accepted/s** (zero deadline, zero missing, zero capacity rejections) |
| Commit (fence + WAL flush) | ~5 ms per command | ~2.2 ms per batch (p50) |
| Canonical hash and book copy | per command | once per batch |
| Journal replay after mixed-rate probes | corrupted by the stale-replica race | **OK** after 73,973 commands, runtime hash equals the fence hash |

The original numerical targets are still not met. At 3,000-5,200/s offered the engine processes a
large fraction of the stream but the client-observed p99 stays in the seconds range while the
server-side phases report only about 100 ms per command; that transport/queueing discrepancy, the
`jsonb_to_recordset` persistence cost (p50 32-64 ms per batch), and per-batch match cost are the next
targets. The concurrent-probe acceptance numbers therefore remain `FAIL`, and no certification run is
claimed. The next checkpoint adds per-phase evidence for the gateway/HTTP path and persistence
tuning, then repeats the scaling curve before the three clean certification runs.


### Designated performance host campaign (capacity goal)

The corrected certification was executed on the designated performance host class: 16 logical cores,
64 GiB RAM, NVMe storage (`os.fsync` p99 0.94 ms), Windows 11 with Docker Desktop, running the three
steady repetitions at the original 5,200 offered placements/s plus normal, burst and failover.

The campaign did **not** meet the original capacity goal and no numerical certificate is claimed for
this host class yet. The run is kept as measured-limits evidence:

| Observation | Steady-1 | Steady-2 | Steady-3 |
| --- | --- | --- | --- |
| Offered placements/s | 5,200 | 5,200 | 5,200 |
| Unique accepted/s (measured window) | 43 | 45 | 63 |
| Durable-reply p99 | 8.36 s | 8.36 s | 11.85 s |
| Missing commands (drained) | 784,623 | 817,825 | 812,146 |
| Measured capacity rejections | 223,827 | 348,213 | 304,753 |
| `UNAVAILABLE` measured | 560,796 | — | — |
| Replay after run | OK | OK | OK |
| Actual steady-run wall time | 2,390 s | — | — |

Normal profile: 67 accepted/s of 2,000 offered/s. Burst profile: 10,000/s offered, sustained drain
stretched to 182 s. Engine diagnostics show batch persistence p50 30 ms and p99 258 ms per batch,
queue wait p50 45 ms rising to p99 262 ms, and a large backlog: the offered rate is far beyond the
throughput the host sustains with the current gateway-admission, batching and PostgreSQL commit path
on the native Windows/Docker host. The run is therefore `BLOCKED`/`FAIL` for the capacity goal, not a
certificate; the client-side overload accounting (admission refusals, deadline and drained-missing
counters) is preserved in the evidence archive.

Consequence: the host-class certificate in ADR 0010 stays valid, while the original 5,000/s capacity
goal for the designated performance host remains open. The next investigation targets the native
Windows/Docker persistence and gateway path (batch size and dwell, PostgreSQL commit settings on the
Docker volume, gateway admission and retry behavior under overload) before another campaign.
