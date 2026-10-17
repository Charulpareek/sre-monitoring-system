"""Latency anomaly detection with an exponentially weighted baseline.

A fixed threshold ("alert above 500 ms") is wrong for most services: it
never fires for an API that normally answers in 20 ms and suddenly takes
200 ms, and it fires constantly for one that normally takes 480 ms. Instead,
each target keeps a running estimate of its own normal latency:

    mean <- mean + alpha * (x - mean)
    var  <- (1 - alpha) * (var + alpha * (x - mean_prev)^2)
    z     = (x - mean_prev) / std

Samples with z above the threshold are anomalous.

Two details keep the baseline honest:

* Anomalous samples are NOT folded into the baseline. Otherwise a slow
  incident would teach the detector that "slow is normal" and the alert
  would silence itself.
* If anomalies continue for ``rebaseline_after`` samples in a row, the
  detector accepts the new level (for example after a deploy that adds a
  database call) and starts learning again from there.

Memory use is constant per target: a mean, a variance and two counters.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class AnomalyResult:
    value: float
    baseline: float
    std: float
    z: float
    anomalous: bool
    rebaselined: bool = False


class EWMADetector:
    def __init__(
        self,
        alpha: float = 0.2,
        threshold: float = 4.0,
        warmup: int = 20,
        rebaseline_after: int = 30,
        min_relative_std: float = 0.1,
    ) -> None:
        self.alpha = alpha
        self.threshold = threshold
        self.warmup = warmup
        self.rebaseline_after = rebaseline_after
        # Floor for the std-dev: jitter under 10% of the mean is never "anomalous",
        # which avoids false positives on very stable signals (std close to 0).
        self.min_relative_std = min_relative_std
        self.mean: float | None = None
        self.var = 0.0
        self.samples = 0
        self.consecutive = 0

    def _learn(self, x: float) -> None:
        assert self.mean is not None
        diff = x - self.mean
        self.mean += self.alpha * diff
        self.var = (1 - self.alpha) * (self.var + self.alpha * diff * diff)

    def update(self, x: float) -> AnomalyResult:
        self.samples += 1
        if self.mean is None:
            self.mean = x
            return AnomalyResult(x, x, 0.0, 0.0, False)

        baseline = self.mean
        std = max(math.sqrt(self.var), self.min_relative_std * abs(baseline), 1e-9)
        z = (x - baseline) / std
        anomalous = self.samples > self.warmup and z >= self.threshold

        if not anomalous:
            self.consecutive = 0
            self._learn(x)
            return AnomalyResult(x, round(baseline, 2), round(std, 2), round(z, 2), False)

        self.consecutive += 1
        if self.consecutive >= self.rebaseline_after:
            self.mean, self.var, self.consecutive = x, 0.0, 0
            self.samples = 1
            return AnomalyResult(x, round(baseline, 2), round(std, 2), round(z, 2), False, rebaselined=True)
        return AnomalyResult(x, round(baseline, 2), round(std, 2), round(z, 2), True)
