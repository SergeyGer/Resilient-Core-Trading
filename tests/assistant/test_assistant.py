"""Unit tests for the v2.0 assistant report pipeline (standard library only).

Run with: python3 -m unittest discover -s tests/assistant -v
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "assistant_service", ROOT / "services" / "assistant" / "assistant.py")
ASSISTANT = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = ASSISTANT
SPEC.loader.exec_module(ASSISTANT)


class ParseModelResponseTest(unittest.TestCase):
    def test_plain_json(self):
        parsed = ASSISTANT.parse_model_response(
            '{"cause":"engine_failure","summary":"lease lost","confidence":0.8,'
            '"sufficient":true,"missing_signals":[]}')
        self.assertEqual(parsed["cause"], "engine_failure")
        self.assertEqual(parsed["confidence"], 0.8)

    def test_fenced_json(self):
        parsed = ASSISTANT.parse_model_response(
            '```json\n{"cause":"stalled_analytics_consumer","summary":"lag",'
            '"confidence":0.7,"sufficient":true,"missing_signals":[]}\n```')
        self.assertEqual(parsed["cause"], "stalled_analytics_consumer")

    def test_unknown_cause_is_rejected(self):
        self.assertIsNone(ASSISTANT.parse_model_response(
            '{"cause":"fire","summary":"x","confidence":0.5}'))

    def test_confidence_is_clamped(self):
        parsed = ASSISTANT.parse_model_response(
            '{"cause":"engine_failure","summary":"x","confidence":9,'
            '"sufficient":true,"missing_signals":[]}')
        self.assertEqual(parsed["confidence"], 1.0)


class DeterministicHypothesisTest(unittest.TestCase):
    def test_engine_failure_signal(self):
        metrics = {"metric_engine_ready": [{"timestamp_ms": 1, "value": 0.0}]}
        hypothesis = ASSISTANT.deterministic_hypothesis([], metrics, [], [])
        self.assertEqual(hypothesis["cause"], "engine_failure")
        self.assertTrue(hypothesis["sufficient"])

    def test_stalled_consumer_signal(self):
        metrics = {"metric_engine_ready": [{"timestamp_ms": 1, "value": 1.0}],
                   "metric_streams_state": [{"timestamp_ms": 1, "value": 0.0}]}
        hypothesis = ASSISTANT.deterministic_hypothesis([], metrics, [], [])
        self.assertEqual(hypothesis["cause"], "stalled_analytics_consumer")

    def test_insufficient_evidence_abstains(self):
        hypothesis = ASSISTANT.deterministic_hypothesis(
            [], {}, [], ["metric_engine_ready", "metric_streams_state"])
        self.assertFalse(hypothesis["sufficient"])
        self.assertIn("metric_engine_ready", hypothesis["missing_signals"])


class ValidateReportTest(unittest.TestCase):
    def _report(self, **overrides):
        report = {
            "schema_version": 1,
            "incident_id": "incident-1",
            "revision": "initial",
            "interval": {"from_epoch_ms": 1000, "to_epoch_ms": 2000},
            "evidence_cutoff_epoch_ms": 2000,
            "generated_at_epoch_ms": 2001,
            "status": "CONFIDENT",
            "hypothesis": {"cause": "engine_failure", "summary": "x", "confidence": 0.8},
            "missing_signals": [],
            "evidence": [{"evidence_id": "ev|1", "type": "metric",
                          "catalogue_id": "metric_engine_ready",
                          "expression": "max(rct_engine_ready)",
                          "timestamp_ms": 1500, "summary": "0", "source": "prometheus"}],
            "runbook": {"id": "rb", "title": "t", "path": "docs/runbooks/x.md",
                        "revision": "abc"},
            "model": {"name": "qwen2.5:7b-instruct", "digest": "sha256:x", "runtime": "ollama",
                      "context_length": 1024, "token_budget": 96, "license": "Apache-2.0"},
            "deterministic_fallback": False,
            "queries": [{"catalogue_id": "metric_engine_ready",
                         "expression": "max(rct_engine_ready)",
                         "start_epoch_ms": 1000, "end_epoch_ms": 2000, "result_count": 1}],
        }
        report.update(overrides)
        return report

    def test_valid_report(self):
        self.assertEqual(ASSISTANT.validate_report(self._report()), [])

    def test_cutoff_mismatch(self):
        problems = ASSISTANT.validate_report(
            self._report(evidence_cutoff_epoch_ms=1500))
        self.assertTrue(any("cutoff" in problem for problem in problems))

    def test_evidence_outside_interval(self):
        report = self._report()
        report["evidence"][0]["timestamp_ms"] = 999
        problems = ASSISTANT.validate_report(report)
        self.assertTrue(any("outside the interval" in problem for problem in problems))

    def test_unknown_catalogue_id(self):
        report = self._report()
        report["evidence"][0]["catalogue_id"] = "not-in-catalogue"
        problems = ASSISTANT.validate_report(report)
        self.assertTrue(any("unknown catalogue" in problem for problem in problems))

    def test_insufficient_evidence_needs_missing_signals(self):
        report = self._report(status="INSUFFICIENT_EVIDENCE", missing_signals=[])
        problems = ASSISTANT.validate_report(report)
        self.assertTrue(any("missing signals" in problem for problem in problems))


class WebhookParsingTest(unittest.TestCase):
    def test_structured_incident_is_parsed(self):
        incidents = ASSISTANT.parse_webhook({"alerts": [{
            "labels": {"incident_id": "incident-7"},
            "annotations": {"witnessed_time_epoch_ms": "1700000000000"},
            "startsAt": "2026-01-01T00:00:00Z"}]})
        self.assertEqual(incidents[0]["incident_id"], "incident-7")
        self.assertEqual(incidents[0]["t0_ms"], 1700000000000)

    def test_missing_incident_id_is_ignored(self):
        self.assertEqual(ASSISTANT.parse_webhook({"alerts": [{"labels": {}}]}), [])

    def test_unsafe_incident_id_is_rejected(self):
        for candidate in ("../../etc/passwd", "..", ".", "a/b", "a\b", ""):
            with self.assertRaises(ValueError):
                ASSISTANT.validate_incident_id(candidate)

    def test_unsafe_webhook_incident_id_is_ignored(self):
        self.assertEqual(ASSISTANT.parse_webhook({"alerts": [{
            "labels": {"incident_id": "../../escape"},
            "annotations": {"witnessed_time_epoch_ms": "1700000000000"}}]}), [])

    def test_report_with_unsafe_incident_id_fails_validation(self):
        report = ValidateReportTest()._report(incident_id="../../escape")
        problems = ASSISTANT.validate_report(report)
        self.assertTrue(any("incident_id" in problem for problem in problems))


if __name__ == "__main__":
    unittest.main()
