#!/usr/bin/env python3
"""Reconcile controller telemetry windows against raw Locust request rows.

Gate A1-READY requirement: the RPS/pod metric the controller acts on must be
reproducible from the sealed raw request capture. This replays the collector's
window rules (10 s rolling window, publish on the next request event once the
window has elapsed, reset window) over raw-latency.csv and compares window
count, per-window RPS and per-window p90 to what the controller actually
observed and recorded in decisions.jsonl.

Reads sealed bundles only; never mutates them.
"""
import argparse
import csv
import json
import math
from decimal import Decimal, InvalidOperation
from pathlib import Path

WINDOW_SECONDS = 10.0
# Raw latency is declared to 0.001 ms.  Keep the approved p90 boundary as an
# exact decimal rather than a binary float: Decimal(str(value)) makes the
# comparison deterministic, accepts exactly 0.0005 ms, and rejects 0.00051.
RAW_LATENCY_PRECISION_MS = Decimal("0.001")
APPROVED_P90_TOLERANCE_MS = Decimal("0.0005")
MINIMUM_P90_SAMPLE_COUNT = 10

# Versioned, opt-in amendment for collector/controller boundary quantization.
# The default remains the original strict protocol so historic evidence is not
# reinterpreted by a newer verifier.
LEGACY_PROTOCOL = "legacy_strict"
RECON_AMENDMENT_20261008 = "RECON_AMENDMENT_20261008"
AMENDED_PROTOCOL = "dual_gate"
LEGACY_RPS_TOLERANCE = 1e-3
AMENDED_RPS_TOLERANCE = 0.1


def protocol_rps_tolerance_allowed(protocol, tolerance):
    """Only the ratified RPS boundary for the selected protocol is permitted."""
    approved = {
        LEGACY_PROTOCOL: LEGACY_RPS_TOLERANCE,
        RECON_AMENDMENT_20261008: AMENDED_RPS_TOLERANCE,
        AMENDED_PROTOCOL: AMENDED_RPS_TOLERANCE,
    }
    if protocol not in approved:
        return False
    try:
        return Decimal(str(tolerance)) == Decimal(str(approved[protocol]))
    except (InvalidOperation, ValueError):
        return False


def p90_tolerance_allowed(tolerance):
    """Only the ratified tolerance boundary (0.0005 ms) is permitted."""
    if tolerance is None:
        return True
    try:
        return Decimal(str(tolerance)) == APPROVED_P90_TOLERANCE_MS
    except (InvalidOperation, ValueError):
        return False


def decimal_abs_diff_at_most(actual, expected, tolerance):
    """Compare decimal renderings exactly; never widen the stated tolerance."""
    try:
        return abs(Decimal(str(actual)) - Decimal(str(expected))) <= Decimal(str(tolerance))
    except (InvalidOperation, ValueError):
        return False


def percentile(values, p):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p * len(ordered)) - 1)]


def replay_windows(raw_csv, run_id=None):
    """Replay complete collector windows and attach their canonical identity.

    Raw latency rows predate per-window metadata, so they do not carry a
    ``window_id``.  The identity is reconstructed from an explicit ``run_id``
    (preferred by verifiers), or from the unique run ID embedded in raw rows.
    Files without either remain usable by legacy metric-only callers.
    """
    rows = []
    raw_run_ids = set()
    with open(raw_csv, newline="") as fh:
        for row in csv.DictReader(fh):
            ts = row["timestamp_utc"]
            # ISO-8601 UTC -> epoch seconds
            import datetime as dt
            epoch = dt.datetime.fromisoformat(ts).timestamp()
            rows.append((epoch, float(row["latency_ms"])))
            if row.get("run_id"):
                raw_run_ids.add(row["run_id"])
    rows.sort()
    if run_id is None and len(raw_run_ids) == 1:
        run_id = next(iter(raw_run_ids))
    windows = []
    start = None
    lat = []
    for epoch, ms in rows:
        if start is None:
            start = epoch
        lat.append(ms)
        if (epoch - start) >= WINDOW_SECONDS and lat:
            window = {"rps": len(lat) / (epoch - start),
                      "p90_ms": percentile(lat, 0.90),
                      "n": len(lat)}
            if run_id:
                window["window_id"] = f"{run_id}-w{len(windows) + 1:05d}"
            windows.append(window)
            lat = []
            start = epoch
    return windows


