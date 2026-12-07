# v1.4.1 primary film - English script and shot log

Master: `artifacts/resilient-core-trading-v1.4.1-demo.mp4` (1920x1080, 60 fps, H.264/AAC, 120 s).
Captions: `v1.4.1-film.srt`, `v1.4.1-film.vtt`. Narration segments:
`deploy/demo/voiceover-v141/segments.json`.

| Shot | Time | Interface | Narration |
| --- | --- | --- | --- |
| Open | 00:00-00:08.5 | Operator console, selected buyer | This is the operator console. Buyer B's purchase committed, but the buyer received no reply. We are following the original command identity. |
| Acceptance trade | 00:08.5-00:29.5 | Operator console fills, settlements and limit panels | Two sellers rest 300 and 700 lots at 1.1000. The buyer sweeps 600 lots. Order fx1/3 produces two 30,000 euro fills; seller two keeps 400 lots. Turnover is 66,000 dollars of an 80,000 limit: 82.5 percent, one 80 percent warning, no breach. |
| Fault and retry | 00:29.5-00:45.5 | Operator console incident replay: original/current leader, epochs, retry outcome | The writer stops after commit, before the reply. The standby takes the next epoch. Retrying the same command returns the original order and both execution IDs as a duplicate, with the original accepted business outcome. One command, one financial effect. |
| Kafka | 00:45.5-01:05.5 | Kafka UI record browser, `executions.raw.v1` | This is the Kafka interface in Kafka UI. The second fill appears at two distinct broker offsets with the same execution ID, because the relay republished it. |
| ClickHouse | 01:05.5-01:25.5 | ClickHouse SQL UI / Play query result | This is the ClickHouse SQL interface. Three raw deliveries resolve to two unique fills. Turnover is still 66,000 dollars, 82.5 percent of the limit. |
| Grafana | 01:25.5-01:45.5 | Grafana operator-incident dashboard | This is the Grafana interface. The old writer stops, the standby takes over at the next epoch, and the retry marker aligns with the recovery. |
| Close | 01:45.5-02:00.0 | Buyer results and repository card | Back at the buyer: 66,000 of 80,000, 82.5 percent, one warning, and both verifiers pass. The tested reproduction is in the repository. |

Each product interface is on screen for at least 20 seconds (60 seconds total across Kafka,
ClickHouse and Grafana). Master frames are the committed `interface-kafka.png`,
`interface-clickhouse.png` and `interface-grafana.png`; the console shots use the recorded live console
capture. The film is generated from recorded evidence, not from a synthetic mock-up.
