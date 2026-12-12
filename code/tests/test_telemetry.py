import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "controller"))
from telemetry import TelemetryError, read_snapshot, write_snapshot


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "live-telemetry.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_round_trip(self):
        write_snapshot(self.path, run_id="run-1", rps=42.5, p90_ms=250.0, timestamp=100.0)
        res = read_snapshot(self.path, expected_run_id="run-1", now=102.0, max_age_seconds=5.0)
        self.assertEqual(res["rps"], 42.5)
        self.assertEqual(res["p90_ms"], 250.0)
        self.assertAlmostEqual(res["age_seconds"], 2.0)

    def test_rejects_stale_data(self):
        write_snapshot(self.path, run_id="run-1", rps=42.5, p90_ms=250.0, timestamp=100.0)
        with self.assertRaises(TelemetryError):
            read_snapshot(self.path, expected_run_id="run-1", now=108.0, max_age_seconds=5.0)

    def test_rejects_run_identity_mismatch(self):
        write_snapshot(self.path, run_id="run-A", rps=10.0, p90_ms=100.0, timestamp=100.0)
        with self.assertRaises(TelemetryError):
            read_snapshot(self.path, expected_run_id="run-B", now=101.0)


if __name__ == "__main__":
    unittest.main()
