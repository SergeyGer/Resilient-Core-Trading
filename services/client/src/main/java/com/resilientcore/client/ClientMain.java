package com.resilientcore.client;

import com.resilientcore.contracts.gateway.v1.BookStatus;
import com.resilientcore.contracts.gateway.v1.CancelOrderRequest;
import com.resilientcore.contracts.gateway.v1.CommandOutcome;
import com.resilientcore.contracts.gateway.v1.CommandReceipt;
import com.resilientcore.contracts.gateway.v1.GetBookStatusRequest;
import com.resilientcore.contracts.gateway.v1.GetCommandRequest;
import com.resilientcore.contracts.gateway.v1.GetOrderRequest;
import com.resilientcore.contracts.gateway.v1.OrderState;
import com.resilientcore.contracts.gateway.v1.PlaceLimitRequest;
import com.resilientcore.contracts.gateway.v1.Side;
import com.resilientcore.contracts.gateway.v1.TradingGatewayGrpc;
import com.resilientcore.domain.Json;
import io.grpc.Channel;
import io.grpc.ClientInterceptors;
import io.grpc.ManagedChannel;
import io.grpc.ManagedChannelBuilder;
import io.grpc.Metadata;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.grpc.stub.MetadataUtils;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import java.util.function.Supplier;

/**
 * Sample gRPC client for the demonstrator.
 *
 * <p>The client persists the generated command ID before the first send and reuses it on every
 * retry, includes it on the wire and reports attempt timestamps so that the evidence driver can
 * measure recovery time. Ambiguous outcomes (UNAVAILABLE, DEADLINE_EXCEEDED, RESOURCE_EXHAUSTED)
 * are retried with the identical intent.</p>
 */
public final class ClientMain {
    private static final Metadata.Key<String> AUTHORIZATION =
            Metadata.Key.of("authorization", Metadata.ASCII_STRING_MARSHALLER);

    private ClientMain() {
    }

    public static void main(String[] args) {
        int exitCode;
        try {
            exitCode = run(args);
        } catch (IllegalArgumentException invalid) {
            System.err.println(Json.write(error("INVALID_ARGUMENT", invalid.getMessage())));
            exitCode = 1;
        } catch (StatusRuntimeException grpcFailure) {
            System.err.println(Json.write(error("GRPC_" + grpcFailure.getStatus().getCode().name(),
                    grpcFailure.getStatus().getDescription())));
            exitCode = 2;
        }
        System.exit(exitCode);
    }

    private static int run(String[] args) {
        if (args.length == 0) {
            System.out.println(usage());
            return 1;
        }
        String command = args[0];
        Options options = Options.parse(args, 1);
        String target = options.get("target", "127.0.0.1:7200");
        String token = options.get("token", System.getenv("GATEWAY_TOKEN"));
        if (token == null || token.isBlank()) {
            throw new IllegalArgumentException("--token or GATEWAY_TOKEN is required");
        }
        ManagedChannel channel = ManagedChannelBuilder.forTarget(target).usePlaintext().build();
        try {
            Metadata metadata = new Metadata();
            metadata.put(AUTHORIZATION, "Bearer " + token);
            Channel intercepted = ClientInterceptors.intercept(channel,
                    MetadataUtils.newAttachHeadersInterceptor(metadata));
            TradingGatewayGrpc.TradingGatewayBlockingStub stub = TradingGatewayGrpc.newBlockingStub(intercepted);
            return switch (command) {
                case "place" -> place(stub, options);
                case "cancel" -> cancel(stub, options);
                case "get-command" -> getCommand(stub, options);
                case "get-order" -> getOrder(stub, options);
                case "status" -> status(stub, options);
                case "bench" -> bench(stub, options);
                default -> {
                    System.err.println(Json.write(error("UNKNOWN_COMMAND", command)));
                    System.out.println(usage());
                    yield 1;
                }
            };
        } finally {
            channel.shutdownNow();
            try {
                channel.awaitTermination(2, TimeUnit.SECONDS);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            }
        }
    }

