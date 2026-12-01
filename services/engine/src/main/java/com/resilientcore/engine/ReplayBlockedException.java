package com.resilientcore.engine;

/** Raised when durable history cannot be replayed safely; readiness must stay false. */
public final class ReplayBlockedException extends RuntimeException {
    private final long firstFailingSequence;

    public ReplayBlockedException(long firstFailingSequence, String message) {
        super(message);
        this.firstFailingSequence = firstFailingSequence;
    }

    public long firstFailingSequence() {
        return firstFailingSequence;
    }
}
