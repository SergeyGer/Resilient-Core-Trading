package com.resilientcore.domain;

import java.util.LinkedHashMap;
import java.util.Map;

/** Cancel the open remainder of an order owned by the requesting client. */
public record CancelOrderCommand(
        String bookId,
        String sessionId,
        String clientId,
        String commandId,
        String orderId) implements Command {

    @Override
    public String operation() {
        return "CancelOrder";
    }

    @Override
    public Map<String, Object> canonicalRequest() {
        Map<String, Object> canonical = new LinkedHashMap<>();
        canonical.put("book_id", bookId);
        canonical.put("client_id", clientId);
        canonical.put("command_id", commandId);
        canonical.put("operation", operation());
        canonical.put("order_id", orderId);
        canonical.put("session_id", sessionId);
        return canonical;
    }
}
