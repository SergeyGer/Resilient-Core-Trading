# Resilient Core Trading — Development and Acceptance Specification

> Reviewable Markdown transcription generated from `Resilient_Core_Trading_Development_Specification_EN.docx`.
> The DOCX file is the binding source.
>
> DOCX SHA-256: `3c875f2b54697b99c7803f9a3e2b369c619fc2bd8fc095526f35c090ec417e1e`

ENGINEERING SPECIFICATION   /   REVISION 2.0   /   1 DECEMBER 2026

# Resilient Core Trading

Development and acceptance specification

Build a synthetic EUR/USD execution venue that lets an operator trace a retried client order to its original fills, recover the book after a process failure and reconcile the buyer’s session turnover in ClickHouse.

A buyer receives no reply although the trade committed. The operator must distinguish two genuine partial fills from a repeated delivery and show the exact amount counted against the buyer’s limit. This case drives the API, storage and release decisions throughout the project.

## Release scope

| Release | Deliverable | Acceptance evidence |
| --- | --- | --- |
| v0.1 | One book, durable journal, exact replay and a minimal operator view. | Reference matcher and the single-fill fixture. |
| v0.2 | Two engine processes share a fenced journal on one host. A client retries after a lost reply. | Key survives promotion. The previous leader loses write authority. |
| v1.0 | Kafka, ClickHouse, post-trade limit monitor, operator console and public release. | Two real fills, one repeated delivery and a verified USD 66,000 turnover. |
| v1.1 / v2.0 | Optional ML anomaly detector, followed by a local read-only incident assistant. | Labelled holdout results and incident reports with verifiable evidence. |

## How to use this specification

Start with the acceptance trade. Implement one release at a time and attach the test evidence to its GitHub tag. Numerical performance targets are release criteria awaiting measurements on the declared reference host.

Acceptance trade   ·   Client API   ·   Failure tests   ·   Release gates   ·   References

Target repository   SergeyGer/Resilient-Core-Trading

SECTION  01

# The acceptance trade

Run this exact case from a fresh synthetic session. The buy order finishes before its client receives a response. Repeating the request and replaying an execution must preserve the two legitimate fills.

| Step | Input or action | Expected observation |
| --- | --- | --- |
| 1 | Set buyer B’s USD session limit to 80,000 and initial turnover to zero. | An empty book, no executions and no threshold alerts. |
| 2 | Seller S1 offers 30,000 EUR, then S2 offers 70,000 EUR. Both ask 1.1000 USD per EUR. | At one price level, S1 has time priority over S2. |
| 3 | B submits a limit buy for 60,000 EUR at 1.1000 using a persisted command ID. | F1 buys 30,000 EUR from S1. F2 buys 30,000 EUR from S2. B is filled. |
| 4 | Stop the active engine after durable commit and before the gateway delivers the response. Retry the same command after promotion. | The client receives the original order ID and the same two execution IDs. S1 is filled. S2 has 40,000 EUR resting. |
| 5 | Deliver F2 again at a new Kafka offset, drain to the declared end of the run, then verify. | Two unique fills. USD 66,000 turnover. Utilization 82.5%. One 80% warning. Zero 100% alerts. |

## What the verifier must catch

Each fill contributes USD 33,000. In disposable copies of the observed output, remove F2 and then, in a separate run, count F2 twice. The verifier must report USD 33,000 and USD 99,000 respectively as mismatches and exit with a failure. Swapping the sellers must also fail when the aggregate amount is correct.

Keep the original one-fill case as a smaller regression. One seller offers 100,000 EUR and B buys 60,000 EUR at 1.1000. Expect one fill, 40,000 EUR resting and USD 66,000 buyer turnover. Compare the fill identities as well as the money in both fixtures.

SECTION  02

# Architecture and ownership

One writer determines the order of commands for EUR/USD. A PostgreSQL transaction makes the result recoverable. Analytics, telemetry and AI consume committed outputs asynchronously.

| Boundary | Reference implementation and owner of state |
| --- | --- |
| Client and gateway | Java 21, gRPC and Protobuf. The client persists command IDs. The gateway validates principals, applies admission controls and routes to the current writer. |
| Engine and journal | Java 21, single-writer bounded input queue. PostgreSQL on a persistent Docker volume owns the epoch, committed sequences, receipts, order events, snapshots and outbox. Both engines can access it. |
| Post-trade analytics | Apache Kafka in KRaft mode, Avro with Schema Registry, Java Kafka Streams, official ClickHouse Kafka Connect Sink and ClickHouse. One partition per book in v1. |
| Operator and evidence | React console via a thin gateway adapter, OpenTelemetry, Prometheus, Grafana and Loki. A separate Python verifier reads test inputs, client receipts, journal events and analytical outputs. |

