"""Terminal dashboard. A thin client of the HTTP API, so it can watch a monitor running anywhere."""

from __future__ import annotations

import time
from typing import Any

import httpx
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

_STATUS_STYLE = {"operational": "green", "degraded": "yellow", "major_outage": "red", "pending": "dim"}


def _fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    if seconds < 90:
        return f"{seconds:.0f}s"
    if seconds < 5400:
        return f"{seconds / 60:.1f}m"
    return f"{seconds / 3600:.1f}h"


def _budget(slo: dict[str, Any] | None) -> Text:
    if not slo:
        return Text("-", style="dim")
    left = slo["budget_remaining"]
    style = "green" if left > 0.5 else "yellow" if left > 0 else "bold red"
    return Text(f"{left:.1%}", style=style)


def render(summary: dict[str, Any], alerts: list[dict[str, Any]]) -> Group:
    status = summary["status"]
    inc = summary["incidents"]
    host = summary.get("host") or {}
    header = Table.grid(expand=True, padding=(0, 2))
    for _ in range(4):
        header.add_column()
    header.add_row(
        Text(status.replace("_", " ").upper(), style=f"bold {_STATUS_STYLE.get(status, 'white')}"),
        f"active incidents [bold]{inc['open']}[/]   total {inc['total']}",
        f"MTTA {_fmt_duration(inc['mtta_s'])}   MTTR {_fmt_duration(inc['mttr_s'])}",
        f"host cpu {host.get('cpu_percent', 0):.0f}%  mem {host.get('memory_percent', 0):.0f}%",
    )

    table = Table(expand=True, header_style="bold", box=None, pad_edge=False)
    for col, justify in (
        ("target", "left"),
        ("state", "left"),
        ("latency", "right"),
        ("p95 1h", "right"),
        ("availability", "right"),
        ("SLO", "right"),
        ("budget left", "right"),
        ("page burn s/l", "right"),
        ("z", "right"),
        ("detail", "left"),
    ):
        table.add_column(col, justify=justify)  # type: ignore[arg-type]

    for t in summary["targets"]:
        last, slo, an = t["last_check"], t["slo"], t["anomaly"]
        state = (
            Text("…", style="dim")
            if t["up"] is None
            else (Text("UP", style="green") if t["up"] else Text("DOWN", style="bold red"))
        )
        if t["active_incident"]:
            state.append(f" #{t['active_incident']}", style="red")
        page = next((b for b in (slo or {}).get("burn", []) if b["severity"] == "page"), None)
        if page:
            burn = Text(f"{page['short_rate']:.1f} / {page['long_rate']:.1f}", style="red" if page["firing"] else "")
        else:
            burn = Text("-", style="dim")
        z = Text(f"{an['z']:.1f}", style="red" if an["anomalous"] else "dim") if an else Text("-", style="dim")
        table.add_row(
            t["name"],
            state,
            f"{last['latency_ms']:.0f} ms" if last else "-",
            f"{t['latency_1h_ms'].get('p95')} ms" if t["latency_1h_ms"].get("p95") is not None else "-",
            f"{slo['availability']:.3f}%" if slo and slo["availability"] is not None else "-",
            f"{slo['objective']}%" if slo else "-",
            _budget(slo),
            burn,
            z,
            Text((last or {}).get("error") or "", style="red", overflow="ellipsis", no_wrap=True),
        )

    feed = Table.grid(padding=(0, 1))
    for a in alerts[:6]:
        style = {"critical": "red", "warning": "yellow"}.get(a["severity"], "green")
        feed.add_row(
            Text(time.strftime("%H:%M:%S", time.localtime(a["ts"])), style="dim"),
            Text(a["severity"].upper(), style=style),
            a["message"],
        )
    return Group(
        Panel(header, title=f"sremon {summary['version']}", border_style="dim"),
        table,
        Panel(feed if alerts else Text("no alerts", style="dim"), title="recent alerts", border_style="dim"),
    )


def run(url: str, refresh: float = 2.0) -> None:
    console = Console()
    with httpx.Client(base_url=url, timeout=5) as client, Live(console=console, screen=True) as live:
        while True:
            try:
                summary = client.get("/api/v1/summary").raise_for_status().json()
                alerts = client.get("/api/v1/alerts", params={"limit": 6}).raise_for_status().json()
                live.update(render(summary, alerts))
            except httpx.HTTPError as exc:
                live.update(Panel(f"cannot reach {url}: {exc}", border_style="red"))
            time.sleep(refresh)
