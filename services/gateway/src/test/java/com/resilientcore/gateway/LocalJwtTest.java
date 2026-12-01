package com.resilientcore.gateway;

import org.junit.jupiter.api.Test;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.Base64;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class LocalJwtTest {
    private static final String SECRET = "test-local-secret";

    private static String base64Url(byte[] raw) {
        return Base64.getUrlEncoder().withoutPadding().encodeToString(raw);
    }

    static String token(String client, String role, long expiresAtEpochSeconds, String secret) {
        String header = base64Url("{\"alg\":\"HS256\",\"typ\":\"JWT\"}".getBytes(StandardCharsets.UTF_8));
        String payload = base64Url(("{\"sub\":\"" + client + "\",\"role\":\"" + role
                + "\",\"iat\":" + Instant.now().getEpochSecond()
                + ",\"exp\":" + expiresAtEpochSeconds + "}").getBytes(StandardCharsets.UTF_8));
        String signingInput = header + "." + payload;
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(secret.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
            return signingInput + "." + base64Url(mac.doFinal(signingInput.getBytes(StandardCharsets.UTF_8)));
        } catch (Exception exception) {
            throw new IllegalStateException(exception);
        }
    }

    @Test
    void verifiesSignatureAndClaims() {
        LocalJwt jwt = new LocalJwt(SECRET);
        String token = token("B", "trader", Instant.now().getEpochSecond() + 60, SECRET);
        LocalJwt.Claims claims = jwt.verify(token);
        assertEquals("B", claims.clientId());
        assertEquals("trader", claims.role());
    }

    @Test
    void rejectsWrongSecret() {
        LocalJwt jwt = new LocalJwt(SECRET);
        String token = token("B", "trader", Instant.now().getEpochSecond() + 60, "another-secret");
        assertThrows(LocalJwt.AuthException.class, () -> jwt.verify(token));
    }

    @Test
    void rejectsExpiredToken() {
        LocalJwt jwt = new LocalJwt(SECRET);
        String token = token("B", "trader", Instant.now().getEpochSecond() - 5, SECRET);
        LocalJwt.AuthException failure = assertThrows(LocalJwt.AuthException.class, () -> jwt.verify(token));
        assertTrue(failure.getMessage().contains("expired"));
    }

    @Test
    void rejectsMalformedToken() {
        LocalJwt jwt = new LocalJwt(SECRET);
        assertThrows(LocalJwt.AuthException.class, () -> jwt.verify("not-a-jwt"));
        assertThrows(LocalJwt.AuthException.class, () -> jwt.verify(""));
    }
}
