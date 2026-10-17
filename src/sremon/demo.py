"""Demo upstream services with fault injection.

Runs as a separate process (``sremon demo``) so the monitor watches a real
network endpoint instead of itself. Three fake services are exposed at
``/<service>/health``. Faults are injected through ``POST /faults/<service>``
and expire automatically, the same safety rule real chaos tools use: an
experiment someone forgets about must not become a permanent outage.

    curl -X POST localhost:9000/faults/payments \\
         -H 'content-type: application/json' \\
         -d '{"mode": "errors", "error_rate": 0.5, "duration_s": 300}'
"""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

Mode = Literal["latency", "errors", "down"]


class FaultRequest(BaseModel):
    mode: Mode
    duration_s: float = Field(300, gt=0, le=3600)
    latency_ms: float = Field(800, ge=0, le=30_000)
    error_rate: float = Field(0.5, ge=0, le=1)


@dataclass
class Fault:
    mode: Mode
    expires_at: float
    latency_ms: float
    error_rate: float


@dataclass
class Service:
    name: str
    base_latency_ms: float
    fault: Fault | None = None

    def active_fault(self) -> Fault | None:
        if self.fault and time.time() >= self.fault.expires_at:
            self.fault = None
        return self.fault


def create_demo_app(seed: int | None = None) -> FastAPI:
    rng = random.Random(seed)
    services = {
        "payments": Service("payments", 45),
        "auth": Service("auth", 15),
        "search": Service("search", 90),
    }
    app = FastAPI(title="sremon demo services", version="1.0")

    def get(name: str) -> Service:
        if name not in services:
            raise HTTPException(404, f"unknown service {name!r}")
        return services[name]

    @app.get("/{name}/health")
    async def health(name: str) -> JSONResponse:
        svc = get(name)
        fault = svc.active_fault()
        latency = svc.base_latency_ms * rng.uniform(0.8, 1.25)
        if fault and fault.mode == "latency":
            latency += fault.latency_ms
        await asyncio.sleep(latency / 1000)
        if fault and fault.mode == "down":
            return JSONResponse({"status": "unavailable"}, status_code=503)
        if fault and fault.mode == "errors" and rng.random() < fault.error_rate:
            return JSONResponse({"status": "error"}, status_code=500)
        return JSONResponse({"status": "ok", "service": name})

    @app.get("/faults")
    async def faults() -> dict[str, dict[str, object] | None]:
        out: dict[str, dict[str, object] | None] = {}
        for name, svc in services.items():
            f = svc.active_fault()
            out[name] = (
                None
                if f is None
                else {
                    "mode": f.mode,
                    "expires_in_s": round(f.expires_at - time.time()),
                    "latency_ms": f.latency_ms,
                    "error_rate": f.error_rate,
                }
            )
        return out

    @app.post("/faults/{name}")
    async def inject(name: str, req: FaultRequest) -> dict[str, object]:
        svc = get(name)
        svc.fault = Fault(req.mode, time.time() + req.duration_s, req.latency_ms, req.error_rate)
        return {"service": name, "mode": req.mode, "expires_in_s": req.duration_s}

    @app.delete("/faults/{name}")
    async def clear(name: str) -> dict[str, str]:
        get(name).fault = None
        return {"service": name, "mode": "healthy"}

    return app
