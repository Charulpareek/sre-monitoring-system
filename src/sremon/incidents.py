"""Incident lifecycle with hysteresis.

    healthy --(open_after failures in a row)--> open --(ack)--> acknowledged
       ^                                          |                  |
       +--------(resolve_after successes in a row)-+------------------+

Requiring several consecutive results in each direction stops a flapping
target from opening and closing dozens of incidents. The streak counters are
rebuilt from the database on startup, so a restart neither forgets an
ongoing outage nor opens a duplicate incident for it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .config import IncidentConfig
from .probes import ProbeResult
from .store import Store


@dataclass(frozen=True)
class IncidentEvent:
    kind: Literal["opened", "resolved"]
    incident_id: int
    target: str
    message: str


@dataclass
class _Streak:
    failures: int = 0
    successes: int = 0


class IncidentTracker:
    def __init__(self, store: Store, config: IncidentConfig) -> None:
        self._store = store
        self._cfg = config
        self._streaks: dict[str, _Streak] = {}

    def restore(self, targets: list[str]) -> None:
        """Rebuild consecutive-result streaks from the most recent checks."""
        window = max(self._cfg.open_after, self._cfg.resolve_after)
        for name in targets:
            streak = _Streak()
            for check in reversed(self._store.recent_checks(name, limit=window)):
                if check["ok"]:
                    if streak.failures:
                        break
                    streak.successes += 1
                else:
                    if streak.successes:
                        break
                    streak.failures += 1
            self._streaks[name] = streak

    def observe(self, result: ProbeResult) -> IncidentEvent | None:
        streak = self._streaks.setdefault(result.target, _Streak())
        active = self._store.active_incident(result.target)

        if result.ok:
            streak.failures = 0
            streak.successes += 1
            if active and streak.successes >= self._cfg.resolve_after:
                note = f"{streak.successes} consecutive successful checks"
                self._store.resolve_incident(active["id"], note, ts=result.timestamp)
                return IncidentEvent(
                    "resolved",
                    active["id"],
                    result.target,
                    f"Resolved: {result.target} is healthy again ({note})",
                )
            return None

        streak.successes = 0
        streak.failures += 1
        if active is None and streak.failures >= self._cfg.open_after:
            reason = result.error or f"HTTP {result.status}"
            title = f"{result.target} is failing health checks"
            note = f"{streak.failures} consecutive failures, last error: {reason}"
            incident_id = self._store.create_incident(result.target, "critical", title, result.timestamp, note)
            return IncidentEvent("opened", incident_id, result.target, f"{title}: {reason}")
        return None
