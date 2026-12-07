package com.resilientcore.engine;

import java.sql.Connection;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.List;

/**
 * Durable journal schema.
 *
 * <p>The schema is created idempotently on startup. It is deliberately forward-compatible with
 * the fenced-leadership and outbox releases: the owner/epoch/lease columns and the outbox table
 * exist from v0.1 so that v0.2 and v1.0 do not need a breaking migration.</p>
 */
final class Schema {
    private Schema() {
    }

    static final List<String> STATEMENTS = List.of(
            """
            create table if not exists journal_book (
                book_id       text        not null,
                session_id    text        not null,
                owner         text,
                epoch         bigint      not null default 1,
                lease_expiry  timestamptz,
                last_sequence bigint      not null default 0,
                last_book_hash text,
                limit_version bigint      not null default 1,
                updated_at    timestamptz not null default now(),
                primary key (book_id, session_id)
            )
            """,
            """
            create table if not exists journal_command (
                book_id          text        not null,
                session_id       text        not null,
                command_seq      bigint      not null,
                operation        text        not null,
                client_id        text        not null,
                command_id       text        not null,
                request_digest   text        not null,
                canonical_request jsonb      not null,
                receipt          jsonb       not null,
                committed_at     timestamptz not null default now(),
                primary key (book_id, session_id, command_seq),
                constraint journal_command_idempotency
                    unique (book_id, session_id, client_id, command_id)
            )
            """,
            """
            alter table journal_command add column if not exists ingress_epoch_ms bigint;
            alter table journal_command add column if not exists serving_owner text;
            alter table journal_command add column if not exists serving_epoch bigint;
            alter table journal_book add column if not exists last_history_hash text;
            create table if not exists journal_event (
                book_id      text        not null,
                session_id   text        not null,
                command_seq  bigint      not null,
                event_index  integer     not null,
                event_id     text        not null,
                event_type   text        not null,
                schema_version integer   not null default 1,
                payload      jsonb       not null,
                committed_at timestamptz not null default now(),
                primary key (book_id, session_id, command_seq, event_index),
                constraint journal_event_identity unique (book_id, session_id, event_id)
            )
            """,
            """
            create table if not exists journal_snapshot (
                book_id       text        not null,
                session_id    text        not null,
                snapshot_seq  bigint      not null,
                checksum      text        not null,
                canonical_hash text       not null,
                payload       text        not null,
                created_at    timestamptz not null default now(),
                primary key (book_id, session_id, snapshot_seq)
            )
            """,
            """
            create table if not exists journal_outbox (
                id            bigserial   primary key,
                book_id       text        not null,
                session_id    text        not null,
                command_seq   bigint      not null,
                event_index   integer     not null,
                event_id      text        not null,
                schema_version integer    not null default 1,
                topic         text        not null,
                payload       jsonb       not null,
                published_at  timestamptz,
                attempts      integer     not null default 0,
                created_at    timestamptz not null default now(),
                constraint journal_outbox_identity unique (book_id, session_id, command_seq, event_index)
            )
            """,
            """
            create table if not exists reference_limit (
                buyer_id        text   not null,
                session_id      text   not null,
                limit_usd_cents bigint not null,
                limit_version   bigint not null default 1,
                primary key (buyer_id, session_id)
            )
            """,
            """
            create table if not exists reference_principal (
                client_id text primary key,
                role      text not null
            )
            """,
            "create index if not exists journal_event_execution_idx "
                    + "on journal_event (book_id, session_id, ((payload ->> 'execution_id')))",
            """
            create table if not exists journal_command_identity (
                book_id        text        not null,
                client_id      text        not null,
                command_id     text        not null,
                session_id     text        not null,
                command_seq    bigint      not null,
                operation      text        not null,
                request_digest text        not null,
                created_at     timestamptz not null default now(),
                primary key (book_id, client_id, command_id)
            )
            """,
            """
            create table if not exists journal_command_identity_collision (
                book_id    text        not null,
                client_id  text        not null,
                command_id text        not null,
                sessions   jsonb       not null,
                row_count  integer     not null,
                created_at timestamptz not null default now(),
                updated_at timestamptz not null default now(),
                primary key (book_id, client_id, command_id)
            )
            """,
            """
            create table if not exists journal_leadership (
                id         bigserial   primary key,
                book_id    text        not null,
                session_id text        not null,
                observed_at timestamptz not null default now(),
                kind       text        not null,
                owner      text,
                epoch      bigint,
                role       text,
                label      text,
                detail     jsonb
            )
            """,
            """
            create table if not exists journal_migration (
                name       text        primary key,
                applied_at timestamptz not null default now()
            )
            """,
            "create index if not exists journal_leadership_session_idx "
                    + "on journal_leadership (book_id, session_id, observed_at)",
            "create index if not exists journal_command_identity_session_idx "
                    + "on journal_command_identity (book_id, session_id, command_seq)",
            "create index if not exists journal_event_order_idx "
                    + "on journal_event (book_id, session_id, ((payload ->> 'order_id')))");

    static void apply(Connection connection) throws SQLException {
        try (Statement statement = connection.createStatement()) {
            for (String ddl : STATEMENTS) {
                statement.execute(ddl);
            }
        }
    }
}
