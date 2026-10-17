from __future__ import annotations

import asyncio
import json
import time

import httpx

from sremon.alerting import Alert, AlertRouter, render_payload
from sremon.config import AlertingConfig, ChannelConfig
from sremon.store import Store


def test_payload_shapes() -> None:
    alert = Alert("k", "critical", "payments is down", "payments")
    assert "payments is down" in render_payload(ChannelConfig(type="slack", url="x"), alert)["text"]
    assert "payments is down" in render_payload(ChannelConfig(type="discord", url="x"), alert)["content"]
    generic = render_payload(ChannelConfig(type="webhook", url="x"), alert)
    assert generic["severity"] == "critical" and generic["target"] == "payments"


async def test_delivery_cooldown_and_persistence(store: Store) -> None:
    received: list[dict[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        received.append(json.loads(req.content))
        return httpx.Response(200)

    cfg = AlertingConfig(cooldown=600, channels=[ChannelConfig(type="slack", url="https://hooks.test/x")])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        router = AlertRouter(store, cfg, client)
        await router.start()
        assert router.submit(Alert("cpu", "warning", "cpu high"))
        assert not router.submit(Alert("cpu", "warning", "cpu high"))  # inside cooldown
        assert router.submit(Alert("cpu", "warning", "cpu high"), bypass_cooldown=True)
        router.clear("disk")
        await router.stop()

        assert len(received) == 2
        rows = store.recent_alerts()
        assert len(rows) == 2 and rows[0]["delivered"] == "log,slack"

        # A restarted router remembers the cooldown from the database.
        restarted = AlertRouter(store, cfg, client)
        await restarted.start()
        assert not restarted.submit(Alert("cpu", "warning", "cpu high"))
        restarted.clear("cpu")
        assert restarted.submit(Alert("cpu", "warning", "cpu high"))
        await restarted.stop()


async def test_slow_webhook_does_not_block_submit(store: Store) -> None:
    async def slow(req: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.5)
        return httpx.Response(200)

    cfg = AlertingConfig(channels=[ChannelConfig(type="webhook", url="https://slow.test")])
    async with httpx.AsyncClient(transport=httpx.MockTransport(slow)) as client:
        router = AlertRouter(store, cfg, client)
        await router.start()
        start = time.perf_counter()
        for i in range(20):
            router.submit(Alert(f"k{i}", "info", "x"))
        assert time.perf_counter() - start < 0.05
        await router.stop()


async def test_failed_webhook_is_retried_then_recorded(store: Store) -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500)

    cfg = AlertingConfig(channels=[ChannelConfig(type="webhook", url="https://down.test")])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        router = AlertRouter(store, cfg, client)
        await router.start()
        router.submit(Alert("k", "critical", "x"))
        await router.stop()
    assert calls == 2
    assert store.recent_alerts()[0]["delivered"] == "log"
