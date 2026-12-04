# v1.3.3 - WP03 bounded durable group-commit fault evidence

This release publishes the WP03 fault evidence for the bounded durable group commit. Earlier tags
are unchanged; the engine behaviour and numeric targets are untouched.

| Case | Fault | Witnessed result |
| --- | --- | --- |
| A | stop before commit | leader halts at the before-commit barrier; zero commands/events/outbox were persisted; after promotion the retry commits exactly one effect |
| B | slow flush / locked fence | while the writer is blocked no command becomes visible; after release all 24 commands commit disjointly with matching events/outbox and replay is OK |
| C | queue-full backpressure | a two-slot queue flooded while the writer is blocked counts explicit `queue_full_rejections` (no silent loss); every retry converges to 40/40 durable commands |
| D | promotion with an in-flight batch | the leader is killed while its batch waits on the locked fence; the promoted standby serves the retry with the original business receipt and exactly one effect remains |

Additional boundary: the after-commit-before-reply stop is exercised by the combined F03/F07 campaign
published in v1.3.2 (lost reply, failover duplicate receipt, exact sink boundary).

The run manifest records every check with its observed counters. The batch and queue diagnostics used
by the certification manifests (`batch_size_limit`, `batch_dwell_micros`, `queue_capacity`,
`queue_depth`, `queue_full_rejections`, `batches_committed`, per-stage timings) are the same
instruments these cases exercise.

Evidence archive: `resilient-core-trading-v1.3.3-evidence.zip`. Reproduction: `make wp03-faults`.
