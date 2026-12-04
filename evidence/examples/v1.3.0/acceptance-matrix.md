# v1.3.0 - Acceptance certificate on the declared host class

This corrective release publishes the v1.0 acceptance certificate for the declared host
class under the owner-accepted targets in ADR 0010. Earlier releases and tags are unchanged;
this release adds the certification campaign, its raw evidence and the acceptance matrix.

## Accepted targets (declared host class, ADR 0010)

| Target | Value |
| --- | --- |
| Offered load | 1200.0 placements/s, 120 s warm-up + 600 s measurement, three fresh runs |
| Unique accepted | >= 1000/s in every run |
| Missing commands / capacity rejections | 0 / 0 |
| Durable-reply p99 | <= 2500 ms |
| Matching p99 | <= 5 ms |
| Replay after each run | verified (history chain and canonical checkpoint) |
| Failover | 3 witnessed stops, RPO = 0, RTO < 3,000 ms |

The original 5,000/s and p99 limits remain the capacity goal for the designated performance
host class (ADR 0009); they are recorded separately and are not a prerequisite for this
declared-host certificate.

## Verification environment

- host class: declared host class, 8 vCPU, 15.2 GiB RAM, kernel 6.8.0-147-generic
- java: openjdk version "21.0.13.1" 2026-11-17
- live database settings: {"fsync": "on", "full_page_writes": "on", "max_connections": "80", "shared_buffers": "16384", "synchronous_commit": "on", "wal_level": "replica", "work_mem": "4096"}
- implementation commit: `39f7bad6503f6c2c4bc3f49f6344f942c7dca6e9`
- target profile: host-class
- public evidence identifies the host by class only; machine names are not published (measurements and raw counters are unchanged)

## Measured results

| Run | Accepted/s | Durable p99 | Matching p99 | Missing commands | Replay | Trade reconciliation |
| --- | --- | --- | --- | --- | --- | --- |
| steady-1 | 1199 | 114.9 ms | 0.84 ms | 0 | OK | match |
| steady-2 | 1199 | 123.7 ms | 0.88 ms | 0 | OK | match |
| steady-3 | 1200 | 124.1 ms | 0.91 ms | 0 | OK | match |

Normal profile: offered 2000.0/s, accepted 1984/s, durable p99 1729.7 ms.

Burst profile: offered 10000.0/s, accepted 1215/s, explicit refusals 128918, replay OK.

| Failover | RTO | RPO missing | Probes |
| --- | --- | --- | --- |
| 1 | 1022.0 ms | 0 | [True, True, True] |
| 2 | 973.0 ms | 0 | [True, True, True] |
| 3 | 852.0 ms | 0 | [True, True, True] |

## Bundle verdict

`PASS` - every steady run, replay, independent trade reconciliation,
burst accounting and failover invariants were graded independently; missing instruments or
evidence are BLOCKED, observed misses are FAIL.

## Evidence

- `resilient-core-trading-v1.3.0-evidence.zip` - full certification archive (manifest, raw generator runs, engine timings, host record, failover trials)
- `SHA256SUMS` inside the release directory and a checksum sidecar on the release asset
- committed compact example: `evidence/examples/v1.3.0/`

## Reproduction

```bash
make host-budget   # host record and flush-tail capability
make certify-v1    # declared-host-class certification (this certificate)
make certify-laptop # designated performance host (AVX/5,000/s capacity goal)
```

The durable-receipt contract, fencing, idempotency and recovery invariants are unchanged;
the measured limits of the declared host and the capacity goal for the designated host are
recorded in ADR 0008, ADR 0009 and ADR 0010.