## Failure domain

The certified deployment uses one Linux host and independent engine processes. The journal service and its volume survive the engine failure. A PostgreSQL outage suspends new confirmations. Complete host or disk loss, multi-site availability, live exchange connectivity and cross-currency netting belong to a separate design exercise.

Keep the matcher callable as a pure library. Adopt a ring buffer after profiling and passing the reference comparison. Reserve Kubernetes and multi-host quorum replication for a separately scoped release. Compose is the acceptance environment.

SECTION  03

# Matching rules and monetary units

Support one EUR/USD book with good-till-cancelled limit orders and explicit cancellation. The trading session and book identifier form an immutable stream namespace.

| Parameter | Binding rule |
| --- | --- |
| Price and size | A price tick is 0.0001 USD per EUR. One lot is 100 EUR. Persist integer price ticks and quantity lots. A notional in USD cents equals price_ticks multiplied by quantity_lots. |
| Crossing | A buy can execute at or below its limit, a sell at or above it. Select the best available price, then the oldest resting order at that price. Execute at the resting order’s price. |
| FIFO and remainder | Use the committed arrival sequence for ties. A partial fill retains the resting order’s priority. Any unfilled incoming balance rests at its limit with its original sequence. |
| Self-match | If the next eligible maker belongs to the incoming account, cancel the incoming remainder with SELF_MATCH. Earlier third-party fills stand. The resting order keeps its position. |
| Cancellation | Only the owner can cancel an open remainder. A new cancel on a filled or cancelled order returns a recorded business rejection. A retransmitted cancel returns its original receipt. |
| Bounds | Accept positive integral ticks and lots. Reject off-grid wire values and out-of-range amounts. Use checked wide intermediates for products, sums and threshold comparisons. |

## Book states and independent reference

Use OPEN, PARTIALLY_FILLED, FILLED and CANCELLED for accepted orders. A rejected placement produces no book entry. For every accepted order, original quantity equals executed plus cancelled plus open quantity. Each fill has two distinct order IDs and one agreed price and quantity.

Implement the test oracle with sorted price levels and FIFO lists, independent of production matching and aggregation code. Compare each execution, counterparties, remaining sizes and queue order after each command. Run fixed examples, generated workloads and snapshot restores with recorded seeds.

SECTION  04

# Client commands and receipts

A client that receives a timeout can safely submit the same intent again. A receipt identifies the durable outcome even after the order has reached a terminal state.

| Operation | Request | Contract |
| --- | --- | --- |
| PlaceLimit | command_id, session_id, symbol, side, price_ticks, quantity_lots | Return a durable receipt including order ID, outcome, command sequence, executed and remaining lots, and ordered execution IDs. |
| CancelOrder | New command_id, session_id and original order_id | Return cancelled lots or a stable rejection reason. Preserve the cancelled order’s previous fills. |
| GetCommand | Authenticated client and command_id | Read committed storage. Return the original receipt. If absent at read time, the client may retry the identical command. |
| GetOrder | Authenticated client and order_id | Return the latest committed status and quantities. This view can advance after the original placement receipt was issued. |

## Idempotency and error handling

Generate and persist a command ID at the client before the first send. Its scope is the authenticated client, across all retained sessions. Persist a unique key on (client_id, command_id), the canonical request digest and the full business receipt. Canonicalize validated domain fields, including operation and session. Exclude retry count, timestamps and tracing headers.

Same key and same payload returns the stored receipt, including the original executions. A changed payload returns gRPC ALREADY_EXISTS with IDEMPOTENCY_CONFLICT. Concurrent identical retries must converge. Retain the binding for the full history of the release dataset, including completed, cancelled and business-rejected commands.

Validate signed local JWTs and separate trader, read-only viewer and local operator roles. Use a per-client token bucket and a bounded queue. Invalid input returns INVALID_ARGUMENT, invalid identity UNAUTHENTICATED, unauthorized access PERMISSION_DENIED and capacity refusal RESOURCE_EXHAUSTED. A committed business rejection returns OK with a reason. UNAVAILABLE or DEADLINE_EXCEEDED leaves the outcome uncertain. Retry with the same ID.

