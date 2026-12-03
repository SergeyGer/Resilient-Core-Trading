package com.resilientcore.certify;

import com.resilientcore.contracts.gateway.v1.CommandOutcome;
import com.resilientcore.contracts.gateway.v1.CommandReceipt;
import com.resilientcore.contracts.gateway.v1.PlaceLimitRequest;
import com.resilientcore.contracts.gateway.v1.Side;
import com.resilientcore.contracts.gateway.v1.TradingGatewayGrpc;
import com.resilientcore.domain.Json;
import io.grpc.ManagedChannel;
import io.grpc.ManagedChannelBuilder;
import io.grpc.Metadata;
import io.grpc.StatusRuntimeException;
import io.grpc.stub.MetadataUtils;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.TimeUnit;

/**
 * Long-lived failover probe: one JVM performs sequential placements and prints a JSON line per
 * attempt with its wall-clock timestamp. The certification driver uses it to measure the recovery
 * time without paying a JVM start-up for every probe.
 */
public final class ProbeMain {
    private static final Metadata.Key<String> AUTHORIZATION =
            Metadata.Key.of("authorization", Metadata.ASCII_STRING_MARSHALLER);

    private ProbeMain() {
    }

    public static void main(String[] args) throws Exception {
        Map<String, String> options = CertifyMain.parseRawOptions(args);
        String target = options.getOrDefault("target", "127.0.0.1:7200");
        String token = options.get("token");
        String session = options.getOrDefault("session", "fx1");
        long intervalMs = Long.parseLong(options.getOrDefault("interval-ms", "100"));
        long deadlineSeconds = Long.parseLong(options.getOrDefault("deadline-seconds", "10"));
        String prefix = options.getOrDefault("command-prefix", "probe");
        String[] address = target.split(":", 2);
        ManagedChannel channel = ManagedChannelBuilder
                .forTarget("dns:///" + address[0] + ":" + address[1]).usePlaintext().build();
        Metadata metadata = new Metadata();
        metadata.put(AUTHORIZATION, "Bearer " + token);
        TradingGatewayGrpc.TradingGatewayBlockingStub stub = TradingGatewayGrpc.newBlockingStub(channel)
                .withDeadlineAfter(2, TimeUnit.SECONDS)
                .withInterceptors(MetadataUtils.newAttachHeadersInterceptor(metadata));
        long deadline = System.nanoTime() + deadlineSeconds * 1_000_000_000L;
        long index = 0;
        while (System.nanoTime() < deadline) {
            index++;
            Map<String, Object> attempt = new LinkedHashMap<>();
            attempt.put("event", "probe_attempt");
            attempt.put("index", index);
            attempt.put("at_epoch_ms", System.currentTimeMillis());
            String commandId = prefix + "/" + index;
            attempt.put("command_id", commandId);
            try {
                CommandReceipt receipt = stub.placeLimit(PlaceLimitRequest.newBuilder()
                        .setCommandId(commandId)
                        .setSessionId(session)
                        .setSymbol("EURUSD")
                        .setSide(Side.SIDE_SELL)
                        .setPriceTicks(12000)
                        .setQuantityLots(100)
                        .build());
                attempt.put("ok", true);
                attempt.put("outcome", receipt.getOutcome().name());
            } catch (StatusRuntimeException failure) {
                attempt.put("ok", false);
                attempt.put("code", failure.getStatus().getCode().name());
            }
            System.out.println(Json.write(attempt));
            System.out.flush();
            try {
                Thread.sleep(intervalMs);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                break;
            }
        }
        channel.shutdownNow();
    }
}
