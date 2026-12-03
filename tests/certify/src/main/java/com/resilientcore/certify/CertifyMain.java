package com.resilientcore.certify;

import com.google.common.util.concurrent.ListenableFuture;
import com.resilientcore.contracts.gateway.v1.CommandOutcome;
import com.resilientcore.contracts.gateway.v1.CommandReceipt;
import com.resilientcore.contracts.gateway.v1.GetCommandRequest;
import com.resilientcore.contracts.gateway.v1.PlaceLimitRequest;
import com.resilientcore.contracts.gateway.v1.Side;
import com.resilientcore.contracts.gateway.v1.TradingGatewayGrpc;
import com.resilientcore.domain.Json;
import com.resilientcore.domain.TimingHistogram;
import io.grpc.ManagedChannel;
import io.grpc.ManagedChannelBuilder;
import io.grpc.Metadata;
import io.grpc.StatusRuntimeException;
import io.grpc.stub.MetadataUtils;

import java.io.IOException;
import java.lang.management.ManagementFactory;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.LongAdder;
import java.util.concurrent.locks.LockSupport;

/**
 * Schedule-driven certification load generator.
 *
 * <p>Arrivals are scheduled on a monotonic clock independently of reply latency and every attempt
 * is dispatched asynchronously with a bounded in-flight window. Each attempt receives exactly one
 * terminal disposition; business dispositions (accepted, rejected, duplicate, conflict) are
 * separated from transport dispositions (deadline, unavailable, capacity, other error), and any
 * transport failure is re-resolved against the durable journal before the run is reported.</p>
 */
public final class CertifyMain {
    private static final Metadata.Key<String> AUTHORIZATION =
            Metadata.Key.of("authorization", Metadata.ASCII_STRING_MARSHALLER);

    private final Options options;
    private final ManagedChannel channel;
    private final TradingGatewayGrpc.TradingGatewayFutureStub sellerStub;
    private final TradingGatewayGrpc.TradingGatewayFutureStub buyerStub;
    private final TradingGatewayGrpc.TradingGatewayBlockingStub sellerBlocking;
    private final TradingGatewayGrpc.TradingGatewayBlockingStub buyerBlocking;
    private final ExecutorService callbacks = Executors.newFixedThreadPool(8);
    private final ConcurrentHashMap<String, Attempt> inflight = new ConcurrentHashMap<>();
    private final ConcurrentLinkedQueue<Attempt> unresolved = new ConcurrentLinkedQueue<>();
    private final ConcurrentHashMap<String, LongAdder> perSecond = new ConcurrentHashMap<>();
    private final ConcurrentHashMap<String, Long> errorCodes = new ConcurrentHashMap<>();
    private final LongAdder accepted = new LongAdder();
    private final LongAdder rejected = new LongAdder();
    private final LongAdder duplicates = new LongAdder();
    private final LongAdder conflicts = new LongAdder();
    private final LongAdder capacityRejections = new LongAdder();
    private final LongAdder capacityRejectionsMeasured = new LongAdder();
    private final LongAdder unavailableMeasured = new LongAdder();
    private final LongAdder deadlinesMeasured = new LongAdder();
    private final LongAdder otherErrorsMeasured = new LongAdder();
    private final LongAdder deadlines = new LongAdder();
    private final LongAdder unavailable = new LongAdder();
    private final LongAdder otherErrors = new LongAdder();
    private final LongAdder generatorBackpressure = new LongAdder();
    private final LongAdder measuredSent = new LongAdder();
    private final LongAdder warmupSent = new LongAdder();
    private final LongAdder measuredAccepted = new LongAdder();
    private final LongAdder measuredRejected = new LongAdder();
    private final LongAdder measuredDuplicates = new LongAdder();
    private final LongAdder measuredConflicts = new LongAdder();
    private final LongAdder drainResolved = new LongAdder();
    private final LongAdder drainMissing = new LongAdder();
    private final LongAdder droppedUnresolved = new LongAdder();
    private final LongAdder receiptExecutedLots = new LongAdder();
    private final LongAdder receiptExecutionIds = new LongAdder();
    private final TimingHistogram sendLag = new TimingHistogram();
    private final TimingHistogram durableReply = new TimingHistogram();
    private final AtomicInteger inFlight = new AtomicInteger();
    private long measureStartNanos;
    private long measureEndNanos;

