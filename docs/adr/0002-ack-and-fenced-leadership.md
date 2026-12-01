# ADR 0002: ACK and fenced leadership

- **Status:** Accepted — defined in v0.1; the two-process promotion path is implemented and gated in v0.2.0
- **Applies to:** v0.1 and later
- **Supersedes:** none
- **Related:** [ADR 0003](0003-journal-and-snapshots.md), [journal export contract v1](../contracts/journal-export-v1.md)

## Context

The incident that drives the project is an order that committed while the client received no
reply. Any design that acknowledges before the durable write turns that incident into an
unrecoverable case: the client cannot tell whether the order exists, and a retry can create a
second one.

The failure model is one Linux host with independent engine processes and a PostgreSQL journal
on a persistent volume. The journal service survives an engine failure. The stated recovery point
objective is zero lost acknowledged commands, and the recovery time objective is measured from
the witnessed process stop to the first durable response on the new writer.

A second problem sits beside durability: two processes must not both believe they are the
writer. A paused process may resume after its lease has been taken over, still holding an open
connection and a stale view of the book.

## Decision

**ACK means a committed transaction.** A receipt is returned only after the PostgreSQL
transaction that wrote the commands, receipts, order events and matching outbox rows has
committed and the book position has advanced. PostgreSQL `fsync` and synchronous commit remain
enabled. An in-memory or queued write is never acknowledged.

**One ownership row per book.** The row stores the active owner, a monotonically increasing
epoch, the lease expiry and the last committed sequence. Acquisition and renewal use row locking
and database time, not process time. An owner whose lease has expired must reacquire a fresh
epoch before writing again. Bounded transaction, lock and idle-in-transaction timeouts apply, so
a stalled writer cannot hold the row indefinitely.

**The commit rechecks its right to write.** Under the book-row lock, the engine rechecks owner,
epoch, lease expiry and expected previous sequence before it writes anything. If any check fails,
the transaction aborts with no partial effect. A stale epoch is rejected at storage, not by
convention in the application.

**Identifiers are derived, not generated.** Command sequences are contiguous and allocated from
the locked book position. Execution IDs derive from the book/session prefix, the command sequence
and the fill ordinal, so a replay after promotion reproduces the same IDs.

**Uncertain commits are recovered by key.** If the outcome of a commit is unknown, the engine
reads the stored receipt for `(client_id, command_id)` before applying a fresh command. A retry
with the same command ID returns the original receipt, including its ordered execution IDs.

**Promotion is a catch-up, not a guess.** The warm process tails committed records and keeps a
readiness watermark. After it acquires ownership it catches up through the locked commit boundary
before it serves new writes. The old process rejoins as a reader. The gateway retries discovery
on a leader change with a bounded backoff and the original command ID.

## Alternatives considered

- **Acknowledge in memory, persist asynchronously.** Rejected. It makes the lost-reply case
  ambiguous forever and cannot promise zero lost acknowledged commands.
- **Session advisory lock without an epoch.** Rejected. It gives mutual exclusion while the
  session lives but no ordering evidence after a reconnect, and a resumed stale writer can hold a
  session that looks current.
- **Optimistic version check without a lease.** Rejected. Two writers can interleave attempts and
  livelock, and a paused writer is not fenced at storage.
- **External coordination service (ZooKeeper, etcd, Raft).** Rejected for this release. It adds a
  second stateful dependency and a quorum failure domain while the certified deployment is a
  single host. It is reserved for a separately scoped release.
- **Two-phase commit into Kafka as part of the acknowledgement.** Rejected. The journal remains
  authoritative; publication is asynchronous and must tolerate repeats.
- **Database-clock lease without a recheck at commit.** Rejected. The lease can expire between
  the check and the write; the recheck is what fences the write.

## Consequences

- Durable replies carry the cost of a synchronous commit. The performance target for the durable
  client reply is stated against that cost, not against an in-memory path.
- A PostgreSQL outage suspends new confirmations. The system fails closed: no new durable ACK
  while the journal is unavailable, and the backlog and rejections are visible.
- The database is a single point of failure within the host. Backup, restore and volume
  preservation are operational requirements, not optional conveniences.
- Ownership is auditable: epoch transitions and accepted sequences can be read from the journal
  export and compared before and after a promotion.
- The gateway must handle leader changes explicitly, including retry with the original command ID
  and a bounded backoff.

## Verification

- F02: stop the engine before the command transaction commits, then retry. The command has one
  receipt and its executions appear once logically.
- F03: stop after commit and before the reply, restart the client and retry. The original receipt
  and fill IDs return, with no new order, fill or outbox effect.
- F05: pause the old writer, promote the standby, resume the old writer. The old writer cannot
  commit; subsequent accepted sequences and owner epochs are auditable.
- F09: stop PostgreSQL, pause Kafka and fill the ingress queue in separate trials. No new durable
  ACK during the journal outage; explicit load rejections are visible.
- Failover measurements: RPO = 0, at least three witnessed stops, each required RTO below the
  declared target on the reference host, measured from the witnessed stop to the first durable
  response over three successful probes.

## How we would justify changing this

A new ADR is required to change what ACK means, to move ownership or ordering outside
PostgreSQL, to relax the synchronous commit setting, or to replace the epoch/lease model with
quorum replication. The new record would have to show the failure window it closes or accepts,
the new fencing mechanism, the migration of existing epochs and sequences, and a drill that
demonstrates a stale writer still cannot commit. It would also have to restate the recovery point
and recovery time objectives for the new deployment topology and show the measured probes.
