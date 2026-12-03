"""Negative and positive test vectors for the certification grader."""
import copy
import unittest

from grader import grade_bundle, grade_failover_trial, grade_steady_run

BASE_RUN = {
    "schema_version": 1,
    "event": "certify_run",
    "label": "steady",
    "counters": {
        "scheduled_offers": 3_120_000,
        "warmup_sent": 624_000,
        "measured_sent": 3_120_000,
        "accepted_measured": 3_100_000,
        "rejected": 0,
        "duplicates": 0,
        "conflicts": 0,
        "capacity_rejections": 0,
        "deadline_exceeded": 0,
        "unavailable": 0,
        "other_errors": 0,
        "measured_missing_commands": 0,
    },
    "window": {"warmup_seconds": 120, "duration_seconds": 600,
               "offered_rate_per_second": 5200, "accepted_per_second": 5166.7,
               "sent_per_second": 5200},
    "histograms": {
        "durable_reply": {"count": 3_100_000, "p99_us": 2_400_000.0},
        "send_lag": {"count": 3_120_000, "p99_us": 120.0},
    },
    "per_second_accepted": {"s0": 5200},
}
ENGINE = {"queue_wait": {"count": 100, "p99_us": 400.0},
          "match": {"count": 100, "p99_us": 1_200.0},
          "persist": {"count": 100, "p99_us": 3_000.0}}
GATEWAY_KAFKA = {"count": 1000, "p99_us": 9_000.0}
FRESHNESS = {"count": 100, "p95_us": 2_000_000.0}


def run(**overrides):
    value = copy.deepcopy(BASE_RUN)
    for key, replacement in overrides.items():
        value[key] = replacement
    return value


class SteadyGraderTest(unittest.TestCase):
    def test_all_measurements_pass(self):
        result = grade_steady_run(BASE_RUN, ENGINE, GATEWAY_KAFKA, FRESHNESS)
        self.assertEqual("PASS", result["verdict"])

    def test_empty_samples_are_blocked_not_zero(self):
        result = grade_steady_run(run(histograms={"durable_reply": {"count": 0, "p99_us": 0.0}}),
                                  ENGINE, GATEWAY_KAFKA, FRESHNESS)
        self.assertEqual("BLOCKED", result["verdict"])

    def test_missing_gateway_kafka_is_recorded_on_the_host_class(self):
        result = grade_steady_run(BASE_RUN, ENGINE, None, FRESHNESS)
        self.assertEqual("PASS", result["verdict"])

    def test_missing_gateway_kafka_is_blocked_on_the_performance_host(self):
        result = grade_steady_run(BASE_RUN, ENGINE, None, FRESHNESS, "performance")
        self.assertEqual("BLOCKED", result["verdict"])

    def test_missing_matching_instrument_is_blocked(self):
        result = grade_steady_run(BASE_RUN, {"queue_wait": {}, "match": {}}, GATEWAY_KAFKA,
                                  FRESHNESS)
        self.assertEqual("BLOCKED", result["verdict"])

    def test_missing_freshness_is_recorded_on_the_host_class(self):
        result = grade_steady_run(BASE_RUN, ENGINE, GATEWAY_KAFKA, None)
        self.assertEqual("PASS", result["verdict"])

    def test_rate_below_target_fails(self):
        stalled = copy.deepcopy(BASE_RUN["window"])
        stalled["accepted_per_second"] = 999.9
        result = grade_steady_run(run(window=stalled), ENGINE, GATEWAY_KAFKA, FRESHNESS)
        self.assertEqual("FAIL", result["verdict"])

    def test_rate_below_the_performance_target_fails(self):
        result = grade_steady_run(BASE_RUN, ENGINE, GATEWAY_KAFKA, FRESHNESS, "performance")
        self.assertEqual("FAIL", result["verdict"])

    def test_exactly_at_the_durable_p99_limit_fails(self):
        histograms = copy.deepcopy(BASE_RUN["histograms"])
        histograms["durable_reply"]["p99_us"] = 2_500_000.0
        result = grade_steady_run(run(histograms=histograms), ENGINE, GATEWAY_KAFKA, FRESHNESS)
        self.assertEqual("FAIL", result["verdict"])

    def test_performance_host_durable_limit_is_stricter(self):
        histograms = copy.deepcopy(BASE_RUN["histograms"])
        histograms["durable_reply"]["p99_us"] = 8_500.0
        result = grade_steady_run(run(histograms=histograms), ENGINE, GATEWAY_KAFKA,
                                  FRESHNESS, "performance")
        self.assertEqual("PASS", result["verdict"])

    def test_matching_at_the_limit_fails(self):
        engine = copy.deepcopy(ENGINE)
        engine["match"]["p99_us"] = 5_000.0
        result = grade_steady_run(BASE_RUN, engine, GATEWAY_KAFKA, FRESHNESS)
        self.assertEqual("FAIL", result["verdict"])

    def test_capacity_rejection_fails(self):
        counters = copy.deepcopy(BASE_RUN["counters"])
        counters["capacity_rejections"] = 1
        result = grade_steady_run(run(counters=counters), ENGINE, GATEWAY_KAFKA, FRESHNESS)
        self.assertEqual("FAIL", result["verdict"])

    def test_missing_commands_fail(self):
        counters = copy.deepcopy(BASE_RUN["counters"])
        counters["measured_missing_commands"] = 3
        result = grade_steady_run(run(counters=counters), ENGINE, GATEWAY_KAFKA, FRESHNESS)
        self.assertEqual("FAIL", result["verdict"])

    def test_warmup_only_archive_is_blocked(self):
        counters = copy.deepcopy(BASE_RUN["counters"])
        counters["measured_sent"] = 0
        counters["accepted_measured"] = 0
        result = grade_steady_run(run(counters=counters), ENGINE, GATEWAY_KAFKA, FRESHNESS)
        self.assertEqual("BLOCKED", result["verdict"])


