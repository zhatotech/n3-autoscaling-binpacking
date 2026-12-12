"""Deterministic synthetic replay for offline controller shadow validation only."""
import random
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from autoscaler import Controller


def generate_trace(seed=101, windows=24, samples_per_window=100):
    rng = random.Random(seed)
    levels = [8.0] * 6 + [35.0] * 8 + [5.0] * 10
    out = []
    for level in levels[:windows]:
        latencies = [max(1.0, rng.gauss(220.0 + max(0, level - 20) * 7, 35.0))
                     for _ in range(samples_per_window)]
        out.append((level, sorted(latencies)[int(0.90 * (len(latencies) - 1))]))
    return out


def replay(trace):
    c = Controller(target_rps_per_pod=20, p90_guardrail_ms=500, min_replicas=1,
                   max_replicas=5, scale_out_windows=2, scale_in_windows=3,
                   cooldown_windows=0, ewma_alpha=0.3)
    replicas = 1
    decisions = []
    for rps_total, p90 in trace:
        d = c.observe(rps=rps_total, p90_ms=p90, replicas=replicas)
        replicas = d.desired_replicas
        decisions.append((d.action, replicas, d.reason))
    return decisions


def main():
    trace = generate_trace()
    a, b = replay(trace), replay(trace)
    if a != b:
        raise SystemExit("non-deterministic replay")
    if not any(action == "scale_out" for action, _, _ in a):
        raise SystemExit("expected scale-out response absent")
    if a[-1][1] < 1 or a[-1][1] > 5:
        raise SystemExit("replica bounds violated")
    print(f"SHADOW_REPLAY_PASS windows={len(trace)} deterministic=true scale_outs={sum(x[0]=='scale_out' for x in a)} final_replicas={a[-1][1]}")

if __name__ == "__main__":
    main()
