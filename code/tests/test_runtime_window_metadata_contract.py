"""End-to-end controller admission and decision-log metadata contract."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "controller"))
os.environ.setdefault("RUN_ID", "a1b0-test-runtime")
import runtime  # noqa: E402


class RuntimeWindowMetadataContractTests(unittest.TestCase):
    def setUp(self):
        runtime.RUN_ID = "a1b0-test-runtime"
        runtime.STATE = runtime.State()
        self.now = 1000.0
        self.payload = {
            "run_id": runtime.RUN_ID, "window_id": "w-0001",
            "window_requests": 300, "window_duration_s": 10.0,
            "rps": 30.0, "p90_ms": 200.0, "timestamp": self.now,
        }

    def test_metadata_survives_offer_and_take_unevaluated(self):
        self.assertEqual(runtime.STATE.offer(self.payload, self.now), [])
        snapshot = runtime.STATE.take_unevaluated(self.now)
        self.assertEqual(snapshot["window_id"], "w-0001")
        self.assertEqual(snapshot["window_requests"], 300)
        self.assertEqual(snapshot["window_duration_s"], 10.0)

    def test_metadata_is_copied_into_decision_record(self):
        runtime.STATE.offer(self.payload, self.now)
        records = []
        with patch.object(runtime, "append_decision", records.append), \
             patch.object(runtime.POLICY, "observe", return_value=type(
                 "Decision", (), {"action": "hold", "desired_replicas": 1,
                                  "reason": "in_deadband"})()):
            runtime.control_tick(self.now, replicas=1)
        record = records[0]
        self.assertEqual(record["window_id"], "w-0001")
        self.assertEqual(record["window_requests"], 300)
        self.assertEqual(record["window_duration_s"], 10.0)

    def test_rejects_missing_malformed_and_inconsistent_metadata(self):
        cases = [
            {k: v for k, v in self.payload.items() if k != "window_requests"},
            {**self.payload, "window_id": ""},
            {**self.payload, "window_requests": True},
            {**self.payload, "window_requests": 0},
            {**self.payload, "window_duration_s": 0},
            {**self.payload, "window_duration_s": float("nan")},
            {**self.payload, "rps": 29.0},
        ]
        for payload in cases:
            with self.subTest(payload=payload):
                runtime.STATE = runtime.State()
                self.assertTrue(runtime.STATE.offer(payload, self.now))
                self.assertIsNone(runtime.STATE.take_unevaluated(self.now))

    def test_rejects_duplicate_window_id(self):
        self.assertEqual(runtime.STATE.offer(self.payload, self.now), [])
        self.assertIn("duplicate_window_id", runtime.STATE.offer(
            {**self.payload, "timestamp": self.now + 1}, self.now + 1))


if __name__ == "__main__":
    unittest.main()
