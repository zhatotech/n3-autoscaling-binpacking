import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("reconcile_metric_amendment", ROOT / "tools" / "reconcile_metric.py")
reconcile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reconcile)


class ReconciliationAmendmentTests(unittest.TestCase):
    def setUp(self):
        self.replayed = [
            {"window_id": "run-w00001", "rps": 26.0, "p90_ms": 10.0, "n": 260},
            {"window_id": "run-w00002", "rps": 26.0, "p90_ms": 10.0, "n": 260},
        ]
        self.observed = [
            {"window_id": "run-w00001", "rps": 26.098, "p90_ms": 10.0005,
             "window_requests": 260, "window_duration_s": 260 / 26.098},
            {"window_id": "run-w00002", "rps": 25.902, "p90_ms": 10.0,
             "window_requests": 260, "window_duration_s": 260 / 25.902},
        ]

    def test_amended_protocol_passes_quantized_rps_with_exact_counts(self):
        result = reconcile.reconcile_windows(
            self.replayed, self.observed,
            protocol=reconcile.RECON_AMENDMENT_20261008,
            rps_tolerance=reconcile.AMENDED_RPS_TOLERANCE,
            p90_tolerance=reconcile.APPROVED_P90_TOLERANCE_MS,
        )
        self.assertEqual(result["verdict"], "RECONCILIATION_PASS")

    def test_legacy_default_keeps_strict_rps_gate(self):
        result = reconcile.reconcile_windows(
            self.replayed, self.observed,
            p90_tolerance=reconcile.APPROVED_P90_TOLERANCE_MS,
        )
        self.assertEqual(result["verdict"], "RECONCILIATION_FAIL")

    def test_amended_protocol_rejects_total_count_mismatch(self):
        observed = [dict(item) for item in self.observed]
        observed[1]["window_requests"] = 261
        result = reconcile.reconcile_windows(
            self.replayed, observed,
            protocol=reconcile.RECON_AMENDMENT_20261008,
            rps_tolerance=reconcile.AMENDED_RPS_TOLERANCE,
            p90_tolerance=reconcile.APPROVED_P90_TOLERANCE_MS,
        )
        self.assertEqual(result["verdict"], "RECONCILIATION_FAIL")

    def test_unknown_protocol_and_unapproved_amended_tolerance_fail_closed(self):
        for protocol, tolerance in (("UNAPPROVED", 0.1),
                                    (reconcile.RECON_AMENDMENT_20261008, 0.101)):
            result = reconcile.reconcile_windows(
                self.replayed, self.observed, protocol=protocol,
                rps_tolerance=tolerance,
                p90_tolerance=reconcile.APPROVED_P90_TOLERANCE_MS,
            )
            self.assertEqual(result["verdict"], "RECONCILIATION_FAIL")

    def test_amended_protocol_rejects_missing_window(self):
        result = reconcile.reconcile_windows(
            self.replayed, self.observed[:1],
            protocol=reconcile.RECON_AMENDMENT_20261008,
            rps_tolerance=reconcile.AMENDED_RPS_TOLERANCE,
            p90_tolerance=reconcile.APPROVED_P90_TOLERANCE_MS,
        )
        self.assertEqual(result["verdict"], "RECONCILIATION_FAIL")


if __name__ == "__main__":
    unittest.main()
