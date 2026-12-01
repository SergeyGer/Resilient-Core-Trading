package com.resilientcore.relay;

import com.resilientcore.analytics.AnalyticsException;
import com.resilientcore.domain.Json;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.sql.Timestamp;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Durable outbox cursor and reference-data access for the relay. */
final class OutboxStore {
    record OutboxRow(long outboxId, long commandSeq, int eventIndex, String eventId,
                     String eventType, String topic, String payloadJson, long committedAtEpochMs) {
    }

    record LimitRow(String buyerId, long limitUsdCents, long limitVersion) {
    }

    private static final List<String> DDL = List.of(
            """
            create table if not exists relay_cursor (
                book_id       text        not null,
                session_id    text        not null,
                cursor        bigint      not null default 0,
                published     bigint      not null default 0,
                last_topic    text,
                last_partition integer,
                last_offset   bigint,
                updated_at    timestamptz not null default now(),
                primary key (book_id, session_id)
            )
            """,
            """
            create table if not exists relay_position (
                book_id    text not null,
                session_id text not null,
                topic      text not null,
                partition_id integer not null,
                last_offset bigint not null,
                updated_at timestamptz not null default now(),
                primary key (book_id, session_id, topic, partition_id)
            )
            """);

    private final RelayConfig config;

    OutboxStore(RelayConfig config) {
        this.config = config;
    }

    Connection connect() {
        try {
            Connection connection = DriverManager.getConnection(
                    config.jdbcUrl(), config.jdbcUser(), config.jdbcPassword());
            connection.setAutoCommit(true);
            return connection;
        } catch (SQLException exception) {
            throw new AnalyticsException("cannot connect to journal: " + exception.getMessage(), exception);
        }
    }

    void ensureSchema(Connection connection) {
        try (Statement statement = connection.createStatement()) {
            for (String ddl : DDL) {
                statement.execute(ddl);
            }
        } catch (SQLException exception) {
            throw new AnalyticsException("relay schema failed: " + exception.getMessage(), exception);
        }
    }

    /** Acquires the single-active-relay advisory lock; the connection must stay open. */
    boolean tryAcquireRelayLock(Connection connection, String lockName) {
        try (PreparedStatement statement = connection.prepareStatement(
                "select pg_try_advisory_lock(hashtext(?))")) {
            statement.setString(1, lockName);
            try (ResultSet result = statement.executeQuery()) {
                result.next();
                return result.getBoolean(1);
            }
        } catch (SQLException exception) {
            throw new AnalyticsException("cannot acquire the relay lock: " + exception.getMessage(), exception);
        }
    }

