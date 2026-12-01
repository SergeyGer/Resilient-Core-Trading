# v1.1.0 — Sentinel

The ML Sentinel release: an optional anomaly detector reads canonical executions and reports
unusual utilization velocity. Core execution, journal commits, post-trade threshold notifications
and the v1.0 analytical projection keep working when the model is disabled or offline; a model
alert is a review signal for an operator, never a trading or post-trade block.

## What is in this release

- **Sentinel service** (`services/sentinel`) consuming `executions.canonical.v1` and
  `reference.limits.v1`, with versioned rolling features over event timestamps: a 10 second
  velocity window, a 30 second order-pattern window, a five minute baseline window with five
  second buckets for the median, a ten second utilization lookback, a declared late-event
  tolerance and score-before-learn ordering.
- **Signals**: a calibrated rolling-rate rule baseline and one online Half-Space Trees candidate
  (deterministic seed, bounded tree depth, leaf-mass anomaly score). Sibling fills of the same
  parent order are grouped in the split-order feature so a legitimate sweep is not counted as
  several client instructions.
- **Deterministic data-quality checks** for missing fields, inconsistent schemas and null-rate
  shifts; they are reported separately from model alerts.
- **Review signals topic** `sentinel.alerts.v1` with the alert kind, signal, model and feature
  versions, score, frozen threshold, rolling features and the supporting execution IDs. The
  operator console shows the Sentinel panel; `SENTINEL_MODEL_ENABLED=false` keeps the rule
  baseline and disables the model signal without touching the rest of the stack.
- **Deterministic corpus generator** (`scripts/ml_corpus.py`) with separate scenario seeds for
  training, calibration and holdout, covering utilization acceleration, repeated small distinct
  orders and split-order sweeps as positive episodes and a legitimate volume burst, two partial
  fills, a reconnect with replay and periodic busy intervals as normal episodes.
- **Independent evaluator** that trains the baseline on the normal training split, calibrates and
  freezes thresholds before the holdout, evaluates candidate and baseline at a matched false-alert
  budget on identical streams, writes per-episode results and measures scoring latency, cold start,
  warm-up, RAM and the deterministic data-quality cases. `make ml-v1` reproduces the whole gate.

## Acceptance evidence

| Gate | Result |
| --- | --- |
| ML01 recall on held-out episodes | **1.000** (45 of 45 positive episodes; 0 missed, 0 late) |
| ML01 improvement over the matched-budget rule baseline | **+66.67 percentage points** (candidate 1.000 vs baseline 0.333) |
| ML01 false alerts on normal sessions | **0.455 per 10 normal session-hours** (budget ≤ 1.0) |
| ML01 normal session-hours collected | **44.0** (requirement ≥ 40) |
| ML01 candidate and baseline operating points | candidate 0.455 FA/10h, baseline 0.909 FA/10h at the frozen matched budget |
| ML02 feature-ready scoring p99 | **0.028 ms** (target ≤ 2 ms; 23,233 samples; p50 0.012 ms, p95 0.017 ms server max 0.140 ms) |
| ML02 event-to-alert decision p50/p95/p99 | 0.037 / 0.122 / 0.197 ms over 205 alert decisions |
| ML02 cold start, warm-up, RAM | 0.0001 ms first score, warm-up 20 events before alerting, 284 MB RSS |
| Deterministic data-quality checks | 3 of 3 cases detected (missing field, schema inconsistency, null-rate shift) |
| v1.0 regression with the model enabled | PASS |
| v1.0 regression with the model disabled (rule baseline only) | PASS |
| Model/feature version recorded in evidence | `hst-ensemble-v1` / `sentinel-features-v1` |
| Corpus manifest, evaluator and per-episode results committed | YES (`fixtures/ml_corpus/manifest.json`, `scripts/ml_corpus.py`, `evaluator`, `evidence/examples/v1.1.0/`) |

Repeated review signals are reported too: the candidate emitted 140 additional signals beyond the
first detection per episode; the cooldown is 30 seconds per window and signal. The rule baseline
emitted 4 false alerts over the 44 normal hours.

The measured CPU is the available acceptance host recorded in the evidence manifest. ML02's target
is defined on the declared CPU; the host, core count, memory and Java version are part of the
committed evidence so the measurement can be reproduced or repeated on a declared reference host.

## Reproduction

```bash
make up-v1     # analytical profile including the Sentinel service and console
make ml-v1     # corpus, ML01/ML02 evaluation, data-quality checks and the v1 regression in both modes
make demo-v1   # v1.0 acceptance trade (the Sentinel consumes the canonical executions)
make down-v1
```

The committed corpus manifest pins the seeds, episode counts, normal session-hours and file
digests; the raw corpus is regenerated deterministically by the committed generator and is not
committed.

## Known limitations

- The held-out corpus is synthetic and scenario-based; real production sessions would be added to
  the holdout as they become available. Training, calibration and holdout seeds are separate and
  thresholds are frozen before the holdout, so the published numbers are not tuned on the holdout.
- ML02 measures local feature-ready scoring inside the evaluator process; end-to-end alert
  delivery latency through the Kafka topic is not part of the gate.
- The Sentinel is an extension, not a gate for execution or post-trade notifications: stopping the
  process or disabling the model does not change any journal commit or alert from the v1.0
  projection.
- Reference-host certification of the v1.0 performance targets (issue #20) remains open; it is not
  part of the v1.1 gate.
