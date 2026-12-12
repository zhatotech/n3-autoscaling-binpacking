import math
import sys
import unittest
from pathlib import Path
ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "controller"))
sys.path.insert(0, str(ROOT / "tools"))

from autoscaler import Controller, Decision
import render_manifests


class RendererTests(unittest.TestCase):

    def test_controller_sources_package_telemetry(self):
        sources = render_manifests.controller_sources()
        self.assertIn("telemetry.py", sources)
        self.assertEqual(sources["telemetry.py"],
                         (ROOT / "controller" / "telemetry.py").read_text())


class ControllerTests(unittest.TestCase):

    def test_protocol_rejects_max_replicas_above_five(self):
        with self.assertRaises(ValueError):
            Controller(target_rps_per_pod=20, p90_guardrail_ms=500, max_replicas=10)

    def test_scales_out_after_consecutive_rps_breach(self):
        c = Controller(target_rps_per_pod=20.0, p90_guardrail_ms=500.0,
                       min_replicas=1, max_replicas=5, scale_out_windows=2,
                       scale_in_windows=3, cooldown_windows=0)
        self.assertEqual(c.observe(rps=45.0, p90_ms=300.0, replicas=1).desired_replicas, 1)
        self.assertEqual(c.observe(rps=45.0, p90_ms=300.0, replicas=1),
                         Decision("scale_out", 2, "rps_above_target"))

    def test_p90_guardrail_prevents_scale_in(self):
        c = Controller(target_rps_per_pod=50.0, p90_guardrail_ms=500.0,
                       min_replicas=1, max_replicas=5, scale_out_windows=2,
                       scale_in_windows=1, cooldown_windows=0)
        self.assertEqual(c.observe(rps=10.0, p90_ms=700.0, replicas=2),
                         Decision("hold", 2, "p90_guardrail"))

    def test_stale_or_invalid_metric_fails_closed(self):
        c = Controller(target_rps_per_pod=50.0, p90_guardrail_ms=500.0,
                       min_replicas=1, max_replicas=5)
        self.assertEqual(c.observe(rps=None, p90_ms=200.0, replicas=1).reason, "metric_unavailable")
        self.assertEqual(c.observe(rps=10.0, p90_ms=None, replicas=1).reason, "metric_unavailable")
        self.assertEqual(c.observe(rps=math.nan, p90_ms=200.0, replicas=1).reason, "metric_unavailable")


if __name__ == "__main__":
    unittest.main()
