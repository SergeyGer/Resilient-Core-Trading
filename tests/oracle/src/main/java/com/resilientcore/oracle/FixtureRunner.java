package com.resilientcore.oracle;

import com.resilientcore.domain.Json;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Reference runner: executes a fixture command list through the independent oracle and writes the
 * expected output as JSON. Used by the failure-matrix driver for cases that are not golden
 * fixtures; the oracle shares no matching or aggregation code with the engine.
 *
 * <p>Usage: {@code java -jar resilient-oracle.jar --fixture <fixture.json> --out <expected.json>}</p>
 */
public final class FixtureRunner {
    private FixtureRunner() {
    }

    public static void main(String[] args) throws IOException {
        Path fixturePath = null;
        Path outPath = null;
        for (int index = 0; index < args.length; index++) {
            switch (args[index]) {
                case "--fixture" -> fixturePath = Path.of(args[++index]);
                case "--out" -> outPath = Path.of(args[++index]);
                default -> throw new IllegalArgumentException("unexpected argument: " + args[index]);
            }
        }
        if (fixturePath == null || outPath == null) {
            System.err.println("usage: --fixture <fixture.json> --out <expected.json>");
            System.exit(2);
        }
        Map<String, Object> fixture = Json.asObject(Json.parse(Files.readString(fixturePath)));
        Map<String, Object> expected = run(fixture);
        Files.writeString(outPath, Json.write(expected) + "\n");
        System.out.println(Json.write(expected));
    }

    /** Executes the fixture commands and returns the expected economic output. */
    public static Map<String, Object> run(Map<String, Object> fixture) {
        String bookId = Json.asString(fixture.get("book_id"));
        String sessionId = Json.asString(fixture.get("session_id"));
        ReferenceMatcher oracle = new ReferenceMatcher(bookId, sessionId);
        List<Map<String, Object>> fills = new ArrayList<>();
        List<String> executionOrder = new ArrayList<>();
        for (Object item : Json.asList(fixture.get("commands"))) {
            Map<String, Object> command = Json.asObject(item);
            long sequence = Json.asLong(command.get("command_seq"));
            String operation = Json.asString(command.get("operation"));
            String clientId = Json.asString(command.get("client_id"));
            if ("PlaceLimit".equals(operation)) {
                ReferenceMatcher.PlaceOutcome outcome = oracle.place(sequence, clientId,
                        Json.asString(command.get("side")),
                        Json.asLong(command.get("price_ticks")),
                        Json.asLong(command.get("quantity_lots")));
                for (ReferenceMatcher.OracleFill fill : outcome.fills()) {
                    Map<String, Object> value = new LinkedHashMap<>();
                    value.put("execution_id", fill.executionId());
                    value.put("order_id", fill.takerOrderId());
                    value.put("maker_order_id", fill.makerOrderId());
                    value.put("buyer", fill.buyer());
                    value.put("seller", fill.seller());
                    value.put("price_ticks", fill.priceTicks());
                    value.put("quantity_lots", fill.quantityLots());
                    value.put("fill_ordinal", fill.ordinal());
                    value.put("command_sequence", sequence);
                    fills.add(value);
                    executionOrder.add(fill.executionId());
                }
            } else if ("CancelOrder".equals(operation)) {
                oracle.cancel(sequence, clientId, Json.asString(command.get("order_id")));
            } else {
                throw new IllegalArgumentException("unsupported operation: " + operation);
            }
        }
        List<Map<String, Object>> orders = new ArrayList<>();
        for (ReferenceMatcher.OrderView view : oracle.orderViews()) {
            Map<String, Object> order = new LinkedHashMap<>();
            order.put("order_id", view.orderId());
            order.put("account", view.account());
            order.put("side", view.side());
            order.put("price_ticks", view.priceTicks());
            order.put("quantity_lots", view.quantityLots());
            order.put("executed_lots", view.executedLots());
            order.put("cancelled_lots", view.cancelledLots());
            order.put("remaining_lots", view.remainingLots());
            order.put("status", view.status());
            order.put("sequence", view.sequence());
            orders.add(order);
        }
        Map<String, Object> expected = new LinkedHashMap<>();
        expected.put("oracle_schema_version", 1);
        expected.put("fixture_id", Json.stringOrNull(fixture.get("fixture_id")));
        expected.put("book_id", bookId);
        expected.put("session_id", sessionId);
        expected.put("fills", fills);
        Map<String, Object> book = new LinkedHashMap<>();
        book.put("orders", orders);
        book.put("book_hash", oracle.bookHash());
        book.put("canonical_document", oracle.canonicalDocument());
        expected.put("book", book);
        Map<String, Object> reference = Json.asObject(fixture.get("reference_data"));
        if (reference != null && reference.get("buyer_id") != null) {
            expected.put("turnover", turnover(fills, Json.asString(reference.get("buyer_id")), sessionId,
                    Json.asLong(reference.get("buyer_limit_usd_cents")),
                    Json.asLong(reference.getOrDefault("initial_buyer_turnover_usd_cents", 0L))));
        }
        return expected;
    }

    /** Independent turnover and threshold calculation over canonical executions. */
    private static Map<String, Object> turnover(List<Map<String, Object>> fills, String buyerId,
                                                String sessionId, long limitUsdCents, long initialTurnover) {
        long turnover = initialTurnover;
        List<Map<String, Object>> alerts = new ArrayList<>();
        Map<String, Boolean> seen = new LinkedHashMap<>();
        for (Map<String, Object> fill : fills) {
            if (!buyerId.equals(Json.asString(fill.get("buyer")))) {
                continue;
            }
            long previous = turnover;
            long contribution = Json.asLong(fill.get("price_ticks")) * Json.asLong(fill.get("quantity_lots"));
            turnover += contribution;
            for (long threshold : new long[] {80L, 100L}) {
                String key = threshold + ":" + buyerId;
                if (seen.containsKey(key)) {
                    continue;
                }
                if (100L * previous < threshold * limitUsdCents && 100L * turnover >= threshold * limitUsdCents) {
                    Map<String, Object> alert = new LinkedHashMap<>();
                    alert.put("buyer_id", buyerId);
                    alert.put("session_id", sessionId);
                    alert.put("threshold_percent", threshold);
                    alert.put("turnover_usd_cents", turnover);
                    alert.put("limit_usd_cents", limitUsdCents);
                    alert.put("limit_version", 1);
                    alert.put("trigger_execution_id", Json.asString(fill.get("execution_id")));
                    alert.put("command_sequence", Json.asLong(fill.get("command_sequence")));
                    alerts.add(alert);
                    seen.put(key, true);
                }
            }
        }
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("buyer_id", buyerId);
        result.put("turnover_usd_cents", turnover);
        result.put("limit_usd_cents", limitUsdCents);
        result.put("utilization_bps", limitUsdCents <= 0 ? 0L : (turnover * 10_000L) / limitUsdCents);
        result.put("alerts", alerts);
        return result;
    }
}
