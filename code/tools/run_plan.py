#!/usr/bin/env python3
"""Frozen A1B0 confirmatory run-plan and append-only ledger gate."""
import json
import os
import contextlib
import fcntl
import tempfile
from pathlib import Path


class RunPlanError(ValueError):
    pass


def load_plan(path):
    path = Path(path)
    try:
        plan = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise RunPlanError(f"cannot load plan: {exc}") from exc
    if plan.get("protocol_status") != "FROZEN":
        raise RunPlanError("run plan is not FROZEN")
    if plan.get("arm") != "a1b0":
        raise RunPlanError("run plan arm must be a1b0")
    runs = plan.get("runs")
    seeds = plan.get("seeds")
    round_id = plan.get("round", "r1")
    if not isinstance(runs, list):
        raise RunPlanError("plan runs must be a list")
    if not isinstance(seeds, list):
        raise RunPlanError("plan seeds must be a list")

    if round_id == "r1":
        expected_len = 5
        id_prefix = "a1b0-r1-s"
    elif round_id == "r2":
        expected_len = 5
        id_prefix = "a1b0-r2-s"
        if plan.get("actuated") is not True:
            raise RunPlanError("R2 plan must declare actuated: true")
        if 101 in seeds or any(r.get("seed") == 101 for r in runs):
            raise RunPlanError("seed 101 is burned and forbidden in R2 plan")
    else:
        raise RunPlanError(f"unsupported plan round: {round_id}")

    if len(runs) != expected_len:
        raise RunPlanError(f"frozen plan must contain exactly {expected_len} runs for round {round_id}")
    if len(seeds) != expected_len or len(set(seeds)) != expected_len:
        raise RunPlanError(f"frozen plan must contain {expected_len} distinct seeds")
    ids = [r.get("run_id") for r in runs]
    if len(set(ids)) != expected_len or any(not str(x).startswith(id_prefix) for x in ids):
        raise RunPlanError(f"run IDs must be distinct canonical {id_prefix} IDs")
    if sorted(int(r["seed"]) for r in runs) != sorted(int(s) for s in seeds):
        raise RunPlanError("run IDs/seeds do not match plan seed set")
    for key in ("target_rps_per_pod", "p90_threshold_ms", "window_seconds",
                "scheduler", "users", "spawn_rate", "duration_seconds", "profile"):
        if key not in plan:
            raise RunPlanError(f"frozen plan is missing required key: {key}")
    if plan["scheduler"] != "default-scheduler":
        raise RunPlanError("frozen plan must pin scheduler default-scheduler")
    if plan["controller_policy"] != "RPS_PER_POD_WITH_P90_GUARDRAIL_HOLD":
        raise RunPlanError("frozen plan must pin the RPS/pod + p90 hold policy")
    return plan


def expected_run_ids(plan):
    return [r["run_id"] for r in plan["runs"]]


def validate_run_request(plan, request, run_dir_exists=False):
    run_id = request.get("run_id", "")
    if run_id not in expected_run_ids(plan):
        if "pilot" in run_id:
            raise RunPlanError("pilot IDs are not allowed for confirmatory runs")
        raise RunPlanError(f"run_id {run_id} is not in frozen run plan")
    entry = next(r for r in plan["runs"] if r["run_id"] == run_id)
    if int(request.get("seed")) != int(entry["seed"]):
        raise RunPlanError("seed does not match run_id")
    checks = {"profile": plan["profile"], "users": plan["users"],
              "spawn_rate": plan["spawn_rate"],
              "duration": plan["duration_seconds"]}
    for field, expected in checks.items():
        if request.get(field) != expected:
            raise RunPlanError(f"{field} does not match frozen plan")
    if request.get("actuated") is not plan.get("actuated", True):
        raise RunPlanError("A1B0 confirmatory runs must enable the treatment controller: "
                           "actuated does not match frozen plan")
    if request.get("arm", "a1b0") != "a1b0":
        raise RunPlanError("request arm must be a1b0")
    if run_dir_exists:
        raise RunPlanError("run directory already exists")


def validate_admission(run_id, protocol_status):
    """Fail closed until a separately approved pilot allowlist exists."""
    raise RunPlanError("admission mode is disabled; no approved pilot allowlist")



def _atomic_write(path, data):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


@contextlib.contextmanager
def _ledger_lock(path):
    """Serialize ledger mutation across processes with an exclusive lockfile.

    os.replace alone prevents readers from seeing partial JSON but allows two
    concurrent appenders to read the same old state and lose one update. The
    lock is taken for the whole read-modify-write cycle.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def plan_sha256(plan):
    return __import__('hashlib').sha256(
        json.dumps(plan, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def initialize_ledger(path, plan):
    path = Path(path)
    with _ledger_lock(path):
        if path.exists():
            raise RunPlanError("ledger already exists; refusing overwrite")
        _atomic_write(path, {"protocol": plan["protocol"], "arm": "a1b0",
                             "plan_sha256": plan_sha256(plan), "runs": []})


def append_ledger_entry(path, entry, plan=None):
    path = Path(path)
    with _ledger_lock(path):
        if not path.exists():
            raise RunPlanError("ledger does not exist")
        data = json.loads(path.read_text())
        run_id = entry.get("run_id")
        # Bind every entry to the frozen plan that initialized this ledger; a
        # known-looking ID is not enough if the plan differs.
        if entry.get("plan_sha256") != data.get("plan_sha256"):
            raise RunPlanError("ledger entry plan hash does not match initialized frozen plan")
        if plan is not None:
            if run_id not in expected_run_ids(plan):
                raise RunPlanError("ledger entry run_id is not in frozen plan")
            entry_seed = next(r["seed"] for r in plan["runs"] if r["run_id"] == run_id)
            if int(entry.get("seed")) != int(entry_seed):
                raise RunPlanError("ledger entry seed does not match frozen plan run")
        if entry.get("status") not in {"PENDING", "SEALED", "HOLD", "INVALID"}:
            raise RunPlanError("invalid ledger status")
        if any(x.get("run_id") == run_id for x in data.get("runs", [])):
            raise RunPlanError("run_id already recorded; ledger is append-only")
        data.setdefault("runs", []).append(dict(entry))
        _atomic_write(path, data)
