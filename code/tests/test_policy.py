import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scheduler"))

from policy import (
    Decision, NodeCapacity, PlacementPolicy, WorkloadRequest, schedule_ffd,
)


def nodes(*caps):
    return [NodeCapacity(name, cpu, mem) for name, cpu, mem in caps]


class FfdPlacementTests(unittest.TestCase):
    def setUp(self):
        self.policy = PlacementPolicy(
            allowed_namespace="online-boutique",
            allowed_workloads=("cartservice", "checkoutservice", "frontend"),
        )
        self.nodes = nodes(
            ("node-a", 4000, 8192),
            ("node-b", 4000, 8192),
            ("node-c", 2000, 4096),
        )

    def w(self, workload, cpu, mem):
        return WorkloadRequest("online-boutique", workload, cpu, mem)

    def test_all_valid_workloads_are_placed(self):
        workloads = [
            self.w("frontend", 1500, 2048),
            self.w("cartservice", 3000, 4096),
            self.w("checkoutservice", 1000, 1024),
        ]
        decisions = schedule_ffd(self.policy, workloads, self.nodes)
        placed = [d for d in decisions if d.action == "place"]
        self.assertEqual(len(placed), 3)
        self.assertTrue(all(d.reason == "ffd_first_fit" for d in placed))

    def test_ffd_sorts_largest_first_and_fills_first_node(self):
        workloads = [
            self.w("frontend", 1500, 2048),
            self.w("cartservice", 3000, 4096),
            self.w("checkoutservice", 1000, 1024),
        ]
        decisions = schedule_ffd(self.policy, workloads, self.nodes)
        by_workload = {d.workload: d for d in decisions}
        # cartservice (3000 cpu) is sorted first and lands on node-a.
        self.assertEqual(by_workload["cartservice"].node, "node-a")
        # frontend (1500 cpu) no longer fits beside cartservice -> node-b.
        self.assertEqual(by_workload["frontend"].node, "node-b")
        # checkoutservice (1000 cpu) fits back on node-a (4000 total).
        self.assertEqual(by_workload["checkoutservice"].node, "node-a")
        # Deterministic: repeated scheduling yields identical decisions.
        again = schedule_ffd(self.policy, workloads, self.nodes)
        self.assertEqual(decisions, again)

    def test_rejects_foreign_namespace(self):
        w = WorkloadRequest("other-namespace", "cartservice", 1000, 1024)
        decisions = schedule_ffd(self.policy, [w], self.nodes)
        self.assertEqual(len(decisions), 1)
        self.assertEqual(decisions[0].reason, "namespace_not_allowed")

    def test_rejects_unlisted_workload(self):
        w = self.w("adservice", 1000, 1024)
        decisions = schedule_ffd(self.policy, [w], self.nodes)
        self.assertEqual(decisions[0].reason, "workload_not_allowed")

    def test_rejects_missing_requests(self):
        w = self.w("cartservice", None, 1024)
        decisions = schedule_ffd(self.policy, [w], self.nodes)
        self.assertEqual(decisions[0].reason, "requests_missing")

    def test_rejects_invalid_requests(self):
        for cpu, mem in [(0, 1024), (-1, 1024), (1000, 0)]:
            w = self.w("cartservice", cpu, mem)
            decisions = schedule_ffd(self.policy, [w], self.nodes)
            self.assertEqual(decisions[0].reason, "requests_invalid", (cpu, mem))

    def test_insufficient_capacity_rejects(self):
        w = self.w("cartservice", 9999, 99999)
        decisions = schedule_ffd(self.policy, [w], self.nodes)
        self.assertEqual(decisions[0].reason, "insufficient_capacity")
        self.assertIsNone(decisions[0].node)


if __name__ == "__main__":
    unittest.main()
