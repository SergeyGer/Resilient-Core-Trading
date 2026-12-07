# v1.4.2 - presentation and evidence corrective patch

This release corrects the film, replay evidence, mandatory sink-witness gate, evidence index, streaming
route and diagram data paths identified by the v1.4.1 acceptance review. The durable receipt and
sink-recovery behaviour are accepted; no new capacity claim is made. The v1.4.0 and v1.4.1 releases
remain untouched as historical records.

## Corrective result

| Gate | Outcome |
| --- | --- |
| E1 | PASS - F07 same-offset witness is mandatory, SHA-bound and validated from the dedicated artifact; a future failure, timeout, skip or wrong SHA blocks publication |
| E2 | PASS - one detached evidence index lists the candidate, both workflow runs, every gate and every published asset with size and SHA-256; a clean-directory verifier rejects corruption and substitution |
| A1/A3 | PASS - both current-run core and analytical verifiers are bound to the run and command; the replay page exposes release/SHA/run and disables sign-off when evidence is unavailable; public mode returns HTTP 403 for mutations |
| A2 | PASS - the same fixture and command key were recorded twice in isolated sessions; Kafka, ClickHouse and Grafana evidence is run-scoped and A/B captures show mutual exclusion |
| M1/M2 | PASS - one edit timeline drives picture, audio and captions; speech lands on every cut; the exported master passes measured acceptance and a deliberately delayed copy fails |
| V1-V6 | PASS - five-second cards, full application viewport, both fills and S2 remainder, Kafka duplicates, ClickHouse reconciliation, Grafana run-scoped transition and result warning are all shown; secondary review PASS |
| D1/D2 | PASS - signed-out inline playback with English captions, direct replay/evidence routes, tag-pinned diagrams and corrected relay/Streams/sink paths |
| Release | PASS - the exact tag SHA is recorded by the attached publication guard with both required workflows and witness validation |

## Two-minute film

`resilient-core-trading-v1.4.2-demo.mp4`: H.264/AAC, 1920x1080, 60 fps, 120.000 s, English narration
and phrase-timed SRT/WebVTT captions. Three real interfaces are each on screen for 20 seconds: Kafka UI,
ClickHouse Play SQL UI and Grafana. Speech-only track, captions, script, timeline report, waveform,
desktop frames and phone proxies are attached. The historical v1.4.1 film is unchanged.

## Operator replay

The selected-buyer run records both current-run verifiers for the same run. The read-only page shows the
release, candidate SHA, run ID and UTC window; missing current evidence displays Unavailable and disables
sign-off. Public replay mutations are disabled server-side.

## Evidence and verification

The attached authoritative index lists all published assets; SHA256SUMS can be verified from an empty
download directory without the build tree. The publication guard records the exact tag SHA and both
required workflow URLs. The clean-directory verifier rejects a one-byte corruption or a substituted
prior guard. Every acceptance item is recorded as PASS/FAIL/BLOCKED with its evidence link in this
archive.

## Capacity

The declared-host certificate from ADR 0010 is unchanged. The designated performance host objective of
5,000 accepted placements/s and durable p99 below 10 ms remains open and is tracked separately in issue
#39. This patch makes no new capacity claim.

## Reproduction

```bash
make build
make demo-v1
make wp02-faults
python3 scripts/v141_receipt_matrix.py
python3 scripts/v141_sink_crash.py
python3 scripts/v142_recording.py
python3 scripts/v142_isolation.py
python3 scripts/build_v142_film.py
python3 scripts/verify_v142_media.py --negative-control
```
