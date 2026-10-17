from __future__ import annotations

import random

from sremon.anomaly import EWMADetector


def warm(det: EWMADetector, mean: float = 50, n: int = 40, seed: int = 1) -> None:
    rng = random.Random(seed)
    for _ in range(n):
        det.update(mean * rng.uniform(0.9, 1.1))


def test_normal_jitter_is_not_anomalous() -> None:
    det = EWMADetector(warmup=10)
    rng = random.Random(7)
    flagged = [det.update(50 * rng.uniform(0.85, 1.15)).anomalous for _ in range(500)]
    assert not any(flagged)


def test_spike_is_flagged() -> None:
    det = EWMADetector(warmup=10)
    warm(det)
    res = det.update(400)
    assert res.anomalous and res.z > 4


def test_drop_in_latency_is_not_an_alert() -> None:
    det = EWMADetector(warmup=10)
    warm(det)
    assert not det.update(5).anomalous


def test_nothing_flagged_during_warmup() -> None:
    det = EWMADetector(warmup=10)
    det.update(50)
    assert not det.update(5000).anomalous


def test_anomalies_do_not_poison_the_baseline() -> None:
    det = EWMADetector(warmup=10, rebaseline_after=100)
    warm(det)
    baseline = det.mean
    for _ in range(20):
        assert det.update(800).anomalous  # a sustained slowdown keeps alerting
    assert det.mean == baseline


def test_sustained_new_level_is_eventually_accepted() -> None:
    det = EWMADetector(warmup=5, rebaseline_after=10)
    warm(det)
    results = [det.update(300) for _ in range(10)]
    assert results[-1].rebaselined
    assert det.mean == 300
