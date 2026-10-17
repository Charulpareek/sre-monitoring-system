"""Prometheus metrics.

Metric names follow Prometheus conventions (base units, ``_total`` for
counters, ``_seconds`` for durations). A dedicated registry keeps tests
isolated from the global default registry.
"""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, Info, generate_latest

from . import __version__


class Metrics:
    def __init__(self) -> None:
        r = self.registry = CollectorRegistry()
        Info("sremon_build", "Build information", registry=r).info({"version": __version__})

        self.probe_up = Gauge("sremon_probe_up", "1 if the last check passed", ["target"], registry=r)
        self.probe_total = Counter("sremon_probe_total", "Checks executed", ["target", "result"], registry=r)
        self.probe_duration = Histogram(
            "sremon_probe_duration_seconds",
            "Latency of the final probe attempt",
            ["target"],
            buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
            registry=r,
        )
        self.probe_lag = Histogram(
            "sremon_probe_schedule_lag_seconds",
            "How late a check started compared to its schedule",
            buckets=(0.001, 0.01, 0.05, 0.1, 0.5, 1, 5),
            registry=r,
        )
        self.probe_skipped = Counter(
            "sremon_probe_skipped_total",
            "Scheduled checks skipped because the previous one overran",
            ["target"],
            registry=r,
        )
        self.slo_availability = Gauge(
            "sremon_slo_availability_ratio", "Measured availability over the SLO window", ["target"], registry=r
        )
        self.slo_objective = Gauge("sremon_slo_objective_ratio", "Availability objective", ["target"], registry=r)
        self.slo_budget_remaining = Gauge(
            "sremon_slo_error_budget_remaining_ratio", "Fraction of error budget left", ["target"], registry=r
        )
        self.slo_burn_rate = Gauge(
            "sremon_slo_burn_rate",
            "Error budget burn rate per alert rule and window",
            ["target", "rule", "window"],
            registry=r,
        )
        self.anomaly_z = Gauge("sremon_latency_anomaly_zscore", "Latency z-score vs baseline", ["target"], registry=r)
        self.incidents_active = Gauge("sremon_incidents_active", "Incidents not yet resolved", registry=r)
        self.alerts_total = Counter("sremon_alerts_total", "Alerts emitted", ["severity"], registry=r)
        self.host_usage = Gauge("sremon_host_usage_ratio", "Host resource usage", ["resource"], registry=r)
        self.last_evaluation = Gauge(
            "sremon_last_evaluation_timestamp_seconds",
            "Unix time of the last SLO evaluation (used as a dead-man's switch)",
            registry=r,
        )

    def render(self) -> bytes:
        return generate_latest(self.registry)
