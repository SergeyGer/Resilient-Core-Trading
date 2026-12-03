# Reference host declaration and measured performance

The project owner declared the current acceptance host as the reference host for the v1.0
performance gates measured on the available environment. This page records the declared host, the
measurement protocol and the observed actuals. It does not claim that the published targets are met;
the engineering follow-up is tracked in issue #20.

## Declared host

```json
{
  "cpu": "Intel Xeon Processor (Skylake, IBRS, no TSX)",
  "cores": 8,
  "memory_bytes": 16372264960,
  "os": "Linux-6.8.0-147-generic-x86_64-with-glibc2.39",
  "disk": "/dev/sda1       150G  104G   40G  73% /"
}
```

Additional recorded facts: Docker Compose on one host, PostgreSQL journal with
`synchronous_commit=on` and `fsync=on`, p99 measured with a monotonic clock, load generator on the
same host, no GPU, and the host is shared with the build/agent environment (the available memory
during the runs was about 11 GiB with the full v1 profile running).

## Protocol

The binding protocol is: warm up two minutes, measure ten minutes, repeat three times at 5,200
offered placements/s, then the separate 2,000/s normal and 10,000/s burst profiles. Arrivals are
driven on a schedule independent of response latency; the driver offers the rate and records
accepted receipts, errors and durable-reply latency.

The same host was measured with two protocols:

1. **Reduced reproducible profile** (used for trackable evidence in the v1.0 archive): 10 s warm-up
   and 60 s measurement at 2,000 offered placements/s, plus a 10 s burst at 5,000 offered
   placements/s. Evidence: `runs/bench-20261201T203036Z-0af922`.
2. **Full reference protocol**: the three 10-minute steady repetitions at 5,200 offered
   placements/s with two-minute warm-ups, then the normal and burst profiles. Evidence:
   `runs/bench-reference-20261202T073506Z-5e7843`.

## Measured actuals

| Measure | Target | Reduced profile (stable) | Full protocol attempt |
| --- | --- | --- | --- |
| Steady accepted placements/s | >= 5,000 | 92.42 | 5.69, 0.00, 0.00 across the three repetitions |
| Durable client reply p99 | < 10 ms | 498.1 ms | 7,901.5 ms in repetition 1, no successful receipts afterwards |
| Internal matching p99 | < 5 ms | not instrumented | not instrumented |
| Gateway to Kafka p99 | < 15 ms | not instrumented | not instrumented |
| Engine failover RTO | < 3 s | 1,632-1,879 ms (v0.2 trials) | not repeated by this driver |

During the full protocol the journal accumulated about 19,900 commands and the engine daemons
cycled between `BLOCKED` and `LEADER` under the 64-thread offered load; the post-run restore
aborted while the write lease was unstable and the stack was restarted afterwards. Repetition 1
recorded 156,572 client errors; repetitions 2 and 3 recorded 5,760 errors and zero accepted
receipts.

## Conclusion

The published performance targets are not met on this reference host. The measured durable-reply
throughput is bounded by the synchronous single-writer commit path (one commit per command with a
serialised book-hash update), and the overload run exposes unstable leadership timing on top of the
throughput limit. The functional and analytical gates of v0.1-v2.0 pass independently of this
deviation. Issue #20 tracks the technical work (batched commit publication, engine-side matching
histograms, gateway-to-Kafka tracing and a stable overload profile).

## Reproduction

```bash
make up-v1
python3 scripts/bench.py --protocol reference     # full protocol
python3 scripts/bench.py                         # reduced reproducible profile
make down-v1
```

## Co-located workload and memory safety

The declared host has 16 GiB RAM and **no swap**. The core Compose infrastructure (Kafka, Schema
Registry, Kafka Connect, ClickHouse, ClickHouse Keeper and PostgreSQL) holds roughly 3.4 GiB, and the
workstation session (IDE servers) a further 2-3 GiB. During the first capacity sweep the host-launched
JVM services used the default unbounded heap (25% of RAM each) while several load drivers and two
engine daemons ran together; the kernel OOM killer terminated the harness web service, which
interrupted the measurement session. This was an environment incident, not a trading-service failure:
the journal remained replayable and no fault-matrix case failed.

The measurement environment is now bounded: every host-launched JVM receives `JAVA_TOOL_OPTIONS`
with `-Xmx768m` unless an explicit heap is supplied, the certification driver runs with `-Xmx512m`,
and the engine write queue is bounded at 16,384 commands by default. With these caps the declared
host keeps at least 4 GiB available while the complete core stack and load drivers run; certification
archives record the co-located workloads and the live database settings in the run manifest.

## Designated performance host candidate: 64 GiB laptop

The acceptance review allows the original performance targets to be certified on a designated
performance host class without changing them (ADR 0008 alternative B, ADR 0009). The candidate
profile is a 64 GiB laptop with NVMe-backed storage, partitioned and bounded as described in
`deploy/laptop/`. The operator verifies the partition and the WAL flush tail with
`make host-budget` and runs the certification with `make certify-laptop`; the archive is attached to
the acceptance issue. The current declared host record above remains the baseline and is never
rewritten; the laptop run is a separate evidence set.

## Accepted v1.0 targets by host class (ADR 0010, owner-accepted)

| Target | Declared host class (this host) | Designated performance host class (64 GiB laptop) |
| --- | --- | --- |
| Steady load | 1,200 offered/s, 120 s warm-up + 600 s measurement, 3 fresh runs | 5,200 offered/s, same procedure |
| Unique accepted | **>= 1,000/s** in every run | >= 5,000/s in every run |
| Missing commands / capacity rejections | 0 / 0 | 0 / 0 |
| Durable-reply p99 | **<= 2,500 ms** | < 10 ms |
| Matching p99 | **<= 5 ms** | < 5 ms |
| Gateway-to-Kafka p99 | recorded measurement | < 15 ms |
| Report freshness | recorded measurement | recorded, mandatory |
| Replay after each run | required (hash equals fence) | required |
| Failover | 3 witnessed stops, RPO = 0, RTO < 3,000 ms | same |
| Burst | 10,000/s offered for 30 s, accounted drain | same |

The 5,000/s capacity goal and the original p99 limits stay in force for the designated performance
host class; they are recorded as the capacity goal, not a prerequisite for the declared-host
certificate. The certification driver selects the profile with `--profile host-class` (default,
`make certify-v1`) or `--profile performance` (`make certify-laptop`).
