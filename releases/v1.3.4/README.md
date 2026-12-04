# v1.3.4 - WP01 report-freshness and gateway-to-Kafka instruments

This release publishes the WP01 instrumentation evidence. The declared-host-class certificate and all
earlier tags are unchanged; this run measures the two instruments that were previously recorded as
missing.

## Instruments

- **gateway-to-Kafka acknowledgement**: the relay samples `TradeExecuted` outbox rows and publishes a
  p50/p95/p99 histogram of broker-ack time minus the gateway ingress timestamp on `/status`; every
  certification steady run records the histogram as `gateway_kafka`.
- **report freshness**: after the relay backlog is drained, the certification driver executes unique
  probe trades through the gateway and measures the interval from the durable receipt acknowledgement
  to the canonical execution being visible in ClickHouse; it records count, p50/p95/p99/max and the
  clock source.
- **gating**: the performance-host certification profile gates both instruments (a missing instrument
  is BLOCKED; observed latency is compared to the original targets); the declared-host profile records
  them, matching ADR 0010. The analytical pipeline starts with `--analytics` and is enabled
  automatically for the performance profile; each repetition uses a fresh streams application id.

## Measured evidence (declared host class, quick profile with --analytics)

The quick profile deliberately uses small load, so its capacity/durability gate stays FAIL; the point
of this run is the instrument measurements:

| Run | Accepted/s | gw-kafka samples | gw p50 (us) | gw p99 (us) | freshness samples | fresh p50 (us) | fresh p95 (us) | fresh p99 (us) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| steady-1 | 120 | 25 | 6598.5 | 16383 | 8 | 11489.9 | 3575643.7 | 3575643.7 |
| steady-2 | 120 | 33 | 5570.2 | 8191 | 8 | 12365.3 | 953134.5 | 953134.5 |
| steady-3 | 120 | 13 | 3685.6 | 8191 | 8 | 10183.0 | 11513.5 | 11513.5 |
| normal | 80 | None | None | None | None | None | None | None |

The first steady run's freshness tail reflects the connector catching up the campaign's final backlog;
the third steady run shows the settled pipeline (p50 10.2 ms, p95/p99 11.5 ms). A missing instrument
would have produced BLOCKED/empty fields; both are populated in the run manifest and raw evidence.

Evidence archive: `resilient-core-trading-v1.3.4-evidence.zip` (run manifest, raw generator runs, host
record). Reproduction: `python3 scripts/certify.py --profile quick --analytics`.
