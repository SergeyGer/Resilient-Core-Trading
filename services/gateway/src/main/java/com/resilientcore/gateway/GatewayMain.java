package com.resilientcore.gateway;

import com.resilientcore.contracts.gateway.v1.TradingGatewayGrpc;
import com.resilientcore.domain.Json;
import io.grpc.Server;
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
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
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
