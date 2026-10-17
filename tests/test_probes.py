from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import httpx
import pytest

from sremon.conditions import ProbeObservation, parse_condition
from sremon.config import TargetConfig
from sremon.probes import Probe


@pytest.mark.parametrize(
    ("rule", "obs", "expected"),
    [
        ("status == 200", ProbeObservation(200, 10), True),
        ("status == 200", ProbeObservation(503, 10), False),
        ("status == 200", ProbeObservation(None, 10), False),
        ("latency < 500", ProbeObservation(200, 499.9), True),
        ("latency < 500", ProbeObservation(200, 500), False),
        ("status >= 500", ProbeObservation(502, 1), True),
        ('body contains "ok"', ProbeObservation(200, 1, '{"status":"ok"}'), True),
        ('body not_contains "error"', ProbeObservation(200, 1, "error!"), False),
    ],
)
def test_conditions(rule: str, obs: ProbeObservation, expected: bool) -> None:
    assert parse_condition(rule).check(obs) is expected


def _client(handler: httpx.MockTransport) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=handler)


def _target(**kw: object) -> TargetConfig:
    base: dict[str, object] = {"name": "api", "url": "http://svc/health", "interval": 10, "timeout": 1, "retries": 0}
    base.update(kw)
    return TargetConfig.model_validate(base)


async def test_http_success_and_body_condition() -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(200, text='{"status":"ok"}'))
    async with _client(transport) as c:
        r = await Probe(_target(expect=["status == 200", 'body contains "ok"']), c).run()
    assert r.ok and r.status == 200 and r.attempts == 1 and r.error is None


async def test_http_failed_conditions_are_reported() -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(503, text="down"))
    async with _client(transport) as c:
        r = await Probe(_target(expect=["status == 200", 'body contains "ok"']), c).run()
    assert not r.ok
    assert r.error == 'failed: status == 200, body contains "ok"'


async def test_retries_with_backoff_until_success() -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500 if calls < 3 else 200)

    async with _client(httpx.MockTransport(handler)) as c:
        r = await Probe(_target(retries=3), c, backoff=0.01).run()
    assert r.ok and r.attempts == 3


async def test_connection_errors_are_failures_not_exceptions() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=req)

    async with _client(httpx.MockTransport(handler)) as c:
        r = await Probe(_target(retries=1), c, backoff=0.01).run()
    assert not r.ok and r.status is None and r.error == "ConnectError" and r.attempts == 2


async def test_retries_stop_at_the_interval_deadline() -> None:
    # interval 1s, timeout 0.5s: after the first slow attempt there is no time
    # left for backoff + another full timeout, so the probe must give up.
    async def handler(req: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.6)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        r = await Probe(_target(interval=1, timeout=0.5, retries=5), c, backoff=0.25).run()
    assert not r.ok and r.error == "timeout" and r.attempts == 1


@pytest.fixture
async def tcp_port() -> AsyncIterator[int]:
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    yield server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()


async def test_tcp_probe(tcp_port: int) -> None:
    async with httpx.AsyncClient() as c:
        up = await Probe(
            _target(type="tcp", url=None, host="127.0.0.1", port=tcp_port, expect=["latency < 1000"]), c
        ).run()
        down = await Probe(_target(type="tcp", url=None, host="127.0.0.1", port=1, expect=["latency < 1000"]), c).run()
    assert up.ok and up.status is None
    assert not down.ok and down.error
