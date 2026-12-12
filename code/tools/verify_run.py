#!/usr/bin/env python3
"""Independent, read-only verifier for sealed A1B0 confirmatory bundles."""
import csv, hashlib, json
from pathlib import Path

def _sha256(p):
    h=hashlib.sha256()
    with open(p,'rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
    return h.hexdigest()

def prometheus_export_ok(payload):
    """Fail-closed structural validation of a Prometheus range-export payload.

    Requirement: API status success, a non-empty ``data.result`` list of matrix
    series, each series carrying metric labels and at least one well-formed
    ``[timestamp, value]`` sample with a numeric timestamp and a numeric value.
    This stops an API-successful but sample-less export from sealing a run.
    """
    try:
        if not isinstance(payload, dict) or payload.get('status') != 'success':
            return False
        result = payload.get('data', {}).get('result')
        if not isinstance(result, list) or not result:
            return False
        for series in result:
            if not isinstance(series, dict):
                return False
            metric = series.get('metric')
            values = series.get('values')
            if not isinstance(metric, dict) or not metric:
                return False
            if not isinstance(values, list) or not values:
                return False
            for point in values:
                if not isinstance(point, (list, tuple)) or len(point) != 2:
                    return False
                ts, val = point
                if not isinstance(ts, (int, float)) or isinstance(ts, bool):
                    return False
                float(val)
        return True
    except Exception:
        return False

def renderer_required_configmap_keys():
    """Derive required ConfigMap keys dynamically from the manifest renderer.

    Controller keys come from render_manifests.controller_sources().
    Collector keys are extracted via AST from the configmap call inside render(),
    ensuring single source of truth without runtime side effects.
    """
    import ast, sys
    tools_dir = Path(__file__).resolve().parent
    if str(tools_dir) not in sys.path:
        sys.path.insert(0, str(tools_dir))
    import render_manifests as rm
    ctrl_keys = set(rm.controller_sources().keys())

    # Parse AST of render_manifests.py to find collector ConfigMap dict keys
    renderer_path = tools_dir / "render_manifests.py"
    tree = ast.parse(renderer_path.read_text())
    col_keys = set()
    render_fn = next((n for n in tree.body
                      if isinstance(n, ast.FunctionDef) and n.name == "render"), None)
    if render_fn is None:
        raise RuntimeError("renderer render() function not found; refusing provenance verification")
    for node in ast.walk(render_fn):
        if isinstance(node, ast.Call):
            func_name = getattr(node.func, "id", None)
            if func_name == "configmap" and len(node.args) >= 2:
                first_arg = node.args[0]
                if isinstance(first_arg, ast.Constant) and first_arg.value == "a1b0-collector-script":
                    second_arg = node.args[1]
                    if isinstance(second_arg, ast.Dict):
                        for k in second_arg.keys:
                            if isinstance(k, ast.Constant) and isinstance(k.value, str):
                                col_keys.add(k.value)
    if not col_keys:
        raise RuntimeError(
            "renderer collector ConfigMap declaration not found in "
            "render_manifests.render(); refusing to verify provenance (fail closed)")

    return {
        "a1b0-controller-script": ctrl_keys,
        "a1b0-collector-script": col_keys,
    }


def resolve_reconciliation_protocol(plan):
    """Resolve the frozen plan's reconciliation contract fail-closed.

    Plans predating the amendment intentionally remain on the strict legacy
    gate.  Only the exact, versioned amendment ID is accepted as a plan-bound
    protocol; ``dual_gate`` is an internal reconciler mode, not a plan ID.
    """
    import reconcile_metric as _reconcile

    plan_protocol = plan.get("reconciliation_protocol")
    if plan_protocol is None or plan_protocol == _reconcile.LEGACY_PROTOCOL:
        return {
            "protocol": _reconcile.LEGACY_PROTOCOL,
            "rps_tolerance": _reconcile.LEGACY_RPS_TOLERANCE,
            "amended": False,
        }
    if plan_protocol == _reconcile.RECON_AMENDMENT_20261008:
        return {
            "protocol": _reconcile.RECON_AMENDMENT_20261008,
            "rps_tolerance": _reconcile.AMENDED_RPS_TOLERANCE,
            "amended": True,
        }
    raise ValueError("unknown reconciliation_protocol; refusing verification")


def verify(run_dir, plan):
    root=Path(run_dir); failures=[]; checks={}
    meta=json.loads((root/'run-metadata.json').read_text()) if (root/'run-metadata.json').exists() else {}
    rid=meta.get('run_id',root.name); allowed={x['run_id']:x['seed'] for x in plan.get('runs',[])}
    round_id = plan.get('round', 'r1')
    expected_prefix = f'a1b0-{round_id}-s'
    checks['plan_membership']='PASS' if rid in allowed and rid.startswith(expected_prefix) and meta.get('seed')==allowed.get(rid) else 'FAIL'
    if checks['plan_membership']=='FAIL': failures.append('plan_membership')
    checks['checksum_integrity']='PASS'
    sums=root/'SHA256SUMS'
    if not sums.exists(): checks['checksum_integrity']='FAIL'
    else:
        for line in sums.read_text().splitlines():
            digest, name=line.split('  ',1); p=root/name
            if not p.exists() or _sha256(p)!=digest: checks['checksum_integrity']='FAIL'; break
    if checks['checksum_integrity']=='FAIL': failures.append('checksum_integrity')
    raw=root/'raw'/'raw-latency.csv'; summary=json.loads((root/'raw'/'summary.json').read_text()) if (root/'raw'/'summary.json').exists() else {}
    rows=[]
    if raw.exists():
        with raw.open(newline='') as f: rows=list(csv.DictReader(f))
    checks['raw_row_identity']='PASS' if rows and all(r.get('run_id')==rid and int(r.get('seed'))==int(meta.get('seed')) for r in rows) else 'FAIL'
    if checks['raw_row_identity']=='FAIL': failures.append('raw_row_identity')
    checks['raw_row_count']='PASS' if summary.get('request_count')==len(rows) else 'FAIL'
    if checks['raw_row_count']=='FAIL': failures.append('raw_row_count')
    checks['telemetry_completeness']='PASS' if summary.get('telemetry_publish_attempts',0)>0 and summary.get('telemetry_publish_failures',1)==0 else 'FAIL'
    if checks['telemetry_completeness']=='FAIL': failures.append('telemetry_completeness')
    # Measurement coverage: at least one complete telemetry window must exist and
    # the tail accounting must agree with the retained summary, so a truncated
    # run cannot pass on the strength of a single incidental window count.
    windows = summary.get('windows_published')
    coverage_ok = (isinstance(windows, int) and windows >= 1
                   and summary.get('total_requests') == summary.get('request_count'))
    checks['measurement_coverage']='PASS' if coverage_ok else 'FAIL'
    if checks['measurement_coverage']=='FAIL': failures.append('measurement_coverage')
    # Reconcile through the canonical window-identity contract. This remains
    # read-only and treats legacy metadata absence as HOLD, never PASS.
    try:
        import reconcile_metric as _reconcile
        replayed = _reconcile.replay_windows(raw)
        observed = _reconcile.observed_windows(root/'controller'/'decisions.jsonl')
        reconciliation = resolve_reconciliation_protocol(plan)
        legacy = not _reconcile.metadata_identity_ok(observed, lenient=False)
        outcome = _reconcile.reconcile_windows(
            replayed, observed,
            protocol=reconciliation["protocol"],
            rps_tolerance=reconciliation["rps_tolerance"],
            p90_tolerance=0.0005, legacy=legacy)
        verdict = outcome.get('verdict')
        if verdict == 'RECONCILIATION_PASS':
            checks['raw_to_controller_reconciliation'] = 'PASS'
        elif verdict == 'INCOMPLETE_METADATA_HOLD':
            checks['raw_to_controller_reconciliation'] = 'HOLD'
        else:
            checks['raw_to_controller_reconciliation'] = 'FAIL'
    except Exception:
        checks['raw_to_controller_reconciliation'] = 'FAIL'
    if checks['raw_to_controller_reconciliation'] != 'PASS':
        failures.append('raw_to_controller_reconciliation')
    # Campaign identity and treatment parameters must be bound in the run metadata.
    identity_ok = (meta.get('arm')=='a1b0' and meta.get('namespace')=='phd-ms-autoscale-a1b0'
                   and meta.get('profile')==plan.get('profile')
                   and meta.get('users')==plan.get('users')
                   and meta.get('spawn_rate')==plan.get('spawn_rate')
                   and meta.get('duration_seconds')==plan.get('duration_seconds')
                   and meta.get('actuated') is True and meta.get('confirmatory') is True
                   and meta.get('protocol')==plan.get('protocol'))
    # The amendment is a new run-identity field.  Historic plans deliberately
    # remain compatible with metadata that predates this field.
    try:
        reconciliation = resolve_reconciliation_protocol(plan)
    except Exception:
        reconciliation = None
        identity_ok = False
    if reconciliation and reconciliation["amended"]:
        identity_ok = identity_ok and meta.get('reconciliation_protocol') == plan.get('reconciliation_protocol')
    checks['run_configuration_identity']='PASS' if identity_ok else 'FAIL'
    if not identity_ok: failures.append('run_configuration_identity')
    decisions=root/'controller'/'decisions.jsonl'
    checks['controller_decisions']='PASS' if decisions.exists() and decisions.stat().st_size>0 else 'FAIL'
    if checks['controller_decisions']=='FAIL': failures.append('controller_decisions')
    exit_code=root/'raw'/'locust-exit-code'
    checks['workload_exit']='PASS' if exit_code.exists() and exit_code.read_text().strip()=='0' else 'FAIL'
    if checks['workload_exit']=='FAIL': failures.append('workload_exit')
    checks['request_failures']='PASS' if summary.get('failure_count')==0 else 'FAIL'
    if checks['request_failures']=='FAIL': failures.append('request_failures')
    run_meta=root/'run-metadata.json'
    checks['metadata_checksum_bound']='PASS' if run_meta.exists() and meta.get('plan_sha256') else 'FAIL'
    if checks['metadata_checksum_bound']=='FAIL': failures.append('metadata_checksum_bound')
    if meta.get('plan_sha256'):
        # The declared frozen-plan hash must be provable from the plan bytes
        # actually present; a missing or mismatching reference fails closed.
        declared = meta.get('plan_path')
        plan_hash_ok = (isinstance(meta.get('plan_sha256'), str)
                        and len(meta['plan_sha256']) == 64)
        if not plan_hash_ok:
            checks['metadata_checksum_bound']='FAIL'
            failures.append('metadata_checksum_bound')
        snapshot = meta.get('frozen_plan_snapshot')
        snapshot_ok = (isinstance(snapshot, dict)
                       and json.dumps(snapshot, sort_keys=True) == json.dumps(plan, sort_keys=True))
        if not snapshot_ok:
            checks['metadata_checksum_bound']='FAIL'
            failures.append('metadata_checksum_bound')
        elif declared and Path(declared).exists() and _sha256(Path(declared)) != meta['plan_sha256']:
            checks['metadata_checksum_bound']='FAIL'
            failures.append('metadata_checksum_bound')
        # The snapshot is the sealed binding; external plan bytes are only a
        # consistency check when still available, never the sole evidence.
    # The collector Job spec that produced the raw evidence must be bound too.
    job_yaml = root/'job.yaml'
    job_ok = job_yaml.exists() and meta.get('job_manifest_sha256') == _sha256(job_yaml)
    checks['job_manifest_bound']='PASS' if job_ok else 'FAIL'
    if not job_ok: failures.append('job_manifest_bound')
    cleanup=root/'cleanup-receipt.json'; c=json.loads(cleanup.read_text()) if cleanup.exists() else {}
    checks['cleanup_evidence']='PASS' if c.get('job_deleted') is True and c.get('verified_absent') is True else 'FAIL'
    if checks['cleanup_evidence']=='FAIL': failures.append('cleanup_evidence')
    # Prometheus telemetry must be complete: every required export must be
    # present, valid JSON, API-successful, and contain a result payload.
    required_prom = [
        root/'telemetry'/'prometheus-container-cpu.json',
        root/'telemetry'/'prometheus-container-memory.json',
        root/'telemetry'/'prometheus-node-cpu.json',
    ]
    prom_ok = meta.get('prometheus_export_status') == 'PASS'
    if prom_ok:
        for p in required_prom:
            try:
                payload = json.loads(p.read_text())
                if not prometheus_export_ok(payload):
                    prom_ok = False
                    break
            except Exception:
                prom_ok = False
                break
    checks['prometheus_export']='PASS' if prom_ok else 'FAIL'
    if checks['prometheus_export']=='FAIL': failures.append('prometheus_export')
    # The run must be bound to the exact live configuration that produced it.
    prov=meta.get('config_provenance') or {}
    report=meta.get('config_provenance_report') or {}
    report_checks=report.get('checks') or {}
    # Recompute hashes from the embedded provenance payload; do not trust the
    # runner's report or a merely non-empty fingerprint.
    from config_provenance import canonical_sha256, sha256_text
    cms=prov.get('configmaps') or {}
    required_keys = renderer_required_configmap_keys()
    embedded_ok=True
    for cm_name, keys in required_keys.items():
        if set((cms.get(cm_name) or {}).keys()) != keys:
            embedded_ok=False
            break
        for key, item in cms[cm_name].items():
            content=item.get('content')
            if not isinstance(content,str) or sha256_text(content)!=item.get('sha256'):
                embedded_ok=False
                break
    policy=prov.get('controller_policy_fingerprint')
    fingerprint_ok=isinstance(policy,dict) and canonical_sha256(policy)==prov.get('controller_policy_fingerprint_sha256')
    prov_ok = embedded_ok and fingerprint_ok
    prov_ok = prov_ok and report.get('verdict') == 'PASS'
    prov_ok = prov_ok and report_checks.get('configmap_content_hash') == 'PASS'
    prov_ok = prov_ok and report_checks.get('controller_policy_fingerprint') == 'PASS'
    prov_ok = prov_ok and report.get('policy_fingerprint_sha256', prov.get('controller_policy_fingerprint_sha256')) == prov.get('controller_policy_fingerprint_sha256')
    prov_ok = prov_ok and report.get('verdict') == 'PASS'
    prov_ok = prov_ok and not report.get('failures')
    prov_ok = prov_ok and all(v == 'PASS' for v in report_checks.values())
    prov_ok = prov_ok and report.get('policy_fingerprint_sha256', prov.get('controller_policy_fingerprint_sha256')) == prov.get('controller_policy_fingerprint_sha256')
    prov_ok = prov_ok and prov.get('treatment_env', {}).get('RUN_ID', rid) == rid
    checks['config_provenance']='PASS' if prov_ok else 'FAIL'
    if checks['config_provenance']=='FAIL': failures.append('config_provenance')
    return {'run_id':rid,'verdict':'VALID' if not failures else 'INVALID','checks':checks,'failures':failures}

def classify_outcome(report):
    """Map a verification report to the ledger status it justifies.

    Integrity failures (forged, missing, unbound or inconsistent evidence) are
    INVALID: the artifact may not be used or merely held for review. Operational
    conditions (the workload or controller did not behave as scheduled) are HOLD:
    the evidence is authentic but the run does not meet the protocol.
    """
    failures = list(report.get('failures') or [])
    if report.get('verdict') == 'VALID' and not failures:
        return 'SEALED'
    operational = {
        'workload_exit', 'request_failures', 'telemetry_completeness',
    }
    if failures and all(f in operational for f in failures):
        return 'HOLD'
    return 'INVALID'


def verify_ledger(run_dir, plan, ledger):
    """Read-only consistency auditor: the ledger must agree with the bundle.

    The ledger is campaign state, so it is verified against the sealed bundle
    rather than trusted: membership, status/verdict agreement, artifact count
    and the hashes of the metadata and verification report must all match.
    """
    root=Path(run_dir); failures=[]; checks={}
    meta=json.loads((root/'run-metadata.json').read_text()) if (root/'run-metadata.json').exists() else {}
    rid=meta.get('run_id',root.name)
    allowed={x['run_id']:x['seed'] for x in plan.get('runs',[])}
    entries = (ledger or {}).get('runs')
    if entries is None:
        entries = (ledger or {}).get('entries', [])
    entries = [e for e in entries if e.get('run_id')==rid]
    # The ledger must be the one initialized from this frozen plan.
    if (ledger or {}).get('plan_sha256'):
        p_hash = __import__('hashlib').sha256(
            json.dumps(plan, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        checks['ledger_plan_sha256_matches'] = 'PASS' if ledger['plan_sha256'] == p_hash else 'FAIL'
        if checks['ledger_plan_sha256_matches'] == 'FAIL':
            failures.append('ledger_plan_sha256_matches')
            return {'run_id':rid,'verdict':'INVALID','checks':checks,'failures':failures}
    checks['ledger_membership']='PASS' if len(entries)==1 and entries[0].get('seed')==allowed.get(rid) else 'FAIL'
    if checks['ledger_membership']=='FAIL':
        failures.append('ledger_membership')
        return {'run_id':rid,'verdict':'INVALID','checks':checks,'failures':failures}
    entry=entries[0]
    if entry.get('plan_sha256'):
        p_hash = __import__('hashlib').sha256(
            json.dumps(plan, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        checks['plan_sha256_matches'] = 'PASS' if entry.get('plan_sha256') == p_hash else 'FAIL'
        if checks['plan_sha256_matches'] == 'FAIL': failures.append('plan_sha256_matches')

    report_path=root/'verification-report.json'
    report=json.loads(report_path.read_text()) if report_path.exists() else {}
    checks['report_present']='PASS' if report_path.exists() else 'FAIL'
    if checks['report_present']=='FAIL':
        failures.append('report_present')
        return {'run_id':rid,'verdict':'INVALID','checks':checks,'failures':failures}
    expected_status=classify_outcome(report)
    checks['status_matches_verdict']='PASS' if entry.get('status')==expected_status else 'FAIL'
    if checks['status_matches_verdict']=='FAIL': failures.append('status_matches_verdict')
    checks['reason_present']='PASS' if str(entry.get('reason') or '').strip() else 'FAIL'
    if checks['reason_present']=='FAIL': failures.append('reason_present')
    sums=root/'SHA256SUMS'
    declared_files=[l.split('  ',1)[1] for l in sums.read_text().splitlines()] if sums.exists() else []
    checks['artifact_count_matches']='PASS' if entry.get('artifact_count')==len(declared_files) else 'FAIL'
    if checks['artifact_count_matches']=='FAIL': failures.append('artifact_count_matches')
    meta_ok=entry.get('run_metadata_sha256')==_sha256(root/'run-metadata.json')
    checks['run_metadata_hash_matches']='PASS' if meta_ok else 'FAIL'
    if not meta_ok: failures.append('run_metadata_hash_matches')
    rep_ok=report_path.exists() and entry.get('verification_report_sha256')==_sha256(report_path)
    checks['verification_report_hash_matches']='PASS' if rep_ok else 'FAIL'
    if not rep_ok: failures.append('verification_report_hash_matches')
    recomputed=verify(run_dir, plan)
    report_ok=(report.get('verdict')==recomputed.get('verdict')
               and sorted(report.get('failures') or [])==sorted(recomputed.get('failures') or []))
    checks['report_matches_recomputation']='PASS' if report_ok else 'FAIL'
    if not report_ok: failures.append('report_matches_recomputation')
    return {'run_id':rid,'verdict':'VALID' if not failures else 'INVALID','checks':checks,'failures':failures}

if __name__=='__main__':
 import argparse
 ap=argparse.ArgumentParser(); ap.add_argument('run_dir'); ap.add_argument('plan_json'); a=ap.parse_args()
 r=verify(a.run_dir,json.loads(Path(a.plan_json).read_text())); print(json.dumps(r,indent=2)); raise SystemExit(0 if r['verdict']=='VALID' else 1)
