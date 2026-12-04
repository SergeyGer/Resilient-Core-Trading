package com.resilientcore.engine.cli;

import com.resilientcore.domain.CancelOrderCommand;
import com.resilientcore.domain.Command;
import com.resilientcore.domain.Json;
import com.resilientcore.domain.PlaceLimitCommand;
import com.resilientcore.domain.Side;
import com.resilientcore.domain.Units;
import com.resilientcore.domain.Version;
import com.resilientcore.engine.EngineConfig;
import com.resilientcore.engine.EngineException;
import com.resilientcore.engine.FaultBarrier;
import com.resilientcore.engine.JournalEngine;
import com.resilientcore.engine.ReplayBlockedException;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Command-line entry point for the single-writer engine and its evidence export. */
public final class Main {
    private Main() {
    }

    public static void main(String[] args) {
        int exitCode;
        try {
            exitCode = execute(args);
        } catch (ReplayBlockedException blocked) {
            System.err.println(Json.write(error("REPLAY_BLOCKED", blocked.getMessage(),
                    blocked.firstFailingSequence())));
            exitCode = 2;
        } catch (EngineException exception) {
            System.err.println(Json.write(error("ENGINE_ERROR", exception.getMessage(), null)));
            exitCode = 1;
        } catch (IllegalArgumentException | IOException exception) {
            System.err.println(Json.write(error("INVALID_ARGUMENT", exception.getMessage(), null)));
            exitCode = 1;
        }
        System.exit(exitCode);
    }

    private static int execute(String[] args) throws IOException {
        if (args.length == 0) {
            System.out.println(usage());
            return 1;
        }
        String commandName = args[0];
        Options options = Options.parse(args, 1);
        EngineConfig base = EngineConfig.fromEnvironment();
        return switch (commandName) {
            case "version" -> {
                Map<String, Object> body = Json.object();
                body.put("version", Version.VERSION);
                body.put("fault_barrier_armed", FaultBarrier.fromEnvironment().armedBarrier());
                System.out.println(Json.write(body));
                yield 0;
            }
            case "migrate" -> {
                JournalEngine.migrateSchema(base);
                System.out.println(Json.write(message("schema_migrated")));
                yield 0;
            }
            case "place" -> runPlace(options, base);
            case "cancel" -> runCancel(options, base);
            case "get-command" -> runGetCommand(options, base);
            case "get-order" -> runGetOrder(options, base);
            case "script" -> runScript(options, base);
            case "snapshot" -> runSnapshot(options, base);
            case "replay" -> runReplay(options, base);
            case "export" -> runExport(options, base);
            case "seed" -> runSeed(options, base);
            case "reset" -> runReset(options, base);
            case "view" -> runView(options, base);
            case "leadership" -> runLeadership(options, base);
            case "identity-report" -> runIdentityReport(options, base);
            default -> {
                System.err.println(Json.write(error("UNKNOWN_COMMAND", commandName, null)));
                System.out.println(usage());
                yield 1;
            }
        };
    }

    private static int runPlace(Options options, EngineConfig base) {
        EngineConfig config = namespace(options, base);
        String client = options.require("client");
        String commandId = options.require("command-id");
        Side side = parseSide(options.require("side"));
        long priceTicks = parseTicks(options.require("price-ticks"), "INVALID_PRICE_TICKS");
        long lots = parseTicks(options.require("lots"), "INVALID_QUANTITY_LOTS");
        PlaceLimitCommand command = new PlaceLimitCommand(config.bookId(), config.sessionId(), client, commandId,
                side, priceTicks, lots);
        try (JournalEngine engine = JournalEngine.openEngine(config)) {
            System.out.println(Json.write(engine.submit(command)));
        }
        return 0;
    }

    private static int runCancel(Options options, EngineConfig base) {
        EngineConfig config = namespace(options, base);
        CancelOrderCommand command = new CancelOrderCommand(config.bookId(), config.sessionId(),
                options.require("client"), options.require("command-id"), options.require("order-id"));
        try (JournalEngine engine = JournalEngine.openEngine(config)) {
            System.out.println(Json.write(engine.submit(command)));
        }
        return 0;
    }

    private static int runGetCommand(Options options, EngineConfig base) {
        EngineConfig config = namespace(options, base);
        try (JournalEngine engine = JournalEngine.openEngine(config)) {
            Map<String, Object> receipt = engine.getCommand(options.require("client"), options.require("command-id"));
            if (receipt == null) {
                Map<String, Object> missing = Json.object();
                missing.put("found", false);
                missing.put("command_id", options.require("command-id"));
                System.out.println(Json.write(missing));
            } else {
                System.out.println(Json.write(receipt));
            }
        }
        return 0;
    }