    private CertifyMain(Options options) {
        this.options = options;
        // The shaded jar registers the Unix domain socket resolver, which would otherwise be
        // selected as the default provider for a bare host:port target. Use an explicit dns scheme.
        this.channel = ManagedChannelBuilder.forTarget("dns:///" + options.target)
                .usePlaintext().build();
        this.sellerStub = futureStub(options.sellerToken);
        this.buyerStub = futureStub(options.buyerToken);
        this.sellerBlocking = blockingStub(options.sellerToken);
        this.buyerBlocking = blockingStub(options.buyerToken);
    }

    static java.util.Map<String, String> parseRawOptions(String[] args) {
        java.util.Map<String, String> result = new java.util.LinkedHashMap<>();
        for (int index = 0; index < args.length - 1; index++) {
            if (args[index].startsWith("--")) {
                result.put(args[index].substring(2), args[index + 1]);
            }
        }
        return result;
    }

    public static void main(String[] args) throws Exception {
        if (java.util.Arrays.asList(args).contains("--probe")) {
            ProbeMain.main(args);
            return;
        }
        Options options;
        try {
            options = Options.parse(args);
        } catch (IllegalArgumentException invalid) {
            System.err.println(Json.write(Map.of("event", "invalid_arguments", "error",
                    String.valueOf(invalid.getMessage()))));
            System.exit(1);
            return;
        }
        CertifyMain run = new CertifyMain(options);
        int exit = run.execute();
        System.exit(exit);
    }

    private TradingGatewayGrpc.TradingGatewayFutureStub futureStub(String token) {
        Metadata metadata = new Metadata();
        metadata.put(AUTHORIZATION, "Bearer " + token);
        return TradingGatewayGrpc.newFutureStub(channel)
                .withInterceptors(MetadataUtils.newAttachHeadersInterceptor(metadata));
    }

    private TradingGatewayGrpc.TradingGatewayBlockingStub blockingStub(String token) {
        Metadata metadata = new Metadata();
        metadata.put(AUTHORIZATION, "Bearer " + token);
        return TradingGatewayGrpc.newBlockingStub(channel)
                .withDeadlineAfter(5, TimeUnit.SECONDS)
                .withInterceptors(MetadataUtils.newAttachHeadersInterceptor(metadata));
    }

    private int execute() throws IOException, InterruptedException {
        long offers = (long) Math.ceil((options.warmupSeconds + options.durationSeconds)
                * options.rate);
        long startNanos = System.nanoTime();
        measureStartNanos = startNanos + options.warmupSeconds * 1_000_000_000L;
        measureEndNanos = measureStartNanos + options.durationSeconds * 1_000_000_000L;
        long intervalNanos = Math.max(1L, (long) (1_000_000_000.0 / options.rate));
        long nextSendNanos = startNanos;
        for (long index = 0; index < offers; index++) {
            parkUntil(nextSendNanos);
            while (inFlight.get() >= options.maxInflight) {
                generatorBackpressure.increment();
                LockSupport.parkNanos(100_000);
            }
            long sendNanos = System.nanoTime();
            boolean measured = sendNanos >= measureStartNanos && sendNanos < measureEndNanos;
            Attempt attempt = new Attempt(index, options.commandPrefix + "/" + index,
                    sendNanos, measured);
            sendLag.recordNanos(Math.max(0, sendNanos - nextSendNanos));
            if (measured) {
                measuredSent.increment();
            } else {
                warmupSent.increment();
            }
            inflight.put(attempt.commandId, attempt);
            inFlight.incrementAndGet();
            dispatch(attempt);
            nextSendNanos += intervalNanos;
        }
        drainInFlight();
        reconcile();
        Map<String, Object> payload = report(System.nanoTime());
        String body = Json.write(payload);
        if (options.output != null) {
            Path output = Path.of(options.output);
            if (output.getParent() != null) {
                Files.createDirectories(output.getParent());
            }
            Files.writeString(output, body, StandardCharsets.UTF_8);
        }
        System.out.println(body);
        channel.shutdownNow();
        callbacks.shutdownNow();
        return 0;
    }

