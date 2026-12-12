import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / "controller"))

from autoscaler import Controller, Decision


KW = dict(target_rps_per_pod=20.0, p90_guardrail_ms=500.0, min_replicas=1,
          max_replicas=5, scale_out_windows=2, scale_in_windows=3,
          cooldown_windows=0, ewma_alpha=0.5)


def run_closed_loop(controller, rps_trace, start_replicas=1):
    """Feed a load trace, applying each decision so replicas actually move."""
    replicas = start_replicas
    history = []
    for rps in rps_trace:
        d = controller.observe(rps=rps, p90_ms=200.0, replicas=replicas)
        replicas = d.desired_replicas
        history.append(d)
    return history, replicas


class PolicyHysteresisTests(unittest.TestCase):
    def test_scale_out_then_scale_in_on_load_reversal(self):
        c = Controller(**KW)
        history, final = run_closed_loop(c, [60.0] * 12)
        self.assertGreater(final, 1)
        self.assertIn("scale_out", [d.action for d in history])
        self.assertTrue(all(d.reason in {"rps_above_target", "high_streak", "at_max_replicas", "cooldown", "in_deadband"}
                            for d in history))
        c2 = Controller(**KW)
        warm = [60.0] * 12
        low = [0.5] * 40
        history2, final2 = run_closed_loop(c2, warm + low)
        self.assertLess(final2, 5)
        self.assertIn("scale_in", [d.action for d in history2])

    def test_respects_max_and_min_replicas(self):
        c = Controller(**KW)
        for _ in range(6):
            d = c.observe(rps=999.0, p90_ms=100.0, replicas=5)
        self.assertEqual(d, Decision("hold", 5, "at_max_replicas"))
        c2 = Controller(**KW)
        for _ in range(6):
            d2 = c2.observe(rps=0.1, p90_ms=100.0, replicas=1)
        self.assertEqual(d2, Decision("hold", 1, "at_min_replicas"))

    def test_ewma_smooths_single_spike(self):
        c = Controller(**dict(KW, scale_out_windows=3))
        c.observe(rps=1.0, p90_ms=100.0, replicas=1)
        self.assertEqual(c.observe(rps=100.0, p90_ms=100.0, replicas=1).action, "hold")
        self.assertEqual(c.observe(rps=1.0, p90_ms=100.0, replicas=1).action, "hold")
        self.assertEqual(c.observe(rps=1.0, p90_ms=100.0, replicas=1).action, "hold")

    def test_cooldown_blocks_immediate_rescale(self):
        c = Controller(**dict(KW, cooldown_windows=3))
        c.observe(rps=60.0, p90_ms=300.0, replicas=1)
        self.assertEqual(c.observe(rps=60.0, p90_ms=300.0, replicas=1),
                         Decision("scale_out", 2, "rps_above_target"))
        self.assertEqual(c.observe(rps=60.0, p90_ms=300.0, replicas=2),
                         Decision("hold", 2, "cooldown"))


if __name__ == "__main__":
    unittest.main()
