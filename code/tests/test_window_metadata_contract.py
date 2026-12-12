import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "controller"))
from telemetry import TelemetryError, validate_window_metadata  # noqa: E402


class WindowMetadataContractTests(unittest.TestCase):
    def test_accepts_explicit_elapsed_denominator(self):
        payload = {
            "run_id": "a1b0-new-s102",
            "window_id": "a1b0-new-s102-w00001",
            "window_requests": 253,
            "window_duration_s": 10.0097,
            "rps": 253 / 10.0097,
            "p90_ms": 193.2,
            "timestamp": 1791267000.0,
        }
        metadata = validate_window_metadata(payload)
        self.assertEqual(metadata["window_requests"], 253)
        self.assertAlmostEqual(metadata["window_duration_s"], 10.0097)

    def test_rejects_missing_denominator(self):
        payload = {"window_id": "w1", "window_requests": 10, "rps": 1.0}
        with self.assertRaises(TelemetryError):
            validate_window_metadata(payload)

    def test_rejects_non_positive_or_inconsistent_denominator(self):
        base = {
            "window_id": "w1", "window_requests": 10,
            "window_duration_s": 10.0, "rps": 1.5,
        }
        with self.assertRaises(TelemetryError):
            validate_window_metadata({**base, "window_duration_s": 0})
        with self.assertRaises(TelemetryError):
            validate_window_metadata(base)


if __name__ == "__main__":
    unittest.main()
