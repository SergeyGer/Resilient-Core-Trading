package com.resilientcore.console;

import com.resilientcore.domain.Json;
import com.resilientcore.engine.EngineConfig;
import com.resilientcore.engine.JournalEngine;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Minimal v0.1 operator view.
 *
 * <p>The console renders the live journal: pinned booking context, orders, unique fills, receipts
 * and the buyer limit projection. The first public demo shows the money and the evidence on the
 * same screen. It is read-only and binds to loopback by default.</p>
 */
public final class Main {
    private Main() {
    }

    public static void main(String[] args) throws IOException {
        Map<String, String> options = parse(args);
        int port = Integer.parseInt(options.getOrDefault("port", "8080"));
        String book = options.getOrDefault("book", "EURUSD");
        String session = options.getOrDefault("session", "fx1");
        String buyer = options.getOrDefault("buyer", "B");
        EngineConfig config = EngineConfig.fromEnvironment().withNamespace(book, session);
        JournalEngine engine = JournalEngine.openEngine(config);

        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", port), 0);
        server.createContext("/", exchange -> respond(exchange, "text/html; charset=utf-8",
                page(book, session, buyer)));
        server.createContext("/api/state", exchange -> respond(exchange, "application/json",
                Json.write(engine.viewState(buyer)) + "\n"));
        server.createContext("/api/recovery", exchange -> respond(exchange, "application/json",
                Json.write(engine.recoverySummary()) + "\n"));
        server.createContext("/health", exchange -> respondJson(exchange, 200, "{\"status\":\"ok\"}\n"));
        server.start();

        Map<String, Object> startup = Json.object();
        startup.put("console_url", "http://127.0.0.1:" + port + "/");
        startup.put("book_id", book);
        startup.put("session_id", session);
        startup.put("buyer_id", buyer);
        startup.put("mode", "read-only");
        System.out.println(Json.write(startup));
        System.out.flush();
    }

    private static void respondJson(HttpExchange exchange, int status, String body) throws IOException {
        respond(exchange, status, "application/json", body);
    }

    private static void respond(HttpExchange exchange, String contentType, String body) throws IOException {
        respond(exchange, 200, contentType, body);
    }

    private static void respond(HttpExchange exchange, int status, String contentType, String body)
            throws IOException {
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().add("Content-Type", contentType);
        exchange.getResponseHeaders().add("Cache-Control", "no-store");
        exchange.sendResponseHeaders(status, bytes.length);
        try (OutputStream output = exchange.getResponseBody()) {
            output.write(bytes);
        }
    }

    private static Map<String, String> parse(String[] args) {
        Map<String, String> options = new LinkedHashMap<>();
        for (int index = 0; index < args.length; index++) {
            String token = args[index];
            if (!token.startsWith("--")) {
                throw new IllegalArgumentException("unexpected argument: " + token);
            }
            String name = token.substring(2);
            if (index + 1 < args.length && !args[index + 1].startsWith("--")) {
                options.put(name, args[++index]);
            } else {
                options.put(name, "true");
            }
        }
        return options;
    }

