# Market Context and Domain Relevance

Resilient Core Trading is a synthetic **electronic trading venue** for **spot foreign exchange
(FX)**. It models the part of the trade lifecycle where an order is priced, matched and executed,
and where the resulting economic obligation must remain correct through retries, process failure,
failover and post-trade reconciliation. The venue uses a single EUR/USD limit order book, integer
price ticks, lot quantities and a durable journal, so the domain behaviour is observable and
repeatable without relying on a live market.

The project is written for people who build or operate market infrastructure, not for trading
strategies or investment advice. It is a reference implementation of the control plane around a
trade: **order admission, pre-trade risk, deterministic matching, execution reporting, durable
booking, exactly-once economic effect and post-trade controls**.

## The market and its life cycle

In an order-driven cash market, a **buy-side** or **sell-side** participant submits an order through
an **order management system (OMS)** or **execution management system (EMS)** to a trading venue.
The venue applies **pre-trade risk controls**, assigns the order to the relevant instrument and
**order book**, and applies a matching algorithm. Under **price-time priority**, the best price is
executed first and, at the same price, the earliest resting order has precedence.

A **limit order** specifies a price and quantity. It may execute in full or in part; each execution
is a **fill**. The **aggressor** (the incoming order) takes liquidity from **resting orders** that
were placed by **market makers** or other **liquidity providers**. The **notional** is the executed
quantity multiplied by the execution price. In FX, the pair has a **base currency** (EUR) and a
**quote currency** (USD), and the venue may report quantities in **lots**, prices in **ticks** and
cash amounts in minor units such as **cents**.

After matching, the venue or its clearing and settlement chain produces an **execution report** or
**trade confirmation**. In real markets this leads to **clearing**, **settlement**, **position
keeping**, **trade reporting** and **post-trade reconciliation**. Spot FX is a cash market with a
short settlement horizon; FX forwards, swaps, futures and options are **derivatives** and add
**margin**, **collateral**, **clearing-house** and **counterparty-risk** mechanics. This project
deliberately models the spot cash-market execution and post-trade control layer; it does not model
the derivatives life cycle.

The reference incident is a classic **operational risk** event:

1. a client order is accepted and matched;
2. the trade is durably committed;
3. the acknowledgement to the client is lost;
4. the client retries the same **client order ID**;
5. a failover promotes a standby writer to a new **leader epoch**.

The correct outcome is **one economic trade**, not two. The retry must return the original identity
and economics, the repeated delivery must be distinguished from a genuine second fill, and the
buyer's post-trade limit utilization must count the trade once. This is the domain of
**idempotency**, **safe retries**, **fencing**, **replay** and **reconciliation**.

## Why the domain is hard

Trading platforms are unforgiving systems of record. A lost reply is not a cosmetic error: if a
retry creates a second fill, the participant has an unintended position, an unintended **notional
exposure**, and potentially a **limit breach**. If the system silently drops a genuine fill, the
participant has an unhedged position. Both outcomes create **market risk**, **credit risk** and
**settlement risk**, and both are difficult to reconstruct after the fact without an authoritative
journal.

The hard parts this project exposes are therefore domain problems first and software problems
second:

- **Order identity** - a client order ID, venue order ID and execution ID must remain stable across
  retries, reconnects and failover.
- **Exactly-once economic effect** - the transport may be at-least-once, but the position, turnover
  and limit usage must change exactly once.
- **Durable booking before acknowledgement** - the **system of record** must survive a crash between
  commit and reply.
- **Writer fencing** - a promoted standby must have a higher **epoch** so an old writer cannot
  continue to mutate the book.
- **Deterministic matching and replay** - given the same committed inputs, the book and the
  execution sequence must be reproducible for audit and incident review.
- **Post-trade reconciliation** - the journal, raw market-data stream, canonical fills and analytical
  projection must agree on executions, notional, turnover and limit utilization.
- **Auditability** - operators and reviewers need read-only evidence that explains the trade without
  mutating it.

## Who benefits from the project

