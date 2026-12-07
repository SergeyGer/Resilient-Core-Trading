# Architecture and Contracts

One writer determines the order of commands for EUR/USD. A PostgreSQL transaction makes the
result recoverable. Analytics, telemetry and AI consume committed outputs asynchronously and can
never change the trading result.

## System boundaries

| Boundary | Reference implementation and owner of state |
| --- | --- |
| Client and gateway | Java 21, gRPC and Protobuf. The client persists command IDs. The gateway validates principals, applies admission controls and routes to the current writer. |
| Engine and journal | Java 21, single-writer bounded input queue. PostgreSQL on a persistent Docker volume owns the epoch, committed sequences, receipts, order events, snapshots and outbox. Both engines can access it. |
| Post-trade analytics | Apache Kafka in KRaft mode, Avro with Schema Registry, Java Kafka Streams, the official ClickHouse Kafka Connect Sink and ClickHouse. One partition per book in v1. |
| Operator and evidence | Console page served by the Java operator-console service, bounded Prometheus metrics, Grafana dashboards and Loki logs in the v1/v2 profiles; a separate Python verifier reads test inputs, client receipts, journal events and analytical outputs. See [ADR 0012](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/adr/0012-operator-console-and-observability.md). |

The certified deployment is one Linux host with independent engine processes. The journal
service and its volume survive an engine failure; a PostgreSQL outage suspends new confirmations
rather than inventing them. Complete host or disk loss, multi-site availability, live exchange
connectivity and cross-currency netting are outside this design and belong to a separate
exercise.

The matcher stays callable as a pure library: no storage, network or clock access inside it. A
ring buffer is adopted only after profiling and after passing the reference comparison.
Kubernetes and multi-host quorum replication are reserved for a separately scoped release.
Compose is the acceptance environment.

## One writer, one commit

Ownership is a row per book in PostgreSQL holding the active owner, a monotonically increasing
epoch, the lease expiry and the last committed sequence. Acquisition and renewal use row locking
and database time, and bounded transaction, lock and idle-in-transaction timeouts apply.

The write path has four steps:

1. **Establish ownership.** The owner acquires or renews the book row. An owner whose lease has
   expired must reacquire a fresh epoch.
2. **Prepare the result.** Using only committed state, the engine stages a bounded ordered batch,
   allocates contiguous sequences from the locked book position, resolves duplicates, computes
   state changes and assigns stable identifiers.
3. **Commit as one unit.** Under the book-row lock the engine rechecks owner, epoch, lease and
   expected previous sequence, then writes commands, receipts, order events and matching outbox
   rows atomically and advances the book position. PostgreSQL fsync and synchronous commit stay
   enabled.
4. **Promote safely.** The warm process tails committed records and keeps its readiness
   watermark. After acquisition it catches up through the locked commit boundary before serving
   new writes. A stale epoch is rejected at storage and the old process rejoins as a reader.

ACK means that the PostgreSQL transaction committed on the shared durable journal — never an
in-memory write and never a queued one. Within the single-engine-process failure model the
recovery point objective is zero lost acknowledged commands. On an uncertain commit the engine
recovers by key before applying a fresh command. The gateway retries discovery on a leader change
with a bounded backoff and the original command ID.

## Journal, snapshots and replay

The journal is append-only. A committed record carries `book_id`, `session_id`, `command_seq`,
`event_index`, `event_id`, `schema_version`, `committed_at` and an immutable payload; one
command batch can contain several commands and several fills.

Snapshots are versioned, immutable, and carry their last sequence, a checksum of the payload and
the canonical book hash. Recovery verifies the newest snapshot, falls back to an earlier valid
one when required, and applies the committed suffix in order. FIFO queues, remaining quantities
and order states are preserved; receipts stay available in durable storage; replay suppresses
external side effects.

A gap, an incompatible snapshot or an invalid checksum in the only recoverable history prevents
readiness and identifies the first failing sequence. The full journal is retained for every
release fixture. Full replay and snapshot-plus-suffix must produce the same fills and the same
final book hash; when they do not, the difference is an integrity failure, not a tolerable
divergence.

Recovery time is measured from the witnessed process stop to the first durable response on the
new writer, over a sequence of three successful probes. Database recovery, host loss and
rebuilding ClickHouse have separate timings and are never folded into the engine failover number.

## Outbox and the analytics direction

The journal is authoritative for executions. The outbox publishes each committed event at least
once, and stable business identifiers carry execution identity across publication, transport
retries and analytical rebuilds.

