# Deployment and Releases

The certified deployment is Compose on one Linux host. A reviewer runs the core profile on a
laptop; a performance reviewer reproduces the recorded load profile on the declared reference
host. Both use the same versioned schemas and the same commit settings.

## Compose profiles

| Profile | Command | Contents | Release | State |
| --- | --- | --- | --- | --- |
| `core` | `make up-core` | PostgreSQL journal with migrations on a persistent volume; the engine, fixture seeder and minimal operator view run from the built artifacts | v0.1 | Released |
| `v1` | `make up-v1` | PostgreSQL journal, Kafka in KRaft mode, Schema Registry, ClickHouse with Keeper, the official ClickHouse Kafka Connect Sink, the outbox relay, the Kafka Streams job, the engine daemons, the gRPC gateway, the ML Sentinel and the operator console | v1.0 / v1.1 | Released |
| `v2` | `make v2-up` | The offline incident-assistant profile: Prometheus, Alertmanager, Loki, the incident telemetry player, the pre-staged local Ollama model and embedding model, and the read-only assistant container | v2.0 | Released |

The authoritative service list and port map live in `deploy/compose`, which is the single
definition of each profile. Profiles are not mixed: a fault control or test identity from a local
test profile is never present in a normal deployment.

Startup applies migrations, seeds synthetic principals and limits, and then waits for readiness.
Repeated startup preserves the active dataset; it does not reseed over existing state.

## Prerequisites

| Requirement | Version and notes |
| --- | --- |
| Docker | Docker Engine with Compose v2; Docker Desktop on Windows and macOS |
| Java | JDK 21 for building and running the services |
| Maven | Current Maven 3.x, used by the build |
| Python | Python 3.12 for the verifier and the diagnostics; the verifier uses the standard library only |

Performance certification additionally needs the named CPU-only Linux reference host. Published
targets are release criteria awaiting measurements on that host; results from a laptop or from a
Windows host are useful for development but are not release evidence.

## Commands

The commands are introduced by the release that implements them. The table below is the acceptance
interface: a command is usable when the release that introduces it is tagged, and commands for an
untagged release describe acceptance criteria rather than current capability. The end-state
interface is:

| Command | Required behaviour |
| --- | --- |
| `make up-core` | Start the minimal Compose profile, apply migrations, seed synthetic principals and limits, wait for readiness. Repeated startup preserves the active dataset. |
| `make up-v1` | Start the complete v1 profile with the same startup contract, including the relay, streams job, engine daemons, gateway and console. |
| `make demo-v1` / `make chaos-v1` | Run the v1.0 acceptance trade with a repeated delivery, or the F06-F09 failure matrix, and write an immutable run directory. |
| `make bench-v1` | Record durable-reply throughput and latency actuals with the exact measurement boundaries and environment. |
| `make ml-v1` | Generate the labelled corpus, run ML01/ML02 evaluation and repeat the v1 regression with the Sentinel model enabled and disabled. |
| `make v2-index` | Build the local runbook/ADR embedding index for the assistant. |
| `make v2-gate` | Run the assistant gates AI01, AI02 and AI03 with the committed incident corpus and write the evidence directory. |
| `make demo` | Run the scripted trade in a fresh namespace. v0.1 supports the one-fill fixture without Kafka. |
| `make verify` | Verify the current run or an explicit `RUN_ID`. Print the evidence path and the exit verdict. |
| `make chaos-test` | Run the failure matrix, or a named subset of it, and write an immutable run directory. Requires the explicit local test profile. |
| `make bench` | Run the documented load protocol on the declared reference host and write an immutable run directory. |
| `make up-v2` | Start the offline profile from staged images, model weights, embeddings and runbooks. |
| `make offline-verify` | Complete a local incident while outbound access is blocked and record the observed egress result. |
| `make down` | Stop services and preserve evidence and persistent volumes. |

`make down` never destroys evidence or the journal volume. Resetting a dataset is a separate,
explicit command that operates on an identified demo namespace; it is not part of the normal
stop path.

## Quickstart on Linux

```bash
git clone https://github.com/SergeyGer/Resilient-Core-Trading.git
cd Resilient-Core-Trading

make up-core     # start PostgreSQL and the engine, apply migrations, seed principals and limits
make demo        # run the scripted trade in a fresh namespace
make verify      # print the evidence path and the verdict; exit 0 means PASS
make down        # stop services, keep evidence and volumes
```

The v1.0 analytical profile is started and reproduced with:

