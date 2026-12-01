package com.resilientcore.engine;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;

import java.sql.Connection;
import java.sql.SQLException;

/**
 * Pooled connection factory for the shared durable journal.
 *
 * <p>Opening a fresh PostgreSQL connection per command dominated the durable-reply latency and
 * capped throughput; the engine keeps a small pool whose connections are handed out per command
 * transaction and returned after the commit.</p>
 */
final class Db {
    static {
        try {
            Class.forName("org.postgresql.Driver");
        } catch (ClassNotFoundException exception) {
            throw new IllegalStateException("PostgreSQL JDBC driver is missing", exception);
        }
    }

    private final EngineConfig config;
    private final HikariDataSource pool;

    Db(EngineConfig config) {
        this.config = config;
        HikariConfig pooled = new HikariConfig();
        pooled.setJdbcUrl(config.jdbcUrl());
        pooled.setUsername(config.jdbcUser());
        pooled.setPassword(config.jdbcPassword());
        pooled.setAutoCommit(false);
        pooled.setMaximumPoolSize(16);
        pooled.setMinimumIdle(2);
        pooled.setConnectionTimeout(10_000);
        pooled.setInitializationFailTimeout(-1);
        pooled.setPoolName("journal-pool-" + config.ownerId());
        pooled.addDataSourceProperty("reWriteBatchedInserts", "true");
        this.pool = new HikariDataSource(pooled);
    }

    Connection connect() {
        try {
            Connection connection = pool.getConnection();
            connection.setAutoCommit(false);
            return connection;
        } catch (SQLException exception) {
            throw new EngineException("cannot connect to journal: " + exception.getMessage(), exception);
        }
    }

    void close() {
        pool.close();
    }

    void migrate() {
        try (Connection connection = connect()) {
            Schema.apply(connection);
            connection.commit();
        } catch (SQLException exception) {
            throw new EngineException("schema migration failed: " + exception.getMessage(), exception);
        }
    }
}
