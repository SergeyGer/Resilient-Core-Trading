# v1.3.1 - Reproducible Sentinel and assistant evidence on the candidate

This corrective release publishes the WP05 evidence: the v1.1 Sentinel gate and the v2.0 offline
assistant gate were rebuilt from committed sources and re-run on the same candidate commit; the
inherited v1 regression was re-run on that candidate too. Earlier tags are unchanged.

Candidate: `4534e387db31e0fcc881ea4e1d804803fe207031` (clean worktree; source digests recorded in the evidence manifest).

## Sentinel gate (ML01/ML02 and data quality)

| Gate | Required | Measured |
| --- | --- | --- |
| ML01 model recall | >= 0.85, no late alerts | **1** over 45 held-out positive episodes, late=0 |
| ML01 rule baseline | recorded | recall 0.3333, 4 false alerts |
| ML01 combined | recorded | recall 1, 6 false alerts |
| ML01 false alerts | <= 2 per 10 normal hours | **0.455** over 44 holdout hours |
| ML02 scoring p99 | <= 2 ms | **0.0253 ms** (23233 samples) |
| ML02 cold start / RAM | recorded | 0.0001 ms / 296.7 MB |
| Data quality | all cases detected | **True** |
| v1 regression, model on | PASS | **PASS** |
| v1 regression, model off | PASS | **PASS** |

## Assistant gate (AI01-AI03, offline profile)

| Gate | Required | Measured |
| --- | --- | --- |
| AI01 held-out incidents | >= 8 of 9 correct causes with resolved evidence | **9/9** |
| AI02 cold report p95 | recorded | **5006.0 ms** |
| AI02 warm report p95 | recorded | **2430.8 ms** |
| AI03 offline isolation | PASS | **PASS** (internal-only network, complete incident) |
| Inherited v1 regression | PASS on the same candidate | **PASS** (`candidate-v1-regression-4534e38`) |

Model identity: `qwen2.5:7b-instruct` (Apache-2.0),
embedding `nomic-embed-text`, context 32768,
served by the staged host Ollama runtime; the offline profile has no outbound access.

## Evidence

- `resilient-core-trading-v1.3.1-evidence.zip` - full gate runs: ML corpus/evaluator/regressions,
  assistant gate manifest, per-incident reports for AI01/AI02/AI03, inherited v1 regression run,
  provenance digests, checksums and this release note.
- committed compact example: `evidence/examples/v1.3.1/`.

## Reproduction

```bash
make ml-v1     # Sentinel corpus, ML01/ML02 and the v1 regression with the model on and off
make v2-gate   # offline assistant gate AI01-AI03 plus the inherited v1 regression
```

Both drivers pin the candidate commit and a clean worktree and BLOCK the verdict when the inherited
v1 regression was produced by another commit, so a release cannot silently mix trees.
