# ADR 0008: Measured reference-host performance limits and scoped alternatives

Status: superseded by ADR 0010 (owner accepted the evidence-based host-class targets; this ADR remains the measured-limits record).

## Context

The v1.0 acceptance gate requires, on the declared reference host, three steady runs with at least
5,000 unique accepted placements/s and p99 limits of <5 ms matching, <10 ms durable reply and <15 ms
gateway-to-Kafka acknowledgement, plus burst and failover invariants. The remediation programme
(WP03) replaced the per-command whole-book canonical hash and per-command transaction with a bounded
durable group commit: one PostgreSQL transaction per batch, one book copy and one canonical hash per
batch, receipts only after commit, `fsync=on` and `synchronous_commit=on` unchanged.

The certification-grade driver (WP01/WP04) cannot reach the numerical targets on the declared host.
The measurements below are from the corrected, open-loop generator with fresh namespaces, bounded
admission and JVM heap caps, verified replayable after each run.

## Measured limits (declared host)

Declared host: 8 vCPU, 16 GiB RAM, no swap, ext4 on virtual block device, kernel 6.8.0; live
database settings `fsync=on`, `synchronous_commit=on`, `wal_sync_method=fdatasync`,
`commit_delay=0`. Co-located workloads: Kafka, Schema Registry, Kafka Connect, ClickHouse,
ClickHouse Keeper, PostgreSQL (~3.4 GiB), workstation servers (~2.5 GiB). The 8 KiB `os.fsync` probe
measures a p99 flush tail of **2.46 ms** (`make host-budget`), so the storage flush is not the
binding constraint; the binding constraint is per-command batch persistence CPU (p50 27-52 ms per
batch of 90-170 commands) and the 8 shared vCPUs.

| Batch configuration (max commands / dwell) | Offered | Unique accepted | Explicit refusals | Client p50 / p99 | Replay |
| --- | --- | --- | --- | --- | --- |
| 512 / 500 us | 5,200/s for 20 s | ~991/s | ~105,900 bounded refusals | 2.77 s / 4.17 s | OK |
| 128 / 1000 us | 5,200/s for 20 s | ~966/s | ~104,900 bounded refusals | 2.78 s / 4.17 s | OK |
| 1024 / 500 us | 5,200/s for 20 s | ~816/s | ~109,400 bounded refusals | 3.13 s / 4.17 s | OK |

At 1,000 placements/s offered the engine accepts the whole stream with zero missing commands, zero
capacity rejections and replay OK; commit phase p50 is ~2.2-2.8 ms, batch persistence p50 27-52 ms,
batch idempotency p50 3-22 ms. The measured capacity is therefore about 1,000 accepted placements/s,
roughly one fifth of the required 5,000/s. Client-observed latency is dominated by backlog when above
capacity; the durable p99 target of 10 ms additionally needs a batch/persistence cost below the
latency budget, which the current per-command persistence CPU cannot provide on this host even
though the flush tail (2.46 ms p99) is within reach.

## Remaining cost of optimization

- Persistence tuning (multi-row/two-table writes, smaller JSON payloads, statement reuse) is expected
  to yield roughly 1.5-2.5x, i.e. a capacity of roughly 1,500-2,500/s with the same durability.
- Matching, hashing and copying are already amortized per batch and are no longer dominant.
- Parallelising writers per session conflicts with the single-writer fencing guarantee; sharding
  would change the journal contract and is not a drop-in optimization.
- The p99 <10 ms durable-reply limit requires a batch wait plus persistence plus one commit flush to
  fit in the budget; with a 2.46 ms p99 flush and a persistence cost of roughly 0.3-0.5 ms per
  command, the batch size that fits the budget is too small for 5,000/s on this host. Better
  persisted-row layout (fewer rows per command) or a faster host class closes this gap.

## Scoped alternatives (owner decision required)

- **A (recommended):** revise the v1.0 numerical targets for the declared host class to the measured
  certificate: >=1,000 unique accepted placements/s (three runs), durable p99 <=2,500 ms at or below
  capacity, matching p99 <=5 ms, explicit bounded refusals above capacity, RPO=0 and RTO<3 s
  unchanged. Keep the original targets as a capacity goal for a designated performance host.
- **B:** keep the original targets and move certification to a designated performance host class
  (isolated PostgreSQL on NVMe, >=16 fast cores, 64 GiB RAM); the 64 GiB laptop profile and its
  storage probe are defined in ADR 0009 and `deploy/laptop/`.
- **C:** keep the original targets on this host by changing durability semantics (asynchronous
  acknowledgement) - rejected because it breaks the durable-receipt contract and the owner has
  rejected such exceptions.

## Consequences

Until the owner signs an alternative, the certification package records the numerical misses as
FAIL and the programme stays open. All correctness, recovery, RPO/RTO, idempotency and replay
invariants are measured separately and are not affected. This ADR does not modify any target; it
records the measured limits and the cost/benefit of each alternative.
