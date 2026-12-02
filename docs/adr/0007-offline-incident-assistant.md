# ADR 0007: Offline incident investigation assistant

- **Status:** Accepted — implemented and gated in v2.0.0
- **Applies to:** v2.0 and later
- **Supersedes:** none
- **Related:** [ADR 0001](0001-scope-and-numeric-units.md), [ADR 0004](0004-kafka-and-clickhouse-deduplication.md)

## Context

The v2.0 release adds a local incident investigation assistant. It reads telemetry, proposes a
cause and cites evidence. It must not become part of the trading or recovery control path, must run
without external network access for the investigation itself and must never let an unvalidated model
statement reach an operator as if it were evidence.

## Decision

1. **Local runtime only.** The v2 profile runs Prometheus, Alertmanager, Loki, a telemetry player,
   a quantized 7B Ollama model and an embedding model on the local host or local containers. The
   bundle preparation may fetch public dependencies; the runtime profile has no external route in
   the AI03 offline configuration.
2. **Fixed read-only query catalogue.** The assistant may only execute the queries listed in
   `contracts/assistant/query-catalogue-v1.json` (PromQL subset, LogQL subset and optional trace
   lookups). The catalogue is versioned and has no write queries. The assistant records every
   executed query with its window and result count.
3. **JSON-first, validated reports.** The model only proposes a hypothesis, a short summary, a
   confidence and a sufficiency flag inside a bounded prompt. The service assembles the full report
   from catalogue results, validates it (required fields, interval and cutoff, evidence resolution,
   catalogue ids, missing signals, runbook and model metadata) and renders Markdown from the
   validated JSON. Invalid output falls back to a deterministic summary explicitly labelled as a
   fallback.
4. **Two revisions with as-of timestamps and evidence links.** The initial report covers the ten
   minutes up to the witnessed incident time T0. The final report covers T0−10 through T0+10
   minutes and is issued only after the window closes. Both revisions are preserved with their
   as-of timestamps, evidence links and the runbook revision.
5. **Abstention over invention.** When the evidence is insufficient the report status is
   `INSUFFICIENT_EVIDENCE`, the missing signals are enumerated and the report does not cite
   unavailable evidence. A model alert or report is a review signal; the operator decides.
6. **Read-only service account.** The assistant container runs as a non-root user with a read-only
   root filesystem and only the report volume writable. It has no credentials for the trading
   journal and no write access to telemetry.

## Consequences

- The assistant cannot be used to mutate trading state or telemetry; a compromised model response
  can at worst produce an invalid report, which validation rejects and labels as a fallback.
- The acceptance gates are measurable against a committed incident corpus: AI01 correctness on
  held-out incidents, AI02 cold/warm timing and AI03 offline isolation with outbound denial.
- The local model bundle is versioned by digest, licence, context length and token budget, and the
  model-service RSS is part of the AI03 evidence.