    private static int place(TradingGatewayGrpc.TradingGatewayBlockingStub stub, Options options) {
        String session = options.get("session", "fx1");
        String commandId = resolveCommandId(options, "place");
        long started = System.currentTimeMillis();
        List<Map<String, Object>> attempts = new ArrayList<>();
        CommandReceipt receipt = retry(options, attempts, () -> {
            PlaceLimitRequest request = PlaceLimitRequest.newBuilder()
                    .setCommandId(commandId)
                    .setSessionId(session)
                    .setSymbol(options.get("symbol", "EURUSD"))
                    .setSide(switch (options.require("side").toUpperCase()) {
                        case "BUY" -> Side.SIDE_BUY;
                        case "SELL" -> Side.SIDE_SELL;
                        default -> throw new IllegalArgumentException("INVALID_SIDE");
                    })
                    .setPriceTicks(Long.parseLong(options.require("price-ticks")))
                    .setQuantityLots(Long.parseLong(options.require("lots")))
                    .build();
            return stub.withDeadlineAfter(options.deadlineMillis(), TimeUnit.MILLISECONDS).placeLimit(request);
        });
        Map<String, Object> output = receiptToJson("PlaceLimit", receipt);
        output.put("_client_attempts", attempts);
        output.put("_client_started_epoch_ms", started);
        output.put("_client_ack_epoch_ms", System.currentTimeMillis());
        System.out.println(Json.write(output));
        return 0;
    }

    private static int cancel(TradingGatewayGrpc.TradingGatewayBlockingStub stub, Options options) {
        String session = options.get("session", "fx1");
        String commandId = resolveCommandId(options, "cancel");
        long started = System.currentTimeMillis();
        List<Map<String, Object>> attempts = new ArrayList<>();
        CommandReceipt receipt = retry(options, attempts, () -> {
            CancelOrderRequest request = CancelOrderRequest.newBuilder()
                    .setCommandId(commandId)
                    .setSessionId(session)
                    .setOrderId(options.require("order-id"))
                    .build();
            return stub.withDeadlineAfter(options.deadlineMillis(), TimeUnit.MILLISECONDS).cancelOrder(request);
        });
        Map<String, Object> output = receiptToJson("CancelOrder", receipt);
        output.put("_client_attempts", attempts);
        output.put("_client_started_epoch_ms", started);
        output.put("_client_ack_epoch_ms", System.currentTimeMillis());
        System.out.println(Json.write(output));
        return 0;
    }

    private static int getCommand(TradingGatewayGrpc.TradingGatewayBlockingStub stub, Options options) {
        GetCommandRequest request = GetCommandRequest.newBuilder()
                .setCommandId(options.require("command-id"))
                .setSessionId(options.get("session", "fx1"))
                .build();
        CommandReceipt receipt = stub.withDeadlineAfter(options.deadlineMillis(), TimeUnit.MILLISECONDS)
                .getCommand(request);
        System.out.println(Json.write(receiptToJson("GetCommand", receipt)));
        return 0;
    }

    private static int getOrder(TradingGatewayGrpc.TradingGatewayBlockingStub stub, Options options) {
        GetOrderRequest request = GetOrderRequest.newBuilder()
                .setOrderId(options.require("order-id"))
                .setSessionId(options.get("session", "fx1"))
                .build();
        OrderState order = stub.withDeadlineAfter(options.deadlineMillis(), TimeUnit.MILLISECONDS)
                .getOrder(request);
        Map<String, Object> output = Json.object();
        output.put("order_id", order.getOrderId());
        output.put("account", order.getAccount());
        output.put("side", order.getSide());
        output.put("price_ticks", order.getPriceTicks());
        output.put("quantity_lots", order.getQuantityLots());
        output.put("executed_lots", order.getExecutedLots());
        output.put("cancelled_lots", order.getCancelledLots());
        output.put("remaining_lots", order.getRemainingLots());
        output.put("status", order.getStatus());
        output.put("sequence", order.getSequence());
        System.out.println(Json.write(output));
        return 0;
    }

