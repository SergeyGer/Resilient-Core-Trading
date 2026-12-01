package com.resilientcore.domain;

import java.util.LinkedHashMap;
import java.util.Map;

/** Mutable order state owned by the pure matching library. */
public final class Order {
    private final long sequence;
    private final String orderId;
    private final String account;
    private final Side side;
    private final long priceTicks;
    private final long quantityLots;
    private final String clientId;
    private final String commandId;
    private long executedLots;
    private long cancelledLots;
    private OrderStatus status;

    public Order(
            long sequence,
            String orderId,
            String account,
            Side side,
            long priceTicks,
            long quantityLots,
            String clientId,
            String commandId) {
        this.sequence = sequence;
        this.orderId = orderId;
        this.account = account;
        this.side = side;
        this.priceTicks = priceTicks;
        this.quantityLots = quantityLots;
        this.clientId = clientId;
        this.commandId = commandId;
        this.executedLots = 0;
        this.cancelledLots = 0;
        this.status = OrderStatus.OPEN;
    }

    private Order(Order other) {
        this.sequence = other.sequence;
        this.orderId = other.orderId;
        this.account = other.account;
        this.side = other.side;
        this.priceTicks = other.priceTicks;
        this.quantityLots = other.quantityLots;
        this.clientId = other.clientId;
        this.commandId = other.commandId;
        this.executedLots = other.executedLots;
        this.cancelledLots = other.cancelledLots;
        this.status = other.status;
    }

    public Order copy() {
        return new Order(this);
    }

    /** Restores an order from committed evidence (snapshot or replay path). */
    public static Order restore(
            long sequence,
            String orderId,
            String account,
            Side side,
            long priceTicks,
            long quantityLots,
            long executedLots,
            long cancelledLots,
            OrderStatus status) {
        Order order = new Order(sequence, orderId, account, side, priceTicks, quantityLots, account, null);
        order.executedLots = executedLots;
        order.cancelledLots = cancelledLots;
        order.status = status;
        if (executedLots + cancelledLots + order.remainingLots() != quantityLots) {
            throw new IllegalStateException("quantity invariant broken by snapshot for " + orderId);
        }
        return order;
    }

    public long sequence() {
        return sequence;
    }

    public String orderId() {
        return orderId;
    }

    public String account() {
        return account;
    }

    public Side side() {
        return side;
    }

    public long priceTicks() {
        return priceTicks;
    }

    public long quantityLots() {
        return quantityLots;
    }

    public String clientId() {
        return clientId;
    }

    public String commandId() {
        return commandId;
    }

    public long executedLots() {
        return executedLots;
    }

    public long cancelledLots() {
        return cancelledLots;
    }

    public long remainingLots() {
        return quantityLots - executedLots - cancelledLots;
    }

    public OrderStatus status() {
        return status;
    }

    public boolean isOpen() {
        return status == OrderStatus.OPEN || status == OrderStatus.PARTIALLY_FILLED;
    }

    public void fill(long lots) {
        if (lots <= 0 || lots > remainingLots()) {
            throw new IllegalStateException("invalid fill quantity for " + orderId);
        }
        executedLots += lots;
        status = remainingLots() == 0 ? OrderStatus.FILLED : OrderStatus.PARTIALLY_FILLED;
    }

    public void cancelRemainder() {
        long remaining = remainingLots();
        if (remaining <= 0) {
            throw new IllegalStateException("nothing to cancel on " + orderId);
        }
        cancelledLots += remaining;
        status = OrderStatus.CANCELLED;
    }

    public void markCancelled() {
        status = OrderStatus.CANCELLED;
    }

    public Map<String, Object> toCanonicalMap() {
        Map<String, Object> map = new LinkedHashMap<>();
        map.put("order_id", orderId);
        map.put("account", account);
        map.put("side", side.name());
        map.put("price_ticks", priceTicks);
        map.put("quantity_lots", quantityLots);
        map.put("executed_lots", executedLots);
        map.put("cancelled_lots", cancelledLots);
        map.put("remaining_lots", remainingLots());
        map.put("status", status.name());
        map.put("sequence", sequence);
        return map;
    }
}
