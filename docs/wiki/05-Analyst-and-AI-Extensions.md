# Analyst and AI Extensions

Two optional releases extend the demonstrator for analysts. Neither is required for correct
execution: the core engine, the journal and the post-trade threshold notifications keep working
when the model is offline or when the assistant is unavailable.

| Release | Extension | Purpose | Status |
| --- | --- | --- | --- |
| v1.1 Sentinel | ML anomaly detector | Report unusual utilization velocity from canonical executions | Released in v1.1.0 |
| v2.0 Assistant | Local incident investigation assistant | Read local telemetry, propose a cause and cite evidence | Released in v2.0.0 |

Both are separate extensions to v1.0, released only when their own gates pass and only after the
v1 regression still passes with the extension enabled and disabled.

## ML Sentinel (v1.1)

The Sentinel reads canonical executions and reports unusual utilization velocity. It never
blocks an order, never changes a receipt and never writes to the journal. A model alert is a
review signal for a human analyst.

The implemented service (`services/sentinel`) consumes `executions.canonical.v1` and
`reference.limits.v1`, computes the versioned rolling features from event timestamps (10 second
short window, 30 second order-pattern window, five minute baseline window, five second buckets for
the baseline median, ten second utilization lookback) and publishes review signals to
`sentinel.alerts.v1`. The status endpoint exposes the model and feature versions, the frozen
thresholds, counters and the deterministic data-quality counts. Setting
`SENTINEL_MODEL_ENABLED=false` keeps the rule baseline and disables the model signal without
touching the rest of the stack. The feature definition, the model, the corpus generator, the
evaluator and the per-episode evidence are all versioned in the repository; `make ml-v1`
reproduces the release evidence.

### Signals and baseline

| Element | Decision |
| --- | --- |
| Baseline | A simple rolling-rate rule over buyer turnover increments |
| Candidate | One online Half-Space Trees model |
| Data quality | Inconsistent schemas, missing fields and null-rate shifts are deterministic checks, not model inputs |
| Split-order signal | Distinct client orders over a time window, with sibling fills grouped by parent order so that one legitimate sweep is not counted as several client instructions |
| Versioning | Features, units, window boundaries, model state, warm-up length and thresholds are all versioned |
| Ordering | Score an observation before learning from it |
| Time | Use event timestamps with a declared late-event policy |
| Evidence | Preserve the execution IDs supporting each alert |

The split-order rule is the subtle one. A buyer who sweeps several resting orders at one price is
behaving normally; the signal is interest in *distinct client orders* over a window, not the
number of fills. Grouping sibling fills by parent order is therefore part of the feature
definition, not a post-processing convenience.

Score-before-learn keeps the evaluation honest: an observation cannot influence the model that
judges it. The declared late-event policy fixes whether a late event is scored, skipped or
counted as a data-quality event, so the same stream produces the same alerts regardless of
arrival order within the declared bound.

### Held-out evaluation

| Case | Evidence required |
| --- | --- |
| Positive episodes | Label the onset and allowed detection window for sudden utilization acceleration and repeated small distinct orders; declare the episode count and severity mix |
| Normal episodes | Include a legitimate volume burst, two partial fills, a reconnect with replay and periodic busy intervals; count false alerts against normal session-hours |
| Comparable runs | Use separate scenario seeds for training, calibration and holdout; freeze thresholds before the holdout; evaluate candidate and baseline on identical streams and windows |
| Release gate ML01 | On at least 40 positive and 40 normal held-out episodes: event-level recall ≥ 80 %, improvement over baseline ≥ 5 percentage points, at most 1 false alert per 10 normal session-hours, with at least 40 normal session-hours collected |
| Latency gate ML02 | Target p99 local feature-ready scoring ≤ 2 ms on the declared CPU; report event-to-alert p50/p95/p99, cold start, warm-up length, RAM and the baseline results separately |

Scoring counts at most one true detection per labelled episode. The published results must report
missed, late and repeated alerts, not only detections, and the labelled corpus manifest, the
evaluator and the per-episode results are committed with the evidence.

A test episode is only useful if the candidate cannot memorise it. Training, calibration and
holdout use different scenario seeds; thresholds are frozen before the holdout is scored; the
candidate and the baseline see identical streams and identical windows. A candidate that wins on
the calibration data and loses on the holdout has failed the gate.

### If the gate is missed

