# ADR 0011: History-chain journal verification with canonical checkpoints

Status: accepted for the remediation candidate (implementation detail; no target change).

## Context

The original fence row stored the canonical book hash after every command. The canonical document
contains every order ever accepted, so hashing it per command is O(total history) and the copy of the
book per command is O(total orders). ADR 0008/0010 measurements show this is the dominant sustained
cost: short probes pass, but a 600 s run at 1,200/s degrades as the journal grows, and a 5,000/s run
is impossible. The acceptance specification explicitly allows an independent full canonical digest at
checkpoints with byte-equivalent replay verification at tested boundaries.

## Decision

The durable fence row now stores a **per-event history-chain hash** (`journal_book.last_history_hash`):
for every committed event, `chain = SHA-256(previous_chain | sequence | event_type | canonical_json(payload))`
from a fixed genesis. The chain is computed while the batch is applied and updated together with the
receipts, events, outbox rows and sequence in the same PostgreSQL transaction. The canonical book
document is computed only at explicit checkpoints: snapshots, export, replay verification and any
independent verifier. `journal_book.last_book_hash` remains the last canonical checkpoint digest and is
not rewritten per command.

Writer and reader consistency checks compare the sequence and the history chain. Recovery replays the
whole event log (using a valid snapshot only as a book-construction optimization), verifies the chain
and then applies the snapshot canonical hash check. Replay reports both the verified chain hash and the
canonical hash computed at the end. Existing fixtures, exports, verifier expectations and canonical
hash values are unchanged because the canonical document definition is untouched.

The batch writer also applies commands to the in-memory book **in place** and rebuilds the replica from
storage if a batch fails before commit, removing the per-command O(total orders) copy. State
publication remains serialized with leadership reconciliation.

## Consequences

- Sustained capacity no longer degrades with journal length; the canonical hash cost appears only at
  checkpoints (Loki evidence: 1,200/s offered for 150 s accepted all 1,200/s with durable p99 64 ms on
  the declared host).
- The integrity proof is the hash chain over the committed event log plus canonical checkpoint hashes;
  replay at the tested boundaries reproduces byte-identical canonical documents.
- Readers that previously compared `journal_book.last_book_hash` per command must use the history chain
  (engine internally; external evidence uses export/replay canonical hashes, which are unchanged).
- Rollback to the old behaviour is a schema-compatible configuration change only if needed; the new
  column is additive and old rows fall back to landmark verification on first recovery.
