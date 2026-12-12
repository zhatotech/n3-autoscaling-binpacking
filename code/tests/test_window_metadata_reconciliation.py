"""Strict reconciliation contract for explicit telemetry-window metadata.

Frozen amendment (Phase 0/2, 2026-10-06): the controller decision log must carry
the collector's explicit window identity, request count and elapsed denominator,
so RPS reconciliation proves the arithmetic instead of re-deriving a denominator
from wall-clock timestamps (the defect that made a1b0-r1-s101 INVALID).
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

spec = importlib.util.spec_from_file_location(
    "reconcile_metric", ROOT / "tools" / "reconcile_metric.py")
reconcile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reconcile)


def write_raw(root, windows=(3, 20), jitter_ms=9.7):
    """Raw capture with realistic scheduling jitter on window boundaries."""
    raw = root / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    t0 = dt.datetime(2026, 10, 6, 6, 0, 0, tzinfo=dt.timezone.utc)
    rows = []
    for w in range(windows[0]):
        for i in range(windows[1]):
            ts = t0 + dt.timedelta(seconds=w * 10.0 + (i / windows[1]) * 10.0)
            rows.append((ts.isoformat(), 100.0 + i))
    rows.append(((t0 + dt.timedelta(seconds=30.001)).isoformat(), 100.0))
    with (raw / "raw-latency.csv").open("w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=["timestamp_utc", "latency_ms"])
        wr.writeheader()
        for ts, ms in rows:
            wr.writerow({"timestamp_utc": ts, "latency_ms": ms})
    return rows


def write_decisions(root, run_id="a1b0-r1-s102", jitter_ms=9.7,
                    declared_requests=None, declare_metadata=True,
                    corrupt_rps=False):
    ctrl = root / "controller"
    ctrl.mkdir(parents=True, exist_ok=True)
    replayed = reconcile.replay_windows(root / "raw" / "raw-latency.csv")
    lines = []
    for i, w in enumerate(replayed):
        duration = 10.0 + jitter_ms / 1000.0
        requests = w["n"] if declared_requests is None else declared_requests[i]
        rps = requests / duration
        if corrupt_rps:
            rps = rps * 1.05
        rec = {
            "timestamp": 1791267000 + i * 10, "run_id": run_id, "action": "hold",
            "desired_replicas": 1, "current_replicas": 1, "reason": "in_deadband",
            "rps_total": rps, "p90_ms": w["p90_ms"], "rps_per_pod": rps,
            "actuated": False,
        }
        if declare_metadata:
            rec.update({"window_id": f"{run_id}-w{i + 1:05d}",
                        "window_requests": requests,
                        "window_duration_s": duration})
        lines.append(json.dumps(rec))
    (ctrl / "decisions.jsonl").write_text("\n".join(lines) + "\n")


class WindowMetadataReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write_raw(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_explicit_metadata_is_self_consistent(self):
        write_decisions(self.root)
        observed = reconcile.observed_windows(
            self.root / "controller" / "decisions.jsonl")
        self.assertIs(reconcile.metadata_identity_ok(observed), True)
        self.assertTrue(all(w["window_id"] for w in observed))
        self.assertTrue(all(w["window_requests"] > 0 for w in observed))

    def test_inconsistent_rps_denominator_is_rejected(self):
        write_decisions(self.root, corrupt_rps=True)
        observed = reconcile.observed_windows(
            self.root / "controller" / "decisions.jsonl")
        self.assertIs(reconcile.metadata_identity_ok(observed), False)

    def test_missing_metadata_is_not_silently_accepted(self):
        write_decisions(self.root, declare_metadata=False)
        observed = reconcile.observed_windows(
            self.root / "controller" / "decisions.jsonl")
        self.assertIs(reconcile.metadata_identity_ok(observed), False)
        self.assertIs(reconcile.metadata_identity_ok(observed, lenient=True), True)

    def test_declared_request_counts_must_match_raw_capture(self):
        write_decisions(self.root, declared_requests=[999, 20, 20])
        observed = reconcile.observed_windows(
            self.root / "controller" / "decisions.jsonl")
        replayed = reconcile.replay_windows(self.root / "raw" / "raw-latency.csv")
        self.assertIs(reconcile.request_counts_match(replayed, observed), False)

    def test_faithful_metadata_reconciles_strictly(self):
        write_decisions(self.root)
        observed = reconcile.observed_windows(
            self.root / "controller" / "decisions.jsonl")
        replayed = reconcile.replay_windows(self.root / "raw" / "raw-latency.csv")
        self.assertIs(reconcile.metadata_identity_ok(observed), True)
        self.assertIs(reconcile.request_counts_match(replayed, observed), True)


if __name__ == "__main__":
    unittest.main()