    private void dispatch(Attempt attempt) {
        boolean sell = attempt.index % 2 == 0 ? options.sellOnEven : !options.sellOnEven;
        // Crossing orders alternate between sides and use a marketable price, so the two-way
        // flow repeatedly clears the resting side and the canonical book depth stays bounded.
        long crossingSpan = 2L * options.crossingEvery;
        boolean crossing = (attempt.index % crossingSpan) < options.crossingEvery;
        int level = (int) (attempt.index % options.priceLevels);
        long priceTicks = options.priceTicks;
        Side side;
        if (sell) {
            side = Side.SIDE_SELL;
            priceTicks = crossing ? priceTicks - options.priceLevels - 1
                    : priceTicks + 1 + level;
        } else {
            side = Side.SIDE_BUY;
            priceTicks = crossing ? priceTicks + options.priceLevels + 1
                    : priceTicks - 1 - level;
        }
        attempt.side = side;
        attempt.priceTicks = priceTicks;
        attempt.crossing = crossing;
        PlaceLimitRequest request = PlaceLimitRequest.newBuilder()
                .setCommandId(attempt.commandId)
                .setSessionId(options.session)
                .setSymbol(options.symbol)
                .setSide(side)
                .setPriceTicks(priceTicks)
                .setQuantityLots(options.lots)
                .build();
        TradingGatewayGrpc.TradingGatewayFutureStub stub = sell ? sellerStub : buyerStub;
        ListenableFuture<CommandReceipt> future = stub
                .withDeadlineAfter(options.deadlineMs, TimeUnit.MILLISECONDS)
                .placeLimit(request);
        future.addListener(() -> {
            try {
                complete(attempt, future.get(), null);
            } catch (Exception failure) {
                Throwable cause = failure.getCause() == null ? failure : failure.getCause();
                String code = cause instanceof StatusRuntimeException runtime
                        ? runtime.getStatus().getCode().name() : "EXCEPTION";
                complete(attempt, null, code);
            }
        }, callbacks);
    }

    private void complete(Attempt attempt, CommandReceipt receipt, String errorCode) {
        if (!inflight.remove(attempt.commandId, attempt)) {
            return;
        }
        inFlight.decrementAndGet();
        attempt.result = receipt;
        attempt.errorCode = errorCode;
        long completionNanos = System.nanoTime();
        attempt.completionNanos = completionNanos;
        if (errorCode != null) {
            if ("DEADLINE_EXCEEDED".equals(errorCode)) {
                deadlines.increment();
            } else if ("RESOURCE_EXHAUSTED".equals(errorCode)) {
                capacityRejections.increment();
                if (attempt.measured) {
                    capacityRejectionsMeasured.increment();
                }
            } else if ("UNAVAILABLE".equals(errorCode)) {
                unavailable.increment();
                if (attempt.measured) {
                    unavailableMeasured.increment();
                }
            } else {
                otherErrors.increment();
                if (attempt.measured) {
                    otherErrorsMeasured.increment();
                }
            }
            if (attempt.measured && "DEADLINE_EXCEEDED".equals(errorCode)) {
                deadlinesMeasured.increment();
            }
            errorCodes.merge(errorCode, 1L, Long::sum);
            recordUnresolved(attempt);
            return;
        }
        CommandOutcome outcome = receipt.getOutcome();
        if (outcome == CommandOutcome.COMMAND_OUTCOME_ACCEPTED) {
            accepted.increment();
            receiptExecutedLots.add(receipt.getExecutedLots());
            receiptExecutionIds.add(receipt.getExecutionIdsCount());
            if (attempt.measured) {
                measuredAccepted.increment();
            }
        } else if (outcome == CommandOutcome.COMMAND_OUTCOME_REJECTED) {
            rejected.increment();
            if (attempt.measured) {
                measuredRejected.increment();
            }
        } else if (outcome == CommandOutcome.COMMAND_OUTCOME_DUPLICATE) {
            duplicates.increment();
            if (attempt.measured) {
                measuredDuplicates.increment();
            }
        } else if (outcome == CommandOutcome.COMMAND_OUTCOME_CONFLICT) {
            conflicts.increment();
            if (attempt.measured) {
                measuredConflicts.increment();
            }
        } else {
            otherErrors.increment();
        }
        if (attempt.measured && outcome == CommandOutcome.COMMAND_OUTCOME_ACCEPTED) {
            durableReply.recordNanos(completionNanos - attempt.sendNanos);
            long second = (completionNanos - measureStartNanos) / 1_000_000_000L;
            perSecond.computeIfAbsent("s" + Math.max(0, second), ignored -> new LongAdder())
                    .increment();
        }
    }

