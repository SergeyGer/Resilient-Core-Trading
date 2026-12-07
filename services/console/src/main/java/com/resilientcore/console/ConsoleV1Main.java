package com.resilientcore.console;

import com.resilientcore.domain.Json;
import com.resilientcore.engine.EngineConfig;
import com.resilientcore.engine.JournalEngine;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.Executors;

/**
 * v1.0 operator console.
 *
 * <p>One screen shows the pinned order, the two individual fills, the journal receipts, the
 * analytics projection read from ClickHouse, the threshold alerts, the raw-delivery versus
 * unique-fill counters, the active writer and epoch, and the latest verification verdict. Local
 * control endpoints start the acceptance fixture, repeat a fill, stop the primary process and run
 * the failure matrix; the UI documents the remaining command-line controls.</p>
 */
public final class ConsoleV1Main {
    private static final HttpClient HTTP = HttpClient.newBuilder()
            .connectTimeout(java.time.Duration.ofSeconds(3)).build();

    private final String bookId;
    private final String sessionId;
    private final String buyerId;
    private final int port;
    private final String clickhouseUrl;
    private final String relayStatusUrl;
    private final String streamsStatusUrl;
    private final String connectUrl;
    private final Path projectRoot;
    private final EngineConfig engineConfig;
    private final Path incidentReplayPath;
    private final boolean readOnlyReplay;
    private final boolean recordingLayout;

    private ConsoleV1Main(Map<String, String> options) {
        this.projectRoot = Path.of(System.getProperty("user.dir"));
        this.bookId = options.getOrDefault("book", "EURUSD");
        this.sessionId = options.getOrDefault("session", "fx1");
        this.buyerId = options.getOrDefault("buyer", "B");
        this.port = Integer.parseInt(options.getOrDefault("port", "18080"));
        this.clickhouseUrl = options.getOrDefault("clickhouse", "http://127.0.0.1:8123");
        this.relayStatusUrl = options.getOrDefault("relay-status", "http://127.0.0.1:7301/status");
        this.streamsStatusUrl = options.getOrDefault("streams-status", "http://127.0.0.1:7302/status");
        this.connectUrl = options.getOrDefault("connect", "http://127.0.0.1:18083");
        this.incidentReplayPath = projectRoot.resolve(options.getOrDefault(
                "incident-replay", "deploy/demo/operator-replay.json"));
        this.readOnlyReplay = Boolean.parseBoolean(
                options.getOrDefault("read-only-replay", "false"));
        this.recordingLayout = Boolean.parseBoolean(
                options.getOrDefault("recording-layout", "false"));
        EngineConfig base = EngineConfig.fromEnvironment();
        this.engineConfig = base.withNamespace(bookId, sessionId);
    }

    public static void main(String[] args) throws IOException {
        Map<String, String> options = new LinkedHashMap<>();
        for (int index = 0; index < args.length; index++) {
            if (args[index].startsWith("--")) {
                String name = args[index].substring(2);
                options.put(name, index + 1 < args.length ? args[++index] : "true");
            }
        }
        new ConsoleV1Main(options).start();
    }

    private void start() throws IOException {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", port), 32);
        server.createContext("/", exchange -> respond(exchange, "text/html; charset=utf-8", page()));
        server.createContext("/api/state", exchange -> respond(exchange, "application/json",
                Json.write(state()) + "\n"));
        server.createContext("/api/control/repeat-fill", exchange -> control(exchange,
                "repeat-fill"));
        server.createContext("/api/control/run-fixture", exchange -> control(exchange,
                "run-fixture"));
        server.createContext("/api/control/run-failure-matrix", exchange -> control(exchange,
                "run-failure-matrix"));
        server.createContext("/api/control/stop-primary", exchange -> control(exchange,
                "stop-primary"));
        server.createContext("/api/control/arm-lost-reply", exchange -> control(exchange,
                "arm-lost-reply"));
        server.createContext("/api/incident", exchange -> respond(exchange, "application/json",
                incidentJson()));
        server.createContext("/health", exchange -> respond(exchange, "application/json",
                "{\"status\":\"ok\"}\n"));
        server.setExecutor(Executors.newFixedThreadPool(6));
        server.start();
        Map<String, Object> startup = Json.object();
        startup.put("event", "console_v1_started");
        startup.put("url", "http://127.0.0.1:" + port + "/");
        startup.put("book_id", bookId);
        startup.put("session_id", sessionId);
        System.out.println(Json.write(startup));
        System.out.flush();
    }

    // ---------------------------------------------------------------- state

    private Map<String, Object> state() {
        Map<String, Object> state = Json.object();
        state.put("book_id", bookId);
        state.put("session_id", sessionId);
        state.put("buyer_id", buyerId);
        try (JournalEngine engine = JournalEngine.openEngine(engineConfig)) {
            Map<String, Object> journal = engine.viewState(buyerId);
            state.put("journal", journal);
            state.put("leadership", engine.leadershipSnapshot());
        } catch (RuntimeException failure) {
            state.put("journal", Map.of("error", String.valueOf(failure.getMessage())));
        }
        state.put("clickhouse", clickhouseState());
        state.put("relay", fetchJson(relayStatusUrl));
        state.put("streams", fetchJson(streamsStatusUrl));
        state.put("connector", fetchJson(connectUrl + "/connectors/analytics-sink/status"));
        state.put("sentinel", fetchJson("http://127.0.0.1:7401/status"));
        state.put("evidence", evidence());
        return state;
    }

