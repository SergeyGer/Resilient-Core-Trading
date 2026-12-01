-- Analytical projection for Resilient Core Trading v1.0.
-- The official ClickHouse Kafka Connect Sink writes the canonical topics here; queries read the
-- deduplicated views, never raw insert order.

CREATE DATABASE IF NOT EXISTS rct;

CREATE TABLE IF NOT EXISTS rct.executions_raw
(
    schema_version       Int32,
    book_id              String,
    session_id           String,
    command_seq          Int64,
    event_index          Int32,
    event_id             String,
    execution_id         String,
    order_id             String,
    maker_order_id       String,
    buyer_id             String,
    seller_id            String,
    price_ticks          Int64,
    quantity_lots        Int64,
    notional_usd_cents   Int64,
    fill_ordinal         Int32,
    payload_digest       String,
    committed_at_epoch_ms Int64,
    inserted_at          DateTime64(3) DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(inserted_at)
ORDER BY (session_id, execution_id, inserted_at);

CREATE TABLE IF NOT EXISTS rct.executions_canonical
(
    schema_version     Int32,
    book_id            String,
    session_id         String,
    execution_id       String,
    order_id           String,
    maker_order_id     String,
    buyer_id           String,
    seller_id          String,
    price_ticks        Int64,
    quantity_lots      Int64,
    notional_usd_cents Int64,
    fill_ordinal       Int32,
    command_seq        Int64,
    source_event_id    String,
    source_topic       String,
    source_partition   Int32,
    source_offset      Int64,
    payload_digest     String,
    inserted_at        DateTime64(3) DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(inserted_at)
ORDER BY execution_id;

CREATE TABLE IF NOT EXISTS rct.order_events
(
    schema_version        Int32,
    book_id               String,
    session_id            String,
    command_seq           Int64,
    event_index           Int32,
    event_id              String,
    event_type            String,
    order_id              Nullable(String),
    account_id            Nullable(String),
    side                  Nullable(String),
    price_ticks           Nullable(Int64),
    quantity_lots         Nullable(Int64),
    reason                Nullable(String),
    payload_digest        String,
    committed_at_epoch_ms Int64,
    inserted_at           DateTime64(3) DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(inserted_at)
ORDER BY (session_id, command_seq, event_index);

CREATE TABLE IF NOT EXISTS rct.turnover
(
    schema_version       Int32,
    book_id              String,
    session_id           String,
    buyer_id             String,
    limit_version        Int64,
    limit_usd_cents      Int64,
    turnover_usd_cents   Int64,
    utilization_bps      Int64,
    last_execution_id    String,
    command_sequence     Int64,
    inserted_at          DateTime64(3) DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(inserted_at)
ORDER BY (session_id, buyer_id);

CREATE TABLE IF NOT EXISTS rct.alerts
(
    schema_version       Int32,
    alert_id             String,
    book_id              String,
    session_id           String,
    buyer_id             String,
    threshold_percent    Int64,
    limit_version        Int64,
    limit_usd_cents      Int64,
    turnover_usd_cents   Int64,
    trigger_execution_id String,
    command_sequence     Int64,
    inserted_at          DateTime64(3) DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(inserted_at)
ORDER BY alert_id;

CREATE TABLE IF NOT EXISTS rct.integrity_alerts
(
    schema_version  Int32,
    alert_id        String,
    execution_id    String,
    expected_digest String,
    observed_digest String,
    source_topic    String,
    source_partition Int32,
    source_offset   Int64,
    detail          String,
    inserted_at     DateTime64(3) DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(inserted_at)
ORDER BY alert_id;

CREATE TABLE IF NOT EXISTS rct.data_quality
(
    schema_version       Int32,
    event_id             String,
    book_id              String,
    session_id           String,
    buyer_id             Nullable(String),
    kind                 String,
    detail               String,
    execution_id         Nullable(String),
    observed_at_epoch_ms Int64,
    inserted_at          DateTime64(3) DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(inserted_at)
ORDER BY event_id;

CREATE TABLE IF NOT EXISTS rct.run_markers
(
    schema_version       Int32,
    run_id               String,
    book_id              String,
    session_id           String,
    stage                String,
    marker_kind          String,
    command_sequence     Int64,
    unique_executions    Int64,
    duplicate_deliveries Int64,
    integrity_conflicts  Int64,
    emitted_at_epoch_ms  Int64,
    inserted_at          DateTime64(3) DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(inserted_at)
ORDER BY (run_id, stage);

-- Deduplicated read views.
CREATE VIEW IF NOT EXISTS rct.executions_deduped AS
SELECT * FROM rct.executions_canonical FINAL;

CREATE VIEW IF NOT EXISTS rct.turnover_latest AS
SELECT * FROM rct.turnover FINAL;

CREATE VIEW IF NOT EXISTS rct.alerts_latest AS
SELECT * FROM rct.alerts FINAL;

CREATE VIEW IF NOT EXISTS rct.data_quality_latest AS
SELECT * FROM rct.data_quality FINAL;

CREATE VIEW IF NOT EXISTS rct.integrity_alerts_latest AS
SELECT * FROM rct.integrity_alerts FINAL;

-- The connector's exactly-once state table relies on KeeperMap; the embedded keeper is enabled
-- in keeper.xml so the official connector can keep its offset state inside ClickHouse.