    private static int status(TradingGatewayGrpc.TradingGatewayBlockingStub stub, Options options) {
        GetBookStatusRequest request = GetBookStatusRequest.newBuilder()
                .setSessionId(options.get("session", "fx1"))
                .build();
        BookStatus status = stub.withDeadlineAfter(options.deadlineMillis(), TimeUnit.MILLISECONDS)
                .getBookStatus(request);
        Map<String, Object> output = Json.object();
        output.put("book_id", status.getBookId());
        output.put("session_id", status.getSessionId());
        output.put("owner", status.getOwner());
        output.put("epoch", status.getEpoch());
        output.put("lease_expired", status.getLeaseExpired());
        output.put("last_sequence", status.getLastSequence());
        output.put("book_hash", status.getBookHash());
        output.put("leader_ready", status.getLeaderReady());
        output.put("replica_watermark", status.getReplicaWatermark());
        output.put("journal_state", status.getJournalState());
        System.out.println(Json.write(output));
        return 0;
    }

    // ---------------------------------------------------------------- load driver

    /**
     * Rate-controlled durable-reply benchmark. Each thread offers its share of the configured
     * rate, records the end-to-end latency of committed receipts and reports percentiles.
     */
    private static int bench(TradingGatewayGrpc.TradingGatewayBlockingStub stub, Options options) {
        int threads = options.intValue("threads", 8);
        long warmupSeconds = options.intValue("warmup", 10);
        long durationSeconds = options.intValue("duration", 60);
        double ratePerSecond = Double.parseDouble(options.get("rate", "500"));
        long priceTicks = Long.parseLong(options.get("price-ticks", "12000"));
        long lots = Long.parseLong(options.get("lots", "100"));
        String session = options.get("session", "bench");
        String prefix = options.get("command-prefix", "bench");
        Side side = "BUY".equalsIgnoreCase(options.get("side", "SELL")) ? Side.SIDE_BUY : Side.SIDE_SELL;
        long deadlineMillis = options.intValue("deadline-ms", 8000);
        long perThreadRate = Math.max(1L, Math.round(ratePerSecond / threads));
        long intervalNanos = Math.max(1L, 1_000_000_000L / perThreadRate);
        java.util.concurrent.atomic.AtomicLong sent = new java.util.concurrent.atomic.AtomicLong();
        java.util.concurrent.atomic.AtomicLong accepted = new java.util.concurrent.atomic.AtomicLong();
        java.util.concurrent.atomic.AtomicLong rejected = new java.util.concurrent.atomic.AtomicLong();
        java.util.concurrent.atomic.AtomicLong errors = new java.util.concurrent.atomic.AtomicLong();
        java.util.concurrent.ConcurrentHashMap<String, java.util.concurrent.atomic.AtomicLong> errorCodes =
                new java.util.concurrent.ConcurrentHashMap<>();
        java.util.List<long[]> latencyLists = java.util.Collections.synchronizedList(new java.util.ArrayList<>());
        java.util.concurrent.ExecutorService executor =
                java.util.concurrent.Executors.newFixedThreadPool(threads);
        long measureStart = System.nanoTime() + warmupSeconds * 1_000_000_000L;
        long measureEnd = measureStart + durationSeconds * 1_000_000_000L;
        for (int threadIndex = 0; threadIndex < threads; threadIndex++) {
            final int index = threadIndex;
            executor.submit(() -> {
                java.util.List<Long> samples = new java.util.ArrayList<>();
                long next = System.nanoTime();
                int counter = 0;
                while (System.nanoTime() < measureEnd) {
                    long now = System.nanoTime();
                    if (now < next) {
                        try {
                            Thread.sleep(Math.max(0L, (next - now) / 1_000_000L));
                        } catch (InterruptedException interrupted) {
                            Thread.currentThread().interrupt();
                            return;
                        }
                    }
                    next += intervalNanos;
                    counter++;
                    boolean measuring = System.nanoTime() >= measureStart;
                    String commandId = prefix + "-" + index + "-" + counter;
                    sent.incrementAndGet();
                    long started = System.nanoTime();
                    try {
                        PlaceLimitRequest request = PlaceLimitRequest.newBuilder()
                                .setCommandId(commandId)
                                .setSessionId(session)
                                .setSymbol("EURUSD")
                                .setSide(side)
                                .setPriceTicks(priceTicks)
                                .setQuantityLots(lots)
                                .build();
                        CommandReceipt receipt = stub.withDeadlineAfter(deadlineMillis,
                                TimeUnit.MILLISECONDS).placeLimit(request);
                        if (receipt.getOutcome() == CommandOutcome.COMMAND_OUTCOME_ACCEPTED) {
                            accepted.incrementAndGet();
                        } else {
                            rejected.incrementAndGet();
                        }
                        if (measuring) {
                            samples.add(System.nanoTime() - started);
                        }
                    } catch (StatusRuntimeException failure) {
                        errors.incrementAndGet();
                        errorCodes.computeIfAbsent(failure.getStatus().getCode().name(),
                                ignored -> new java.util.concurrent.atomic.AtomicLong()).incrementAndGet();
                    }
                }
                long[] values = new long[samples.size()];
                for (int sample = 0; sample < values.length; sample++) {
                    values[sample] = samples.get(sample);
                }
                latencyLists.add(values);
            });
        }
        executor.shutdown();
        try {
            executor.awaitTermination(durationSeconds + warmupSeconds + 120, TimeUnit.SECONDS);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        }
        long totalSamples = latencyLists.stream().mapToLong(values -> values.length).sum();
        long[] merged = new long[(int) totalSamples];
        int offset = 0;
        for (long[] values : latencyLists) {
            System.arraycopy(values, 0, merged, offset, values.length);
            offset += values.length;
        }
        java.util.Arrays.sort(merged);
        java.util.Map<String, Object> output = Json.object();
        output.put("event", "bench_result");
        output.put("offered_per_second", ratePerSecond);
        output.put("threads", threads);
        output.put("warmup_seconds", warmupSeconds);
        output.put("duration_seconds", durationSeconds);
        output.put("sent", sent.get());
        output.put("accepted", accepted.get());
        output.put("rejected", rejected.get());
        output.put("errors", errors.get());
        java.util.Map<String, Object> codes = Json.object();
        for (java.util.Map.Entry<String, java.util.concurrent.atomic.AtomicLong> entry : errorCodes.entrySet()) {
            codes.put(entry.getKey(), entry.getValue().get());
        }
        output.put("error_codes", codes);
        output.put("accepted_per_second", durationSeconds <= 0 ? 0
                : Math.round(accepted.get() * 100.0 / durationSeconds) / 100.0);
        java.util.Map<String, Object> latency = Json.object();
        latency.put("samples", merged.length);
        latency.put("p50_ms", percentileMillis(merged, 0.50));
        latency.put("p95_ms", percentileMillis(merged, 0.95));
        latency.put("p99_ms", percentileMillis(merged, 0.99));
        latency.put("max_ms", merged.length == 0 ? 0 : merged[merged.length - 1] / 1_000_000.0);
        output.put("latency", latency);
        System.out.println(Json.write(output));
        return 0;
    }

