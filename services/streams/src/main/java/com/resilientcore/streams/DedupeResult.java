package com.resilientcore.streams;

import com.resilientcore.contracts.avro.v1.ExecutionsCanonicalV1;
import com.resilientcore.contracts.avro.v1.IntegrityAlertsV1;

/** One outcome of the business deduplication step. */
record DedupeResult(ExecutionsCanonicalV1 canonical, IntegrityAlertsV1 integrity) {
    static DedupeResult canonical(ExecutionsCanonicalV1 value) {
        return new DedupeResult(value, null);
    }

    static DedupeResult integrity(IntegrityAlertsV1 value) {
        return new DedupeResult(null, value);
    }
}