def is_legacy_metadata(observed):
    """Return True only when explicit window metadata is absent/incomplete."""
    required = ("window_id", "window_requests", "window_duration_s")
    return any(not all(key in window for key in required) for window in observed)


def observed_windows(decisions_jsonl):
    out = []
    for line in Path(decisions_jsonl).read_text().splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec.get("rps_total") is None:
            continue
        item = {"rps": rec["rps_total"], "p90_ms": rec["p90_ms"],
                "rps_per_pod": rec["rps_per_pod"],
                "current_replicas": rec["current_replicas"],
                "action": rec["action"], "reason": rec["reason"],
                "actuated": rec.get("actuated", False)}
        for key in ("window_id", "window_requests", "window_duration_s"):
            if key in rec:
                item[key] = rec[key]
        out.append(item)
    return out


def metadata_identity_ok(observed, lenient=False, tolerance=1e-9):
    """Return whether each observed window carries coherent explicit metadata.

    Legacy records may be checked with ``lenient=True``; strict reconciliation
    requires a non-empty identity, positive request count and duration, and an
    RPS equal to the declared count divided by the declared duration.
    """
    required = ("window_id", "window_requests", "window_duration_s")
    for window in observed:
        if not all(key in window for key in required):
            if lenient:
                continue
            return False
        window_id = window["window_id"]
        requests = window["window_requests"]
        duration = window["window_duration_s"]
        if (not isinstance(window_id, str) or not window_id or
                isinstance(requests, bool) or not isinstance(requests, (int, float)) or
                not math.isfinite(requests) or requests <= 0 or requests != int(requests) or
                isinstance(duration, bool) or not isinstance(duration, (int, float)) or
                not math.isfinite(duration) or duration <= 0 or
                not math.isfinite(window.get("rps", float("nan"))) or
                abs(window["rps"] - requests / duration) > tolerance):
            return False
    return True


def request_counts_match(replayed, observed):
    """Return whether declared request counts equal raw replay counts by window."""
    return (len(replayed) == len(observed) and
            all(metadata_identity_ok([observed[i]]) and
                observed[i]["window_requests"] == replayed[i]["n"]
                for i in range(len(replayed))))


