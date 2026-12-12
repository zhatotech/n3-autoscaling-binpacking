"""Regression tests for findings raised by the independent A1B0 audit."""
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "controller"))
os.environ.setdefault("RUN_ID", "a1b0-regression")

from autoscaler import Controller  # noqa: E402
from telemetry import TelemetryError, read_snapshot, write_snapshot  # noqa: E402

import runtime  # noqa: E402


class ConstructorValidationTests(unittest.TestCase):
    def test_rejects_invalid_parameters(self):
        for kwargs in (
            {"target_rps_per_pod": 0},
            {"target_rps_per_pod": -1},
            {"target_rps_per_pod": float("nan")},
            {"p90_guardrail_ms": 0},
            {"p90_guardrail_ms": float("inf")},
            {"min_replicas": 0},
            {"min_replicas": 5, "max_replicas": 2},
            {"scale_out_windows": 0},
            {"scale_in_windows": 0},
            {"ewma_alpha": 0},
            {"ewma_alpha": 1.5},
        ):
            base = {"target_rps_per_pod": 20, "p90_guardrail_ms": 500}
            base.update(kwargs)
            with self.assertRaises(ValueError, msg=f"accepted {kwargs}"):
                Controller(**base)

    def test_observe_fails_closed_on_invalid_types(self):
        controller = Controller(20, 500)
        for rps in ("abc", None, float("nan"), float("inf"), -5):
            decision = controller.observe(rps=rps, p90_ms=100.0, replicas=1)
            self.assertEqual(decision.reason, "metric_unavailable")
            self.assertEqual(decision.action, "hold")
        self.assertEqual(controller.observe(10, 100, "two").reason,
                         "invalid_replica_count")


class GuardrailSemanticsTests(unittest.TestCase):
    def test_guardrail_holds_all_actuation_per_frozen_protocol(self):
        controller = Controller(20, 500, scale_out_windows=1, scale_in_windows=1,
                                cooldown_windows=0, ewma_alpha=1.0)
        # Frozen protocol contract: p90 guardrail takes precedence and holds scale-out.
        decision = controller.observe(60, 900, 1)
        self.assertEqual(decision.reason, "p90_guardrail")
        self.assertEqual(decision.action, "hold")
        # It also holds scale-in.
        c2 = Controller(20, 500, scale_out_windows=1, scale_in_windows=1,
                        cooldown_windows=0, ewma_alpha=1.0)
        decision = c2.observe(1, 900, 3)
        self.assertEqual(decision.reason, "p90_guardrail")
        self.assertEqual(decision.action, "hold")


class SnapshotFreshnessTests(unittest.TestCase):
    def test_rejects_non_finite_timestamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "snap.json"
            path.write_text('{"run_id": "a1b0-regression", "rps": 10.0, '
                            '"p90_ms": 100.0, "timestamp": NaN}')
            with self.assertRaises(TelemetryError):
                read_snapshot(path, expected_run_id="a1b0-regression", now=1000.0)

    def test_rejects_negative_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "snap.json"
            write_snapshot(path, run_id="a1b0-regression", rps=10.0, p90_ms=100.0,
                           timestamp=1000.0)
            with self.assertRaises(TelemetryError):
                read_snapshot(path, expected_run_id="other-run", now=1000.0)


class DuplicateWindowTests(unittest.TestCase):
    def setUp(self):
        runtime.RUN_ID = "a1b0-regression"
        runtime.STATE = runtime.State()
        self.now = 1000.0

    def _payload(self, window_id="w1"):
        return {"run_id": "a1b0-regression", "rps": 60.0, "p90_ms": 100.0,
                "timestamp": self.now, "window_id": window_id,
                "window_requests": 600, "window_duration_s": 10.0}

    def test_each_window_evaluated_exactly_once(self):
        runtime.STATE.offer(self._payload(), self.now)
        self.assertIsNotNone(runtime.STATE.take_unevaluated(self.now))
        self.assertIsNone(runtime.STATE.take_unevaluated(self.now))

    def test_duplicate_window_is_not_counted_twice(self):
        runtime.STATE.offer(self._payload(), self.now)
        runtime.STATE.take_unevaluated(self.now)
        runtime.STATE.offer(self._payload(), self.now)
        self.assertIsNone(runtime.STATE.take_unevaluated(self.now))

    def test_non_finite_timestamp_rejected(self):
        payload = self._payload()
        payload["timestamp"] = float("nan")
        self.assertIn("non_finite", runtime.STATE.offer(payload, self.now))


if __name__ == "__main__":
    unittest.main()
