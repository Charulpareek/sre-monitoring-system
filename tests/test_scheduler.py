from __future__ import annotations

import asyncio

import httpx

from sremon.monitor import Monitor
from sremon.store import Store
from tests.conftest import make_config


async def test_a_hanging_target_does_not_delay_others() -> None:
    async def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "slow":
            await asyncio.sleep(10)  # always times out
        return httpx.Response(200)

    config = make_config(
        targets=[
            {
                "name": "slow",
                "url": "http://slow/",
                "interval": "1s",
                "timeout": "0.8s",
                "retries": 3,
                "slo": {"window": "1d"},
            },
            {
                "name": "fast",
                "url": "http://fast/",
                "interval": "1s",
                "timeout": "0.8s",
                "retries": 0,
                "slo": {"window": "1d"},
            },
        ],
    )
    store = Store(":memory:")
    monitor = Monitor(config, store=store)
    await monitor.start(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await asyncio.sleep(3.2)
    await monitor.stop()

    fast = store.recent_checks("fast")
    slow = store.recent_checks("slow")
    assert len(fast) >= 3 and all(c["ok"] for c in fast)
    # Retries are cut off at the interval deadline, so the slow target keeps its cadence too.
    assert len(slow) >= 2 and all(not c["ok"] and c["attempts"] == 1 for c in slow)
    assert monitor.ready
    store.close()
