# Resilient Core Trading

A synthetic EUR/USD execution venue that demonstrates how to keep a client order, its fills
and its post-trade accounting correct across retries, process failure and duplicate event
delivery.

The project exists to reproduce one specific incident and prove exactly what a correct system
must observe:

> A buyer's limit order is fully filled and durably committed, but the client never receives
> the reply. The operator must distinguish **two genuine partial fills** from a **repeated
> delivery** of the second fill, and must show the exact notional counted against the buyer's
> post-trade limit.

The reference scenario ends with two unique fills, **USD 66,000** buyer turnover, **82.5 %**
limit utilization, exactly **one** 80 % warning and **zero** 100 % alerts.

## Repository status

| Release | Scope | Status |
| --- | --- | --- |
| v0.1 Core | One book, durable journal, exact replay, minimal operator view, reference matcher and fixtures | [Released](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v0.1.0) |
| v0.2 Recovery | Client/gateway receipts, warm standby, fenced leadership, lost-reply recovery | [Released](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v0.2.0) |
| v1.0 Post trade | Kafka, Avro, ClickHouse, limit monitor, operator console, public release | [Released](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v1.0.0) |
| v1.1 Sentinel | ML anomaly detector for unusual utilization velocity, rule baseline, determinism and held-out evaluation | [Released](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v1.1.0) |
| v2.0 Assistant | Offline incident investigation assistant with a local model, fixed read-only query catalogue, validated JSON reports and offline isolation | [Released](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v2.0.0) |
| v1.3 Acceptance certificate | Independently graded v1.0 acceptance certificate on the declared host class under the owner-accepted targets of ADR 0010 | [Released](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v1.3.0) |

The operator console and the implemented observability surface (Java console page, Prometheus,
Grafana and Loki, structured trace/execution identifiers) are recorded in
[ADR 0012](docs/adr/0012-operator-console-and-observability.md).

The full development and acceptance specification is versioned in
[`docs/specification/`](docs/specification/). The DOCX file is the binding document; a
reviewable Markdown transcription is generated from it.

## What is implemented (v0.1 Core)

- Pure single-book matcher with integer tick/lot units, FIFO priority, partial fills, cancel
  rules, self-match handling and checked arithmetic.
- PostgreSQL durable journal: single-writer transaction, epoch/lease fencing, contiguous
  sequence allocation, command/receipt/event/outbox rows, idempotency keys with canonical
  request digests.
- Versioned snapshots with checksum and canonical book hash; replay from a valid snapshot plus
  the committed suffix; readiness blocks on a sequence or event-index gap and names the first
  failing sequence.
- CLI receipts (`place`, `cancel`, `get-command`, `get-order`, `script`, `export`, `replay`,
  `snapshot`, `seed`, `reset`) and test-only fault barriers at commit and reply boundaries.
- Independent Java test oracle with sorted level lists and FIFO sub-lists, cross-checked against
  production matching after every command on seeded generated workloads.
- Independent Python verifier (standard library only) that recomputes fills, counterparties,
  money and alerts, validates the canonical book hash and reconciles every client intent; its
  negative controls prove a removed fill, a double-counted fill and swapped sellers fail the run.
- Minimal read-only operator view that shows the pinned context, book, unique fills, receipts and
  the buyer limit projection on one screen.
- Evidence export contract (`docs/contracts/journal-export-v1.md`) and canonical book contract
  (`docs/contracts/canonical-book-v1.md`), golden fixtures and CI gates.

### v0.2 Recovery additions

- Versioned Protobuf gRPC contract with five client operations and generated Java stubs.
- Client gateway with signed local HS256 JWTs, trader/viewer/operator roles, per-client token
  bucket, bounded ingress queue, writer discovery from the fence row and bounded retry that
  preserves the original command ID across a leader change.
- Long-running engine daemons with lease renewal, fresh-epoch promotion, catch-up through the
  committed boundary and stale-writer rejection at storage.
- Java sample client that persists the generated command ID before the first send and retries the
  identical intent after an ambiguous outcome.
- Lost-reply acceptance trial and three witnessed failover RTO trials; F03, F05 and the database
  part of F09 pass with evidence attached to the release.

### v1.0 Post-Trade additions

- Versioned Avro contracts registered with Schema Registry and a single active outbox relay with
  broker-acknowledged cursors, backlog visibility, limit seeding and terminal markers.
- Kafka Streams job with `exactly_once_v2`, execution-ID deduplication, conflicting-payload
  quarantine, canonical executions and the post-trade limit monitor (turnover, utilization and
  threshold alerts at the frozen limit version).
- Official ClickHouse Kafka Connect Sink with exactly-once state in ClickHouse Keeper, an
  idempotent ReplacingMergeTree schema and deduplicated read views.
- Independent analytical verifier, v1.0 operator console, F06-F09 failure matrix and the
  benchmark protocol driver; the analytical end-to-end gate is a scheduled workflow.

