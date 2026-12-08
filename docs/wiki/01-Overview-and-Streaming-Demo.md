# Overview and Streaming Demo

Resilient Core Trading is a synthetic EUR/USD execution venue. It exists to demonstrate one
incident end to end and to prove, with independently inspectable evidence, exactly what a
correct system must observe when that incident occurs.

The incident is short:

> A buyer's limit order is fully filled and durably committed, but the client never receives the
> reply. The operator must distinguish **two genuine partial fills** from a **repeated delivery**
> of the second fill, and must show the exact amount counted against the buyer's post-trade
> limit.

Everything in the repository — the API, the storage layout, the verification tooling and the
release gates — is shaped by that case. The reference scenario ends with two unique fills,
**USD 66,000** buyer turnover, **82.5 %** limit utilization, exactly **one** 80 % warning and
**zero** 100 % alerts.

## The acceptance trade

The case is fixed. It runs from a fresh synthetic session and is never varied between releases;
only the components that must observe it advance.

| Step | Input or action | Expected observation | Delivered by |
| --- | --- | --- | --- |
| 1 | Set buyer B's USD session limit to 80,000 and initial turnover to zero. | An empty book, no executions and no threshold alerts. | v0.1 core |
| 2 | Seller S1 offers 30,000 EUR, then S2 offers 70,000 EUR. Both ask 1.1000 USD per EUR. | At one price level, S1 has time priority over S2. | v0.1 core |
| 3 | B submits a limit buy for 60,000 EUR at 1.1000 using a persisted command ID. | F1 buys 30,000 EUR from S1. F2 buys 30,000 EUR from S2. B is filled. | v0.1 core |
| 4 | Stop the active engine after durable commit and before the gateway delivers the response. Retry the same command after promotion. | The client receives the original order ID and the same two execution IDs. S1 is filled. S2 has 40,000 EUR resting. | v0.2 recovery |
| 5 | Deliver F2 again at a new Kafka offset, drain to the declared end of the run, then verify. | Two unique fills. USD 66,000 turnover. Utilization 82.5 %. One 80 % warning. Zero 100 % alerts. | v1.0 post trade |

The "delivered by" column names the release that carries the required capability. It does not
weaken the case: every release is validated against the same fixture data and the same golden
numbers, and the earlier steps must keep passing when a later release adds its part.

In domain units the scenario is compact. The two sell orders are 300 lots (30,000 EUR) for S1 and
700 lots (70,000 EUR) for S2; at a price of 11,000 ticks the notional is 11,000 × 300 =
3,300,000 USD cents, or USD 33,000 per fill. The complete book state and the expected money are
committed in
[`fixtures/two_fill.json`](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/fixtures/two_fill.json),
with the smaller regression in
[`fixtures/one_fill.json`](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/fixtures/one_fill.json).

## Two genuine fills versus one repeated delivery

The trade produces two fills because two resting orders sit at the same price. Price-time
priority selects S1 first, then S2, and the incoming order is larger than either maker:

| Fill | Execution ID | Maker | Taker | Lots | Notional |
| --- | --- | --- | --- | --- | --- |
| F1 | `fx1/3/1` | `fx1/1` (S1) | `fx1/3` (B) | 300 | USD 33,000 |
| F2 | `fx1/3/2` | `fx1/2` (S2) | `fx1/3` (B) | 300 | USD 33,000 |

S1 is fully filled, S2 keeps a resting remainder of 400 lots (40,000 EUR), and the buyer's order
is filled. The two execution IDs are derived from the book/session prefix, the command sequence
and the fill ordinal, so they are stable across a replay and across a leader change.

A repeated delivery is a different thing entirely. When F2 is published again at a new Kafka
offset, the venue sees **three raw deliveries** (F1 once, F2 twice) that resolve to **two unique
executions**. Delivery metadata — topic, partition, offset and attempt — is transport evidence
and never part of the business payload. The canonical stream retains the first business digest
per execution ID, counts and suppresses the identical duplicate, and the post-trade monitor
adds turnover per unique execution only. That is why the money stays at USD 66,000 and the 80 %
warning fires once rather than twice.

Confusing the two cases produces visible failures, and the verifier must catch them:

| Corrupted observation | Required verifier result |
| --- | --- |
| F2 removed entirely | Reports USD 33,000 as a mismatch and exits nonzero |
| F2 counted twice | Reports USD 99,000 as a mismatch and exits nonzero |
| Sellers swapped while the aggregate is correct | Fails on fill identity and counterparties |

The repeated delivery is not a defect in the venue; it is an expected transport event. Losing a
genuine fill or double-counting one is a defect.

## What the demo shows

One screen must show the money and the evidence together:

- The pinned buyer, session, command ID, order ID, active node and epoch.
- The two individual fills with seller, quantity, price and stable execution ID.
- Book depth and resting quantities aligned with buyer turnover, the limit, utilization and
  threshold alerts.
- Raw deliveries and unique fills shown separately, so a duplicate is visible without hiding
  the two genuine fills.
- A verdict linked to the saved verification report.

The first public demo runs the acceptance trade, repeats F2, and ends with the matched totals:
USD 66,000, 82.5 % of the limit, one warning. The v0.1 operator view is deliberately smaller: a
live journal view and fixed fixture controls, which is enough to show that the two fills and the
turnover come from committed records rather than from the display layer.

The `v1.4.0` release publishes a two-minute English-voiced walkthrough generated from a live run
(terminal scenes from the run's real receipts and verifier verdicts, operator-console screenshots,
committed narration). See [the demo-video note](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/releases/demo-video.md) and the release
assets; reproduction uses `scripts/build_demo_video.py`.

## Reproduce the demo

