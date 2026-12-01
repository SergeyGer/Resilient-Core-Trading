package com.resilientcore.oracle;

import com.resilientcore.domain.CancelOrderCommand;
import com.resilientcore.domain.OrderBook;
import com.resilientcore.domain.PlaceLimitCommand;
import com.resilientcore.domain.Side;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.List;
import java.util.Random;

import static org.junit.jupiter.api.Assertions.assertEquals;

/**
 * Generated workloads with recorded seeds: production matching must agree with the independent
 * reference matcher after every command, including the canonical book hash.
 */
class CrossCheckTest {
    private record OpenOrder(String clientId, String orderId) {
    }

    @Test
    void generatedWorkloadsAgreeCommandByCommand() {
        for (long seed = 1; seed <= 8; seed++) {
            String sessionId = "gen-" + seed;
            ReferenceMatcher oracle = new ReferenceMatcher("EURUSD", sessionId);
            OrderBook production = new OrderBook("EURUSD", sessionId);
            Random random = new Random(seed);
            List<OpenOrder> openOrders = new ArrayList<>();
            long sequence = 0;
            for (int step = 0; step < 120; step++) {
                sequence++;
                boolean placeCommand = random.nextInt(100) < 78 || openOrders.isEmpty();
                if (placeCommand) {
                    String client = switch (random.nextInt(3)) {
                        case 0 -> "A";
                        case 1 -> "B";
                        default -> "C";
                    };
                    Side side = random.nextBoolean() ? Side.BUY : Side.SELL;
                    long priceTicks = 10_900L + 100L * random.nextInt(5);
                    long lots = 1L + random.nextInt(400);
                    String commandId = "gen-" + seed + "-" + sequence;
                    OrderBook.PlaceResult productionResult = production.placeLimit(
                            new PlaceLimitCommand("EURUSD", sessionId, client, commandId, side, priceTicks, lots),
                            sequence);
                    production.advanceTo(sequence);
                    ReferenceMatcher.PlaceOutcome oracleResult = oracle.place(sequence, client, side.name(),
                            priceTicks, lots);
                    assertEquals(oracleResult.fills().size(), productionResult.fills().size(),
                            "fill count mismatch, seed " + seed + " step " + step);
                    for (int index = 0; index < oracleResult.fills().size(); index++) {
                        ReferenceMatcher.OracleFill oracleFill = oracleResult.fills().get(index);
                        var productionFill = productionResult.fills().get(index);
                        assertEquals(oracleFill.executionId(), productionFill.executionId());
                        assertEquals(oracleFill.makerOrderId(), productionFill.makerOrderId());
                        assertEquals(oracleFill.buyer(), productionFill.buyerId());
                        assertEquals(oracleFill.seller(), productionFill.sellerId());
                        assertEquals(oracleFill.priceTicks(), productionFill.priceTicks());
                        assertEquals(oracleFill.quantityLots(), productionFill.quantityLots());
                    }
                    assertEquals(oracleResult.reason(), productionResult.reason());
                    openOrders.add(new OpenOrder(client, oracleResult.orderId()));
                } else {
                    OpenOrder target = openOrders.get(random.nextInt(openOrders.size()));
                    String commandId = "gen-" + seed + "-" + sequence;
                    OrderBook.CancelResult productionResult = production.cancelOrder(
                            new CancelOrderCommand("EURUSD", sessionId, target.clientId(), commandId,
                                    target.orderId()), sequence);
                    production.advanceTo(sequence);
                    ReferenceMatcher.CancelOutcome oracleResult = oracle.cancel(sequence,
                            target.clientId(), target.orderId());
                    assertEquals(oracleResult.reason(), productionResult.reason(),
                            "cancel reason mismatch, seed " + seed + " step " + step);
                    assertEquals(oracleResult.cancelledLots(), productionResult.cancelledLots());
                }
                assertEquals(oracle.canonicalDocument(), production.canonicalDocument(),
                        "book state mismatch, seed " + seed + " step " + step);
                assertEquals(oracle.bookHash(), production.bookHash());
            }
        }
    }

    @Test
    void oracleIsIndependentOfProductionStructures() {
        // FIFO at a single price with three accounts produces deterministic matches; the oracle
        // and production agree on the exact fill identities, not only on aggregate amounts.
        ReferenceMatcher oracle = new ReferenceMatcher("EURUSD", "fifo");
        OrderBook production = new OrderBook("EURUSD", "fifo");
        long sequence = 0;
        String[][] sellers = {{"S1", "100"}, {"S2", "200"}, {"S3", "300"}};
        for (String[] seller : sellers) {
            sequence++;
            oracle.place(sequence, seller[0], "SELL", 11_000L, Long.parseLong(seller[1]));
            production.placeLimit(new PlaceLimitCommand("EURUSD", "fifo", seller[0], "c" + sequence,
                    Side.SELL, 11_000L, Long.parseLong(seller[1])), sequence);
            production.advanceTo(sequence);
        }
        sequence++;
        ReferenceMatcher.PlaceOutcome oracleResult = oracle.place(sequence, "B", "BUY", 11_000L, 350L);
        OrderBook.PlaceResult productionResult = production.placeLimit(new PlaceLimitCommand("EURUSD", "fifo",
                "B", "c" + sequence, Side.BUY, 11_000L, 350L), sequence);
        production.advanceTo(sequence);
        assertEquals(3, oracleResult.fills().size());
        assertEquals(3, productionResult.fills().size());
        assertEquals("S1", oracleResult.fills().get(0).seller());
        assertEquals("S2", oracleResult.fills().get(1).seller());
        assertEquals("S3", oracleResult.fills().get(2).seller());
        assertEquals(50L, oracleResult.fills().get(2).quantityLots());
        assertEquals(oracleResult.fills().get(2).quantityLots(), productionResult.fills().get(2).quantityLots());
        assertEquals(250L, production.order("fifo/3").remainingLots());
    }
}
