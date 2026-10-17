# Architecture

## Overview

```mermaid
flowchart LR
    subgraph sremon["sremon (one process, one asyncio event loop)"]
        direction LR
        P1["probe loop: payments"] --> H["handle_result"]
        P2["probe loop: auth"] --> H
        P3["probe loop: ..."] --> H
        H --> DB[("SQLite")]
        H --> AN["anomaly detector"]
        H --> INC["incident tracker"]
        EV["evaluation loop (every 15s)"] --> DB
        EV --> SLO["SLO + burn-rate rules"]
        AN --> Q["alert queue"]
        INC --> Q
        SLO --> Q
        Q --> W["alert worker"]
        EV --> RM["in-memory read model"]
        API["FastAPI"] --> RM
        API --> DB
    end
    T1["targets (HTTP/TCP)"] <-- probes --- P1
    W --> SL["Slack / Discord / webhook"]
    PR["Prometheus"] -- scrape /metrics --> API
    PR --> GF["Grafana"]
    U["TUI / status page / curl"] --> API
```

## Components

| Module | Responsibility |
|---|---|
| `config` | Parses and validates YAML. Durations (`30s`, `30d`), environment expansion (`${VAR:-default}`), and cross-field rules such as retention ≥ SLO window. |
| `probes` | Runs one check: up to `retries + 1` attempts with exponential backoff, all inside a deadline of one interval. Returns a `ProbeResult` and never raises for target failures. |
| `monitor` | Owns the event loop tasks, wires the components together, and maintains the read model the API serves. |
| `store` | All SQL. Synchronous methods called through `asyncio.to_thread`. Schema migrations tracked with `PRAGMA user_version`. |
| `slo` | Pure functions over window aggregates: availability, budget, burn rates, rule evaluation. |
| `anomaly` | One `EWMADetector` per target. O(1) memory. |
| `incidents` | Consecutive-result state machine. Rebuilds its streaks from the database at startup. |
| `alerting` | Bounded queue plus a worker task. De-duplication keys and cooldowns, with last-sent times persisted. |
| `api` | HTTP surface. Reads come from the read model; incident and history endpoints query SQLite. |

## Data flow for one check

1. The target's probe loop wakes at its scheduled time (`next_run`). Start offsets are spread evenly across the interval so targets do not all fire together.
2. `Probe.run()` makes attempts until one succeeds, retries are exhausted, or another attempt would not fit before the deadline.
3. `handle_result()`:
   - writes the result to SQLite with `weight_s = interval` (the service time this check represents)
   - updates Prometheus counters and histograms
   - feeds successful latencies to the anomaly detector and queues a warning when anomalous
   - passes the result to the incident tracker, which may open or resolve an incident and queue an alert
4. The loop advances `next_run` by one interval. If the check overran, missed slots are skipped and counted in `sremon_probe_skipped_total`.

Separately, every `evaluation_interval` the evaluation loop computes each target's SLO report from SQL aggregates, raises or clears burn-rate alerts, samples host resources, prunes data older than `retention`, and records `sremon_last_evaluation_timestamp_seconds`.

## Concurrency model

Everything runs on one asyncio event loop. Network I/O is non-blocking (httpx, asyncio streams). SQLite calls are blocking, so they run on the default thread pool via `asyncio.to_thread`, behind a single lock in `Store`. Writes for one target are naturally serialised because each target has exactly one loop.

Slow consumers are kept out of the hot path:

- Alert delivery is a queue plus a worker, so a slow webhook never delays checks.
- Dashboard polling reads an in-memory snapshot, not the database.

## Data model

| Table | Purpose | Key index |
|---|---|---|
| `checks` | One row per check: `ok`, latency, status, error, attempts, `weight_s` | `(target, ts)` |
| `incidents` | State (`open`, `acknowledged`, `resolved`), timestamps, JSON timeline | `(target, state)` |
| `alerts` | Every emitted alert with its de-duplication key and delivery channels | `(dedup_key, ts)` |

Each SLO evaluation is a handful of indexed range aggregates per target (`SUM(weight_s)`, `SUM(bad weight)`). Percentiles use `ORDER BY latency_ms LIMIT 1 OFFSET k`, so no rows are loaded into Python.

## Failure modes

| Failure | Behaviour |
|---|---|
| Target hangs | Attempt is cut off at `timeout` (a total cap, not per read). Retries stop at the interval deadline, and other targets are unaffected. |
| Webhook down | Two attempts, then the alert is recorded with `delivered = log`. Checks continue. |
| Alert storm | Queue is bounded (1000). Each key is sent at most once per cooldown. |
| Process restart | Incidents, streaks and alert cooldowns are rebuilt from SQLite. No duplicate incidents or repeated alerts. |
| Monitor down or wedged | `/healthz` fails (Docker restarts the container). Prometheus fires `SremonDown` or `SremonEvaluationStalled`. |
| Monitor overloaded | Skipped checks are counted, and `SremonSkippingChecks` fires. |
| Disk growth | Rows older than `retention` are pruned hourly. |
