# ADR 0003: Journal and snapshots

- **Status:** Accepted — v0.1 decision
- **Applies to:** v0.1 and later
- **Supersedes:** none
- **Related:** [ADR 0002](0002-ack-and-fenced-leadership.md), [journal export contract v1](../contracts/journal-export-v1.md), [canonical book document v1](../contracts/canonical-book-v1.md)

## Context

The project must recover the book after a process failure and prove that it recovered the same
book. Two properties matter: the committed history must be complete and immutable, and the
recovered state must be comparable to an independently computed state rather than merely
plausible.

Replaying a growing journal from the beginning on every start is correct but increasingly slow,
and it makes recovery time grow with the history. Storing only the current state is fast but
loses the ability to prove that the state follows from the history. The project needs both a
bounded recovery path and a full-history proof.

The journal is also the evidence of record for a run. The verifier, the console and the incident
assistant read an exported form of it; they do not read engine internals. That only works if the
journal has stable identity fields and immutable payloads.

## Decision

**The journal is append-only and authoritative.** Committed records are never updated or deleted
in place. Each record carries `book_id`, `session_id`, `command_seq`, `event_index`, `event_id`,
`schema_version`, a separately recorded `committed_at` and an immutable payload. The command
sequence is contiguous within a session. One transaction commits the commands, receipts, order
events, matching outbox rows and the advanced book position as one unit.

**A receipt is part of the durable record, not a cache.** Receipts remain available in durable
storage after the order reaches a terminal state, so `GetCommand` can return the original receipt
and the original execution IDs long after the order is filled.

**Snapshots are versioned, immutable and checksummed.** A snapshot records its last sequence, a
SHA-256 checksum of its payload and the canonical book hash of the state it represents. It
preserves FIFO queues, remaining quantities and order states. A snapshot is written atomically
with its sequence and is never overwritten.

**Recovery verifies before it applies.** Startup verifies the newest snapshot's checksum and
canonical hash, falls back to an earlier valid snapshot if the newest one fails, and applies the
committed suffix in sequence order. Replay suppresses external side effects: no outbox
publication, no alerts, no client replies.

**Integrity failures block readiness.** A gap in the journal, an incompatible snapshot version or
an invalid checksum in the only recoverable history prevents readiness and identifies the first
failing sequence. The system does not start on an unproven state.

**Replay must be equal to reconstruction.** Full replay and snapshot-plus-suffix must produce the
same fills and the same final book hash. Equality is tested, not assumed. The full journal is
retained for every release fixture.

**Identity survives replay.** Execution IDs derive from the book/session prefix, the command
sequence and the fill ordinal, so a replay across a restart or a leader epoch reproduces them
exactly. Replay does not allocate new identifiers.

## Alternatives considered

- **No snapshots; full replay on every start.** Rejected. Recovery time and verification cost grow
  without bound, and the failover target would drift with the length of the history.
- **Mutable or latest-only snapshot.** Rejected. Without immutable snapshots and checksums, a
  corrupted write is indistinguishable from a legitimate update, and there is no predecessor to
  fall back to.
- **Snapshot as the only record (no journal).** Rejected. It removes the ability to prove that the
  snapshot follows from the committed history and to reconcile client receipts against fills.
- **PostgreSQL point-in-time recovery as the only replay mechanism.** Rejected as insufficient.
  Physical recovery restores rows but does not provide a domain-level book hash that an
  independent implementation can verify.
- **Compaction that discards the journal prefix at a snapshot.** Rejected for all release
  fixtures. It would make the full-history comparison impossible; retention is a deliberate cost.
- **Applying replay through the live command path with side effects enabled.** Rejected. It would
  duplicate outbox publications and alerts and would make replay observable to clients.

## Consequences

- Disk usage grows with the journal. Retention is a stated requirement for release fixtures, so
  compaction is not a release mechanism.
- Recovery has two code paths for storage but one apply path for state. The state transition
  function must be identical during live processing and replay, and it is exercised by drills.
- Snapshot verification costs a hash computation per start. That cost buys a check that an
  external implementation can reproduce.
- A snapshot whose canonical hash disagrees with the applied suffix is an integrity failure and
  blocks certification, even if the diff looks cosmetic.
- The export contract must expose the final position, the book hash and snapshot metadata so a
  reviewer can verify a run without the engine.

## Verification

- F01: same-price FIFO, partial fill and cancel, replayed with and without a snapshot. Per-fill
  IDs and prices, queue order, totals and book hash equal the reference in both paths.
- F10: damage the latest snapshot. A valid predecessor and its suffix restore correctly; an
  unrecoverable journal gap blocks readiness instead of producing a book.
- Equality test: full replay and snapshot-plus-suffix produce the same fills and the same final
  book hash on every committed fixture.
- Export check: `manifest.json`, `book_position.json` and `book_hash.txt` agree with the final
  canonical document, and `events.jsonl` is ordered by `(command_seq, event_index)`.
- Recovery timing: the measured interval from the witnessed stop to the first durable response
  on the new writer, over three successful probes.

## How we would justify changing this

Changing the snapshot contents, the verification rule, the replay ordering or the retention
policy requires a new ADR. The record would have to state the new snapshot version, how existing
snapshots are migrated or superseded, how the suffix is proven to follow from the snapshot, and
which drill demonstrates recovery from the new format. If the change alters the canonical state
representation, it also requires a new canonical book document version and new compatibility
fixtures.

Shortening recovery time by tuning, for example by adding an index or reading a larger snapshot
batch, is an implementation change within this decision and does not need a new ADR, provided the
equality test and the integrity checks still pass.
