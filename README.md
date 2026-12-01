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
| v0.1 Core | One book, durable journal, exact replay, minimal operator view, reference matcher and fixtures | In progress |
| v0.2 Recovery | Client/gateway receipts, warm standby, fenced leadership, lost-reply recovery | Planned |
| v1.0 Post trade | Kafka, Avro, ClickHouse, limit monitor, operator console, public release | Planned |
| v1.1 Sentinel | Optional ML anomaly detection with held-out evaluation | Planned |
| v2.0 Assistant | Local read-only incident investigation assistant | Planned |

The full development and acceptance specification is versioned in
[`docs/specification/`](docs/specification/). The DOCX file is the binding document; a
reviewable Markdown transcription is generated from it.

## What is implemented

See the [Wiki](https://github.com/SergeyGer/Resilient-Core-Trading/wiki) for the guides that
accompany each release: overview and streaming demo, domain and units, architecture and
contracts, architecture decisions, analyst and AI extensions, SRE and failure drills, and
deployment and releases.

The working slices are documented as GitHub issues and shipped as tagged releases. Every
release attaches its acceptance evidence to the tag.

## Layout

| Path | Contents |
| --- | --- |
| `services/` | Gateway, engine, relay, risk processor, console and optional extensions |
| `contracts/` | Versioned Protobuf and Avro schemas with compatibility fixtures |
| `fixtures/` | Golden inputs and expected outputs for the acceptance and regression cases |
| `tests/` | Independent oracle, Python verifier, integration and negative-control suites |
| `deploy/` | Compose profiles for core, analytics and optional AI environments |
| `scripts/` | Fixture drivers, verification entry points, diagnostics and load tools |
| `docs/` | Specification, wiki sources, architecture decision records and runbooks |
| `releases/` | Release manifests, checksums and indexed evidence |
| `evidence/` | Immutable run directory format and a committed example |

## Quickstart

The commands are introduced by the release that implements them. The end-state interface is:

```bash
make up-core     # start the minimal Compose profile, apply migrations, seed principals and limits
make demo        # run the scripted acceptance trade in a fresh namespace
make verify      # verify the current run (or an explicit RUN_ID) and print the verdict
make down        # stop services and preserve evidence and volumes
```

Release v1.0 adds `make up-v1`, `make chaos-test` and `make bench`; release v2.0 adds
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

Provisional: Apache-2.0 until the project owner confirms the release licence. See `LICENSE`
and `docs/releases/` for the release manifest that records the final choice.
