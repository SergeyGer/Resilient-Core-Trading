package com.resilientcore.oracle;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;

/**
 * Independent reference matcher (test oracle).
 *
 * <p>Deliberately implemented with sorted level lists and FIFO sub-lists instead of the
 * production book's tree/deque structure. The oracle shares no matching or aggregation code with
 * the production path; it is compared command by command in generated workloads and reproduces
 * the golden fixtures byte for byte.</p>
 */
public final class ReferenceMatcher {
    private final String bookId;
    private final String sessionId;
    private long lastSequence;
    private final List<OracleOrder> orders = new ArrayList<>();
    private final List<PriceLevel> bids = new ArrayList<>();
    private final List<PriceLevel> asks = new ArrayList<>();

    public ReferenceMatcher(String bookId, String sessionId) {
        this.bookId = bookId;
        this.sessionId = sessionId;
        this.lastSequence = 0;
    }

    public long lastSequence() {
        return lastSequence;
    }

    public String bookId() {
        return bookId;
    }

    public String sessionId() {
        return sessionId;
    }

    public List<OrderView> orderViews() {
        List<OrderView> views = new ArrayList<>();
        for (OracleOrder order : orders) {
            views.add(order.view());
        }
        return views;
    }

    public OrderView orderView(String orderId) {
        OracleOrder order = findOrder(orderId);
        return order == null ? null : order.view();
    }

    /** Places a limit order at the given committed arrival sequence. */
    public PlaceOutcome place(long sequence, String account, String side, long priceTicks, long quantityLots) {
        advanceTo(sequence);
        OracleOrder incoming = new OracleOrder(sequence, sessionId + "/" + sequence, account, side,
                priceTicks, quantityLots);
        orders.add(incoming);
        List<OracleFill> fills = new ArrayList<>();
        String reason = null;
        int ordinal = 0;
        while (incoming.remainingLots() > 0) {
            List<PriceLevel> opposite = "BUY".equals(side) ? asks : bids;
            if (opposite.isEmpty()) {
                break;
            }
            PriceLevel level = opposite.get(0);
            boolean crosses = "BUY".equals(side) ? level.priceTicks <= priceTicks : level.priceTicks >= priceTicks;
            if (!crosses) {
                break;
            }
            OracleOrder maker = level.queue.get(0);
            if (maker.account.equals(account)) {
                reason = "SELF_MATCH";
                incoming.cancelledLots += incoming.remainingLots();
                incoming.status = "CANCELLED";
                break;
            }
            long quantity = Math.min(incoming.remainingLots(), maker.remainingLots());
            ordinal++;
            String buyer = "BUY".equals(side) ? account : maker.account;
            String seller = "BUY".equals(side) ? maker.account : account;
            fills.add(new OracleFill(sessionId + "/" + sequence + "/" + ordinal, incoming.orderId,
                    maker.orderId, buyer, seller, maker.priceTicks, quantity, ordinal));
            incoming.executedLots += quantity;
            incoming.status = incoming.remainingLots() == 0 ? "FILLED" : "PARTIALLY_FILLED";
            maker.executedLots += quantity;
            maker.status = maker.remainingLots() == 0 ? "FILLED" : "PARTIALLY_FILLED";
            if (maker.remainingLots() == 0) {
                level.queue.remove(0);
                if (level.queue.isEmpty()) {
                    opposite.remove(0);
                }
            }
        }
        if (incoming.remainingLots() > 0 && reason == null) {
            rest(incoming);
        }
        if (incoming.executedLots == 0 && reason == null) {
            incoming.status = "OPEN";
        }
        return new PlaceOutcome(incoming.orderId, List.copyOf(fills), reason, incoming.view());
    }

    /** Cancels the open remainder of an owned order. */
    public CancelOutcome cancel(long sequence, String account, String orderId) {
        advanceTo(sequence);
        OracleOrder order = findOrder(orderId);
        if (order == null) {
            return new CancelOutcome("UNKNOWN_ORDER", 0);
        }
        if (!order.account.equals(account)) {
            return new CancelOutcome("NOT_ORDER_OWNER", 0);
        }
        if (!"OPEN".equals(order.status) && !"PARTIALLY_FILLED".equals(order.status)) {
            return new CancelOutcome("ORDER_NOT_OPEN", 0);
        }
        long cancelled = order.remainingLots();
        order.cancelledLots += cancelled;
        order.status = "CANCELLED";
        removeFromLevels(order);
        return new CancelOutcome(null, cancelled);
    }

    private void advanceTo(long sequence) {
        if (sequence <= lastSequence) {
            throw new IllegalStateException("sequence must advance");
        }
        lastSequence = sequence;
    }

    private OracleOrder findOrder(String orderId) {
        for (OracleOrder order : orders) {
            if (order.orderId.equals(orderId)) {
                return order;
            }
        }
        return null;
    }

