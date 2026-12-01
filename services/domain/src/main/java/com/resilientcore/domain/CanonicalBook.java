package com.resilientcore.domain;

import java.util.List;

/**
 * Deterministic serialization of the accepted book, see docs/contracts/canonical-book-v1.md.
 *
 * <p>Every implementation (engine, Java oracle, Python oracle, verifier) must produce
 * byte-identical text for the same logical state; the SHA-256 of that text is the canonical
 * book hash used in evidence.</p>
 */
public final class CanonicalBook {
    private CanonicalBook() {
    }

    public static String document(String bookId, String sessionId, long lastSequence, List<Order> orders) {
        StringBuilder builder = new StringBuilder(256);
        builder.append('{');
        field(builder, "book_id", bookId);
        builder.append(',');
        field(builder, "session_id", sessionId);
        builder.append(',');
        builder.append("\"last_sequence\":").append(lastSequence);
        builder.append(",\"orders\":[");
        boolean first = true;
        for (Order order : orders) {
            if (!first) {
                builder.append(',');
            }
            first = false;
            builder.append('{');
            field(builder, "order_id", order.orderId());
            builder.append(',');
            field(builder, "account", order.account());
            builder.append(',');
            field(builder, "side", order.side().name());
            builder.append(',');
            builder.append("\"price_ticks\":").append(order.priceTicks());
            builder.append(",\"quantity_lots\":").append(order.quantityLots());
            builder.append(",\"executed_lots\":").append(order.executedLots());
            builder.append(",\"cancelled_lots\":").append(order.cancelledLots());
            builder.append(",\"remaining_lots\":").append(order.remainingLots());
            builder.append(',');
            field(builder, "status", order.status().name());
            builder.append(",\"sequence\":").append(order.sequence());
            builder.append('}');
        }
        builder.append("]}");
        return builder.toString();
    }

    public static String hash(String document) {
        return Hashing.sha256Hex(document);
    }

    private static void field(StringBuilder builder, String name, String value) {
        builder.append('"').append(name).append("\":");
        Json.writeString(builder, value);
    }
}