Publish versioned Protobuf contracts, examples and a status lookup in the repository. The browser adapter must preserve the exact same command ID on its retry button.

SECTION  05

# Durable writes and leadership

ACK means that a PostgreSQL transaction committed on the shared durable journal. Both engine processes read that journal. Within the single-engine-process failure model, the recovery point objective is zero lost acknowledged commands.

## Commit protocol

1. Establish ownership. Store the active owner, monotonically increasing epoch, lease expiry and last committed sequence in one row per book. Acquire or renew ownership in PostgreSQL with row locking and database time. The owner with an expired lease must reacquire a fresh epoch. Enforce bounded transaction, lock and idle-in-transaction timeouts.

2. Prepare the result. Using only committed state, stage a bounded ordered batch. Allocate contiguous sequences from the locked book position, resolve duplicates, compute state changes and assign stable identifiers. An execution ID is derived from book/session, command sequence and fill ordinal. A replay preserves the ID across leader epochs.

3. Commit as one unit. Under the book-row lock, recheck owner, epoch, lease and expected previous sequence. Write commands, receipts, order events and matching outbox rows atomically, then advance the book position. Keep PostgreSQL fsync and synchronous commit enabled. Publish the tentative state and return a receipt only after successful commit. On uncertain commit, recover by key before applying a fresh command.

4. Promote safely. The warm process tails committed records and keeps its readiness watermark. After acquisition, catch up through the locked commit boundary before serving new writes. Reject a stale epoch at storage. The old process rejoins as a reader. Configure the gateway to retry discovery on leader change with a bounded backoff and the original command ID.

## Snapshots and replay

Write versioned immutable snapshots with their last sequence, checksum and canonical book hash. Preserve FIFO queues, remaining quantities and order states. Receipts remain available in durable storage. Verify the newest snapshot, fall back to an earlier valid one if required, and apply the committed suffix in order. Replay suppresses external side effects.

A gap, incompatible snapshot or invalid checksum in the only recoverable history prevents readiness and identifies the first failing sequence. Keep the full journal for all release fixtures. Verify full replay and snapshot-plus-suffix produce the same fills and final book hash.

RTO is measured from the witnessed process stop to the first durable response on the new writer in a sequence of three successful probes. Database recovery, host loss and rebuilding ClickHouse have separate timings.

SECTION  06

# Event delivery to ClickHouse

The journal is authoritative for executions. The outbox publishes each committed event at least once. Stable business identifiers carry the execution identity across publication, transport retries and analytical rebuilds.

| Record or stream | Identity and required fields |
| --- | --- |
| Committed journal | book_id, session_id, command_seq, event_index, event_id, schema_version, committed_at and immutable payload. A batch can contain several commands and fills. |
| Order events | Place and cancel outcomes plus OrderAccepted, TradeExecuted, OrderCancelled and OrderRejected as applicable. A trade carries execution_id, maker/taker order IDs, buyer/seller IDs, price ticks and quantity lots. |
| executions.raw.v1 | Avro envelope, book key, original event_id and execution_id. Delivery metadata such as topic, partition, offset and attempt belong outside the business payload digest. |
| executions.canonical.v1 | One logical execution per execution_id. Include the source event identity and canonical payload. Partial fills on the same order have distinct execution IDs. |
| turnover.v1 / alerts.v1 | Aggregate key is session and buyer. Include limit version, turnover in cents, triggering execution ID and sequence. Alert identity also includes the threshold. |

## Publication and deduplication

A single active relay per book reads outbox records in committed order. It retries on broker errors and records its cursor after broker acknowledgement. A crash between acknowledgement and cursor storage can repeat publication. Preserve event IDs on every attempt. During a Kafka outage retain the backlog, expose its age and enforce a documented disk high-water mark.

Use Kafka Streams with exactly_once_v2 for its state and Kafka outputs. Retain the first business digest per execution ID for the full replay horizon. An identical duplicate is counted and suppressed. A conflicting payload is quarantined, raises an integrity alert and blocks certification. Configure schema compatibility and test an additive optional field against the prior release.

Use the official ClickHouse Kafka Connect Sink with explicitly tested exactly-once settings, table engine and deduplication window. Pin the connector version and store a working configuration. Test restart after database insertion and before the offset advances. A second Kafka record at a new offset is handled by the business deduplication above.

SECTION  07

# Post trade limits and reconciliation

The monitor measures gross executed buy-side notional in USD for one buyer and one synthetic session. Its thresholds describe a post-trade notification policy and do not block order execution.