| Record or stream | Identity and required fields |
| --- | --- |
| Committed journal | `book_id`, `session_id`, `command_seq`, `event_index`, `event_id`, `schema_version`, `committed_at`, immutable payload |
| Order events | Place and cancel outcomes plus `OrderAccepted`, `TradeExecuted`, `OrderCancelled`, `OrderRejected`; a trade carries `execution_id`, maker/taker order IDs, buyer/seller IDs, price ticks and quantity lots |
| `executions.raw.v1` | Avro raw execution delivery, book key, original `event_id` and `execution_id`; topic, partition, offset and attempt stay outside the business payload digest |
| `executions.canonical.v1` | One logical execution per `execution_id`, with source event identity and canonical payload |
| `turnover.v1` / `alerts.v1` | Aggregate key is session and buyer; include limit version, turnover in cents, triggering execution ID and sequence; alert identity also includes the threshold |

Publication is single-active-relay per book: read outbox records in committed order, retry broker
errors, record the cursor only after broker acknowledgement. A crash between acknowledgement and
cursor storage repeats a publication, so event IDs are preserved on every attempt and the
consumer deduplicates on business identity. During a Kafka outage the backlog is retained, its
age exposed, and a documented disk high-water mark enforced.

Kafka Streams uses `exactly_once_v2` for its state and Kafka outputs. The first business digest
per `execution_id` is retained for the full replay horizon: an identical duplicate is counted and
suppressed, a conflicting payload is quarantined, raises an integrity alert and blocks
certification. The ClickHouse path uses the official Kafka Connect Sink with explicitly tested
exactly-once settings, a pinned connector version, a stored working configuration, and a tested
restart after database insertion and before the offset advances. A second Kafka record at a new
offset is handled by the business deduplication above, not by the sink.

## Module layout

| Path | Responsibility | State |
| --- | --- | --- |
| `services/domain` | Value objects, units, order state machine, commands and receipts, canonical book serialization, pure matching library | v0.1, in progress |
| `services/engine` | Single writer, PostgreSQL journal, snapshots, replay, export command, fault barriers | v0.1, in progress |
| `services/console` | Minimal operator view for v0.1; full console from v1.0 | v0.1 minimal, in progress |
| `tests/oracle` | Independent reference matcher with sorted price levels and FIFO lists, separate from production matching and aggregation | v0.1, in progress |
| `tests/verification` | Python verifier, negative controls, evidence-format validation | v0.1, in progress |

The v0.2 recovery slice adds `contracts/protobuf` (the versioned gRPC contract module),
`services/gateway` (the client-facing gRPC gateway) and `services/client` (the sample client with
persisted command IDs). The relay, the risk processor and the full console arrive with v1.0, and
the optional ML and assistant extensions behind v1.1 and v2.0.

## Client gateway and fenced leadership (v0.2)

The client contract is `contracts/protobuf/src/main/proto/trading_gateway.proto`
(package `resilientcore.gateway.v1`). It exposes PlaceLimit, CancelOrder, GetCommand, GetOrder and
GetBookStatus. Compatibility rule: additive optional fields only within the major version; a
breaking change requires a new package version and a compatibility fixture.

The gateway authenticates every call with a signed local HS256 JWT (`authorization: Bearer ...`)
and enforces trader, viewer and operator roles. Admission is a per-client token bucket plus a
bounded ingress queue; excess load is refused with `RESOURCE_EXHAUSTED` instead of being queued
without bound. Errors map to protobuf status codes: invalid input `INVALID_ARGUMENT`, bad identity
`UNAUTHENTICATED`, role restriction `PERMISSION_DENIED`, duplicate key with changed payload
`ALREADY_EXISTS`, and an unknown outcome `UNAVAILABLE` so the client retries with the same ID.

Any number of engine daemons may run against one journal. Each daemon renews or acquires the
write lease from the fence row (`owner`, monotonic `epoch`, `lease_expiry`, `last_sequence`),
catches its in-memory replica up through the committed boundary before serving new writes, and
exposes a readiness watermark. The gateway discovers the current writer from the fence row and
retries with bounded backoff on a leader change while preserving the original command ID. A
process that lost the fence keeps reading, rejoins as a follower and is rejected at storage if it
tries to write with a stale epoch.

The domain module is the only place where matching rules may be implemented, and the oracle must
not import it. Shared contracts live outside the modules: Protobuf and Avro schemas with
compatibility fixtures are versioned in `contracts/`, and the journal and book contracts are
versioned in `docs/contracts/`.

## Contracts

### Journal export contract v1

The engine exports an immutable run directory. The verifier and the console read this contract,
not the engine source. It is the independent evidence of record for a run.

