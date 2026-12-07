package com.resilientcore.gateway;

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
import io.grpc.Context;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.grpc.stub.StreamObserver;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Semaphore;

/**
 * Client-facing gRPC service.
 *
 * <p>Responsibilities: authenticate the principal, apply admission control, enforce role
 * permissions, route the command to the current writer with the original command ID, and return
 * the durable receipt. An uncommitted or unusable journal produces UNAVAILABLE so that the client
 * treats the outcome as unknown and retries with the same ID.</p>
 */
final class TradingService extends TradingGatewayGrpc.TradingGatewayImplBase {
    static final Context.Key<LocalJwt.Claims> PRINCIPAL = Context.key("principal");

    private static final Set<String> ALLOWED_ROLES = Set.of("trader", "viewer", "operator");
    private static final int MAX_IN_FLIGHT = 2048;

    private final GatewayConfig config;
    private final LeaderRouter router;
    private final TokenBucket admission;
    private final Semaphore inFlight;

    TradingService(GatewayConfig config, LeaderRouter router) {
        this.config = config;
        this.router = router;
        this.admission = new TokenBucket(config.admissionBurst(), config.admissionRatePerSecond());
        this.inFlight = new Semaphore(Math.min(MAX_IN_FLIGHT, config.admissionMaxInflight()));
    }

    @Override
    public void placeLimit(PlaceLimitRequest request, StreamObserver<CommandReceipt> observer) {
        try {
            LocalJwt.Claims claims = requireRole("PlaceLimit", false);
            try (AdmissionPermit permit = enter(claims.clientId())) {
            requireText(request.getCommandId(), "command_id");
            if (request.getSide() == Side.SIDE_UNSPECIFIED) {
                throw Status.INVALID_ARGUMENT.withDescription("side is required").asRuntimeException();
            }
            if (request.getPriceTicks() <= 0 || request.getQuantityLots() <= 0) {
                throw Status.INVALID_ARGUMENT
                        .withDescription("positive integral price_ticks and quantity_lots are required")
                        .asRuntimeException();
            }
            Map<String, Object> command = Json.object();
            command.put("operation", "PlaceLimit");
            command.put("book_id", bookId(request.getSymbol()));
            command.put("session_id", sessionId(request.getSessionId()));
            command.put("client_id", claims.clientId());
            command.put("command_id", request.getCommandId());
            command.put("side", request.getSide() == Side.SIDE_BUY ? "BUY" : "SELL");
            command.put("price_ticks", request.getPriceTicks());
            command.put("quantity_lots", request.getQuantityLots());
            command.put("_ingress_epoch_ms", System.currentTimeMillis());
            Map<String, Object> receipt = router.submit(command);
            observer.onNext(toReceipt(receipt));
            observer.onCompleted();
            }
        } catch (RuntimeException failure) {
            observer.onError(toStatus(failure));
        }
    }

    @Override
    public void cancelOrder(CancelOrderRequest request, StreamObserver<CommandReceipt> observer) {
        try {
            LocalJwt.Claims claims = requireRole("CancelOrder", false);
            try (AdmissionPermit permit = enter(claims.clientId())) {
            requireText(request.getCommandId(), "command_id");
            requireText(request.getOrderId(), "order_id");
            Map<String, Object> command = Json.object();
            command.put("operation", "CancelOrder");
            command.put("book_id", config.bookId());
            command.put("session_id", sessionId(request.getSessionId()));
            command.put("client_id", claims.clientId());
            command.put("command_id", request.getCommandId());
            command.put("order_id", request.getOrderId());
            command.put("_ingress_epoch_ms", System.currentTimeMillis());
            Map<String, Object> receipt = router.submit(command);
            observer.onNext(toReceipt(receipt));
            observer.onCompleted();
            }
        } catch (RuntimeException failure) {
            observer.onError(toStatus(failure));
        }
    }

    @Override
    public void getCommand(GetCommandRequest request, StreamObserver<CommandReceipt> observer) {
        try {
            LocalJwt.Claims claims = requireRole("GetCommand", true);
            try (AdmissionPermit permit = enter(claims.clientId())) {
            requireText(request.getCommandId(), "command_id");
            String query = "client_id=" + encode(claims.clientId())
                    + "&command_id=" + encode(request.getCommandId());
            // The engine exposes POST /v1/commands and GET /v1/commands/{client}/{command};
            // the trailing slash selects the read handler while the query carries the lookup keys.
            Map<String, Object> view = router.get("/v1/commands/", query);
            Map<String, Object> receipt = Json.asObject(view.get("receipt"));
            observer.onNext(toReceipt(receipt));
            observer.onCompleted();
            }
        } catch (RuntimeException failure) {
            observer.onError(toStatus(failure));
        }
    }

