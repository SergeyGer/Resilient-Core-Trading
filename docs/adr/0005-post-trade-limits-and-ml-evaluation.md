# ADR 0005: Post-trade limits and ML evaluation

- **Status:** Accepted for post-trade limits in v1.0.0 and for the ML evaluation approach in v1.1.0 (rolling-rate baseline plus one online Half-Space Trees candidate, frozen thresholds, held-out corpus)
- **Applies to:** v1.0 and v1.1
- **Supersedes:** none
- **Related:** [ADR 0001](0001-scope-and-numeric-units.md), [ADR 0004](0004-kafka-and-clickhouse-deduplication.md)

## Context

The acceptance case defines the post-trade outcome precisely: two unique fills, USD 66,000 buyer
turnover, a limit of USD 80,000, utilization of 82.5 %, exactly one 80 % warning and zero 100 %
alerts. The monitor is a notification policy, not a pre-trade control; it must not block
execution.

Two details decide whether the numbers are reproducible. First, the comparator must be the
crossing of a threshold, not the state of being above it, otherwise every subsequent fill
notifies again. Second, the limit used for a session must not change underneath a run, otherwise
the same fills produce a different percentage depending on when the monitor read the reference
data.

v1.1 then adds an optional anomaly detector. A detector that reports unusual utilization velocity
is only credible if it is evaluated on episodes it did not train on, against a baseline, with
thresholds frozen before the holdout is scored.

## Decision

### Measurement

The monitor measures gross executed buy-side notional in USD for one buyer and one synthetic
session. Each canonical fill contributes `price_ticks × quantity_lots` cents. Sells and
cancellations leave the total unchanged. A limit is seeded as a positive amount in USD cents for
each buyer before the session opens, and the limit version is frozen for that session and carried
on every calculation.

### Threshold crossing

Crossing threshold T occurs when both conditions hold:

```text
100 × previous_turnover < T × limit
100 × new_turnover     ≥ T × limit
```

Each of 80 and 100 is emitted once per buyer and session, in that order if one fill crosses both.
A new session is a new key and starts at zero. Alert identity is session, buyer, threshold and
limit version, plus the triggering execution ID and sequence.

For the acceptance case, F1 brings turnover to 3,300,000 cents; 100 × 3,300,000 = 330,000,000 is
below the 80 % comparison value of 640,000,000, so the 80 % threshold is not crossed. F2 brings
turnover to 6,600,000 cents; 100 × 6,600,000 = 660,000,000 ≥ 640,000,000, so the 80 % alert fires
once. The 100 % comparison value is 800,000,000 and is never reached, so there is no 100 % alert.

### Published turnover and data quality

Published turnover is derived from unique executions or taken as the latest cumulative value by
sequence. A sum of cumulative snapshots is invalid and must not be used. Raw delivery counts are
preserved separately. The last processed source position and lag are published beside the
operator numbers, so a stale number is visible as stale.

An absent or invalid limit marks the projection incomplete, emits a data-quality event and blocks
the run verdict. Recovery restores the reference data and replays from the recorded position;
there is no default limit and no silent zero.

### ML gating

The Sentinel is an optional extension. It scores canonical executions for unusual utilization
velocity and never blocks execution, changes a receipt or writes to the journal. Its alert is a
review signal for a human operator.

Features, units, window boundaries, model state, warm-up and thresholds are versioned. An
observation is scored before the model learns from it. Event timestamps and a declared late-event
policy determine ordering. The execution IDs supporting each alert are preserved. Split-order
scoring counts distinct client orders over a window, with sibling fills grouped by parent order so
that one legitimate sweep is not several client instructions.

Evaluation uses held-out episodes with separate scenario seeds for training, calibration and
holdout. Thresholds are frozen before the holdout is scored, and the candidate and the baseline
are evaluated on identical streams and windows. At most one true detection is counted per
labelled episode; missed, late and repeated alerts are reported.

| Gate | Requirement |
| --- | --- |
| ML01 | On at least 40 positive and 40 normal held-out episodes: event-level recall ≥ 80 %, improvement over baseline ≥ 5 percentage points, at most 1 false alert per 10 normal session-hours, with at least 40 normal session-hours collected |
| ML02 | p99 local feature-ready scoring ≤ 2 ms on the declared CPU; report event-to-alert p50/p95/p99, cold start, warm-up length, RAM and baseline results separately |

If the candidate misses a gate, the rolling-rate rule baseline is retained as the shipped
detector and the measured gap is recorded. Thresholds are not relaxed after the holdout results
are known.

## Alternatives considered

- **Alert whenever utilization is at or above the threshold.** Rejected. It produces repeated
  warnings for one crossing, contradicts "one 80 % warning", and turns a policy signal into a
  per-fill stream.
- **Compute utilization as a floating-point percentage and compare it.** Rejected. The comparison
  is exact in integer arithmetic, and a rounded ratio can cross 80 % at a different fill.
- **Read the live limit on every calculation.** Rejected. A limit change during a session would
  retroactively change the percentage and the alert history; the frozen version is what makes the
  run reproducible.
- **Sum cumulative turnover snapshots.** Rejected. It double-counts and inflates the turnover
  above the executed notional.
- **Derive turnover from raw deliveries.** Rejected. A repeated delivery would add money that was
  never traded.
- **Make the limit pre-trade and blocking.** Rejected. The specification defines a post-trade
  notification policy; blocking would change the acceptance trade.
- **Evaluate the ML candidate on its calibration data, or without a baseline.** Rejected. Neither
  supports a generalisation claim, and ML01 is explicitly an improvement-over-baseline test.
- **Retune thresholds after seeing the holdout.** Rejected. It converts the holdout into training
  data and invalidates the gate.

## Consequences

- The acceptance case has exactly one 80 % alert, triggered by `fx1/3/2`, and zero 100 % alerts.
- Alert identity includes the threshold, so an 80 % alert and a 100 % alert are distinct records
  even for the same buyer and session.
- A missing limit blocks the verdict rather than producing a number. That is a deliberate
  operational cost: an incomplete projection must not look like a passing run.
- The ML extension is optional. Core execution and post-trade threshold notifications continue
  when the model is offline, and the v1 regression is repeated with the model enabled and
  disabled.
- The published numbers include the source position and lag, so a consumer can tell a fresh
  number from a stale one.

## Verification

- Both fixtures: 6,600,000 cents, 8,250 bps, one 80 % alert at the expected triggering execution
  and zero 100 % alerts.
- F07: republish F2 at a new offset. Turnover and alert counts are unchanged.
- F08: remove the limit or corrupt the schema. The projection is incomplete, a data-quality event
  is emitted and the verdict is not PASS.
- F11 negative controls: removing F2 reports USD 33,000 and counting it twice reports USD 99,000;
  each corrupted case exits nonzero.
- ML01 and ML02 evidence: labelled corpus manifest, evaluator, per-episode results, baseline
  comparison and the latency percentiles.
- v1 regression with the model enabled and disabled.

## How we would justify changing this

Changing the measured quantity, the threshold values, the crossing rule, the alert identity, the
limit-version model, the ML gates or the evaluation protocol requires a new ADR. The record would
have to restate the acceptance numbers it produces, show the alert count on both fixtures, and
show how a repeated delivery still cannot add turnover. A change to the ML evaluation would have
to preserve a genuine holdout, the baseline comparison and the frozen-threshold rule; removing
any of those would make ML01 unverifiable.

A new threshold value or a new limit policy is a product decision, not tuning, and follows the
same path.
