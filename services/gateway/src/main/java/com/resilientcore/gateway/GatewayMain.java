package com.resilientcore.gateway;

import com.resilientcore.contracts.gateway.v1.TradingGatewayGrpc;
import com.resilientcore.domain.Json;
import io.grpc.Server;
import com.resilientcore.domain.Json;
import com.sun.net.httpserver.HttpServer;
import io.grpc.netty.shaded.io.grpc.netty.NettyServerBuilder;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.util.Map;

/** Client-facing gRPC gateway process. */
public final class GatewayMain {
    private GatewayMain() {
    }

    public static void main(String[] args) throws IOException, InterruptedException {
        GatewayConfig config = GatewayConfig.fromEnvironment(args);
        LocalJwt jwt = new LocalJwt(config.jwtSecret());
        LeaderRouter router = new LeaderRouter(config);
        TradingService service = new TradingService(config, router);
        Server server = NettyServerBuilder
                .forAddress(new InetSocketAddress("127.0.0.1", config.grpcPort()))
                .addService(service)
                .intercept(new AuthInterceptor(jwt))
                .maxInboundMessageSize(1 << 20)
                .build()
                .start();
        int statusPort = Integer.parseInt(System.getenv().getOrDefault("GATEWAY_STATUS_PORT",
                "7201"));
        HttpServer statusServer = HttpServer.create(
                new java.net.InetSocketAddress("127.0.0.1", statusPort), 16);
        statusServer.createContext("/v1/status", exchange -> {
            byte[] payload = Json.write(router.diagnostics()).getBytes(java.nio.charset.StandardCharsets.UTF_8);
            exchange.getResponseHeaders().add("Content-Type", "application/json");
            exchange.sendResponseHeaders(200, payload.length);
            try (java.io.OutputStream out = exchange.getResponseBody()) {
                out.write(payload);
            }
        });
        statusServer.start();
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            statusServer.stop(0);
            server.shutdown();
            try {
                server.awaitTermination();
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            }
        }, "gateway-shutdown"));
        Map<String, Object> startup = Json.object();
        startup.put("event", "gateway_started");
        startup.put("port", config.grpcPort());
        startup.put("book_id", config.bookId());
        startup.put("session_id", config.sessionId());
        startup.put("engine_endpoints", config.engineEndpoints());
        startup.put("retry_window_ms", config.retryWindowMillis());
        startup.put("admission_rate_per_sec", config.admissionRatePerSecond());
        startup.put("pid", ProcessHandle.current().pid());
        System.out.println(Json.write(startup));
        System.out.flush();
        server.awaitTermination();
    }
}