    private Map<String, Object> clickhouseState() {
        Map<String, Object> state = Json.object();
        try {
            String session = sessionId.replace("'", "");
            state.put("canonical", rows("SELECT execution_id, order_id, maker_order_id, buyer_id, "
                    + "seller_id, price_ticks, quantity_lots, notional_usd_cents FROM "
                    + "rct.executions_canonical FINAL WHERE session_id = '" + session + "' "
                    + "ORDER BY execution_id"));
            state.put("raw_deliveries", scalar("SELECT count() FROM rct.executions_raw "
                    + "WHERE session_id = '" + session + "'"));
            state.put("raw_unique", scalar("SELECT count(DISTINCT execution_id) FROM "
                    + "rct.executions_raw WHERE session_id = '" + session + "'"));
            state.put("turnover", rows("SELECT buyer_id, turnover_usd_cents, utilization_bps, "
                    + "limit_usd_cents, limit_version FROM rct.turnover FINAL WHERE session_id = '"
                    + session + "'"));
            state.put("alerts", rows("SELECT alert_id, threshold_percent, turnover_usd_cents, "
                    + "trigger_execution_id FROM rct.alerts FINAL WHERE session_id = '" + session
                    + "' ORDER BY threshold_percent"));
            state.put("integrity_alerts", rows("SELECT alert_id, execution_id FROM "
                    + "rct.integrity_alerts FINAL"));
            state.put("data_quality", rows("SELECT event_id, kind, detail FROM rct.data_quality FINAL "
                    + "WHERE session_id = '" + session + "'"));
            state.put("markers", rows("SELECT run_id, stage, marker_kind, unique_executions, "
                    + "duplicate_deliveries, integrity_conflicts FROM rct.run_markers ORDER BY "
                    + "emitted_at_epoch_ms DESC LIMIT 5"));
            state.put("journal_events", scalar("SELECT count() FROM rct.order_events "
                    + "WHERE session_id = '" + session + "'"));
        } catch (RuntimeException failure) {
            state.put("error", String.valueOf(failure.getMessage()));
        }
        return state;
    }

    private Map<String, Object> evidence() {
        Map<String, Object> evidence = Json.object();
        for (String name : List.of("latest-v1", "latest-v1-chaos", "latest-bench")) {
            Path directory = projectRoot.resolve("runs").resolve(name);
            if (!Files.isSymbolicLink(directory) && !Files.isDirectory(directory)) {
                continue;
            }
            String runId = name;
            try {
                runId = Files.readSymbolicLink(directory).toString();
            } catch (IOException ignored) {
                // Keep the symbolic name when it cannot be resolved.
            }
            Map<String, Object> entry = Json.object();
            entry.put("run_id", runId);
            Path runPath = projectRoot.resolve("runs").resolve(runId);
            for (String file : List.of("demo-v1-manifest.json", "chaos-v1-manifest.json",
                    "bench-manifest.json", "projection.json")) {
                Path candidate = runPath.resolve(file);
                if (!Files.exists(candidate)) {
                    continue;
                }
                try {
                    Map<String, Object> loaded = Json.asObject(Json.parse(Files.readString(candidate)));
                    if (loaded.containsKey("verdict")) {
                        entry.put("verdict", loaded.get("verdict"));
                    }
                    if (loaded.containsKey("checks")) {
                        long failed = Json.asList(loaded.get("checks")).stream()
                                .map(Json::asObject)
                                .filter(check -> "FAIL".equals(Json.stringOrNull(check.get("status"))))
                                .count();
                        entry.put("failed_checks", failed);
                    }
                } catch (IOException | RuntimeException ignored) {
                    // Evidence files are optional for the read model.
                }
            }
            entry.put("path", "runs/" + runId);
            evidence.put(name, entry);
        }
        return evidence;
    }

    // ---------------------------------------------------------------- controls

    private String incidentJson() {
        try {
            if (Files.exists(incidentReplayPath)) {
                String replay = Files.readString(incidentReplayPath).trim();
                if (replay.startsWith("{")) {
                    replay = "{\"server_read_only\":" + readOnlyReplay + "," + replay.substring(1);
                }
                return replay + "\n";
            }
        } catch (IOException ignored) {
            // Fall back to an explicit unavailable payload below.
        }
        return "{\"available\":false,\"server_read_only\":" + readOnlyReplay
                + ",\"detail\":\"no recorded operator incident\"}\n";
    }

