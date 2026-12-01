package com.resilientcore.domain;

import java.util.Map;

/** A client command that the journal must make durable and idempotent. */
public sealed interface Command permits PlaceLimitCommand, CancelOrderCommand {
    String operation();

    String bookId();

    String sessionId();

    String clientId();

    String commandId();

    /** Canonical validated domain fields, dictionary-key sorted, excluding retry metadata. */
    Map<String, Object> canonicalRequest();

    default String requestDigest() {
        return Hashing.sha256Hex(Json.write(canonicalRequest()));
    }
}
