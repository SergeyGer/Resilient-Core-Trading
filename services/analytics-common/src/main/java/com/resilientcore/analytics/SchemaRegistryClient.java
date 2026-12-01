package com.resilientcore.analytics;

import com.resilientcore.domain.Json;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Minimal Schema Registry REST client.
 *
 * <p>Registers versioned value schemas with BACKWARD compatibility and resolves writer schema IDs
 * for decoding. No Confluent client dependency is needed: the wire format is the documented magic
 * byte plus four-byte schema ID followed by Avro binary.</p>
 */
public final class SchemaRegistryClient {
    private final String baseUrl;
    private final HttpClient http;
    private final Map<Integer, String> schemaCache = new ConcurrentHashMap<>();

    public SchemaRegistryClient(String baseUrl) {
        this.baseUrl = baseUrl.endsWith("/") ? baseUrl.substring(0, baseUrl.length() - 1) : baseUrl;
        this.http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
    }

    public String baseUrl() {
        return baseUrl;
    }

    /** Registers the schema under {@code <topic>-value} and returns its ID. */
    public int register(String topic, String schemaJson) {
        String subject = AvroTopics.subjectFor(topic);
        Map<String, Object> body = Json.object();
        body.put("schema", schemaJson);
        Map<String, Object> response = postJson("/subjects/" + subject + "/versions", body);
        if (response == null || response.get("id") == null) {
            throw new AnalyticsException("schema registration failed for " + subject);
        }
        int id = (int) Json.asLong(response.get("id"));
        schemaCache.put(id, schemaJson);
        return id;
    }

    /** Fetches the writer schema text for a schema ID (cached). */
    public String schemaById(int id) {
        return schemaCache.computeIfAbsent(id, key -> {
            Map<String, Object> response = getJson("/schemas/ids/" + key);
            if (response == null || response.get("schema") == null) {
                throw new AnalyticsException("cannot resolve schema id " + key);
            }
            return Json.asString(response.get("schema"));
        });
    }

    /** Sets BACKWARD compatibility for the topic's value subject. */
    public void configureBackwardCompatibility(String topic) {
        Map<String, Object> body = Json.object();
        body.put("compatibility", "BACKWARD");
        putJson("/config/" + AvroTopics.subjectFor(topic), body);
    }

    /** Fails fast when Schema Registry is not reachable. */
    public void awaitReady(int attempts, long delayMillis) {
        AnalyticsException last = null;
        for (int attempt = 0; attempt < attempts; attempt++) {
            try {
                sendAny("GET", "/subjects", null);
                return;
            } catch (AnalyticsException failure) {
                last = failure;
            }
            try {
                Thread.sleep(delayMillis);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                throw new AnalyticsException("interrupted while waiting for schema registry");
            }
        }
        throw last == null ? new AnalyticsException("schema registry unavailable") : last;
    }

    private Map<String, Object> postJson(String path, Map<String, Object> body) {
        return send("POST", path, Json.write(body));
    }

    private Map<String, Object> putJson(String path, Map<String, Object> body) {
        return send("PUT", path, Json.write(body));
    }

    private Map<String, Object> getJson(String path) {
        return send("GET", path, null);
    }

    private Map<String, Object> send(String method, String path, String body) {
        Object value = sendAny(method, path, body);
        return value == null ? new LinkedHashMap<>() : Json.asObject(value);
    }

    private Object sendAny(String method, String path, String body) {
        HttpRequest.Builder builder = HttpRequest.newBuilder(URI.create(baseUrl + path))
                .timeout(Duration.ofSeconds(10))
                .header("Accept", "application/vnd.schemaregistry.v1+json, application/json");
        if (body != null) {
            builder.header("Content-Type", "application/vnd.schemaregistry.v1+json")
                    .method(method, HttpRequest.BodyPublishers.ofString(body, StandardCharsets.UTF_8));
        } else {
            builder.method(method, HttpRequest.BodyPublishers.noBody());
        }
        try {
            HttpResponse<String> response = http.send(builder.build(), HttpResponse.BodyHandlers.ofString());
            if (response.statusCode() >= 300) {
                throw new AnalyticsException("schema registry " + method + " " + path
                        + " failed: HTTP " + response.statusCode() + " " + response.body());
            }
            if (response.body() == null || response.body().isBlank()) {
                return new LinkedHashMap<>();
            }
            return Json.parse(response.body());
        } catch (IOException | InterruptedException exception) {
            if (exception instanceof InterruptedException) {
                Thread.currentThread().interrupt();
            }
            throw new AnalyticsException("schema registry request failed: " + exception.getMessage());
        }
    }
}
