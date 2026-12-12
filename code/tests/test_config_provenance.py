"""RED-first tests for live-configuration provenance binding (A1B0 confirmatory).

A confirmatory bundle must prove which configuration actually produced the data:
the collector/controller ConfigMap contents and the controller policy fingerprint
must be recorded and independently recomputable from the bundle alone.
"""
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

spec = importlib.util.spec_from_file_location(
    "config_provenance", ROOT / "tools" / "config_provenance.py")
cp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cp)


CM_FIXTURE = {
    "a1b0-collector-script": {
        "locustfile.py": "print('collector v1')\n",
        "telemetry_writer.py": "print('writer v1')\n",
    },
    "a1b0-controller-script": {
        "autoscaler.py": "print('autoscaler v1')\n",
        "runtime.py": "print('runtime v1')\n",
    },
}

DEPLOY_FIXTURE = {
    "metadata": {"name": "a1b0-controller", "resourceVersion": "12345",
                 "uid": "abc-def"},
    "spec": {
        "replicas": 7,
        "template": {
            "spec": {
                "schedulerName": "default-scheduler",
                "serviceAccountName": "a1b0-controller-sa",
                "containers": [{
                    "name": "controller",
                    "image": "controller@sha256:deadbeef",
                    "env": [
                        {"name": "RUN_ID", "value": "a1b0-pilot-actuated-s303"},
                        {"name": "ACTUATED", "value": "true"},
                        {"name": "POD_NAMESPACE", "value": "phd-ms-autoscale-a1b0"},
                        {"name": "TARGET_DEPLOYMENT", "value": "frontend"},
                        {"name": "TARGET_RPS_PER_POD", "value": "20"},
                        {"name": "P90_GUARDRAIL_MS", "value": "500"},
                        {"name": "FRESHNESS_SECONDS", "value": "5"},
                        {"name": "LOOP_SECONDS", "value": "5"},
                        {"name": "DECISION_LOG", "value": "/var/log/a1b0/decisions.jsonl"},
                        {"name": "A1B0_STATE_TOKEN",
                         "valueFrom": {"secretKeyRef": {"name": "a1b0-controller-token",
                                                        "key": "token"}}},
                    ],
                }],
            }
        },
    },
}


class ConfigMapProvenanceTests(unittest.TestCase):
    def test_records_hash_and_content_per_key(self):
        rec = cp.configmap_record(CM_FIXTURE)
        self.assertEqual(sorted(rec), ["a1b0-collector-script", "a1b0-controller-script"])
        entry = rec["a1b0-collector-script"]["locustfile.py"]
        self.assertEqual(entry["sha256"], cp.sha256_text("print('collector v1')\n"))
        self.assertEqual(entry["content"], "print('collector v1')\n")
        self.assertEqual(entry["bytes"], len("print('collector v1')\n"))

    def test_hash_is_deterministic_across_key_order(self):
        reordered = {k: dict(reversed(list(v.items()))) for k, v in CM_FIXTURE.items()}
        self.assertEqual(cp.configmap_record(CM_FIXTURE), cp.configmap_record(reordered))

    def test_recomputation_from_bundle_detects_tampering(self):
        rec = cp.configmap_record(CM_FIXTURE)
        rec["a1b0-controller-script"]["runtime.py"]["content"] = "print('evil')\n"
        checks = cp.verify_configmap_record(rec, CM_FIXTURE)
        self.assertEqual(checks["configmap_content_hash"], "FAIL")

    def test_recomputation_from_bundle_passes_when_untouched(self):
        rec = cp.configmap_record(CM_FIXTURE)
        checks = cp.verify_configmap_record(rec, CM_FIXTURE)
        self.assertEqual(checks["configmap_content_hash"], "PASS")

    def test_extra_live_key_fails_closed(self):
        rec = cp.configmap_record(CM_FIXTURE)
        live = {k: dict(v) for k, v in CM_FIXTURE.items()}
        live["a1b0-collector-script"]["backdoor.py"] = "print('extra')\n"
        checks = cp.verify_configmap_record(rec, live)
        self.assertEqual(checks["configmap_content_hash"], "FAIL")

    def test_missing_live_key_fails_closed(self):
        rec = cp.configmap_record(CM_FIXTURE)
        live = {k: dict(v) for k, v in CM_FIXTURE.items()}
        live["a1b0-controller-script"].pop("runtime.py")
        checks = cp.verify_configmap_record(rec, live)
        self.assertEqual(checks["configmap_content_hash"], "FAIL")

    def test_local_source_drift_is_detected(self):
        rec = cp.configmap_record(CM_FIXTURE)
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "locustfile.py"
            src.write_text("print('different locally')\n")
            sources = {("a1b0-collector-script", "locustfile.py"): str(src)}
            checks = cp.verify_configmap_record(rec, CM_FIXTURE, local_sources=sources)
        self.assertEqual(checks["configmap_matches_local_source"], "FAIL")

    def test_local_source_match_passes(self):
        rec = cp.configmap_record(CM_FIXTURE)
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "locustfile.py"
            src.write_text("print('collector v1')\n")
            sources = {("a1b0-collector-script", "locustfile.py"): str(src)}
            checks = cp.verify_configmap_record(rec, CM_FIXTURE, local_sources=sources)
        self.assertEqual(checks["configmap_matches_local_source"], "PASS")


