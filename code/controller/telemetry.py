"""Atomic in-run telemetry contract for A1B0 shadow/admission tests."""
import json
import math
import os
import tempfile
import time
from pathlib import Path


class TelemetryError(ValueError):
    pass


def validate_window_metadata(payload):
    """Validate explicit window identity, count and elapsed denominator."""
    try:
        window_id = payload["window_id"]
        requests = payload["window_requests"]
        duration = float(payload["window_duration_s"])
        rps = float(payload["rps"])
        if not isinstance(window_id, str) or not window_id.strip():
            raise TelemetryError("invalid window_id")
        if isinstance(requests, bool) or not isinstance(requests, int) or requests < 1:
            raise TelemetryError("invalid window_requests")
        if not math.isfinite(duration) or duration <= 0:
            raise TelemetryError("invalid window_duration_s")
        if not math.isfinite(rps) or abs(rps - requests / duration) > 1e-4:
            raise TelemetryError("rps denominator mismatch")
        return {"window_id": window_id, "window_requests": requests,
                "window_duration_s": duration}
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, TelemetryError):
            raise
        raise TelemetryError("invalid window metadata") from exc


def write_snapshot(path, *, run_id, rps, p90_ms, timestamp=None):
    
    if not run_id or rps is None or p90_ms is None:
        raise TelemetryError("missing telemetry field")
    if not math.isfinite(float(rps)) or not math.isfinite(float(p90_ms)):
        raise TelemetryError("non-finite telemetry")
    payload = {"run_id": run_id, "rps": float(rps), "p90_ms": float(p90_ms),
               "timestamp": float(time.time() if timestamp is None else timestamp)}
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=target.name + ".", dir=target.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(payload, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_snapshot(path, *, expected_run_id, now=None, max_age_seconds=5.0):
    try:
        payload = json.loads(Path(path).read_text())
        if payload.get("run_id") != expected_run_id:
            raise TelemetryError("run identity mismatch")
        stamp = float(payload["timestamp"])
        if not math.isfinite(stamp):
            raise TelemetryError("non-finite timestamp")
        age = float(time.time() if now is None else now) - stamp
        rps, p90 = float(payload["rps"]), float(payload["p90_ms"])
        if (age < 0 or age > max_age_seconds or not math.isfinite(rps)
                or not math.isfinite(p90) or rps < 0 or p90 < 0):
            raise TelemetryError("stale or invalid telemetry")
        return {"rps": rps, "p90_ms": p90, "age_seconds": age}
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        raise TelemetryError("telemetry unavailable") from exc