    private static int runGetOrder(Options options, EngineConfig base) {
        EngineConfig config = namespace(options, base);
        String role = options.get("role", "trader");
        try (JournalEngine engine = JournalEngine.openEngine(config)) {
            System.out.println(Json.write(engine.getOrder(options.require("client"),
                    options.require("order-id"), role)));
        }
        return 0;
    }

    private static int runScript(Options options, EngineConfig base) throws IOException {
        Path fixturePath = Path.of(options.require("fixture"));
        Map<String, Object> fixture = Json.asObject(Json.parse(Files.readString(fixturePath)));
        String fixtureId = Json.stringOrNull(fixture.get("fixture_id"));
        EngineConfig config = base.withNamespace(Json.asString(fixture.get("book_id")),
                Json.asString(fixture.get("session_id")));
        System.setProperty("fixture.id", fixtureId == null ? "unknown" : fixtureId);
        try (JournalEngine engine = JournalEngine.openEngine(config)) {
            if (!options.has("no-seed")) {
                engine.seed(fixturePath);
            }
            List<Object> commands = Json.asList(fixture.get("commands"));
            for (Object item : commands) {
                Map<String, Object> definition = Json.asObject(item);
                Command command = commandFromFixture(config, definition);
                Map<String, Object> receipt = engine.submit(command);
                System.out.println(Json.write(receipt));
                long fixtureSequence = Json.asLong(definition.get("command_seq"));
                long committedSequence = Json.asLong(receipt.get("command_seq"));
                if (committedSequence != fixtureSequence) {
                    throw new EngineException("committed sequence " + committedSequence
                            + " does not match fixture sequence " + fixtureSequence);
                }
            }
            String out = options.get("out", null);
            if (out != null) {
                Map<String, Object> manifest = exportWithFixtureId(engine, Path.of(out), fixtureId);
                System.out.println(Json.write(manifest));
            }
            System.out.flush();
        }
        return 0;
    }

    private static Map<String, Object> exportWithFixtureId(JournalEngine engine, Path out, String fixtureId)
            throws IOException {
        // The manifest reads the fixture identity from the environment contract; set it for this process.
        Map<String, Object> manifest = engine.export(out);
        if (fixtureId != null) {
            Map<String, Object> refreshed = Json.asObject(Json.parse(Files.readString(out.resolve("manifest.json"))));
            refreshed.put("fixture_id", fixtureId);
            Files.writeString(out.resolve("manifest.json"), Json.write(refreshed) + "\n");
            return refreshed;
        }
        return manifest;
    }

    private static Command commandFromFixture(EngineConfig config, Map<String, Object> definition) {
        String operation = Json.asString(definition.get("operation"));
        String client = Json.asString(definition.get("client_id"));
        String commandId = Json.asString(definition.get("command_id"));
        return switch (operation) {
            case "PlaceLimit" -> new PlaceLimitCommand(config.bookId(), config.sessionId(), client, commandId,
                    parseSide(Json.asString(definition.get("side"))),
                    Json.asLong(definition.get("price_ticks")),
                    Json.asLong(definition.get("quantity_lots")));
            case "CancelOrder" -> new CancelOrderCommand(config.bookId(), config.sessionId(), client, commandId,
                    Json.asString(definition.get("order_id")));
            default -> throw new EngineException("unsupported fixture operation: " + operation);
        };
    }

    private static int runSnapshot(Options options, EngineConfig base) {
        try (JournalEngine engine = JournalEngine.openEngine(namespace(options, base))) {
            System.out.println(Json.write(engine.snapshot()));
        }
        return 0;
    }

    private static int runReplay(Options options, EngineConfig base) {
        try (JournalEngine engine = JournalEngine.openEngine(namespace(options, base))) {
            Map<String, Object> report = engine.verifyReplay();
            System.out.println(Json.write(report));
            return "BLOCKED".equals(report.get("status")) ? 2 : 0;
        }
    }

    private static int runExport(Options options, EngineConfig base) throws IOException {
        try (JournalEngine engine = JournalEngine.openEngine(namespace(options, base))) {
            System.out.println(Json.write(engine.export(Path.of(options.require("out")))));
        }
        return 0;
    }

