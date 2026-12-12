"""RED tests for the independent A1B0 run verifier.

The verifier is the only component allowed to declare a run valid. It must
reject membership failures, identity drift, checksum tampering, telemetry gaps
and missing cleanup evidence.
"""
import ast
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

spec = importlib.util.spec_from_file_location("verify_run", ROOT / "tools" / "verify_run.py")
verify_run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify_run)

_rec_spec = importlib.util.spec_from_file_location(
    "reconcile_metric", ROOT / "tools" / "reconcile_metric.py")
_reconcile = importlib.util.module_from_spec(_rec_spec)
sys.modules["reconcile_metric"] = _reconcile
_rec_spec.loader.exec_module(_reconcile)
# Reload verifier after registering the canonical reconciler module so both
# production code and tests exercise the same shared implementation.
spec = importlib.util.spec_from_file_location("verify_run", ROOT / "tools" / "verify_run.py")
verify_run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify_run)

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


def write_bundle(root: Path, run_id="a1b0-r1-s101", seed=101, n=30,
                 tamper_identity=False, tamper_hash=False, skip_cleanup=False,
                 window_metadata=True):
    raw = root / "raw"
    ctrl = root / "controller"
    telem = root / "telemetry"
    raw.mkdir(parents=True)
    ctrl.mkdir(parents=True)
    telem.mkdir(parents=True)

    t0 = dt.datetime(2026, 10, 6, 6, 0, 0, tzinfo=dt.timezone.utc)
    rows = []
    for i in range(n):
        ts = t0 + dt.timedelta(seconds=i * 0.5)
        row_id = run_id if not (tamper_identity and i == 5) else "a1b0-r1-s202"
        rows.append({"timestamp_utc": ts.isoformat(),
                     "run_id": row_id, "seed": seed, "method": "GET",
                     "name": "GET /", "url": "/", "latency_ms": 100.0 + i,
                     "response_length": 10, "status_code": 200,
                     "success": True, "error": ""})
    with (raw / "raw-latency.csv").open("w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        wr.writeheader()
        wr.writerows(rows)

    (raw / "locust-exit-code").write_text("0\n")
    (raw / "summary.json").write_text(json.dumps({
        "run_id": run_id, "seed": seed, "workload_profile": "steady-medium",
        "request_count": n, "total_requests": n, "windows_published": 1,
        "residual_tail_requests": 0, "residual_tail_seconds": 0.0,
        "failure_count": 0, "failure_rate": 0.0,
        "telemetry_publish_attempts": 3, "telemetry_publish_failures": 0,
        "telemetry_publish_acknowledged": 3,
        "started_at_utc": t0.isoformat(),
        "ended_at_utc": (t0 + dt.timedelta(seconds=15)).isoformat(),
    }) + "\n")

    # minimal controller decision log that faithfully reflects the raw capture
    replayed = _reconcile.replay_windows(raw / "raw-latency.csv")
    with (ctrl / "decisions.jsonl").open("w") as fh:
        for i, w in enumerate(replayed, start=1):
            record = {
                "run_id": run_id, "timestamp": 1791267000 + i * 10,
                "rps_total": w["rps"], "p90_ms": w["p90_ms"],
                "rps_per_pod": w["rps"], "current_replicas": 1,
                "desired_replicas": 1, "action": "hold",
                "reason": "in_deadband", "actuated": False}
            if window_metadata:
                # New instrument contract: explicit identity, count, denominator.
                record.update({
                    "window_id": f"{run_id}-w{i:05d}",
                    "window_requests": w["n"],
                    "window_duration_s": w["n"] / w["rps"],
                })
            fh.write(json.dumps(record) + "\n")

    (telem / "events-snapshot.json").write_text(json.dumps({"items": []}))
    (telem / "pods-snapshot.json").write_text(json.dumps({"items": []}))
    sample_matrix = [{
        "metric": {"pod": f"frontend-{run_id}", "container": "server"},
        "values": [[1791267000.0, "0.15"], [1791267005.0, "0.18"]],
    }]
    (telem / "prometheus-container-cpu.json").write_text(
        json.dumps({"status": "success", "data": {"resultType": "matrix", "result": sample_matrix}}))
    (telem / "prometheus-container-memory.json").write_text(
        json.dumps({"status": "success", "data": {"resultType": "matrix", "result": sample_matrix}}))
    (telem / "prometheus-node-cpu.json").write_text(
        json.dumps({"status": "success", "data": {"resultType": "matrix", "result": sample_matrix}}))

    if skip_cleanup:
        (root / "cleanup-receipt.json").write_text(json.dumps(
            {"job_deleted": False, "verified_absent": False}) + "\n")
    else:
        (root / "cleanup-receipt.json").write_text(json.dumps(
            {"job_name": "job-" + run_id, "job_deleted": True,
             "verified_absent": True, "checked_at_utc": t0.isoformat()}) + "\n")

    from config_provenance import build_bundle_record, canonical_sha256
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
    plan_path.write_text(json.dumps(PLAN))
    (root / "run-metadata.json").write_text(json.dumps({
        "run_id": run_id, "seed": seed, "arm": "a1b0",
        "namespace": "phd-ms-autoscale-a1b0",
        "profile": "steady-medium", "users": 50, "spawn_rate": 5,
        "duration_seconds": 180, "confirmatory": True, "actuated": True,
        "protocol": PLAN["protocol"],
        "plan_sha256": verify_run._sha256(plan_path),
        "plan_path": str(plan_path),
        "frozen_plan_snapshot": PLAN,
        "job_manifest_sha256": verify_run._sha256(root / "job.yaml"),
        "prometheus_export_status": "PASS",
        "config_provenance": prov_record,
        "config_provenance_report": prov_report,
    }, indent=2) + "\n")

    # seal
    files = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.name != "SHA256SUMS":
            files[str(p.relative_to(root))] = verify_run._sha256(p)
    (root / "SHA256SUMS").write_text(
        "".join(f"{v}  {k}\n" for k, v in sorted(files.items())))
    if tamper_hash:
        with (raw / "summary.json").open("a") as fh:
            fh.write(" ")
    return root


class VerifyRunTests(unittest.TestCase):
    def test_r2_plan_membership_uses_declared_round_prefix(self):
        plan = dict(PLAN)
        plan["round"] = "r2"
        plan["runs"] = [{"run_id": "a1b0-r2-s102", "seed": 102}]
        root = self.root.parent / "a1b0-r2-s102"
        write_bundle(root, run_id="a1b0-r2-s102", seed=102)
        rep = verify_run.verify(root, plan)
        self.assertEqual(rep["checks"]["plan_membership"], "PASS")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "a1b0-r1-s101"
        self.root.parent.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def report(self, **kw):
        write_bundle(self.root, **kw)
        return verify_run.verify(self.root, PLAN)

    def test_clean_bundle_passes(self):
        rep = self.report()
        self.assertEqual(rep["verdict"], "VALID", rep["failures"])
        self.assertEqual(rep["checks"]["plan_membership"], "PASS")

    def test_identity_drift_fails(self):
        rep = self.report(tamper_identity=True)
        self.assertEqual(rep["verdict"], "INVALID")
        self.assertIn("raw_row_identity", rep["failures"])

    def test_checksum_tampering_fails(self):
        rep = self.report(tamper_hash=True)
        self.assertEqual(rep["verdict"], "INVALID")
        self.assertIn("checksum_integrity", rep["failures"])

    def test_missing_cleanup_evidence_fails(self):
        rep = self.report(skip_cleanup=True)
        self.assertEqual(rep["verdict"], "INVALID")
        self.assertIn("cleanup_evidence", rep["failures"])

    def test_row_count_mismatch_fails(self):
        write_bundle(self.root, n=30)
        summary = json.loads((self.root / "raw" / "summary.json").read_text())
        summary["request_count"] = 999
        (self.root / "raw" / "summary.json").write_text(json.dumps(summary))
        rep = verify_run.verify(self.root, PLAN)
        self.assertEqual(rep["verdict"], "INVALID")
        self.assertIn("raw_row_count", rep["failures"])

    def test_non_member_run_id_fails(self):
        write_bundle(self.root, run_id="a1b0-r1-s999", seed=999)
        rep = verify_run.verify(self.root, PLAN)
        self.assertEqual(rep["verdict"], "INVALID")
        self.assertIn("plan_membership", rep["failures"])

    def test_pilot_id_is_never_valid(self):
        write_bundle(self.root, run_id="a1b0-pilot-s101", seed=101)
        rep = verify_run.verify(self.root, PLAN)
        self.assertEqual(rep["verdict"], "INVALID")
        self.assertIn("plan_membership", rep["failures"])

    def test_verifier_uses_shared_reconciler_and_holds_legacy_read_only(self):
        write_bundle(self.root, window_metadata=False)
        before = {p.relative_to(self.root): verify_run._sha256(p)
                  for p in self.root.rglob("*") if p.is_file()}
        calls = []
        original = _reconcile.reconcile_windows

        def capture(replayed, observed, **kwargs):
            calls.append(kwargs)
            return original(replayed, observed, **kwargs)

        _reconcile.reconcile_windows = capture
        try:
            rep = verify_run.verify(self.root, PLAN)
        finally:
            _reconcile.reconcile_windows = original

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["rps_tolerance"], 1e-3)
        self.assertEqual(calls[0]["p90_tolerance"], 0.0005)
        self.assertTrue(calls[0]["legacy"])
        self.assertEqual(rep["checks"]["raw_to_controller_reconciliation"], "HOLD")
        self.assertNotEqual(rep["verdict"], "VALID")
        after = {p.relative_to(self.root): verify_run._sha256(p)
                 for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_new_contract_malformed_metadata_fails_in_verifier(self):
        write_bundle(self.root)
        lines = (self.root / "controller" / "decisions.jsonl").read_text().splitlines()
        decisions = [json.loads(line) for line in lines]
        decisions[0]["window_requests"] = -1
        (self.root / "controller" / "decisions.jsonl").write_text(
            "\n".join(json.dumps(d) for d in decisions) + "\n")
        rep = verify_run.verify(self.root, PLAN)
        self.assertEqual(rep["checks"]["raw_to_controller_reconciliation"], "FAIL")
        self.assertIn("raw_to_controller_reconciliation", rep["failures"])
        self.assertEqual(verify_run.classify_outcome(rep), "INVALID")

    def test_new_contract_windows_reconcile_in_verifier(self):
        write_bundle(self.root)
        rep = verify_run.verify(self.root, PLAN)
        self.assertEqual(rep["checks"]["raw_to_controller_reconciliation"], "PASS")

    def reseal(self):
        files = {}
        for p in sorted(self.root.rglob("*")):
            if p.is_file() and p.name != "SHA256SUMS":
                files[str(p.relative_to(self.root))] = verify_run._sha256(p)
        (self.root / "SHA256SUMS").write_text(
            "".join(f"{v}  {k}\n" for k, v in sorted(files.items())))

    def test_prometheus_failure_fails_closed(self):
        write_bundle(self.root)
        meta = json.loads((self.root / "run-metadata.json").read_text())
        meta["prometheus_export_status"] = "FAIL"
        (self.root / "run-metadata.json").write_text(json.dumps(meta))
        self.reseal()
        rep = verify_run.verify(self.root, PLAN)
        self.assertEqual(rep["verdict"], "INVALID")
        self.assertIn("prometheus_export", rep["failures"])

    def test_prometheus_empty_result_fails_closed(self):
        """An export that is API-successful but carries no samples is not evidence."""
        write_bundle(self.root)
        for p in (self.root / "telemetry").glob("prometheus-*.json"):
            p.write_text(json.dumps({"status": "success", "data": {
                "resultType": "matrix", "result": []}}))
        self.reseal()
        rep = verify_run.verify(self.root, PLAN)
        self.assertEqual(rep["verdict"], "INVALID")
        self.assertIn("prometheus_export", rep["failures"])

    def test_prometheus_malformed_series_fails_closed(self):
        """A series without metric labels or without samples must not seal a run."""
        write_bundle(self.root)
        p = self.root / "telemetry" / "prometheus-container-cpu.json"
        p.write_text(json.dumps({"status": "success", "data": {
            "resultType": "matrix",
            "result": [{"metric": {"pod": "frontend"}, "values": []}]}}))
        self.reseal()
        rep = verify_run.verify(self.root, PLAN)
        self.assertEqual(rep["verdict"], "INVALID")
        self.assertIn("prometheus_export", rep["failures"])

    def test_missing_provenance_fails_closed(self):
        write_bundle(self.root)
        meta = json.loads((self.root / "run-metadata.json").read_text())
        del meta["config_provenance"]
        (self.root / "run-metadata.json").write_text(json.dumps(meta))
        self.reseal()
        rep = verify_run.verify(self.root, PLAN)
        self.assertEqual(rep["verdict"], "INVALID")
        self.assertIn("config_provenance", rep["failures"])

    def test_missing_decision_log_fails_closed(self):
        write_bundle(self.root)
        (self.root / "controller" / "decisions.jsonl").unlink()
        self.reseal()
        rep = verify_run.verify(self.root, PLAN)
        self.assertEqual(rep["verdict"], "INVALID")
        self.assertIn("controller_decisions", rep["failures"])


    def test_provenance_report_failure_fails_closed(self):
        write_bundle(self.root)
        meta = json.loads((self.root / "run-metadata.json").read_text())
        meta["config_provenance_report"]["verdict"] = "FAIL"
        meta["config_provenance_report"]["failures"] = ["configmap_content_hash"]
        (self.root / "run-metadata.json").write_text(json.dumps(meta))
        self.reseal()
        rep = verify_run.verify(self.root, PLAN)
        self.assertEqual(rep["verdict"], "INVALID")
        self.assertIn("config_provenance", rep["failures"])

    def test_provenance_run_id_mismatch_fails_closed(self):
        write_bundle(self.root)
        meta = json.loads((self.root / "run-metadata.json").read_text())
        meta["config_provenance"]["treatment_env"]["RUN_ID"] = "a1b0-r1-s202"
        (self.root / "run-metadata.json").write_text(json.dumps(meta))
        self.reseal()
        rep = verify_run.verify(self.root, PLAN)
        self.assertEqual(rep["verdict"], "INVALID")
        self.assertIn("config_provenance", rep["failures"])

    def test_missing_prometheus_export_file_fails_closed(self):
        write_bundle(self.root)
        (self.root / "telemetry" / "prometheus-node-cpu.json").unlink()
        self.reseal()
        rep = verify_run.verify(self.root, PLAN)
        self.assertEqual(rep["verdict"], "INVALID")
        self.assertIn("prometheus_export", rep["failures"])

    def test_prometheus_api_error_payload_fails_closed(self):
        write_bundle(self.root)
        (self.root / "telemetry" / "prometheus-container-cpu.json").write_text(
            json.dumps({"status": "error", "errorType": "bad_data", "error": "x"}))
        self.reseal()
        rep = verify_run.verify(self.root, PLAN)
        self.assertEqual(rep["verdict"], "INVALID")
        self.assertIn("prometheus_export", rep["failures"])

    def test_ledger_entry_must_match_verification_report(self):
        write_bundle(self.root)
        rep = verify_run.verify(self.root, PLAN)
        (self.root / "verification-report.json").write_text(
            json.dumps(rep, indent=2, sort_keys=True) + "\n")
        ledger = {"entries": [{
            "run_id": "a1b0-r1-s101", "seed": 101, "status": "HOLD",
            "reason": "wrong status",
            "artifact_count": 99,
            "run_metadata_sha256": "0" * 64,
            "verification_report_sha256": verify_run._sha256(
                self.root / "verification-report.json"),
        }]}
        self.reseal()
        out = verify_run.verify_ledger(self.root, PLAN, ledger)
        self.assertEqual(out["verdict"], "INVALID", out)
        self.assertIn("status_matches_verdict", out["failures"])

    def test_ledger_missing_entry_fails_closed(self):
        write_bundle(self.root)
        out = verify_run.verify_ledger(self.root, PLAN, {"entries": []})
        self.assertEqual(out["verdict"], "INVALID", out)
        self.assertIn("ledger_membership", out["failures"])

    def test_classify_outcome_integrity_failure_is_invalid(self):
        rep = {"verdict": "INVALID", "failures": ["checksum_manifest", "raw_row_count"]}
        self.assertEqual(verify_run.classify_outcome(rep), "INVALID")

    def test_classify_outcome_operational_failure_is_hold(self):
        rep = {"verdict": "INVALID", "failures": ["workload_exit"]}
        self.assertEqual(verify_run.classify_outcome(rep), "HOLD")

    def test_classify_outcome_valid_is_sealed(self):
        rep = {"verdict": "VALID", "failures": []}
        self.assertEqual(verify_run.classify_outcome(rep), "SEALED")

    def test_ledger_consistent_entry_passes(self):
        write_bundle(self.root)
        rep = verify_run.verify(self.root, PLAN)
        files = {}
        for p in sorted(self.root.rglob("*")):
            if p.is_file() and p.name != "SHA256SUMS":
                files[str(p.relative_to(self.root))] = verify_run._sha256(p)
        ledger = {"entries": [{
            "run_id": "a1b0-r1-s101", "seed": 101,
            "status": "SEALED" if rep["verdict"] == "VALID" else "HOLD",
            "reason": "verifier VALID" if rep["verdict"] == "VALID" else "verifier failures",
            "artifact_count": len(files),
            "run_metadata_sha256": verify_run._sha256(self.root / "run-metadata.json"),
            "verification_report_sha256": verify_run._sha256(
                self.root / "run-metadata.json"),  # placeholder replaced below
        }]}
        (self.root / "verification-report.json").write_text(
            json.dumps(rep, indent=2, sort_keys=True) + "\n")
        ledger["entries"][0]["verification_report_sha256"] = verify_run._sha256(
            self.root / "verification-report.json")
        files["verification-report.json"] = verify_run._sha256(
            self.root / "verification-report.json")
        ledger["entries"][0]["artifact_count"] = len(files)
        self.reseal()
        out = verify_run.verify_ledger(self.root, PLAN, ledger)
        self.assertEqual(out["verdict"], "VALID", out)

    def test_reconciliation_protocol_defaults_to_legacy_strict(self):
        resolved = verify_run.resolve_reconciliation_protocol(PLAN)
        self.assertEqual(resolved["protocol"], _reconcile.LEGACY_PROTOCOL)
        self.assertEqual(resolved["rps_tolerance"], _reconcile.LEGACY_RPS_TOLERANCE)
        self.assertFalse(resolved["amended"])

    def test_reconciliation_protocol_accepts_only_exact_amendment(self):
        plan = dict(PLAN)
        plan["reconciliation_protocol"] = _reconcile.RECON_AMENDMENT_20261008
        resolved = verify_run.resolve_reconciliation_protocol(plan)
        self.assertEqual(resolved["protocol"], _reconcile.RECON_AMENDMENT_20261008)
        self.assertEqual(resolved["rps_tolerance"], _reconcile.AMENDED_RPS_TOLERANCE)
        self.assertTrue(resolved["amended"])

    def test_unknown_reconciliation_protocol_fails_closed(self):
        plan = dict(PLAN)
        plan["reconciliation_protocol"] = "dual_gate"
        with self.assertRaises(ValueError):
            verify_run.resolve_reconciliation_protocol(plan)
        plan["reconciliation_protocol"] = "UNAPPROVED"
        with self.assertRaises(ValueError):
            verify_run.resolve_reconciliation_protocol(plan)

    def test_amended_protocol_is_wired_to_reconciler(self):
        write_bundle(self.root)
        plan = dict(PLAN)
        plan["reconciliation_protocol"] = _reconcile.RECON_AMENDMENT_20261008
        calls = []
        original = _reconcile.reconcile_windows

        def capture(replayed, observed, **kwargs):
            calls.append(kwargs)
            return original(replayed, observed, **kwargs)

        _reconcile.reconcile_windows = capture
        try:
            verify_run.verify(self.root, plan)
        finally:
            _reconcile.reconcile_windows = original
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["protocol"], _reconcile.RECON_AMENDMENT_20261008)
        self.assertEqual(calls[0]["rps_tolerance"], _reconcile.AMENDED_RPS_TOLERANCE)
        self.assertEqual(calls[0]["p90_tolerance"], 0.0005)



class RendererProvenanceContractTests(unittest.TestCase):
    def test_required_configmap_keys_derive_from_renderer(self):
        keys = verify_run.renderer_required_configmap_keys()
        self.assertEqual(keys["a1b0-controller-script"], {"runtime.py", "autoscaler.py", "telemetry.py"})
        self.assertEqual(keys["a1b0-collector-script"], {"locustfile.py", "telemetry_writer.py"})


if __name__ == "__main__":
    unittest.main()
