package com.resilientcore.engine;

/** Raised when a command is submitted to a process that does not hold the write lease. */
public final class NotLeaderException extends EngineException {
    private final String owner;
    private final long epoch;

    public NotLeaderException(String message, String owner, long epoch) {
        super(message);
        this.owner = owner;
        this.epoch = epoch;
    }

    public String owner() {
        return owner;
    }

    public long epoch() {
        return epoch;
    }
}