| File | Content |
| --- | --- |
| `manifest.json` | Run identity, configuration, final position and book hash |
| `book_position.json` | Owner, epoch, lease expiry, last committed sequence, last book hash |
| `receipts.jsonl` | One JSON receipt per processed command, in command sequence order |
| `events.jsonl` | One JSON order event per line, in `(command_seq, event_index)` order |
| `commands.jsonl` | One JSON command record per committed command, in sequence order |
| `state.json` | Final canonical book document |
| `book_hash.txt` | SHA-256 of the canonical book document, hex, no newline |
| `snapshots.jsonl` | Snapshot metadata: sequence, checksum and expected canonical hash |
| `timings.json` | Wall-clock measurements captured by the engine (monotonic clock) |

Receipt outcomes are `ACCEPTED`, `DUPLICATE`, `REJECTED` and `CONFLICT`. The stable rejection
reasons for v0.1 are `SELF_MATCH`, `INVALID_PRICE_TICKS`, `INVALID_QUANTITY_LOTS`, `INVALID_SIDE`,
`OUT_OF_RANGE`, `UNKNOWN_ORDER`, `NOT_ORDER_OWNER`, `ORDER_NOT_OPEN` and
`IDEMPOTENCY_CONFLICT`. The full field-level definition is in the
[journal export contract v1](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/contracts/journal-export-v1.md).

### Canonical book document v1

The canonical document is deterministic text with a declared key order, integer fields and a
SHA-256 hash. It is compared byte for byte across the engine, the Java oracle, the Python oracle
and the verifier. Its rules are normative: see the
[canonical book document v1](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/contracts/canonical-book-v1.md)
and [Domain and Units](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Domain-and-Units).

### Command and receipt contract

| Operation | Request | Response |
| --- | --- | --- |
| `PlaceLimit` | `command_id`, `session_id`, `symbol`, `side`, `price_ticks`, `quantity_lots` | Receipt with order ID, outcome, command sequence, executed and remaining lots, ordered execution IDs |
| `CancelOrder` | New `command_id`, `session_id`, `order_id` | Cancelled lots or a stable rejection reason |
| `GetCommand` | Authenticated client and `command_id` | Original receipt from committed storage |
| `GetOrder` | Authenticated client and `order_id` | Latest committed status and quantities |

Transport errors are part of the contract: `INVALID_ARGUMENT` for invalid input,
`UNAUTHENTICATED` for invalid identity, `PERMISSION_DENIED` for unauthorized access,
`RESOURCE_EXHAUSTED` for capacity refusal and `ALREADY_EXISTS` with `IDEMPOTENCY_CONFLICT` for a
reused key with a changed payload. A committed business rejection returns `OK` with a reason.
`UNAVAILABLE` or `DEADLINE_EXCEEDED` leaves the outcome uncertain, and the correct client action
is to retry with the same command ID.

### Event types

| Event type | Payload fields |
| --- | --- |
| `OrderAccepted` | `order_id`, `account`, `side`, `price_ticks`, `quantity_lots`, `client_id`, `command_id` |
| `TradeExecuted` | `execution_id`, `order_id` (taker), `maker_order_id`, `buyer`, `seller`, `price_ticks`, `quantity_lots`, `fill_ordinal` |
| `OrderCancelled` | `order_id`, `account`, `reason`, `cancelled_lots` |
| `OrderRejected` | `order_id` (nullable), `account`, `reason`, `operation` |

`OrderRejected` is a committed business rejection recorded in the journal. A rejection at the API
boundary before the journal — invalid principal, malformed field — is not a journal event.

## Kafka, Avro and ClickHouse contracts (v1.0)

The analytical path is implemented from v1.0. Schemas live in `contracts/avro`, are registered
with BACKWARD compatibility in Schema Registry and are documented by the table below. The wire
format is the documented magic byte plus four-byte schema ID followed by Avro binary.

| Contract | Key | Contents |
| --- | --- | --- |
| `executions.raw.v1` | Execution ID | Raw delivery with the original `event_id` and `execution_id`; delivery metadata stays outside the business payload digest |
| `executions.canonical.v1` | Execution ID | One logical execution per ID; source topic, partition and offset plus the canonical payload |
| `orders.events.v1` | Order ID | Placement, cancellation and rejection events from the committed journal |
| `turnover.v1` | Session and buyer | Limit version, turnover in cents, utilization in basis points, last execution and sequence |
| `alerts.v1` | Session, buyer and threshold | Threshold identity, limit version, turnover and triggering execution and sequence |
| `integrity.alerts.v1` | Execution ID | Quarantine record for a conflicting payload under an already canonicalized execution ID |
| `data_quality.v1` | Event ID | Deterministic data-quality event; a missing limit marks the projection incomplete and blocks the verdict |
| `reference.limits.v1` | Session and buyer | Seeded limit for the synthetic session; consumed as a global table by the monitor |
| `run.markers.v1` | Run and stage | Terminal marker with the processing counters at the declared cut |
| `sentinel.alerts.v1` (v1.1) | Session and buyer | Review signal from the ML Sentinel with the signal kind, model and feature versions, score, frozen threshold, rolling features and the supporting execution IDs |

