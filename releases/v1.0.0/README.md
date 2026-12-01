# v1.0.0 — Post-Trade

The public v1.0 release: the acceptance trade flows through the gRPC gateway into a durable
PostgreSQL journal, an ordered outbox relay and Kafka, a Kafka Streams job with exactly-once
processing guarantees, the official ClickHouse Kafka Connect Sink and the post-trade limit
projection. A repeated delivery of the second fill is counted, suppressed and never adds money to
the buyer's turnover. A terminal marker closes each run at a declared cut.

## What is in this release

- **Versioned analytical contracts** in `contracts/avro` for raw and canonical executions, order
  events, turnover, alerts, integrity quarantines, data quality, reference limits and run markers,
  registered with BACKWARD compatibility in Schema Registry.
- **Single active outbox relay** (`services/relay`) with per-book advisory locking, ordered
  publication, cursors persisted only after broker acknowledgement, backlog age/count visibility,
  reference-limit seeding, terminal markers, delivery replay and test-only fault points.
- **Kafka Streams job** (`services/streams`, `exactly_once_v2`) with execution-ID deduplication,
  first-digest retention, conflicting-payload quarantine, canonical executions, post-trade
  turnover at the frozen limit version, threshold alerts emitted once per threshold in ascending
  order, deterministic data-quality events for missing limits and marker enrichment with
  processing counters.
- **Official ClickHouse Kafka Connect Sink v1.7.0** with `exactlyOnce=true` and KeeperMap state
  (dedicated ClickHouse Keeper service), Avro converter against Schema Registry, read-committed
  consumption of transactional streams output, and an idempotent ClickHouse schema with
  ReplacingMergeTree tables and deduplicated read views.
- **Independent analytical verifier** (`tests/verification/verifier_analytics.py`) that recomputes
  the expected economic output from the golden fixture and checks the journal export, canonical
  fills and both counterparties, raw deliveries versus unique fills, accumulated turnover,
  utilization, alert identities, integrity quarantine, data quality and the terminal marker.
- **Operator console** (`services/console`, loopback only) with the pinned order, the two fills,
  book, receipts, raw-versus-unique counters, turnover and alerts, writer and epoch, latest
  verification verdicts and local controls for the acceptance fixture, fill repetition, primary
  stop and the failure matrix.
- **v1.0 failure matrix** F06 (relay stop before publish and after ACK before cursor), F07 (sink
  crash mid-stream and repeated delivery at a new offset), F08 (conflicting payload quarantine)
  and F09 (ingress refusal, Kafka outage backlog and convergence).
- **Benchmark protocol driver** recording actual durable-reply throughput and latency on the
  available acceptance host with the exact measurement boundaries and environment.

## Acceptance evidence

| Gate | Result |
| --- | --- |
| Acceptance trade through the gateway: two unique fills `fx1/3/1`, `fx1/3/2` | PASS |
| Repeated F2 at a new Kafka offset: 3 raw deliveries, 2 unique executions, no added money | PASS |
| Common cut: canonical projection, turnover USD 66,000, utilization 8,250 bps, one 80% warning, zero 100% alerts, terminal marker | PASS |
| Journal export: golden canonical book hash and independent core verifier | PASS |
| Analytical projection: independent verifier equals the golden fixture | PASS |
| F06 relay cursor and backlog durability | PASS |
| F07 sink crash recovery and repeated delivery | PASS |
| F08 conflicting-payload quarantine blocks certification | PASS |
| F09 ingress refusal, Kafka-outage backlog and catch-up | PASS |
| v0.1/v0.2 regression gates still pass in the fast CI workflow | PASS |
| Demonstration video (English narration, captions, 1080p) | Attached to this release; the console capture comes from the acceptance run |
| Reference-host performance certification | Pending: measured durable-reply actuals on the available acceptance host are below the published targets, so the reference-host gate is not claimed; it is tracked in issue #20 and does not change the functional result |

The evidence archive attached to the release contains the acceptance run, the failure-matrix run,
the benchmark manifest and the independent verdicts. Committed manifests and checksums live under
`releases/v1.0.0/`, with a compact example in `evidence/examples/v1.0.0/`.

## Reproduction

```bash
make up-v1        # analytical profile: Kafka, Schema Registry, ClickHouse, Connect, relay, streams, console
make demo-v1      # acceptance trade, repeated delivery, common cut, independent verification
make chaos-v1     # failure matrix F06-F09
make bench-v1     # durable-reply throughput and latency actuals on this host
make console-v1   # print the operator console URL
make down-v1
```

The v0.1 and v0.2 commands remain available (`make up-core`, `make demo`, `make chaos-test`,
`make demo-recovery`, `make chaos-recovery`).

## Known limitations

- The analytical stack runs as a Compose infrastructure profile plus supervised host Java
  processes; container images for the Java services are not part of this tag.
- The analytical end-to-end gate runs as a separate scheduled/manual workflow because it needs
  Kafka, Schema Registry, ClickHouse, Keeper and Kafka Connect; the per-pull-request gate covers
  build, unit/property/oracle tests, PostgreSQL integration, the v0.1/v0.2 acceptance suites and
  documentation checks.
- The specification profiles (two-minute warm-up, ten-minute measurement, three repetitions at
  5,200 offered placements/s) remain the reference-host procedure; the recorded run uses reduced
  reproducible profiles.
- The demonstration video is attached to this release; a hosted read-only preview is pending.
- Performance targets are not certified on this tag. The recorded durable-reply throughput and
  latency are below the published specification targets on the available acceptance host, and the
  reference host has not been declared. Batching across the single writer would be required to
  approach the target rate; this is tracked as a follow-up performance issue rather than claimed
  as met; see issue #20 for the recorded actuals and the certification criteria.
- Licence remains provisional (Apache-2.0) until the owner confirms it in a release manifest.
