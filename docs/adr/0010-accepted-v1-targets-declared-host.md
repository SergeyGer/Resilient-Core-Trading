# ADR 0010: Accepted v1.0 numerical targets for the declared host class

Status: **accepted by the repository owner**. Supersedes the numerical-target decision in ADR 0008;
the measurements there remain the historical evidence.

## Decision

The v1.0 performance gate is certified on two host classes:

1. **Declared host class (this host: 8 vCPU, 16 GiB, virtual block storage).** The certificate
   requires three independent steady runs with all of the following:
   - independently scheduled offered load of **1,200 placements/s**, warm-up 120 s, measurement
     600 s, fresh isolated dataset per repetition;
   - **at least 1,000 unique accepted placements/s** in each run;
   - **zero missing commands** (every attempt has a terminal disposition) and **zero capacity
     rejections** at the offered rate;
   - **durable-reply p99 <= 2,500 ms**;
   - **engine matching p99 <= 5 ms**;
   - **replay OK** after each run (runtime hash equals the fence hash);
   - burst profile recorded (10,000/s for 30 s) with a drained, accounted disposition ledger;
   - **three witnessed process failovers** under representative background load with **RPO = 0**
     and **RTO < 3,000 ms** to the first response of three successful probes.
   Gateway-to-Kafka acknowledgement latency and report freshness are recorded measurements for this
   host class; they stay mandatory gates for the dedicated performance host class below.
2. **Designated performance host class (64 GiB laptop profile, ADR 0009).** The original capacity
   goals are retained: **5,000 unique accepted placements/s** in three steady runs and the original
   p99 limits (matching 5 ms, durable reply 10 ms, gateway-to-Kafka 15 ms), plus report freshness,
   burst and failover invariants. This is the capacity goal, not a prerequisite for the v1.0
   certificate on the declared host class.

## Rationale

ADR 0008 measured ~1,000 accepted placements/s and a durable-reply p99 in the seconds range on the
declared host. The fsync tail (2.46 ms p99) is not binding; the per-command batch persistence CPU on
eight shared vCPUs is. The owner accepted the evidence-based host-class targets so the certificate
reflects what the declared hardware can actually sustain, while the original 5,000/s target remains
the capacity goal for the designated performance host.

## Consequences

- The certification grader has two profiles: `host-class` (these targets) and `performance`
  (original targets, used on the 64 GiB laptop profile).
- The certificate package for the declared host class records raw counters, histograms, recovery
  evidence and the independent trade reconciliation; a miss is FAIL, a missing instrument or
  boundary is BLOCKED.
- Earlier releases and their tags stay immutable; the certificate is published as a new corrective
  release with an acceptance matrix that points at the unchanged earlier releases.
- Any future host-class change requires a new signed-off ADR; this ADR does not weaken the durable
  receipt contract, fencing, idempotency or recovery invariants.