### v1.1 Sentinel additions

- Optional Sentinel service that consumes canonical executions and reference limits, computes
  versioned rolling features over event timestamps, and publishes review signals to
  `sentinel.alerts.v1`. It never blocks execution or post-trade notifications and keeps running as
  the rule baseline when the model is disabled or offline.
- One online Half-Space Trees candidate plus the calibrated rolling-rate rule baseline; both are
  compared at a matched false-alert budget. Sibling fills of the same parent order are grouped in
  the split-order feature, and deterministic data-quality checks cover missing fields, schema
  inconsistency and null-rate shifts.
- Deterministic corpus generator with separate training, calibration and holdout seeds, an
  independent evaluator that freezes thresholds before the holdout, per-episode results and the
  ML01/ML02 release evidence; the v1 regression is repeated with the model enabled and disabled.

### v2.0 Assistant additions

- Offline v2 profile: Prometheus, Alertmanager and Loki next to the pre-staged quantized 7B Ollama
  model and embedding model, with a committed runbook/ADR search index and a read-only assistant
  container.
- Alertmanager sends a structured incident ID and witnessed time; the assistant queries telemetry
  through a fixed read-only catalogue (PromQL subset, LogQL subset, optional trace lookups), asks
  the local model for a hypothesis, validates a JSON-first report and renders Markdown. Initial and
  final revisions are preserved with as-of timestamps, evidence links and missing signals;
  `INSUFFICIENT_EVIDENCE` reports name the missing signals and a deterministic summary is labelled
  when inference is unavailable.
- Held-out incident corpus (engine failure, stalled analytics consumer, ambiguous alarm, at least
  three variants per class), an offline isolation profile with outbound denial and the AI01-AI03
  gate evidence.