If the candidate misses ML01 or ML02, the rule baseline is retained as the shipped detector and
the measured gap is recorded in the release evidence. The release is not rescued by relaxing the
threshold after seeing the results; that would invalidate the holdout. The v1 regression must
pass with the model enabled and with it disabled, which is also the operational fallback when the
model process is unavailable.

## Local incident investigation assistant (v2.0)

The assistant reads local telemetry, proposes a cause and cites evidence. Operators decide what
to do; deterministic services retain their own recovery and trading responsibilities.

### Runtime

| Component | Decision |
| --- | --- |
| Trigger | Alertmanager sends a structured incident ID and the witnessed incident time T0 |
| Query surface | A fixed catalogue permits read-only PromQL, LogQL and, when available, trace lookups |
| Local knowledge | Versioned architecture decisions and runbooks are indexed locally |
| Model | A pre-staged quantized 7B–8B Ollama model and an embedding model in the offline bundle |
| Recorded facts | Model digest, licence, CPU, context length, token budget and peak service memory |
| Credentials | The assistant's service account has read-only credentials |

### Report contract

The initial report covers the ten minutes up to T0. The final report covers T0 − 10 through
T0 + 10 minutes and is issued only after that window closes. Both report revisions are preserved
with their as-of timestamps and their links to the locally indexed architecture decisions or
runbooks.

The report is JSON first and validated for incident ID, interval, evidence cutoff, hypothesis,
evidence references, missing signals, runbook and model version. Each evidence item must resolve
to a timestamped metric, log or trace. Markdown is rendered from that JSON; the renderer does not
add claims. When evidence is insufficient, the assistant returns `INSUFFICIENT_EVIDENCE` with the
missing signals instead of guessing. A deterministic summary is labelled as a fallback when
inference is unavailable.

### Acceptance and isolation

| Gate | Conditions for the v2 release |
| --- | --- |
| AI01 Correctness | Separate held-out incidents covering an engine failure, a stalled analytics consumer and an ambiguous alarm; at least three variants per class; expected cause or abstention and all cited evidence must match the available signals |
| AI02 Timing | Initial complete report p95 ≤ 25 s from webhook receipt on a warm CPU-only model, measured over at least 20 warm cases; record cold start, first-token and alert delivery times; issue the final report within 60 s of the complete evidence window becoming available |
| AI03 Offline run | Enforce outbound denial across every service in the runtime profile; with cached images and weights run a positive local health check, a denied outbound probe and a complete incident; require no successful external connections and peak model service RSS ≤ 12 GB |

The ambiguous alarm exists to test abstention. A confident wrong cause is a failed AI01 case even
if the prose is plausible; the expected abstention is part of the label set, and so is the
evidence list. Scenario names and injected fault labels are kept out of the assistant's inputs,
so a correct answer cannot come from reading the test's own metadata.

Local-only runtime is a project privacy decision. The bundle preparation step may fetch public
dependencies separately, but the runtime profile must survive with outbound access denied. Access
to logs is controlled, secrets are redacted, and the model's read-only queries are recorded so a
reviewer can reconstruct exactly what the assistant saw.

## What the extension gates rule out

- Reporting a detection on the training distribution as evidence of generalisation.
- Counting one episode more than once to reach the recall target.
- Reporting the candidate's latency without the baseline's latency, cold start and warm-up.
- Letting the model change trading state, cancel orders or write to the journal.
- Free-form incident reports whose citations cannot be resolved to a timestamped signal.
- A hosted inference dependency that would make the offline run unreproducible.

## Release obligations

| Release | Obligation |
| --- | --- |
| v1.1 | Pass ML01 and ML02; repeat the v1 regression with the model enabled and disabled; attach the labelled corpus manifest, evaluator and per-episode results |
| v2.0 | Pass AI01–AI03 and the v1 regression; all earlier released components pass their existing gates; attach the held-out incident corpus and both report revisions |

The gates are described in the same terms as the other release gates in
[Deployment and Releases](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Deployment-and-Releases)
and in
[`docs/releases/release-gates.md`](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/releases/release-gates.md).

## Related documents

- [ADR 0005 — post-trade limits and ML evaluation](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/adr/0005-post-trade-limits-and-ml-evaluation.md)
- [ADR 0006 — offline incident investigation](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/adr/0006-offline-incident-investigation.md)
- [SRE and Failure Drills](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/SRE-and-Failure-Drills) — readiness, verdicts and the runbooks the assistant indexes.
- [Deployment and Releases](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Deployment-and-Releases) — the v2 profile and the offline verification command.
