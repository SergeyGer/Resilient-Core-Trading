# ADR 0006: Offline incident investigation

- **Status:** Proposed — v2.0 decision
- **Applies to:** v2.0
- **Supersedes:** none
- **Related:** [ADR 0003](0003-journal-and-snapshots.md), [ADR 0005](0005-post-trade-limits-and-ml-evaluation.md)

## Context

An operator on call has the telemetry, the runbooks and the architecture decisions, but not
always the time to read them under pressure. The v2.0 assistant is meant to shorten the first
pass: read local telemetry, propose a cause and cite the evidence for it. Operators still decide
what to do, and the deterministic services keep their own recovery and trading
responsibilities.

The demonstrator is also used to show a privacy-preserving position. Market data, identities and
credentials are synthetic, but the principle is stated: incident investigation should not depend
on sending telemetry to an external service. That makes outbound access a property to verify, not
a deployment preference.

Two risks follow. A fluent report can look authoritative while citing nothing, and a model with
tool access can do damage that a read-only agent cannot. The design has to make both failures
hard.

## Decision

**Local-only runtime.** The assistant runs entirely inside the offline profile, with outbound
access denied across every service in that profile. The bundle contains cached images, a
pre-staged quantized 7B–8B Ollama model, an embedding model, and locally indexed versioned ADRs
and runbooks. The bundle preparation step may fetch public dependencies separately; the runtime
may not.

**Read-only tools only.** A fixed query catalogue permits read-only PromQL, LogQL and, when
available, trace lookups. The assistant's service account has read-only credentials. The model's
queries are recorded so a reviewer can reconstruct exactly what it saw. The assistant never
calls a trading, recovery or write API.

**Triggered by a structured incident.** Alertmanager sends a structured incident ID and the
witnessed incident time T0. The initial report covers the ten minutes up to T0. The final report
covers T0 − 10 through T0 + 10 minutes and is issued only after that window closes. Both
revisions are preserved with their as-of timestamps and their links to the locally indexed ADRs
or runbooks.

**JSON first, Markdown second.** The report is validated as JSON for incident ID, interval,
evidence cutoff, hypothesis, evidence references, missing signals, runbook and model version.
Each evidence item must resolve to a timestamped metric, log or trace. Markdown is rendered from
that JSON, so the prose cannot introduce a claim that the structured report does not contain.

**Abstention is a valid answer.** When evidence is insufficient, the assistant returns
`INSUFFICIENT_EVIDENCE` with the missing signals. It does not fill the gap with a plausible
narrative. If inference is unavailable, a deterministic summary is produced and clearly labelled
as a fallback.

**Inputs are sanitised.** Scenario names and injected fault labels are kept out of the
assistant's inputs, so a correct answer cannot come from reading the test's own metadata. Access
to logs is controlled, secrets are redacted, and recorded facts include model digest, licence,
CPU, context length, token budget and peak service memory.

## Alternatives considered

- **Hosted inference API.** Rejected. It contradicts the local-only position, adds an egress
  dependency to an incident tool, and makes the offline run unreproducible.
- **Free-form text reports.** Rejected. Citations could not be resolved mechanically, and the
  report could not be validated against the available signals.
- **A write-capable remediation agent.** Rejected. Recovery and trading decisions stay with
  deterministic services and human operators; an agent that can act is a new failure domain.
- **Unbounded log retrieval or retrieval over raw logs without a query catalogue.** Rejected.
  Context, latency and cost become unbounded, and the recorded queries would no longer describe
  what was read.
- **Answering without an evidence requirement.** Rejected. Fluency is not evidence; AI01 tests the
  citations, not the tone.
- **Human-only investigation using the runbooks.** Not rejected as a practice, but it does not
  meet the stated timing and evidence-consistency goals for the v2.0 release; the runbooks remain
  the authoritative recovery procedure.

## Consequences

- Answer quality is bounded by a local quantized model. The gates measure correctness, timing and
  isolation, not model size.
- The offline bundle is large and must be staged and verified. An outbound-denied profile is the
  only supported runtime.
- Latency budgets are strict: initial complete reports within the AI02 percentile over warm
  cases, and the final report shortly after the evidence window closes.
- Abstention prevents confident fabrication but can frustrate a user; the missing-signals list is
  the actionable part of such a report.
- The assistant has no ability to change trading state, so its worst failure is a misleading
  report rather than a corrupted book.
- Both report revisions are retained as evidence, which means the assistant's own revisions are
  auditable.

## Verification

- AI01: separate held-out incidents covering an engine failure, a stalled analytics consumer and
  an ambiguous alarm, at least three variants per class. The expected cause or abstention and all
  cited evidence must match the available signals.
- AI02: initial complete report p95 ≤ 25 s from webhook receipt on a warm CPU-only model, measured
  over at least 20 warm cases. Record cold start, first-token and alert delivery times. The final
  report is issued within 60 s of the complete evidence window becoming available.
- AI03: outbound denial enforced across every service in the runtime profile. With cached images
  and weights, run a positive local health check, a denied outbound probe and a complete
  incident. Require no successful external connections and peak model service RSS ≤ 12 GB.
- Regression: the v1 acceptance checks still pass with the assistant profile present, and all
  earlier released components pass their existing gates.

## How we would justify changing this

Adding remote inference, write-capable tools, a new evidence source without a read-only
catalogue, or a report format that is not machine-validated requires a new ADR. The record would
have to state the new privacy position, the new isolation proof, the new evidence-validation
rule, and how abstention is still detected and reported. It would also have to show how a failed
or unavailable model still degrades to a labelled deterministic summary rather than to silence
or to a guess.

Changing the model, its quantization or the bundle composition is an implementation change within
this decision, provided the recorded facts, the offline verification and the AI01–AI03 evidence
are regenerated for the new bundle.