    private static double percentileMillis(long[] sorted, double percentile) {
        if (sorted.length == 0) {
            return 0.0;
        }
        int index = (int) Math.ceil(percentile * sorted.length) - 1;
        index = Math.max(0, Math.min(index, sorted.length - 1));
        return Math.round(sorted[index] / 1_000.0) / 1_000.0;
    }

    // ---------------------------------------------------------------- retries and state

    private static <T> T retry(Options options, List<Map<String, Object>> attempts, Supplier<T> call) {
        int maxAttempts = options.intValue("retry-attempts", 20);
        long delayMillis = options.intValue("retry-delay-ms", 200);
        for (int attempt = 1; attempt <= maxAttempts; attempt++) {
            try {
                T result = call.get();
                recordAttempt(attempts, attempt, "OK", null);
                return result;
            } catch (StatusRuntimeException failure) {
                Status.Code code = failure.getStatus().getCode();
                recordAttempt(attempts, attempt, code.name(), failure.getStatus().getDescription());
                boolean retryable = code == Status.Code.UNAVAILABLE
                        || code == Status.Code.DEADLINE_EXCEEDED
                        || code == Status.Code.RESOURCE_EXHAUSTED;
                if (!retryable || attempt == maxAttempts) {
                    throw failure;
                }
                try {
                    Thread.sleep(Math.min(delayMillis * attempt, 1500L));
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                    throw failure;
                }
            }
        }
        throw new IllegalStateException("retry loop exhausted without a result");
    }

