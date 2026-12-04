# v1.4.0 - public demo video and final programme acceptance

This release closes WP06 and the acceptance remediation programme. It publishes the English-voiced
demonstration video, the social preview and the final programme status; all earlier tags and their
certificates are unchanged.

## Demonstration video

- `resilient-core-trading-v1.4.0-demo.mp4`: 1920x1080, 30 fps, H.264/AAC,
  121 s, six English narration segments.
- Contents: durable acceptance trade (two fills, USD 66,000 turnover, 82.5% utilization, one 80%
  warning), operator console, repeated delivery at a new Kafka offset (three raw deliveries, two
  unique fills), independent core and analytical verifiers PASS, live fenced failover with an
  idempotent retry returning DUPLICATE.
- Produced from a live run: terminal scenes use the run's real receipts, verifier verdicts and retry
  receipt; operator-console frames are screenshots of the running console; narration is generated and
  committed. The renderer asserts both verifier verdicts and the DUPLICATE retry before producing the
  asset: `python3 scripts/build_demo_video.py`.
- Production notes: [docs/releases/demo-video.md](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/releases/demo-video.md).

## Final programme status

| Work package | Scope | Status | Evidence release |
| --- | --- | --- | --- |
| WP01 | Certification-grade measurement and corrected baseline | PASS | v1.3.4 |
| WP02 | Command identity, durable receipt and combined failure evidence | PASS | v1.3.2 |
| WP03 | Profile leadership and bounded durable group commit | PASS | v1.3.3 |
| WP04 | Full certification candidate and package acceptance | PASS | v1.3.0 |
| WP05 | Reproducible Sentinel and assistant evidence on the candidate | PASS | v1.3.1 |
| WP06 | Operator experience, public demo and governance evidence | PASS | v1.4.0 |

The owner-accepted targets of ADR 0010 are unchanged: the declared host class is certified at
at least 1,000 accepted placements/s in three graded runs, durable p99 at most 2,500 ms, matching p99
at most 5 ms, RPO 0 and RTO below 3 s. The original 5,000/s capacity goal remains open for the
designated performance host, with the measured limits recorded in
`docs/releases/performance-remediation.md`; this release does not change that status.

## Verification in this release

- acceptance trade: two fills, exact turnover and limit, one 80% warning, no 100% breach;
- repeated delivery: three raw deliveries, two unique fills, duplicate suppressed;
- independent core verifier: PASS; independent analytical verifier: PASS; replay and reconciliation
  exact;
- fenced failover: leader promotion witnessed, retry of the same command identity returned DUPLICATE
  with the original order identifier and delivery metadata;
- evidence archive: verifier verdicts, journal export, run marker, representative console frames and
  the video checksum.

Reproduction: `python3 scripts/build_demo_video.py` (ffmpeg and Node with puppeteer) followed by
`python3 scripts/check_docs.py`.
