"""Resource usage of the machine the monitor runs on."""

from __future__ import annotations

from dataclasses import dataclass

import psutil


@dataclass(frozen=True)
class HostSample:
    cpu_percent: float
    memory_percent: float
    disk_percent: float


def sample(disk_path: str = "/") -> HostSample:
    return HostSample(
        cpu_percent=psutil.cpu_percent(interval=None),
        memory_percent=psutil.virtual_memory().percent,
        disk_percent=psutil.disk_usage(disk_path).percent,
    )


def prime() -> None:
    """The first cpu_percent() call always returns 0.0; call once at startup."""
    psutil.cpu_percent(interval=None)
