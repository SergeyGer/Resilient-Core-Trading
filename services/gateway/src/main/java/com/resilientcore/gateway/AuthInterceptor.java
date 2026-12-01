package com.resilientcore.gateway;

import io.grpc.Context;
import io.grpc.Contexts;
import io.grpc.Metadata;
import io.grpc.ServerCall;
import io.grpc.ServerCallHandler;
import io.grpc.ServerInterceptor;
import io.grpc.Status;

/** Authenticates every call from the signed local JWT carried in the authorization metadata. */
final class AuthInterceptor implements ServerInterceptor {
    private final LocalJwt jwt;

    AuthInterceptor(LocalJwt jwt) {
        this.jwt = jwt;
    }

    @Override
    public <ReqT, RespT> ServerCall.Listener<ReqT> interceptCall(
            ServerCall<ReqT, RespT> call, Metadata headers, ServerCallHandler<ReqT, RespT> next) {
        String header = headers.get(GatewayConfig.AUTHORIZATION);
        if (header == null || !header.startsWith("Bearer ")) {
            call.close(Status.UNAUTHENTICATED.withDescription("missing bearer token"), new Metadata());
            return new ServerCall.Listener<>() {
            };
        }
        try {
            LocalJwt.Claims claims = jwt.verify(header.substring("Bearer ".length()).trim());
            Context context = Context.current().withValue(TradingService.PRINCIPAL, claims);
            return Contexts.interceptCall(context, call, headers, next);
        } catch (LocalJwt.AuthException invalid) {
            call.close(Status.UNAUTHENTICATED.withDescription(invalid.getMessage()), new Metadata());
            return new ServerCall.Listener<>() {
            };
        }
    }
}
