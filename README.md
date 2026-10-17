# sremon

**Service monitoring built on SLOs and error budgets, not raw up/down checks.**

[![CI](https://github.com/Charulpareek/sre-monitoring-system/actions/workflows/ci.yml/badge.svg)](https://github.com/Charulpareek/sre-monitoring-system/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)
![License](https://img.shields.io/badge/license-MIT-green)

![Terminal dashboard during a simulated outage](docs/images/tui.png)

## What it does

`sremon` probes HTTP and TCP services and tracks each one against an availability target (for example 99.9% over 30 days). It alerts only when the error budget is burning fast enough to matter, so brief blips stay quiet and real outages page within minutes. It then runs the incident for you: open, acknowledge, resolve, and a post-mortem draft.

- **SLO error budgets and burn-rate alerts.** Multi-window method from the Google SRE Workbook.
- **Incident lifecycle.** Automatic open and resolve, MTTA/MTTR, Markdown post-mortem.
- **Latency anomaly detection.** Catches slowdowns that never fail a check.
- **Alerting.** Slack, Discord or webhook, with de-duplication and cooldowns.
- **Observability.** Prometheus metrics, Grafana dashboard, public status page, JSON API, terminal UI.
- **Monitors itself.** Prometheus rules fire if `sremon` stops working.

## Try it

Requires Docker.

```bash
git clone https://github.com/Charulpareek/sre-monitoring-system.git
cd sre-monitoring-system
docker compose up --build
```

Open the status page at http://localhost:8000/status and Grafana at http://localhost:3000. Then break something:

```bash
curl -X POST localhost:9000/faults/payments \
     -H 'content-type: application/json' -d '{"mode": "down", "duration_s": 120}'
```

Within about 15 seconds an incident opens and a critical alert fires. When the fault expires it resolves itself, and a post-mortem is available at `/api/v1/incidents/1/postmortem`.

## Engineering highlights

| | |
|---|---|
| **Tests** | 62 tests, 94% coverage, end-to-end outage scenario with no network or sleeps |
| **Quality gates** | `ruff`, strict `mypy`, CI on Python 3.11 to 3.13, Docker smoke test that injects a real fault |
| **Performance** | About 400 checks/s on one core, p99 schedule lag under 12 ms at 2,000 targets |
| **Security** | Write endpoints disabled without a token, no `eval()` in check conditions, non-root read-only containers |
| **Design** | Documented trade-offs and alternatives in [`docs/decisions.md`](docs/decisions.md) |

## Stack

Python 3.11+, asyncio, FastAPI, httpx, pydantic, SQLite, Prometheus, Grafana, Docker, GitHub Actions.

## Architecture

One asyncio process: a probe loop per target feeds a result pipeline (storage, anomaly detection, incident tracking), an evaluation loop computes SLOs and burn rates, and a queue delivers alerts without blocking checks.

```
targets <- probes -> result pipeline -> SQLite
                          |-> anomaly detector --\
                          |-> incident tracker ---+-> alert queue -> Slack / Discord / webhook
          evaluation loop -> SLO + burn rate -----/
          API, status page, TUI, /metrics <- in-memory read model
```

## Documentation

- [Usage guide](docs/usage.md): configuration, API reference, benchmarks, limitations
- [Architecture](docs/architecture.md): components, data flow, failure modes
- [Design decisions](docs/decisions.md): trade-offs and alternatives
- [Runbook](docs/runbook.md): what to do when each alert fires

## Development

```bash
pip install -e ".[dev]"
pytest --cov && ruff check . && mypy
```

## License

[MIT](LICENSE)
