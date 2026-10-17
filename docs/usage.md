# Usage guide

Reference material for running and configuring `sremon`. For the overview, see the [README](../README.md).

## Break something

```bash
# take payments down for 2 minutes
curl -X POST localhost:9000/faults/payments \
     -H 'content-type: application/json' -d '{"mode": "down", "duration_s": 120}'

# add 350 ms of latency to search (detected as an anomaly, not an outage)
curl -X POST localhost:9000/faults/search \
     -H 'content-type: application/json' -d '{"mode": "latency", "latency_ms": 350, "duration_s": 300}'
```

Within about 15 seconds, `payments` opens an incident and a critical alert is logged (and sent to Slack, if `SLACK_WEBHOOK_URL` is set). The page burn-rate alert follows once the monitor has a minute of history. When the fault expires the incident resolves itself. Then:

```bash
curl localhost:8000/api/v1/incidents/1/postmortem
```

Acknowledging an incident is a write operation and needs a token:

```bash
SREMON_API_TOKEN=change-me docker compose up -d
curl -X POST localhost:8000/api/v1/incidents/1/acknowledge \
     -H 'Authorization: Bearer change-me' -H 'content-type: application/json' -d '{"by": "your-name"}'
```

## Run without Docker

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
sremon demo &                              # demo services on :9000
sremon serve -c config/demo.yaml           # monitor on :8000
```

## Configuration

```yaml
targets:
  - name: api
    url: https://api.example.com/healthz
    interval: 15s
    timeout: 3s
    retries: 2
    expect:
      - status == 200
      - latency < 500
      - body contains "ok"
    slo: { objective: 99.95, window: 30d }
    labels: { team: platform }

  - name: postgres
    type: tcp
    host: db.internal
    port: 5432
    expect: [latency < 200]

alerting:
  cooldown: 15m
  channels:
    - { type: slack, url: "${SLACK_WEBHOOK_URL:-}" }   # unset -> channel disabled
```

The config is validated at startup: duplicate names, a timeout not shorter than the interval, retention shorter than an SLO window, unknown keys and malformed conditions are all rejected with a specific message. `sremon check-config` validates a file and prints each target's error budget:

```text
$ sremon check-config -c config/sremon.yaml
config/sremon.yaml: OK, 3 targets

target              type   interval      SLO  window  error budget
website             http        30s    99.9%     30d  43m 12s
api                 http        15s   99.95%     30d  21m 36s
postgres            tcp         30s    99.9%     30d  43m 12s
```

See [`config/sremon.yaml`](../config/sremon.yaml) for a production example and [`config/demo.yaml`](../config/demo.yaml) for the demo. The demo uses 1-day SLO windows so burn-rate alerts are visible within minutes.

## API

| Method | Path | |
|---|---|---|
| GET | `/api/v1/summary` | Every target's state, SLO report, latency percentiles and anomaly score |
| GET | `/api/v1/targets/{name}/checks` | Recent check results |
| GET | `/api/v1/incidents?state=active` | Incidents with timelines |
| GET | `/api/v1/incidents/{id}/postmortem` | Markdown post-mortem draft |
| POST | `/api/v1/incidents/{id}/acknowledge` | Requires `Authorization: Bearer $SREMON_API_TOKEN` |
| GET | `/api/v1/alerts` | Alert history with delivery channels |
| GET | `/status`, `/status.json` | Public status |
| GET | `/healthz`, `/readyz` | Liveness and readiness (database reachable and first evaluation done) |
| GET | `/metrics` | Prometheus exposition |

Write endpoints are **disabled** unless `SREMON_API_TOKEN` is set. They are never left unauthenticated.

## Performance

`benchmarks/scheduler_load.py` runs the real monitor against a stub backend (20 ms responses) at a 5s interval for 30s:

| targets | checks/s | completed | p50 lag | p99 lag | skipped | CPU (one core) |
|---:|---:|---:|---:|---:|---:|---:|
| 100 | 20 | 100% | 0.9 ms | 2.1 ms | 0 | 6% |
| 500 | 100 | 100% | 0.7 ms | 1.2 ms | 0 | 24% |
| 1000 | 200 | 100% | 0.6 ms | 1.2 ms | 0 | 49% |
| 2000 | 400 | 100% | 0.4 ms | 11.7 ms | 0 | 95% |

Measured on a 2 vCPU Intel Xeon @ 2.1 GHz container. The limit is CPU in a single Python process, roughly 400 checks/s per core. Beyond that, the next step is sharding targets across several monitor processes (see [design decisions](decisions.md)).

## Limitations

- **Single node.** One process owns all targets and the SQLite database. It scales to a few thousand targets per process (see Performance), but there is no built-in sharding or high availability. Prometheus's meta-monitoring rules cover the monitor going down.
- **One vantage point.** Checks run from wherever `sremon` is deployed, so a network problem between the monitor and a target looks like an outage. Multi-region probing with quorum is the usual fix.
- **Synthetic checks only.** Availability is measured from probes, not from real user traffic.
