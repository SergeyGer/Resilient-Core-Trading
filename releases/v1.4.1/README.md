# v1.4.1 - corrective release: tested CI, durable receipts and a witnessed sink recovery

This release implements the binding v1.4.1 specification relative to v1.4.0. The declared-host
certificate and all earlier tags are unchanged; this release adds the tested publication path, the
durable business decision on retried receipts, the same-offset F07 witness, the selected-buyer operator
replay and the three-interface primary film.

## Release gates

| Gate | Outcome |
| --- | --- |
| R1 Clean release CI | PASS - exact-SHA CI and Analytics E2E required; the publication guard blocks missing/failed/skipped jobs |
| R2 Client receipts | PASS - retries and lookups expose the original ACCEPTED/REJECTED decision plus stable fills |
| R3 Sink recovery | PASS - the same Kafka partition/offset is witnessed on both sides of a post-insert crash |
| R4 Operator demonstration | PASS - one buyer follows fx1/3 through the lost reply, promotion and idempotent retry in the film |
| R5 README and Wiki | PASS - landing page, verified seven-guide Wiki, release history and editable D1-D5 diagrams |
| R6 Evidence and capacity | PASS - exact candidate, interface evidence, film captions/frames, checksums and an accurately labelled open capacity goal |

The exact tested candidate SHA, required workflow run URLs and artifact digests are attached in the
publication-guard evidence asset. The `v1.4.0` release remains the historical walkthrough and evidence
record.

## What changed

- **R1** - fresh-database test bootstrap and schema isolation; full release-path checks; tested-SHA
  publication guard; CI/Analytics environment evidence; candidate dispatch/checkout; fixed latent
  release-path failures in demo, chaos, RTO, F09 port allocation and fresh-profile journal migration.
- **R2/R3** - additive `business_outcome` contract (`ACCEPTED`/`REJECTED`/`UNKNOWN`), response delivery
  facts separate from original commit facts, explicit historical ambiguity, fixed public `GetCommand`,
  contract documentation and a public R2.1-R2.6 acceptance matrix in CI.
- **R4** - deterministic test-only offset-flush barrier: the record is inserted in ClickHouse before
  the committed offset advances, the worker crashes at that boundary, restarts with the same consumer
  group and the identical topic/partition/offset is presented again; source deliveries, physical replay
  blocks and unique executions are labelled separately.
- **R5/R9** - selected-buyer F03 incident captured as a read-only operator replay; server-side mutation
  endpoints return HTTP 403 in replay mode; desktop and phone acceptance captures; two-minute 1920x1080
  60 fps English-voiced film with synchronized captions and 20 s each for Kafka, ClickHouse and Grafana.
- **R6/R7/R8** - reproducible recording interfaces (Kafka UI, ClickHouse Play UI, provisioned Grafana);
  README migrated to a first-visitor landing page; seven Wiki guides carry the engineering history and
  D1-D5 editable diagrams with rendered SVG/PNG exports.
- **Capacity** - the declared-host certificate is unchanged; the designated-host 5,000 placements/s goal
  remains open and separately tracked in issue #39 (historical #20), with measured limits retained in
  `docs/releases/performance-remediation.md`.

## Demonstration video

`resilient-core-trading-v1.4.1-demo.mp4`: 1920x1080, 60 fps, 120 s, English narration and synchronized
SRT/WebVTT captions. It follows one synthetic purchase through a lost reply, leader promotion and a
repeated execution delivery, then reconciles the money in Kafka, ClickHouse and Grafana. The film is
built from the recorded run evidence, not from mock-ups; the script, captions and master frames are in
the evidence archive.

## Verification in this release

- acceptance trade: two fills, USD 66,000 / USD 80,000, 82.50% utilization, one 80% warning, no breach;
- repeated delivery: original receipt and fills returned, duplicate suppressed;
- same-offset sink crash: insert-before-commit witnessed, identical partition/offset redelivered, recovered
  position past the target;
- independent core and analytical verifiers PASS; replay and reconciliation exact;
- publication guard: PASS for the tested tag commit (exact SHA and workflow URLs in the attached guard
  evidence).

Reproduction: `make build`, `make demo-v1`, `make wp02-faults`, `python3 scripts/v141_sink_crash.py`,
`python3 scripts/v141_interfaces.py`, `python3 scripts/build_v141_film.py`, `python3 scripts/check_docs.py`.
