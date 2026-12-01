package com.resilientcore.oracle;

import com.resilientcore.domain.Fill;
import com.resilientcore.domain.Json;
import com.resilientcore.domain.OrderBook;
import com.resilientcore.domain.PlaceLimitCommand;
import com.resilientcore.domain.Side;
import com.resilientcore.domain.TurnoverCalculator;
import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;

/**
 * Golden-fixture acceptance at the in-memory core boundary.
 *
 * <p>Each fixture is executed twice: through the independent reference matcher and through the
 * production matching library. Expected values come from the committed golden file, not from
 * either implementation.</p>
 */
class FixtureOracleTest {
    private static Path fixturesDir() {
        return Path.of(System.getProperty("fixtures.dir", "fixtures"));
    }

    private static Map<String, Object> loadFixture(String name) throws Exception {
        return Json.asObject(Json.parse(Files.readString(fixturesDir().resolve(name))));
    }

    private record Run(ReferenceMatcher oracle, OrderBook production, List<Fill> productionFills) {
    }

    private static Run execute(Map<String, Object> fixture) {
        String bookId = Json.asString(fixture.get("book_id"));
        String sessionId = Json.asString(fixture.get("session_id"));
        ReferenceMatcher oracle = new ReferenceMatcher(bookId, sessionId);
        OrderBook production = new OrderBook(bookId, sessionId);
        List<Fill> productionFills = new ArrayList<>();
        for (Object item : Json.asList(fixture.get("commands"))) {
            Map<String, Object> command = Json.asObject(item);
            long sequence = Json.asLong(command.get("command_seq"));
            Side side = Side.valueOf(Json.asString(command.get("side")));
            long priceTicks = Json.asLong(command.get("price_ticks"));
            long lots = Json.asLong(command.get("quantity_lots"));
            String client = Json.asString(command.get("client_id"));
            PlaceLimitCommand place = new PlaceLimitCommand(bookId, sessionId, client,
                    Json.asString(command.get("command_id")), side, priceTicks, lots);
            OrderBook.PlaceResult productionResult = production.placeLimit(place, sequence);
            production.advanceTo(sequence);
            ReferenceMatcher.PlaceOutcome oracleResult = oracle.place(sequence, client, side.name(),
                    priceTicks, lots);
            productionFills.addAll(productionResult.fills());
            assertEquals(oracleResult.fills().size(), productionResult.fills().size(),
                    "fill count mismatch at sequence " + sequence);
            for (int index = 0; index < oracleResult.fills().size(); index++) {
                ReferenceMatcher.OracleFill oracleFill = oracleResult.fills().get(index);
                Fill productionFill = productionResult.fills().get(index);
                assertEquals(oracleFill.executionId(), productionFill.executionId());
                assertEquals(oracleFill.makerOrderId(), productionFill.makerOrderId());
                assertEquals(oracleFill.buyer(), productionFill.buyerId());
                assertEquals(oracleFill.seller(), productionFill.sellerId());
                assertEquals(oracleFill.priceTicks(), productionFill.priceTicks());
                assertEquals(oracleFill.quantityLots(), productionFill.quantityLots());
            }
            assertEquals(oracleResult.reason(), productionResult.reason());
        }
        return new Run(oracle, production, productionFills);
    }

    private static void assertExpectedFills(Map<String, Object> fixture, Run run) {
        Map<String, Object> expected = Json.asObject(fixture.get("expected"));
        List<Object> expectedFills = Json.asList(expected.get("fills"));
        assertEquals(expectedFills.size(), run.productionFills().size());
        for (int index = 0; index < expectedFills.size(); index++) {
            Map<String, Object> expectedFill = Json.asObject(expectedFills.get(index));
            Fill actual = run.productionFills().get(index);
            assertEquals(Json.asString(expectedFill.get("execution_id")), actual.executionId());
            assertEquals(Json.asString(expectedFill.get("seller")), actual.sellerId());
            assertEquals(Json.asString(expectedFill.get("buyer")), actual.buyerId());
            assertEquals(Json.asLong(expectedFill.get("price_ticks")), actual.priceTicks());
            assertEquals(Json.asLong(expectedFill.get("lots")), actual.quantityLots());
        }
    }

