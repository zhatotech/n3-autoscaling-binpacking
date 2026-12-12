"""Tests for reconciliation protocol resolution and verification in verify_run.

Tests frozen plan reconciliation_protocol rules:
- absent field => legacy_strict (rps 0.001)
- explicit legacy_strict => legacy_strict (rps 0.001)
- RECON_AMENDMENT_20261008 => amended (rps 0.1)
- dual_gate or other unknown IDs => fail closed
- run metadata binding requirements for amended vs legacy plans
- end-to-end integration with bundle verification
"""
import copy
import csv
import datetime as dt
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "tools"))

_rec_spec = importlib.util.spec_from_file_location(
    "reconcile_metric", ROOT / "tools" / "reconcile_metric.py"
)
if "reconcile_metric" in sys.modules:
    _reconcile = sys.modules["reconcile_metric"]
else:
    _reconcile = importlib.util.module_from_spec(_rec_spec)
    sys.modules["reconcile_metric"] = _reconcile
    _rec_spec.loader.exec_module(_reconcile)

_v_spec = importlib.util.spec_from_file_location(
    "verify_run", ROOT / "tools" / "verify_run.py"
)
verify_run = importlib.util.module_from_spec(_v_spec)
_v_spec.loader.exec_module(verify_run)

BASE_PLAN = {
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


def write_test_bundle(
    root: Path,
    plan,
    run_id="a1b0-r1-s101",
    seed=101,
    rps_offset=0.0,
    meta_protocol=None,
    omit_meta_protocol=True,
):
    raw = root / "raw"
    ctrl = root / "controller"
    telem = root / "telemetry"
    raw.mkdir(parents=True, exist_ok=True)
    ctrl.mkdir(parents=True, exist_ok=True)
    telem.mkdir(parents=True, exist_ok=True)

    t0 = dt.datetime(2026, 10, 6, 6, 0, 0, tzinfo=dt.timezone.utc)
    rows = []
    n = 30
    for i in range(n):
        ts = t0 + dt.timedelta(seconds=i * 0.5)
        rows.append({
            "timestamp_utc": ts.isoformat(),
            "run_id": run_id,
            "seed": seed,
            "method": "GET",
            "name": "GET /",
            "url": "/",
            "latency_ms": 100.0 + i,
            "response_length": 10,
            "status_code": 200,
            "success": True,
            "error": "",
        })
    with (raw / "raw-latency.csv").open("w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        wr.writeheader()
        wr.writerows(rows)

    (raw / "locust-exit-code").write_text("0\n")
    (raw / "summary.json").write_text(
        json.dumps({
            "run_id": run_id,
            "seed": seed,
            "workload_profile": "steady-medium",
            "request_count": n,
            "total_requests": n,
            "windows_published": 1,
            "residual_tail_requests": 0,
            "residual_tail_seconds": 0.0,
            "failure_count": 0,
            "failure_rate": 0.0,
            "telemetry_publish_attempts": 3,
            "telemetry_publish_failures": 0,
            "telemetry_publish_acknowledged": 3,
            "started_at_utc": t0.isoformat(),
            "ended_at_utc": (t0 + dt.timedelta(seconds=15)).isoformat(),
        }) + "\n"
    )

    replayed = _reconcile.replay_windows(raw / "raw-latency.csv")
    with (ctrl / "decisions.jsonl").open("w") as fh:
        for i, w in enumerate(replayed, start=1):
            observed_rps = w["rps"] + rps_offset
            record = {
                "run_id": run_id,
                "timestamp": 1791267000 + i * 10,
                "rps_total": observed_rps,
                "p90_ms": w["p90_ms"],
                "rps_per_pod": observed_rps,
                "current_replicas": 1,
                "desired_replicas": 1,
                "action": "hold",
                "reason": "in_deadband",
                "actuated": False,
                "window_id": f"{run_id}-w{i:05d}",
                "window_requests": w["n"],
                "window_duration_s": w["n"] / observed_rps,
            }
            fh.write(json.dumps(record) + "\n")

    (telem / "events-snapshot.json").write_text(json.dumps({"items": []}))
    (telem / "pods-snapshot.json").write_text(json.dumps({"items": []}))
    sample_matrix = [{
        "metric": {"pod": f"frontend-{run_id}", "container": "server"},
        "values": [[1791267000.0, "0.15"], [1791267005.0, "0.18"]],
    }]
    for name in (
        "prometheus-container-cpu.json",
        "prometheus-container-memory.json",
        "prometheus-node-cpu.json",
    ):
        (telem / name).write_text(
            json.dumps({"status": "success", "data": {"resultType": "matrix", "result": sample_matrix}})
        )

    (root / "cleanup-receipt.json").write_text(
        json.dumps({
            "job_name": "job-" + run_id,
            "job_deleted": True,
            "verified_absent": True,
            "checked_at_utc": t0.isoformat(),
        }) + "\n"
    )

    from config_provenance import build_bundle_record

    cm_dict = {
        "a1b0-collector-script": {
            "locustfile.py": "# locust fixture\n",
            "telemetry_writer.py": "# telemetry fixture\n",
        },
        "a1b0-controller-script": {
            "autoscaler.py": "# autoscaler fixture\n",
            "runtime.py": "# runtime fixture\n",
            "telemetry.py": "# telemetry fixture\n",
        },
    }
    deploy_dict = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "a1b0-controller", "namespace": "phd-ms-autoscale-a1b0"},
        "spec": {
            "template": {
                "spec": {
                    "schedulerName": "default-scheduler",
                    "serviceAccountName": "a1b0-controller-sa",
                    "containers": [{
                        "name": "controller",
                        "image": "docker.io/locustio/locust@sha256:fixture",
                        "env": [
                            {"name": "RUN_ID", "value": run_id},
                            {"name": "ACTUATED", "value": "true"},
                            {"name": "TARGET_RPS_PER_POD", "value": "20"},
                            {"name": "P90_GUARDRAIL_MS", "value": "500"},
                            {"name": "FRESHNESS_SECONDS", "value": "5"},
                            {"name": "LOOP_SECONDS", "value": "5"},
                        ],
                    }],
                },
            },
        },
    }
    prov_record = build_bundle_record(cm_dict, deploy_dict)
    prov_report = {
        "verdict": "PASS",
        "checks": {
            "configmap_content_hash": "PASS",
            "controller_policy_fingerprint": "PASS",
        },
        "failures": [],
        "policy_fingerprint_sha256": prov_record["controller_policy_fingerprint_sha256"],
    }
    job_yaml_content = "apiVersion: batch/v1\nkind: Job\nmetadata:\n  name: job-" + run_id + "\n"
    (root / "job.yaml").write_text(job_yaml_content)

    plan_path = root.parent / "frozen-plan.json"
    plan_path.write_text(json.dumps(plan, sort_keys=True))

    meta = {
        "run_id": run_id,
        "seed": seed,
        "arm": "a1b0",
        "namespace": "phd-ms-autoscale-a1b0",
        "profile": "steady-medium",
        "users": 50,
        "spawn_rate": 5,
        "duration_seconds": 180,
        "confirmatory": True,
        "actuated": True,
        "protocol": plan["protocol"],
        "plan_sha256": verify_run._sha256(plan_path),
        "plan_path": str(plan_path),
        "frozen_plan_snapshot": plan,
        "job_manifest_sha256": verify_run._sha256(root / "job.yaml"),
        "prometheus_export_status": "PASS",
        "config_provenance": prov_record,
        "config_provenance_report": prov_report,
    }
    if not omit_meta_protocol:
        meta["reconciliation_protocol"] = meta_protocol

    (root / "run-metadata.json").write_text(json.dumps(meta, indent=2) + "\n")

    files = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.name != "SHA256SUMS":
            files[str(p.relative_to(root))] = verify_run._sha256(p)
    (root / "SHA256SUMS").write_text(
        "".join(f"{v}  {k}\n" for k, v in sorted(files.items()))
    )


