# ADR 0012: Operator console and implemented observability surface

## Status

Accepted. This ADR records the operator surface that is actually implemented and the observability
components that ship with the profiles; it supersedes the presentation-level wording of the original
specification where that wording names a React console or OpenTelemetry.

## Context

The acceptance specification describes an operator and evidence surface as a "React console via a
thin gateway adapter, OpenTelemetry, Prometheus, Grafana and Loki". The shipped system must be
reviewable through committed code, reproducible runs and an evidence trail rather than through a
technology label. This ADR therefore separates what is required (an operator must be able to see the
trade, the book, the limits and the node state without editing files) from the implementation
choice.

## Decision

The operator console is a dependency-free HTML/JavaScript page served by the Java operator-console
service. It consumes the read-only JSON endpoints of the engine, gateway and analytical projection
and renders, from the durable and analytical sources:

- session, book, active node, epoch and leader state;
- individual fills with seller, quantity, price and stable execution identity;
- book depth, resting quantity, buyer turnover, limit, utilization and alerts;
- raw deliveries next to unique fills, and the verification verdict with a link to the saved report;
- controls to start the fixtures, change the load profile, drop one reply and stop the local primary.

The implementation deviates from the specification in the following deliberate ways:

- **No React build step.** A static page keeps the acceptance environment reproducible without a
  Node toolchain and keeps the console available in the offline profile.
- **No OpenTelemetry agent.** Traces and correlated identifiers are carried as structured JSON log
  fields (`trace_id`, `execution_id`, `command_id`) and the same identifiers are exposed in the HTTP
  and analysis records. Adding an OTel collector is additive work and is not required for the gates.
- **Prometheus, Grafana and Loki ship with the v1/v2 Compose profiles** and are the supported
  observability stack; the engine, gateway, relay, streams job and sink expose bounded-label
  `/metrics` and structured logs. Grafana dashboards survive restarts by provisioning from committed
  files.

## Consequences

- The claim "React console + OpenTelemetry" is not used anymore in the derived documentation; the
  specification table stays as historical input, and every other document links here instead.
- Reviewers can verify the operator surface by opening the console endpoint of a running profile;
  the screenshots and demo recordings remain recordings of that shipped page.
- The observable pipeline (offered/accepted/rejected, leader epoch, replica lag, outbox age, Kafka
  lag, sink watermark, verifier discrepancies) stays as the bounded metric inventory; a future OTel
  collector would wrap these existing instruments rather than duplicate them.