    long readCursor(Connection connection) {
        try (PreparedStatement statement = connection.prepareStatement(
                "select cursor from relay_cursor where book_id = ? and session_id = ?")) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            try (ResultSet result = statement.executeQuery()) {
                return result.next() ? result.getLong(1) : 0L;
            }
        } catch (SQLException exception) {
            throw new AnalyticsException("cannot read relay cursor: " + exception.getMessage(), exception);
        }
    }

    List<OutboxRow> readBatch(Connection connection, long cursor, int limit) {
        List<OutboxRow> rows = new ArrayList<>();
        String sql = "select o.id, o.command_seq, o.event_index, o.event_id, e.event_type, "
                + "o.topic, o.payload::text, extract(epoch from o.created_at) * 1000 as committed_ms "
                + "from journal_outbox o join journal_event e "
                + "on e.book_id = o.book_id and e.session_id = o.session_id "
                + "and e.command_seq = o.command_seq and e.event_index = o.event_index "
                + "where o.book_id = ? and o.session_id = ? and o.id > ? order by o.id limit ?";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            statement.setLong(3, cursor);
            statement.setInt(4, limit);
            try (ResultSet result = statement.executeQuery()) {
                while (result.next()) {
                    rows.add(new OutboxRow(result.getLong(1), result.getLong(2), result.getInt(3),
                            result.getString(4), result.getString(5), result.getString(6),
                            result.getString(7), (long) result.getDouble(8)));
                }
            }
        } catch (SQLException exception) {
            throw new AnalyticsException("cannot read the outbox: " + exception.getMessage(), exception);
        }
        return rows;
    }

    /** Persists the cursor only after the broker acknowledged the record. */
    void markPublished(Connection connection, long outboxId, String topic, int partition, long offset) {
        try (PreparedStatement statement = connection.prepareStatement(
                "insert into relay_cursor (book_id, session_id, cursor, published, last_topic, last_partition, "
                        + "last_offset, updated_at) values (?, ?, ?, 1, ?, ?, ?, now()) "
                        + "on conflict (book_id, session_id) do update set cursor = excluded.cursor, "
                        + "published = relay_cursor.published + 1, last_topic = excluded.last_topic, "
                        + "last_partition = excluded.last_partition, last_offset = excluded.last_offset, "
                        + "updated_at = now()")) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            statement.setLong(3, outboxId);
            statement.setString(4, topic);
            statement.setInt(5, partition);
            statement.setLong(6, offset);
            statement.executeUpdate();
        } catch (SQLException exception) {
            throw new AnalyticsException("cannot persist relay cursor: " + exception.getMessage(), exception);
        }
        try (PreparedStatement statement = connection.prepareStatement(
                "insert into relay_position (book_id, session_id, topic, partition_id, last_offset, updated_at) "
                        + "values (?, ?, ?, ?, ?, now()) on conflict (book_id, session_id, topic, partition_id) "
                        + "do update set last_offset = excluded.last_offset, updated_at = now()")) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            statement.setString(3, topic);
            statement.setInt(4, partition);
            statement.setLong(5, offset);
            statement.executeUpdate();
        } catch (SQLException exception) {
            throw new AnalyticsException("cannot persist relay position: " + exception.getMessage(), exception);
        }
    }

    Map<String, Object> backlog(Connection connection, long cursor) {
        Map<String, Object> result = Json.object();
        String sql = "select count(*), coalesce(extract(epoch from now() - min(created_at)) * 1000, 0), "
                + "coalesce(max(id), 0) from journal_outbox where book_id = ? and session_id = ? and id > ?";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            statement.setLong(3, cursor);
            try (ResultSet row = statement.executeQuery()) {
                row.next();
                result.put("backlog_rows", row.getLong(1));
                result.put("oldest_backlog_age_ms", (long) row.getDouble(2));
                result.put("max_outbox_id", row.getLong(3));
            }
        } catch (SQLException exception) {
            throw new AnalyticsException("cannot read backlog: " + exception.getMessage(), exception);
        }
        result.put("cursor", cursor);
        try (PreparedStatement statement = connection.prepareStatement(
                "select published, last_topic, last_partition, last_offset, updated_at from relay_cursor "
                        + "where book_id = ? and session_id = ?")) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            try (ResultSet row = statement.executeQuery()) {
                if (row.next()) {
                    result.put("published", row.getLong(1));
                    result.put("last_topic", row.getString(2));
                    result.put("last_partition", row.getInt(3));
                    result.put("last_offset", row.getLong(4));
                    Timestamp updated = row.getTimestamp(5);
                    result.put("cursor_updated_at_epoch_ms", updated == null ? null : updated.getTime());
                }
            }
        } catch (SQLException exception) {
            throw new AnalyticsException("cannot read relay cursor detail: " + exception.getMessage(), exception);
        }
        return result;
    }

    /** Reads committed execution events for one execution ID (used to replay a delivery). */
    List<OutboxRow> readExecutionEvents(Connection connection, String executionId) {
        List<OutboxRow> rows = new ArrayList<>();
        String sql = "select e.command_seq, e.event_index, e.event_id, e.event_type, e.payload::text, "
                + "extract(epoch from e.committed_at) * 1000 as committed_ms, o.id "
                + "from journal_event e left join journal_outbox o "
                + "on o.book_id = e.book_id and o.session_id = e.session_id "
                + "and o.command_seq = e.command_seq and o.event_index = e.event_index "
                + "where e.book_id = ? and e.session_id = ? and e.event_type = 'TradeExecuted' "
                + "and e.payload ->> 'execution_id' = ? order by e.command_seq, e.event_index";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            statement.setString(3, executionId);
            try (ResultSet result = statement.executeQuery()) {
                while (result.next()) {
                    rows.add(new OutboxRow(result.getLong(7), result.getLong(1), result.getInt(2),
                            result.getString(3), result.getString(4), "executions.raw.v1",
                            result.getString(5), (long) result.getDouble(6)));
                }
            }
        } catch (SQLException exception) {
            throw new AnalyticsException("cannot read the execution event: " + exception.getMessage(), exception);
        }
        return rows;
    }

    List<LimitRow> readLimits(Connection connection) {
        List<LimitRow> rows = new ArrayList<>();
        try (PreparedStatement statement = connection.prepareStatement(
                "select buyer_id, limit_usd_cents, limit_version from reference_limit where session_id = ? "
                        + "order by buyer_id")) {
            statement.setString(1, config.sessionId());
            try (ResultSet result = statement.executeQuery()) {
                while (result.next()) {
                    rows.add(new LimitRow(result.getString(1), result.getLong(2), result.getLong(3)));
                }
            }
        } catch (SQLException exception) {
            throw new AnalyticsException("cannot read reference limits: " + exception.getMessage(), exception);
        }
        return rows;
    }

    /** Position map for evidence manifests. */
    Map<String, Object> positions(Connection connection) {
        Map<String, Object> values = new LinkedHashMap<>();
        try (PreparedStatement statement = connection.prepareStatement(
                "select topic, partition_id, last_offset from relay_position "
                        + "where book_id = ? and session_id = ? order by topic, partition_id")) {
            statement.setString(1, config.bookId());
            statement.setString(2, config.sessionId());
            try (ResultSet result = statement.executeQuery()) {
                while (result.next()) {
                    values.put(result.getString(1) + "-" + result.getInt(2), result.getLong(3));
                }
            }
        } catch (SQLException exception) {
            throw new AnalyticsException("cannot read relay positions: " + exception.getMessage(), exception);
        }
        return values;
    }
}