class DeploymentFingerprintTests(unittest.TestCase):
    def test_fingerprint_excludes_mutable_and_per_run_fields(self):
        fp = cp.deployment_fingerprint(DEPLOY_FIXTURE)
        blob = json.dumps(fp, sort_keys=True)
        self.assertNotIn("resourceVersion", blob)
        self.assertNotIn("12345", blob)
        self.assertNotIn("abc-def", blob)
        # replicas is per-run state, not policy
        self.assertNotIn('"replicas"', blob)
        # per-run identity/treatment toggles are recorded separately
        self.assertNotIn("a1b0-pilot-actuated-s303", blob)
        # secrets must never enter the fingerprint
        self.assertNotIn("A1B0_STATE_TOKEN", blob)
        self.assertNotIn("token", blob)

    def test_fingerprint_keeps_policy_defining_values(self):
        fp = cp.deployment_fingerprint(DEPLOY_FIXTURE)
        blob = json.dumps(fp, sort_keys=True)
        for expected in ["TARGET_RPS_PER_POD", "P90_GUARDRAIL_MS", "FRESHNESS_SECONDS",
                         "LOOP_SECONDS", "default-scheduler", "frontend",
                         "controller@sha256:deadbeef"]:
            self.assertIn(expected, blob)

    def test_fingerprint_hash_is_stable_under_unrelated_metadata_change(self):
        a = cp.deployment_fingerprint(DEPLOY_FIXTURE)
        mutated = json.loads(json.dumps(DEPLOY_FIXTURE))
        mutated["metadata"]["resourceVersion"] = "99999"
        mutated["spec"]["replicas"] = 1
        mutated["spec"]["template"]["spec"]["containers"][0]["env"][0]["value"] = "a1b0-r1-s101"
        b = cp.deployment_fingerprint(mutated)
        self.assertEqual(cp.canonical_sha256(a), cp.canonical_sha256(b))

    def test_fingerprint_hash_changes_when_policy_changes(self):
        mutated = json.loads(json.dumps(DEPLOY_FIXTURE))
        mutated["spec"]["template"]["spec"]["containers"][0]["env"][5]["value"] = "900"
        a = cp.deployment_fingerprint(DEPLOY_FIXTURE)
        b = cp.deployment_fingerprint(mutated)
        self.assertNotEqual(cp.canonical_sha256(a), cp.canonical_sha256(b))

    def test_treatment_env_is_recorded_separately(self):
        te = cp.treatment_env(DEPLOY_FIXTURE)
        self.assertEqual(te["RUN_ID"], "a1b0-pilot-actuated-s303")
        self.assertEqual(te["ACTUATED"], "true")

    def test_canonical_sha256_is_key_order_independent(self):
        a = {"x": 1, "y": [1, 2]}
        b = {"y": [1, 2], "x": 1}
        self.assertEqual(cp.canonical_sha256(a), cp.canonical_sha256(b))


class BundleRecordTests(unittest.TestCase):
    def test_build_bundle_record_shape(self):
        rec = cp.build_bundle_record(CM_FIXTURE, DEPLOY_FIXTURE)
        self.assertEqual(rec["schema"], "a1b0-config-provenance/v1")
        self.assertIn("configmaps", rec)
        self.assertIn("controller_policy_fingerprint_sha256", rec)
        self.assertIn("controller_image", rec)
        self.assertIn("scheduler", rec)
        self.assertEqual(rec["scheduler"], "default-scheduler")

    def test_full_verify_passes_for_untampered_record(self):
        rec = cp.build_bundle_record(CM_FIXTURE, DEPLOY_FIXTURE)
        report = cp.verify_provenance(rec, DEPLOY_FIXTURE, CM_FIXTURE)
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["failures"], [])

    def test_full_verify_fails_when_policy_drifts(self):
        rec = cp.build_bundle_record(CM_FIXTURE, DEPLOY_FIXTURE)
        live = json.loads(json.dumps(DEPLOY_FIXTURE))
        live["spec"]["template"]["spec"]["containers"][0]["env"][5]["value"] = "42"
        report = cp.verify_provenance(rec, live, CM_FIXTURE)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIn("controller_policy_fingerprint", report["failures"])

    def test_full_verify_fails_when_configmap_content_drifts(self):
        rec = cp.build_bundle_record(CM_FIXTURE, DEPLOY_FIXTURE)
        live = json.loads(json.dumps(CM_FIXTURE))
        live["a1b0-controller-script"]["runtime.py"] = "print('drifted')\n"
        report = cp.verify_provenance(rec, DEPLOY_FIXTURE, live)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertIn("configmap_content_hash", report["failures"])


if __name__ == "__main__":
    unittest.main()