class BundleGraderTest(unittest.TestCase):
    def test_one_failed_repetition_fails_the_bundle(self):
        failing_window = copy.deepcopy(BASE_RUN["window"])
        failing_window["accepted_per_second"] = 100.0
        runs = [{"generator": BASE_RUN, "engine_timings": ENGINE,
                 "gateway_kafka": GATEWAY_KAFKA, "freshness": FRESHNESS},
                {"generator": run(window=failing_window), "engine_timings": ENGINE,
                 "gateway_kafka": GATEWAY_KAFKA, "freshness": FRESHNESS}]
        trials = [{"rto_ms": 900, "rpo_missing": 0, "probes": [True, True, True]}] * 3
        for item in runs:
            item["replay"] = {"status": "OK", "last_sequence": 123}
            item["trade_reconciliation"] = {"matches": True}
        self.assertEqual("FAIL", grade_bundle(runs, failover_trials=trials)["verdict"])

    def test_missing_failover_trials_block_the_bundle(self):
        runs = [{"generator": BASE_RUN, "engine_timings": ENGINE,
                 "gateway_kafka": GATEWAY_KAFKA, "freshness": FRESHNESS,
                 "replay": {"status": "OK", "last_sequence": 123},
                 "trade_reconciliation": {"matches": True}}]
        self.assertEqual("BLOCKED", grade_bundle(runs)["verdict"])

    def test_missing_replay_evidence_blocks_the_bundle(self):
        runs = [{"generator": BASE_RUN, "engine_timings": ENGINE,
                 "gateway_kafka": GATEWAY_KAFKA, "freshness": FRESHNESS,
                 "trade_reconciliation": {"matches": True}}]
        trials = [{"rto_ms": 900, "rpo_missing": 0, "probes": [True, True, True]}] * 3
        bundle = grade_bundle(runs, failover_trials=trials)
        self.assertEqual("BLOCKED", bundle["verdict"])

    def test_failed_replay_fails_the_bundle(self):
        runs = [{"generator": BASE_RUN, "engine_timings": ENGINE,
                 "gateway_kafka": GATEWAY_KAFKA, "freshness": FRESHNESS,
                 "replay": {"status": "BLOCKED", "last_sequence": 123},
                 "trade_reconciliation": {"matches": True}}]
        trials = [{"rto_ms": 900, "rpo_missing": 0, "probes": [True, True, True]}] * 3
        self.assertEqual("FAIL", grade_bundle(runs, failover_trials=trials)["verdict"])

    def test_failed_trade_reconciliation_fails_the_bundle(self):
        runs = [{"generator": BASE_RUN, "engine_timings": ENGINE,
                 "gateway_kafka": GATEWAY_KAFKA, "freshness": FRESHNESS,
                 "replay": {"status": "OK", "last_sequence": 123},
                 "trade_reconciliation": {"matches": False}}]
        trials = [{"rto_ms": 900, "rpo_missing": 0, "probes": [True, True, True]}] * 3
        self.assertEqual("FAIL", grade_bundle(runs, failover_trials=trials)["verdict"])


class FailoverGraderTest(unittest.TestCase):
    def test_clean_trial_passes(self):
        result = grade_failover_trial({"rto_ms": 1200, "rpo_missing": 0,
                                       "probes": [True, True, True]})
        self.assertEqual("PASS", result["verdict"])

    def test_slow_rto_fails(self):
        result = grade_failover_trial({"rto_ms": 3000, "rpo_missing": 0,
                                       "probes": [True, True, True]})
        self.assertEqual("FAIL", result["verdict"])

    def test_missing_acknowledged_command_fails(self):
        result = grade_failover_trial({"rto_ms": 900, "rpo_missing": 1,
                                       "probes": [True, True, True]})
        self.assertEqual("FAIL", result["verdict"])


if __name__ == "__main__":
    unittest.main()
