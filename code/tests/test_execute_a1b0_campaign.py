"""Unit tests for the offline A1B0 R2 campaign driver."""

import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location(
    "execute_a1b0_campaign", ROOT / "tools" / "execute_a1b0_campaign.py")
driver = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(driver)


class CampaignDriverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.plan_path = self.root / "plan.json"
        self.ledger_path = self.root / "ledger.json"
        self.output_dir = self.root / "runs"
        self.plan = {
            "protocol": "CONFIRMATORY_PROTOCOL_A1B0_R2_TEST",
            "round": "r2",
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
            "actuated": True,
            "controller_policy": "RPS_PER_POD_WITH_P90_GUARDRAIL_HOLD",
            "seeds": [102, 202, 303, 404, 505],
            "runs": [
                {"run_id": f"a1b0-r2-s{seed}", "seed": seed}
                for seed in [102, 202, 303, 404, 505]
            ],
        }
        self.plan_path.write_text(json.dumps(self.plan))
        self.write_ledger([])

    def tearDown(self):
        self.tmp.cleanup()

    def write_ledger(self, runs):
        self.ledger_path.write_text(json.dumps({
            "protocol": self.plan["protocol"],
            "arm": "a1b0",
            "plan_sha256": driver.plan_sha256(self.plan),
            "runs": runs,
        }))

    def ledger_entry(self, run_id, seed, status="SEALED"):
        return {
            "run_id": run_id,
            "seed": seed,
            "status": status,
            "plan_sha256": driver.plan_sha256(self.plan),
        }

    def test_dry_run_plans_all_pending_in_frozen_order(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            result = driver.execute_campaign(
                self.plan_path, self.ledger_path, self.output_dir, execute=False)
        self.assertEqual(result, [item["run_id"] for item in self.plan["runs"]])
        output = buf.getvalue()
        for item in self.plan["runs"]:
            self.assertIn(f"PLAN ", output)
            self.assertIn(item["run_id"], output)

    def test_command_binds_exact_plan_ledger_and_frozen_parameters(self):
        cmd = driver.build_runner_command(
            self.plan, self.plan["runs"][0], self.plan_path,
            self.ledger_path, self.output_dir)
        self.assertIn("--actuated", cmd)
        self.assertEqual(cmd[cmd.index("--run-plan") + 1], str(self.plan_path.resolve()))
        self.assertEqual(cmd[cmd.index("--run-ledger") + 1], str(self.ledger_path.resolve()))
        self.assertEqual(cmd[cmd.index("--duration") + 1], "180")
        self.assertEqual(cmd[cmd.index("--seed") + 1], "102")
        self.assertEqual(cmd[cmd.index("--profile") + 1], "steady-medium")
        self.assertEqual(cmd[cmd.index("--users") + 1], "50")
        self.assertEqual(cmd[cmd.index("--spawn-rate") + 1], "5")

    def test_invalid_plan_fails_closed_before_any_subprocess(self):
        self.plan["protocol_status"] = "DRAFT"
        self.plan_path.write_text(json.dumps(self.plan))
        with self.assertRaises(driver.CampaignError):
            driver.execute_campaign(
                self.plan_path, self.ledger_path, self.output_dir, execute=False)

    def test_non_r2_plan_fails_closed(self):
        self.plan["round"] = "r1"
        self.plan["runs"] = [
            {"run_id": f"a1b0-r1-s{seed}", "seed": seed}
            for seed in self.plan["seeds"]
        ]
        self.plan_path.write_text(json.dumps(self.plan))
        self.write_ledger([])
        with self.assertRaisesRegex(driver.CampaignError, "restricted to A1B0 R2"):
            driver.execute_campaign(
                self.plan_path, self.ledger_path, self.output_dir, execute=False)

    def test_ledger_protocol_mismatch_fails_closed(self):
        self.ledger_path.write_text(json.dumps({
            "protocol": "DIFFERENT_PROTOCOL",
            "arm": "a1b0",
            "plan_sha256": driver.plan_sha256(self.plan),
            "runs": [],
        }))
        with self.assertRaisesRegex(driver.CampaignError, "protocol does not match"):
            driver.execute_campaign(
                self.plan_path, self.ledger_path, self.output_dir, execute=False)

    def test_ledger_arm_mismatch_fails_closed(self):
        self.ledger_path.write_text(json.dumps({
            "protocol": self.plan["protocol"],
            "arm": "a0b0",
            "plan_sha256": driver.plan_sha256(self.plan),
            "runs": [],
        }))
        with self.assertRaisesRegex(driver.CampaignError, "ledger arm is not a1b0"):
            driver.execute_campaign(
                self.plan_path, self.ledger_path, self.output_dir, execute=False)

    def test_ledger_plan_hash_mismatch_fails_closed(self):
        self.ledger_path.write_text(json.dumps({
            "protocol": self.plan["protocol"],
            "arm": "a1b0",
            "plan_sha256": "0" * 64,
            "runs": [],
        }))
        with self.assertRaisesRegex(driver.CampaignError, "plan hash does not match"):
            driver.execute_campaign(
                self.plan_path, self.ledger_path, self.output_dir, execute=False)

    def test_existing_hold_blocks_campaign_before_subprocess(self):
        self.write_ledger([self.ledger_entry("a1b0-r2-s102", 102, "HOLD")])
        with self.assertRaisesRegex(driver.CampaignError, "campaign blocked"):
            driver.execute_campaign(
                self.plan_path, self.ledger_path, self.output_dir, execute=False)

    def test_existing_invalid_blocks_campaign_before_subprocess(self):
        self.write_ledger([self.ledger_entry("a1b0-r2-s102", 102, "INVALID")])
        with self.assertRaisesRegex(driver.CampaignError, "campaign blocked"):
            driver.execute_campaign(
                self.plan_path, self.ledger_path, self.output_dir, execute=False)

    def test_success_without_new_ledger_evidence_fails_closed(self):
        def successful_runner(*args, **kwargs):
            return subprocess.CompletedProcess(args[0], 0, "", "")

        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaisesRegex(driver.CampaignError, "without ledger evidence"):
                driver.execute_campaign(
                    self.plan_path, self.ledger_path, self.output_dir,
                    execute=True, run_process=successful_runner)

    def test_serial_execution_reloads_ledger_and_stops_on_hold(self):
        calls = []

        def simulated_runner(command, **kwargs):
            calls.append(command)
            run_id = command[command.index("--run-id") + 1]
            seed = int(command[command.index("--seed") + 1])
            status = "HOLD" if run_id == "a1b0-r2-s202" else "SEALED"
            current = json.loads(self.ledger_path.read_text())
            current["runs"].append(self.ledger_entry(run_id, seed, status))
            self.ledger_path.write_text(json.dumps(current))
            return subprocess.CompletedProcess(command, 0, "runner output\n", "")

        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaisesRegex(driver.CampaignError, "stopped on HOLD"):
                driver.execute_campaign(
                    self.plan_path, self.ledger_path, self.output_dir,
                    execute=True, run_process=simulated_runner)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][calls[0].index("--run-id") + 1], "a1b0-r2-s102")
        self.assertEqual(calls[1][calls[1].index("--run-id") + 1], "a1b0-r2-s202")

    def test_full_campaign_execution_success(self):
        calls = []

        def simulated_runner(command, **kwargs):
            calls.append(command)
            run_id = command[command.index("--run-id") + 1]
            seed = int(command[command.index("--seed") + 1])
            current = json.loads(self.ledger_path.read_text())
            current["runs"].append(self.ledger_entry(run_id, seed, "SEALED"))
            self.ledger_path.write_text(json.dumps(current))
            return subprocess.CompletedProcess(command, 0, f"runner output for {run_id}\n", "")

        buf = io.StringIO()
        with redirect_stdout(buf):
            completed = driver.execute_campaign(
                self.plan_path, self.ledger_path, self.output_dir,
                execute=True, run_process=simulated_runner)
        self.assertEqual(len(calls), 5)
        self.assertEqual(completed, [item["run_id"] for item in self.plan["runs"]])
        ledger_data = json.loads(self.ledger_path.read_text())
        self.assertEqual(len(ledger_data["runs"]), 5)

    def test_repair_hook_is_not_called_for_untagged_or_evidenced_failure(self):
        hook = self.root / "repair-hook"
        hook.write_text("#!/bin/sh\nexit 99\n")
        hook.chmod(0o700)

        def failed_runner(command, **kwargs):
            return subprocess.CompletedProcess(command, 7, "ordinary failure\n", "")

        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaisesRegex(driver.CampaignError, "runner failed"):
                driver.execute_campaign(
                    self.plan_path, self.ledger_path, self.output_dir,
                    execute=True, repair_hook=hook,
                    run_process=failed_runner)

    def test_repair_hook_requires_explicit_offline_marker_and_still_stops(self):
        marker = self.root / "hook-called.json"
        hook = self.root / "repair-hook"
        hook.write_text(
            '#!/bin/sh\n'
            'printf \'{"run_id":"%s","failure_class":"%s"}\' "$2" "$4" > \'' + str(marker) + '\'\n'
        )
        hook.chmod(0o700)

        def failed_runner(command, **kwargs):
            return subprocess.CompletedProcess(
                command, 7, "[OFFLINE_CODE_FAILURE] static validation\n", "")

        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaisesRegex(driver.CampaignError, "runner failed"):
                driver.execute_campaign(
                    self.plan_path, self.ledger_path, self.output_dir,
                    execute=True, repair_hook=hook,
                    run_process=failed_runner)
        self.assertTrue(marker.exists())
        hook_data = json.loads(marker.read_text())
        self.assertEqual(hook_data["run_id"], "a1b0-r2-s102")
        self.assertEqual(hook_data["failure_class"], "offline-code")

    def test_repair_hook_failure_raises_campaign_error(self):
        hook = self.root / "failing-repair-hook"
        hook.write_text("#!/bin/sh\nexit 42\n")
        hook.chmod(0o700)

        def failed_runner(command, **kwargs):
            return subprocess.CompletedProcess(
                command, 7, "[GATE_FAILURE] gate check failed\n", "")

        buf = io.StringIO()
        err_buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(err_buf):
            with self.assertRaisesRegex(driver.CampaignError, "repair hook failed with exit code 42"):
                driver.execute_campaign(
                    self.plan_path, self.ledger_path, self.output_dir,
                    execute=True, repair_hook=hook,
                    run_process=failed_runner)

    def test_cli_dry_run_default_via_main(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = driver.main([
                "--plan", str(self.plan_path),
                "--ledger", str(self.ledger_path),
                "--output-dir", str(self.output_dir),
            ])
        self.assertEqual(code, 0)
        self.assertIn("PLAN", buf.getvalue())
        self.assertIn("a1b0-r2-s102", buf.getvalue())

    def test_cli_error_returns_nonzero_exit_code(self):
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            code = driver.main([
                "--plan", str(self.root / "nonexistent-plan.json"),
                "--ledger", str(self.ledger_path),
            ])
        self.assertEqual(code, 1)
        self.assertIn("ERROR:", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
