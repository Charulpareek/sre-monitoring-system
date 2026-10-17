"""SLO evaluation: error budget and multi-window burn-rate alerts.

Definitions used throughout (Google SRE Workbook, chapter "Alerting on SLOs"):

* Each check represents ``interval`` seconds of service time. A failed check
  counts its interval as *bad* time.
* Error budget = (1 - objective) * window. For 99.9% over 30 days that is
  43m 12s of bad time.
* Budget remaining = 1 - bad_time / error_budget. Because the budget is a
  fixed amount of time, one failed check in the first minute of operation
  uses 30s of a 43m budget (about 1%), not "100% of the budget".
* Burn rate over a window = (bad / observed) / (1 - objective). A burn rate
  of 1 spends the budget exactly over the SLO window.

Alerting uses two rules, each requiring BOTH a long and a short window to
exceed the burn-rate threshold. The long window proves the problem is
significant, the short window proves it is still happening, so the alert
resets quickly after recovery. Window lengths scale with the SLO window,
matching the workbook's table for a 30-day SLO:

    severity  long  short  burn rate  budget spent when it fires
    page      1h    5m     14.4       2%
    ticket    6h    30m    6          5%

A rule is only evaluated once its long window holds at least half of the
expected data, so a freshly started monitor cannot page on three checks.
Windows are never shorter than two probe intervals.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Literal

from .config import SLOConfig
from .store import Store

Severity = Literal["page", "ticket"]

MIN_COVERAGE = 0.5


@dataclass(frozen=True)
class BurnRule:
    severity: Severity
    long_fraction: float  # long window as a fraction of the SLO window
    threshold: float

    def windows(self, slo_window: float, probe_interval: float) -> tuple[float, float]:
        # A window shorter than the probe interval may contain no checks at all and
        # would make the alert flap, so each window spans at least two checks.
        short = max(slo_window * self.long_fraction / 12, 2 * probe_interval)
        long = max(slo_window * self.long_fraction, 12 * short)
        return long, short


BURN_RULES = (
    BurnRule("page", 1 / 720, 14.4),  # 1h of 30d
    BurnRule("ticket", 1 / 120, 6.0),  # 6h of 30d
)


@dataclass(frozen=True)
class BurnStatus:
    severity: Severity
    threshold: float
    long_window_s: float
    short_window_s: float
    long_rate: float
    short_rate: float
    firing: bool


@dataclass(frozen=True)
class SLOReport:
    target: str
    objective: float
    window_s: float
    availability: float | None  # measured, percent, over observed time in the window
    coverage: float  # observed time / window length
    budget_total_s: float
    budget_spent_s: float
    budget_remaining: float  # fraction; negative once the budget is overspent
    burn: list[BurnStatus] = field(default_factory=list)

    @property
    def alert(self) -> BurnStatus | None:
        """The most severe firing rule, if any (rules are ordered page first)."""
        return next((b for b in self.burn if b.firing), None)


def burn_rate(observed_s: float, bad_s: float, objective: float) -> float:
    if observed_s <= 0:
        return 0.0
    return (bad_s / observed_s) / (1 - objective / 100)


def evaluate(store: Store, target: str, slo: SLOConfig, probe_interval: float, now: float | None = None) -> SLOReport:
    now = now or time.time()
    full = store.window_stats(target, now - slo.window)
    budget = slo.error_budget_seconds

    burn: list[BurnStatus] = []
    for rule in BURN_RULES:
        long_w, short_w = rule.windows(slo.window, probe_interval)
        long = store.window_stats(target, now - long_w)
        short = store.window_stats(target, now - short_w)
        long_rate = burn_rate(long.observed_s, long.bad_s, slo.objective)
        short_rate = burn_rate(short.observed_s, short.bad_s, slo.objective)
        enough_data = long.observed_s >= MIN_COVERAGE * long_w
        firing = enough_data and long_rate >= rule.threshold and short_rate >= rule.threshold
        burn.append(
            BurnStatus(
                rule.severity, rule.threshold, long_w, short_w, round(long_rate, 2), round(short_rate, 2), firing
            )
        )

    availability = round(100 * (1 - full.bad_s / full.observed_s), 4) if full.observed_s > 0 else None
    return SLOReport(
        target=target,
        objective=slo.objective,
        window_s=slo.window,
        availability=availability,
        coverage=round(min(1.0, full.observed_s / slo.window), 4),
        budget_total_s=round(budget, 1),
        budget_spent_s=round(full.bad_s, 1),
        budget_remaining=round(1 - full.bad_s / budget, 4) if budget > 0 else 0.0,
        burn=burn,
    )
