# Committed acceptance example

Compact copy of the v1.0 analytical acceptance evidence for release `v1.0.0`.

| File | Content |
| --- | --- |
| `demo-v1-manifest.json` | Acceptance trade, repeated delivery, common cut and checks |
| `chaos-v1-manifest.json` | Failure-matrix result (F06-F09) |
| `analytics-verdict.json` | Independent analytical verifier verdict at the cut |
| `bench-manifest.json` | Measured durable-reply actuals and environment |

Full run directories are produced by `make demo-v1`, `make chaos-v1` and `make bench-v1`
and are attached to the GitHub release as an evidence archive with checksums.
