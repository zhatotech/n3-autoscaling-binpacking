"""A1 RPS-per-pod autoscaler policy with p90 guardrail."""
import math
from dataclasses import dataclass

# Frozen protocol constants (CONFIRMATORY_PROTOCOL_A1B0_R2_20261006).
# Pinned here so a drifted environment variable cannot silently redefine the treatment.
PROTOCOL_MAX_REPLICAS = 5
PROTOCOL_EWMA_ALPHA = 0.3


@dataclass(frozen=True)
class Decision:
    action: str
    desired_replicas: int
    reason: str


class Controller:
    def __init__(self, target_rps_per_pod, p90_guardrail_ms, min_replicas=1,
                 max_replicas=5, scale_out_windows=2, scale_in_windows=3,
                 cooldown_windows=0, ewma_alpha=0.3):
        self.target_rps_per_pod = float(target_rps_per_pod)
        self.p90_guardrail_ms = float(p90_guardrail_ms)
        self.min_replicas, self.max_replicas = int(min_replicas), int(max_replicas)
        self.scale_out_windows, self.scale_in_windows = int(scale_out_windows), int(scale_in_windows)
        self.cooldown_windows, self.ewma_alpha = int(cooldown_windows), float(ewma_alpha)
        if not math.isfinite(self.target_rps_per_pod) or self.target_rps_per_pod <= 0:
            raise ValueError("target_rps_per_pod must be finite and positive")
        if not math.isfinite(self.p90_guardrail_ms) or self.p90_guardrail_ms <= 0:
            raise ValueError("p90_guardrail_ms must be finite and positive")
        if self.min_replicas < 1 or self.max_replicas < self.min_replicas:
            raise ValueError("invalid replica bounds")
        if self.max_replicas > PROTOCOL_MAX_REPLICAS:
            raise ValueError(
                f"max_replicas exceeds frozen protocol limit {PROTOCOL_MAX_REPLICAS}")
        if self.scale_out_windows < 1 or self.scale_in_windows < 1 or self.cooldown_windows < 0:
            raise ValueError("invalid window/cooldown configuration")
        if not math.isfinite(self.ewma_alpha) or not (0 < self.ewma_alpha <= 1):
            raise ValueError("ewma_alpha must be in (0, 1]")
        self._ewma_rps = self._ewma_p90 = None
        self._out_streak = self._in_streak = self._cooldown = 0

    def observe(self, rps, p90_ms, replicas):
        try:
            replicas = int(replicas)
        except (TypeError, ValueError, OverflowError):
            return Decision("hold", self.min_replicas, "invalid_replica_count")
        try:
            rps, p90_ms = float(rps), float(p90_ms)
        except (TypeError, ValueError, OverflowError):
            self._out_streak = self._in_streak = 0
            return Decision("hold", replicas, "metric_unavailable")
        if (not math.isfinite(rps) or not math.isfinite(p90_ms)
                or rps < 0 or p90_ms < 0):
            self._out_streak = self._in_streak = 0
            return Decision("hold", replicas, "metric_unavailable")

        if self._ewma_rps is None:
            self._ewma_rps, self._ewma_p90 = rps, p90_ms
        else:
            a = self.ewma_alpha
            self._ewma_rps = a * rps + (1 - a) * self._ewma_rps
            self._ewma_p90 = a * p90_ms + (1 - a) * self._ewma_p90

        if self._cooldown:
            self._cooldown -= 1
            return Decision("hold", replicas, "cooldown")

        per_pod = self._ewma_rps / max(1, replicas)

        # Frozen protocol contract: an adverse p90 guardrail means HOLD (no actuation).
        # This takes precedence over both scale-out and scale-in until the protocol is amended.
        if self._ewma_p90 > self.p90_guardrail_ms:
            self._out_streak = self._in_streak = 0
            return Decision("hold", replicas, "p90_guardrail")

        # Scale out if high load, provided p90 guardrail is clear.
        if per_pod > self.target_rps_per_pod:
            self._in_streak = 0
            if replicas >= self.max_replicas:
                return Decision("hold", replicas, "at_max_replicas")
            self._out_streak += 1
            if self._out_streak >= self.scale_out_windows:
                self._out_streak = 0
                self._cooldown = self.cooldown_windows
                return Decision("scale_out", replicas + 1, "rps_above_target")
            return Decision("hold", replicas, "high_streak")

        # Scale in guarded: if p90 is higher than guardrail, prevent scale in!
        if per_pod < self.target_rps_per_pod * 0.5:
            self._out_streak = 0
            if self._ewma_p90 > self.p90_guardrail_ms:
                self._in_streak = 0
                return Decision("hold", replicas, "p90_guardrail")
            if replicas <= self.min_replicas:
                return Decision("hold", replicas, "at_min_replicas")
            self._in_streak += 1
            if self._in_streak >= self.scale_in_windows:
                self._in_streak = 0
                self._cooldown = self.cooldown_windows
                return Decision("scale_in", replicas - 1, "rps_below_target")
            return Decision("hold", replicas, "low_streak")

        self._out_streak = self._in_streak = 0
        return Decision("hold", replicas, "in_deadband")