## Turnover and warnings

Seed a positive limit in USD cents for each buyer before opening the session. Freeze the limit version for that session and carry it on every calculation. An absent or invalid limit marks the projection incomplete, emits a data-quality event and blocks the run verdict. Restore the reference data and replay from the recorded position.

For each canonical fill add price_ticks × quantity_lots to that buyer’s turnover in cents. Sells and cancellations leave that total unchanged. Crossing threshold T occurs when 100 × previous < T × limit and 100 × new ≥ T × limit. Emit each of 80 and 100 once per buyer and session, in that order if one fill crosses both. A new session has a new key and starts at zero.

Store canonical fills and alerts in ClickHouse. Derive the published turnover from unique executions, or take the latest cumulative value by sequence. A sum of cumulative snapshots is invalid. Preserve raw delivery counts separately. Publish the last processed source position and lag beside the operator numbers.

## Independent verification at a common cut

The driver writes an immutable manifest of intended commands, expected order, selected fault boundaries and fixture expectations. A separate client observer records sends, replies and ambiguous timeouts. Stop input at a named sequence and record a terminal marker through each required stream. Wait for Kafka and the ClickHouse projection to reach the cut, with a finite timeout.

The verifier independently computes fills from the fixture or reference matcher, recomputes turnover with integer arithmetic, and reads the journal, client results, canonical stream and ClickHouse output. Compare each fill ID and both counterparties, price, quantity, remaining queue order, alert IDs and totals by session/buyer. Reconcile every client intent to an accepted, rejected or explicitly unresolved outcome.

A release report lists which records disagree, the source positions compared and the first mismatching identifier. A missing terminal marker or incomplete input is visible as an incomplete run. An observed monetary or identity mismatch is a failed run.

SECTION  08

# Failure acceptance tests

Arm test-only barriers at named commit and delivery boundaries. The harness observes that the condition was reached before stopping a designated local process. Run these checks using the same services and durable settings as the release.

| ID | Fault or input | Pass condition |
| --- | --- | --- |
| F01 | Same-price FIFO, partial fill and cancel. Replay with and without a snapshot. | Per-fill IDs and prices, queue order, totals and book hash equal the reference. |
| F02 | Stop engine before the command transaction commits, then retry. | The command eventually has one receipt. Its executions appear once logically. |
| F03 | Stop after commit and before reply. Restart the client and retry the filled buy. | Original receipt and fill IDs return. No new order, fill or outbox effect. |
| F04 | Send identical commands concurrently. Reuse a key with changed quantity. | All identical calls converge. The changed request conflicts and changes no state. |
| F05 | Pause the old writer, promote standby, resume old writer with its stale epoch. | Old writer cannot commit. Subsequent accepted sequences and owner epochs are auditable. |
| F06 | Stop the relay before publishing, then after broker ACK but before cursor commit. | Backlog drains to the end marker. Legitimate executions and canonical turnover match. |
| F07 | Stop the sink after insertion before offset commit. Separately republish F2 at a new offset. | Both recoveries preserve the same two business fills, one warning and USD 66,000. |
| F08 | Send same execution ID with changed economic terms. Remove a limit or break a schema. | Quarantine or explicit data-quality error. Projection and verification show incomplete or failed state. |
| F09 | Stop PostgreSQL, pause Kafka and fill the ingress queue in separate trials. | No new durable ACK during journal outage. Kafka backlog and explicit load rejections are visible. |
| F10 | Damage the latest snapshot, then test an unrecoverable journal gap on a disposable copy. | Valid predecessor and suffix restore correctly. A gap blocks readiness. |
| F11 | Feed the verifier a missing fill, repeated monetary contribution and swapped sellers. | Each corrupted case exits nonzero and identifies the affected field or execution. |

F01–F04 apply as soon as the corresponding capability exists. F05 is mandatory at v0.2. F06–F11 become release gates when their dependencies ship. The release matrix defines the exact per-tag subset.

SECTION  09

# Load targets and measurement

Certify performance on a named CPU-only Linux reference machine. Publish actuals beside targets and identify the exact start and end of each measurement.