    private void drainInFlight() throws InterruptedException {
        long deadline = System.nanoTime() + options.drainSeconds * 1_000_000_000L;
        while (System.nanoTime() < deadline && !inflight.isEmpty()) {
            Thread.sleep(50);
        }
        for (Attempt attempt : new ArrayList<>(inflight.values())) {
            if (inflight.remove(attempt.commandId, attempt)) {
                inFlight.decrementAndGet();
                deadlines.increment();
                attempt.errorCode = "DRAIN_DEADLINE";
                recordUnresolved(attempt);
            }
        }
    }

    /** Keeps the durable re-resolution queue bounded during a saturated campaign. */
    private void recordUnresolved(Attempt attempt) {
        if (unresolved.size() >= 200_000) {
            droppedUnresolved.increment();
            return;
        }
        unresolved.add(attempt);
    }

    private void reconcile() {
        List<Attempt> pending = new ArrayList<>(unresolved);
        unresolved.clear();
        int resolved = 0;
        for (Attempt attempt : pending) {
            if (resolved >= options.resolveMax) {
                drainMissing.increment();
                errorCodes.merge("UNRESOLVED_NOT_SAMPLED", 1L, Long::sum);
                continue;
            }
            resolved++;
            if (attempt.errorCode == null || "DRAIN_DEADLINE".equals(attempt.errorCode)) {
                // already terminal by deadline/exhaustion? still attempt durable resolution
            }
            GetCommandRequest request = GetCommandRequest.newBuilder()
                    .setCommandId(attempt.commandId).setSessionId(options.session).build();
            try {
                CommandReceipt receipt = (attempt.side == Side.SIDE_BUY ? buyerBlocking : sellerBlocking)
                        .getCommand(request);
                attempt.result = receipt;
                drainResolved.increment();
                if (receipt.getOutcome() == CommandOutcome.COMMAND_OUTCOME_ACCEPTED) {
                    receiptExecutedLots.add(receipt.getExecutedLots());
                    receiptExecutionIds.add(receipt.getExecutionIdsCount());
                    if (attempt.measured) {
                        measuredAccepted.increment();
                        durableReply.recordNanos(System.nanoTime() - attempt.sendNanos);
                    }
                }
            } catch (StatusRuntimeException failure) {
                drainMissing.increment();
                errorCodes.merge("UNRESOLVED_" + failure.getStatus().getCode().name(), 1L, Long::sum);
            }
        }
    }

