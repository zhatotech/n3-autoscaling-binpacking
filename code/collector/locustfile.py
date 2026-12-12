"""Versioned Online Boutique workload with per-request raw latency capture.

Amendment A0B0-01 (2026-10-06): accepts the documented steady-family profile names
(steady, steady-low, steady-medium, steady-high). Load semantics unchanged.
"""
import csv
import datetime as dt
import json
import math
import os
import random
import threading
import time
import urllib.request
import urllib.error
from pathlib import Path

from locust import FastHttpUser, LoadTestShape, TaskSet, between, events
from telemetry_writer import write_snapshot

TELEMETRY_PATH = Path(os.environ.get("TELEMETRY_PATH", "/results/live-telemetry.json"))
TELEMETRY_WINDOW_SECONDS = int(os.environ.get("TELEMETRY_WINDOW_SECONDS", "10"))
window_latencies = []
window_started = None

RUN_ID = os.environ["RUN_ID"]
SEED = int(os.environ["SEED"])
PROFILE = os.environ.get("PROFILE", "steady")
COLLECTOR_CONFIGMAP = os.environ.get("COLLECTOR_CONFIGMAP", "unknown")
RUN_DURATION_SECONDS = int(os.environ.get("DURATION", "180s").removesuffix("s"))
RESULTS_DIR = Path("/results")
RAW_PATH = RESULTS_DIR / "raw-latency.csv"
SUMMARY_PATH = RESULTS_DIR / "summary.json"
random.seed(SEED)
lock = threading.Lock()
latencies_ms = []
request_count = 0
failure_count = 0
window_index = 0
publish_attempts = 0
publish_failures = 0
started_at_utc = None
raw_file = None
raw_writer = None
products = ["0PUK6V6EV0", "1YMWWN1N4O", "2ZYFJ3GM2N", "66VCHSJNUP", "6E92ZMYYFZ", "9SIQT8TOJO", "L9ECAV7KIM", "LS4PSXUNUM", "OLJCESPC7Z"]
currencies = ["EUR", "USD", "JPY", "CAD", "GBP", "TRY"]


def percentile(values, p):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p * len(ordered)) - 1)]


@events.test_start.add_listener
def start_raw_capture(environment, **kwargs):
    global raw_file, raw_writer, started_at_utc
    started_at_utc = dt.datetime.now(dt.timezone.utc).isoformat()
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    raw_file = RAW_PATH.open("w", newline="", buffering=1)
    raw_writer = csv.DictWriter(raw_file, fieldnames=[
        "timestamp_utc", "run_id", "seed", "method", "name", "url",
        "latency_ms", "response_length", "status_code", "success", "error"
    ])
    raw_writer.writeheader()


CONTROLLER_ENDPOINT = os.environ.get("CONTROLLER_ENDPOINT", "http://a1b0-controller:8099/snapshot")
CONTROLLER_TOKEN = os.environ.get("A1B0_STATE_TOKEN", "")

def _publish_window(now):
    global window_latencies, window_started, window_index, publish_attempts, publish_failures
    if window_started is None:
        window_started = now
    elapsed = now - window_started
    if elapsed < TELEMETRY_WINDOW_SECONDS or not window_latencies:
        return
    ordered = sorted(window_latencies)
    p90 = ordered[max(0, math.ceil(0.90 * len(ordered)) - 1)]
    rps = len(window_latencies) / elapsed
    window_index += 1
    window_id = f"{RUN_ID}-w{window_index:05d}"
    window_requests = len(window_latencies)
    window_duration_s = elapsed
    write_snapshot(TELEMETRY_PATH, run_id=RUN_ID, rps=rps, p90_ms=p90)
    snapshot = json.loads(TELEMETRY_PATH.read_text())
    snapshot.update({"window_id": window_id, "window_requests": window_requests,
                     "window_duration_s": window_duration_s})
    tmp_path = TELEMETRY_PATH.with_name(TELEMETRY_PATH.name + ".metadata-tmp")
    try:
        tmp_path.write_text(json.dumps(snapshot, sort_keys=True))
        os.replace(tmp_path, TELEMETRY_PATH)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()
    payload = json.dumps({"run_id": RUN_ID, "rps": rps, "p90_ms": p90,
                          "timestamp": time.time(), "window_id": window_id,
                          "window_requests": window_requests,
                          "window_duration_s": window_duration_s}).encode()
    req = urllib.request.Request(
        CONTROLLER_ENDPOINT, data=payload, method="POST",
        headers={"Content-Type": "application/json",
                 "X-A1B0-Token": CONTROLLER_TOKEN})
    publish_attempts += 1
    try:
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            if resp.status != 200:
                publish_failures += 1
    except Exception:
        publish_failures += 1  # raw capture remains intact; controller fail-closes
    window_latencies = []
    window_started = now


