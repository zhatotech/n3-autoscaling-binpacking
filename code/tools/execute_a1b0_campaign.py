#!/usr/bin/env python3
"""Fail-closed, serial automation driver for the frozen A1B0 R2 plan."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
ROOT = TOOLS_DIR.parent
sys.path.insert(0, str(TOOLS_DIR))

from run_plan import RunPlanError, load_plan, plan_sha256  # noqa: E402

FINAL_STATUSES = {"SEALED", "HOLD", "INVALID"}
REPAIR_MARKERS = {
    "[OFFLINE_CODE_FAILURE]": "offline-code",
    "[GATE_FAILURE]": "gate",
}


class CampaignError(RuntimeError):
    """A fail-closed campaign-driver error."""


def load_ledger(path, plan):
    """Load and validate ledger identity and structural campaign state."""
    path = Path(path)
    try:
        ledger = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise CampaignError(f"cannot load ledger: {exc}") from exc

    if ledger.get("protocol") != plan["protocol"]:
        raise CampaignError("ledger protocol does not match frozen plan")
    if ledger.get("arm") != "a1b0":
        raise CampaignError("ledger arm is not a1b0")
    if ledger.get("plan_sha256") != plan_sha256(plan):
        raise CampaignError("ledger plan hash does not match frozen plan")
    entries = ledger.get("runs")
    if not isinstance(entries, list):
        raise CampaignError("ledger runs must be a list")

    planned = {item["run_id"]: item for item in plan["runs"]}
    seen = set()
    for entry in entries:
        run_id = entry.get("run_id")
        if run_id in seen:
            raise CampaignError(f"duplicate ledger run_id: {run_id}")
        seen.add(run_id)
        if run_id not in planned:
            raise CampaignError(f"ledger contains run outside frozen plan: {run_id}")
        if entry.get("status") not in FINAL_STATUSES:
            raise CampaignError(f"non-final/unknown ledger status for {run_id}")
        if int(entry.get("seed", -1)) != int(planned[run_id]["seed"]):
            raise CampaignError(f"ledger seed mismatch for {run_id}")
        if entry.get("plan_sha256") != ledger["plan_sha256"]:
            raise CampaignError(f"ledger entry plan hash mismatch for {run_id}")
    return ledger


def build_runner_command(plan, entry, plan_path, ledger_path, output_dir):
    """Build an exact, argument-list runner invocation (never a shell string)."""
    command = [
        sys.executable,
        str(ROOT / "runner.py"),
        "--run-id", str(entry["run_id"]),
        "--arm", "a1b0",
        "--seed", str(entry["seed"]),
        "--profile", str(plan["profile"]),
        "--users", str(plan["users"]),
        "--spawn-rate", str(plan["spawn_rate"]),
        "--duration", str(plan["duration_seconds"]),
        "--output-dir", str(output_dir),
        "--run-plan", str(Path(plan_path).resolve()),
        "--run-ledger", str(Path(ledger_path).resolve()),
    ]
    if plan.get("actuated") is True:
        command.append("--actuated")
    return command


def _failure_class(output):
    for marker, failure_class in REPAIR_MARKERS.items():
        if marker in output:
            return failure_class
    return None


def _invoke_repair_hook(hook, run_id, failure_class):
    """Invoke a bounded offline repair hook without inherited secrets."""
    command = [
        str(Path(hook).resolve()),
        "--run-id", run_id,
        "--failure-class", failure_class,
    ]
    safe_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    result = subprocess.run(
        command, cwd=ROOT, env=safe_env, text=True, capture_output=True,
        check=False,
    )
    if result.stdout:
        print(result.stdout, end="")
    if result.stderr:
        print(result.stderr, end="", file=sys.stderr)
    if result.returncode:
        raise CampaignError(f"repair hook failed with exit code {result.returncode}")


def execute_campaign(plan_path, ledger_path, output_dir, execute=False,
                     repair_hook=None, run_process=subprocess.run):
    """Plan or execute pending entries serially; return planned run IDs.

    ``runner.py`` remains responsible for both frozen-plan validation and live
    preflight. A successful subprocess must also produce a SEALED ledger entry.
    """
    try:
        plan = load_plan(plan_path)
    except RunPlanError as exc:
        raise CampaignError(f"invalid frozen plan: {exc}") from exc
    if plan.get("round") != "r2":
        raise CampaignError("driver is restricted to A1B0 R2")

    ledger = load_ledger(ledger_path, plan)
    recorded = {entry["run_id"]: entry for entry in ledger["runs"]}
    blocked = [entry for entry in ledger["runs"]
               if entry["status"] in {"HOLD", "INVALID"}]
    if blocked:
        item = blocked[0]
        raise CampaignError(
            f"campaign blocked by ledger {item['status']} for {item['run_id']}")

    pending = [entry for entry in plan["runs"]
               if entry["run_id"] not in recorded]
    if not execute:
        for entry in pending:
            command = build_runner_command(
                plan, entry, plan_path, ledger_path, output_dir)
            print("PLAN " + " ".join(command))
        return [entry["run_id"] for entry in pending]

    completed = []
    for entry in pending:
        run_id = entry["run_id"]
        command = build_runner_command(
            plan, entry, plan_path, ledger_path, output_dir)
        print(f"EXECUTE {run_id}", flush=True)
        result = run_process(
            command, cwd=ROOT, text=True, capture_output=True, check=False)
        if result.stdout:
            print(result.stdout, end="")
        if result.stderr:
            print(result.stderr, end="", file=sys.stderr)

        # Re-read the authoritative ledger after every subprocess. Never infer
        # evidence state from process output alone.
        ledger = load_ledger(ledger_path, plan)
        current = next(
            (item for item in ledger["runs"] if item["run_id"] == run_id), None)
        if current and current["status"] in {"HOLD", "INVALID"}:
            raise CampaignError(
                f"campaign stopped on {current['status']} for {run_id}")

        if result.returncode:
            combined = (result.stdout or "") + "\n" + (result.stderr or "")
            failure_class = _failure_class(combined)
            # Only explicit offline-code/gate classifications are eligible.
            # The hook cannot alter the plan, ledger, or any bundle through this
            # interface, and execution never resumes automatically after repair.
            if repair_hook and failure_class and current is None:
                _invoke_repair_hook(repair_hook, run_id, failure_class)
            raise CampaignError(
                f"runner failed for {run_id} with exit code {result.returncode}")

        if current is None:
            raise CampaignError(
                f"runner returned success without ledger evidence for {run_id}")
        if current["status"] != "SEALED":
            raise CampaignError(
                f"runner did not seal {run_id}: {current['status']}")
        completed.append(run_id)

    return completed


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True)
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--output-dir", default=str(ROOT / "runs"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--execute", action="store_true",
                      help="run serially after validation and runner live preflight")
    mode.add_argument("--dry-run", action="store_true",
                      help="print the validated plan (default)")
    parser.add_argument(
        "--repair-hook",
        help="executable hook; eligible only for explicitly tagged offline code/gate failures",
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    try:
        execute_campaign(
            Path(args.plan), Path(args.ledger), Path(args.output_dir),
            execute=args.execute, repair_hook=args.repair_hook)
    except CampaignError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
