"""Self-contained atomic telemetry writer mounted with the Locust collector."""
import json
import math
import os
import tempfile
import time
from pathlib import Path


def write_snapshot(path, *, run_id, rps, p90_ms, timestamp=None):
    if not run_id or rps is None or p90_ms is None:
        raise ValueError("missing telemetry field")
    if not math.isfinite(float(rps)) or not math.isfinite(float(p90_ms)):
        raise ValueError("non-finite telemetry")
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