See the [Wiki](https://github.com/SergeyGer/Resilient-Core-Trading/wiki) for the guides that
accompany each release. The working slices are documented as GitHub issues and shipped as
tagged releases; every release attaches its acceptance evidence to the tag.

## Releases

| Tag | Scope | Evidence |
| --- | --- | --- |
| [v0.1.0](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v0.1.0) | Core journal, replay, verification and operator view | Release manifest, checksums and evidence archive attached to the tag |
| [v0.2.0](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v0.2.0) | Fenced leadership, gRPC gateway receipts and lost-reply recovery | Release manifest, checksums, lost-reply verdict, recovery matrix and evidence archive |
| [v1.0.0](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v1.0.0) | Kafka, ClickHouse, post-trade limit monitor, operator console and public release | Acceptance trade with repeated delivery, independent analytical verdict, F06-F09 matrix, benchmark actuals and evidence archive |
| [v1.1.0](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v1.1.0) | ML Sentinel anomaly detector with a rule baseline and held-out evaluation | ML01/ML02 evidence with the committed corpus manifest, per-episode results, data-quality checks, and the v1 regression with the model enabled and disabled |
| [v2.0.0](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v2.0.0) | Offline incident investigation assistant | AI01 held-out incident correctness, AI02 warm/cold timing, AI03 offline isolation with outbound denial, plus the v1 regression re-run |
| [v1.3.0](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v1.3.0) | Acceptance certificate on the declared host class (no functional change) | Three graded steady runs, burst, three witnessed failovers with RPO/RTO, replay and independent trade reconciliation; full archive and acceptance matrix attached to the tag |
| [v1.3.1](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v1.3.1) | Reproducible Sentinel and assistant evidence on the candidate | ML01/ML02 and data quality PASS, v1 regression with the model on and off PASS, AI01 9/9, AI02 cold/warm timings, AI03 offline PASS, all pinned to one clean candidate commit |
| [v1.3.2](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v1.3.2) | Retained-session command identity, versioned delivery metadata and combined failure evidence | Duplicate/conflict oracle tests, F03/F07 combined run (lost reply, failover, three raw deliveries, exact sink boundary), F08 missing-limit restore+replay, schema compatibility and verifier negative controls |
| [v1.3.3](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v1.3.3) | Bounded durable group-commit fault evidence | Stop-before-commit barrier, locked-fence slow flush, explicit queue-full backpressure and promotion with an in-flight batch, each with observed durable counters |
| [v1.3.4](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v1.3.4) | Report-freshness and gateway-to-Kafka acknowledgement instruments | Measured per-run gateway-to-Kafka histograms and durable-fill-to-ClickHouse-visible freshness percentiles, gated on the performance profile and recorded on the declared host class |
| [v1.4.0](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v1.4.0) | Public demo video, social preview and final programme acceptance (no functional change) | Two-minute English-voiced 1080p walkthrough generated from a live run, console frames, core and analytical verifier PASS, failover retry DUPLICATE, and the WP01-WP06 programme status |

Every release tags a commit whose quality gates pass and attaches its acceptance evidence,
including the machine-readable failure-matrix result and independent verifier verdicts. The public
demo video and its production method are documented in
[the demo-video note](docs/releases/demo-video.md).

The v1.0 numerical performance gate is certified in two host classes under ADR
[0008](docs/adr/0008-reference-host-performance-limits.md),
[0009](docs/adr/0009-64gib-certification-host.md) and
[0010](docs/adr/0010-accepted-v1-targets-declared-host.md): the declared host class is certified by
`make certify-v1` (at least 1,000 accepted placements/s and durable p99 at most 2,500 ms in three
graded runs), while the original 5,000/s and p99 limits remain the capacity goal for the designated
performance host certified by `make certify-laptop`.

## Layout

| Path | Contents |
| --- | --- |
| `services/` | Domain, engine and daemons, client gateway, sample client, console and optional extensions |
| `contracts/` | Versioned Protobuf contract module and Avro analytical schemas with compatibility fixtures |
| `fixtures/` | Golden inputs and expected outputs for the acceptance and regression cases |
| `tests/` | Independent oracle, Python verifier, integration and negative-control suites |
| `deploy/` | Compose profiles for core, analytics and optional AI environments; ClickHouse schema and connector configurations |
| `scripts/` | Fixture drivers, verification entry points, diagnostics and load tools |
| `docs/` | Specification, wiki sources, architecture decision records and runbooks |
| `releases/` | Release manifests, checksums and indexed evidence |
| `evidence/` | Immutable run directory format and a committed example |

## Quickstart (v0.1)

Prerequisites: Docker with Compose, JDK 21, Maven, Python 3.12. Linux or Windows 11 with Docker
Desktop + WSL2. Nothing is installed globally except those tools.

```bash
make up-core     # start the minimal Compose profile (PostgreSQL journal) and apply migrations
make demo        # run the two golden fixtures in fresh namespaces and write evidence under runs/
make verify      # re-run the independent verifier against the current run and print the verdict
make chaos-test  # run the core failure matrix (F01, F02, F04, F10, F11)
make demo-recovery  # v0.2: lost reply, promotion, recovery and RTO trials
make chaos-recovery # v0.2: F03, F05 and the database part of F09
make down        # stop services and preserve evidence and volumes
```

v1.0 adds the analytical profile:

```bash
make up-v1        # Kafka, Schema Registry, ClickHouse, Kafka Connect, relay, streams, console
make demo-v1      # acceptance trade, repeated delivery, common cut and independent verification
make chaos-v1     # F06-F09 failure matrix
make bench-v1     # durable-reply throughput and latency actuals on this host
make console-v1   # print the operator console URL (http://127.0.0.1:18080/)
make ml-v1        # v1.1: corpus, ML01/ML02 evaluation and the v1 regression in both modes
make down-v1      # stop the analytical profile
```

The v2.0 offline assistant profile:

```bash
make v2-index     # build the local runbook/ADR embedding index
make v2-up        # Prometheus, Alertmanager, Loki, telemetry player, Ollama and the assistant
make v2-gate      # AI01 correctness, AI02 timing and AI03 offline isolation
make v2-down      # stop the v2 profile
```

`make demo` prints the evidence directory and a PASS/FAIL/BLOCKED verdict. A passing v0.1 run
reports, for the acceptance fixture:

- two unique executions `fx1/3/1` and `fx1/3/2` (sellers S1 and S2, 300 lots each at 1.1000),
- S2 resting 400 lots (40,000 EUR),
- buyer turnover USD 66,000 with utilization 8,250 bps,
- exactly one 80 % warning and zero 100 % alerts,
- a canonical book hash equal to the golden fixture.

The read-only operator view is served with `make console` at `http://127.0.0.1:8080/`.

Release v1.0 adds `make up-v1`, `make bench` and the full F01-F11 matrix; release v2.0 adds
`make up-v2` and `make offline-verify`.

## Engineering principles

- One writer orders all EUR/USD commands; a PostgreSQL transaction makes results recoverable.
- ACK means a committed transaction on the shared durable journal, never an in-memory write.
- Business identities (order ID, execution ID, command ID) are stable across retries,
  leader changes and analytical replays.
- The journal is authoritative for executions; analytics consume committed events
  asynchronously and reconcile against a common cut.
- Verification is independent: a separate oracle and verifier recompute fills, counterparties
  and money with integer arithmetic.
- Every work item starts from a failing test and ends with independently inspectable evidence.

## Security

`SECURITY.md` describes the supported reporting path. The repository is configured with
Dependabot alerts, Dependabot security updates, secret scanning with push protection and main
branch protection. Dependency, workflow and container updates are pinned through
Dependabot configuration.

Local development secrets are never committed: `.git-token` and `.env` files are ignored.

## Licence

Apache-2.0, confirmed by the project owner. See [`LICENSE`](LICENSE) for the licence text.
and `docs/releases/` for the release manifest that records the final choice.
