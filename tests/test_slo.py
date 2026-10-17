from __future__ import annotations

import pytest

from sremon.config import SLOConfig
from sremon.slo import BURN_RULES, burn_rate, evaluate
from sremon.store import Store
from tests.conftest import result

DAY = 86400.0
NOW = 1_800_000_000.0


def fill(store: Store, seconds: float, interval: float, fail_from: float | None = None) -> None:
    """Write one check every `interval` seconds over the trailing `seconds`.

    Checks newer than `fail_from` seconds ago fail.
    """
    t = NOW - seconds
    while t < NOW:
        failing = fail_from is not None and t >= NOW - fail_from
        store.insert_check(result(ok=not failing, ts=t), interval)
        t += interval


def test_burn_rate_formula() -> None:
    # 99.9% allows 0.1% errors; 1.44% errors burns 14.4x.
    assert burn_rate(10_000, 144, 99.9) == pytest.approx(14.4)
    assert burn_rate(0, 0, 99.9) == 0.0


def test_windows_follow_the_sre_workbook_for_30_days() -> None:
    page, ticket = BURN_RULES
    assert page.windows(30 * DAY, 30) == (3600, 300)
    assert ticket.windows(30 * DAY, 30) == (6 * 3600, 1800)


def test_windows_never_shorter_than_two_probe_intervals() -> None:
    page, _ = BURN_RULES
    long, short = page.windows(DAY, 30)  # workbook would give 2m / 10s
    assert short == 60 and long == 720


def test_budget_is_time_based_so_one_early_failure_is_not_fatal(store: Store) -> None:
    store.insert_check(result(ok=False, ts=NOW - 5), 30)
    report = evaluate(store, "api", SLOConfig(objective=99.9, window=30 * DAY), 30, now=NOW)
    # 30s of a 43m12s budget, not "100% of failures so far"
    assert report.budget_spent_s == 30
    assert report.budget_remaining == pytest.approx(1 - 30 / 2592, abs=1e-4)
    assert report.alert is None  # far too little data to page anyone


def test_healthy_target(store: Store) -> None:
    fill(store, seconds=3 * 3600, interval=10)
    report = evaluate(store, "api", SLOConfig(objective=99.9, window=DAY), 10, now=NOW)
    assert report.availability == 100.0
    assert report.budget_remaining == 1.0
    assert report.alert is None


def test_hard_outage_pages(store: Store) -> None:
    fill(store, seconds=3600, interval=10, fail_from=120)
    report = evaluate(store, "api", SLOConfig(objective=99.9, window=DAY), 10, now=NOW)
    assert report.alert is not None
    assert report.alert.severity == "page"
    assert report.budget_remaining < 0  # 120s down vs an 86.4s daily budget


def test_recovered_outage_stops_paging_quickly(store: Store) -> None:
    # 10 minutes of failures that ended 10 minutes ago: the 1h window still
    # burns, but the 5m window is clean, so the page must not fire.
    t = NOW - 2 * 3600
    while t < NOW:
        store.insert_check(result(ok=not (NOW - 1200 <= t < NOW - 600), ts=t), 10)
        t += 10
    report = evaluate(store, "api", SLOConfig(objective=99.9, window=30 * DAY), 10, now=NOW)
    page = report.burn[0]
    assert page.long_rate > 14.4 and page.short_rate == 0 and not page.firing


def test_slow_burn_raises_a_ticket_not_a_page(store: Store) -> None:
    # ~1% errors spread over 12 hours: above 6x for a 99.9% SLO, below 14.4x.
    t, i = NOW - 12 * 3600, 0
    while t < NOW:
        store.insert_check(result(ok=i % 100 != 0, ts=t), 10)
        t, i = t + 10, i + 1
    report = evaluate(store, "api", SLOConfig(objective=99.9, window=30 * DAY), 10, now=NOW)
    assert report.alert is not None and report.alert.severity == "ticket"


def test_no_alert_without_enough_coverage(store: Store) -> None:
    fill(store, seconds=600, interval=10, fail_from=600)  # 10 min of data, all failing
    report = evaluate(store, "api", SLOConfig(objective=99.9, window=30 * DAY), 10, now=NOW)
    page = report.burn[0]
    assert page.long_rate == pytest.approx(1000) and not page.firing  # needs 30 of 60 min
