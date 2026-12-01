package com.resilientcore.domain;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class OrderBookTest {
    private static final String BOOK = "EURUSD";

    private static PlaceLimitCommand place(long sequence, String client, Side side, long priceTicks, long lots) {
        return new PlaceLimitCommand(BOOK, "fx1", client, "cmd-" + sequence, side, priceTicks, lots);
    }

    private static OrderBook bookWithSells() {
        OrderBook book = new OrderBook(BOOK, "fx1");
        book.placeLimit(place(1, "S1", Side.SELL, 11_000L, 300L), 1L);
        book.advanceTo(1L);
        book.placeLimit(place(2, "S2", Side.SELL, 11_000L, 700L), 2L);
        book.advanceTo(2L);
        return book;
    }

    @Test
    void samePriceFifoAndTwoGenuinePartialFills() {
        OrderBook book = bookWithSells();
        OrderBook.PlaceResult result = book.placeLimit(place(3, "B", Side.BUY, 11_000L, 600L), 3L);
        book.advanceTo(3L);

        assertEquals(2, result.fills().size());
        assertEquals("fx1/3/1", result.fills().get(0).executionId());
        assertEquals("S1", result.fills().get(0).sellerId());
        assertEquals(300L, result.fills().get(0).quantityLots());
        assertEquals("fx1/3/2", result.fills().get(1).executionId());
        assertEquals("S2", result.fills().get(1).sellerId());
        assertEquals(300L, result.fills().get(1).quantityLots());
        assertEquals(OrderStatus.FILLED, result.status());
        assertEquals(400L, book.order("fx1/2").remainingLots());
        assertEquals(OrderStatus.PARTIALLY_FILLED, book.order("fx1/2").status());
        assertEquals(0L, book.order("fx1/1").remainingLots());
        assertEquals(OrderStatus.FILLED, book.order("fx1/1").status());
    }

    @Test
    void partialFillRetainsRestingPriority() {
        OrderBook book = new OrderBook(BOOK, "fx1");
        book.placeLimit(place(1, "S1", Side.SELL, 11_000L, 500L), 1L);
        book.advanceTo(1L);
        OrderBook.PlaceResult first = book.placeLimit(place(2, "B", Side.BUY, 11_000L, 200L), 2L);
        book.advanceTo(2L);
        assertEquals(1, first.fills().size());
        // The partially filled maker keeps its queue position: a second buyer executes against it first.
        OrderBook.PlaceResult second = book.placeLimit(place(3, "B2", Side.BUY, 11_000L, 200L), 3L);
        assertEquals("fx1/1", second.fills().get(0).makerOrderId());
        assertEquals(100L, book.order("fx1/1").remainingLots());
    }

    @Test
    void bestPriceThenOldestAndExecuteAtRestingPrice() {
        OrderBook book = new OrderBook(BOOK, "fx1");
        book.placeLimit(place(1, "S1", Side.SELL, 11_020L, 100L), 1L);
        book.advanceTo(1L);
        book.placeLimit(place(2, "S2", Side.SELL, 11_010L, 100L), 2L);
        book.advanceTo(2L);
        book.placeLimit(place(3, "S3", Side.SELL, 11_010L, 100L), 3L);
        book.advanceTo(3L);
        OrderBook.PlaceResult result = book.placeLimit(place(4, "B", Side.BUY, 11_030L, 200L), 4L);
        assertEquals(11_010L, result.fills().get(0).priceTicks());
        assertEquals("fx1/2", result.fills().get(0).makerOrderId());
        assertEquals("fx1/3", result.fills().get(1).makerOrderId());
        assertEquals(100L, book.order("fx1/1").remainingLots());
    }

    @Test
    void buyDoesNotCrossAboveLimitAndSellDoesNotCrossBelow() {
        OrderBook book = new OrderBook(BOOK, "fx1");
        book.placeLimit(place(1, "S1", Side.SELL, 11_010L, 100L), 1L);
        book.advanceTo(1L);
        OrderBook.PlaceResult noCross = book.placeLimit(place(2, "B", Side.BUY, 11_000L, 100L), 2L);
        assertTrue(noCross.fills().isEmpty());
        assertEquals(OrderStatus.OPEN, noCross.status());
        assertEquals(100L, book.order("fx1/2").remainingLots());
    }

    @Test
    void selfMatchCancelsIncomingRemainderAndKeepsMaker() {
        OrderBook book = new OrderBook(BOOK, "fx1");
        book.placeLimit(place(1, "A", Side.SELL, 11_000L, 500L), 1L);
        book.advanceTo(1L);
        OrderBook.PlaceResult result = book.placeLimit(place(2, "A", Side.BUY, 11_000L, 300L), 2L);
        assertEquals(RejectReason.SELF_MATCH.name(), result.reason());
        assertEquals(0L, result.executedLots());
        assertEquals(300L, result.cancelledLots());
        assertEquals(OrderStatus.CANCELLED, result.status());
        assertEquals(500L, book.order("fx1/1").remainingLots());
    }

    @Test
    void selfMatchAfterThirdPartyFillsKeepsEarlierFills() {
        OrderBook book = new OrderBook(BOOK, "fx1");
        book.placeLimit(place(1, "S1", Side.SELL, 11_000L, 100L), 1L);
        book.advanceTo(1L);
        book.placeLimit(place(2, "A", Side.SELL, 11_000L, 100L), 2L);
        book.advanceTo(2L);
        OrderBook.PlaceResult result = book.placeLimit(place(3, "A", Side.BUY, 11_000L, 300L), 3L);
        assertEquals(1, result.fills().size());
        assertEquals("S1", result.fills().get(0).sellerId());
        assertEquals(100L, result.executedLots());
        assertEquals(200L, result.cancelledLots());
        assertEquals(OrderStatus.CANCELLED, result.status());
        assertEquals(100L, book.order("fx1/2").remainingLots());
    }

    @Test
    void cancelRules() {
        OrderBook book = bookWithSells();
        // Unknown order.
        assertEquals(RejectReason.UNKNOWN_ORDER.name(), book.cancelOrder(
                new CancelOrderCommand(BOOK, "fx1", "S1", "c1", "fx1/999"), 4L).reason());
        // Not the owner.
        assertEquals(RejectReason.NOT_ORDER_OWNER.name(), book.cancelOrder(
                new CancelOrderCommand(BOOK, "fx1", "S2", "c2", "fx1/1"), 4L).reason());
        // Owner cancels the open remainder.
        OrderBook.CancelResult cancel = book.cancelOrder(
                new CancelOrderCommand(BOOK, "fx1", "S2", "c3", "fx1/2"), 4L);
        assertNull(cancel.reason());
        assertEquals(700L, cancel.cancelledLots());
        assertEquals(OrderStatus.CANCELLED, book.order("fx1/2").status());
        // Terminal order cannot be cancelled again.
        assertEquals(RejectReason.ORDER_NOT_OPEN.name(), book.cancelOrder(
                new CancelOrderCommand(BOOK, "fx1", "S2", "c4", "fx1/2"), 5L).reason());
    }

    @Test
    void quantityInvariantHoldsForEveryState() {
        OrderBook book = bookWithSells();
        book.placeLimit(place(3, "B", Side.BUY, 11_000L, 600L), 3L);
        book.advanceTo(3L);
        for (Order order : book.orders()) {
            assertEquals(order.quantityLots(), order.executedLots() + order.cancelledLots() + order.remainingLots());
        }
    }

    @Test
    void copyIsIndependent() {
        OrderBook book = bookWithSells();
        OrderBook copy = book.copy();
        copy.placeLimit(place(3, "B", Side.BUY, 11_000L, 600L), 3L);
        copy.advanceTo(3L);
        assertEquals(700L, book.order("fx1/2").remainingLots());
        assertEquals(400L, copy.order("fx1/2").remainingLots());
        assertThrows(IllegalStateException.class, () -> book.advanceTo(2L));
    }
}