    private static void assertExpectedBook(Map<String, Object> fixture, Run run) {
        Map<String, Object> expected = Json.asObject(fixture.get("expected"));
        Map<String, Object> expectedBook = Json.asObject(expected.get("book"));
        Map<String, ReferenceMatcher.OrderView> oracleOrders = new HashMap<>();
        for (ReferenceMatcher.OrderView view : run.oracle().orderViews()) {
            oracleOrders.put(view.orderId(), view);
        }
        Map<String, com.resilientcore.domain.Order> productionOrders = new HashMap<>();
        for (com.resilientcore.domain.Order order : run.production().orders()) {
            productionOrders.put(order.orderId(), order);
        }
        for (Object item : Json.asList(expectedBook.get("orders"))) {
            Map<String, Object> stored = Json.asObject(item);
            String orderId = Json.asString(stored.get("order_id"));
            ReferenceMatcher.OrderView oracleView = oracleOrders.get(orderId);
            com.resilientcore.domain.Order productionOrder = productionOrders.get(orderId);
            assertNotNull(oracleView, "oracle is missing " + orderId);
            assertNotNull(productionOrder, "production book is missing " + orderId);
            assertEquals(Json.asString(stored.get("account")), oracleView.account());
            assertEquals(Json.asString(stored.get("side")), oracleView.side());
            assertEquals(Json.asLong(stored.get("price_ticks")), oracleView.priceTicks());
            assertEquals(Json.asLong(stored.get("quantity_lots")), oracleView.quantityLots());
            assertEquals(Json.asLong(stored.get("executed_lots")), oracleView.executedLots());
            assertEquals(Json.asLong(stored.get("cancelled_lots")), oracleView.cancelledLots());
            assertEquals(Json.asLong(stored.get("remaining_lots")), oracleView.remainingLots());
            assertEquals(Json.asString(stored.get("status")), oracleView.status());
            assertEquals(Json.asLong(stored.get("sequence")), oracleView.sequence());
            assertEquals(oracleView.account(), productionOrder.account());
            assertEquals(oracleView.executedLots(), productionOrder.executedLots());
            assertEquals(oracleView.remainingLots(), productionOrder.remainingLots());
            assertEquals(oracleView.status(), productionOrder.status().name());
        }
    }

    private static void assertMoney(Map<String, Object> fixture, Run run) {
        Map<String, Object> expected = Json.asObject(fixture.get("expected"));
        Map<String, Object> reference = Json.asObject(fixture.get("reference_data"));
        String buyerId = Json.asString(reference.get("buyer_id"));
        long limit = Json.asLong(reference.get("buyer_limit_usd_cents"));
        long initial = Json.asLong(reference.getOrDefault("initial_buyer_turnover_usd_cents", 0L));
        TurnoverCalculator.Result result = TurnoverCalculator.compute(run.productionFills(),
                buyerId, Json.asString(fixture.get("session_id")), limit, 1L, initial);
        assertEquals(Json.asLong(expected.get("buyer_turnover_usd_cents")), result.turnoverUsdCents());
        assertEquals(Json.asLong(expected.get("utilization_bps")), result.utilizationBps());
        long expectedEighty = Json.asLong(expected.get("alerts_80"));
        long expectedHundred = Json.asLong(expected.get("alerts_100"));
        assertEquals(expectedEighty, result.alerts().stream().filter(alert -> alert.thresholdPercent() == 80).count());
        assertEquals(expectedHundred, result.alerts().stream().filter(alert -> alert.thresholdPercent() == 100).count());
    }

    private static void assertCanonicalAgreement(Run run) {
        assertEquals(run.oracle().canonicalDocument(), run.production().canonicalDocument(),
                "independent oracle and production book must serialize identically");
        assertEquals(run.oracle().bookHash(), run.production().bookHash());
    }

    @Test
    void twoFillFixtureMatchesGoldenOutputInMemory() throws Exception {
        Map<String, Object> fixture = loadFixture("two_fill.json");
        Run run = execute(fixture);
        assertExpectedFills(fixture, run);
        assertExpectedBook(fixture, run);
        assertMoney(fixture, run);
        assertCanonicalAgreement(run);
        Map<String, Object> expected = Json.asObject(fixture.get("expected"));
        if (expected.containsKey("book_hash")) {
            assertEquals(Json.asString(expected.get("book_hash")), run.production().bookHash());
        }
        assertEquals(400L, run.production().order("fx1/2").remainingLots());
        assertEquals(2, run.productionFills().size());
    }

    @Test
    void oneFillRegressionMatchesGoldenOutputInMemory() throws Exception {
        Map<String, Object> fixture = loadFixture("one_fill.json");
        Run run = execute(fixture);
        assertExpectedFills(fixture, run);
        assertExpectedBook(fixture, run);
        assertMoney(fixture, run);
        assertCanonicalAgreement(run);
        Map<String, Object> expected = Json.asObject(fixture.get("expected"));
        if (expected.containsKey("book_hash")) {
            assertEquals(Json.asString(expected.get("book_hash")), run.production().bookHash());
        }
        assertEquals(400L, run.production().order("fx2/1").remainingLots());
        assertEquals(1, run.productionFills().size());
    }
}