The command set is introduced by the release that implements it. Until the v0.1 tag, these
commands are the acceptance interface: they are the release's acceptance criteria and are not all
present in every checkout. From a checkout of a tagged release:

```bash
make up-core     # start the minimal Compose profile, apply migrations, seed principals and limits
make demo        # run the scripted trade in a fresh namespace
make verify      # verify the current run (or an explicit RUN_ID) and print the evidence path and verdict
make down        # stop services and preserve evidence and persistent volumes
```

`make verify` accepts an explicit run identifier, for example `make verify RUN_ID=<id>`, so a
reviewer can re-evaluate a run that was produced earlier without re-running the trade. It exits
with `0` for PASS, `1` for FAIL and `2` for BLOCKED, which makes it usable directly in CI.

Later releases add commands to the same interface:

```bash
make demo-recovery  # v0.2: lost reply, leader promotion, recovery and RTO trials
make chaos-recovery # v0.2: F03, F05 and the database part of F09
make up-v1          # complete v1.0 profile: Kafka, Schema Registry, ClickHouse, console, observability
make chaos-test     # run the failure matrix and write an immutable run directory
make bench          # run the documented load protocol on the reference host
make up-v2          # staged images, model weights, embeddings and runbooks for the offline assistant
make offline-verify # run a local incident while outbound access is blocked
```

Under v0.1, `make demo` drives the core profile and matches the two-fill acceptance case in
memory and from durable storage. Under v0.2, `make demo-recovery` runs step 4 (stop after commit,
retry after promotion), exports and verifies the journal and performs three witnessed RTO trials.
Under v1.0, `make demo-v1` runs steps 3-5 end to end: the trade goes through the gRPC gateway, the
second fill is delivered again at a new Kafka offset, a terminal marker closes the run at the
declared cut, and the independent analytical verifier confirms two unique fills, three raw
deliveries, USD 66,000 turnover, 8,250 bps utilization, one 80% warning and zero 100% alerts in
ClickHouse. `make chaos-v1` re-runs F06-F09.

Reproduction is expected to work from a fresh clone on the declared prerequisites: Docker with
Compose, Java 21, Maven and Python 3.12. The Python verifier uses the standard library only, so
a reviewer does not install a package set to check a result.

## What a reader should look for

| Observation | Where to see it | Pass condition |
| --- | --- | --- |
| Two fills, not one and not three | Journal events and receipts for command sequence 3 | Exactly `fx1/3/1` and `fx1/3/2`, each once |
| Fill identities | Receipt `execution_ids`, `events.jsonl` | Both IDs returned on the original receipt and on the retry |
| Resting remainder | Canonical book document and the console | S2 order `fx1/2` shows 400 open lots out of 700 |
| Money | Receipts, canonical stream, ClickHouse projection | USD 66,000 = 6,600,000 cents |
| Utilization | Limit monitor output | 8,250 bps = 82.5 % of the 80,000 limit |
| Notifications | Alert records | Exactly one 80 % alert, zero 100 % alerts |
| Duplicate handling | Raw delivery counts beside unique fills | Three raw deliveries, two unique executions, unchanged turnover |
| Verdict | `verdict.json` and the command exit code | PASS (0) with a complete reconciliation |

## Reading the evidence

Every run writes one immutable directory containing a manifest, recorded intents and
acknowledgements, a fault timeline, journal and stream positions, expected and observed results,
differences, timings and `verdict.json`. The engine export is the evidence of record for the run
and follows the published
[journal export contract v1](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/contracts/journal-export-v1.md);
the book state inside it follows the
[canonical book document v1](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/contracts/canonical-book-v1.md).
The console and the verifier read those contracts, not the engine source.

## Where to go next

- [Domain and Units](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Domain-and-Units) — ticks, lots, cents, matching rules and the fixture arithmetic.
- [Architecture and Contracts](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Architecture-and-Contracts) — one writer, the journal, replay, the outbox and the module layout.
- [Architecture Decisions](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Architecture-Decisions) — the six decisions that constrain the implementation.
- [Analyst and AI Extensions](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Analyst-and-AI-Extensions) — the optional ML and incident-assistant releases.
- [SRE and Failure Drills](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/SRE-and-Failure-Drills) — the failure matrix, readiness and verdicts.
- [Deployment and Releases](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Deployment-and-Releases) — profiles, commands, tagging and evidence.

## Visual index

- [D1 runtime deployment](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d1-runtime-deployment.png) - host processes, containers and the shared fence.
- [D2 order and recovery sequence](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d2-order-recovery.png) - commit/ack boundary, lost reply and promotion.
- [D3 post-trade data flow](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d3-post-trade-flow.png) - raw deliveries, canonical fills and reconciliation.
- [D4 sink failure sequence](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d4-sink-failure.png) - record N at the insert/commit boundary.
- [D5 observability and evidence](https://raw.githubusercontent.com/SergeyGer/Resilient-Core-Trading/v1.4.2/docs/wiki/images/d5-observability-evidence.png) - interfaces, verifiers and the release manifest.

## Watch, replay and verify

- [Watch the two-minute walkthrough on YouTube](https://youtu.be/HN2BBbGp4Uo) with English narration and captions.
- [Stream the film inline](https://sergeyger.github.io/Resilient-Core-Trading/) with selectable English captions.
- [Open the interactive read-only replay](https://sergeyger.github.io/Resilient-Core-Trading/replay.html): press play, seek the recorded event sequence, and inspect the buyer, fills, limits and both current-run verifier results.
- [Download the evidence](https://github.com/SergeyGer/Resilient-Core-Trading/releases/latest) and read the [operator recording method](https://github.com/SergeyGer/Resilient-Core-Trading/blob/main/docs/releases/v1.4.2-operator-recording.md).

The historical v1.4.0 and v1.4.1 walkthroughs remain linked at their original releases.
