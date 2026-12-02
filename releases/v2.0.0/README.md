# v2.0.0 — Assistant

The local incident investigation assistant: it reads local telemetry, proposes a cause and cites
evidence. Operators decide what to do; the deterministic trading, recovery and post-trade services
keep their own responsibilities and the assistant cannot write to them.

## What is in this release

- **Offline v2 profile** (`deploy/v2/`): Prometheus, Alertmanager, Loki, an incident telemetry
  player, a pre-staged quantized 7B Ollama model with the embedding model, and the read-only
  assistant container. The offline override makes the whole profile network-internal.
- **Fixed read-only query catalogue** (`contracts/assistant/query-catalogue-v1.json`): 13 versioned
  queries — a PromQL subset over the local Prometheus, a LogQL subset over the local Loki and an
  optional trace lookup. There are no write queries and every executed query is recorded with its
  window and result count.
- **JSON-first validated reports** (`contracts/assistant/report-schema-v1.json`): the assistant
  queries the catalogue, asks the local model for a hypothesis, validates incident id, interval and
  evidence cutoff, hypothesis, evidence resolution, missing signals, runbook revision and model
  metadata, and renders Markdown from the validated JSON. The initial report covers T0−10m through
  the witnessed incident time T0; the final report covers T0−10m through T0+10m and is issued after
  the window closes. Both revisions are preserved with as-of timestamps and evidence links.
- **Abstention and fallbacks**: `INSUFFICIENT_EVIDENCE` reports name the missing signals and never
  invent evidence; a deterministic summary is labelled when inference is unavailable. Deterministic
  telemetry guardrails corroborate or override the model cause so a confident model statement cannot
  contradict the strongest local signal.
- **Local runtime and privacy**: the assistant container is non-root with a read-only root
  filesystem; the model and the telemetry are local; the model digest, licence, context length,
  token budget and the runbook/ADR embedding index are versioned in the evidence.
- **Held-out incident corpus** (`fixtures/v2_incidents/corpus-v1.json`): nine held-out incidents
  covering engine failure, stalled analytics consumer and ambiguous alarm (three variants per
  class), twenty warm timing cases and one complete offline incident. Scenario classes and expected
  causes stay in the evaluator; the assistant receives telemetry only.
- **Gate driver** (`scripts/v2_gate.py`): AI01 correctness with the cited evidence re-resolved
  against the telemetry, AI02 cold/warm timing, and AI03 isolation with denied outbound probes, a
  complete in-container incident and model RSS sampling.

## Acceptance evidence

| Gate | Result |
| --- | --- |
| AI01 held-out incidents | **9 of 9** — 3 engine-failure, 3 stalled-consumer and 3 ambiguous-alarm variants; expected cause or abstention and every cited evidence item matched the available signals |
| AI01 alert path | Incidents delivered through Alertmanager; first delivery handled in 25.7 s including the cold model start |
| AI02 initial report p95 (≥ 20 warm cases) | **3,014 ms** (target ≤ 25,000 ms; 20 of 20 cases produced by the model, no deterministic fallback) |
| AI02 final report p95 | **2,525 ms** from the completed evidence window (target ≤ 60,000 ms) |
| AI02 first-token and cold start | first-token p50 233 ms (max 1,059 ms); cold start from the offline profile 123.7 s including container start and first model load |
| AI03 internal-only network | Profile network is internal; outbound probes from the assistant and telemetry containers were denied; no successful external connections |
| AI03 complete incident | Validated report produced inside the isolated profile: status CONFIDENT, cause engine_failure, 10 evidence items, model path |
| AI03 model memory | peak Ollama RSS **4,694 MB** (target ≤ 12,000 MB); assistant peak 18 MB |
| v1 regression | PASS (v1.0 acceptance trade with the analytical projection and independent verifiers) |
| Local model bundle | `qwen2.5:7b-instruct`, digest `845dbda0ea48…`, Apache-2.0, 7.6B parameters, Q4_K_M; `nomic-embed-text` for the runbook index |

## Reproduction

```bash
make v2-index    # build the local runbook/ADR embedding index
make v2-up       # Prometheus, Alertmanager, Loki, telemetry player, Ollama and the assistant
make v2-gate     # AI01 / AI02 / AI03 with the committed incident corpus
make v2-down
```

The v1 regression evidence referenced by the gate is produced by `make up-v1 && make demo-v1`.

## Known limitations

- The incident corpus is synthetic and scenario-based; real production incidents would be added to
  the held-out set as they become available. The assistant's reports are advisory review material.
- The trace lookup reports the trace store as unavailable in this profile; the report lists it as a
  missing signal instead of inventing trace evidence.
- Timings were measured on the available acceptance host with the local CPU-only model; the host,
  model digest and token budget are recorded in the evidence so the run can be repeated.
- The v1.0 reference-host performance targets are not met on the same host; the measured deviation
  and the engineering follow-up are tracked in issue #20 and `docs/releases/reference-host.md`.
- The assistant never writes to the trading journal, telemetry or post-trade stores; it has no
  credentials for them.