    private Map<String, Object> report(long endNanos) {
        double actualSeconds = Math.max(1.0, (endNanos - measureStartNanos) / 1_000_000_000.0);
        long measuredBusiness = measuredAccepted.sum() + measuredRejected.sum()
                + measuredDuplicates.sum() + measuredConflicts.sum();
        long missing = Math.max(0, measuredSent.sum() - measuredBusiness);
        Map<String, Object> counters = new LinkedHashMap<>();
        counters.put("scheduled_offers", (long) Math.ceil((options.warmupSeconds
                + options.durationSeconds) * options.rate));
        counters.put("warmup_sent", warmupSent.sum());
        counters.put("measured_sent", measuredSent.sum());
        counters.put("accepted", accepted.sum());
        counters.put("accepted_measured", measuredAccepted.sum());
        counters.put("rejected", rejected.sum());
        counters.put("duplicates", duplicates.sum());
        counters.put("conflicts", conflicts.sum());
        counters.put("capacity_rejections", capacityRejections.sum());
        counters.put("capacity_rejections_measured", capacityRejectionsMeasured.sum());
        counters.put("unavailable_measured", unavailableMeasured.sum());
        counters.put("deadline_exceeded_measured", deadlinesMeasured.sum());
        counters.put("other_errors_measured", otherErrorsMeasured.sum());
        counters.put("deadline_exceeded", deadlines.sum());
        counters.put("unavailable", unavailable.sum());
        counters.put("other_errors", otherErrors.sum());
        counters.put("generator_backpressure", generatorBackpressure.sum());
        counters.put("drain_resolved", drainResolved.sum());
        counters.put("drain_missing", drainMissing.sum());
        counters.put("unresolved_dropped", droppedUnresolved.sum());
        counters.put("measured_missing_commands", missing);
        counters.put("receipt_executed_lots", receiptExecutedLots.sum());
        counters.put("receipt_execution_ids", receiptExecutionIds.sum());
        Map<String, Object> window = new LinkedHashMap<>();
        window.put("warmup_seconds", options.warmupSeconds);
        window.put("duration_seconds", options.durationSeconds);
        window.put("actual_seconds", round(actualSeconds));
        window.put("offered_rate_per_second", options.rate);
        window.put("accepted_per_second", round(measuredAccepted.sum() / options.durationSeconds));
        window.put("sent_per_second", round(measuredSent.sum() / options.durationSeconds));
        Map<String, Object> histograms = new LinkedHashMap<>();
        histograms.put("send_lag", sendLag.toJson());
        histograms.put("durable_reply", durableReply.toJson());
        Map<String, Object> perSecondAccepted = new LinkedHashMap<>();
        perSecond.forEach((key, value) -> perSecondAccepted.put(key, value.sum()));
        Map<String, Object> generator = new LinkedHashMap<>();
        generator.put("max_inflight", options.maxInflight);
        generator.put("callback_threads", 8);
        generator.put("cpu_ms", ((com.sun.management.OperatingSystemMXBean)
                ManagementFactory.getOperatingSystemMXBean()).getProcessCpuTime() / 1_000_000L);
        generator.put("jvm", System.getProperty("java.version"));
        generator.put("placement", "same host, separate process");
        Map<String, Object> clock = new LinkedHashMap<>();
        clock.put("source", "System.nanoTime");
        clock.put("wall_epoch_ms", System.currentTimeMillis());
        Map<String, Object> traffic = new LinkedHashMap<>();
        traffic.put("sell_on_even", options.sellOnEven);
        traffic.put("crossing_every", options.crossingEvery);
        traffic.put("crossing_fraction", round(1.0 / options.crossingEvery));
        traffic.put("price_levels", options.priceLevels);
        traffic.put("price_ticks", options.priceTicks);
        traffic.put("lots", options.lots);
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("schema_version", 1);
        result.put("event", "certify_run");
        result.put("label", options.label);
        result.put("command_prefix", options.commandPrefix);
        result.put("target", options.target);
        result.put("session_id", options.session);
        result.put("traffic", traffic);
        result.put("counters", counters);
        result.put("window", window);
        result.put("histograms", histograms);
        result.put("per_second_accepted", perSecondAccepted);
        result.put("error_codes", new LinkedHashMap<>(errorCodes));
        result.put("generator", generator);
        result.put("clock", clock);
        return result;
    }

