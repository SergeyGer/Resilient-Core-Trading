# ADR 0009: 64 GiB laptop as the designated performance host profile

Status: proposed together with ADR 0008 alternative B (designated performance host). Targets are
unchanged; this ADR only defines the infrastructure and the evidence path.

## Context

ADR 0008 measured about 1,000 accepted placements/s and a durable-reply p99 in the seconds range on
the 16 GiB declared host. The measured flush tail there is already small (2.46 ms p99); the binding
inputs are the per-command batch persistence CPU on 8 shared vCPUs and the memory available to the
journal after the core infrastructure. The owner works on a 64 GiB laptop
with NVMe storage; that class of machine changes both inputs without touching the durability contract
(`fsync=on`, `synchronous_commit=on`, ACK only after commit).

## Decision

Define a first-class **64 GiB certification laptop profile** (`deploy/laptop/`):

- Memory partition: 8 GiB OS/IDE/harness, 21.25 GiB Docker infrastructure (journal 12 GiB,
  Kafka 3, ClickHouse+Keeper 3, Connect 1.5, Schema Registry 0.75, overhead 1), 9.25 GiB host JVMs,
  12.5 GiB assistant profile when active, 8 GiB reserve (see `memory-budget.json`).
- PostgreSQL tuning: 8 GiB shared buffers, 32 GiB effective cache, 64 MB WAL buffers,
  `wal_compression=zstd`, `random_page_cost=1.1`, 15 min checkpoints; `fsync=on` and
  `synchronous_commit=on` unchanged; the live values are recorded in every run manifest.
- JVM bounds: engine 2 GiB heap each with a 16,384-command queue and 512-command batches, gateway
  768 MiB, streams 1.5 GiB, sentinel/relay 768 MiB, certification driver 2 GiB.
- Native Ubuntu 24.04 is recommended; WSL2 is supported through `.wslconfig.example` (48 GiB Linux,
  8 GiB swap) with the Docker disk image on NVMe. The host record captures kernel, CPU, memory,
  filesystem and, for WSL2, the Windows host facts the operator records in the run notes.
- The storage capability is verified before the run: `scripts/host_budget.py` measures an 8 KiB
  `os.fsync` tail. The durable latency gate requires the flush tail to be well below the 10 ms
  durable-reply limit; the profile target is p99 <= 4 ms. On the current host this part already
  passes (2.46 ms), so the laptop run is expected to be limited by persistence CPU and batch shape;
  the full certification decides the result, and the host report records the numbers.
- Certification evidence: `make certify-laptop` runs the corrected three-repetition steady,
  normal, burst and failover certification and writes `runs/certify-<run-id>/`; the archive and the
  host report JSON are attached to the acceptance issue. A failed target stays FAIL; a missing
  instrument stays BLOCKED; previous runs are never rewritten.


### Campaign result

The designated performance host class was exercised with the corrected certification at the original
5,200 offered placements/s. It did not sustain the target: measured unique acceptance collapsed to
43-63/s with durable-reply p99 of 8.4-11.9 s and a large drained-missing backlog, while replay stayed
OK in every repetition. The numeric evidence and the saturation analysis are recorded in
`docs/releases/performance-remediation.md` ("Designated performance host campaign"). The host-class
certificate under ADR 0010 is unaffected; the original 5,000/s capacity goal remains open and is
tracked as measured-limits evidence rather than a passed gate.

## Consequences

- No target changes: the certification on the laptop either satisfies the original numerical gates
  (then alternative B is unnecessary and the certificate is published as-is) or produces the new
  measured-limits evidence that supports an explicit owner decision.
- The development host keeps its bounded 16 GiB profile; the laptop profile is the only designated
  performance candidate.
- Additional operational requirements: maximum power profile, charger connected, assistant profile
  not co-located with a certification run, fresh namespace per repetition.
- If the operator cannot provide a laptop run, ADR 0008 alternative A (revised evidence-based
  targets for the declared host class) remains the fallback.
