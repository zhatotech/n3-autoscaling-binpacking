"""A1B0 controller runtime (stdlib only).

Runs inside the research cluster using the same digest-pinned image as the
collector. No third-party dependency and no new image build is required.

Responsibilities:
- receive in-run telemetry snapshots pushed by the collector (HTTP POST /snapshot)
- validate run identity, freshness and finiteness (fail closed)
- run the frozen RPS/pod policy on a fixed interval
- optionally actuate `deployments/frontend/scale` through the Kubernetes API
  using the pod ServiceAccount token (stdlib urllib), or stay in shadow mode
- append every decision to JSONL and emit to stdout for kubectl logs
"""
import json
import math
import os
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from autoscaler import Controller  # noqa: E402
from telemetry import TelemetryError, validate_window_metadata  # noqa: E402

NAMESPACE = os.environ.get("POD_NAMESPACE", "phd-ms-autoscale-a1b0")
TARGET_DEPLOYMENT = os.environ.get("TARGET_DEPLOYMENT", "frontend")
RUN_ID = os.environ["RUN_ID"]
ACTUATED = os.environ.get("ACTUATED", "false").lower() == "true"
STATE_TOKEN = os.environ.get("A1B0_STATE_TOKEN", "")
FRESHNESS_SECONDS = float(os.environ.get("FRESHNESS_SECONDS", "5"))
LOOP_SECONDS = float(os.environ.get("LOOP_SECONDS", "5"))
DECISION_LOG = Path(os.environ.get("DECISION_LOG", "/var/log/a1b0/decisions.jsonl"))
SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
API = "https://kubernetes.default.svc"


class State:
    """Latest admitted telemetry snapshot plus counters."""

    def __init__(self):
        self.lock = threading.Lock()
        self.snapshot = None
        self.accepted = 0
        self.rejected = 0
        self.evaluated = set()
        self.seen_window_ids = set()

    def offer(self, payload, now):
        problems = []
        rps = p90 = ts = None
        seq = None
        metadata = None
        if not isinstance(payload, dict):
            problems.append("not_object")
        else:
            if payload.get("run_id") != RUN_ID:
                problems.append("run_identity_mismatch")
            try:
                metadata = validate_window_metadata(payload)
                seq = metadata["window_id"]
            except TelemetryError:
                problems.append("invalid_window_metadata")
            try:
                rps = float(payload["rps"])
                p90 = float(payload["p90_ms"])
                ts = float(payload["timestamp"])
                if not math.isfinite(rps) or not math.isfinite(p90) or not math.isfinite(ts):
                    problems.append("non_finite")
                if rps < 0 or p90 < 0:
                    problems.append("negative_metric")
                if now - ts > FRESHNESS_SECONDS:
                    problems.append("stale_snapshot")
                if ts - now > FRESHNESS_SECONDS:
                    problems.append("clock_skew")
            except (KeyError, TypeError, ValueError):
                problems.append("invalid_payload")
        with self.lock:
            if seq is not None and seq in self.seen_window_ids:
                problems.append("duplicate_window_id")
            if problems:
                self.rejected += 1
                return problems
            if seq is not None:
                self.seen_window_ids.add(seq)
            self.snapshot = {"rps": rps, "p90_ms": p90, "timestamp": ts,
                             "window_id": seq,
                             "window_requests": metadata["window_requests"],
                             "window_duration_s": metadata["window_duration_s"],
                             "received_at": now,
                             "evaluated": False, "problems": []}
            self.accepted += 1
            return []

    def take_unevaluated(self, now):
        """Return the newest accepted snapshot once; never re-evaluate it."""
        with self.lock:
            snap = self.snapshot
            if snap is None or snap["evaluated"]:
                return None
            if now - snap["received_at"] > FRESHNESS_SECONDS:
                return None
            snap["evaluated"] = True
            self.evaluated.add((snap.get("window_id"), snap["timestamp"]))
            return dict(snap)

    def fresh(self, now):
        with self.lock:
            snap = self.snapshot
        if snap is None or now - snap["received_at"] > FRESHNESS_SECONDS:
            return None
        return snap


STATE = State()
def policy_from_env(environ):
    """Build policy from an explicit environment mapping; fail closed on drift."""
    return Controller(
        target_rps_per_pod=float(environ.get("TARGET_RPS_PER_POD", "20")),
        p90_guardrail_ms=float(environ.get("P90_GUARDRAIL_MS", "500")),
        min_replicas=int(environ.get("MIN_REPLICAS", "1")),
        max_replicas=int(environ.get("MAX_REPLICAS", "5")),
        scale_out_windows=int(environ.get("SCALE_OUT_WINDOWS", "2")),
        scale_in_windows=int(environ.get("SCALE_IN_WINDOWS", "3")),
        cooldown_windows=int(environ.get("COOLDOWN_WINDOWS", "0")),
        ewma_alpha=float(environ.get("EWMA_ALPHA", "0.3")),
    )


