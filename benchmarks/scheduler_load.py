"""Load test: how many targets can one sremon process check on schedule?

Starts a stub HTTP server in a separate process (each request sleeps
``--latency-ms`` to mimic a real backend), then runs the real Monitor against
N targets for ``--duration`` seconds and reports:

* checks completed vs. expected
* scheduling lag (how late checks started), p50 / p99 / max
* skipped checks (slots missed because the monitor fell behind)
* CPU used by the monitor process

    python benchmarks/scheduler_load.py --targets 100 500 1000 --interval 5
"""

from __future__ import annotations

import argparse
import asyncio
import multiprocessing
import resource
import socket
import sqlite3
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
import uvicorn

from sremon.config import Config
from sremon.monitor import Monitor


def _stub_app(latency_s: float) -> Any:
    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        await asyncio.sleep(latency_s)
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"ok"})

    return app


def _serve(port: int, latency_s: float) -> None:
    uvicorn.run(_stub_app(latency_s), host="127.0.0.1", port=port, log_level="error", backlog=4096)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for(port: int) -> None:
    for _ in range(100):
        try:
            httpx.get(f"http://127.0.0.1:{port}/", timeout=1)
            return
        except httpx.HTTPError:
            time.sleep(0.1)
    raise RuntimeError("stub server did not start")


async def run(n: int, interval: float, duration: float, port: int, db: str) -> dict[str, float]:
    config = Config.model_validate(
        {
            "server": {"database": db, "retention": "2d", "evaluation_interval": "5s"},
            "host": {"enabled": False},
            "targets": [
                {
                    "name": f"t{i}",
                    "url": f"http://127.0.0.1:{port}/t{i}",
                    "interval": interval,
                    "timeout": min(2.0, interval / 2),
                    "retries": 0,
                    "slo": {"window": "1d"},
                }
                for i in range(n)
            ],
        }
    )
    lags: list[float] = []
    monitor = Monitor(config)
    original = monitor.metrics.probe_lag.observe
    monitor.metrics.probe_lag.observe = lambda v: (lags.append(v), original(v))[1]  # type: ignore[method-assign]

    cpu0 = resource.getrusage(resource.RUSAGE_SELF)
    await monitor.start()
    await asyncio.sleep(duration)
    await monitor.stop()
    cpu1 = resource.getrusage(resource.RUSAGE_SELF)

    with sqlite3.connect(db) as conn:
        checks = conn.execute("SELECT COUNT(*) FROM checks").fetchone()[0]
        ok = conn.execute("SELECT COUNT(*) FROM checks WHERE ok = 1").fetchone()[0]
    skipped = sum(
        s.value for m in monitor.metrics.probe_skipped.collect() for s in m.samples if s.name.endswith("_total")
    )
    lags.sort()
    cpu = (cpu1.ru_utime - cpu0.ru_utime) + (cpu1.ru_stime - cpu0.ru_stime)
    return {
        "targets": n,
        "expected": n * duration / interval,
        "checks": checks,
        "ok_pct": 100 * ok / checks if checks else 0,
        "lag_p50_ms": 1000 * statistics.median(lags),
        "lag_p99_ms": 1000 * lags[int(len(lags) * 0.99) - 1],
        "lag_max_ms": 1000 * lags[-1],
        "skipped": skipped,
        "cpu_pct": 100 * cpu / duration,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--targets", type=int, nargs="+", default=[100, 500, 1000])
    parser.add_argument("--interval", type=float, default=5)
    parser.add_argument("--duration", type=float, default=30)
    parser.add_argument("--latency-ms", type=float, default=20)
    args = parser.parse_args()

    port = _free_port()
    server = multiprocessing.Process(target=_serve, args=(port, args.latency_ms / 1000), daemon=True)
    server.start()
    _wait_for(port)

    print(f"interval {args.interval:g}s, duration {args.duration:g}s, backend latency {args.latency_ms:g} ms\n")
    header = f"{'targets':>8} {'checks/s':>9} {'done':>7} {'ok %':>6} {'lag p50':>8} {'lag p99':>8} "
    print(header + f"{'lag max':>8} {'skipped':>8} {'cpu':>6}")
    try:
        for n in args.targets:
            with tempfile.TemporaryDirectory() as tmp:
                r = asyncio.run(run(n, args.interval, args.duration, port, str(Path(tmp) / "bench.db")))
            print(
                f"{n:>8} {r['checks'] / args.duration:>9.0f} {r['checks'] / r['expected']:>7.0%} "
                f"{r['ok_pct']:>6.1f} {r['lag_p50_ms']:>6.1f}ms {r['lag_p99_ms']:>6.1f}ms "
                f"{r['lag_max_ms']:>6.0f}ms {r['skipped']:>8.0f} {r['cpu_pct']:>5.0f}%"
            )
    finally:
        server.terminate()


if __name__ == "__main__":
    main()
