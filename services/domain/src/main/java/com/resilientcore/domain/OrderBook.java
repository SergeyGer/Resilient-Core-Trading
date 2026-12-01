package com.resilientcore.domain;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.NavigableMap;
import java.util.TreeMap;

/**
 * Pure single-instrument limit order book implementing the matching rules.
 *
 * <p>This class owns matching state only: no storage, no clock, no network. The journal assigns
 * the committed arrival sequence and calls into this class; replay rebuilds the same state from
 * committed events.</p>
 */
public final class OrderBook {
    private final String bookId;
    private final String sessionId;
    private final LinkedHashMap<String, Order> orders = new LinkedHashMap<>();
    private final NavigableMap<Long, ArrayDeque<Order>> bids = new TreeMap<>(Comparator.reverseOrder());
    private final NavigableMap<Long, ArrayDeque<Order>> asks = new TreeMap<>();
    private long lastSequence;

    public OrderBook(String bookId, String sessionId) {
        this.bookId = bookId;
        this.sessionId = sessionId;
        this.lastSequence = 0L;
    }

    private OrderBook(OrderBook other) {
        this.bookId = other.bookId;
        this.sessionId = other.sessionId;
        this.lastSequence = other.lastSequence;
        for (Map.Entry<String, Order> entry : other.orders.entrySet()) {
            this.orders.put(entry.getKey(), entry.getValue().copy());
        }
        for (Map.Entry<Long, ArrayDeque<Order>> entry : other.bids.entrySet()) {
            ArrayDeque<Order> queue = new ArrayDeque<>();
            for (Order order : entry.getValue()) {
                queue.addLast(this.orders.get(order.orderId()));
            }
            this.bids.put(entry.getKey(), queue);
        }
        for (Map.Entry<Long, ArrayDeque<Order>> entry : other.asks.entrySet()) {
            ArrayDeque<Order> queue = new ArrayDeque<>();
            for (Order order : entry.getValue()) {
                queue.addLast(this.orders.get(order.orderId()));
            }
            this.asks.put(entry.getKey(), queue);
        }
    }

    public OrderBook copy() {
        return new OrderBook(this);
    }

    public String bookId() {
        return bookId;
    }

    public String sessionId() {
        return sessionId;
    }

    public long lastSequence() {
        return lastSequence;
    }

    /** Records that the committed sequence has advanced. */
    public void advanceTo(long sequence) {
        if (sequence <= lastSequence) {
            throw new IllegalStateException("sequence must advance: " + sequence + " <= " + lastSequence);
        }
        lastSequence = sequence;
    }

    /** Restores the committed sequence from a snapshot. */
    public void restoreSequence(long sequence) {
        if (sequence < 0) {
            throw new IllegalArgumentException("sequence must be non-negative");
        }
        this.lastSequence = sequence;
    }

    public String orderIdFor(long sequence) {
        return sessionId + "/" + sequence;
    }

    public String executionIdFor(long sequence, int fillOrdinal) {
        return sessionId + "/" + sequence + "/" + fillOrdinal;
    }

    public Order order(String orderId) {
        return orders.get(orderId);
    }

    public List<Order> orders() {
        List<Order> result = new ArrayList<>(orders.values());
        result.sort(Comparator.comparingLong(Order::sequence));
        return result;
    }

    public NavigableMap<Long, ArrayDeque<Order>> bids() {
        return bids;
    }

    public NavigableMap<Long, ArrayDeque<Order>> asks() {
        return asks;
    }

    /**
     * Applies a validated placement at the given committed sequence.
     *
     * <p>Validation of wire values is the journal boundary's responsibility; this method
     * assumes positive integral ticks and lots.</p>
     */
    public PlaceResult placeLimit(PlaceLimitCommand command, long sequence) {
        String orderId = orderIdFor(sequence);
        Order incoming = new Order(sequence, orderId, command.clientId(), command.side(),
                command.priceTicks(), command.quantityLots(), command.clientId(), command.commandId());
        orders.put(orderId, incoming);
        List<Fill> fills = new ArrayList<>();
        String reason = null;
        int fillOrdinal = 0;
        NavigableMap<Long, ArrayDeque<Order>> opposite = command.side() == Side.BUY ? asks : bids;
        while (incoming.remainingLots() > 0) {
            Map.Entry<Long, ArrayDeque<Order>> best = opposite.firstEntry();
            if (best == null) {
                break;
            }
            long makerPrice = best.getKey();
            boolean crosses = command.side() == Side.BUY
                    ? makerPrice <= command.priceTicks()
                    : makerPrice >= command.priceTicks();
            if (!crosses) {
                break;
            }
            Order maker = best.getValue().peekFirst();
            if (maker.account().equals(incoming.account())) {
                reason = RejectReason.SELF_MATCH.name();
                incoming.cancelRemainder();
                break;
            }
            long quantity = Math.min(incoming.remainingLots(), maker.remainingLots());
            fillOrdinal++;
            String buyer = command.side() == Side.BUY ? incoming.account() : maker.account();
            String seller = command.side() == Side.BUY ? maker.account() : incoming.account();
            fills.add(new Fill(executionIdFor(sequence, fillOrdinal), incoming.orderId(), maker.orderId(),
                    buyer, seller, makerPrice, quantity, fillOrdinal, sequence));
            incoming.fill(quantity);
            maker.fill(quantity);
            if (maker.remainingLots() == 0) {
                best.getValue().pollFirst();
                if (best.getValue().isEmpty()) {
                    opposite.remove(makerPrice);
                }
            }
        }
        if (incoming.remainingLots() > 0 && reason == null) {
            rest(incoming);
        }
        return new PlaceResult(incoming.orderId(), incoming.status(), incoming.executedLots(),
                incoming.cancelledLots(), incoming.remainingLots(), List.copyOf(fills), reason);
    }

