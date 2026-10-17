"""Alert routing.

Alerts are put on an in-memory queue and delivered by a background task, so
a slow or unreachable Slack webhook never delays health checks.

Every alert has a de-duplication key such as ``slo:payments:page``. The same
key is not re-sent within the cooldown period. Last-sent times are stored in
SQLite and reloaded at startup, so restarting the service does not re-send
alerts that already went out.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from .config import AlertingConfig, ChannelConfig
from .store import Store

log = logging.getLogger(__name__)

Severity = Literal["critical", "warning", "info"]
_ICON = {"critical": "\U0001f534", "warning": "\U0001f7e0", "info": "\U0001f7e2"}


@dataclass(frozen=True)
class Alert:
    key: str
    severity: Severity
    message: str
    target: str | None = None
    timestamp: float = field(default_factory=time.time)


def render_payload(channel: ChannelConfig, alert: Alert) -> dict[str, Any]:
    text = f"{_ICON[alert.severity]} [{alert.severity.upper()}] {alert.message}"
    if channel.type == "slack":
        return {"text": text}
    if channel.type == "discord":
        return {"content": text}
    return {
        "key": alert.key,
        "severity": alert.severity,
        "target": alert.target,
        "message": alert.message,
        "timestamp": alert.timestamp,
    }


class AlertRouter:
    def __init__(self, store: Store, config: AlertingConfig, client: httpx.AsyncClient) -> None:
        self._store = store
        self._cfg = config
        self._client = client
        self._queue: asyncio.Queue[Alert] = asyncio.Queue(maxsize=1000)
        self._last_sent: dict[str, float] = {}
        self._worker: asyncio.Task[None] | None = None

    async def start(self) -> None:
        since = time.time() - self._cfg.cooldown
        self._last_sent = await asyncio.to_thread(self._store.last_alert_times, since)
        self._worker = asyncio.create_task(self._run(), name="alert-router")

    async def stop(self) -> None:
        if self._worker:
            await self.flush()
            self._worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker

    async def flush(self, timeout: float = 5.0) -> None:
        """Wait until queued alerts have been delivered (bounded by `timeout`)."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._queue.join(), timeout)

    def submit(self, alert: Alert, *, bypass_cooldown: bool = False) -> bool:
        """Queue an alert. Returns False if it was suppressed by the cooldown."""
        last = self._last_sent.get(alert.key)
        if not bypass_cooldown and last is not None and alert.timestamp - last < self._cfg.cooldown:
            return False
        self._last_sent[alert.key] = alert.timestamp
        try:
            self._queue.put_nowait(alert)
        except asyncio.QueueFull:
            log.error("alert queue full, dropping alert %s", alert.key)
            return False
        return True

    def clear(self, key: str) -> None:
        """Forget the cooldown for a key once its condition has recovered."""
        self._last_sent.pop(key, None)

    async def _run(self) -> None:
        while True:
            alert = await self._queue.get()
            try:
                await self._deliver(alert)
            except Exception:
                log.exception("failed to deliver alert %s", alert.key)
            finally:
                self._queue.task_done()

    async def _deliver(self, alert: Alert) -> None:
        log.warning("alert [%s] %s", alert.severity, alert.message, extra={"alert_key": alert.key})
        delivered = ["log"]
        for channel in self._cfg.active_channels:
            if await self._post(channel, alert):
                delivered.append(channel.type)
        await asyncio.to_thread(
            self._store.record_alert,
            alert.key,
            alert.severity,
            alert.target,
            alert.message,
            delivered,
            alert.timestamp,
        )

    async def _post(self, channel: ChannelConfig, alert: Alert, attempts: int = 2) -> bool:
        for attempt in range(1, attempts + 1):
            try:
                r = await self._client.post(channel.url, json=render_payload(channel, alert), timeout=5)
                if r.is_success:
                    return True
                log.error("%s webhook returned HTTP %s", channel.type, r.status_code)
            except httpx.HTTPError as exc:
                log.error("%s webhook failed (attempt %d): %s", channel.type, attempt, exc)
            if attempt < attempts:
                await asyncio.sleep(1)
        return False
