"""End-to-end: monitor + demo services wired in-process, driven step by step.

Nothing touches the network: both apps are served through httpx's ASGI
transport, and probe cycles are triggered explicitly instead of on a timer.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
import pytest
from fastapi import FastAPI

from sremon.api import create_app
from sremon.demo import create_demo_app
from sremon.monitor import Monitor
from sremon.probes import Probe
from sremon.store import Store
from tests.conftest import make_config


@dataclass
class Harness:
    monitor: Monitor
    api: httpx.AsyncClient
    demo: httpx.AsyncClient
    probe: Probe

    async def cycle(self, n: int = 1) -> None:
        for _ in range(n):
            await self.monitor.handle_result(await self.probe.run())
            await self.monitor.evaluate()
        assert self.monitor.alerts is not None
        await self.monitor.alerts.flush()


@pytest.fixture
async def harness() -> AsyncIterator[Harness]:
    config = make_config(
        targets=[
            {
                "name": "payments",
                "url": "http://demo/payments/health",
                "interval": "10s",
                "timeout": "2s",
                "retries": 0,
                "expect": ["status == 200", 'body contains "ok"'],
                "slo": {"window": "1d"},
            }
        ]
    )
    demo_app = create_demo_app(seed=42)
    demo = httpx.AsyncClient(transport=httpx.ASGITransport(app=demo_app), base_url="http://demo")
    store = Store(":memory:")
    monitor = Monitor(config, store=store)
    app: FastAPI = create_app(config, monitor, run_loops=False, client=demo)
    async with app.router.lifespan_context(app):
        api = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://sremon")
        yield Harness(monitor, api, demo, Probe(config.targets[0], demo))
        await api.aclose()
    store.close()


async def test_outage_lifecycle(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    api, demo = harness.api, harness.demo

    assert (await api.get("/readyz")).status_code == 503  # nothing evaluated yet
    await harness.cycle(3)
    assert (await api.get("/readyz")).status_code == 200
    summary = (await api.get("/api/v1/summary")).json()
    assert summary["status"] == "operational"
    assert summary["targets"][0]["slo"]["budget_remaining"] == 1.0

    # --- outage -----------------------------------------------------------
    r = await demo.post("/faults/payments", json={"mode": "down", "duration_s": 600})
    assert r.status_code == 200
    await harness.cycle(3)

    summary = (await api.get("/api/v1/summary")).json()
    target = summary["targets"][0]
    assert summary["status"] == "major_outage"
    assert target["active_incident"] == 1
    assert target["slo"]["budget_spent_s"] == 30  # three failed 10s checks
    alerts = (await api.get("/api/v1/alerts")).json()
    assert any(a["dedup_key"] == "incident:1:opened" for a in alerts)

    # --- acknowledge: disabled without a token, then authenticated -----------
    monkeypatch.delenv("SREMON_API_TOKEN", raising=False)
    assert (await api.post("/api/v1/incidents/1/acknowledge")).status_code == 403
    monkeypatch.setenv("SREMON_API_TOKEN", "t0ken")
    assert (
        await api.post("/api/v1/incidents/1/acknowledge", headers={"Authorization": "Bearer wrong"})
    ).status_code == 401
    r = await api.post(
        "/api/v1/incidents/1/acknowledge", json={"by": "oncall"}, headers={"Authorization": "Bearer t0ken"}
    )
    assert r.status_code == 200
    assert (
        await api.post("/api/v1/incidents/1/acknowledge", headers={"Authorization": "Bearer t0ken"})
    ).status_code == 409

    # --- recovery ------------------------------------------------------------
    await demo.delete("/faults/payments")
    await harness.cycle(2)
    incident = (await api.get("/api/v1/incidents/1")).json()
    assert incident["state"] == "resolved"
    assert [e["event"] for e in incident["timeline"]] == ["opened", "acknowledged", "resolved"]
    summary = (await api.get("/api/v1/summary")).json()
    assert summary["status"] == "operational"
    assert summary["incidents"]["mttr_s"] is not None and summary["incidents"]["mtta_s"] is not None

    report = (await api.get("/api/v1/incidents/1/postmortem")).text
    assert "# Post-mortem: incident #1" in report
    assert "acknowledged by oncall" in report
    assert "status == 200" in report


async def test_read_endpoints(harness: Harness) -> None:
    api = harness.api
    await harness.cycle(2)

    metrics = (await api.get("/metrics")).text
    assert 'sremon_probe_up{target="payments"} 1.0' in metrics
    assert "sremon_slo_error_budget_remaining_ratio" in metrics
    assert "sremon_last_evaluation_timestamp_seconds" in metrics

    checks = (await api.get("/api/v1/targets/payments/checks?limit=5")).json()
    assert len(checks) == 2 and all(c["ok"] for c in checks)
    assert (await api.get("/api/v1/targets/nope/checks")).status_code == 404
    assert (await api.get("/api/v1/incidents/99")).status_code == 404

    page = await api.get("/status")
    assert page.status_code == 200 and "All systems operational" in page.text and "<script" not in page.text
    assert (await api.get("/status.json")).json() == {
        "status": "operational",
        "targets": [{"name": "payments", "up": True}],
    }


async def test_demo_faults_expire(harness: Harness) -> None:
    demo = harness.demo
    await demo.post("/faults/payments", json={"mode": "errors", "error_rate": 1.0, "duration_s": 0.01})
    import asyncio

    await asyncio.sleep(0.05)
    assert (await demo.get("/payments/health")).status_code == 200
    assert (await demo.get("/faults")).json()["payments"] is None
    assert (await demo.post("/faults/nope", json={"mode": "down"})).status_code == 404


def test_postmortem_detection_time_uses_the_current_outage() -> None:
    from sremon import postmortem

    checks = [
        {"ts": 100.0, "ok": 0, "status": 503, "error": "old outage"},
        {"ts": 110.0, "ok": 1, "status": 200, "error": None},
        {"ts": 200.0, "ok": 0, "status": 503, "error": "timeout"},
        {"ts": 210.0, "ok": 0, "status": 503, "error": "timeout"},
        {"ts": 220.0, "ok": 0, "status": 503, "error": "timeout"},
        {"ts": 230.0, "ok": 1, "status": 200, "error": None},
    ]
    incident = {
        "id": 7,
        "title": "api down",
        "target": "api",
        "severity": "critical",
        "state": "resolved",
        "opened_at": 220.0,
        "acked_at": None,
        "acked_by": None,
        "resolved_at": 240.0,
        "duration_s": 20.0,
        "timeline": [],
    }
    report = postmortem.render(incident, checks)
    assert "| Time to detect | 0m 20s" in report
    assert "3 of 4 checks failed" in report
    assert "old outage" not in report