| Role | Why it matters |
| --- | --- |
| Venue, exchange and matching-engine engineers | A compact reference for order-book rules, price-time priority, partial fills, fencing and deterministic replay. |
| Buy-side and sell-side OMS/EMS and execution platform teams | A way to reason about client order IDs, retries, execution reports, duplicate suppression and execution quality under failure. |
| Post-trade operations, clearing and settlement teams | A concrete model of booking integrity, confirmation, reconciliation, notional turnover and limit consumption. |
| Market risk, pre-trade risk and product control | A safe environment to test pre-trade limits, post-trade threshold warnings and one-trade-one-exposure controls. |
| Compliance, surveillance and internal audit | Explainable order, fill and recovery evidence with an immutable audit trail and a read-only replay. |
| SRE, production support and incident response | Repeatable failure drills for lost replies, sink crashes, failover, backlog and recovery, with explicit RPO/RTO thinking. |
| Data engineering, analytics and model risk | Canonical event streams, analytical projections and ML/LLM assistance grounded in the same evidence as the official books. |
| Reviewers, educators and architects | An executable teaching model of a trading venue that demonstrates why market infrastructure is designed around correctness rather than optimistic request/response. |

## Professional vocabulary used in this project

| Term | Meaning in this context |
| --- | --- |
| **Venue** | The execution facility that accepts orders and produces fills; here a simulated spot FX venue. |
| **Spot FX** | A cash market for near-immediate exchange of one currency for another; EUR/USD is the modelled pair. |
| **Derivative** | A contract whose value derives from an underlying; FX forwards, swaps, futures and options are examples not executed by this simulation. |
| **Order book** | The set of resting buy and sell orders for an instrument. |
| **Limit order** | An order to trade at a specified price or better. |
| **Market order / aggressor** | An incoming order that executes against resting liquidity. |
| **Price-time priority** | Best price first; among equal prices, earliest order first. |
| **Fill / execution** | A partial or complete match between a buyer and a seller. |
| **Maker / taker** | A resting liquidity provider and the incoming liquidity consumer. |
| **Notional** | Executed quantity multiplied by execution price, expressed in the quote currency. |
| **Lot / tick** | Venue quantity unit and minimum price increment. |
| **Execution report** | The message that reports an order state change or fill to the participant. |
| **Client order ID** | The participant's stable identifier for an order across retries and reconnects. |
| **Idempotency** | The property that repeating an operation does not repeat its economic effect. |
| **At-least-once delivery** | A transport guarantee that permits duplicates; the application must deduplicate them. |
| **Exactly-once effect** | The business outcome changes once even if messages are delivered more than once. |
| **Outbox / relay** | A durable hand-off pattern between the journal and the event stream. |
| **Writer fence and epoch** | The ownership mechanism that prevents a stale writer from mutating the book after failover. |
| **RPO / RTO** | Recovery point objective and recovery time objective for durable state and service restoration. |
| **Post-trade reconciliation** | Comparison of journal, execution stream, projection and risk totals to prove one economic outcome. |
| **Limit utilization** | Post-trade turnover measured against the participant's credit or trading limit. |
| **Pre-trade risk** | Admission controls applied before an order reaches the matching engine. |
| **Audit trail** | The immutable sequence of committed events and evidence used for review and regulatory-style investigation. |

## Scope, safety and non-goals

The venue is deliberately **synthetic and local**. It is not a production exchange, not a live
market-data feed, not a broker and not an investment product. It has no connectivity to real
liquidity providers, clearing houses or settlement systems, and it does not claim production
certification, regulatory approval or a capacity result. The numbers are reproducible venue
fixtures, not live market prices.

The scope is the **cash-market execution and post-trade control plane** for spot FX. The same
control questions - order identity, exactly-once booking, fencing, confirmation, reconciliation and
audit - recur in equities, futures, options and other cleared or bilateral derivatives, so the
reference architecture is transferable even though the specific instrument here is spot FX.

## Where to go next

- [Overview and Streaming Demo](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Overview-and-Streaming-Demo) - the acceptance trade and what the
  recorded evidence demonstrates.
- [Domain and Units](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Domain-and-Units) - integer ticks, lots, cents and fixture arithmetic.
- [Architecture and Contracts](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Architecture-and-Contracts) - the writer model, journal, events and
  API contracts.
- [Analyst and AI Extensions](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Analyst-and-AI-Extensions) - ML Sentinel and the local read-only
  incident assistant.
- [SRE and Failure Drills](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/SRE-and-Failure-Drills) - failure modes, evidence and verdict semantics.
- [Deployment and Releases](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Deployment-and-Releases) - profiles, commands, gates and release evidence.