    private static void recordAttempt(List<Map<String, Object>> attempts, int attempt,
                                      String status, String detail) {
        Map<String, Object> record = Json.object();
        record.put("attempt", attempt);
        record.put("at_epoch_ms", System.currentTimeMillis());
        record.put("status", status);
        if (detail != null && !detail.isBlank()) {
            record.put("detail", detail);
        }
        attempts.add(record);
        Map<String, Object> line = new LinkedHashMap<>(record);
        line.put("event", "client_attempt");
        System.err.println(Json.write(line));
    }

    /**
     * Resolves the command ID for an intent. An explicit id wins; otherwise a persisted id is
     * reused, and a freshly generated id is written to the state file before the first send.
     */
    private static String resolveCommandId(Options options, String intent) {
        String explicit = options.get("command-id", null);
        if (explicit != null && !explicit.isBlank()) {
            return explicit;
        }
        String stateFileValue = options.get("state-file", null);
        Path stateFile = stateFileValue == null ? null : Path.of(stateFileValue);
        if (stateFile != null && Files.exists(stateFile)) {
            try {
                Map<String, Object> document = Json.asObject(Json.parse(Files.readString(stateFile)));
                Object intents = document.get("intents");
                if (intents != null) {
                    Map<String, Object> stored = Json.asObject(intents);
                    Object existing = stored.get(intent);
                    if (existing != null) {
                        return Json.asString(existing);
                    }
                }
            } catch (IOException | Json.ParseException | ClassCastException ignored) {
                // A damaged state file is replaced below; a duplicate risk is handled by the journal.
            }
        }
        String generated = "cmd-" + UUID.randomUUID();
        if (stateFile != null) {
            persistIntent(stateFile, intent, generated);
        }
        return generated;
    }

    private static void persistIntent(Path stateFile, String intent, String commandId) {
        Map<String, Object> document = Json.object();
        Map<String, Object> intents = Json.object();
        if (Files.exists(stateFile)) {
            try {
                Map<String, Object> existing = Json.asObject(Json.parse(Files.readString(stateFile)));
                if (existing.get("intents") != null) {
                    intents = Json.asObject(existing.get("intents"));
                }
            } catch (IOException | Json.ParseException | ClassCastException ignored) {
                // Start from an empty mapping.
            }
        }
        intents.put(intent, commandId);
        document.put("intents", intents);
        try {
            if (stateFile.getParent() != null) {
                Files.createDirectories(stateFile.getParent());
            }
            Path temporary = stateFile.resolveSibling(stateFile.getFileName() + ".tmp");
            Files.writeString(temporary, Json.write(document) + "\n", StandardCharsets.UTF_8);
            Files.move(temporary, stateFile, StandardCopyOption.REPLACE_EXISTING,
                    StandardCopyOption.ATOMIC_MOVE);
        } catch (IOException failure) {
            throw new IllegalStateException("cannot persist command ID: " + failure.getMessage(), failure);
        }
    }

