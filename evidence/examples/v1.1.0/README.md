# Committed acceptance example

Compact copy of the v1.1 Sentinel evidence for release `v1.1.0`.

| File | Content |
| --- | --- |
| `ml01.json` | Held-out recall, improvement over the matched-budget rule baseline and false-alert rate |
| `ml02.json` | Feature-ready scoring latency, cold start, warm-up, RAM and baseline results |
| `data-quality.json` | Deterministic missing-field, schema-inconsistency and null-rate-shift checks |
| `thresholds-frozen.json` | Thresholds frozen before the holdout |
| `corpus-manifest.json` | Seeds, episode counts, normal session-hours and file digests |
| `per-episode.jsonl` | Per-episode detections, missed/late/repeated alerts |
| `regression-summary.json` | v1 regression with the model enabled and disabled |

Full run directories are produced by `make ml-v1` and are attached to the GitHub release
as an evidence archive with checksums.