    @Override
    public void getOrder(GetOrderRequest request, StreamObserver<OrderState> observer) {
        try {
            LocalJwt.Claims claims = requireRole("GetOrder", true);
            try (AdmissionPermit permit = enter(claims.clientId())) {
            requireText(request.getOrderId(), "order_id");
            String query = "client_id=" + encode(claims.clientId()) + "&role=" + encode(claims.role())
                    + "&order_id=" + encode(request.getOrderId());
            Map<String, Object> view = router.get("/v1/orders", query);
            observer.onNext(toOrderState(view));
            observer.onCompleted();
            }
        } catch (RuntimeException failure) {
            observer.onError(toStatus(failure));
        }
    }

    @Override
    public void getBookStatus(GetBookStatusRequest request, StreamObserver<BookStatus> observer) {
        try {
            LocalJwt.Claims claims = requireRole("GetBookStatus", true);
            try (AdmissionPermit permit = enter(claims.clientId())) {
            Map<String, Object> status = router.status();
            BookStatus.Builder builder = BookStatus.newBuilder();
            builder.setBookId(Json.asString(status.get("book_id")));
            builder.setSessionId(Json.asString(status.get("session_id")));
            builder.setOwner(text(status.get("owner")));
            builder.setEpoch(longValue(status.get("epoch")));
            builder.setLeaseExpired(Boolean.TRUE.equals(status.get("lease_expired")));
            builder.setLastSequence(longValue(status.get("last_sequence")));
            builder.setBookHash(text(status.get("book_hash")));
            builder.setLeaderReady(Boolean.TRUE.equals(status.get("leader_ready")));
            builder.setReplicaWatermark(longValue(status.get("replica_watermark")));
            builder.setJournalState(text(status.get("journal_state")));
            observer.onNext(builder.build());
            observer.onCompleted();
            }
        } catch (RuntimeException failure) {
            observer.onError(toStatus(failure));
        }
    }

    // ---------------------------------------------------------------- security

    private LocalJwt.Claims requireRole(String method, boolean readOnlyAllowed) {
        LocalJwt.Claims claims = PRINCIPAL.get();
        if (claims == null || !ALLOWED_ROLES.contains(claims.role())) {
            throw Status.PERMISSION_DENIED.withDescription("unknown or missing principal role").asRuntimeException();
        }
        if (!readOnlyAllowed && !"trader".equals(claims.role()) && !"operator".equals(claims.role())) {
            throw Status.PERMISSION_DENIED
                    .withDescription("role " + claims.role() + " may not submit " + method)
                    .asRuntimeException();
        }
        return claims;
    }

    /** Acquires admission for one call; close the lease to release the bounded queue slot. */
    private AdmissionPermit enter(String clientId) {
        if (!admission.tryAcquire(clientId)) {
            throw Status.RESOURCE_EXHAUSTED
                    .withDescription("client rate limit exceeded; retry with the same command ID")
                    .asRuntimeException();
        }
        if (!inFlight.tryAcquire()) {
            throw Status.RESOURCE_EXHAUSTED
                    .withDescription("gateway ingress queue is full; retry with the same command ID")
                    .asRuntimeException();
        }
        return new AdmissionPermit(inFlight);
    }

    /** Releases the bounded ingress-queue slot. */
    private static final class AdmissionPermit implements AutoCloseable {
        private final Semaphore semaphore;
        private boolean released;

        private AdmissionPermit(Semaphore semaphore) {
            this.semaphore = semaphore;
        }

        @Override
        public void close() {
            if (!released) {
                released = true;
                semaphore.release();
            }
        }
    }

    // ---------------------------------------------------------------- mapping