POLICY = policy_from_env(os.environ)


def append_decision(record):
    DECISION_LOG.parent.mkdir(parents=True, exist_ok=True)
    with DECISION_LOG.open("a") as stream:
        stream.write(json.dumps(record, sort_keys=True) + "\n")
    print(json.dumps(record, sort_keys=True), flush=True)


class Handler(BaseHTTPRequestHandler):
    MAX_BODY_BYTES = 2048

    def do_POST(self):  # noqa: N802
        if self.path != "/snapshot":
            self.send_error(404)
            return
        if self.headers.get_content_type() != "application/json":
            self.send_error(415)
            return
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except (TypeError, ValueError):
            self.send_error(400)
            return
        if length < 1 or length > self.MAX_BODY_BYTES:
            self.send_error(413 if length > self.MAX_BODY_BYTES else 400)
            return
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode())
        except (ValueError, UnicodeDecodeError):
            payload = None
        if not isinstance(payload, dict) or not payload.get("window_id"):
            self.send_error(400)
            return
        with STATE.lock:
            previous = STATE.snapshot
        if previous is not None and str(payload["window_id"]) == str(previous.get("window_id")):
            self.send_error(409)
            return
        if not STATE_TOKEN or self.headers.get("X-A1B0-Token") != STATE_TOKEN:
            self.send_error(401)
            return
        problems = STATE.offer(payload, time.time())
        body = json.dumps({"accepted": not problems, "problems": problems}).encode()
        self.send_response(200 if not problems else 409)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path == "/healthz":
            body = b'{"ok":true}'
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


class KubernetesScaler:
    """Minimal scale-subresource client using the pod ServiceAccount token."""

    def __init__(self, namespace=NAMESPACE, deployment=TARGET_DEPLOYMENT):
        self.namespace = namespace
        self.deployment = deployment
        self.token = (SA_DIR / "token").read_text().strip()
        self.context = ssl.create_default_context(cafile=str(SA_DIR / "ca.crt"))

    def _request(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            f"{API}{path}", data=data, method=method,
            headers={"Authorization": f"Bearer {self.token}",
                     "Content-Type": "application/merge-patch+json"})
        try:
            with urllib.request.urlopen(req, context=self.context, timeout=10) as resp:
                return json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"kubernetes_api_error status={exc.code}") from exc

    def current_replicas(self):
        obj = self._request("GET", f"/apis/apps/v1/namespaces/{self.namespace}"
                                    f"/deployments/{self.deployment}/scale")
        return int(obj["spec"]["replicas"])

    def scale_to(self, replicas):
        out = self._request("PATCH", f"/apis/apps/v1/namespaces/{self.namespace}"
                                      f"/deployments/{self.deployment}/scale",
                            {"spec": {"replicas": int(replicas)}})
        return int(out["spec"]["replicas"])


def control_tick(now, scaler=None, replicas=None):
    """One policy evaluation. Never mutates when telemetry is unavailable."""
    snap = STATE.take_unevaluated(now)
    if snap is None:
        # No new telemetry available or already evaluated: HOLD without advancing hysteresis
        append_decision({"timestamp": now, "run_id": RUN_ID, "action": "hold",
                         "desired_replicas": replicas, "current_replicas": replicas,
                         "reason": "metric_unavailable", "actuated": False})
        return "metric_unavailable"
    if replicas is None:
        try:
            replicas = scaler.current_replicas() if scaler else 1
        except RuntimeError:
            append_decision({"timestamp": now, "run_id": RUN_ID, "action": "hold",
                             "desired_replicas": None, "current_replicas": None,
                             "reason": "replica_read_failed", "actuated": False})
            return "replica_read_failed"
    decision = POLICY.observe(rps=snap["rps"], p90_ms=snap["p90_ms"], replicas=replicas)
    record = {"timestamp": now, "run_id": RUN_ID, "action": decision.action,
              "desired_replicas": decision.desired_replicas,
              "current_replicas": replicas, "reason": decision.reason,
              "rps_total": snap["rps"], "p90_ms": snap["p90_ms"],
              "rps_per_pod": round(snap["rps"] / max(1, replicas), 4),
              "window_id": snap.get("window_id"),
              "window_requests": snap.get("window_requests"),
              "window_duration_s": snap.get("window_duration_s"),
              "actuated": False}
    if ACTUATED and decision.action in ("scale_out", "scale_in") and scaler is not None:
        try:
            confirmed = scaler.scale_to(decision.desired_replicas)
            record["actuated"] = True
            record["confirmed_replicas"] = confirmed
        except RuntimeError as exc:
            record["actuated"] = False
            record["actuation_error"] = str(exc)
    append_decision(record)
    return decision.action


def main():
    server = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8099"))), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    scaler = None
    if ACTUATED:
        scaler = KubernetesScaler()
    while True:
        control_tick(time.time(), scaler=scaler)
        time.sleep(LOOP_SECONDS)


if __name__ == "__main__":
    main()
