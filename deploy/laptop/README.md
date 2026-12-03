# 64 GiB certification laptop profile

This profile turns a 64 GiB laptop into the **designated performance host** for the reference
certification (ADR 0009). It is a separate profile from the development host; no target changes are
implied by it. The measured limits of the current declared host remain recorded in ADR 0008.

## Why this host class

The declared 16 GiB host is limited by a slow WAL flush tail and by the amount of memory left for the
journal after the core infrastructure. A 64 GiB laptop with an NVMe SSD changes exactly those two
properties: PostgreSQL can hold an 8 GiB buffer pool plus a 32 GiB effective cache, the JVMs stay
bounded with multi-gigabyte heaps, and the WAL flush tail of NVMe storage is typically an order of
magnitude smaller. That is the decisive input for both the 5,000/s throughput gate and the 10 ms
durable-reply gate; the storage record is verified by `scripts/host_budget.py`.

## Memory partition (GiB)

| Component | GiB |
| --- | --- |
| OS, IDE, browser, agent harness | 8.0 |
| Kafka broker | 3.0 |
| Kafka Connect | 1.5 |
| Schema Registry | 0.75 |
| ClickHouse and Keeper | 3.0 |
| PostgreSQL journal (shared_buffers 8 GiB) | 12.0 |
| Container and network overhead | 1.0 |
| Engine daemons (2 x 2 GiB) | 4.0 |
| Gateway | 0.75 |
| Analytics relay | 0.75 |
| Kafka Streams and Sentinel | 2.0 |
| Console and CLI | 0.5 |
| Certification driver and clients | 1.0 |
| Reserve | 8.0 |

The assistant profile (Ollama, Prometheus, Alertmanager, Loki) needs about 12.5 GiB and is mutually
exclusive with a certification run; the assistant gate uses the v2 profile documented in
`deploy/v2/README.md`.

## Setup

1. Use native Ubuntu 24.04 (recommended) or WSL2 with the provided `.wslconfig.example`
   (48 GiB for the Linux side, NVMe-backed Docker disk image).
2. Install Docker, JDK 21, Maven 3.9+, Python 3.12+ and Git; clone the repository.
3. Apply the database tuning from `deploy/laptop/memory-budget.json` (`shared_buffers=8GB`,
   `effective_cache_size=32GB`, `wal_compression=zstd`, `fsync=on`, `synchronous_commit=on`).
4. Confirm the layout and the storage capability:

   ```bash
   make host-budget
   ```

   The report records CPU, kernel, RAM, filesystem and the fsync p50/p95/p99 tail. The durable
   latency gate is considered reachable only when the fsync p99 is at or below the target recorded in
   `memory-budget.json`.

5. Run the certification and publish the archive:

   ```bash
   make certify-laptop
   ```

   This produces `runs/certify-<run-id>/manifest.json` with the run verdict, per-run denominators,
   histograms and the host record. Attach the directory contents and the host report JSON to the
   acceptance issue; the archive is the evidence for the designated host class.

## Rules for a valid run

- Fresh isolated dataset for every repetition; do not reuse a namespace or a partial drain.
- Power profile set to maximum performance and the charger connected for the whole run.
- Do not run the assistant/ollama profile during a v1 certification run.
- Record the co-located workloads (browser, IDE, video call) in the run notes; the manifest host
  record is part of the evidence.
- A failed target stays visible as FAIL; a missing instrument or boundary is BLOCKED; never rewrite a
  previous run.

## Expected outcome

The current candidate sustains about 1,000 accepted placements/s and has a p99 durable-reply tail in
the seconds range on the 16 GiB host because the flush tail is tens of milliseconds. The laptop class
removes that storage bound; the capacity is then expected to be limited by batch persistence and
matching, which are already amortized, so the 64 GiB profile is the shortest path to a measurable
5,000/s certificate. If the measured result still misses a gate, the archive becomes the new
measured-limits evidence and the owner's ADR path applies again.

## Windows 11 quick start

See [`WINDOWS-QUICKSTART.md`](WINDOWS-QUICKSTART.md) for the exact PowerShell/WSL2 steps, including the
reported `No such file or directory` error when the script is started from a Windows shell or from
outside the repository clone.

## Начните здесь

Пошаговая инструкция с двумя оболочками (PowerShell и Ubuntu/WSL), проверкой окружения и траблшутингом: [`START-HERE.md`](START-HERE.md).