| Measure | v1 release target | Measurement boundary |
| --- | --- | --- |
| Steady input | ≥ 5,000 accepted new placements/s in each measured run | Unique accepted PlaceLimit commands divided by elapsed time. Track cancellations, retries and rejections separately. |
| Internal matching | p99 < 5 ms | From the engine starting ordered processing to the complete tentative match result. Record queue wait separately. |
| Durable client reply | p99 < 10 ms | From initial client send until the committed placement receipt reaches the client, in steady state. |
| Gateway to Kafka | p99 < 15 ms | Gateway ingress to broker acknowledgement of an executed order’s outbox event. Trace matched orders only. Report the sample count. |
| Engine failover | RPO = 0, each required RTO < 3 s | Use the process-stop and new-writer boundary in section 5. Compare accepted command IDs before and after each stop. |
| Report freshness | Record p50, p95, p99 and backlog drain time | From durable fill to a ClickHouse result visible to the observer. Publish an actual value for the release. |

## Benchmark protocol

Drive arrivals on a schedule independent of response latency. Offer at least 5,200 new placements/s in the steady run and document the buy/sell mix, crossing fraction, book depth and cancels. Keep fixture flows balanced. Warm up for two minutes, measure ten minutes and repeat three times. Run separate 2,000/s normal and 10,000/s burst profiles. Give the burst duration and drain time.

Record commit SHA, image digests, seed, CPU model, allocated cores and RAM, disk, OS, container limits, durability settings and load generator placement. Use a monotonic clock for same-process intervals. For cross-process spans use synchronized host timestamps with a recorded skew bound. Publish histograms, sample counts, timeouts and offered/accepted rates.

Use at least three witnessed engine stops for the release failover target. The steady workload requires zero missing commands and zero capacity rejections. A healthy performance run also passes reconciliation. Reserve reference runs for the declared machine and keep PR performance checks small.

SECTION  10

# Operations and observability

A reviewer can run the core fixture on a laptop. A performance reviewer can reproduce the recorded load profile on the reference host. Both use the same versioned schemas and commit settings.

| Command | Required behavior |
| --- | --- |
| make up-core / up-v1 | Start the minimal or complete v1 Compose profile, apply migrations, seed synthetic principals and limits, then wait for readiness. Repeated startup preserves the active dataset. |
| make demo / verify | Run the scripted trade in a fresh namespace. Verify the current run or an explicit RUN_ID. Print the evidence path and exit verdict. v0.1 supports the one-fill fixture without Kafka. |
| make chaos-test / bench | Run the failure matrix or the documented load protocol. Write an immutable run directory. Fault controls require an explicit local test profile. |
| make up-v2 / offline-verify | Use staged images, model weights, embeddings and runbooks. Complete a local incident while outbound access is blocked and record the observed egress result. |
| make down | Stop services and preserve evidence and persistent volumes. A separate explicit reset command operates on an identified demo namespace. |

## Signals and readiness

Instrument ingress, commit, relay publish, stream processing and sink visibility with OpenTelemetry. Carry trace and execution identifiers in structured logs. Restrict metric labels to bounded values such as book, stage, outcome and role. Grafana shows offered/accepted/rejected requests, latency distributions, active epoch, replica lag, outbox age, Kafka lag, sink watermark and actual discrepancies.

Distinguish liveness, leader write readiness, follower catch-up and report freshness. A missing scrape or stalled projection displays unknown or stale with its last timestamp. Count ambiguous requests separately until resolved. Alert on sustained declines in accepted traffic, growing backlog, leader unavailability and verification discrepancies. Provide links to a relevant runbook and trace.

Pin software versions and image digests in a release manifest. The Windows 11 quickstart uses Docker Desktop with WSL2 and the same Linux Compose configuration. Publish measured resource use for core, analytics and AI profiles. Expose demo UI and fault controls on loopback by default. Use synthetic identities and locally issued test credentials.

SECTION  11

# Operator console and video

Give the operator one selected order and a timeline that stays readable while leadership and report freshness change. The first public demo must show the money and the evidence on the same screen.

## Console behavior

Pin buyer, session, command ID, order ID, active node and epoch at the top. Show the two individual fills with seller, quantity, price and stable execution ID. Align book depth, resting quantities, buyer turnover, limit, utilization and threshold alerts. Show raw deliveries and unique fills separately. Link the verdict to the saved verification report.

Provide controls to start a fixture, change load, drop a reply, stop the local primary and repeat a fill. From v1.1 add a labelled anomaly episode. A public hosted preview uses a read-only replay. Show witnessed times, replica catch-up and analytics watermark. The v0.1 UI can start with a live journal view and fixed fixture controls.

## English voiceover for the v1 release

