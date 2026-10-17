from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest

from sremon.config import Config
from sremon.probes import ProbeResult
from sremon.store import Store


def make_config(**overrides: Any) -> Config:
    raw: dict[str, Any] = {
        "server": {"database": ":memory:", "retention": "2d"},
        "targets": [
            {
                "name": "api",
                "url": "http://svc/health",
                "interval": "10s",
                "timeout": "2s",
                "retries": 0,
                "slo": {"objective": 99.9, "window": "1d"},
            }
        ],
    }
    raw.update(overrides)
    return Config.model_validate(raw)


def result(
    target: str = "api",
    ok: bool = True,
    ts: float | None = None,
    latency: float = 20.0,
    status: int | None = 200,
    error: str | None = None,
) -> ProbeResult:
    return ProbeResult(
        target=target,
        ok=ok,
        latency_ms=latency,
        status=status if ok else (status if status != 200 else 503),
        error=error if ok else (error or "failed: status == 200"),
        timestamp=ts if ts is not None else time.time(),
    )


@pytest.fixture
def store() -> Iterator[Store]:
    s = Store(":memory:")
    yield s
    s.close()
