"""The monitoring service: schedules probes and turns results into signals.

Two kinds of background task run on one asyncio event loop:

* One **probe loop per target**. Each target keeps its own schedule
  (``next_run += interval``), so a slow or dead target only delays itself.
  Start times are staggered across the interval to avoid every probe firing
  in the same instant. If a check overruns its slot, the missed slots are
  skipped and counted rather than run back to back.

* One **evaluation loop** (every ``server.evaluation_interval``) that
  computes SLO reports, raises burn-rate and host alerts, prunes old data and
  refreshes the read model served by the API.

The API never queries the database for the dashboard summary: it reads the
in-memory snapshot this class maintains, so polling clients cost nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx

from . import __version__, host
from .alerting import Alert, AlertRouter, Severity
from .anomaly import AnomalyResult, EWMADetector
from .config import Config, TargetConfig
from .incidents import IncidentTracker
from .metrics import Metrics
from .probes import Probe, ProbeResult
from .slo import SLOReport, evaluate
from .store import IncidentStats, Store

log = logging.getLogger(__name__)

PRUNE_EVERY_S = 3600


@dataclass
class TargetState:
    config: TargetConfig
    last: ProbeResult | None = None
    slo: SLOReport | None = None
    anomaly: AnomalyResult | None = None
    latency: dict[str, float | None] = field(default_factory=dict)
    active_incident: int | None = None


class Monitor:
    def __init__(self, config: Config, store: Store | None = None, metrics: Metrics | None = None) -> None:
        self.config = config
        self._owns_store = store is None
        self.store = store or Store(config.server.database)
        self.metrics = metrics or Metrics()
        self.incidents = IncidentTracker(self.store, config.incidents)
        self.state = {t.name: TargetState(t) for t in config.targets}
        self.host: host.HostSample | None = None
        self.incident_stats = IncidentStats(0, 0, None, None)
        self.started_at = time.time()
        self.last_evaluation: float | None = None
        self._last_prune = 0.0
        self._detectors = {
            t.name: EWMADetector(
                config.anomaly.alpha,
                config.anomaly.threshold,
                config.anomaly.warmup,
                config.anomaly.rebaseline_after,
            )
            for t in config.targets
        }
        self._client: httpx.AsyncClient | None = None
        self.alerts: AlertRouter | None = None
        self._tasks: list[asyncio.Task[None]] = []

    # ---------------------------------------------------------------- lifecycle
    async def start(self, client: httpx.AsyncClient | None = None, run_loops: bool = True) -> None:
        self._client = client or httpx.AsyncClient(
            headers={"User-Agent": f"sremon/{__version__}"},
            follow_redirects=True,
            limits=httpx.Limits(max_connections=200, max_keepalive_connections=50),
        )
        self.alerts = AlertRouter(self.store, self.config.alerting, self._client)
        await self.alerts.start()
        await asyncio.to_thread(self.incidents.restore, list(self.state))
        await self.refresh_incidents()
        host.prime()
        if not run_loops:
            return
        n = len(self.config.targets)
        for i, t in enumerate(self.config.targets):
            offset = t.interval * i / n
            probe = Probe(t, self._client)
            self._tasks.append(asyncio.create_task(self._probe_loop(probe, offset), name=f"probe:{t.name}"))
        self._tasks.append(asyncio.create_task(self._evaluation_loop(), name="evaluation"))
        log.info("monitoring %d targets", n)

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()
        if self.alerts:
            await self.alerts.stop()
        if self._client:
            await self._client.aclose()
        if self._owns_store:
            self.store.close()

    # ------------------------------------------------------------ probe loops
    async def _probe_loop(self, probe: Probe, offset: float) -> None:
        loop = asyncio.get_running_loop()
        interval = probe.target.interval
        next_run = loop.time() + offset
        while True:
            await asyncio.sleep(max(0.0, next_run - loop.time()))
            self.metrics.probe_lag.observe(max(0.0, loop.time() - next_run))
            try:
                await self.handle_result(await probe.run())
            except Exception:
                log.exception("check for %s failed unexpectedly", probe.target.name)
            next_run += interval
            behind = loop.time() - next_run
            if behind > 0:
                missed = math.ceil(behind / interval)
                next_run += missed * interval
                self.metrics.probe_skipped.labels(probe.target.name).inc(missed)
                log.warning("%s: skipped %d check(s), probe overran its interval", probe.target.name, missed)

    async def handle_result(self, r: ProbeResult) -> None:
        state = self.state[r.target]
        state.last = r
        await asyncio.to_thread(self.store.insert_check, r, state.config.interval)

        m = self.metrics
        m.probe_up.labels(r.target).set(1 if r.ok else 0)
        m.probe_total.labels(r.target, "success" if r.ok else "failure").inc()
        m.probe_duration.labels(r.target).observe(r.latency_ms / 1000)

        if r.ok and self.config.anomaly.enabled:
            self._check_anomaly(state, r)

        event = await asyncio.to_thread(self.incidents.observe, r)
        if event:
            severity: Severity = "critical" if event.kind == "opened" else "info"
            self._emit(
                Alert(f"incident:{event.incident_id}:{event.kind}", severity, event.message, r.target),
                bypass_cooldown=True,
            )
            await self.refresh_incidents()

    def _check_anomaly(self, state: TargetState, r: ProbeResult) -> None:
        res = self._detectors[r.target].update(r.latency_ms)
        state.anomaly = res
        self.metrics.anomaly_z.labels(r.target).set(res.z)
        key = f"anomaly:{r.target}"
        if res.anomalous:
            self._emit(
                Alert(
                    key,
                    "warning",
                    f"{r.target} latency {r.latency_ms:.0f} ms is {res.z:.1f} std-devs above its "
                    f"baseline of {res.baseline:.0f} ms",
                    r.target,
                )
            )
        elif self.alerts:
            if res.rebaselined:
                log.info("%s: latency settled at a new level, baseline reset", r.target)
            self.alerts.clear(key)

    def _emit(self, alert: Alert, bypass_cooldown: bool = False) -> None:
        if self.alerts and self.alerts.submit(alert, bypass_cooldown=bypass_cooldown):
            self.metrics.alerts_total.labels(alert.severity).inc()

    # -------------------------------------------------------------- evaluation
    async def _evaluation_loop(self) -> None:
        while True:
            try:
                await self.evaluate()
            except Exception:
                log.exception("evaluation failed")
            await asyncio.sleep(self.config.server.evaluation_interval)

    async def evaluate(self, now: float | None = None) -> None:
        now = now or time.time()
        for name, state in self.state.items():
            report = await asyncio.to_thread(evaluate, self.store, name, state.config.slo, state.config.interval, now)
            state.slo = report
            state.latency = await asyncio.to_thread(self.store.latency_percentiles, name, now - 3600)
            self._publish_slo(report)

        if self.config.host.enabled:
            self._check_host()
        await self.refresh_incidents()

        if now - self._last_prune > PRUNE_EVERY_S:
            removed = await asyncio.to_thread(self.store.prune, now - self.config.server.retention)
            self._last_prune = now
            if removed:
                log.info("pruned %d checks older than retention", removed)

        self.last_evaluation = now
        self.metrics.last_evaluation.set(now)

    def _publish_slo(self, report: SLOReport) -> None:
        m, t = self.metrics, report.target
        m.slo_objective.labels(t).set(report.objective / 100)
        m.slo_budget_remaining.labels(t).set(report.budget_remaining)
        if report.availability is not None:
            m.slo_availability.labels(t).set(report.availability / 100)
        for b in report.burn:
            m.slo_burn_rate.labels(t, b.severity, "long").set(b.long_rate)
            m.slo_burn_rate.labels(t, b.severity, "short").set(b.short_rate)

        firing = report.alert
        for b in report.burn:
            key = f"slo:{t}:{b.severity}"
            if firing is b:
                self._emit(
                    Alert(
                        key,
                        "critical" if b.severity == "page" else "warning",
                        f"{t} is burning its error budget {b.long_rate:.1f}x faster than sustainable "
                        f"(threshold {b.threshold}x, SLO {report.objective}%, "
                        f"{report.budget_remaining:.0%} of budget left)",
                        t,
                    )
                )
            elif self.alerts and not b.firing:
                self.alerts.clear(key)

    def _check_host(self) -> None:
        sample = host.sample()
        self.host = sample
        limits = self.config.host
        for resource, value, limit in (
            ("cpu", sample.cpu_percent, limits.cpu_percent),
            ("memory", sample.memory_percent, limits.memory_percent),
            ("disk", sample.disk_percent, limits.disk_percent),
        ):
            self.metrics.host_usage.labels(resource).set(value / 100)
            key = f"host:{resource}"
            if value >= limit:
                self._emit(Alert(key, "warning", f"monitor host {resource} at {value:.0f}% (limit {limit:.0f}%)"))
            elif self.alerts:
                self.alerts.clear(key)

    async def refresh_incidents(self) -> None:
        self.incident_stats = await asyncio.to_thread(self.store.incident_stats)
        active = await asyncio.to_thread(self.store.list_incidents, "active", 500)
        by_target = {i["target"]: i["id"] for i in reversed(active)}
        for name, state in self.state.items():
            state.active_incident = by_target.get(name)
        self.metrics.incidents_active.set(self.incident_stats.open)

    # -------------------------------------------------------------- read model
    @property
    def ready(self) -> bool:
        return self.last_evaluation is not None

    def overall_status(self) -> str:
        states = [s.last.ok for s in self.state.values() if s.last is not None]
        if len(states) < len(self.state):
            return "pending"
        if all(states):
            return "operational"
        return "major_outage" if not any(states) else "degraded"

    def summary(self) -> dict[str, Any]:
        targets = []
        for name, s in self.state.items():
            targets.append(
                {
                    "name": name,
                    "type": s.config.type,
                    "endpoint": s.config.endpoint,
                    "labels": s.config.labels,
                    "interval_s": s.config.interval,
                    "up": s.last.ok if s.last else None,
                    "last_check": asdict(s.last) if s.last else None,
                    "latency_1h_ms": s.latency,
                    "slo": _slo_dict(s.slo),
                    "anomaly": asdict(s.anomaly) if s.anomaly else None,
                    "active_incident": s.active_incident,
                }
            )
        return {
            "status": self.overall_status(),
            "version": __version__,
            "uptime_s": round(time.time() - self.started_at),
            "last_evaluation": self.last_evaluation,
            "incidents": asdict(self.incident_stats),
            "host": asdict(self.host) if self.host else None,
            "targets": targets,
        }


def _slo_dict(report: SLOReport | None) -> dict[str, Any] | None:
    if report is None:
        return None
    d = asdict(report)
    d.pop("target")
    d["alert"] = report.alert.severity if report.alert else None
    return d
