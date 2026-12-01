package com.resilientcore.analytics;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.Instant;
import java.util.Locale;

/**
 * Test-only fault barrier for the analytical pipeline.
 *
 * <p>Armed with {@code FAULT_BARRIER}, optionally limited to one command sequence with
 * {@code FAULT_BARRIER_SEQUENCE}, and halted processes write a witness marker when
 * {@code FAULT_MARKER_DIR} is set. The process halts without shutdown hooks so the durable
 * evidence is exactly the boundary state.</p>
 */
public final class FaultPoint {
    public static final String BEFORE_PUBLISH = "before_publish";
    public static final String AFTER_ACK_BEFORE_CURSOR = "after_ack_before_cursor";
    public static final int HALT_CODE = 88;

    private final String armed;
    private final Long armedSequence;
    private final String armedEventType;
    private final Path markerDir;

    private FaultPoint(String armed, Long armedSequence, String armedEventType, Path markerDir) {
        this.armed = armed;
        this.armedSequence = armedSequence;
        this.armedEventType = armedEventType;
        this.markerDir = markerDir;
    }

    public static FaultPoint fromEnvironment() {
        String armed = System.getenv("FAULT_BARRIER");
        if (armed == null || armed.isBlank() || "none".equalsIgnoreCase(armed)) {
            return new FaultPoint(null, null, null, null);
        }
        String sequence = System.getenv("FAULT_BARRIER_SEQUENCE");
        Long armedSequence = sequence == null || sequence.isBlank() ? null : Long.parseLong(sequence.trim());
        String eventType = System.getenv("FAULT_BARRIER_EVENT_TYPE");
        String marker = System.getenv("FAULT_MARKER_DIR");
        return new FaultPoint(armed.trim(), armedSequence,
                eventType == null || eventType.isBlank() ? null : eventType.trim(),
                marker == null || marker.isBlank() ? null : Path.of(marker));
    }

    public void hit(String boundary, long sequence) {
        hit(boundary, sequence, null);
    }

    public void hit(String boundary, long sequence, String eventType) {
        if (armed == null || !armed.equals(boundary)) {
            return;
        }
        if (armedSequence != null && armedSequence != sequence) {
            return;
        }
        if (armedEventType != null && !armedEventType.equalsIgnoreCase(eventType)) {
            return;
        }
        String line = String.format(Locale.ROOT,
                "{\"fault_barrier_reached\":\"%s\",\"sequence\":%d,\"event_type\":\"%s\","
                        + "\"observed_at\":\"%s\"}%n",
                boundary, sequence, eventType == null ? "" : eventType, Instant.now());
        System.out.print(line);
        System.out.flush();
        if (markerDir != null) {
            try {
                Files.createDirectories(markerDir);
                Files.writeString(markerDir.resolve("barrier-" + boundary + ".reached"), line,
                        StandardOpenOption.CREATE, StandardOpenOption.APPEND);
            } catch (IOException ignored) {
                // The halt is the primary signal.
            }
        }
        Runtime.getRuntime().halt(HALT_CODE);
    }
}
