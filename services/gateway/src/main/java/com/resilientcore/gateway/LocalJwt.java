package com.resilientcore.gateway;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Instant;
import java.util.Base64;
import java.util.Map;

import com.resilientcore.domain.Json;

/**
 * Signed local JWT verification (HS256).
 *
 * <p>The demonstrator issues synthetic local tokens only; the secret is a local test credential.
 * Verification checks the algorithm, the signature and the expiry, and yields the client ID and
 * role used for authorization.</p>
 */
final class LocalJwt {
    private final String secret;

    LocalJwt(String secret) {
        if (secret == null || secret.isBlank()) {
            throw new IllegalArgumentException("LOCAL_JWT_SECRET must be configured");
        }
        this.secret = secret;
    }

    record Claims(String clientId, String role, long expiresAtEpochSeconds) {
    }

    static final class AuthException extends RuntimeException {
        AuthException(String message) {
            super(message);
        }
    }

    Claims verify(String token) {
        if (token == null || token.isBlank()) {
            throw new AuthException("missing bearer token");
        }
        String[] parts = token.split("\\.");
        if (parts.length != 3) {
            throw new AuthException("malformed JWT");
        }
        byte[] expected = sign(parts[0] + "." + parts[1]);
        byte[] provided;
        try {
            provided = Base64.getUrlDecoder().decode(parts[2]);
        } catch (IllegalArgumentException invalid) {
            throw new AuthException("malformed JWT signature encoding");
        }
        if (!MessageDigest.isEqual(expected, provided)) {
            throw new AuthException("invalid JWT signature");
        }
        Map<String, Object> header = Json.asObject(Json.parse(decode(parts[0])));
        if (!"HS256".equals(Json.stringOrNull(header.get("alg")))) {
            throw new AuthException("unsupported JWT algorithm");
        }
        Map<String, Object> payload = Json.asObject(Json.parse(decode(parts[1])));
        String clientId = Json.stringOrNull(payload.get("sub"));
        String role = Json.stringOrNull(payload.get("role"));
        if (clientId == null || role == null) {
            throw new AuthException("JWT is missing sub or role");
        }
        long expires = payload.get("exp") == null ? 0L : Json.asLong(payload.get("exp"));
        if (expires != 0L && Instant.now().getEpochSecond() > expires) {
            throw new AuthException("JWT has expired");
        }
        return new Claims(clientId, role, expires);
    }

    private byte[] sign(String signingInput) {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(secret.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
            return mac.doFinal(signingInput.getBytes(StandardCharsets.UTF_8));
        } catch (Exception exception) {
            throw new IllegalStateException("cannot sign JWT", exception);
        }
    }

    private static String decode(String part) {
        try {
            return new String(Base64.getUrlDecoder().decode(part), StandardCharsets.UTF_8);
        } catch (IllegalArgumentException invalid) {
            throw new AuthException("malformed JWT segment");
        }
    }
}