    /** Applies a cancel to the open remainder of an owned order. */
    public CancelResult cancelOrder(CancelOrderCommand command, long sequence) {
        Order order = orders.get(command.orderId());
        if (order == null) {
            return new CancelResult(RejectReason.UNKNOWN_ORDER.name(), 0L, command.orderId());
        }
        if (!order.account().equals(command.clientId())) {
            return new CancelResult(RejectReason.NOT_ORDER_OWNER.name(), 0L, command.orderId());
        }
        if (!order.isOpen()) {
            return new CancelResult(RejectReason.ORDER_NOT_OPEN.name(), 0L, command.orderId());
        }
        long cancelledLots = order.remainingLots();
        order.cancelRemainder();
        removeFromLevels(order);
        return new CancelResult(null, cancelledLots, command.orderId());
    }

    // ----- Replay support: state transitions driven only by committed events -----

    /** Rebuild path for an {@code OrderAccepted} event. */
    public void replayAcceptedOrder(Order order) {
        orders.put(order.orderId(), order);
        if (order.remainingLots() > 0) {
            rest(order);
        }
    }

    /** Rebuild path for a {@code TradeExecuted} event. */
    public void replayTrade(String takerOrderId, String makerOrderId, long quantityLots) {
        Order taker = require(takerOrderId);
        Order maker = require(makerOrderId);
        taker.fill(quantityLots);
        maker.fill(quantityLots);
        if (taker.remainingLots() == 0) {
            removeFromLevels(taker);
        }
        if (maker.remainingLots() == 0) {
            removeFromLevels(maker);
        }
    }

    /** Rebuild path for an {@code OrderCancelled} event. */
    public void replayCancel(String orderId, long cancelledLots) {
        Order order = require(orderId);
        if (order.remainingLots() != cancelledLots) {
            throw new IllegalStateException("cancelled lots mismatch for " + orderId);
        }
        order.cancelRemainder();
        removeFromLevels(order);
    }

    private Order require(String orderId) {
        Order order = orders.get(orderId);
        if (order == null) {
            throw new IllegalStateException("unknown order in journal replay: " + orderId);
        }
        return order;
    }

    private void rest(Order order) {
        NavigableMap<Long, ArrayDeque<Order>> side = order.side() == Side.BUY ? bids : asks;
        side.computeIfAbsent(order.priceTicks(), ignored -> new ArrayDeque<>()).addLast(order);
    }

    private void removeFromLevels(Order order) {
        NavigableMap<Long, ArrayDeque<Order>> side = order.side() == Side.BUY ? bids : asks;
        ArrayDeque<Order> queue = side.get(order.priceTicks());
        if (queue != null) {
            queue.removeIf(candidate -> candidate.orderId().equals(order.orderId()));
            if (queue.isEmpty()) {
                side.remove(order.priceTicks());
            }
        }
    }

    /** Canonical document of this book, see docs/contracts/canonical-book-v1.md. */
    public String canonicalDocument() {
        return CanonicalBook.document(bookId, sessionId, lastSequence, orders());
    }

    /** SHA-256 of the canonical document. */
    public String bookHash() {
        return Hashing.sha256Hex(canonicalDocument());
    }

    /** Result of an accepted placement. */
    public record PlaceResult(
            String orderId,
            OrderStatus status,
            long executedLots,
            long cancelledLots,
            long remainingLots,
            List<Fill> fills,
            String reason) {
    }

    /** Result of a cancel attempt; {@code reason} is null when the cancel succeeded. */
    public record CancelResult(String reason, long cancelledLots, String orderId) {
    }
}
