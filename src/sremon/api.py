"""HTTP API.

Read endpoints are open. Write endpoints (acknowledging incidents) require a
bearer token from ``SREMON_API_TOKEN``; if the variable is unset, writes are
disabled entirely rather than left unauthenticated.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

from . import __version__, postmortem, statuspage
from .config import Config
from .monitor import Monitor

STATUS_BUCKETS = 90


class AckRequest(BaseModel):
    by: str = Field("api", max_length=64)


def require_token(authorization: Annotated[str | None, Header()] = None) -> None:
    expected = os.environ.get("SREMON_API_TOKEN")
    if not expected:
        raise HTTPException(403, "write API disabled: set SREMON_API_TOKEN to enable it")
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not secrets.compare_digest(token, expected):
        raise HTTPException(401, "invalid or missing bearer token", headers={"WWW-Authenticate": "Bearer"})


def create_app(
    config: Config,
    monitor: Monitor | None = None,
    run_loops: bool = True,
    client: httpx.AsyncClient | None = None,
) -> FastAPI:
    mon = monitor or Monitor(config)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await mon.start(client=client, run_loops=run_loops)
        try:
            yield
        finally:
            await mon.stop()

    app = FastAPI(
        title="sremon",
        version=__version__,
        description="Service monitoring with SLO error budgets, burn-rate alerting and incident tracking.",
        lifespan=lifespan,
    )
    app.state.monitor = mon

    def target_or_404(name: str) -> str:
        if name not in mon.state:
            raise HTTPException(404, f"unknown target {name!r}")
        return name

    # ----------------------------------------------------------------- probes
    @app.get("/healthz", tags=["ops"], summary="Liveness probe")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", tags=["ops"], summary="Readiness probe")
    async def readyz() -> JSONResponse:
        db_ok = await asyncio.to_thread(mon.store.ping)
        ready = db_ok and mon.ready
        body = {"ready": ready, "database": db_ok, "evaluated": mon.ready}
        return JSONResponse(body, status_code=200 if ready else 503)

    @app.get("/metrics", tags=["ops"], summary="Prometheus metrics")
    async def metrics() -> Response:
        return Response(mon.metrics.render(), media_type="text/plain; version=0.0.4; charset=utf-8")

    # -------------------------------------------------------------------- read
    @app.get("/api/v1/summary", tags=["monitoring"])
    async def summary() -> dict[str, Any]:
        return mon.summary()

    @app.get("/api/v1/targets/{name}/checks", tags=["monitoring"])
    async def checks(name: str, limit: Annotated[int, Query(ge=1, le=1000)] = 100) -> list[dict[str, Any]]:
        return await asyncio.to_thread(mon.store.recent_checks, target_or_404(name), limit)

    @app.get("/api/v1/incidents", tags=["incidents"])
    async def incidents(
        state: Literal["active", "open", "acknowledged", "resolved"] | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(mon.store.list_incidents, state, limit)

    @app.get("/api/v1/incidents/{incident_id}", tags=["incidents"])
    async def incident(incident_id: int) -> dict[str, Any]:
        found = await asyncio.to_thread(mon.store.get_incident, incident_id)
        if not found:
            raise HTTPException(404, "incident not found")
        return found

    @app.get(
        "/api/v1/incidents/{incident_id}/postmortem",
        tags=["incidents"],
        response_class=PlainTextResponse,
        summary="Markdown post-mortem draft",
    )
    async def incident_postmortem(incident_id: int) -> str:
        found = await asyncio.to_thread(mon.store.get_incident, incident_id)
        if not found:
            raise HTTPException(404, "incident not found")
        checks = await asyncio.to_thread(mon.store.recent_checks, found["target"], 5000)
        return postmortem.render(found, checks)

    @app.get("/api/v1/alerts", tags=["incidents"])
    async def alerts(limit: Annotated[int, Query(ge=1, le=500)] = 50) -> list[dict[str, Any]]:
        return await asyncio.to_thread(mon.store.recent_alerts, limit)

    # ------------------------------------------------------------------- write
    @app.post(
        "/api/v1/incidents/{incident_id}/acknowledge",
        tags=["incidents"],
        dependencies=[Depends(require_token)],
    )
    async def acknowledge(incident_id: int, body: AckRequest | None = None) -> dict[str, Any]:
        by = body.by if body else "api"
        if not await asyncio.to_thread(mon.store.acknowledge_incident, incident_id, by):
            raise HTTPException(409, "incident is not open")
        await mon.refresh_incidents()
        return {"acknowledged": incident_id, "by": by}

    # ------------------------------------------------------------- status page
    def _bucket_shape() -> tuple[float, str]:
        shortest = min(t.slo.window for t in config.targets)
        bucket = max(60.0, shortest / STATUS_BUCKETS)
        return bucket, _human(bucket * STATUS_BUCKETS)

    async def _buckets() -> dict[str, list[float | None]]:
        bucket, _ = _bucket_shape()
        since = time.time() - bucket * STATUS_BUCKETS
        return {
            name: await asyncio.to_thread(mon.store.availability_buckets, name, since, bucket, STATUS_BUCKETS)
            for name in mon.state
        }

    @app.get("/status", response_class=HTMLResponse, include_in_schema=False)
    async def status_page() -> str:
        recent = await asyncio.to_thread(mon.store.list_incidents, None, 10)
        return statuspage.render(mon.summary(), await _buckets(), _bucket_shape()[1], recent)

    @app.get("/status.json", tags=["monitoring"], summary="Public status for embedding")
    async def status_json() -> dict[str, Any]:
        s = mon.summary()
        return {
            "status": s["status"],
            "targets": [{"name": t["name"], "up": t["up"]} for t in s["targets"]],
        }

    return app


def _human(seconds: float) -> str:
    if seconds >= 2 * 86400:
        return f"{seconds / 86400:g} days"
    if seconds >= 2 * 3600:
        return f"{seconds / 3600:g} hours"
    return f"{seconds / 60:g} minutes"