    private void control(HttpExchange exchange, String action) throws IOException {
        if (readOnlyReplay) {
            byte[] payload = ("{\"started\":false,\"error\":\"read-only replay: "
                    + "mutations disabled\"}\n").getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().add("Content-Type", "application/json");
            exchange.getResponseHeaders().add("Cache-Control", "no-store");
            exchange.sendResponseHeaders(403, payload.length);
            try (OutputStream output = exchange.getResponseBody()) {
                output.write(payload);
            }
            return;
        }
        if (!"POST".equalsIgnoreCase(exchange.getRequestMethod())) {
            respond(exchange, "application/json", "{\"error\":\"POST required\"}\n");
            return;
        }
        Map<String, Object> result = Json.object();
        result.put("action", action);
        try {
            switch (action) {
                case "repeat-fill" -> {
                    Process process = startProcess(List.of("java", "-jar",
                            projectRoot.resolve("services/relay/target/resilient-relay.jar").toString(),
                            "republish-execution", "--execution-id", sessionId + "/3/2"));
                    result.put("started", true);
                    result.put("pid", process.pid());
                    result.put("detail", "repeated F2 at a new Kafka offset");
                }
                case "run-fixture" -> {
                    Process process = startProcess(List.of("python3",
                            projectRoot.resolve("scripts/demo_v1.py").toString()));
                    result.put("started", true);
                    result.put("pid", process.pid());
                    result.put("detail", "acceptance fixture started; refresh the evidence panel");
                }
                case "run-failure-matrix" -> {
                    Process process = startProcess(List.of("python3",
                            projectRoot.resolve("scripts/chaos_v1.py").toString()));
                    result.put("started", true);
                    result.put("pid", process.pid());
                    result.put("detail", "failure matrix F06-F09 started");
                }
                case "arm-lost-reply" -> {
                    Process process = startProcess(List.of("python3", projectRoot.resolve(
                            "scripts/v141_operator_incident.py").toString()));
                    result.put("started", true);
                    result.put("pid", process.pid());
                    result.put("detail", "local lost-reply incident armed for the selected buyer; "
                            + "the replay panel refreshes when the run completes");
                }
                case "stop-primary" -> {
                    try (JournalEngine engine = JournalEngine.openEngine(engineConfig)) {
                        Map<String, Object> snapshot = engine.leadershipSnapshot();
                        String owner = Json.stringOrNull(snapshot.get("owner"));
                        result.put("leader_owner", owner);
                        if (owner != null) {
                            Path pidFile = projectRoot.resolve("runs/v1-stack/pids").resolve(owner + ".pid");
                            if (Files.exists(pidFile)) {
                                long pid = Long.parseLong(Files.readString(pidFile).trim());
                                ProcessHandle.of(pid).ifPresent(ProcessHandle::destroyForcibly);
                                result.put("started", true);
                                result.put("detail", "killed the active writer " + owner
                                        + "; the standby promotes after the lease expires");
                            } else {
                                result.put("started", false);
                                result.put("detail", "no managed pid for " + owner);
                            }
                        }
                    }
                }
                default -> result.put("detail", "unknown control");
            }
        } catch (IOException | RuntimeException failure) {
            result.put("started", false);
            result.put("error", failure.getMessage());
        }
        respond(exchange, "application/json", Json.write(result) + "\n");
    }

    private Process startProcess(List<String> command) throws IOException {
        Path logDirectory = projectRoot.resolve("runs/v1-stack/logs");
        Files.createDirectories(logDirectory);
        ProcessBuilder builder = new ProcessBuilder(command);
        builder.directory(projectRoot.toFile());
        builder.redirectErrorStream(true);
        builder.redirectOutput(ProcessBuilder.Redirect.appendTo(
                logDirectory.resolve("console-control.log").toFile()));
        return builder.start();
    }

    // ---------------------------------------------------------------- http helpers

    private Map<String, Object> fetchJson(String url) {
        try {
            HttpRequest request = HttpRequest.newBuilder(URI.create(url))
                    .timeout(java.time.Duration.ofSeconds(2)).GET().build();
            HttpResponse<String> response = HTTP.send(request, HttpResponse.BodyHandlers.ofString());
            return Json.asObject(Json.parse(response.body()));
        } catch (IOException | InterruptedException | RuntimeException failure) {
            if (failure instanceof InterruptedException) {
                Thread.currentThread().interrupt();
            }
            Map<String, Object> error = Json.object();
            error.put("error", String.valueOf(failure.getMessage()));
            return error;
        }
    }

    private String clickhouse(String sql) {
        try {
            HttpRequest request = HttpRequest.newBuilder(URI.create(clickhouseUrl))
                    .timeout(java.time.Duration.ofSeconds(10))
                    .POST(HttpRequest.BodyPublishers.ofString(sql, StandardCharsets.UTF_8)).build();
            return HTTP.send(request, HttpResponse.BodyHandlers.ofString()).body();
        } catch (IOException | InterruptedException failure) {
            if (failure instanceof InterruptedException) {
                Thread.currentThread().interrupt();
            }
            throw new IllegalStateException("clickhouse query failed: " + failure.getMessage(), failure);
        }
    }

    private long scalar(String sql) {
        List<Map<String, Object>> rows = rows(sql);
        if (rows.isEmpty()) {
            return 0L;
        }
        Object first = rows.get(0).values().iterator().next();
        return first instanceof Number number ? number.longValue()
                : Long.parseLong(String.valueOf(first));
    }

