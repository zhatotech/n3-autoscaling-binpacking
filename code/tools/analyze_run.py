#!/usr/bin/env python3
"""Aggregate an A1B0 pilot/confirmatory run bundle into admission + effect evidence.

Usage:
  python -B tools/analyze_run.py runs/a1b0-pilot-s202
  python -B tools/analyze_run.py --campaign runs/a1b0-r1-s101 runs/a1b0-r1-s202

Reads only sealed run directories; never mutates them.
"""
import argparse
import csv
import json
import statistics
import sys
from pathlib import Path


def load_json(path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    return json.loads(p.read_text())


def summarize_run(run_dir):
    run_dir = Path(run_dir)
    summary = load_json(run_dir / "raw" / "summary.json", {})
    decisions_path = run_dir / "controller" / "decisions.jsonl"
    out = {
        "run_id": run_dir.name,
        "request_count": summary.get("request_count"),
        "failure_count": summary.get("failure_count"),
        "latency_ms": summary.get("latency_ms"),
        "publish_attempts": summary.get("telemetry_publish_attempts"),
        "publish_failures": summary.get("telemetry_publish_failures"),
    }
    if decisions_path.exists():
        rows = [json.loads(l) for l in decisions_path.read_text().splitlines() if l.strip()]
        evaluated = [r for r in rows if r.get("rps_per_pod") is not None]
        out["decision_ticks"] = len(rows)
        out["evaluated_snapshots"] = len(evaluated)
        out["reason_counts"] = {}
        for r in rows:
            out["reason_counts"][r.get("reason")] = out["reason_counts"].get(r.get("reason"), 0) + 1
        out["actions"] = sorted({r.get("action") for r in rows})
        out["actuated_any"] = any(r.get("actuated") for r in rows)
        out["desired_replicas"] = sorted({r.get("desired_replicas") for r in evaluated
                                          if r.get("desired_replicas") is not None})
        out["rps_per_pod"] = [r["rps_per_pod"] for r in evaluated]
        out["p90_ms"] = [r["p90_ms"] for r in evaluated]
    raw_csv = run_dir / "raw" / "raw-latency.csv"
    if raw_csv.exists():
        n = 0
        fails = 0
        with raw_csv.open() as fh:
            for row in csv.DictReader(fh):
                n += 1
                fails += 1 if str(row.get("success")).lower() != "true" else 0
        out["raw_rows"] = n
        out["raw_failures"] = fails
    sums = run_dir / "SHA256SUMS"
    out["checksum_entries"] = len(sums.read_text().splitlines()) if sums.exists() else None
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--campaign", action="store_true")
    ap.add_argument("--json-out")
    args = ap.parse_args()

    results = [summarize_run(r) for r in args.runs]
    if not args.campaign:
        print(json.dumps(results[0], indent=2, sort_keys=True))
        return

    ok = [r for r in results if r.get("raw_failures") is not None and r["checksum_entries"]]
    agg = {
        "runs": len(results),
        "valid_runs": len(ok),
        "total_requests": sum(r["request_count"] or 0 for r in results),
        "total_failures": sum(r["failure_count"] or 0 for r in results),
        "actuated_any": any(r.get("actuated_any") for r in results),
    }
    p50s = [r["latency_ms"]["p50"] for r in results if r.get("latency_ms")]
    p95s = [r["latency_ms"]["p95"] for r in results if r.get("latency_ms")]
    if p50s:
        agg["p50_mean"] = round(statistics.mean(p50s), 2)
        agg["p50_sd"] = round(statistics.stdev(p50s), 2) if len(p50s) > 1 else 0.0
    if p95s:
        agg["p95_mean"] = round(statistics.mean(p95s), 2)
        agg["p95_sd"] = round(statistics.stdev(p95s), 2) if len(p95s) > 1 else 0.0
    rps = [p for r in results for p in r.get("rps_per_pod", [])]
    if rps:
        agg["rps_per_pod_median"] = round(statistics.median(rps), 4)
        agg["rps_per_pod_max"] = max(rps)
    print(json.dumps(agg, indent=2, sort_keys=True))
    print("--- per run ---")
    for r in results:
        print(json.dumps({k: r.get(k) for k in
                          ("run_id", "request_count", "failure_count", "evaluated_snapshots",
                           "reason_counts", "actuated_any", "desired_replicas")}, sort_keys=True))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps({"aggregate": agg, "runs": results},
                                                  indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    sys.exit(main())
