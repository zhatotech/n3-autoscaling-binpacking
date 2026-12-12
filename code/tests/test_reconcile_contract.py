"""Regression lock for the metric reconciliation contract.

Validates that replay_windows faithfully reconstructs windows from
raw-latency.csv, that a tampered decisions.jsonl is detected, and that the
real sealed pilot bundle reconciles exactly.
"""
import csv
import datetime as dt
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "controller"))

spec = importlib.util.spec_from_file_location("reconcile_metric",
                                              ROOT / "tools" / "reconcile_metric.py")
reconcile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reconcile)


def build_bundle(root: Path, tamper=False):
    raw = root / "raw"
    ctrl = root / "controller"
    raw.mkdir(parents=True)
    ctrl.mkdir(parents=True)

    t0 = dt.datetime(2026, 10, 6, 6, 0, 0, tzinfo=dt.timezone.utc)
    rows = []
    for w in range(3):
        for i in range(20):
            ts = t0 + dt.timedelta(seconds=w * 10.0 + (i / 20.0) * 10.0)
            rows.append((ts.isoformat(), 100.0 + i))
    rows.append(((t0 + dt.timedelta(seconds=30.001)).isoformat(), 100.0))

    with (raw / "raw-latency.csv").open("w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=["timestamp_utc", "latency_ms"])
        wr.writeheader()
        for ts, ms in rows:
            wr.writerow({"timestamp_utc": ts, "latency_ms": ms})

    canonical = reconcile.replay_windows(raw / "raw-latency.csv")
    decisions = []
    for i, w in enumerate(canonical):
        rps = w["rps"] * (100.0 if (tamper and i == 0) else 1.0)
        decisions.append({
            "timestamp": 1791267000 + i * 10,
            "run_id": "test",
            "action": "hold",
            "desired_replicas": 1,
            "current_replicas": 1,
            "reason": "in_deadband",
            "rps_total": rps,
            "p90_ms": w["p90_ms"],
            "rps_per_pod": rps,
            "actuated": False,
        })
    (ctrl / "decisions.jsonl").write_text(
        "\n".join(json.dumps(d) for d in decisions) + "\n")
    return root


class ReconcileContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_faithful_decision_log_reconciles(self):
        build_bundle(self.root)
        replayed = reconcile.replay_windows(self.root / "raw" / "raw-latency.csv")
        observed = reconcile.observed_windows(self.root / "controller" / "decisions.jsonl")
        self.assertEqual(len(replayed), len(observed))
        self.assertGreater(len(replayed), 0)
        for a, b in zip(replayed, observed):
            self.assertAlmostEqual(a["rps"], b["rps"], delta=1e-3)
            self.assertAlmostEqual(a["p90_ms"], b["p90_ms"], delta=1e-3)

    def test_tampered_decision_log_is_detected(self):
        build_bundle(self.root, tamper=True)
        replayed = reconcile.replay_windows(self.root / "raw" / "raw-latency.csv")
        observed = reconcile.observed_windows(self.root / "controller" / "decisions.jsonl")
        diffs = [abs(a["rps"] - b["rps"]) for a, b in zip(replayed, observed)]
        self.assertTrue(any(d > 1e-3 for d in diffs),
                        "tampered RPS must exceed the reconciliation tolerance")

    def test_window_count_is_finite_and_positive(self):
        build_bundle(self.root)
        replayed = reconcile.replay_windows(self.root / "raw" / "raw-latency.csv")
        self.assertGreater(len(replayed), 0)


    def test_cli_verdict_requires_metadata_and_matching_request_counts(self):
        build_bundle(self.root)
        observed = reconcile.observed_windows(self.root / "controller" / "decisions.jsonl")
        self.assertFalse(reconcile.metadata_identity_ok(observed))
        self.assertFalse(reconcile.request_counts_match(
            reconcile.replay_windows(self.root / "raw" / "raw-latency.csv"), observed))

    def test_real_sealed_pilot_reconciles_exactly(self):
        """Anchor test against the real sealed actuated pilot bundle."""
        real = ROOT / "runs" / "a1b0-pilot-actuated-s303"
        if not real.exists():
            self.skipTest("sealed pilot bundle not present")
        replayed = reconcile.replay_windows(real / "raw" / "raw-latency.csv")
        observed = reconcile.observed_windows(real / "controller" / "decisions.jsonl")
        self.assertEqual(len(replayed), len(observed))
        self.assertEqual(len(replayed), 17)
        for a, b in zip(replayed, observed):
            self.assertAlmostEqual(a["rps"], b["rps"], delta=1e-3)
            self.assertAlmostEqual(a["p90_ms"], b["p90_ms"], delta=1e-3)
        actuated = [o for o in observed if o["actuated"]]
        self.assertEqual(len(actuated), 1)
        self.assertEqual(actuated[0]["action"], "scale_out")

    def test_window_order_must_match_replayed_sequence(self):
        """Rejected permuted sequence: identifier-set equality is not enough."""
        replayed = [
            {"window_id": "run-w00001", "rps": 2.0, "p90_ms": 10.0, "n": 10},
            {"window_id": "run-w00002", "rps": 3.0, "p90_ms": 20.0, "n": 30},
        ]
        canonical = [
            {"window_id": "run-w00001", "rps": 2.0, "p90_ms": 10.0,
             "window_requests": 10, "window_duration_s": 5.0},
            {"window_id": "run-w00002", "rps": 3.0, "p90_ms": 20.0,
             "window_requests": 30, "window_duration_s": 10.0},
        ]
        self.assertEqual(
            reconcile.reconcile_windows(replayed, canonical,
                                        p90_tolerance=1e-6)["verdict"],
            "RECONCILIATION_PASS")
        self.assertEqual(
            reconcile.reconcile_windows(replayed, list(reversed(canonical)),
                                        p90_tolerance=1e-6)["verdict"],
            "RECONCILIATION_FAIL")

    def test_p90_tolerance_boundary_is_exact_decimal(self):
        """Exactly at tolerance passes; just beyond it fails closed."""
        replayed = [{"window_id": "run-w00001", "rps": 2.0, "p90_ms": 10.0, "n": 10}]

        def observed_with(p90):
            return [{"window_id": "run-w00001", "rps": 2.0, "p90_ms": p90,
                     "window_requests": 10, "window_duration_s": 5.0}]

        self.assertEqual(
            reconcile.reconcile_windows(replayed, observed_with(10.0005),
                                        p90_tolerance=0.0005)["verdict"],
            "RECONCILIATION_PASS")
        self.assertEqual(
            reconcile.reconcile_windows(replayed, observed_with(10.00051),
                                        p90_tolerance=0.0005)["verdict"],
            "RECONCILIATION_FAIL")

    def test_duplicate_window_id_fails_closed(self):
        replayed = [
            {"window_id": "run-w00001", "rps": 2.0, "p90_ms": 10.0, "n": 2},
            {"window_id": "run-w00001", "rps": 3.0, "p90_ms": 20.0, "n": 3},
        ]
        observed = [
            {"window_id": "run-w00001", "rps": 2.0, "p90_ms": 10.0,
             "window_requests": 2, "window_duration_s": 1.0},
            {"window_id": "run-w00001", "rps": 3.0, "p90_ms": 20.0,
             "window_requests": 3, "window_duration_s": 1.0},
        ]
        result = reconcile.reconcile_windows(replayed, observed)
        self.assertNotEqual(result["verdict"], "RECONCILIATION_PASS")

    def test_legacy_missing_metadata_is_hold_not_pass(self):
        replayed = [{"window_id": "run-w00001", "rps": 2.0, "p90_ms": 10.0, "n": 2}]
        observed = [{"rps": 2.0, "p90_ms": 10.0}]
        result = reconcile.reconcile_windows(replayed, observed, legacy=True)
        self.assertEqual(result["verdict"], "INCOMPLETE_METADATA_HOLD")

    def test_request_count_must_match_per_window_id(self):
        replayed = [{"window_id": "run-w00001", "rps": 2.0, "p90_ms": 10.0, "n": 2}]
        observed = [{"window_id": "run-w00001", "rps": 2.0, "p90_ms": 10.0,
                     "window_requests": 3, "window_duration_s": 1.5}]
        result = reconcile.reconcile_windows(replayed, observed)
        self.assertEqual(result["verdict"], "RECONCILIATION_FAIL")

    def test_p90_sample_count_below_ten_is_held(self):
        replayed = [{"window_id": "run-w00001", "rps": 2.0, "p90_ms": 10.0, "n": 9}]
        observed = [{"window_id": "run-w00001", "rps": 2.0, "p90_ms": 10.0,
                     "window_requests": 9, "window_duration_s": 4.5}]
        result = reconcile.reconcile_windows(
            replayed, observed, p90_tolerance=0.0005)
        self.assertEqual(result["verdict"], "INSUFFICIENT_SAMPLE_HOLD")

    def test_p90_sample_count_ten_is_eligible(self):
        replayed = [{"window_id": "run-w00001", "rps": 2.0, "p90_ms": 10.0, "n": 10}]
        observed = [{"window_id": "run-w00001", "rps": 2.0, "p90_ms": 10.0,
                     "window_requests": 10, "window_duration_s": 5.0}]
        result = reconcile.reconcile_windows(
            replayed, observed, p90_tolerance=0.0005)
        self.assertEqual(result["verdict"], "RECONCILIATION_PASS")

    def test_cli_rejects_non_ratified_p90_tolerance(self):
        self.assertFalse(reconcile.p90_tolerance_allowed(0.00051))
        self.assertFalse(reconcile.p90_tolerance_allowed(0.00049))
        self.assertTrue(reconcile.p90_tolerance_allowed(0.0005))

    def test_rps_and_p90_tolerances_are_independent(self):
        replayed = [{"window_id": "run-w00001", "rps": 2.0, "p90_ms": 10.0, "n": 2}]
        replayed[0]["n"] = 10
        observed = [{"window_id": "run-w00001", "rps": 2.0, "p90_ms": 10.5,
                     "window_requests": 10, "window_duration_s": 5.0}]
        result = reconcile.reconcile_windows(
            replayed, observed, rps_tolerance=1e-3, p90_tolerance=1e-6)
        self.assertEqual(result["verdict"], "RECONCILIATION_FAIL")


if __name__ == "__main__":
    unittest.main()

# Original test retained below for historical boundary context.
    def _unused_original_rps_and_p90_test(self):
        replayed = [{"window_id": "run-w00001", "rps": 2.0, "p90_ms": 10.0, "n": 2}]
        observed = [{"window_id": "run-w00001", "rps": 2.0, "p90_ms": 10.5,
                     "window_requests": 2, "window_duration_s": 1.0}]
        result = reconcile.reconcile_windows(
            replayed, observed, rps_tolerance=1e-3, p90_tolerance=1e-6)
        self.assertEqual(result["verdict"], "RECONCILIATION_FAIL")


if __name__ == "__main__":
    unittest.main()
