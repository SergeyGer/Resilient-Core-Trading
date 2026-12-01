# Committed acceptance example

Compact copy of the recovery acceptance evidence recorded for release `v0.2.0`.

| File | Content |
| --- | --- |
| `demo-v02-manifest.json` | Lost-reply acceptance trade, RTO trials and per-check status |
| `lost-reply-verdict.json` | Independent verifier verdict for the recovered journal |
| `chaos-v02-manifest.json` | Recovery failure-matrix result (F03, F05, F09 database) |

Full run directories are produced by `make demo-recovery` and `make chaos-recovery` and
are attached to the GitHub release as an evidence archive with checksums.