def reconcile_windows(replayed, observed, rps_tolerance=LEGACY_RPS_TOLERANCE,
                      p90_tolerance=None, legacy=False, protocol=LEGACY_PROTOCOL):
    """Reconcile windows by canonical identity, never by array position.

    ``legacy_strict`` is the default and retains the original 0.001 RPS gate.
    The approved ``RECON_AMENDMENT_20261008`` / ``dual_gate`` aliases permit
    only 0.1 RPS after the exact raw/controller request-count gate succeeds.
    Legacy records without explicit metadata are held, not passed. Malformed
    or inconsistent metadata in a new-contract record fails closed.
    """
    required = ("window_id", "window_requests", "window_duration_s")
    if not protocol_rps_tolerance_allowed(protocol, rps_tolerance):
        return {"verdict": "RECONCILIATION_FAIL"}
    if protocol != LEGACY_PROTOCOL and (
            p90_tolerance is None or not p90_tolerance_allowed(p90_tolerance)):
        return {"verdict": "RECONCILIATION_FAIL"}
    if not observed:
        return {"verdict": "RECONCILIATION_FAIL"}
    missing_metadata = any(not all(k in item for k in required)
                           for item in observed)
    if missing_metadata:
        return {"verdict": "INCOMPLETE_METADATA_HOLD"} if legacy else {
            "verdict": "RECONCILIATION_FAIL"
        }

    def keyed(items):
        ids = [item.get("window_id") for item in items]
        if any(not isinstance(item_id, str) or not item_id for item_id in ids):
            return None
        if len(ids) != len(set(ids)):
            return None
        return {item_id: item for item_id, item in zip(ids, items)}

    replay_by_id = keyed(replayed)
    observed_by_id = keyed(observed)
    if replay_by_id is None or observed_by_id is None:
        return {"verdict": "RECONCILIATION_FAIL"}
    if set(replay_by_id) != set(observed_by_id):
        return {"verdict": "RECONCILIATION_FAIL"}
    # Identity matching is keyed, but temporal window order is part of the
    # contract: reject a permuted sequence rather than silently re-pairing it.
    replay_ids = [item["window_id"] for item in replayed]
    observed_ids = [item["window_id"] for item in observed]
    if replay_ids != observed_ids:
        return {"verdict": "RECONCILIATION_FAIL"}

    amended = protocol in (RECON_AMENDMENT_20261008, AMENDED_PROTOCOL)
    # Amendment Gate 1: count conservation is exact over all complete windows.
    # A request may move across a collector/controller boundary, so amended mode
    # intentionally does not demand equality for each individual window.
    if amended and sum(item["n"] for item in replayed) != sum(
            item["window_requests"] for item in observed):
        return {"verdict": "RECONCILIATION_FAIL"}

    for window_id, actual in observed_by_id.items():
        expected = replay_by_id[window_id]
        if not metadata_identity_ok([actual], tolerance=1e-9):
            return {"verdict": "RECONCILIATION_FAIL"}
        if not amended and actual["window_requests"] != expected["n"]:
            return {"verdict": "RECONCILIATION_FAIL"}
        if abs(expected["rps"] - actual["rps"]) > rps_tolerance:
            return {"verdict": "RECONCILIATION_FAIL"}
        # p90 is an order statistic: with n < 10 the nearest-rank estimator
        # collapses onto max(X), so the window cannot support a p90 verdict.
        if int(expected["n"]) < MINIMUM_P90_SAMPLE_COUNT:
            return {"verdict": "INSUFFICIENT_SAMPLE_HOLD"}
        if p90_tolerance is None:
            return {"verdict": "INCOMPLETE_METADATA_HOLD"}
        if not decimal_abs_diff_at_most(expected["p90_ms"], actual["p90_ms"], p90_tolerance):
            return {"verdict": "RECONCILIATION_FAIL"}
    return {"verdict": "RECONCILIATION_PASS"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--rps-tolerance", type=float,
                    help="maximum absolute RPS deviation (protocol-approved)")
    ap.add_argument("--protocol", choices=(LEGACY_PROTOCOL, RECON_AMENDMENT_20261008,
                                             AMENDED_PROTOCOL),
                    default=LEGACY_PROTOCOL,
                    help="versioned reconciliation protocol (default: legacy_strict)")
    ap.add_argument("--p90-tolerance", type=float, default=None,
                    help="maximum absolute p90 deviation in milliseconds (requires protocol approval)")
    ap.add_argument("--tolerance", type=float, help=argparse.SUPPRESS)
    ap.add_argument("--json-out")
    args = ap.parse_args()
    if not p90_tolerance_allowed(args.p90_tolerance):
        ap.error("--p90-tolerance must equal the ratified 0.0005 ms")
    rps_tol = args.rps_tolerance
    if rps_tol is None:
        rps_tol = (AMENDED_RPS_TOLERANCE
                   if args.protocol in (RECON_AMENDMENT_20261008, AMENDED_PROTOCOL)
                   else LEGACY_RPS_TOLERANCE)
    if not protocol_rps_tolerance_allowed(args.protocol, rps_tol):
        ap.error(f"--rps-tolerance must equal ratified value for protocol {args.protocol}")
    run_dir = Path(args.run_dir)

    replayed = replay_windows(run_dir / "raw" / "raw-latency.csv")
    observed = observed_windows(run_dir / "controller" / "decisions.jsonl")

    legacy = not metadata_identity_ok(observed, lenient=False)
    outcome = reconcile_windows(replayed, observed,
                                rps_tolerance=rps_tol,
                                p90_tolerance=args.p90_tolerance,
                                legacy=True,
                                protocol=args.protocol)
    verdict = outcome["verdict"]

    n = min(len(replayed), len(observed))
    report = {
        "run_id": run_dir.name,
        "protocol": args.protocol,
        "verdict": verdict,
        "replayed_windows": len(replayed),
        "observed_windows": len(observed),
        "window_count_match": len(replayed) == len(observed),
        "metadata_identity_ok": not legacy,
        "legacy_bundle": legacy,
        "rps_match": verdict == "RECONCILIATION_PASS",
        "p90_match": verdict == "RECONCILIATION_PASS",
        "max_rps_abs_diff": max((abs(replayed[i]["rps"] - observed[i]["rps"])
                                 for i in range(n)), default=None),
        "max_p90_abs_diff": max((abs(replayed[i]["p90_ms"] - observed[i]["p90_ms"])
                                 for i in range(n)), default=None),
        "actuated_events": [w for w in observed if w["actuated"]],
        "desired_replica_trajectory": [w["current_replicas"] for w in observed],
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    raise SystemExit(0 if verdict.endswith("PASS") else 1)


if __name__ == "__main__":
    main()
