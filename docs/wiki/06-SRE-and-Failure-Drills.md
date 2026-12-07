# SRE and Failure Drills

The demonstrator is operated, not just demonstrated. Every claimed property is exercised by a
named failure drill on the same services and the same durable settings as the release, and every
drill writes an immutable run directory with a verdict.

## ML Sentinel gates (v1.1)

The Sentinel gates run outside the failure matrix: `make ml-v1` generates the labelled corpus,
runs the independent evaluator (ML01 recall/improvement/false-alert budget, ML02 scoring latency,
cold start, warm-up and RAM) and repeats the v1.0 acceptance trade with the model enabled and
disabled. ML01 compares the candidate and the rule baseline at a matched false-alert budget on
identical holdout streams; thresholds are frozen before the holdout and the corpus manifest, the
evaluator and the per-episode results are committed with the release evidence.

## Assistant gates (v2.0)

`make v2-gate` runs the assistant gates: AI01 checks the cause (or abstention) and every cited
evidence item against the available signals for held-out incidents of three classes with at least
three variants per class; AI02 records cold start, first-token, initial-report p95 and final-report
latency on a warm CPU-only model; AI03 repeats a complete incident on an internal-only network and
requires a denied outbound probe, no successful external connections and a peak model RSS within the
declared bound. Evidence, report revisions and the query audit are written to an immutable run
directory.

## Failure matrix

The drills are fixed. F01–F04 apply as soon as the corresponding capability exists; F05 is
mandatory at v0.2; F06–F11 become release gates when their dependencies ship. The release matrix
defines the exact per-tag subset.

| ID | Fault or input | Pass condition | First gate |
| --- | --- | --- | --- |
| F01 | Same-price FIFO, partial fill and cancel. Replay with and without a snapshot. | Per-fill IDs and prices, queue order, totals and book hash equal the reference. | v0.1 |
| F02 | Stop the engine before the command transaction commits, then retry. | The command eventually has one receipt. Its executions appear once logically. | v0.1 |
| F03 | Stop after commit and before the reply. Restart the client and retry the filled buy. | The original receipt and fill IDs return. No new order, fill or outbox effect. | v0.2 — implemented and gated |
| F04 | Send identical commands concurrently. Reuse a key with changed quantity. | All identical calls converge. The changed request conflicts and changes no state. | v0.1 |
| F05 | Pause the old writer, promote the standby, resume the old writer with its stale epoch. | The old writer cannot commit. Subsequent accepted sequences and owner epochs are auditable. | v0.2 — implemented and gated |
| F06 | Stop the relay before publishing, then after broker acknowledgement but before cursor commit. | The backlog drains to the end marker. Legitimate executions and canonical turnover match. | v1.0 — implemented and gated |
| F07 | Stop the sink after insertion before offset commit. Separately republish F2 at a new offset. | Both recoveries preserve the same two business fills, one warning and USD 66,000. | v1.0 — implemented and gated |
| F08 | Send the same execution ID with changed economic terms. Remove a limit or break a schema. | Quarantine or explicit data-quality error. Projection and verification show an incomplete or failed state. | v1.0 — implemented and gated |
| F09 | Stop PostgreSQL, pause Kafka and fill the ingress queue in separate trials. | No new durable ACK during the journal outage. Kafka backlog and explicit load rejections are visible. | v0.2: database part gated; v1.0: Kafka backlog and ingress refusal gated |
| F10 | Damage the latest snapshot, then test an unrecoverable journal gap on a disposable copy. | The valid predecessor and suffix restore correctly. A gap blocks readiness. | v0.1 |
| F11 | Feed the verifier a missing fill, a repeated monetary contribution and swapped sellers. | Each corrupted case exits nonzero and identifies the affected field or execution. | v0.1 |

### How a drill is run

Test-only barriers are armed at named commit and delivery boundaries. The harness observes that
the condition was reached before stopping a designated local process, so a drill cannot pass by
stopping nothing. Fault controls require an explicit local test profile; they are not reachable
from a normal deployment.

A drill that changes a number is not a drill. If a stop lands in the wrong place, the run is
discarded and re-run with the barrier, not reinterpreted afterwards.

## Common-cut verification

A run is compared at one declared cut, not at whatever each component happens to show.

1. The driver writes an immutable manifest of intended commands, expected order, selected fault
   boundaries and fixture expectations.
2. A separate client observer records sends, replies and ambiguous timeouts.
3. Input stops at a named sequence and a terminal marker is recorded through each required
   stream.
4. The run waits for Kafka and the ClickHouse projection to reach the cut, with a finite
   timeout.

The verifier independently computes fills from the fixture or reference matcher, recomputes
turnover with integer arithmetic, and reads the journal, the client results, the canonical stream
and the ClickHouse output. It compares each fill ID and both counterparties, price, quantity,
remaining queue order, alert IDs and totals by session and buyer, and reconciles every client
intent to an accepted, rejected or explicitly unresolved outcome.

A release report lists which records disagree, the source positions compared and the first
mismatching identifier. A missing terminal marker or incomplete input is visible as an incomplete
run. An observed monetary or identity mismatch is a failed run.

## Readiness and observability

Instrument ingress, commit, relay publish, stream processing and sink visibility with
OpenTelemetry. Carry trace and execution identifiers in structured logs. Restrict metric labels
to bounded values such as book, stage, outcome and role; a buyer identifier or an execution ID in
a label would create unbounded cardinality.

