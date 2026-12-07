# Resilient Core Trading

**Simulated spot FX execution venue.** One EUR/USD limit order book, price-time priority, durable
PostgreSQL journal, idempotent order processing, fenced single-writer failover and post-trade
reconciliation.

The problem this repository solves: a trade commits, the buyer's connection disappears before the
reply arrives, the writer dies, and the buyer retries. The money must stay exactly where the journal
put it.

## Watch, replay, verify

- **v1.4.2 two-minute walkthrough** - stream it inline with selectable English captions on the
  [playback page](https://sergeyger.github.io/Resilient-Core-Trading/), or download the MP4 from the
  [v1.4.2 release](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v1.4.2).
- **Open the read-only replay** - the selected-buyer recording is described in
  [operator recording](docs/releases/v1.4.2-operator-recording.md); the replay page shows the release,
  candidate SHA and recorded run.
- **Download the evidence** - the v1.4.2 release attaches the evidence archive, CI/Analytics evidence,
  guard, captions and master frames with checksums.
- The historical [v1.4.1](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v1.4.1) and
  [v1.4.0](https://github.com/SergeyGer/Resilient-Core-Trading/releases/tag/v1.4.0) releases remain
  available for comparison.
- **Read-only operator replay** - the selected-buyer incident is published as a recorded run; start
  the console with `--read-only-replay true` and the mutation endpoints return HTTP 403.
  See [operator incident](docs/releases/v1.4.1-operator-incident.md).
- **Evidence** - every tagged release attaches its evidence archive, manifests and SHA-256 sidecars;
  the history is on the
  [Deployment and Releases](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Deployment-and-Releases)
  page.

## The two-fill example

A buyer sweeps two resting sell orders at the same price:

| Event | Result |
| --- | --- |
| S1 sells 300 lots | resting order `fx1/1` |
| S2 sells 700 lots | resting order `fx1/2` |
| B buys 600 lots at 1.1000 | two fills, `fx1/3/1` and `fx1/3/2`, 300 lots each |
| Post-trade | buyer turnover USD 66,000 of an USD 80,000 limit, 82.50% utilization, one 80% warning |
| Retry / repeated delivery | original receipt returned; duplicate delivery is counted and suppressed |
| After leader promotion | same command identity, original order and both execution IDs; one financial effect |

## Quickstart

Prerequisites: Java 21, Maven, Docker with Compose, GNU Make, Python 3.10+.

```bash
make build
make demo-v1        # analytical profile + acceptance trade + repeated delivery
```

Expected: the driver prints `PASS`, the projection settles at two unique fills and USD 66,000
turnover, and evidence is written under `runs/`. The corrected combined incident drill is:

```bash
make wp02-faults    # F03 lost reply + failover + F07 sink boundary; expected PASS
```

The full setup, profiles, troubleshooting and evidence locations are in
[Deployment and Releases](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Deployment-and-Releases).

## Current status

| Field | Status |
| --- | --- |
| Functional | v1.4.1 released: clean tested-SHA release CI, durable receipt business outcome, F07 same-offset sink witness, recording interfaces, operator replay and the two-minute film |
| Performance (declared host class) | Certified by ADR [0010](docs/adr/0010-accepted-v1-targets-declared-host.md): at least 1,000 accepted placements/s in three graded runs, durable-reply p99 at most 2,500 ms, matching p99 at most 5 ms, RPO 0, RTO below 3 s |
| Capacity (designated performance host) | The original 5,000 unique accepted placements/s goal with durable p99 below 10 ms remains open; measured limits are in [performance remediation](docs/releases/performance-remediation.md) |

Numerical claims carry their host profile and measurement release; the full development timeline is on
the Wiki.

## Engineering guides

The README is the entry point; the engineering Wiki holds the detailed material:

- [Overview and Streaming Demo](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Overview-and-Streaming-Demo)
- [Domain and Units](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Domain-and-Units)
- [Architecture and Contracts](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Architecture-and-Contracts) - illustrated with the
  [runtime deployment and data-flow figures](docs/releases/v1.4.1-architecture-figures.md)
- [Architecture Decisions](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Architecture-Decisions)
- [Analyst and AI Extensions](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Analyst-and-AI-Extensions)
- [SRE and Failure Drills](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/SRE-and-Failure-Drills)
- [Deployment and Releases](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Deployment-and-Releases)

Security reporting: [SECURITY.md](SECURITY.md). Licence: [LICENSE](LICENSE).
