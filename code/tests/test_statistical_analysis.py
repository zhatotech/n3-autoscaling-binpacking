import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "code" / "analysis"))

import statistical_analysis as sa


class StatisticalAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.data_dir = REPO / "data" / "m2.3-campaign"
        self.runs = sa.load_runs(self.data_dir)

    def test_design_is_complete_and_balanced(self):
        self.assertEqual(sa.validate_design(self.runs), [])
        self.assertEqual(len(self.runs), 40)

    def test_energy_interaction_reproduces_ratified_result(self):
        values = {
            (c, b): e["cpu_energy_millicore_sec"]
            for (c, b), e in self.runs.items()
        }
        table = sa.rcbd_anova(values)
        self.assertAlmostEqual(table["AxB"]["f"], 292.6811, places=3)
        self.assertAlmostEqual(table["AxB"]["eta2"], 0.9155, places=4)
        self.assertAlmostEqual(table["Error"]["ms"], 22243.40, places=2)
        self.assertAlmostEqual(table["AxB"]["ss"], 6510221.94, places=1)

    def test_energy_cell_means_match_ratified_result(self):
        expected = {"S1": 2780.02, "S2": 2204.19, "S3": 2062.10, "S4": 3100.00}
        for cell, target in expected.items():
            vals = [e["cpu_energy_millicore_sec"] for (c, b), e in self.runs.items() if c == cell]
            d = sa.descriptive(vals)
            self.assertAlmostEqual(d["mean"], target, places=2, msg=cell)

    def test_latency_interaction_not_significant(self):
        values = {
            (c, b): e["latency_p90_ms"]
            for (c, b), e in self.runs.items()
        }
        table = sa.rcbd_anova(values)
        self.assertAlmostEqual(table["AxB"]["f"], 0.4478, places=3)
        self.assertGreater(table["AxB"]["p"], 0.05)


if __name__ == "__main__":
    unittest.main()
