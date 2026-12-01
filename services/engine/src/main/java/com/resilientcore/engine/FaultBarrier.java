package com.resilientcore.engine;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.Instant;
import java.util.Locale;

/**
 * Test-only barriers at named commit and delivery boundaries.
 *
 * <p>Arming a barrier simulates process death at the exact protocol boundary (for example after
 * the PostgreSQL commit and before the reply reaches the client). The process halts without
 * running shutdown hooks so the durable state is exactly what the boundary produced.</p>
 */
public final class FaultBarrier {
    public static final String BEFORE_COMMIT = "before_commit";
    public static final String AFTER_COMMIT_BEFORE_REPLY = "after_commit_before_reply";
    public static final int HALT_CODE = 87;

    private final String armed;
    private final Long armedSequence;
    private final Path markerDir;

    private FaultBarrier(String armed, Long armedSequence, Path markerDir) {
        this.armed = armed;
        this.armedSequence = armedSequence;
        this.markerDir = markerDir;
    }

    public static FaultBarrier fromEnvironment() {
        String armed = System.getenv("FAULT_BARRIER");
        if (armed == null || armed.isBlank() || "none".equalsIgnoreCase(armed)) {
            return new FaultBarrier(null, null, null);
        }
        String sequence = System.getenv("FAULT_BARRIER_SEQUENCE");
        Long armedSequence = sequence == null || sequence.isBlank() ? null : Long.parseLong(sequence.trim());
        String marker = System.getenv("FAULT_MARKER_DIR");
        return new FaultBarrier(armed.trim(), armedSequence,
                marker == null || marker.isBlank() ? null : Path.of(marker));
    }

    /** Boundary hit for a specific command sequence; arms only when the sequence matches. */
    public void hit(String boundary, long sequence) {
        if (armedSequence != null && armedSequence != sequence) {
            return;
        }
        hit(boundary);
    }

    public boolean armed() {
        return armed != null;
    }

    public String armedBarrier() {
        return armed;
    }

    /** Called by the journal at every named boundary; halts the process when armed here. */
    public void hit(String boundary) {
        if (armed == null || !armed.equals(boundary)) {
            return;
        }
        String line = String.format(Locale.ROOT,
                "{\"fault_barrier_reached\":\"%s\",\"owner\":\"%s\",\"observed_at\":\"%s\"}%n",
                boundary, ownerLabel(), Instant.now());
        System.out.print(line);
        System.out.flush();
        if (markerDir != null) {
            try {
                Files.createDirectories(markerDir);
                Files.writeString(markerDir.resolve("barrier-" + boundary + ".reached"), line,
                        StandardOpenOption.CREATE, StandardOpenOption.APPEND);
            } catch (IOException ignored) {
                // Evidence marker is best effort; the halt is the primary signal.
            }
        }
        Runtime.getRuntime().halt(HALT_CODE);
    }

    private static String ownerLabel() {
        return System.getenv().getOrDefault("ENGINE_OWNER", "engine");
    }
}
