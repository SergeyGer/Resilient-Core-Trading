package com.resilientcore.gateway;

import org.junit.jupiter.api.Test;

import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

class GatewayConfigTest {
    @Test
    void parsesEngineEndpoints() {
        Map<String, String> endpoints = GatewayConfig.parseEndpoints(
                "engine-a=http://127.0.0.1:7101, engine-b=http://127.0.0.1:7102");
        assertEquals(2, endpoints.size());
        assertEquals("http://127.0.0.1:7101", endpoints.get("engine-a"));
        assertEquals("http://127.0.0.1:7102", endpoints.get("engine-b"));
    }

    @Test
    void rejectsMalformedEndpoints() {
        assertThrows(IllegalArgumentException.class, () -> GatewayConfig.parseEndpoints("engine-a"));
    }
}
