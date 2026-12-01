package com.resilientcore.streams;

import com.resilientcore.contracts.avro.v1.AlertsV1;
import com.resilientcore.contracts.avro.v1.DataQualityV1;
import com.resilientcore.contracts.avro.v1.TurnoverV1;

import java.util.List;

/** Output of the post-trade limit monitor for one canonical fill. */
record MonitorResult(TurnoverV1 turnover, List<AlertsV1> alerts, List<DataQualityV1> dataQuality) {
    static MonitorResult of(TurnoverV1 turnover, List<AlertsV1> alerts) {
        return new MonitorResult(turnover, alerts, List.of());
    }

    static MonitorResult dataQuality(DataQualityV1 event) {
        return new MonitorResult(null, List.of(), List.of(event));
    }
}