```bash
make up-v1       # analytical profile including Kafka, ClickHouse and the operator console
make demo-v1     # acceptance trade, repeated delivery, common cut and independent verification
make chaos-v1    # F06-F09 failure matrix
make bench-v1    # recorded durable-reply actuals on this host
make console-v1  # operator console URL
make ml-v1       # ML01/ML02 evidence and the v1 regression in both model modes
make down-v1     # stop the analytical profile
```

The v2.0 offline assistant profile is started and verified with:

```bash
make v2-index    # build the local runbook/ADR embedding index
make v2-up       # Prometheus, Alertmanager, Loki, telemetry player, Ollama and the assistant
make v2-gate     # AI01 correctness, AI02 timing and AI03 offline isolation
make v2-down     # stop the v2 profile
```

`make verify` accepts a recorded run, for example `make verify RUN_ID=<id>`, so a reviewer can
re-evaluate evidence without repeating the trade. The command prints the evidence directory
before the verdict, and the verdict is also in `verdict.json`.

v0.1 runs the core profile and supports the one-fill fixture without Kafka. The acceptance case's
two-fill output must match in memory and from durable storage before the v0.1 tag, and steps 4
and 5 of the acceptance trade require the v0.2 and v1.0 profiles respectively.

For the complete v1 demonstration:

```bash
make up-v1
make demo
make chaos-test
make verify
make bench        # reference host only
make down
```

## Windows 11 quickstart

Use Docker Desktop with the WSL2 backend and the same Linux Compose configuration; there is no
separate Windows profile.

1. Install Docker Desktop and enable the WSL2 backend. Install a WSL2 Linux distribution and keep
   it current.
2. Install JDK 21, Maven and Python 3.12 inside the WSL2 distribution, not only on Windows.
3. Clone the repository inside the Linux filesystem — for example under the WSL2 home directory
   rather than under `/mnt/c` — so bind mounts, file watching and line endings behave like the
   reference Linux host.
4. Run `docker compose version`, then run every `make` command from the WSL2 shell in the
   repository root.

Two Windows-specific failure modes are worth naming. Files checked out with CRLF line endings can
break shell entry points; the repository enforces LF with `.gitattributes`, so do not override
it. And the Docker daemon must be running before `make up-core`, otherwise readiness waiting
fails rather than reporting a configuration error.

The demo UI and the fault controls are exposed on loopback by default. Keep them there: the
demonstrator uses synthetic identities and locally issued test credentials, and it is not
hardened for exposure to an untrusted network.

## Releases

Releases are cut one at a time. A tag is created only when that release's gate passes, and the
tag points at a commit whose CI run and evidence directory are recorded. Release notes are
written in English without dates, and the licence decision is recorded in the manifest.