| Time | Capture | Narration |
| --- | --- | --- |
| 0–6 s | Release cover and EUR/USD book. | “What happens if a trade completes, but the buyer never receives a reply?” |
| 6–18 s | Select B. Highlight both sell orders and the buy. | “Two sellers offer euros at the same price. Our buyer takes sixty thousand. The engine records two separate fills.” |
| 18–34 s | Watch commit, lost reply and leader change. Repeat the same command. | “The primary stops before the client sees its receipt. The client retries. The new leader returns the original order and both execution IDs.” |
| 34–48 s | Repeat F2. Highlight raw deliveries and unique fills. | “Now one execution arrives in analytics a second time. Both genuine fills still count. The repeated delivery is visible in the trace.” |
| 48–55 s | Display matched totals and one 80% warning. | “The independent check confirms sixty-six thousand dollars, eighty-two point five percent of the limit, and one warning.” |
| 55–60 s | End card with repository and reproduction command. | “Replay the same test from the GitHub release.” |

Publish a 1080p recording with English narration and captions, plus a streaming video link usable on mobile. Use one 1280 × 640 social preview taken from a real run. Put measured performance claims on the image only when the matching release report supports them.

SECTION  12

# ML anomaly detection

Ship the ML Sentinel as a separate extension to v1.0. It reads canonical executions and reports unusual utilization velocity. Core execution and post-trade threshold notifications continue when the model is offline.

## Signals and baseline

Use a simple rolling-rate rule as the baseline and one online Half-Space Trees candidate. Treat inconsistent schemas, missing fields and null-rate shifts as deterministic data-quality checks. Score potential split-order behaviour from distinct client orders over a time window. Group sibling fills by their parent order so that a legitimate sweep does not look like several client instructions.

Version features, units, window boundaries, model state, warm-up and thresholds. Include turnover increments per unit time, number of distinct orders and percentage change in utilization. Score an observation before learning from it. Use event timestamps and a declared late-event policy. Preserve the execution IDs supporting each alert.

## Held-out evaluation

| Case | Evidence required |
| --- | --- |
| Positive episodes | Label the onset and allowed detection window for sudden utilization acceleration and repeated small distinct orders. Declare the episode count and severity mix. |
| Normal episodes | Include a legitimate volume burst, two partial fills, a reconnect with replay and periodic busy intervals. Count false alerts against normal session-hours. |
| Comparable runs | Use separate scenario seeds for training, calibration and holdout. Freeze thresholds before the holdout. Evaluate candidate and baseline on identical streams and windows. |
| Release gate ML01 | On at least 40 positive and 40 normal held-out episodes, reach event-level recall ≥ 80% and improve on baseline by ≥ 5 percentage points at ≤ 1 false alert per 10 normal session-hours. Collect at least 40 normal session-hours. |
| Latency gate ML02 | Target p99 local feature-ready scoring ≤ 2 ms on the declared CPU. Report event-to-alert p50/p95/p99, cold start, warm-up length, RAM and the baseline results separately. |

Score at most one true detection per labelled episode and report missed, late and repeated alerts. Publish the labelled corpus manifest, evaluator and per-episode results. If the candidate misses its gate, retain the rule baseline and record the measured gap. A model alert is a review signal for the operator.

SECTION  13

# Local incident investigation

The v2 assistant reads local telemetry, proposes a cause and cites evidence. Operators decide what to do. The deterministic services retain their own recovery and trading responsibilities.

## Runtime and report

Alertmanager sends a structured incident ID and the witnessed incident time T0. A fixed query catalogue permits read-only PromQL, LogQL and, when available, trace lookups. Index versioned ADRs and runbooks locally. Pre-stage a quantized 7B–8B Ollama model and an embedding model in the offline bundle. Record model digest, licence, CPU, context length, token budget and peak service memory.

The initial report covers the ten minutes up to T0. The final report covers T0 − 10 through T0 + 10 minutes and is issued only after that window closes. Preserve both report revisions, their as-of timestamps and links to the locally indexed ADRs or runbooks. The assistant’s service account has read-only credentials.

Validate JSON fields for incident ID, interval, evidence cutoff, hypothesis, evidence references, missing signals, runbook and model version. Each evidence item must resolve to a timestamped metric, log or trace. Render Markdown from that JSON. When evidence is insufficient, return INSUFFICIENT_EVIDENCE with the missing signals. A deterministic summary is labelled as a fallback if inference is unavailable.

## Acceptance and isolation

