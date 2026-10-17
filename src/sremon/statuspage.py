"""Server-rendered public status page.

Deliberately static: no JavaScript, no external assets, auto-refresh via a
meta tag. It must keep working when everything else is on fire, and it is
safe to expose publicly because it only shows target names and uptime.
"""

from __future__ import annotations

from datetime import UTC, datetime
from html import escape
from typing import Any

_HEADLINE = {
    "operational": ("All systems operational", "ok"),
    "degraded": ("Partial outage", "warn"),
    "major_outage": ("Major outage", "bad"),
    "pending": ("Collecting data", "none"),
}

_CSS = """
:root{--bg:#f6f7f9;--card:#fff;--line:#e3e6ea;--text:#1d2430;--muted:#667085;
--ok:#1a7f37;--warn:#bf8700;--bad:#cf222e;--none:#d0d7de}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--card:#161b22;--line:#30363d;
--text:#e6edf3;--muted:#8b949e;--none:#30363d}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
main{max-width:760px;margin:0 auto;padding:40px 16px}
h1{font-size:22px;margin:0 0 20px}h2{font-size:16px;margin:32px 0 12px}
.banner{border-radius:8px;padding:16px 20px;color:#fff;font-weight:600;margin-bottom:24px}
.banner.ok{background:var(--ok)}.banner.warn{background:var(--warn)}
.banner.bad{background:var(--bad)}.banner.none{background:var(--muted)}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px}
.row{padding:14px 20px;border-bottom:1px solid var(--line)}.row:last-child{border-bottom:0}
.head{display:flex;justify-content:space-between;gap:12px;margin-bottom:8px}
.state{font-size:13px;font-weight:600}.state.ok{color:var(--ok)}.state.bad{color:var(--bad)}
.state.none{color:var(--muted)}
.bars{display:flex;gap:2px;height:26px}.bars i{flex:1;border-radius:2px;background:var(--none)}
.bars i.ok{background:var(--ok)}.bars i.warn{background:var(--warn)}.bars i.bad{background:var(--bad)}
.meta{display:flex;justify-content:space-between;color:var(--muted);font-size:12px;margin-top:6px}
small{color:var(--muted);display:block}footer{color:var(--muted);font-size:12px;margin-top:28px}
"""


def _bar_class(pct: float | None) -> str:
    if pct is None:
        return ""
    return "ok" if pct >= 99.9 else "warn" if pct >= 99 else "bad"


def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).strftime("%d %b %H:%M UTC")


def render(
    summary: dict[str, Any],
    buckets: dict[str, list[float | None]],
    bucket_label: str,
    incidents: list[dict[str, Any]],
) -> str:
    headline, tone = _HEADLINE.get(summary["status"], _HEADLINE["pending"])
    rows = []
    for t in summary["targets"]:
        b = buckets.get(t["name"], [])
        known = [x for x in b if x is not None]
        uptime = f"{sum(known) / len(known):.2f}% uptime" if known else "no data yet"
        state = ("Pending", "none") if t["up"] is None else ("Operational", "ok") if t["up"] else ("Outage", "bad")
        bars = "".join(f'<i class="{_bar_class(x)}" title="{"no data" if x is None else f"{x:.2f}%"}"></i>' for x in b)
        rows.append(
            f'<div class="row"><div class="head"><b>{escape(t["name"])}</b>'
            f'<span class="state {state[1]}">{state[0]}</span></div>'
            f'<div class="bars">{bars}</div>'
            f'<div class="meta"><span>{escape(bucket_label)} ago</span>'
            f"<span>{uptime}</span><span>now</span></div></div>"
        )
    if incidents:
        inc_rows = "".join(
            f'<div class="row"><b>{escape(i["title"])}</b><small>'
            f"{'Resolved' if i['state'] == 'resolved' else 'Investigating'} &middot; "
            f"started {_when(i['opened_at'])} &middot; {round(i['duration_s'] / 60, 1)} min</small></div>"
            for i in incidents
        )
    else:
        inc_rows = '<div class="row"><small>No incidents reported.</small></div>'

    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta http-equiv="refresh" content="30"><title>Service status</title>'
        f"<style>{_CSS}</style></head><body><main><h1>Service status</h1>"
        f'<div class="banner {tone}">{headline}</div>'
        f'<div class="card">{"".join(rows)}</div>'
        f'<h2>Recent incidents</h2><div class="card">{inc_rows}</div>'
        "<footer>Refreshes every 30 seconds.</footer></main></body></html>"
    )