    private static void parkUntil(long targetNanos) {
        long remaining = targetNanos - System.nanoTime();
        if (remaining <= 0) {
            return;
        }
        if (remaining > 2_000_000L) {
            LockSupport.parkNanos(remaining - 1_000_000L);
        }
        while (System.nanoTime() < targetNanos) {
            Thread.onSpinWait();
        }
    }

    private static double round(double value) {
        return Math.round(value * 1000.0) / 1000.0;
    }

    private static final class Attempt {
        private final long index;
        private final String commandId;
        private final long sendNanos;
        private final boolean measured;
        private volatile long completionNanos;
        private volatile Side side = Side.SIDE_SELL;
        private volatile long priceTicks;
        private volatile boolean crossing;
        private volatile String errorCode;
        private volatile CommandReceipt result;

        private Attempt(long index, String commandId, long sendNanos, boolean measured) {
            this.index = index;
            this.commandId = commandId;
            this.sendNanos = sendNanos;
            this.measured = measured;
        }
    }

    private static final class Options {
        private String target = "127.0.0.1:7200";
        private String session = "fx1";
        private String sellerToken;
        private String buyerToken;
        private String symbol = "EURUSD";
        private String commandPrefix = "certify";
        private String label = "steady";
        private String output;
        private double rate = 5200.0;
        private long warmupSeconds = 120;
        private long durationSeconds = 600;
        private int maxInflight = 8192;
        private long deadlineMs = 5000;
        private long drainSeconds = 120;
        private long priceTicks = 12000;
        private long lots = 100;
        private int priceLevels = 20;
        private boolean sellOnEven = true;
        private int crossingEvery = 2;
        private int resolveMax = 5000;

        private static Options parse(String[] args) {
            Options options = new Options();
            for (int index = 0; index < args.length; index++) {
                String key = args[index];
                switch (key) {
                    case "--target" -> options.target = args[++index];
                    case "--session" -> options.session = args[++index];
                    case "--seller-token" -> options.sellerToken = args[++index];
                    case "--buyer-token" -> options.buyerToken = args[++index];
                    case "--symbol" -> options.symbol = args[++index];
                    case "--command-prefix" -> options.commandPrefix = args[++index];
                    case "--label" -> options.label = args[++index];
                    case "--out" -> options.output = args[++index];
                    case "--rate" -> options.rate = Double.parseDouble(args[++index]);
                    case "--warmup-seconds" -> options.warmupSeconds = Long.parseLong(args[++index]);
                    case "--duration-seconds" ->
                            options.durationSeconds = Long.parseLong(args[++index]);
                    case "--max-inflight" -> options.maxInflight = Integer.parseInt(args[++index]);
                    case "--deadline-ms" -> options.deadlineMs = Long.parseLong(args[++index]);
                    case "--drain-seconds" -> options.drainSeconds = Long.parseLong(args[++index]);
                    case "--price-ticks" -> options.priceTicks = Long.parseLong(args[++index]);
                    case "--lots" -> options.lots = Long.parseLong(args[++index]);
                    case "--price-levels" -> options.priceLevels = Integer.parseInt(args[++index]);
                    case "--sell-on-even" -> options.sellOnEven = Boolean.parseBoolean(args[++index]);
                    case "--resolve-max" ->
                            options.resolveMax = Integer.parseInt(args[++index]);
                    case "--crossing-every" ->
                            options.crossingEvery = Math.max(1, Integer.parseInt(args[++index]));
                    default -> throw new IllegalArgumentException("unknown option: " + key);
                }
            }
            if (options.sellerToken == null || options.buyerToken == null) {
                throw new IllegalArgumentException("--seller-token and --buyer-token are required");
            }
            if (options.rate <= 0 || options.durationSeconds <= 0) {
                throw new IllegalArgumentException("--rate and --duration-seconds must be positive");
            }
            return options;
        }
    }
}
