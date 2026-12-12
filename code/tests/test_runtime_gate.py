import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / "controller"))

import os
os.environ.setdefault("RUN_ID", "a1b0-test-runtime")
os.environ.setdefault("TARGET_RPS_PER_POD", "20")
os.environ.setdefault("P90_GUARDRAIL_MS", "500")
os.environ.setdefault("FRESHNESS_SECONDS", "5")

import runtime  # noqa: E402


class SnapshotAdmissionTests(unittest.TestCase):
    def setUp(self):
        runtime.RUN_ID = "a1b0-test-runtime"
        runtime.STATE = runtime.State()
        self.now = 1000.0

    def test_accepts_valid_snapshot(self):
        problems = runtime.STATE.offer(
            {"run_id": "a1b0-test-runtime", "rps": 30.0, "p90_ms": 200.0,
             "timestamp": self.now, "window_id": "a1b0-test-runtime-w00001",
             "window_requests": 300, "window_duration_s": 10.0}, self.now)
        self.assertEqual(problems, [])
        self.assertIsNotNone(runtime.STATE.fresh(self.now))

    def test_rejects_wrong_run_identity(self):
        problems = runtime.STATE.offer(
            {"run_id": "a0b0-r1-s101", "rps": 30.0, "p90_ms": 200.0,
             "timestamp": self.now}, self.now)
        self.assertIn("run_identity_mismatch", problems)
        self.assertIsNone(runtime.STATE.fresh(self.now))

    def test_rejects_stale_and_non_finite(self):
        self.assertIn("stale_snapshot", runtime.STATE.offer(
            {"run_id": "a1b0-test-runtime", "rps": 30.0, "p90_ms": 200.0,
             "timestamp": self.now - 60}, self.now))
        self.assertIn("non_finite", runtime.STATE.offer(
            {"run_id": "a1b0-test-runtime", "rps": float("nan"), "p90_ms": 200.0,
             "timestamp": self.now}, self.now))

    def test_fresh_expires_after_freshness_bound(self):
        runtime.STATE.offer({"run_id": "a1b0-test-runtime", "rps": 30.0,
                             "p90_ms": 200.0, "timestamp": self.now,
                             "window_id": "a1b0-test-runtime-w00002",
                             "window_requests": 300, "window_duration_s": 10.0},
                            self.now)
        self.assertIsNotNone(runtime.STATE.fresh(self.now))
        self.assertIsNone(runtime.STATE.fresh(self.now + 6))

    def test_control_tick_holds_when_no_telemetry(self):
        runtime.ACTUATED = False
        records = []
        runtime.append_decision = records.append
        runtime.control_tick(self.now, scaler=None, replicas=1)
        self.assertEqual(records[0]["reason"], "metric_unavailable")
        self.assertFalse(records[0]["actuated"])


if __name__ == "__main__":
    unittest.main()