| Gate | Conditions for the v2 release |
| --- | --- |
| AI01  Correctness | Use separate held-out incidents covering an engine failure, a stalled analytics consumer and an ambiguous alarm. Test at least three variants per class. Expected cause or abstention and all cited evidence must match the available signals. |
| AI02  Timing | Initial complete report p95 ≤ 25 s from webhook receipt on a warm CPU-only model. Measure ≥ 20 warm cases. Record cold start, first-token and alert delivery times. Issue final report within 60 s of the complete evidence window becoming available. |
| AI03  Offline run | Enforce outbound denial across every service in the runtime profile. With cached images and weights run a positive local health check, a denied outbound probe and a complete incident. Require no successful external connections and peak model service RSS ≤ 12 GB. |

Keep scenario names and injected fault labels out of the assistant’s inputs. Local-only runtime is a project privacy decision. The bundle preparation step may fetch public dependencies separately. Control access to logs, redact secrets and record the model’s read-only queries.

SECTION  14

# Delivery plan and release gates

Build and tag a usable slice whenever its checks pass. Each issue names the implementation owner, affected contract, test IDs and expected evidence. The version number describes the supported behavior of that release.

| Milestone | Work in dependency order | Required gate before tagging |
| --- | --- | --- |
| v0.1  Core | Write the one- and two-fill fixtures, unit conversions and oracle. Implement pure matching, journal transactions, snapshot, replay and a minimal order view. | F01, F02, F04, F10 and F11 on core fields. Run the single-fill regression and match the two-fill fixture in memory and from storage. |
| v0.2  Recovery | Add client/gateway receipts, status lookup, a warm standby, fenced leadership, a lost-reply barrier and visible retry timeline. | Carry v0.1 checks. Add F03, F05 and the database/queue parts of F09. Preserve all acknowledged commands and pass the failover RTO trials. |
| v1.0  Post trade | Deliver ordered relay, Avro contracts, durable deduplication, ClickHouse sink, buyer-limit monitor, evidence export and final UI. | Run F01–F11 end to end. Pass all numerical v1 performance gates, both USD fixtures, offline runtime smoke and public quickstart. |
| v1.1  Sentinel | Add baselines, synthetic labels, online model and independent evaluation. | Pass ML01 and ML02. Repeat v1 regression with the model enabled and disabled. |
| v2.0  Assistant | Add offline provisioning, read-only incident tools, evidence validation and a held-out incident corpus. | Pass AI01–AI03 and the v1 regression. All earlier released components pass their existing gates. |

## Evidence and verdicts

Write one immutable directory per run containing manifest.json, recorded intents and acknowledgements, a fault timeline, journal and stream positions, expected and observed results, differences, timings and verdict.json. Include the reproducible seed, Git SHA, configuration and reference host. Publish a compact example in the repository and full release artifacts with checksums.

PASS requires all mandatory checks, nonzero expected traffic and a complete reconciliation. FAIL identifies a violated invariant or missed measured target. BLOCKED identifies a missing dependency, unavailable target host or incomplete evidence. The verification command returns 0 for PASS, 1 for FAIL and 2 for BLOCKED. Gate evaluation runs by default.

SECTION  15

# Fixtures and issue sequencing

Commit the golden inputs and expected outputs before implementing the production path. Give every work item a failing test first and an independently inspectable result at completion.

## Example expected output for the two fill fixture

The clean namespace contains the two sell placements at sequences 1 and 2, then the buy at sequence 3. The book/session prefix fx1 below is stable across recovery. Generate live timestamps and offsets separately from the expected economic output.

{
  "command_id": "buy-0001", "order_id": "fx1/3",
  "fills": [
    {"execution_id": "fx1/3/1", "seller": "S1", "lots": 300},
    {"execution_id": "fx1/3/2", "seller": "S2", "lots": 300}
  ],
  "s2_open_lots": 400, "buyer_turnover_usd_cents": 6600000,
  "buyer_limit_usd_cents": 8000000, "utilization_bps": 8250,
  "alerts_80": 1, "alerts_100": 0
}

## Dependency order for GitHub issues

