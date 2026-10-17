"""Command-line entry point: ``sremon serve | check-config | tui | demo``."""

from __future__ import annotations

import argparse
import contextlib
import os
import sys

from pydantic import ValidationError

from . import __version__
from .config import load_config


def _fmt_seconds(s: float) -> str:
    minutes, secs = divmod(round(s), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m {secs:02d}s" if hours else f"{minutes}m {secs:02d}s"


def cmd_check_config(path: str) -> int:
    try:
        cfg = load_config(path)
    except (ValidationError, ValueError, OSError) as exc:
        print(f"invalid config {path}:\n{exc}", file=sys.stderr)
        return 1
    print(f"{path}: OK, {len(cfg.targets)} targets\n")
    print(f"{'target':<20}{'type':<6}{'interval':>9}{'SLO':>9}{'window':>8}  error budget")
    for t in cfg.targets:
        print(
            f"{t.name:<20}{t.type:<6}{t.interval:>8g}s{t.slo.objective:>8g}%{t.slo.window / 86400:>7g}d"
            f"  {_fmt_seconds(t.slo.error_budget_seconds)}"
        )
    channels = ", ".join(c.type for c in cfg.alerting.active_channels) or "log only"
    print(f"\nalert channels: {channels}")
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="sremon", description="SLO-based service monitoring")
    parser.add_argument("--version", action="version", version=f"sremon {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    default_config = os.environ.get("SREMON_CONFIG", "config/sremon.yaml")

    serve = sub.add_parser("serve", help="run the monitor and its HTTP API")
    serve.add_argument("-c", "--config", default=default_config)
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8000)

    check = sub.add_parser("check-config", help="validate a config file and print SLO budgets")
    check.add_argument("-c", "--config", default=default_config)

    tui = sub.add_parser("tui", help="terminal dashboard for a running monitor")
    tui.add_argument("--url", default="http://localhost:8000")
    tui.add_argument("--refresh", type=float, default=2.0)

    demo = sub.add_parser("demo", help="run the demo upstream services with fault injection")
    demo.add_argument("--host", default="0.0.0.0")
    demo.add_argument("--port", type=int, default=9000)

    args = parser.parse_args(argv)

    if args.command == "check-config":
        sys.exit(cmd_check_config(args.config))

    if args.command == "tui":
        from . import tui as tui_mod

        with contextlib.suppress(KeyboardInterrupt):
            tui_mod.run(args.url, args.refresh)
        return

    import uvicorn

    from . import logs

    if args.command == "demo":
        from .demo import create_demo_app

        logs.configure(os.environ.get("SREMON_LOG_FORMAT", "text"))
        uvicorn.run(create_demo_app(), host=args.host, port=args.port, log_config=None)
        return

    try:
        cfg = load_config(args.config)
    except (ValidationError, ValueError, OSError) as exc:
        print(f"invalid config {args.config}:\n{exc}", file=sys.stderr)
        sys.exit(1)

    from .api import create_app

    logs.configure(os.environ.get("SREMON_LOG_FORMAT", cfg.server.log_format))
    uvicorn.run(create_app(cfg), host=args.host, port=args.port, log_config=None)
