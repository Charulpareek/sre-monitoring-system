from __future__ import annotations

import time

from sremon.config import IncidentConfig
from sremon.incidents import IncidentTracker
from sremon.store import Store
from tests.conftest import result


def feed(tracker: IncidentTracker, store: Store, pattern: str) -> list[str]:
    """Feed 'F'ail / 'S'uccess results; return the emitted event kinds."""
    events = []
    t = time.time()
    for i, ch in enumerate(pattern):
        r = result(ok=ch == "S", ts=t + i)
        store.insert_check(r, 10)
        if ev := tracker.observe(r):
            events.append(ev.kind)
    return events


def test_flapping_does_not_open_incidents(store: Store) -> None:
    tracker = IncidentTracker(store, IncidentConfig(open_after=3, resolve_after=2))
    assert feed(tracker, store, "FFSFFSFS") == []


def test_open_then_resolve(store: Store) -> None:
    tracker = IncidentTracker(store, IncidentConfig(open_after=3, resolve_after=2))
    assert feed(tracker, store, "FFF") == ["opened"]
    assert feed(tracker, store, "FFFS") == []  # no duplicate, one success is not recovery
    assert feed(tracker, store, "S") == ["resolved"]
    stats = store.incident_stats()
    assert stats.total == 1 and stats.open == 0 and stats.mttr_s is not None


def test_acknowledge_records_mtta(store: Store) -> None:
    tracker = IncidentTracker(store, IncidentConfig(open_after=1))
    feed(tracker, store, "F")
    incident = store.list_incidents()[0]
    assert store.acknowledge_incident(incident["id"], "oncall")
    assert not store.acknowledge_incident(incident["id"], "oncall")
    assert store.incident_stats().mtta_s is not None
    assert [e["event"] for e in store.get_incident(incident["id"])["timeline"]] == ["opened", "acknowledged"]


def test_state_survives_restart(store: Store) -> None:
    first = IncidentTracker(store, IncidentConfig(open_after=3, resolve_after=2))
    assert feed(first, store, "FFF") == ["opened"]

    # New process, same database: the outage is still ongoing, so no duplicate
    # incident, and one success after restart is not yet a recovery.
    second = IncidentTracker(store, IncidentConfig(open_after=3, resolve_after=2))
    second.restore(["api"])
    assert feed(second, store, "FS") == []
    assert feed(second, store, "S") == ["resolved"]
    assert store.incident_stats().total == 1


def test_restore_counts_partial_failure_streak(store: Store) -> None:
    first = IncidentTracker(store, IncidentConfig(open_after=3))
    feed(first, store, "SFF")
    second = IncidentTracker(store, IncidentConfig(open_after=3))
    second.restore(["api"])
    assert feed(second, store, "F") == ["opened"]
