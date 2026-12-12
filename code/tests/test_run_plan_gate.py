"""RED tests for the A1B0 campaign gate.

A confirmatory run may only start when the request matches the frozen run plan
exactly. These tests lock that boundary before any live execution.
"""
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("run_plan", ROOT / "tools" / "run_plan.py")
run_plan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_plan)

PLAN = {
    "protocol": "CONFIRMATORY_PROTOCOL_A1B0_20261006",
    "protocol_status": "FROZEN",
    "arm": "a1b0",
    "profile": "steady-medium",
    "users": 50,
    "spawn_rate": 5,
    "duration_seconds": 180,
    "target_rps_per_pod": 20.0,
    "p90_threshold_ms": 500.0,
    "window_seconds": 10,
    "scheduler": "default-scheduler",
    "controller_policy": "RPS_PER_POD_WITH_P90_GUARDRAIL_HOLD",
    "seeds": [101, 202, 303, 404, 505],
    "runs": [
        {"run_id": "a1b0-r1-s101", "seed": 101},
        {"run_id": "a1b0-r1-s202", "seed": 202},
        {"run_id": "a1b0-r1-s303", "seed": 303},
        {"run_id": "a1b0-r1-s404", "seed": 404},
        {"run_id": "a1b0-r1-s505", "seed": 505},
    ],
}


class RunPlanGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.plan_path = self.root / "run-plan.json"
        self.plan_path.write_text(json.dumps(PLAN))

    def tearDown(self):
        self.tmp.cleanup()

    def req(self, **kw):
        base = dict(run_id="a1b0-r1-s101", seed=101, profile="steady-medium",
                    users=50, spawn_rate=5, duration=180, actuated=True,
                    arm="a1b0")
        base.update(kw)
        return base

    def test_loads_frozen_plan_with_five_runs(self):
        plan = run_plan.load_plan(self.plan_path)
        self.assertEqual(len(plan["runs"]), 5)
        self.assertEqual(run_plan.expected_run_ids(plan),
                         ["a1b0-r1-s101", "a1b0-r1-s202", "a1b0-r1-s303",
                          "a1b0-r1-s404", "a1b0-r1-s505"])

    def test_loads_r2_plan_with_five_runs_and_new_seed_block(self):
        runs = [{"run_id": f"a1b0-r2-s{seed}", "seed": seed}
                for seed in range(102, 107)]
        plan = dict(PLAN, round="r2", seeds=list(range(102, 107)), runs=runs,
                    protocol="CONFIRMATORY_PROTOCOL_A1B0_R2_20261006",
                    protocol_status="FROZEN", actuated=True,
                    primary_endpoint="p90_latency_ms",
                    reconciliation_tolerance_rps=1e-3)
        p = self.root / "r2.json"
        p.write_text(json.dumps(plan))
        loaded = run_plan.load_plan(p)
        self.assertEqual(len(loaded["runs"]), 5)
        self.assertEqual(loaded["runs"][0]["seed"], 102)
        self.assertEqual(loaded["runs"][-1]["seed"], 106)
        self.assertTrue(loaded["actuated"])
        self.assertEqual(loaded["reconciliation_tolerance_rps"], 1e-3)
        request = dict(self.req(), run_id="a1b0-r2-s102", seed=102)
        run_plan.validate_run_request(loaded, request)

    def test_r2_requires_canonical_distinct_run_ids_and_seeds(self):
        runs = [{"run_id": f"a1b0-r2-s{seed}", "seed": seed}
                for seed in range(102, 107)]
        for bad_runs, bad_seeds in (
            (runs[:-1] + [{"run_id": "a1b0-r2-s999", "seed": 106}],
             [102, 103, 104, 105, 105]),
            (runs[:-1] + [{"run_id": "a1b0-r2-s106", "seed": 107}],
             [102, 103, 104, 105, 106]),
        ):
            with self.subTest(bad_runs=bad_runs, bad_seeds=bad_seeds):
                plan = dict(PLAN, round="r2", seeds=bad_seeds, runs=bad_runs,
                            protocol="CONFIRMATORY_PROTOCOL_A1B0_R2_20261006",
                            protocol_status="FROZEN", actuated=True)
                p = self.root / "r2-invalid.json"
                p.write_text(json.dumps(plan))
                with self.assertRaises(run_plan.RunPlanError):
                    run_plan.load_plan(p)

    def test_r2_plan_rejects_burned_seed_101(self):
        runs = [{"run_id": f"a1b0-r2-s{seed}", "seed": seed}
                for seed in range(102, 107)]
        plan = dict(PLAN, round="r2", seeds=list(range(102, 107)), runs=runs,
                    protocol="CONFIRMATORY_PROTOCOL_A1B0_R2_20261006",
                    protocol_status="FROZEN", actuated=True)
        p = self.root / "r2-burned-seed.json"
        p.write_text(json.dumps(plan))
        loaded = run_plan.load_plan(p)
        with self.assertRaises(run_plan.RunPlanError):
            run_plan.validate_run_request(loaded,
                dict(self.req(), run_id="a1b0-r2-s101", seed=101))

    def test_r2_requires_actuated_declaration(self):
        runs = [{"run_id": f"a1b0-r2-s{seed}", "seed": seed}
                for seed in range(102, 107)]
        plan = dict(PLAN, round="r2", seeds=list(range(102, 107)), runs=runs,
                    protocol="CONFIRMATORY_PROTOCOL_A1B0_R2_20261006",
                    protocol_status="FROZEN", actuated=False)
        p = self.root / "r2-not-actuated.json"
        p.write_text(json.dumps(plan))
        with self.assertRaises(run_plan.RunPlanError):
            run_plan.load_plan(p)


    def test_admission_is_denied_without_explicit_admission_policy(self):
        with self.assertRaises(run_plan.RunPlanError):
            run_plan.validate_admission("a1b0-pilot-s999", protocol_status="DRAFT")

    def test_plan_must_be_frozen(self):
        bad = dict(PLAN, protocol_status="DRAFT")
        p = self.root / "draft.json"
        p.write_text(json.dumps(bad))
        with self.assertRaises(run_plan.RunPlanError):
            run_plan.load_plan(p)

    def test_plan_requires_five_distinct_seeds(self):
        bad = dict(PLAN, runs=PLAN["runs"][:4])
        p = self.root / "short.json"
        p.write_text(json.dumps(bad))
        with self.assertRaises(run_plan.RunPlanError):
            run_plan.load_plan(p)

    def test_exact_match_is_accepted(self):
        plan = run_plan.load_plan(self.plan_path)
        run_plan.validate_run_request(plan, self.req())

    def test_unknown_run_id_is_rejected(self):
        plan = run_plan.load_plan(self.plan_path)
        with self.assertRaises(run_plan.RunPlanError) as ctx:
            run_plan.validate_run_request(plan, self.req(run_id="a1b0-r1-s999", seed=999))
        self.assertIn("not in frozen run plan", str(ctx.exception))

    def test_pilot_id_is_rejected(self):
        plan = run_plan.load_plan(self.plan_path)
        with self.assertRaises(run_plan.RunPlanError) as ctx:
            run_plan.validate_run_request(plan, self.req(run_id="a1b0-pilot-s101"))
        self.assertIn("pilot", str(ctx.exception).lower())

    def test_seed_mismatch_for_run_id_is_rejected(self):
        plan = run_plan.load_plan(self.plan_path)
        with self.assertRaises(run_plan.RunPlanError) as ctx:
            run_plan.validate_run_request(plan, self.req(seed=404))
        self.assertIn("seed", str(ctx.exception))

    def test_shadow_confirmatory_is_rejected(self):
        plan = run_plan.load_plan(self.plan_path)
        with self.assertRaises(run_plan.RunPlanError) as ctx:
            run_plan.validate_run_request(plan, self.req(actuated=False))
        self.assertIn("treatment controller", str(ctx.exception).lower())

    def test_actuated_confirmatory_is_accepted(self):
        plan = run_plan.load_plan(self.plan_path)
        run_plan.validate_run_request(plan, self.req(actuated=True))


    def test_actuated_must_exactly_match_plan(self):
        plan = run_plan.load_plan(self.plan_path)
        plan["actuated"] = False
        with self.assertRaises(run_plan.RunPlanError):
            run_plan.validate_run_request(plan, self.req(actuated=True))

    def test_wrong_arm_is_rejected(self):
        plan = run_plan.load_plan(self.plan_path)
        with self.assertRaises(run_plan.RunPlanError):
            run_plan.validate_run_request(plan, self.req(arm="a0b0", actuated=True))

    def test_workload_parameter_drift_is_rejected(self):
        plan = run_plan.load_plan(self.plan_path)
        for field, value in (("users", 51), ("spawn_rate", 6),
                             ("duration", 181), ("profile", "burst-high")):
            with self.subTest(field=field):
                with self.assertRaises(run_plan.RunPlanError):
                    run_plan.validate_run_request(plan, self.req(**{field: value}))

    def test_existing_run_directory_is_rejected(self):
        plan = run_plan.load_plan(self.plan_path)
        with self.assertRaises(run_plan.RunPlanError) as ctx:
            run_plan.validate_run_request(plan, self.req(), run_dir_exists=True)
        self.assertIn("already exists", str(ctx.exception))

    def test_ledger_append_is_append_only(self):
        ledger = self.root / "ledger.json"
        run_plan.initialize_ledger(ledger, PLAN)
        entry = {"run_id": "a1b0-r1-s101", "status": "SEALED", "seed": 101,
                 "plan_sha256": run_plan.plan_sha256(PLAN)}
        run_plan.append_ledger_entry(ledger, entry, plan=PLAN)
        with self.assertRaises(run_plan.RunPlanError) as ctx:
            run_plan.append_ledger_entry(ledger, entry, plan=PLAN)
        self.assertIn("already recorded", str(ctx.exception))
        data = json.loads(ledger.read_text())
        self.assertEqual(len(data["runs"]), 1)

    def test_ledger_rejects_unknown_run_id(self):
        ledger = self.root / "ledger2.json"
        run_plan.initialize_ledger(ledger, PLAN)
        with self.assertRaises(run_plan.RunPlanError):
            run_plan.append_ledger_entry(ledger, {
                "run_id": "a1b0-r1-s999", "status": "SEALED", "seed": 999,
                "plan_sha256": run_plan.plan_sha256(PLAN)
            }, plan=PLAN)

    def test_ledger_rejects_non_plan_status(self):
        ledger = self.root / "ledger3.json"
        run_plan.initialize_ledger(ledger, PLAN)
        with self.assertRaises(run_plan.RunPlanError):
            run_plan.append_ledger_entry(ledger, {
                "run_id": "a1b0-r1-s101", "status": "MAYBE", "seed": 101,
                "plan_sha256": run_plan.plan_sha256(PLAN)
            }, plan=PLAN)

    def test_ledger_rejects_plan_hash_mismatch(self):
        ledger = self.root / "ledger_mismatch.json"
        run_plan.initialize_ledger(ledger, PLAN)
        with self.assertRaises(run_plan.RunPlanError):
            run_plan.append_ledger_entry(ledger, {
                "run_id": "a1b0-r1-s101", "status": "SEALED", "seed": 101,
                "plan_sha256": "0" * 64
            }, plan=PLAN)

    def test_ledger_init_refuses_overwrite(self):
        ledger = self.root / "ledger4.json"
        run_plan.initialize_ledger(ledger, PLAN)
        with self.assertRaises(run_plan.RunPlanError):
            run_plan.initialize_ledger(ledger, PLAN)


if __name__ == "__main__":
    unittest.main()
