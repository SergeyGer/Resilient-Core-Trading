# v1.4.2 film script and shot log

Master: `artifacts/resilient-core-trading-v1.4.2-demo.mp4` (1920x1080, 60 fps, 120 s).
Captions: `evidence/examples/v1.4.2/film/v1.4.2-film.srt` / `.vtt`.

| Time | Scene | Product | Spoken |
| --- | --- | --- | --- |
| 00:00-00:05 | opening | Resilient Core Trading | A trade commits. The reply disappears. Is it safe to retry? |
| 00:05-00:17 | application | Operator console | This is Resilient Core Trading. We're following buyer B in the operator console. That command ID identifies one purchase, even if the buyer has to send it twice. |
| 00:17-00:32 | matching | Operator console | Two sellers are waiting at the same price. The buyer takes sixty thousand euros. Here are the two fills, thirty thousand from each seller. The second seller still has forty thousand on the book. |
| 00:32-00:45 | recovery | Operator console | The writer committed both fills before the connection dropped. The standby takes over. Watch the buyer retry the same command. The receipt returns the original order and both execution IDs. |
| 00:45-01:05 | kafka | Kafka UI | This is Kafka UI, the record browser for Apache Kafka. Here is the raw executions topic. Look at the second fill in these two rows. Their offsets differ, but the execution ID is identical. The relay delivered that fill twice. How many fills will the buyer pay for? |
| 01:05-01:25 | clickhouse | ClickHouse Play | This is the ClickHouse Play SQL interface. I'm running the reconciliation query for this incident. Three deliveries resolve to two unique fills. Together they total sixty-six thousand dollars. Against the buyer's eighty-thousand-dollar limit, that is eighty-two point five percent. The repeated delivery added nothing to turnover. |
| 01:25-01:45 | grafana | Grafana | This is Grafana. The dashboard is open to the time of this incident. Here the original writer stops after the commit. The standby takes over at epoch two. Follow the retry marker to the new writer. The buyer's command still points to the two fills we saw in ClickHouse. |
| 01:45-01:55 | result | Operator console | Back in the operator console, both verifiers agree. Two fills, one threshold warning, and no limit breach. The buyer can safely retry this purchase. |
| 01:55-02:00 | close | Resilient Core Trading | Open the GitHub repository and run the same demonstration yourself. |

The opening and closing cards are five seconds each. Kafka UI, ClickHouse Play and Grafana
each hold the screen for 20 seconds. Highlights and evidence are defined in
`deploy/demo/v142-film-timeline.json`; measurements are in `media-acceptance.json`.