## Incident assistant contracts (v2.0)

The v2.0 assistant is a separate offline extension. Its contracts are fixed, versioned files:

| Contract | Contents |
| --- | --- |
| `contracts/assistant/query-catalogue-v1.json` | The only queries the assistant may execute: a PromQL subset over the local Prometheus, a LogQL subset over the local Loki and an optional trace lookup. Every entry has an id, expression, language, description and default window; there are no write queries. |
| `contracts/assistant/report-schema-v1.json` | The JSON-first report fields and validation rules: incident id, interval, evidence cutoff, status, hypothesis, evidence references, missing signals, runbook and model metadata. |
| Incident corpus | A committed, versioned corpus of held-out incidents for correctness and timing, plus a single complete incident for the offline isolation run. Scenario names and expected causes stay in the evaluator; the assistant only receives telemetry. |

The assistant records every executed catalogue query with its window and result count, resolves each
cited evidence item to a timestamped metric or log line (or reports the trace store as unavailable),
and preserves an audit trail per incident. Initial and final report revisions are stored as JSON and
Markdown with as-of timestamps.

The outbox relay publishes committed outbox rows in order and persists its cursor only after the
broker acknowledges the record; a crash between acknowledgement and cursor storage repeats the
publication, which the business deduplication absorbs. Kafka Streams runs with
`exactly_once_v2`, retains the first digest per execution ID, counts and suppresses identical
duplicates and quarantines conflicting payloads. The official ClickHouse Kafka Connect Sink runs
with `exactlyOnce=true` and KeeperMap state; ClickHouse tables are ReplacingMergeTree with
deduplicated read views, so a repeated insert cannot add turnover or a second alert.

Schema compatibility is configured per subject, and each release tests an additive optional field
against the prior release's schema. Changing an existing field's meaning, type or required status
requires a new subject version and an architecture decision record; it is never done in place.

## Related documents

- [Architecture Decisions](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Architecture-Decisions)
- [SRE and Failure Drills](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/SRE-and-Failure-Drills)
- [ADR 0002 — ACK and fenced leadership](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/adr/0002-ack-and-fenced-leadership.md)
- [ADR 0003 — journal and snapshots](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/adr/0003-journal-and-snapshots.md)
- [ADR 0004 — Kafka and ClickHouse deduplication](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/adr/0004-kafka-and-clickhouse-deduplication.md)

## Illustrated architecture

The three figures below are editable Mermaid sources in the repository; every label maps to the components and contracts described in this guide.

![D1 - Runtime deployment](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d1-runtime-deployment.png)

**D1 - Runtime deployment.** What shares a host and what can fail independently. Host processes sit above the Compose boundary; the PostgreSQL journal and its volume are the durable boundary, and the engine processes share the writer fence rather than the database host. [Full-size PNG](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d1-runtime-deployment.png) | [SVG](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d1-runtime-deployment.svg) | [editable Mermaid source](https://github.com/SergeyGer/Resilient-Core-Trading/blob/v1.4.2/deploy/diagrams/d1-runtime-deployment.mmd).

![D2 - Order and recovery sequence](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d2-order-recovery.png)

**D2 - Order and recovery sequence.** When the buyer may receive a receipt: only after COMMIT. The barrier, lost reply, old-writer termination, next epoch, same-key retry and stable fills are shown on one timeline. [Full-size PNG](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d2-order-recovery.png) | [SVG](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d2-order-recovery.svg) | [editable Mermaid source](https://github.com/SergeyGer/Resilient-Core-Trading/blob/v1.4.2/deploy/diagrams/d2-order-recovery.mmd).

![D3 - Post-trade data flow](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d3-post-trade-flow.png)

**D3 - Post-trade data flow.** Where an execution is counted. Raw broker deliveries and canonical business identity travel separately; `execution_id` is the deduplication key, and turnover, thresholds and reconciliation read the canonical path. [Full-size PNG](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d3-post-trade-flow.png) | [SVG](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d3-post-trade-flow.svg) | [editable Mermaid source](https://github.com/SergeyGer/Resilient-Core-Trading/blob/v1.4.2/deploy/diagrams/d3-post-trade-flow.mmd).