    private static Map<String, Object> receiptToJson(String operation, CommandReceipt receipt) {
        Map<String, Object> output = Json.object();
        output.put("schema_version", 1);
        output.put("operation", operation);
        output.put("command_id", receipt.getCommandId());
        output.put("command_seq", receipt.getCommandSequence());
        output.put("outcome", switch (receipt.getOutcome()) {
            case COMMAND_OUTCOME_ACCEPTED -> "ACCEPTED";
            case COMMAND_OUTCOME_DUPLICATE -> "DUPLICATE";
            case COMMAND_OUTCOME_REJECTED -> "REJECTED";
            case COMMAND_OUTCOME_CONFLICT -> "CONFLICT";
            default -> "UNSPECIFIED";
        });
        output.put("business_outcome", receipt.getBusinessOutcome());
        if (!receipt.getBusinessOutcomeUnknownReason().isBlank()) {
            output.put("business_outcome_unknown_reason",
                    receipt.getBusinessOutcomeUnknownReason());
        }
        if (!receipt.getExistingSessionId().isBlank()) {
            output.put("existing_session_id", receipt.getExistingSessionId());
            output.put("existing_command_seq", receipt.getExistingCommandSeq());
        }
        output.put("book_id", receipt.getBookId());
        output.put("session_id", receipt.getSessionId());
        output.put("client_id", receipt.getClientId());
        output.put("order_id", receipt.getOrderId());
        output.put("executed_lots", receipt.getExecutedLots());
        output.put("remaining_lots", receipt.getRemainingLots());
        output.put("cancelled_lots", receipt.getCancelledLots());
        output.put("execution_ids", new ArrayList<>(receipt.getExecutionIdsList()));
        output.put("reason", receipt.getReason().isBlank() ? null : receipt.getReason());
        output.put("request_digest", receipt.getRequestDigest());
        output.put("epoch", receipt.getEpoch());
        output.put("served_by", receipt.getServedBy());
        if (receipt.hasDelivery()) {
            java.util.Map<String, Object> delivery = new java.util.LinkedHashMap<>();
            delivery.put("version", receipt.getDelivery().getVersion());
            delivery.put("served_by", receipt.getDelivery().getServedBy());
            delivery.put("epoch", receipt.getDelivery().getEpoch());
            delivery.put("retry", receipt.getDelivery().getRetry());
            delivery.put("duplicate_delivery", receipt.getDelivery().getDuplicateDelivery());
            if (!receipt.getDelivery().getResponseServedBy().isBlank()) {
                delivery.put("response_served_by", receipt.getDelivery().getResponseServedBy());
                delivery.put("response_epoch", receipt.getDelivery().getResponseEpoch());
            }
            output.put("delivery", delivery);
        }
        return output;
    }

    private static Map<String, Object> error(String code, String detail) {
        Map<String, Object> body = Json.object();
        body.put("event", "client_error");
        body.put("error", code);
        body.put("detail", detail);
        return body;
    }

    private static String usage() {
        return """
                Resilient Core Trading gRPC client

                Commands:
                  place      --token --side BUY|SELL --price-ticks --lots
                             [--session fx1] [--intent place] [--state-file path] [--command-id id]
                  cancel     --token --order-id [--intent cancel] [--state-file path]
                  get-command --token --command-id
                  get-order  --token --order-id
                  status     --token

                Common options: --target host:port (default 127.0.0.1:7200),
                --retry-attempts N (default 20), --retry-delay-ms N (default 200),
                --deadline-ms N (default 15000).

                The command ID is generated once, persisted in --state-file before the first send and
                reused on every retry, so ambiguous outcomes are safe to retry.
                """;
    }

    /** Minimal long-option parser. */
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
                options.values.put(name, index + 1 < args.length && !args[index + 1].startsWith("--")
                        ? args[++index] : "true");
            }
            return options;
        }

        String get(String name, String fallback) {
            return values.getOrDefault(name, fallback);
        }

        String require(String name) {
            String value = values.get(name);
            if (value == null || value.isBlank() || "true".equals(value)) {
                throw new IllegalArgumentException("missing required option --" + name);
            }
            return value;
        }

        int intValue(String name, int fallback) {
            String value = values.get(name);
            return value == null ? fallback : Integer.parseInt(value);
        }

        long deadlineMillis() {
            return intValue("deadline-ms", 15000);
        }
    }
}