Distinguish four different questions:

| Question | Signal | Failure shown as |
| --- | --- | --- |
| Is the process alive? | Liveness probe and process uptime | Down, with the last successful scrape timestamp |
| Can this process accept writes? | Leader write readiness with the active epoch | Not ready, with the epoch and owner it believes |
| Is the follower current? | Follower catch-up watermark against the committed sequence | Lagging, with the gap in sequences |
| Is the report current? | Sink watermark and projection position | Unknown or stale, with the last timestamp |

A missing scrape or a stalled projection displays unknown or stale with its last timestamp; it
never displays a zero. Ambiguous requests are counted separately until resolved, so an uncertain
client outcome is visible rather than silently reclassified as a success or a failure.

Grafana shows offered, accepted and rejected requests, latency distributions, active epoch,
replica lag, outbox age, Kafka lag, sink watermark and actual discrepancies. Alerts fire on a
sustained decline in accepted traffic, a growing backlog, leader unavailability and verification
discrepancies, and each alert links a relevant runbook and trace.

## Evidence directory format

One immutable directory per run:

| Entry | Content |
| --- | --- |
| `manifest.json` | Run identity, reproducible seed, Git SHA, configuration and reference host |
| Intents and acknowledgements | What the driver sent and what the client observed, including ambiguous timeouts |
| Fault timeline | Which barrier fired, when the process was stopped and when it was restarted |
| Journal and stream positions | Committed sequence, export metadata, Kafka offsets and terminal markers |
| Expected and observed results | Fixture expectations beside the observed money, identities and book |
| Differences | Every disagreement with the first mismatching identifier |
| Timings | Measured intervals with the clock and boundary used for each |
| `verdict.json` | PASS, FAIL or BLOCKED with the reasons and the gate identifiers |

The run directory is evidence: it is written once and never edited. A corrected run is a new
directory with its own identifier, and the release report names both. A compact example lives in
the repository; full release artifacts are attached to the tag with checksums.

## Verdict semantics

| Verdict | Meaning | Exit code |
| --- | --- | --- |
| PASS | All mandatory checks passed, expected traffic was nonzero and the reconciliation is complete | 0 |
| FAIL | A violated invariant or a missed measured target | 1 |
| BLOCKED | A missing dependency, an unavailable target host or incomplete evidence | 2 |

Gate evaluation runs by default, so a command that would print the numbers without enforcing the
gate has to be asked for explicitly. PASS requires nonzero expected traffic — an empty run is not
a pass. FAIL is reserved for a violated invariant or a missed target; a missing dependency is
BLOCKED, not FAIL, because the difference decides whether to fix the system or the environment.

## Runbooks

| Condition | Runbook |
| --- | --- |
| The client has no reply and the outcome is ambiguous | [Lost client reply](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/runbooks/lost-client-reply.md) |
| An old writer still believes it owns the book | [Stale writer](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/runbooks/stale-writer.md) |
| The outbox is not reaching Kafka | [Stopped relay](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/runbooks/stopped-relay.md) |
| The projection is behind the stream | [Lagging sink](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/runbooks/lagging-sink.md) |
| A buyer has no usable limit for the session | [Missing limit](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/runbooks/missing-limit.md) |
| Recovery cannot verify the newest snapshot | [Corrupt snapshot](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/runbooks/corrupt-snapshot.md) |
| The local model or its service is unavailable | [Unavailable local model](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/runbooks/unavailable-local-model.md) |

Each runbook contains the signal, a read-only diagnostic, the supported recovery action and the
check that proves recovery, followed by an escalation and rollback note. Operators and the
incident assistant follow the same structure.

## Related documents

- [Deployment and Releases](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Deployment-and-Releases) — profiles and the commands that run the drills.
- [Architecture and Contracts](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Architecture-and-Contracts) — the commit protocol and the journal export contract.
- [`docs/releases/release-gates.md`](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/releases/release-gates.md) — the per-tag subset of the matrix.

## Illustrated failure and audit paths

These diagrams show the exact evidence paths behind the failure matrix and the public replay; use them when reviewing a drill or a release manifest.

![D4 - Sink failure sequence](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d4-sink-failure.png)

**D4 - Sink failure sequence.** How the precise F07 boundary is witnessed: record N is delivered, ClickHouse acknowledges the durable insert while the committed next offset is still at or before N, the worker crashes, restarts with the same group and the identical partition/offset is presented again. An intentional new-offset republication is a separate record. [Full-size PNG](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d4-sink-failure.png) | [SVG](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d4-sink-failure.svg) | [editable Mermaid source](https://github.com/SergeyGer/Resilient-Core-Trading/blob/v1.4.2/deploy/diagrams/d4-sink-failure.mmd).

![D5 - Observability and evidence](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d5-observability-evidence.png)

**D5 - Observability and evidence.** How a reviewer audits the film: producers feed the journal and Kafka, the interfaces and independent verifiers read those stores, and the run manifest links the run ID, timestamps and evidence files. [Full-size PNG](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d5-observability-evidence.png) | [SVG](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d5-observability-evidence.svg) | [editable Mermaid source](https://github.com/SergeyGer/Resilient-Core-Trading/blob/v1.4.2/deploy/diagrams/d5-observability-evidence.mmd).