class ProtocolResolverTests(unittest.TestCase):
    def test_absent_field_resolves_to_legacy_strict(self):
        plan = dict(BASE_PLAN)
        plan.pop("reconciliation_protocol", None)
        resolved = verify_run.resolve_reconciliation_protocol(plan)
        self.assertEqual(resolved["protocol"], _reconcile.LEGACY_PROTOCOL)
        self.assertEqual(resolved["rps_tolerance"], _reconcile.LEGACY_RPS_TOLERANCE)
        self.assertFalse(resolved["amended"])

    def test_explicit_legacy_strict_resolves_to_legacy(self):
        plan = dict(BASE_PLAN)
        plan["reconciliation_protocol"] = "legacy_strict"
        resolved = verify_run.resolve_reconciliation_protocol(plan)
        self.assertEqual(resolved["protocol"], _reconcile.LEGACY_PROTOCOL)
        self.assertEqual(resolved["rps_tolerance"], _reconcile.LEGACY_RPS_TOLERANCE)
        self.assertFalse(resolved["amended"])

    def test_exact_amendment_id_resolves_to_amended(self):
        plan = dict(BASE_PLAN)
        plan["reconciliation_protocol"] = _reconcile.RECON_AMENDMENT_20261008
        resolved = verify_run.resolve_reconciliation_protocol(plan)
        self.assertEqual(resolved["protocol"], _reconcile.RECON_AMENDMENT_20261008)
        self.assertEqual(resolved["rps_tolerance"], _reconcile.AMENDED_RPS_TOLERANCE)
        self.assertTrue(resolved["amended"])

    def test_dual_gate_rejected_as_plan_protocol_fails_closed(self):
        plan = dict(BASE_PLAN)
        plan["reconciliation_protocol"] = "dual_gate"
        with self.assertRaises(ValueError):
            verify_run.resolve_reconciliation_protocol(plan)

    def test_arbitrary_or_unknown_protocol_fails_closed(self):
        for bad_id in ["unknown", "AMENDMENT_V2", 123, "", True, []]:
            plan = dict(BASE_PLAN)
            plan["reconciliation_protocol"] = bad_id
            with self.assertRaises(ValueError):
                verify_run.resolve_reconciliation_protocol(plan)


class EndToEndProtocolVerificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "a1b0-r1-s101"
        self.root.parent.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_legacy_plan_without_metadata_protocol_passes(self):
        plan = copy.deepcopy(BASE_PLAN)
        write_test_bundle(self.root, plan, omit_meta_protocol=True)
        report = verify_run.verify(self.root, plan)
        self.assertEqual(report["verdict"], "VALID")
        self.assertEqual(report["checks"]["run_configuration_identity"], "PASS")
        self.assertEqual(report["checks"]["raw_to_controller_reconciliation"], "PASS")

    def test_legacy_plan_rejects_quantized_drift_exceeding_1e3(self):
        plan = copy.deepcopy(BASE_PLAN)
        # offset 0.05 is within 0.1 but exceeds legacy 0.001
        write_test_bundle(self.root, plan, rps_offset=0.05, omit_meta_protocol=True)
        report = verify_run.verify(self.root, plan)
        self.assertEqual(report["verdict"], "INVALID")
        self.assertEqual(report["checks"]["raw_to_controller_reconciliation"], "FAIL")

    def test_amended_plan_accepts_quantized_drift_within_0_1(self):
        plan = copy.deepcopy(BASE_PLAN)
        plan["reconciliation_protocol"] = _reconcile.RECON_AMENDMENT_20261008
        write_test_bundle(
            self.root,
            plan,
            rps_offset=0.05,
            meta_protocol=_reconcile.RECON_AMENDMENT_20261008,
            omit_meta_protocol=False,
        )
        report = verify_run.verify(self.root, plan)
        self.assertEqual(report["verdict"], "VALID")
        self.assertEqual(report["checks"]["run_configuration_identity"], "PASS")
        self.assertEqual(report["checks"]["raw_to_controller_reconciliation"], "PASS")

    def test_amended_plan_requires_matching_run_metadata(self):
        plan = copy.deepcopy(BASE_PLAN)
        plan["reconciliation_protocol"] = _reconcile.RECON_AMENDMENT_20261008
        # Omit reconciliation_protocol from metadata
        write_test_bundle(self.root, plan, omit_meta_protocol=True)
        report = verify_run.verify(self.root, plan)
        self.assertEqual(report["verdict"], "INVALID")
        self.assertIn("run_configuration_identity", report["failures"])
        self.assertEqual(report["checks"]["run_configuration_identity"], "FAIL")

    def test_amended_plan_rejects_mismatched_metadata_protocol(self):
        plan = copy.deepcopy(BASE_PLAN)
        plan["reconciliation_protocol"] = _reconcile.RECON_AMENDMENT_20261008
        write_test_bundle(
            self.root,
            plan,
            meta_protocol="legacy_strict",
            omit_meta_protocol=False,
        )
        report = verify_run.verify(self.root, plan)
        self.assertEqual(report["verdict"], "INVALID")
        self.assertIn("run_configuration_identity", report["failures"])

    def test_amended_plan_rejects_drift_exceeding_0_1(self):
        plan = copy.deepcopy(BASE_PLAN)
        plan["reconciliation_protocol"] = _reconcile.RECON_AMENDMENT_20261008
        write_test_bundle(
            self.root,
            plan,
            rps_offset=0.15,
            meta_protocol=_reconcile.RECON_AMENDMENT_20261008,
            omit_meta_protocol=False,
        )
        report = verify_run.verify(self.root, plan)
        self.assertEqual(report["verdict"], "INVALID")
        self.assertIn("raw_to_controller_reconciliation", report["failures"])

    def test_unknown_plan_protocol_fails_closed_in_verify(self):
        plan = copy.deepcopy(BASE_PLAN)
        plan["reconciliation_protocol"] = "dual_gate"
        write_test_bundle(
            self.root,
            plan,
            meta_protocol="dual_gate",
            omit_meta_protocol=False,
        )
        report = verify_run.verify(self.root, plan)
        self.assertEqual(report["verdict"], "INVALID")
        self.assertIn("raw_to_controller_reconciliation", report["failures"])
        self.assertIn("run_configuration_identity", report["failures"])


if __name__ == "__main__":
    unittest.main()
