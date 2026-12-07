# Release gates

A release is tagged only when its gate returns PASS. This page defines the required gate for each
milestone exactly as the binding specification states it, including the failure drills and the
ML/AI gates. The release process itself is in [`README.md`](README.md).

## Gate summary

| Milestone | Delivered scope | Required gate before tagging | Failure tests | ML / AI gates |
| --- | --- | --- | --- | --- |
| v0.1 Core | One- and two-fill fixtures, unit conversions and oracle; pure matching, journal transactions, snapshot, replay and a minimal order view | F01, F02, F04, F10 and F11 on core fields; run the single-fill regression and match the two-fill fixture in memory and from storage | F01, F02, F04, F10, F11 | None |
| v0.2 Recovery | Client and gateway receipts, status lookup, warm standby, fenced leadership, lost-reply barrier and visible retry timeline | Carry the v0.1 checks; add F03, F05 and the database/queue parts of F09; preserve all acknowledged commands and pass the failover RTO trials | F03, F05, F09 (database and queue parts) | None |
| v1.0 Post trade | Ordered relay, Avro contracts, durable deduplication, ClickHouse sink, buyer-limit monitor, evidence export and final UI | F01–F11 end to end; pass all numerical v1 performance gates, both USD fixtures, the offline runtime smoke and the public quickstart | F01–F11 | None |
| v1.1 Sentinel | Baselines, synthetic labels, online model and independent evaluation | Pass ML01 and ML02; repeat the v1 regression with the model enabled and disabled | v1 regression subset | ML01, ML02 |
| v2.0 Assistant | Offline provisioning, read-only incident tools, evidence validation and a held-out incident corpus | Pass AI01–AI03 and the v1 regression; all earlier released components pass their existing gates | v1 regression subset | AI01, AI02, AI03 |

Each gate includes the gates of the releases before it. A later release never trades an earlier
check for a new one.

## v0.1 Core

| Requirement | Detail |
| --- | --- |
| Drills | F01, F02, F04, F10 and F11 on core fields |
| Fixtures | The single-fill regression passes, and the two-fill fixture matches its golden output in memory and from durable storage |
| Contracts | Journal export v1 and canonical book v1 are stable enough for the verifier to read a run |
| Evidence | One immutable run directory per fixture with a PASS verdict and a complete reconciliation of the one-fill run |

F01 covers same-price FIFO, a partial fill and a cancel, replayed with and without a snapshot. F02
covers a stop before the command transaction commits, followed by a retry. F04 covers concurrent
identical commands and a reused key with a changed quantity. F10 covers a damaged snapshot and an
unrecoverable gap on a disposable copy. F11 covers the verifier's negative controls: a missing
fill, a repeated monetary contribution and swapped sellers.

## v0.2 Recovery

| Requirement | Detail |
| --- | --- |
| Carry | Every v0.1 check still passes |
| Drills | F03, F05 and the database and queue parts of F09 |
| Durability | All acknowledged commands are preserved; RPO = 0 |
| Timing | The failover RTO trials pass on the declared reference host, measured from the witnessed stop to the first durable response over three successful probes |

F03 stops the engine after commit and before the reply, then retries the filled buy from a
restarted client. F05 pauses the old writer, promotes the standby and resumes the old writer with
its stale epoch. The database and queue parts of F09 stop PostgreSQL, pause Kafka and fill the
ingress queue in separate trials; no new durable ACK is issued during the journal outage.

## v1.0 Post trade

| Requirement | Detail |
| --- | --- |
| Drills | F01–F11 end to end, on the same services and durable settings as the release |
| Fixtures | Both USD fixtures reconcile end to end at a common cut |
| Performance | All numerical v1 performance gates in the table below |
| Offline and public | The offline runtime smoke passes, and the public quickstart works from a fresh clone |

### Numerical v1 performance gates

Performances are measured on the named CPU-only Linux reference host, with actuals published
beside targets and the exact start and end of each measurement identified.

| Measure | v1 release target | Measurement boundary |
| --- | --- | --- |
| Steady input | ≥ 5,000 accepted new placements/s in each measured run | Unique accepted `PlaceLimit` commands divided by elapsed time; cancellations, retries and rejections tracked separately |
| Internal matching | p99 < 5 ms | From the engine starting ordered processing to the complete tentative match result; queue wait recorded separately |
| Durable client reply | p99 < 10 ms | From initial client send until the committed placement receipt reaches the client, in steady state |
| Gateway to Kafka | p99 < 15 ms | Gateway ingress to broker acknowledgement of an executed order's outbox event; matched orders only, with the sample count reported |
| Engine failover | RPO = 0; each required RTO < 3 s | The process-stop and new-writer boundary; accepted command IDs compared before and after each stop, with at least three witnessed stops |
| Report freshness | p50, p95, p99 and backlog drain time recorded | From durable fill to a ClickHouse result visible to the observer; an actual value is published for the release |

