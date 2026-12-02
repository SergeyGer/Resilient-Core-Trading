# Committed acceptance example

Compact copy of the v2.0 assistant evidence for release `v2.0.0`.

| File | Content |
| --- | --- |
| `v2-gate-manifest.json` | AI01 correctness, AI02 timing, AI03 offline isolation |
| `reports/<incident>/initial.json`, `.md` | Preserved JSON-first report revisions per incident |
| `corpus-reference.json` | Digest of the committed incident corpus |
| `runbook-index-reference.json` | Digest of the committed runbook/ADR index |

Full run directories and the complete report store are produced by `make v2-gate` and
attached to the GitHub release as an evidence archive with checksums.