| Tag | Scope | Gate |
| --- | --- | --- |
| `v0.1` | One book, durable journal, exact replay, minimal operator view, reference matcher and fixtures | F01, F02, F04, F10, F11 on core fields; single-fill regression; two-fill fixture matched in memory and from storage |
| `v0.2.0` — released | Two engine processes sharing a fenced journal on one host; client retries after a lost reply | v0.1 checks plus F03, F05 and the database part of F09; RPO = 0 and the failover RTO trials |
| `v1.0.0` — released | Kafka, Avro, ClickHouse, post-trade limit monitor, operator console and public release | F01-F11 end to end; both USD fixtures through the analytical projection; independent analytical verifier; benchmark actuals recorded |
| `v1.1.0` — released | ML Sentinel anomaly detector: versioned rolling features, online Half-Space Trees candidate, calibrated rule baseline and held-out evaluation | ML01 and ML02 pass with the committed corpus manifest and per-episode results; deterministic data-quality checks pass; v1 regression passes with the model enabled and disabled |
| `v2.0.0` — released | Offline incident investigation assistant: local model runtime, fixed read-only query catalogue, JSON-first validated reports, offline isolation | AI01, AI02 and AI03 pass with the held-out incident corpus, report revisions, query audit and offline evidence; the v1 regression is re-run |
| `v1.3.0` — released | Acceptance certificate on the declared host class; no functional change | Three graded steady runs, burst, three witnessed failovers with RPO/RTO, replay and independent trade reconciliation; evidence archive and acceptance matrix attached to the tag |
| `v1.3.1` — released | Reproducible Sentinel and assistant evidence on one candidate commit | ML01/ML02 and data quality PASS, v1 regression in both Sentinel modes PASS, AI01 9/9, AI02 cold/warm timings, AI03 offline isolation PASS, provenance digests in the manifest |
| `v1.3.2` — released | Retained-session command identity, delivery metadata and combined failure evidence | Duplicate/conflict oracle tests, F03/F07 combined run with lost reply and exact sink boundary, F08 missing-limit restore+replay, schema compatibility and verifier negative controls |
| `v1.3.3` — released | Bounded durable group-commit fault evidence | Stop-before-commit barrier, locked-fence slow flush, explicit queue-full backpressure and promotion with an in-flight batch, each with observed durable counters |
| `v1.3.4` — released | Report-freshness and gateway-to-Kafka acknowledgement instruments | Measured gateway-to-Kafka histograms and durable-fill-to-ClickHouse-visible freshness percentiles, gated on the performance profile and recorded on the declared host class |
| `v1.4.0` — released | Public demo video, social preview and final programme acceptance | Two-minute English-voiced 1080p walkthrough generated from a live run, console frames, core and analytical verifier PASS, failover retry DUPLICATE, and the WP01-WP06 programme status |
| `v1.4.1` — released | Tested-SHA publication guard, additive receipt business outcome, F07 same-offset sink witness, selected-buyer read-only replay, Kafka/ClickHouse/Grafana recording interfaces, landing-page migration and D1-D5 figures, and the two-minute 1080p60 primary film | CI and Analytics E2E green on the exact tag SHA; publication guard PASS; receipt matrix R2.1-R2.6; same-offset crash redelivery witnessed; independent verifiers PASS; release assets and captions verified |
| `v1.4.2` — released | Presentation and evidence corrective patch for the v1.4.1 review: mandatory F07 witness gate, detached authoritative evidence index and clean-directory verifier, same-run replay A1-A3, isolated three-interface incident evidence A2, timeline-driven measured film M1-M2, V1-V6 recut, direct signed-out playback and pinned/corrected diagrams D1-D2 | CI and Analytics E2E green on the exact tag candidate; publication guard PASS with same-offset witness; evidence index and SHA256SUMS verified from a fresh download directory; signed-out desktop/phone playback PASS; independent secondary film review PASS; v1.4.0/v1.4.1 preserved, no new capacity claim |
| `v1.0` | Kafka, ClickHouse, post-trade limit monitor, operator console and public release | F01–F11 end to end; all numerical v1 performance gates; both USD fixtures; offline runtime smoke; public quickstart |
| `v1.1` | Optional ML anomaly detector | ML01 and ML02; v1 regression with the model enabled and disabled |
| `v2.0` | Local read-only incident assistant | AI01–AI03 and the v1 regression; earlier components keep passing their existing gates |

Released tags include the original slices (`v0.1.0`, `v0.2.0`, `v1.0.0`, `v1.1.0`, `v2.0.0`) and the
performance/corrective line (`v1.3.0` through `v1.3.4`, `v1.4.0`, `v1.4.1`, `v1.4.2`). The current
release is `v1.4.2`; the v1.4.0 and v1.4.1 walkthroughs remain at their original release URLs. A later tag is created only when
its gate passes, and an immutable release directory is attached to each tagged release.

Each release directory under `releases/<tag>/` is immutable. It contains the manifest, the
checksums, the release notes, the gate report and the indexed evidence, and it is attached to the
tagged GitHub release. A mistake is corrected by a new tag, never by editing the old directory.
The full process, including the manifest fields and the verification steps, is in
[`docs/releases/README.md`](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/releases/README.md)
and the per-tag gate definitions are in
[`docs/releases/release-gates.md`](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/releases/release-gates.md).

### Manifest contents

The release manifest pins what a reviewer needs to reproduce the run:

- The tag and the full commit SHA.
- Engine and schema versions, image digests and dependency pins for every shipped component.
- The fixture identifiers and gate identifiers the release claims.
- The verdict and the paths of the evidence directories it indexes.
- The checksums of every attached artifact.
- The licence decision for the release.

Software versions and image digests are pinned in the manifest rather than left to a floating
tag, because a floating tag would make the evidence unreproducible.

## Resource use and exposure

Measured resource use is published per profile — core, analytics and AI — beside the targets.
The AI profile is the largest, because the local model must fit within the peak memory budget
required by its gate. Demo UIs, Grafana and fault controls bind to loopback by default. Synthetic
identities and locally issued test credentials are the only identities in the deployment.

## Related documents

- [SRE and Failure Drills](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/SRE-and-Failure-Drills) — the drills and verdicts behind each gate.
- [Architecture and Contracts](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Architecture-and-Contracts) — what each profile runs.
- [Wiki home sources](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/wiki/README.md) — how these pages are published.
- [GitHub security baseline](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/security/github-security-baseline.md) — the repository controls that protect the release path.
