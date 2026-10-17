"""HTTP and TCP probes.

A probe makes up to ``retries + 1`` attempts with exponential backoff
(0.25s, 0.5s, 1s, ...). All attempts share one deadline equal to the
target's check interval, so a dead target can never push its own schedule
back: if the next retry would not finish in time, the probe gives up.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass, field

import httpx

from .conditions import Condition, ProbeObservation
from .config import TargetConfig

MAX_BODY_BYTES = 64 * 1024


@dataclass(frozen=True)
class ProbeResult:
    target: str
    ok: bool
    latency_ms: float
    status: int | None = None
    error: str | None = None
    attempts: int = 1
    timestamp: float = field(default_factory=time.time)


class Probe:
    def __init__(self, target: TargetConfig, client: httpx.AsyncClient, backoff: float = 0.25):
        self.target = target
        self._client = client
        self._backoff = backoff
        self._conditions: list[Condition] = target.conditions
        self._needs_body = any(c.needs_body for c in self._conditions)

    async def run(self) -> ProbeResult:
        t = self.target
        deadline = time.monotonic() + t.interval
        started = time.time()
        attempt = 0
        while True:
            attempt += 1
            ok, latency, status, error = await self._attempt()
            if ok:
                break
            delay = self._backoff * 2 ** (attempt - 1)
            remaining = deadline - time.monotonic()
            if attempt > t.retries or remaining < delay + t.timeout:
                break
            await asyncio.sleep(delay)
        return ProbeResult(t.name, ok, round(latency, 2), status, error, attempt, started)

    async def _attempt(self) -> tuple[bool, float, int | None, str | None]:
        if self.target.type == "tcp":
            return await self._tcp()
        return await self._http()

    async def _http(self) -> tuple[bool, float, int | None, str | None]:
        t = self.target
        assert t.url is not None
        start = time.perf_counter()
        try:
            # httpx timeouts apply per phase (connect, each read). asyncio.timeout caps the
            # whole attempt, so a server that trickles bytes cannot hold a probe forever.
            async with (
                asyncio.timeout(t.timeout),
                self._client.stream(t.method, t.url, headers=t.headers, timeout=t.timeout) as r,
            ):
                body = ""
                if self._needs_body:
                    raw = bytearray()
                    async for chunk in r.aiter_bytes():
                        raw += chunk
                        if len(raw) >= MAX_BODY_BYTES:
                            break
                    body = raw[:MAX_BODY_BYTES].decode(r.encoding or "utf-8", errors="replace")
                latency = (time.perf_counter() - start) * 1000
                status = r.status_code
        except (TimeoutError, httpx.TimeoutException):
            return False, (time.perf_counter() - start) * 1000, None, "timeout"
        except httpx.HTTPError as exc:
            return False, (time.perf_counter() - start) * 1000, None, f"{type(exc).__name__}"
        return self._evaluate(ProbeObservation(status, latency, body))

    async def _tcp(self) -> tuple[bool, float, int | None, str | None]:
        t = self.target
        assert t.host is not None and t.port is not None
        start = time.perf_counter()
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(t.host, t.port), t.timeout)
        except TimeoutError:
            return False, (time.perf_counter() - start) * 1000, None, "timeout"
        except OSError as exc:
            return False, (time.perf_counter() - start) * 1000, None, exc.strerror or type(exc).__name__
        latency = (time.perf_counter() - start) * 1000
        writer.close()
        with contextlib.suppress(OSError):  # the connection already proved the port is open
            await writer.wait_closed()
        return self._evaluate(ProbeObservation(None, latency))

    def _evaluate(self, obs: ProbeObservation) -> tuple[bool, float, int | None, str | None]:
        failed = [c.source for c in self._conditions if not c.check(obs)]
        error = f"failed: {', '.join(failed)}" if failed else None
        return not failed, obs.latency_ms, obs.status, error