| Issue | Depends on | Deliverable accepted in review |
| --- | --- | --- |
| 01  Domain | None | Schema, units, FIFO, boundary fixtures and simple independent matcher. |
| 02  Core | 01 | Working matcher, journal, snapshots, CLI receipts and F01/F02/F04/F10 at the core boundary. |
| 03  Verification | 01–02 | Independent oracle, negative controls with nonzero exits, minimal UI and v0.1 tag. |
| 04  Failover | 02–03 | Client and gateway retries, warm replica, fenced writes, lost-reply fixture and v0.2 evidence. |
| 05  Publication | 02, 04 | Ordered outbox, versioned topics, business deduplication and F06. |
| 06  Analytics | 03, 05 | Pinned sink, ClickHouse views, limit crossing, end markers and F07–F09. |
| 07  Release | 04–06 | Console, load evidence, public quickstart, video and v1.0 acceptance. |
| 08–09  Extensions | 07 | ML evaluation in issue 08 and read-only assistant evaluation in issue 09. Release by their own gates. |

SECTION  16

# Repository and handover

The README must let a new reviewer understand the failure, run the proof and inspect the results. Keep the specifications, contracts, fixture data and release evidence under version control.

| Location | Required contents |
| --- | --- |
| services/ and contracts/ | Gateway, engine, relay, risk processor, console and optional extensions. Keep Protobuf and Avro schemas with version and compatibility fixtures. Document system boundaries and event keys. |
| tests/ and fixtures/ | Reference matcher, failover and sink integration suites, fixed expected results, negative controls, held-out ML/incident cases and a script that validates evidence format. |
| deploy/ and scripts/ | Compose profiles for core, analytics and optional AI. Include seeders, migration steps, Grafana dashboards, alert rules, load driver, local fault controller, relay inspection and diagnostics. |
| docs/ and releases | ADRs, runbooks, versioned Wiki sources, benchmark protocol and indexed evidence from a tagged commit. Include a release manifest, checksums and owner-selected project licence. |

## Documentation and CI

Ship seven Wiki guides from docs/wiki covering the overview and streaming demo, domain and units, architecture and contracts, architecture decisions, analyst and AI extensions, SRE and failure drills, and deployment and releases. The repository files are the editable source. Link released versions from the Wiki and verify internal links in CI.

Record six ADRs covering scope and numeric units, ACK and fenced leadership, journal and snapshots, Kafka and ClickHouse deduplication, post-trade limits and ML evaluation, and offline incident investigation. Each ADR records the chosen option, an alternative and the verification that would justify a future change.

On each pull request run formatting, static analysis, unit and property tests, Protobuf/Avro compatibility, fast integration and a deliberately failing verification fixture. Run a scheduled multi-failure suite. Release jobs attach E2E evidence and reference-host timings. Document data migrations, schema rollback compatibility and how to resume a failed rebuild into fresh tables.

Include a runbook for a lost client reply, stale writer, stopped relay, lagging sink, missing limit, corrupt snapshot and unavailable local model. Each runbook gives the signal, a read-only diagnostic, the supported recovery action, and the check that proves recovery.

SECTION  17

# Implementation references

These public implementations inform specific engineering decisions. Record the upstream tag or commit reviewed when adopting a pattern, and pin the release and configuration for any shipped dependency.

Use the short determinism suite and longer multi-node scenario as models for separate verification runs.  Open Exchange matching engine and test targets

The v0.5 OMS documents active-order key scope. This project extends the binding through terminal orders for the full retained history.  Open Exchange legacy OMS command contract

Study its simple and optimized books, workload composition and explicit measurement boundaries.  exchange-core benchmark and book implementations

Adapt its comparison between the last witnessed acknowledgement, recovered sequence and replayed state.  CtrlAltDevelop process recovery test

Persist client-generated intent IDs before submitting a request.  TigerBeetle reliable submission

Capture a seed, version and fault schedule that allow the failure to be replayed.  TigerBeetle deterministic simulator

Reuse the official connector. Verify block boundaries, offset state and deduplication-window settings.  ClickHouse Kafka Connect Sink design

Use Kafka transactions within the streaming application and certify the external sink separately.  Apache Kafka delivery semantics

Use transactional row ownership and durable journal commits for the single-host failure model.  PostgreSQL locking

Adapt labelled streaming episodes, false-positive cost and time-sensitive evaluation to synthetic trading sessions.  Numenta Anomaly Benchmark

Build held-out investigations with observable telemetry and a separately held expected diagnosis.  HolmesGPT incident test

## Regulatory context

DORA addresses ICT third-party risk. GDPR governs personal-data processing and conditions for transfers. Describe the verified offline runtime and synthetic inputs as properties of the demonstrator. Any claim of regulatory compliance requires a separate assessment.

DORA, Articles 28–30   ·   GDPR, Articles 28 and 44