    private static String page(String book, String session, String buyer) {
        return """
                <!doctype html>
                <html lang="en">
                <head>
                  <meta charset="utf-8">
                  <meta name="viewport" content="width=device-width, initial-scale=1">
                  <title>Resilient Core Trading - operator view</title>
                  <style>
                    :root { color-scheme: dark; --bg:#0d1117; --panel:#161b22; --line:#30363d;
                            --text:#e6edf3; --muted:#8b949e; --ok:#3fb950; --warn:#d29922; --bad:#f85149; }
                    * { box-sizing: border-box; }
                    body { margin:0; background:var(--bg); color:var(--text);
                           font: 13px/1.45 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
                    header { padding:14px 18px; border-bottom:1px solid var(--line);
                             display:flex; flex-wrap:wrap; gap:10px 22px; align-items:baseline; }
                    header h1 { font-size:15px; margin:0 12px 0 0; letter-spacing:.02em; }
                    .pin { color:var(--muted); }
                    .pin b { color:var(--text); font-weight:600; }
                    main { padding:14px 18px; display:grid; gap:14px;
                           grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr); }
                    @media (max-width: 980px) { main { grid-template-columns: 1fr; } }
                    section { background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:12px; }
                    section h2 { font-size:12px; margin:0 0 8px; color:var(--muted);
                                 text-transform:uppercase; letter-spacing:.08em; }
                    table { width:100%; border-collapse:collapse; }
                    th, td { text-align:left; padding:4px 8px; border-bottom:1px solid var(--line); }
                    th { color:var(--muted); font-weight:500; }
                    td.num, th.num { text-align:right; }
                    .good { color:var(--ok); } .warn { color:var(--warn); } .bad { color:var(--bad); }
                    .money { font-size:22px; font-weight:600; }
                    .kv { display:flex; justify-content:space-between; gap:12px; padding:2px 0; }
                    .kv span:first-child { color:var(--muted); }
                    .alert { border:1px solid var(--warn); border-radius:6px; padding:6px 8px; margin-top:8px; }
                    .hint { color:var(--muted); margin-top:8px; }
                    footer { padding:10px 18px 22px; color:var(--muted); }
                    code { color:var(--text); background:#21262d; padding:1px 5px; border-radius:4px; }
                  </style>
                </head>
                <body>
                <header>
                  <h1>Resilient Core Trading</h1>
                  <span class="pin">book <b id="book">__BOOK__</b></span>
                  <span class="pin">session <b id="session">__SESSION__</b></span>
                  <span class="pin">buyer <b id="buyer">__BUYER__</b></span>
                  <span class="pin">seq <b id="seq">-</b></span>
                  <span class="pin">owner <b id="owner">-</b></span>
                  <span class="pin">epoch <b id="epoch">-</b></span>
                  <span class="pin">hash <b id="hash">-</b></span>
                </header>
                <main>
                  <section>
                    <h2>Order book</h2>
                    <table><thead><tr><th>order</th><th>account</th><th>side</th>
                      <th class="num">price</th><th class="num">lots</th><th class="num">exec</th>
                      <th class="num">open</th><th>status</th></tr></thead>
                      <tbody id="orders"></tbody></table>
                    <p class="hint">Best bid <span id="best_bid">-</span> / best ask
                       <span id="best_ask">-</span> ticks. Canonical book hash in the header.</p>
                  </section>
                  <section>
                    <h2>Buyer turnover and limit</h2>
                    <div class="kv"><span>turnover</span><span class="money" id="turnover">-</span></div>
                    <div class="kv"><span>limit</span><span id="limit">-</span></div>
                    <div class="kv"><span>utilization</span><span id="utilization">-</span></div>
                    <div class="kv"><span>unique fills / raw deliveries</span><span id="fills_count">-</span></div>
                    <div id="alerts"></div>
                    <p class="hint">Post-trade notification policy: threshold alerts do not block
                       execution and are emitted once per threshold.</p>
                  </section>
                  <section style="grid-column: 1 / -1;">
                    <h2>Fill evidence</h2>
                    <table><thead><tr><th>execution</th><th>taker</th><th>maker</th><th>buyer</th>
                      <th>seller</th><th class="num">price</th><th class="num">lots</th>
                      <th class="num">USD cents</th></tr></thead><tbody id="fills"></tbody></table>
                  </section>
                  <section style="grid-column: 1 / -1;">
                    <h2>Journal receipts</h2>
                    <table><thead><tr><th class="num">seq</th><th>operation</th><th>client</th>
                      <th>command</th><th>outcome</th><th>business decision</th><th>order</th>
                      <th class="num">exec</th><th class="num">open</th><th class="num">cancelled</th>
                      <th>executions</th></tr></thead><tbody id="receipts"></tbody></table>
                  </section>
                  <section style="grid-column: 1 / -1;">
                    <h2>Acceptance fixture controls (v0.1 fixed script)</h2>
                    <div class="kv"><span>expected fills</span><span>fx1/3/1 seller S1 300 lots @ 1.1000;
                      fx1/3/2 seller S2 300 lots @ 1.1000</span></div>
                    <div class="kv"><span>expected money</span><span>USD 66,000 turnover;
                      8,250 bps utilization; one 80% warning; zero 100% alerts</span></div>
                    <div class="kv"><span>run the fixture</span>
                      <span><code>make demo</code> then <code>make verify</code></span></div>
                    <p class="hint">Fault controls: <code>make chaos-test</code> runs the core failure
                      matrix against a disposable namespace and writes an immutable run directory.</p>
                  </section>
                </main>
                <footer>Read-only local operator view. Data comes from the committed journal only.
                  Refresh is automatic.</footer>
                <script>
                  const book = "__BOOK__", session = "__SESSION__", buyer = "__BUYER__";
                  function fmtCents(cents) {
                    if (cents === null || cents === undefined) return "-";
                    const sign = cents < 0 ? "-" : "";
                    const abs = Math.abs(cents);
                    const dollars = Math.floor(abs / 100).toLocaleString("en-US");
                    const rem = String(abs % 100).padStart(2, "0");
                    return sign + "USD " + dollars + "." + rem;
                  }
                  function fmtTicks(ticks) {
                    if (ticks === null || ticks === undefined) return "-";
                    return (ticks / 10000).toFixed(4);
                  }
                  function el(id) { return document.getElementById(id); }
                  function esc(value) {
                    return String(value === null || value === undefined ? "" : value)
                      .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
                  }
                  async function refresh() {
                    try {
                      const response = await fetch("/api/state", {cache: "no-store"});
                      const state = await response.json();
                      el("book").textContent = state.book_id;
                      el("session").textContent = state.session_id;
                      el("seq").textContent = state.last_sequence;
                      el("owner").textContent = state.owner || "-";
                      el("epoch").textContent = state.epoch;
                      el("hash").textContent = (state.book_hash || "").slice(0, 16) + "...";
                      el("best_bid").textContent = fmtTicks(state.best_bid_ticks);
                      el("best_ask").textContent = fmtTicks(state.best_ask_ticks);
                      el("orders").innerHTML = (state.orders || []).map(function(order) {
                        return "<tr><td>" + esc(order.order_id) + "</td><td>" + esc(order.account) +
                          "</td><td>" + esc(order.side) + "</td><td class='num'>" +
                          fmtTicks(order.price_ticks) + "</td><td class='num'>" + order.quantity_lots +
                          "</td><td class='num'>" + order.executed_lots + "</td><td class='num'>" +
                          order.remaining_lots + "</td><td>" + esc(order.status) + "</td></tr>";
                      }).join("") || "<tr><td colspan='8'>empty book</td></tr>";
                      el("fills").innerHTML = (state.fills || []).map(function(fill) {
                        return "<tr><td>" + esc(fill.execution_id) + "</td><td>" + esc(fill.order_id) +
                          "</td><td>" + esc(fill.maker_order_id) + "</td><td>" + esc(fill.buyer) +
                          "</td><td>" + esc(fill.seller) + "</td><td class='num'>" +
                          fmtTicks(fill.price_ticks) + "</td><td class='num'>" + fill.quantity_lots +
                          "</td><td class='num'>" + fill.notional_usd_cents + "</td></tr>";
                      }).join("") || "<tr><td colspan='8'>no fills yet</td></tr>";
                      el("receipts").innerHTML = (state.receipts || []).map(function(receipt) {
                        return "<tr><td class='num'>" + receipt.command_seq + "</td><td>" +
                          esc(receipt.operation) + "</td><td>" + esc(receipt.client_id) + "</td><td>" +
                          esc(receipt.command_id) + "</td><td>" + esc(receipt.outcome) + "</td><td>" +
                          esc(receipt.business_outcome || "UNKNOWN") + "</td><td>" +
                          esc(receipt.order_id) + "</td><td class='num'>" + receipt.executed_lots +
                          "</td><td class='num'>" + receipt.remaining_lots + "</td><td class='num'>" +
                          receipt.cancelled_lots + "</td><td>" +
                          esc((receipt.execution_ids || []).join(", ")) + "</td></tr>";
                      }).join("") || "<tr><td colspan='10'>no commands yet</td></tr>";
                      el("fills_count").textContent = (state.unique_execution_count || 0) + " / " +
                        (state.raw_delivery_count || 0);
                      if (state.turnover) {
                        el("turnover").textContent = fmtCents(state.turnover.turnover_usd_cents);
                        el("limit").textContent = fmtCents(state.turnover.limit_usd_cents !== undefined
                          ? state.turnover.limit_usd_cents : (state.limit || {}).limit_usd_cents);
                        el("utilization").textContent = (state.turnover.utilization_bps / 100).toFixed(2) + "%";
                        el("alerts").innerHTML = (state.turnover.alerts || []).map(function(alert) {
                          return "<div class='alert'>threshold " + alert.threshold_percent +
                            "% crossed at " + alert.trigger_execution_id + " with " +
                            fmtCents(alert.turnover_usd_cents) + " turnover</div>";
                        }).join("");
                      } else {
                        el("turnover").textContent = "limit reference data missing";
                        el("limit").textContent = "-";
                        el("utilization").textContent = "-";
                      }
                    } catch (error) {
                      el("seq").textContent = "stale";
                    }
                  }
                  refresh();
                  setInterval(refresh, 2000);
                </script>
                </body>
                </html>
                """.replace("__BOOK__", book).replace("__SESSION__", session).replace("__BUYER__", buyer);
    }
}
