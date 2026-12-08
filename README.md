# Resilient Core Trading

**Simulated spot FX execution venue for testing the hard parts of trade recovery.** One EUR/USD
limit order book, price-time priority, a durable journal, single-writer failover, and post-trade
reconciliation across real streaming infrastructure.

The problem this repository solves: a trade commits, the buyer's connection disappears before the
reply arrives, the writer dies, and the buyer retries. The money must stay exactly where the journal
put it.

Two optional AI tools help operators investigate unusual activity. **ML Sentinel**
flags cases where a buyer uses up their trading limit unusually quickly. A
**local LLM assistant** investigates incidents using read-only access to metrics
and logs. It suggests a likely cause, cites the supporting evidence and identifies
missing signals when the evidence is inconclusive.

[How the AI tools work and how they were evaluated](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Analyst-and-AI-Extensions)

## Watch, replay, verify

- **Watch the two-minute walkthrough** with English narration and captions on
  [YouTube](https://youtu.be/HN2BBbGp4Uo), or stream it inline with selectable captions on the
  [playback page](https://sergeyger.github.io/Resilient-Core-Trading/).
- **Open the read-only replay** in the
  [interactive replay page](https://sergeyger.github.io/Resilient-Core-Trading/replay.html): press
  play, seek the recorded event sequence, and inspect the buyer, fills, limits and both current-run
  verifier results. It is a signed-out, client-side replay with no write endpoint.
- **Download the evidence** from the
  [latest release](https://github.com/SergeyGer/Resilient-Core-Trading/releases/latest): the film,
  captions, master frames, CI and analytical evidence, publication guard and the authoritative
  evidence index with checksums.
- **Explore the method** in the
  [Overview and Streaming Demo](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Overview-and-Streaming-Demo)
  and [Deployment and Releases](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Deployment-and-Releases)
  Wiki pages.

## Architecture at a glance

```mermaid
flowchart LR
    Client["Trading client"] --> Gateway["Gateway and fenced engine"]
    Gateway --> Journal[("Durable journal")]
    Journal --> Analytics["Outbox, Kafka and ClickHouse projection"]
    Analytics --> Operator["Operator console, read-only replay and verifiers"]
```

The gateway admits commands, the active engine commits to the journal under a writer fence, the outbox
publishes the committed fills, Kafka Streams builds the canonical analytical projection, and the
operator verifiers reconcile the buyer's financial effect from independently available evidence.

## Project status

Status: **released and verified**. The current acceptance result, release history, gate evidence and
all numerical claims are documented in the
[Deployment and Releases](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Deployment-and-Releases)
Wiki page and in the latest release's evidence index. The project does not substitute laptop results
for measurements on the declared performance host.

## Start here

- [Market Context and Relevance](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Market-Context)
- [Overview and Streaming Demo](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Overview-and-Streaming-Demo)
- [Domain and Units](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Domain-and-Units)
- [Architecture and Contracts](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Architecture-and-Contracts)
- [Architecture Decisions](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Architecture-Decisions)
- [Analyst and AI Extensions](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Analyst-and-AI-Extensions)
- [SRE and Failure Drills](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/SRE-and-Failure-Drills)
- [Deployment and Releases](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Deployment-and-Releases)

Security reporting: [SECURITY.md](SECURITY.md). Licence: [LICENSE](LICENSE).
