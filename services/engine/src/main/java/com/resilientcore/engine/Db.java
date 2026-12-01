package com.resilientcore.engine;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;

/** Connection factory for the shared durable journal. */
final class Db {
    static {
        try {
            Class.forName("org.postgresql.Driver");
        } catch (ClassNotFoundException exception) {
            throw new IllegalStateException("PostgreSQL JDBC driver is missing", exception);
        }
    }

    private final EngineConfig config;

    Db(EngineConfig config) {
        this.config = config;
    }

    Connection connect() {
        try {
            Connection connection = DriverManager.getConnection(config.jdbcUrl(), config.jdbcUser(), config.jdbcPassword());
            connection.setAutoCommit(false);
            return connection;
        } catch (SQLException exception) {
            throw new EngineException("cannot connect to journal: " + exception.getMessage(), exception);
        }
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
