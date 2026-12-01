package com.resilientcore.domain;

import java.util.LinkedHashMap;
import java.util.Map;

/** Place a good-till-cancelled limit order. */
public record PlaceLimitCommand(
        String bookId,
        String sessionId,
        String clientId,
        String commandId,
        Side side,
        long priceTicks,
        long quantityLots) implements Command {

    @Override
    public String operation() {
        return "PlaceLimit";
    }

    @Override
    public Map<String, Object> canonicalRequest() {
        Map<String, Object> canonical = new LinkedHashMap<>();
        canonical.put("book_id", bookId);
        canonical.put("client_id", clientId);
        canonical.put("command_id", commandId);
        canonical.put("operation", operation());
        canonical.put("price_ticks", priceTicks);
        canonical.put("quantity_lots", quantityLots);
        canonical.put("session_id", sessionId);
        canonical.put("side", side.name());
        return canonical;
    }
}