    private CommandReceipt toReceipt(Map<String, Object> receipt) {
        CommandReceipt.Builder builder = CommandReceipt.newBuilder();
        builder.setCommandId(text(receipt.get("command_id")));
        builder.setCommandSequence(longValue(receipt.get("command_seq")));
        builder.setOutcome(outcome(text(receipt.get("outcome"))));
        builder.setBookId(text(receipt.get("book_id")));
        builder.setSessionId(text(receipt.get("session_id")));
        builder.setClientId(text(receipt.get("client_id")));
        builder.setOrderId(text(receipt.get("order_id")));
        builder.setExecutedLots(longValue(receipt.get("executed_lots")));
        builder.setRemainingLots(longValue(receipt.get("remaining_lots")));
        builder.setCancelledLots(longValue(receipt.get("cancelled_lots")));
        for (Object executionId : list(receipt.get("execution_ids"))) {
            builder.addExecutionIds(text(executionId));
        }
        builder.setReason(text(receipt.get("reason")));
        builder.setRequestDigest(text(receipt.get("request_digest")));
        builder.setBusinessOutcome(text(receipt.get("business_outcome")));
        builder.setBusinessOutcomeUnknownReason(text(receipt.get("business_outcome_unknown_reason")));
        builder.setExistingSessionId(text(receipt.get("existing_session_id")));
        builder.setExistingCommandSeq(longValue(receipt.get("existing_command_seq")));
        builder.setEpoch(longValue(receipt.get("_epoch")));
        builder.setServedBy(text(receipt.get("_served_by")));
        Object deliveryValue = receipt.get("delivery");
        if (deliveryValue instanceof java.util.Map<?, ?> delivery) {
            com.resilientcore.contracts.gateway.v1.DeliveryMetadata.Builder metadata =
                    com.resilientcore.contracts.gateway.v1.DeliveryMetadata.newBuilder();
            metadata.setVersion((int) longValue(delivery.get("version")));
            metadata.setServedBy(text(delivery.get("served_by")));
            metadata.setEpoch(longValue(delivery.get("epoch")));
            metadata.setRetry(Boolean.TRUE.equals(delivery.get("retry")));
            metadata.setDuplicateDelivery(
                    Boolean.TRUE.equals(delivery.get("duplicate_delivery")));
            metadata.setResponseServedBy(text(delivery.get("response_served_by")));
            metadata.setResponseEpoch(longValue(delivery.get("response_epoch")));
            builder.setDelivery(metadata.build());
        }
        return builder.build();
    }

    private OrderState toOrderState(Map<String, Object> view) {
        OrderState.Builder builder = OrderState.newBuilder();
        builder.setOrderId(text(view.get("order_id")));
        builder.setAccount(text(view.get("account")));
        builder.setSide(text(view.get("side")));
        builder.setPriceTicks(longValue(view.get("price_ticks")));
        builder.setQuantityLots(longValue(view.get("quantity_lots")));
        builder.setExecutedLots(longValue(view.get("executed_lots")));
        builder.setCancelledLots(longValue(view.get("cancelled_lots")));
        builder.setRemainingLots(longValue(view.get("remaining_lots")));
        builder.setStatus(text(view.get("status")));
        builder.setSequence(longValue(view.get("sequence")));
        return builder.build();
    }

    private static CommandOutcome outcome(String value) {
        return switch (value == null ? "" : value) {
            case "ACCEPTED" -> CommandOutcome.COMMAND_OUTCOME_ACCEPTED;
            case "DUPLICATE" -> CommandOutcome.COMMAND_OUTCOME_DUPLICATE;
            case "REJECTED" -> CommandOutcome.COMMAND_OUTCOME_REJECTED;
            case "CONFLICT" -> CommandOutcome.COMMAND_OUTCOME_CONFLICT;
            default -> CommandOutcome.COMMAND_OUTCOME_UNSPECIFIED;
        };
    }

    private String bookId(String symbol) {
        return symbol == null || symbol.isBlank() ? config.bookId() : symbol;
    }

    private String sessionId(String requested) {
        return requested == null || requested.isBlank() ? config.sessionId() : requested;
    }

    private static void requireText(String value, String field) {
        if (value == null || value.isBlank()) {
            throw Status.INVALID_ARGUMENT.withDescription(field + " is required").asRuntimeException();
        }
    }

    private RuntimeException toStatus(RuntimeException failure) {
        if (failure instanceof StatusRuntimeException) {
            return failure;
        }
        if (failure instanceof LeaderRouter.RouterException routerFailure) {
            String detail = text(routerFailure.body().get("detail"));
            return switch (routerFailure.httpStatus()) {
                case 409 -> Status.ALREADY_EXISTS
                        .withDescription("IDEMPOTENCY_CONFLICT: " + detail).asRuntimeException();
                case 400 -> Status.INVALID_ARGUMENT.withDescription(detail).asRuntimeException();
                case 404 -> Status.NOT_FOUND.withDescription(detail).asRuntimeException();
                case 403 -> Status.PERMISSION_DENIED.withDescription(detail).asRuntimeException();
                default -> Status.UNAVAILABLE.withDescription(detail).asRuntimeException();
            };
        }
        return Status.INTERNAL.withDescription(failure.getMessage()).asRuntimeException();
    }

    private static String text(Object value) {
        return value == null ? "" : String.valueOf(value);
    }

    private static long longValue(Object value) {
        if (value == null) {
            return 0L;
        }
        if (value instanceof Number number) {
            return number.longValue();
        }
        try {
            return Long.parseLong(String.valueOf(value));
        } catch (NumberFormatException invalid) {
            return 0L;
        }
    }

    @SuppressWarnings("unchecked")
    private static List<Object> list(Object value) {
        if (value instanceof List<?> values) {
            return (List<Object>) values;
        }
        return List.of();
    }

    private static String encode(String value) {
        return java.net.URLEncoder.encode(value, java.nio.charset.StandardCharsets.UTF_8);
    }
}
