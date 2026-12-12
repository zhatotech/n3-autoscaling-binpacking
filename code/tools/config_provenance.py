"""Live configuration and provenance binding for A1B0 confirmatory runs.

Computes deterministic, canonical hashes of in-cluster ConfigMaps and the
controller Deployment policy spec so runs are bound to exact code and policy,
not just to local source copies that may have drifted.
"""
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Optional


POLICY_ENV_KEYS = {
    "POD_NAMESPACE",
    "TARGET_DEPLOYMENT",
    "TARGET_RPS_PER_POD",
    "P90_GUARDRAIL_MS",
    "FRESHNESS_SECONDS",
    "LOOP_SECONDS",
    "DECISION_LOG",
}

TREATMENT_ENV_KEYS = {
    "RUN_ID",
    "ACTUATED",
}


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def canonical_sha256(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def configmap_record(cm_dict: Dict[str, Dict[str, str]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for cm_name in sorted(cm_dict.keys()):
        cm_entry: Dict[str, Any] = {}
        data = cm_dict[cm_name]
        for key in sorted(data.keys()):
            val = data[key]
            cm_entry[key] = {
                "sha256": sha256_text(val),
                "bytes": len(val.encode("utf-8")),
                "content": val,
            }
        out[cm_name] = cm_entry
    return out


def deployment_fingerprint(deploy_dict: Dict[str, Any]) -> Dict[str, Any]:
    spec = deploy_dict.get("spec", {})
    template = spec.get("template", {})
    t_spec = template.get("spec", {})
    containers = t_spec.get("containers", [])
    c0 = containers[0] if containers else {}

    env_list = c0.get("env", [])
    policy_env: Dict[str, str] = {}
    for item in env_list:
        name = item.get("name")
        if name in POLICY_ENV_KEYS:
            policy_env[name] = str(item.get("value", ""))

    return {
        "schedulerName": t_spec.get("schedulerName"),
        "serviceAccountName": t_spec.get("serviceAccountName"),
        "container_name": c0.get("name"),
        "container_image": c0.get("image"),
        "policy_env": policy_env,
    }


def treatment_env(deploy_dict: Dict[str, Any]) -> Dict[str, str]:
    spec = deploy_dict.get("spec", {})
    containers = spec.get("template", {}).get("spec", {}).get("containers", [])
    c0 = containers[0] if containers else {}
    out: Dict[str, str] = {}
    for item in c0.get("env", []):
        name = item.get("name")
        if name in TREATMENT_ENV_KEYS:
            out[name] = str(item.get("value", ""))
    return out


def build_bundle_record(cm_dict: Dict[str, Dict[str, str]],
                        deploy_dict: Dict[str, Any]) -> Dict[str, Any]:
    fp = deployment_fingerprint(deploy_dict)
    cms = configmap_record(cm_dict)
    spec = deploy_dict.get("spec", {})
    containers = spec.get("template", {}).get("spec", {}).get("containers", [])
    c0 = containers[0] if containers else {}
    t_spec = spec.get("template", {}).get("spec", {})
    return {
        "schema": "a1b0-config-provenance/v1",
        "configmaps": cms,
        "controller_policy_fingerprint": fp,
        "controller_policy_fingerprint_sha256": canonical_sha256(fp),
        "controller_image": c0.get("image"),
        "scheduler": t_spec.get("schedulerName"),
        "treatment_env": treatment_env(deploy_dict),
    }


def verify_configmap_record(record_cms: Dict[str, Any],
                            live_cms: Dict[str, Dict[str, str]],
                            local_sources: Optional[Dict[tuple, str]] = None) -> Dict[str, str]:
    checks: Dict[str, str] = {}
    content_match = True
    if set(record_cms) != set(live_cms):
        content_match = False
    for cm_name, keys in record_cms.items():
        if cm_name not in live_cms:
            content_match = False
            break
        if set(keys) != set(live_cms[cm_name]):
            content_match = False
            break
        for k, v in keys.items():
            live_val = live_cms[cm_name].get(k)
            if live_val is None:
                content_match = False
                break
            if sha256_text(live_val) != v.get("sha256") or v.get("content") != live_val:
                content_match = False
                break
        if not content_match:
            break
    checks["configmap_content_hash"] = "PASS" if content_match else "FAIL"

    if local_sources is not None:
        source_match = True
        for (cm_name, k), local_path in local_sources.items():
            p = Path(local_path)
            if not p.exists():
                source_match = False
                break
            rec_val = record_cms.get(cm_name, {}).get(k, {}).get("sha256")
            if rec_val != sha256_text(p.read_text()):
                source_match = False
                break
        checks["configmap_matches_local_source"] = "PASS" if source_match else "FAIL"
    return checks


def verify_provenance(record: Dict[str, Any],
                      live_deploy: Dict[str, Any],
                      live_cms: Dict[str, Dict[str, str]],
                      local_sources: Optional[Dict[tuple, str]] = None) -> Dict[str, Any]:
    failures = []
    checks: Dict[str, str] = {}

    fp_live = deployment_fingerprint(live_deploy)
    expected_fp_hash = record.get("controller_policy_fingerprint_sha256")
    actual_fp_hash = canonical_sha256(fp_live)
    if expected_fp_hash == actual_fp_hash:
        checks["controller_policy_fingerprint"] = "PASS"
    else:
        checks["controller_policy_fingerprint"] = "FAIL"
        failures.append("controller_policy_fingerprint")

    cm_checks = verify_configmap_record(record.get("configmaps", {}), live_cms, local_sources)
    checks.update(cm_checks)
    for k, v in cm_checks.items():
        if v != "PASS":
            failures.append(k)

    return {
        "verdict": "PASS" if not failures else "FAIL",
        "checks": checks,
        "failures": failures,
    }
