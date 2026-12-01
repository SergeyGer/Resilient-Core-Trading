# v0.2.0 — Recovery

Two engine processes share one fenced journal on a single host. A client that loses its reply
retries the identical command ID after promotion and receives the original order ID and both
execution IDs; the process that lost the fence cannot commit, and a journal outage produces no
durable acknowledgement.

## What is in this release

- Versioned Protobuf contract (`contracts/protobuf/src/main/proto/trading_gateway.proto`) with
  PlaceLimit, CancelOrder, GetCommand, GetOrder and GetBookStatus.
- Client gateway: signed local HS256 JWTs with trader, viewer and operator roles; per-client token
  bucket and a bounded ingress queue that refuse excess load with RESOURCE_EXHAUSTED; discovery
  of the current writer from the durable fence row; bounded retry with the original command ID on
  leader change; protobuf status codes for invalid input, unauthenticated, permission denied,
  not found, idempotency conflict and unavailable.
- Engine daemons: long-running processes that renew or acquire the write lease, catch up their
  in-memory replica through the committed boundary before serving writes, and keep a readiness
  watermark. A process that loses the lease becomes a reader; writes to a stale epoch are
  rejected at storage.
- Java client with persisted command IDs: the ID is generated once, written to the state file
  before the first send and reused on every retry after an ambiguous outcome. The client reports
  attempt timestamps for recovery-time evidence.
- Test-only lost-reply barrier: the active engine halts after the durable commit and before the
  gateway reply, so the recovery path is exercised end to end.
- Local token issuer for synthetic principals (`scripts/make_token.py`).

## Acceptance evidence

| Gate | Result |
| --- | --- |
| Lost reply: retry returns the original order ID `fx1/3` and executions `fx1/3/1`, `fx1/3/2` | PASS |
| Lost reply: retry is a duplicate with no new order, fill or outbox row | PASS |
| Journal after recovery: three commands, golden canonical book hash, independent verifier PASS, replay ready | PASS |
| F03 stop after commit, restart the client, retry: original receipt and fill IDs, no new effects | PASS |
| F05 pause the writer, promote the standby, resume the stale writer: it cannot commit; epochs auditable; it rejoins as a reader | PASS |
| F09 database part: no durable ACK during a journal outage; explicit UNAVAILABLE; exactly one commit after recovery | PASS |
| Failover RTO: three witnessed engine stops below the 3 s target on the local acceptance host | PASS |
| v0.1 regression: F01, F02, F04, F10, F11 and both USD fixtures | PASS |

The exact observed recovery times are recorded in the machine-readable manifest. They are local
acceptance-host measurements; the declared reference host measurement remains a v1.0 gate.

## Reproduction

```bash
make up-core
make demo-recovery
make chaos-recovery
make demo
make chaos-test
```

`make demo-recovery` starts two engine daemons and the gateway, runs the lost-reply acceptance
trade, exports and verifies the journal and performs the RTO trials. `make chaos-recovery` runs
F03, F05 and the database part of F09.

## Known limitations in this slice

- One host only. Complete host loss, multi-site availability and cross-currency netting remain
  out of scope per the specification's failure-domain section.
- Kafka, ClickHouse, the post-trade limit monitor and the full console arrive with v1.0.
- The declarative reference-host performance measurements and the 5,000 placements/s steady run
  are v1.0 gates.
- The browser adapter that must preserve the exact command ID belongs to the v1.0 console; the
  Java sample client already demonstrates the persisted-ID contract.
- Licence remains provisional (Apache-2.0) until the owner confirms it in a release manifest.
