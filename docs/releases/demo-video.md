# Demonstration video

The `v1.4.0` release publishes a two-minute English-voiced walkthrough of the working venue:
`artifacts/resilient-core-trading-v1.4.0-demo.mp4` is attached to the release, together with the
social preview image and the evidence archive.

## Contents

1. **Architecture and durability** - one EUR/USD limit order book, price-time priority, a receipt
   after the durable commit, and a fenced single writer.
2. **Acceptance trade** - two resting sellers, a buyer sweep of 600 lots, durable receipts and fills,
   USD 66,000 buyer turnover against an USD 80,000 limit (82.50% utilization, one 80% warning, no
   breach).
3. **Operator console** - the live book, leader and epoch, fills with stable execution identifiers,
   resting remainder, turnover/limit/utilization and the emitted threshold warning.
4. **Repeated delivery and verification** - the second fill republished at a new Kafka offset gives
   three raw deliveries but two unique fills; the independent core and analytical verifiers both
   return PASS and replay/reconciliation are exact.
5. **Fenced failover** - the active writer is stopped, the standby acquires the fence, and a retry of
   the same command identity returns DUPLICATE with the original order identifier and delivery
   metadata: one command, one effect.

## How it is produced

The video is produced from a live run, not from a mock-up:

- the terminal scenes are rendered from the real receipts, verifier verdicts and failover retry of
  that run;
- the operator-console scenes are screenshots of the actual running console, captured headlessly;
- the narration is generated and committed under `deploy/demo/voiceover/` (six English segments), so
  no presenter microphone is needed;
- the renderer is `scripts/build_demo_video.py` (requires `ffmpeg` and Node with `puppeteer`).

The run behind the published asset passed the same gates as the rehearsal: acceptance trade, duplicate
suppression, core verifier PASS, analytical verifier PASS, replay PASS and an idempotent retry after
leader promotion. The renderer asserts those verdicts and refuses to produce a video otherwise.

## Integrity

The release assets section lists the video checksum. The evidence archive contains the verifier
verdicts, the journal export, the run marker and representative console frames from the same run.
