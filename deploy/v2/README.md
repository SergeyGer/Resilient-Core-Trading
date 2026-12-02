# v2.0 local incident assistant profile

The v2 profile is the offline incident-investigation environment. It is independent of the trading
and post-trade profiles: the deterministic services keep their own recovery responsibilities and an
operator decides what to do from the assistant's report, the cited evidence and the runbooks.

## Services

| Service | Role | Image / source |
| --- | --- | --- |
| `prometheus` | Local metrics store; scrapes the incident telemetry player with explicit timestamps | `prom/prometheus:v2.55.1` (pinned) |
| `alertmanager` | Sends structured incident alerts (`incident_id`, witnessed time) to the assistant webhook | `prom/alertmanager:v0.27.0` (pinned) |
| `loki` | Local log store with pushed incident log lines | `grafana/loki:3.2.1` (pinned) |
| `telemetry-player` | Serves the committed incident corpus as a Prometheus target and pushes incident logs to Loki; each incident is anchored to a recent time window | `python:3.12-slim` + `deploy/v2/telemetry_player.py` |
| `ollama` | Local model service; serves the quantized 7B model and the embedding model from the pre-staged host model directory (read-only binary/libs, mounted weights) | `ubuntu:24.04` + host `/usr/local/bin/ollama` |
| `assistant` | Read-only incident assistant: fixed query catalogue, JSON-first validated report, Markdown rendering, preserved revisions | `python:3.12-slim` + `services/assistant/assistant.py` |

The assistant container runs as a non-root user with a read-only root filesystem; only the report
volume is writable. It never writes telemetry and the catalogue has no write queries.

## Local model bundle

| Item | Value |
| --- | --- |
| Chat model | `qwen2.5:7b-instruct` (quantized 7B, Apache-2.0, digest recorded in the report model metadata) |
| Embedding model | `nomic-embed-text` (used only to build the local runbook/ADR index) |
| Weights | pre-staged in `/usr/share/ollama/.ollama/models` on the host; mounted into the container |
| Inference | CPU-only, `GGML_CPU_TILED_MM=0`, `GGML_CPU_DISABLE_FUSION=1`, one parallel slot, keep-alive |
| Token budget | bounded by `ASSISTANT_TOKEN_BUDGET` (default 96 output tokens) and a 1024-token context |

The runbook/ADR search index is built once by `make v2-index` and committed as
`fixtures/assistant_index/index.json`; the assistant cites the runbook id, title, path and file
digest in every report.

## Commands

```bash
make v2-index   # build the local runbook/ADR embedding index (needs the staging model)
make v2-up      # start Prometheus, Alertmanager, Loki, telemetry player, Ollama and the assistant
make v2-gate    # AI01 correctness, AI02 timing and AI03 offline isolation with evidence
make v2-down    # stop the profile
```

## Offline isolation (AI03)

`deploy/v2/docker-compose.v2-offline.yml` overrides the profile network to be internal: no service
has an external route. With cached images and the pre-staged weights the gate runs a positive local
health check, a denied outbound probe from the service containers and a complete incident, and
records the peak model-service RSS. The bundle preparation (image pulls, model pulls) happens
separately and is documented in the release evidence.