A healthy performance run also passes reconciliation, requires zero missing commands and zero
capacity rejections in the steady workload, and is repeated three times after a two-minute
warm-up with a ten-minute measurement window.

## v1.1 Sentinel

| Requirement | Detail |
| --- | --- |
| ML01 | On at least 40 positive and 40 normal held-out episodes: event-level recall ≥ 80 %, improvement over baseline ≥ 5 percentage points, at most 1 false alert per 10 normal session-hours, with at least 40 normal session-hours collected |
| ML02 | p99 local feature-ready scoring ≤ 2 ms on the declared CPU; event-to-alert p50/p95/p99, cold start, warm-up length, RAM and baseline results reported separately |
| Regression | The v1 regression passes with the model enabled and with it disabled |
| Evidence | Labelled corpus manifest, evaluator, per-episode results and the baseline comparison, or the recorded measured gap when the gate is missed |

If the candidate misses ML01 or ML02, the rolling-rate rule baseline is retained and the measured
gap is recorded. The release is not rescued by relaxing a threshold after the holdout results are
known.

## v2.0 Assistant

| Requirement | Detail |
| --- | --- |
| AI01 Correctness | Separate held-out incidents for an engine failure, a stalled analytics consumer and an ambiguous alarm, at least three variants per class; the expected cause or abstention and all cited evidence match the available signals |
| AI02 Timing | Initial complete report p95 ≤ 25 s from webhook receipt on a warm CPU-only model over at least 20 warm cases; cold start, first-token and alert delivery times recorded; final report within 60 s of the complete evidence window becoming available |
| AI03 Offline run | Outbound denial enforced across every service; with cached images and weights, a positive local health check, a denied outbound probe and a complete incident; no successful external connections and peak model service RSS ≤ 12 GB |
| Regression | The v1 regression passes, and every earlier released component passes its existing gate |

## Failure-test applicability

F01–F04 apply as soon as the corresponding capability exists. F05 is mandatory at v0.2. F06–F11
become release gates when their dependencies ship. The per-tag subset above is the release matrix;
a drill that is not yet applicable is named as deferred, not declared passed.

## Verdicts and gate evaluation

| Verdict | Meaning | Exit code |
| --- | --- | --- |
| PASS | All mandatory checks passed, expected traffic was nonzero and the reconciliation is complete | 0 |
| FAIL | A violated invariant or a missed measured target | 1 |
| BLOCKED | A missing dependency, an unavailable target host or incomplete evidence | 2 |

Gate evaluation runs by default: a release command that would report numbers without enforcing
the gate must be asked for explicitly. PASS requires nonzero expected traffic, so an empty run is
never a pass. FAIL means the system must change; BLOCKED means the environment or the evidence
must change, and the release stays untagged.


## Publication witness gate

A green workflow conclusion is not sufficient for tagging. The publication guard is bound to the exact
candidate SHA and, for v1.4.2 and later, requires the F07 same-offset sink witness from that candidate's
Analytics E2E run. The witness must include the candidate SHA, run ID, topic, partition, target offset,
insert-before-commit boundary, the same consumer group after restart, the committed position before and
after recovery, at least two same-offset delivery attempts, the physical row increase, two unique
executions, USD 66,000 turnover and PASS from both the core and analytical verifiers.

A missing witness, a wrong SHA, a failed assertion, a timeout, a skipped step or a corrupt/unreadable
artifact blocks publication. Positive and negative controls are exercised through the real guard by
`scripts/guard_controls.py`; the release keeps the guard JSON and the witness artifact.

## Evidence required for every tag

- The annotated tag and the full commit SHA, recorded in the release manifest.
- One immutable run directory per claimed gate, with the reproducible seed, Git SHA,
  configuration and reference host.
- `verdict.json` for the gate evaluation, with PASS, FAIL or BLOCKED and the reasons.
- The recorded intents and acknowledgements, the fault timeline, journal and stream positions,
  expected and observed results, differences and timings.
- The F07 publication witness artifact from the exact candidate SHA and the publication guard JSON
  with both required workflow URLs.
- Checksums for every attached artifact, and the pinned versions and image digests in the
  manifest.
- Release notes in English without dates, and the licence decision recorded in the manifest.