    private List<Map<String, Object>> rows(String sql) {
        String body = clickhouse(sql + "\nFORMAT JSONEachRow").trim();
        List<Map<String, Object>> values = new ArrayList<>();
        if (body.isEmpty()) {
            return values;
        }
        for (String line : body.split("\n")) {
            if (!line.isBlank()) {
                values.add(Json.asObject(Json.parse(line)));
            }
        }
        return values;
    }

    private static void respond(HttpExchange exchange, String contentType, String body)
            throws IOException {
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().add("Content-Type", contentType);
        exchange.getResponseHeaders().add("Cache-Control", "no-store");
        exchange.sendResponseHeaders(200, bytes.length);
        try (OutputStream output = exchange.getResponseBody()) {
            output.write(bytes);
        }
    }

    // ---------------------------------------------------------------- page

    private String page() {
        return """
                <!doctype html>
                <html lang="en">
                <head>
                  <meta charset="utf-8">
                  <meta name="viewport" content="width=device-width, initial-scale=1">
                  <title>Resilient Core Trading - operator console</title>
                  <style>
                    :root { color-scheme: dark; --bg:#0d1117; --panel:#161b22; --line:#30363d;
                            --text:#e6edf3; --muted:#8b949e; --ok:#3fb950; --warn:#d29922;
                            --bad:#f85149; }
                    * { box-sizing:border-box; }
                    body { margin:0; background:var(--bg); color:var(--text);
                           font:13px/1.45 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; }
                    header { padding:12px 18px; border-bottom:1px solid var(--line);
                             display:flex; flex-wrap:wrap; gap:8px 20px; align-items:baseline; }
                    header h1 { font-size:15px; margin:0 10px 0 0; }
                    .pin { color:var(--muted); } .pin b { color:var(--text); }
                    main { padding:14px 18px; display:grid; gap:12px;
                           grid-template-columns: minmax(0,1.2fr) minmax(0,1fr); }
                    @media (max-width: 1000px) { main { grid-template-columns:1fr; } }
                    @media (max-width: 600px) {
                      main { padding:8px; gap:8px; }
                      header { padding:8px 10px; gap:4px 10px; }
                      section { padding:8px; }
                      .kv { flex-direction:column; gap:1px; }
                      .kv span:last-child { overflow-wrap:anywhere; }
                      .money { font-size:18px; }
                      th,td { padding:2px 4px; }
                    }
                    section { background:var(--panel); border:1px solid var(--line);
                              border-radius:8px; padding:10px 12px; }
                    section h2 { font-size:12px; margin:0 0 8px; color:var(--muted);
                                 text-transform:uppercase; letter-spacing:.08em; }
                    table { width:100%; border-collapse:collapse; }
                    th,td { text-align:left; padding:3px 8px; border-bottom:1px solid var(--line); }
                    th { color:var(--muted); font-weight:500; }
                    td.num,th.num { text-align:right; }
                    .money { font-size:22px; font-weight:600; }
                    .kv { display:flex; justify-content:space-between; padding:2px 0; gap:12px; }
                    .kv span:first-child { color:var(--muted); }
                    .good { color:var(--ok); } .warn { color:var(--warn); } .bad { color:var(--bad); }
                    .alert { border:1px solid var(--warn); border-radius:6px; padding:5px 8px; margin-top:6px; }
                    button { background:#21262d; color:var(--text); border:1px solid var(--line);
                             border-radius:6px; padding:5px 9px; margin:2px; cursor:pointer; }
                    button:hover { border-color:var(--muted); }
                    .hint { color:var(--muted); margin-top:6px; }
                    footer { padding:8px 18px 20px; color:var(--muted); }
                    .wide { grid-column: 1 / -1; }
                    code { background:#21262d; padding:1px 5px; border-radius:4px; }
                    .recording #incidentSection { min-height:calc(100vh - 96px); }
                    .recording header { position:sticky; top:0; z-index:5; background:var(--bg);
                                        border-bottom:1px solid var(--line); }
                    .recording main { display:block; padding:10px 14px; }
                    .recording section:not(#incidentSection) { display:none; }
                    .recording #incidentSection { font-size:14px; }
                    .recording .kv { padding:1px 0; }
                    .recording .recording-fills { width:100%; margin-top:8px; }
                    .recording .recording-fills th, .recording .recording-fills td { padding:2px 5px; }
                    .recording .verifier-row { display:flex; flex-wrap:wrap; gap:6px 18px;
                                               border-top:1px solid var(--line); padding:4px 0; }
                    .recording .verifier-ok { color:var(--ok); }
                    .recording .verifier-missing { color:var(--bad); }
                    @media (max-width: 1000px) {
                      .recording main { padding:8px; }
                      .recording #incidentSection { min-height:auto; }
                      .recording .recording-fills { font-size:12px; }
                    }
                  </style>
                </head>
                <body class="__BODY_CLASS__">
                <header>
                  <h1>Resilient Core Trading - operator console</h1>
                  <span class="pin">book <b id="book">-</b></span>
                  <span class="pin">session <b id="session">-</b></span>
                  <span class="pin">buyer <b id="buyer">-</b></span>
                  <span class="pin replayPin">mode <b id="replayMode">-</b></span>
                  <span class="pin replayPin">run <b id="replayRun">-</b></span>
                  <span class="pin replayPin">release <b id="replayRelease">-</b></span>
                  <span class="pin replayPin">sha <b id="replaySha">-</b></span>
                  <span class="pin livePin">writer <b id="writer">-</b></span>
                  <span class="pin livePin">epoch <b id="epoch">-</b></span>
                  <span class="pin livePin">seq <b id="sequence">-</b></span>
                  <span class="pin livePin">hash <b id="hash">-</b></span>
                </header>
                <main>
                  <section class="wide" id="incidentSection">
                    <h2>Selected-buyer incident replay <span id="incidentMode" class="hint"></span></h2>
                    <div class="kv"><span>run</span><span id="incidentRun">-</span></div>
                    <div class="kv"><span>buyer / command</span><span id="incidentPin">-</span></div>
                    <div class="kv"><span>original commit leader / epoch</span>
                      <span id="incidentOriginal">-</span></div>
                    <div class="kv"><span>current leader / epoch</span>
                      <span id="incidentCurrent">-</span></div>
                    <div class="kv"><span>order / execution IDs</span>
                      <span id="incidentOrder">-</span></div>
                    <div class="kv"><span>fills (maker)</span><span id="incidentFills">-</span></div>
                    <div class="kv"><span>S2 remainder</span><span id="incidentRemainder">-</span></div>
                    <div class="kv"><span>turnover / limit</span>
                      <span id="incidentTurnover">-</span></div>
                    <div class="kv"><span>post-trade warning</span>
                      <span id="incidentAlerts">-</span></div>
                    <div class="kv"><span>retry outcome</span><span id="incidentRetry">-</span></div>
                    <div class="kv"><span>run window (UTC)</span>
                      <span id="incidentWindow">-</span></div>
                    <div class="kv"><span>report freshness</span>
                      <span id="incidentFreshness">-</span></div>
                    <div class="kv"><span>historical latency reference</span>
                      <span id="incidentHistorical">-</span></div>
                    <div class="kv"><span>current verifiers</span>
                      <span id="incidentVerifiers">-</span></div>
                    <div class="kv"><span>same-run sign-off</span>
                      <span id="incidentSignoff">-</span></div>
                    <div id="incidentVerifierDetail"></div>
                    <table class="recording-fills"><thead><tr><th>execution</th><th>maker</th>
                      <th>seller</th><th class="num">lots</th><th class="num">notional</th>
                      </tr></thead><tbody id="incidentFillsTable"></tbody></table>
                    <div id="incidentTimeline"></div>
                    <p id="incidentRecovery" class="hint"></p>
                    <p class="hint">Read-only replay of a recorded local run. Server-side mutation
                      endpoints are disabled in this mode.</p>
                  </section>
                  <section>
                    <h2>Fills with counterparties and stable execution IDs</h2>
                    <table><thead><tr><th>execution</th><th>taker</th><th>maker</th>
                      <th>buyer</th><th>seller</th><th class="num">price</th>
                      <th class="num">lots</th><th class="num">USD cents</th></tr></thead>
                      <tbody id="fills"></tbody></table>
                    <p class="hint">Raw deliveries: <b id="raw">-</b>;
                       unique fills: <b id="unique">-</b>. A repeated delivery is counted and
                       suppressed; it never adds money.</p>
                  </section>
                  <section>
                    <h2>Buyer turnover and post-trade limit</h2>
                    <div class="kv"><span>turnover</span><span class="money" id="turnover">-</span></div>
                    <div class="kv"><span>limit</span><span id="limit">-</span></div>
                    <div class="kv"><span>utilization</span><span id="utilization">-</span></div>
                    <div class="kv"><span>limit version</span><span id="limitVersion">-</span></div>
                    <div id="alerts"></div>
                    <p class="hint">Thresholds are post-trade notifications; they do not block
                       execution and are emitted once per threshold.</p>
                  </section>
                  <section>
                    <h2>Book and journal receipts</h2>
                    <table><thead><tr><th>order</th><th>account</th><th>side</th>
                      <th class="num">price</th><th class="num">open</th><th>status</th>
                      </tr></thead><tbody id="orders"></tbody></table>
                    <p class="hint">Journal receipts: <b id="receipts">-</b>;
                       book hash <b id="bookHash">-</b>.</p>
                  </section>
                  <section>
                    <h2>Event delivery and integrity</h2>
                    <div class="kv"><span>relay backlog</span><span id="backlog">-</span></div>
                    <div class="kv"><span>streams state</span><span id="streams">-</span></div>
                    <div class="kv"><span>connector</span><span id="connector">-</span></div>
                    <div class="kv"><span>projected order events</span><span id="projected">-</span></div>
                    <div id="integrity"></div>
                    <div id="dataQuality"></div>
                    <p class="hint">Markers: <span id="markers">-</span></p>
                  </section>
                  <section>
                    <h2>ML Sentinel review signals</h2>
                    <div class="kv"><span>model</span><span id="sentinelEnabled">-</span></div>
                    <div class="kv"><span>model version</span><span id="sentinelModel">-</span></div>
                    <div class="kv"><span>feature version</span><span id="sentinelFeatures">-</span></div>
                    <div class="kv"><span>model alerts</span><span id="sentinelModelAlerts">-</span></div>
                    <div class="kv"><span>rule alerts</span><span id="sentinelRuleAlerts">-</span></div>
                    <div class="kv"><span>data-quality events</span><span id="sentinelDq">-</span></div>
                    <p class="hint">A model alert is a review signal; it never blocks execution or
                       post-trade notifications. When the model is disabled the rule baseline
                       continues to signal.</p>
                  </section>
                  <section class="wide">
                    <h2>Verification evidence</h2>
                    <div id="evidence"></div>
                  </section>
                  
                  <section class="wide">
                    <h2>Local fixture controls</h2>
                    <button onclick="control('run-fixture')">Run acceptance fixture</button>
                    <button onclick="control('arm-lost-reply')">Arm lost-reply retry</button>
                    <button onclick="control('repeat-fill')">Repeat F2 at a new offset</button>
                    <button onclick="control('stop-primary')">Stop the active writer</button>
                    <button onclick="control('run-failure-matrix')">Run failure matrix F06-F09</button>
                    <label class="hint">load profile
                      <select id="loadProfile">
                        <option value="low">low</option>
                        <option value="normal" selected>normal</option>
                        <option value="burst">burst</option>
                      </select>
                    </label>
                    <span id="controlResult" class="hint"></span>
                    <p class="hint">Load and reply-loss controls: <code>make bench-v1</code> and
                       <code>make demo-recovery</code>; all controls are synthetic and loopback-only.</p>
                  </section>
                </main>
                <footer>Read-only view of committed journal and analytical evidence; controls are
                  restricted to loopback and synthetic local data.</footer>
                <script>
                  const recordingLayout = __RECORDING_LAYOUT__;
                  const fmtCents = c => c === null || c === undefined ? "-" :
                    "USD " + (c/100).toLocaleString("en-US", {minimumFractionDigits:2, maximumFractionDigits:2});
                  const fmtTicks = t => t === null || t === undefined ? "-" : (t/10000).toFixed(4);
                  const esc = v => String(v ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;");
                  const el = id => document.getElementById(id);
                  async function refresh() {
                    try {
                      const state = await (await fetch("/api/state", {cache:"no-store"})).json();
                      const journal = state.journal || {};
                      const ch = state.clickhouse || {};
                      const leadership = state.leadership || {};
                      el("book").textContent = state.book_id;
                      el("session").textContent = state.session_id;
                      el("buyer").textContent = state.buyer_id;
                      el("writer").textContent = leadership.owner ?? "-";
                      el("epoch").textContent = leadership.epoch ?? "-";
                      el("sequence").textContent = leadership.last_sequence ?? "-";
                      el("hash").textContent = (leadership.last_book_hash || "").slice(0,16) + "...";
                      el("bookHash").textContent = (journal.book_hash || "").slice(0,16) + "...";
                      el("receipts").textContent = (journal.receipts || []).length;
                      el("raw").textContent = ch.raw_deliveries ?? "-";
                      el("unique").textContent = ch.raw_unique ?? "-";
                      el("fills").innerHTML = (ch.canonical || []).map(f =>
                        "<tr><td>"+esc(f.execution_id)+"</td><td>"+esc(f.order_id)+"</td><td>"+
                        esc(f.maker_order_id)+"</td><td>"+esc(f.buyer_id)+"</td><td>"+
                        esc(f.seller_id)+"</td><td class='num'>"+fmtTicks(f.price_ticks)+
                        "</td><td class='num'>"+esc(f.quantity_lots)+"</td><td class='num'>"+
                        esc(f.notional_usd_cents)+"</td></tr>").join("") ||
                        "<tr><td colspan='8'>no canonical fills yet</td></tr>";
                      el("orders").innerHTML = (journal.orders || []).map(o =>
                        "<tr><td>"+esc(o.order_id)+"</td><td>"+esc(o.account)+"</td><td>"+
                        esc(o.side)+"</td><td class='num'>"+fmtTicks(o.price_ticks)+
                        "</td><td class='num'>"+esc(o.remaining_lots)+"</td><td>"+
                        esc(o.status)+"</td></tr>").join("") ||
                        "<tr><td colspan='6'>empty book</td></tr>";
                      const turnover = (ch.turnover || [])[0] || {};
                      el("turnover").textContent = fmtCents(turnover.turnover_usd_cents);
                      el("limit").textContent = fmtCents(turnover.limit_usd_cents);
                      el("utilization").textContent = turnover.utilization_bps === undefined ? "-" :
                        (turnover.utilization_bps/100).toFixed(2) + "%";
                      el("limitVersion").textContent = turnover.limit_version ?? "-";
                      el("alerts").innerHTML = (ch.alerts || []).map(a =>
                        "<div class='alert'>threshold "+esc(a.threshold_percent)+"% at "+
                        esc(a.trigger_execution_id)+" ("+fmtCents(a.turnover_usd_cents)+")</div>")
                        .join("");
                      el("integrity").innerHTML = (ch.integrity_alerts || []).length ?
                        "<div class='alert bad'>"+ch.integrity_alerts.length+
                        " integrity conflict(s) block certification</div>" : "";
                      el("dataQuality").innerHTML = (ch.data_quality || []).length ?
                        "<div class='alert'>"+ch.data_quality.length+
                        " data-quality event(s): "+esc(ch.data_quality[0].detail)+"</div>" : "";
                      el("backlog").textContent = (state.relay || {}).backlog_rows ?? "-";
                      el("streams").textContent = (state.streams || {}).state ?? "-";
                      const connector = state.connector || {};
                      el("connector").textContent = (connector.connector || {}).state ?? "-";
                      el("projected").textContent = ch.journal_events ?? "-";
                      el("markers").textContent = (ch.markers || []).map(m =>
                        m.run_id+"/"+m.stage).join(", ") || "none";
                      const sentinel = state.sentinel || {};
                      const sentinelStats = sentinel.stats || {};
                      el("sentinelEnabled").textContent = sentinelStats.model_enabled === undefined
                        ? "-" : (sentinelStats.model_enabled ? "enabled" : "disabled (rule baseline)");
                      el("sentinelModel").textContent = sentinel.model_version ?? "-";
                      el("sentinelFeatures").textContent = sentinel.feature_version ?? "-";
                      el("sentinelModelAlerts").textContent = sentinelStats.model_alerts ?? "-";
                      el("sentinelRuleAlerts").textContent = sentinelStats.rule_alerts ?? "-";
                      el("sentinelDq").textContent = sentinelStats.data_quality_events ?? "-";
                      el("evidence").innerHTML = Object.entries(state.evidence || {}).map(([name, e]) =>
                        "<div class='kv'><span>"+esc(name)+"</span><span>"+esc(e.run_id)+
                        " - verdict <b>"+esc(e.verdict ?? "n/a")+"</b>"+
                        (e.failed_checks ? " ("+e.failed_checks+" failed checks)" : "")+
                        " - <code>"+esc(e.path)+"</code></span></div>").join("") ||
                        "<div class='hint'>no run evidence yet</div>";
                    } catch (error) {
                      el("streams").textContent = "stale";
                    }
                  }
                  let incidentReadOnly = false;
                  async function loadIncident() {
                    try {
                      const incident = await (await fetch("/api/incident", {cache:"no-store"})).json();
                      if (incident.available === false) {
                        el("incidentMode").textContent = "replay unavailable";
                        el("incidentRecovery").textContent = "Recorded evidence unavailable. Start the " +
                          "console with --incident-replay <file> in read-only mode, or use live local " +
                          "mode to run the fixture.";
                        document.querySelectorAll("main > section").forEach(section => {
                          if (section.id !== "incidentSection") section.style.display = "none";
                        });
                        return;
                      }
                      incidentReadOnly = Boolean(incident.server_read_only);
                      el("incidentMode").textContent = incidentReadOnly ? "read-only replay"
                        : "live local mode + recorded replay";
                      el("incidentRun").textContent = incident.run_id || "-";
                      el("replayMode").textContent = incidentReadOnly ? "read-only" : "live";
                      el("replayRun").textContent = incident.run_id || "-";
                      el("replayRelease").textContent = incident.recording_version || "v1.4.2";
                      el("replaySha").textContent = (incident.candidate_sha || "-").slice(0, 12);
                      el("book").textContent = "EURUSD";
                      el("session").textContent = incident.session_id || "-";
                      el("buyer").textContent = incident.buyer_id || "-";
                      el("incidentPin").textContent = (incident.buyer_id || "-") + " / " +
                        (incident.command_id || "-");
                      el("incidentOriginal").textContent = (incident.original_leader || "-") +
                        " / " + (incident.original_epoch ?? "-");
                      el("incidentCurrent").textContent = (incident.current_leader || "-") + " / " +
                        (incident.current_epoch ?? "-");
                      el("incidentOrder").textContent = (incident.order_id || "-") + " / " +
                        (incident.execution_ids || []).join(", ");
                      el("incidentFills").textContent = (incident.fills || []).map(f =>
                        f.execution_id + " " + f.seller_id + " " + f.maker_order_id).join("; ");
                      el("incidentRemainder").textContent = (incident.s2_remaining_lots ?? "-") + " lots";
                      el("incidentTurnover").textContent = fmtCents(incident.turnover_usd_cents) +
                        " / " + fmtCents(incident.limit_usd_cents) + " (" +
                        ((incident.utilization_bps || 0)/100).toFixed(2) + "%)";
                      const thresholds = incident.thresholds || [];
                      el("incidentAlerts").textContent = thresholds.length ?
                        thresholds.map(t => t + "% warning" + (incident.alert_trigger_execution_id ?
                          " at " + incident.alert_trigger_execution_id : "")).join(", ") +
                          " (no 100% breach)" : "none";
                      const retry = incident.retry || {};
                      el("incidentRetry").textContent = (retry.outcome || "-") + " -> " +
                        (retry.business_outcome || "-") + " (retry=" + retry.retry + ")";
                      const utc = ms => ms === null || ms === undefined ? "-" :
                        new Date(ms).toISOString().replace("T"," ").replace(".000Z","Z");
                      el("incidentWindow").textContent =
                        utc(incident.window_start_epoch_ms) + " -> " +
                        utc(incident.window_end_epoch_ms) + " (" +
                        (incident.window_timezone || "UTC") + ")";
                      const freshness = incident.report_freshness || {};
                      el("incidentFreshness").textContent = freshness.status ?
                        freshness.status + (freshness.reason ? " — " + freshness.reason : "") :
                        ((freshness.value_ms ?? "-") + " ms (historical)");
                      const historical = freshness.historical_reference ||
                        (freshness.value_ms ? freshness : null);
                      el("incidentHistorical").textContent = historical ?
                        (historical.value_ms ?? "-") + " ms — " + (historical.source || "-") +
                        " (" + (historical.scope || "historical reference") + ")" : "Unavailable";
                      const verifierLabel = v => {
                        if (!v || (v.status && v.status !== "available") ||
                            (!v.verdict && !v.status)) return "Unavailable";
                        return (v.verdict || "Unavailable") + (v.run_id ? " (run " + v.run_id + ")" : "");
                      };
                      const verifiers = incident.verifiers || {};
                      const core = verifiers.core || {};
                      const analytics = verifiers.analytics || {};
                      const coreOk = core.verdict === "PASS" && (!core.status || core.status === "available");
                      const analyticsOk = analytics.verdict === "PASS" &&
                        (!analytics.status || analytics.status === "available");
                      el("incidentVerifiers").textContent =
                        "core " + verifierLabel(core) + "; analytics " + verifierLabel(analytics);
                      const signoff = incident.signoff || {};
                      const signoffOk = Boolean(signoff.enabled) && coreOk && analyticsOk;
                      el("incidentSignoff").textContent = signoffOk ?
                        "enabled — both current-run verifiers PASS" :
                        "disabled — " + (signoff.reason || "current-run verifier unavailable");
                      el("incidentVerifierDetail").innerHTML = ["core","analytics"].map(kind => {
                        const item = verifiers[kind] || {};
                        const ok = item.verdict === "PASS" &&
                          (!item.status || item.status === "available");
                        return "<div class='verifier-row'><b>" + kind + "</b><span class='" +
                          (ok ? "verifier-ok" : "verifier-missing") + "'>" +
                          esc(verifierLabel(item)) + "</span><span>run " +
                          esc(item.run_id || "-") + "</span><span>sha " +
                          esc((item.candidate_sha || "-").slice(0,12)) + "</span><span>evidence " +
                          esc((item.evidence_sha256 || "-").slice(0,16)) + "</span></div>";
                      }).join("");
                      el("incidentFillsTable").innerHTML = (incident.fills || []).map(f =>
                        "<tr><td>"+esc(f.execution_id)+"</td><td>"+esc(f.maker_order_id || "-")+
                        "</td><td>"+esc(f.seller_id || "-")+"</td><td class='num'>"+
                        esc(f.quantity_lots ?? "-")+"</td><td class='num'>"+
                        esc(fmtCents(f.notional_usd_cents))+"</td></tr>").join("");
                      const sequence = incident.event_sequence || [];
                      el("incidentTimeline").innerHTML = (sequence.length ? sequence : incident.timeline || []).map(item =>
                        "<div class='kv'><span>"+esc(item.kind || item.at || "")+
                        (item.at_epoch_ms ? " @ " + utc(item.at_epoch_ms) : "")+
                        "</span><span>"+esc(item.detail)+"</span></div>").join("");
                      el("incidentRecovery").textContent = incidentReadOnly ?
                        (signoffOk ?
                          "Public replay mode: server-side mutations are disabled; recorded same-run evidence is complete." :
                          "Public replay mode: server-side mutations are disabled; current-run evidence is incomplete, so same-run sign-off is disabled.") :
                        "";
                      if (incidentReadOnly) {
                        // The public replay page exposes only the recorded run, never studio state.
                        document.querySelectorAll("main > section").forEach(section => {
                          if (section.id !== "incidentSection") section.style.display = "none";
                        });
                        document.querySelectorAll("header .livePin, header .pin").forEach(pin => {
                          if (pin.classList.contains("livePin")) pin.style.display = "none";
                        });
                        document.querySelectorAll("section button, #loadProfile").forEach(button => {
                          button.disabled = true;
                          button.title = "read-only replay";
                        });
                      }
                      if (recordingLayout) {
                        document.body.classList.add("recording");
                      }
                    } catch (error) {
                      el("incidentMode").textContent = "replay unavailable";
                      el("incidentRecovery").textContent =
                        "Recorded evidence could not be read. Check --incident-replay and restart.";
                    }
                  }
                  async function control(action) {
                    el("controlResult").textContent = "starting " + action + "...";
                    try {
                      const response = await (await fetch("/api/control/" + action, {method:"POST"})).json();
                      el("controlResult").textContent = JSON.stringify(response);
                      setTimeout(refresh, 1500);
                    } catch (error) {
                      el("controlResult").textContent = "control failed: " + error;
                    }
                  }
                  refresh();
                  loadIncident();
                  setInterval(refresh, 2000);
                </script>
                </body>
                </html>
                """.replace("__BODY_CLASS__", recordingLayout ? "recording" : "")
                   .replace("__RECORDING_LAYOUT__", Boolean.toString(recordingLayout));
    }
}