    private void rest(OracleOrder order) {
        List<PriceLevel> side = "BUY".equals(order.side) ? bids : asks;
        for (PriceLevel level : side) {
            if (level.priceTicks == order.priceTicks) {
                level.queue.add(order);
                return;
            }
        }
        PriceLevel level = new PriceLevel(order.priceTicks);
        level.queue.add(order);
        side.add(level);
        side.sort("BUY".equals(order.side)
                ? Comparator.comparingLong((PriceLevel value) -> value.priceTicks).reversed()
                : Comparator.comparingLong(value -> value.priceTicks));
    }

    private void removeFromLevels(OracleOrder order) {
        List<PriceLevel> side = "BUY".equals(order.side) ? bids : asks;
        for (int index = side.size() - 1; index >= 0; index--) {
            PriceLevel level = side.get(index);
            if (level.priceTicks == order.priceTicks) {
                level.queue.removeIf(candidate -> candidate.orderId.equals(order.orderId));
                if (level.queue.isEmpty()) {
                    side.remove(index);
                }
                return;
            }
        }
    }

    /** Canonical book document, independent implementation of the documented contract. */
    public String canonicalDocument() {
        StringBuilder builder = new StringBuilder();
        builder.append('{');
        builder.append("\"book_id\":");
        quote(builder, bookId);
        builder.append(",\"session_id\":");
        quote(builder, sessionId);
        builder.append(",\"last_sequence\":").append(lastSequence);
        builder.append(",\"orders\":[");
        List<OracleOrder> sorted = new ArrayList<>(orders);
        sorted.sort(Comparator.comparingLong(value -> value.sequence));
        for (int index = 0; index < sorted.size(); index++) {
            OracleOrder order = sorted.get(index);
            if (index > 0) {
                builder.append(',');
            }
            builder.append('{');
            builder.append("\"order_id\":");
            quote(builder, order.orderId);
            builder.append(",\"account\":");
            quote(builder, order.account);
            builder.append(",\"side\":");
            quote(builder, order.side);
            builder.append(",\"price_ticks\":").append(order.priceTicks);
            builder.append(",\"quantity_lots\":").append(order.quantityLots);
            builder.append(",\"executed_lots\":").append(order.executedLots);
            builder.append(",\"cancelled_lots\":").append(order.cancelledLots);
            builder.append(",\"remaining_lots\":").append(order.remainingLots());
            builder.append(",\"status\":");
            quote(builder, order.status);
            builder.append(",\"sequence\":").append(order.sequence);
            builder.append('}');
        }
        builder.append("]}");
        return builder.toString();
    }

    public String bookHash() {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            byte[] hash = digest.digest(canonicalDocument().getBytes(StandardCharsets.UTF_8));
            StringBuilder builder = new StringBuilder();
            for (byte value : hash) {
                builder.append(Character.forDigit((value >> 4) & 0xf, 16));
                builder.append(Character.forDigit(value & 0xf, 16));
            }
            return builder.toString();
        } catch (NoSuchAlgorithmException exception) {
            throw new IllegalStateException(exception);
        }
    }

    private static void quote(StringBuilder builder, String value) {
        builder.append('"');
        for (int index = 0; index < value.length(); index++) {
            char character = value.charAt(index);
            if (character == '"' || character == '\\') {
                builder.append('\\').append(character);
            } else {
                builder.append(character);
            }
        }
        builder.append('"');
    }

    /** Mutable order state inside the oracle. */
    private static final class OracleOrder {
        private final long sequence;
        private final String orderId;
        private final String account;
        private final String side;
        private final long priceTicks;
        private final long quantityLots;
        private long executedLots;
        private long cancelledLots;
        private String status = "OPEN";

        private OracleOrder(long sequence, String orderId, String account, String side,
                            long priceTicks, long quantityLots) {
            this.sequence = sequence;
            this.orderId = orderId;
            this.account = account;
            this.side = side;
            this.priceTicks = priceTicks;
            this.quantityLots = quantityLots;
        }

        private long remainingLots() {
            return quantityLots - executedLots - cancelledLots;
        }

        private OrderView view() {
            return new OrderView(sequence, orderId, account, side, priceTicks, quantityLots,
                    executedLots, cancelledLots, remainingLots(), status);
        }
    }

    private static final class PriceLevel {
        private final long priceTicks;
        private final List<OracleOrder> queue = new ArrayList<>();

        private PriceLevel(long priceTicks) {
            this.priceTicks = priceTicks;
        }
    }

    public record OracleFill(String executionId, String takerOrderId, String makerOrderId,
                             String buyer, String seller, long priceTicks, long quantityLots, int ordinal) {
    }

    public record PlaceOutcome(String orderId, List<OracleFill> fills, String reason, OrderView order) {
    }

    public record CancelOutcome(String reason, long cancelledLots) {
    }

    public record OrderView(long sequence, String orderId, String account, String side, long priceTicks,
                            long quantityLots, long executedLots, long cancelledLots, long remainingLots,
                            String status) {
    }
}
