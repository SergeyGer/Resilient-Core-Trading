package com.resilientcore.domain;

/** Journal event types and their analytical topic mapping. */
public final class EventTypes {
    public static final String ORDER_ACCEPTED = "OrderAccepted";
    public static final String TRADE_EXECUTED = "TradeExecuted";
    public static final String ORDER_CANCELLED = "OrderCancelled";
    public static final String ORDER_REJECTED = "OrderRejected";

    public static final String TOPIC_ORDER_EVENTS = "journal.order-events.v1";
    public static final String TOPIC_EXECUTIONS_RAW = "executions.raw.v1";

    private EventTypes() {
    }

    public static String topicFor(String eventType) {
        return TRADE_EXECUTED.equals(eventType) ? TOPIC_EXECUTIONS_RAW : TOPIC_ORDER_EVENTS;
    }
}