def _flush_final_window(now):
    """Attempt a final flush without inventing a partial-window denominator.

    The canonical replay contract contains complete windows only; a residual
    tail remains in raw capture and is deliberately not published as a
    controller metric unless it naturally reached the full window duration.
    """
    if not window_latencies:
        return
    _publish_window(now)


@events.request.add_listener
def record_request(request_type, name, response_time, response_length, response,
                   context, exception, start_time, url, **kwargs):
    global request_count, failure_count
    success = exception is None
    status = getattr(response, "status_code", "") if response is not None else ""
    row = {
        "timestamp_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "run_id": RUN_ID,
        "seed": SEED,
        "method": request_type,
        "name": name,
        "url": url,
        "latency_ms": round(float(response_time), 3),
        "response_length": response_length or 0,
        "status_code": status,
        "success": success,
        "error": "" if exception is None else str(exception),
    }
    with lock:
        raw_writer.writerow(row)
        raw_file.flush()
        request_count += 1
        failure_count += int(not success)
        latencies_ms.append(float(response_time))
        window_latencies.append(float(response_time))
        _publish_window(time.monotonic())


@events.test_stop.add_listener
def stop_raw_capture(environment, **kwargs):
    with lock:
        stop_monotonic = time.monotonic()
        _flush_final_window(stop_monotonic)
        residual_tail_requests = len(window_latencies) if window_started is not None else 0
        residual_tail_seconds = (
            stop_monotonic - window_started
            if residual_tail_requests
            else 0.0
        )
        summary = {
            "run_id": RUN_ID,
            "seed": SEED,
            "workload_profile": PROFILE,
            "collector_configmap": COLLECTOR_CONFIGMAP,
            "started_at_utc": started_at_utc,
            "ended_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
            "request_count": request_count,
            "total_requests": request_count,
            "windows_published": window_index,
            "residual_tail_requests": residual_tail_requests,
            "residual_tail_seconds": residual_tail_seconds,
            "failure_count": failure_count,
            "telemetry_publish_attempts": publish_attempts,
            "telemetry_publish_failures": publish_failures,
            "telemetry_publish_acknowledged": publish_attempts - publish_failures,
            "failure_rate": (failure_count / request_count) if request_count else None,
            "latency_ms": {
                "min": min(latencies_ms) if latencies_ms else None,
                "mean": (sum(latencies_ms) / len(latencies_ms)) if latencies_ms else None,
                "p50": percentile(latencies_ms, 0.50),
                "p95": percentile(latencies_ms, 0.95),
                "p99": percentile(latencies_ms, 0.99),
                "max": max(latencies_ms) if latencies_ms else None,
            },
        }
        SUMMARY_PATH.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
        if raw_file:
            raw_file.close()


def index(taskset):
    taskset.client.get("/", name="GET /")


def set_currency(taskset):
    taskset.client.post("/setCurrency", {"currency_code": random.choice(currencies)}, name="POST /setCurrency")


def browse_product(taskset):
    taskset.client.get("/product/" + random.choice(products), name="GET /product/:id")


def view_cart(taskset):
    taskset.client.get("/cart", name="GET /cart")


def add_to_cart(taskset):
    product = random.choice(products)
    taskset.client.get("/product/" + product, name="GET /product/:id")
    taskset.client.post("/cart", {"product_id": product, "quantity": random.randint(1, 10)}, name="POST /cart")


class VersionedWorkloadShape(LoadTestShape):
    """Fixed, reproducible profiles; no manual in-run retuning."""
    def tick(self):
        elapsed = int(self.get_run_time())
        if elapsed >= RUN_DURATION_SECONDS:
            return None
        if PROFILE in ("steady", "steady-low", "steady-medium", "steady-high"):
            return (int(os.environ["USERS"]), int(os.environ["SPAWN_RATE"]))
        if PROFILE == "ramp":
            if elapsed < 30:
                return (5, 1)
            if elapsed < 90:
                return (5 + round(45 * (elapsed - 30) / 60), 5)
            return (50, 5)
        if PROFILE == "spike":
            if elapsed < 30:
                return (5, 1)
            if elapsed < 90:
                return (150, 10)
            return (5, 10)
        if PROFILE == "periodic":
            phase = elapsed % 120
            if phase < 30:
                return (5, 1)
            if phase < 60:
                return (50, 5)
            if phase < 90:
                return (5, 5)
            return (50, 5)
        raise RuntimeError(f"unsupported PROFILE={PROFILE}")


class UserBehavior(TaskSet):
    def on_start(self):
        index(self)
    tasks = {index: 1, set_currency: 2, browse_product: 10, add_to_cart: 2, view_cart: 3}


class WebsiteUser(FastHttpUser):
    tasks = [UserBehavior]
    wait_time = between(1, 3)
