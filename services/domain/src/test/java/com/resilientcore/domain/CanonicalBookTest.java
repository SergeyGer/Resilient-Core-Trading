package com.resilientcore.domain;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotEquals;

class CanonicalBookTest {
    @Test
    void canonicalDocumentMatchesDocumentedContract() {
        OrderBook book = new OrderBook("EURUSD", "fx1");
        book.placeLimit(new PlaceLimitCommand("EURUSD", "fx1", "S1", "cmd-1", Side.SELL, 11_000L, 300L), 1L);
        book.advanceTo(1L);
        book.placeLimit(new PlaceLimitCommand("EURUSD", "fx1", "S2", "cmd-2", Side.SELL, 11_000L, 700L), 2L);
        book.advanceTo(2L);
        book.placeLimit(new PlaceLimitCommand("EURUSD", "fx1", "B", "cmd-3", Side.BUY, 11_000L, 600L), 3L);
        book.advanceTo(3L);
        String document = book.canonicalDocument();
        String expected = "{\"book_id\":\"EURUSD\",\"session_id\":\"fx1\",\"last_sequence\":3,\"orders\":["
                + "{\"order_id\":\"fx1/1\",\"account\":\"S1\",\"side\":\"SELL\",\"price_ticks\":11000,"
                + "\"quantity_lots\":300,\"executed_lots\":300,\"cancelled_lots\":0,\"remaining_lots\":0,"
                + "\"status\":\"FILLED\",\"sequence\":1},"
                + "{\"order_id\":\"fx1/2\",\"account\":\"S2\",\"side\":\"SELL\",\"price_ticks\":11000,"
                + "\"quantity_lots\":700,\"executed_lots\":300,\"cancelled_lots\":0,\"remaining_lots\":400,"
                + "\"status\":\"PARTIALLY_FILLED\",\"sequence\":2},"
                + "{\"order_id\":\"fx1/3\",\"account\":\"B\",\"side\":\"BUY\",\"price_ticks\":11000,"
                + "\"quantity_lots\":600,\"executed_lots\":600,\"cancelled_lots\":0,\"remaining_lots\":0,"
                + "\"status\":\"FILLED\",\"sequence\":3}]}";
        assertEquals(expected, document);
        assertEquals(Hashing.sha256Hex(expected), book.bookHash());
        assertNotEquals(book.bookHash(), book.copy().bookHash() + "x");
    }

    @Test
    void hashIsStableForEquivalentStates() {
        OrderBook first = new OrderBook("EURUSD", "fx1");
        OrderBook second = new OrderBook("EURUSD", "fx1");
        for (OrderBook book : new OrderBook[] {first, second}) {
            book.placeLimit(new PlaceLimitCommand("EURUSD", "fx1", "S1", "cmd-1", Side.SELL, 11_000L, 300L), 1L);
            book.advanceTo(1L);
        }
        assertEquals(first.bookHash(), second.bookHash());
    }
}
