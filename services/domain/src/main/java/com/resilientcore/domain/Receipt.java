package com.resilientcore.domain;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Durable outcome of one committed command. */
public record Receipt(
        long commandSeq,
        String operation,
        String clientId,
        String commandId,
        String bookId,
        String sessionId,
        Outcome outcome,
        String orderId,
        long executedLots,
        long remainingLots,
        long cancelledLots,
        List<String> executionIds,
        String reason,
        String requestDigest) {

    public enum Outcome {
        ACCEPTED,
        DUPLICATE,
        REJECTED,
        CONFLICT
    }

    public Receipt {
        executionIds = List.copyOf(executionIds);
    }

    public Map<String, Object> toJsonMap() {
        Map<String, Object> map = new LinkedHashMap<>();
        map.put("schema_version", 1);
        map.put("command_seq", commandSeq);
        map.put("operation", operation);
        map.put("client_id", clientId);
        map.put("command_id", commandId);
        map.put("book_id", bookId);
        map.put("session_id", sessionId);
        map.put("outcome", outcome.name());
        map.put("order_id", orderId);
        map.put("executed_lots", executedLots);
        map.put("remaining_lots", remainingLots);
        map.put("cancelled_lots", cancelledLots);
        map.put("execution_ids", new ArrayList<>(executionIds));
        map.put("reason", reason);
        map.put("request_digest", requestDigest);
        return map;
    }

    public Receipt withOutcome(Outcome replacement) {
        return new Receipt(commandSeq, operation, clientId, commandId, bookId, sessionId, replacement,
                orderId, executedLots, remainingLots, cancelledLots, executionIds, reason, requestDigest);
    }
}