    private static int runSeed(Options options, EngineConfig base) {
        try (JournalEngine engine = JournalEngine.openEngine(namespace(options, base))) {
            System.out.println(Json.write(engine.seed(Path.of(options.require("fixture")))));
        }
        return 0;
    }

    private static int runReset(Options options, EngineConfig base) {
        try (JournalEngine engine = JournalEngine.openEngine(namespace(options, base))) {
            System.out.println(Json.write(engine.reset()));
        }
        return 0;
    }

    private static int runLeadership(Options options, EngineConfig base) {
        try (JournalEngine engine = JournalEngine.openEngine(namespace(options, base))) {
            System.out.println(Json.write(engine.leadershipSnapshot()));
        }
        return 0;
    }

    private static int runIdentityReport(Options options, EngineConfig base) {
        try (JournalEngine engine = JournalEngine.openEngine(namespace(options, base))) {
            System.out.println(Json.write(engine.identityDiagnostics()));
        }
        return 0;
    }

    private static int runView(Options options, EngineConfig base) {
        try (JournalEngine engine = JournalEngine.openEngine(namespace(options, base))) {
            System.out.println(Json.write(engine.recoverySummary()));
        }
        return 0;
    }

    private static EngineConfig namespace(Options options, EngineConfig base) {
        return base.withNamespace(options.get("book", base.bookId()), options.get("session", base.sessionId()));
    }

    private static Side parseSide(String value) {
        try {
            return Side.valueOf(value.trim().toUpperCase());
        } catch (IllegalArgumentException exception) {
            throw new IllegalArgumentException("INVALID_SIDE: " + value);
        }
    }

    private static long parseTicks(String value, String reason) {
        try {
            long parsed = Units.parseStrictLong(value.trim());
            if (parsed <= 0) {
                throw new NumberFormatException("non-positive");
            }
            return parsed;
        } catch (NumberFormatException exception) {
            throw new IllegalArgumentException(reason + ": " + value);
        }
    }

    private static Map<String, Object> message(String status) {
        Map<String, Object> body = Json.object();
        body.put("status", status);
        return body;
    }

    private static Map<String, Object> error(String code, String detail, Long sequence) {
        Map<String, Object> body = Json.object();
        body.put("outcome", "ERROR");
        body.put("error_code", code);
        body.put("detail", detail);
        if (sequence != null) {
            body.put("first_failing_sequence", sequence);
        }
        return body;
    }

    private static String usage() {
        return """
                Resilient Core Trading engine CLI

                Commands:
                  version
                  migrate
                  place      --client --command-id --side BUY|SELL --price-ticks --lots [--book --session]
                  cancel     --client --command-id --order-id [--book --session]
                  get-command --client --command-id [--book --session]
                  get-order  --client --order-id [--role trader|viewer|operator] [--book --session]
                  script     --fixture <fixture.json> [--out <run-dir>] [--no-seed]
                  snapshot   [--book --session]
                  replay     [--book --session]
                  export     --out <run-dir> [--book --session]
                  seed       --fixture <fixture.json> [--book --session]
                  reset      [--book --session]
                  view       [--book --session]
                  leadership [--book --session]
                  identity-report [--book --session]

                Fault barriers (test only): FAULT_BARRIER=before_commit|after_commit_before_reply,
                optional FAULT_BARRIER_SEQUENCE=<command sequence>, FAULT_MARKER_DIR=<dir>.
                Journal connection: JOURNAL_URL, JOURNAL_USER, JOURNAL_PASSWORD.
                """;
    }

    /** Minimal long-option parser: {@code --name value} and boolean {@code --flag}. */
    private static final class Options {
        private final Map<String, String> values = new LinkedHashMap<>();

        static Options parse(String[] args, int from) {
            Options options = new Options();
            for (int index = from; index < args.length; index++) {
                String token = args[index];
                if (!token.startsWith("--")) {
                    throw new IllegalArgumentException("unexpected argument: " + token);
                }
                String name = token.substring(2);
                if (index + 1 < args.length && !args[index + 1].startsWith("--")) {
                    options.values.put(name, args[++index]);
                } else {
                    options.values.put(name, "true");
                }
            }
            return options;
        }

        boolean has(String name) {
            return values.containsKey(name);
        }

        String get(String name, String fallback) {
            return values.getOrDefault(name, fallback);
        }

        String require(String name) {
            String value = values.get(name);
            if (value == null || value.isBlank() || "true".equals(value) && !name.equals("no-seed")) {
                throw new IllegalArgumentException("missing required option --" + name);
            }
            return value;
        }
    }
}
