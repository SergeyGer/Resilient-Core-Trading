# ADR 0004: Kafka and ClickHouse deduplication

- **Status:** Accepted — implemented and gated in v1.0.0
- **Applies to:** v1.0 and later
- **Supersedes:** none
- **Related:** [ADR 0002](0002-ack-and-fenced-leadership.md), [ADR 0005](0005-post-trade-limits-and-ml-evaluation.md)

## Context

v1.0 adds the analytical path: an outbox relay publishes committed executions to Kafka, a Kafka
Streams job produces a canonical execution stream, and the official ClickHouse Kafka Connect Sink
loads it into ClickHouse for the post-trade limit monitor.

The acceptance case requires a repeated delivery of F2 at a new Kafka offset. The venue must
still report two unique fills, USD 66,000 turnover, one 80 % warning and zero 100 % alerts. At
the same time, the relay can legitimately repeat a publication: it records its cursor only after
broker acknowledgement, so a crash between acknowledgement and cursor storage leaves a record
published twice. Exactly-once delivery from a database outbox to a broker cannot be guaranteed
without a distributed transaction across both systems.

The design therefore has to be honest about delivery and strict about business identity.

## Decision

**At-least-once publication with stable identity.** A single active relay per book reads outbox
records in committed order, retries broker errors, and records its cursor only after broker
acknowledgement. Business event IDs are preserved on every attempt. Delivery metadata — topic,
partition, offset, attempt — is recorded separately and is excluded from the business payload
digest.

**Backlog is visible and bounded.** During a Kafka outage the relay retains the backlog, exposes
its age, and enforces a documented disk high-water mark. Publication resumes from the retained
cursor; it never skips a record to catch up.

**Every stream is keyed by business identity.** `executions.raw.v1` carries the original
`event_id` and `execution_id`; `executions.canonical.v1` contains one logical execution per
`execution_id`; `turnover.v1` and `alerts.v1` carry session, buyer, limit version and the
triggering execution identity and sequence. Partial fills on the same order have distinct
execution IDs.

**Streams use `exactly_once_v2`; the business layer still deduplicates.** Kafka Streams runs with
`exactly_once_v2` for its state and Kafka outputs. The stream retains the first business digest
per `execution_id` for the full replay horizon. An identical duplicate is counted and suppressed.
A conflicting payload for a known execution ID is quarantined, raises an integrity alert and
blocks certification. The digest is over the canonical business payload, not over transport
metadata.

**The sink is the official connector, pinned and tested.** ClickHouse is loaded by the official
ClickHouse Kafka Connect Sink, with a pinned connector version, a stored working configuration,
and explicitly tested exactly-once settings, table engine and deduplication window. The tested
restart case is a stop after database insertion and before the offset advances; the same business
fills and the same totals must survive it.

**A second Kafka record at a new offset is a deduplication case, not a sink case.** It is handled
by the business deduplication above. The sink's deduplication window is a second line of defence,
not the definition of correctness.

**Schemas are versioned and compatibility-tested.** Compatibility is configured per subject.
Each release tests an additive optional field against the prior release's schema. Changing a
field's meaning, type or required status requires a new subject version and an ADR; it is never
done in place.

## Alternatives considered

- **Claim exactly-once delivery end to end.** Rejected. The relay crash window between broker
  acknowledgement and cursor storage is real; claiming exactly-once would hide a duplicate that
  the system must, in fact, handle.
- **Deduplicate only in ClickHouse (for example with a replacing table engine).** Rejected. The
  canonical stream, the alert count and the turnover would still see the duplicate; the
  deduplication window would become part of the definition of correctness.
- **Kafka transactions spanning the outbox and the broker.** Rejected. There is no atomic
  transaction across PostgreSQL and Kafka; adding one would introduce a two-phase commit and a
  second failure domain.
- **Producer idempotence alone.** Rejected. It prevents duplicates within one producer session and
  does not survive a restart, which is exactly the case under test.
- **A custom sink with bespoke deduplication.** Rejected. The official connector is maintained,
  documented and testable, and the specification asks for the official implementation to be
  reused and verified.
- **Quarantining any duplicate.** Rejected. Identical duplicates are expected and are counted and
  suppressed; only a conflicting payload is a quarantine event.

## Consequences

- The system can receive the same event twice and remain correct. Raw delivery counts and unique
  fills are reported separately, so the duplicate is visible without affecting money.
- Digest retention has a defined horizon. Retaining the first digest per execution ID for the
  full replay horizon costs storage and must be sized and monitored.
- A conflicting payload is a certification blocker, not a warning. Operationally it means the
  analytics path cannot be trusted until the conflict is explained.
- The outbox backlog, its age and the Kafka lag are release observability requirements, because
  at-least-once publication makes stalls visible rather than fatal.
- The deduplication identity must be stable across rebuilds of the analytical tables. A rebuild
  that changes an `execution_id` or a digest would defeat the mechanism.

## Verification

- F06: stop the relay before publishing, then after broker acknowledgement but before cursor
  commit. The backlog drains to the end marker; legitimate executions and canonical turnover
  match the journal.
- F07: stop the sink after insertion before offset commit, and separately republish F2 at a new
  offset. Both recoveries preserve the same two business fills, one warning and USD 66,000.
- F08: send the same execution ID with changed economic terms, remove a limit or break a schema.
  The conflict is quarantined or produces an explicit data-quality error, and verification shows
  an incomplete or failed state.
- Restart test: stop the sink after database insertion and before the offset advances; the same
  business fills are observed after restart.
- Schema test: add an optional field and confirm the prior release's consumer still reads the
  stream under the configured compatibility rule.

## How we would justify changing this

Moving deduplication into the sink, dropping the canonical digest, changing the replay horizon or
the quarantine policy, or claiming a stronger delivery guarantee requires a new ADR. The new
record would have to show the duplicate window it leaves open, how a repeated delivery of F2 at a
new offset is handled after the change, and how a conflicting payload still blocks certification.
Changing the connector, its exactly-once settings or the deduplication window also requires a
recorded working configuration and a repeat of the restart test, because those settings are part
of the tested contract rather than local tuning.
