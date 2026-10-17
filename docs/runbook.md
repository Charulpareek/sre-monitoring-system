# Runbook

What to do when each alert fires. Alerts raised by sremon carry the de-duplication key shown in parentheses. Prometheus alerts carry a `runbook_url` that links here.

Useful commands throughout:

```bash
curl -s localhost:8000/api/v1/summary | jq '.targets[] | {name, up, slo: .slo.budget_remaining}'
curl -s localhost:8000/api/v1/targets/<name>/checks?limit=20 | jq
curl -s 'localhost:8000/api/v1/incidents?state=active' | jq
```

---

## Target failing health checks

`incident:<id>:opened`, critical

The target failed `open_after` consecutive checks.

1. Acknowledge so others know someone is on it:
   `curl -X POST localhost:8000/api/v1/incidents/<id>/acknowledge -H "Authorization: Bearer $SREMON_API_TOKEN" -d '{"by":"<you>"}' -H 'content-type: application/json'`
2. Read the failure signature in the alert or in recent checks:
   - `timeout` or `ConnectError`: the service is unreachable. Check that the process is running, then recent deploys, DNS and network paths. If several unrelated targets fail at once, suspect the monitor's own network (single vantage point).
   - `failed: status == 200`: the service is responding but unhealthy. Check its logs for 5xx errors.
   - `failed: latency < N`: the service is up but slow. Check saturation (CPU, connections, database).
3. Mitigate first (roll back, fail over, scale), then investigate.
4. The incident resolves automatically after `resolve_after` successful checks. Afterwards, fill in the draft from `/api/v1/incidents/<id>/postmortem`.

---

## Error budget burning fast

`slo:<target>:page`, critical

The failure rate over the last hour and the last 5 minutes (scaled to the SLO window) is at least 14.4x what the objective allows. If it continues, about 2% of the monthly budget is gone each hour.

1. This usually accompanies an open incident. Handle that first.
2. If there is no incident, failures are intermittent (for example 1 in 5 checks) and never reach `open_after` in a row. Look at the error mix in recent checks. Partial failures usually mean one bad replica or a dependency timing out.

## Error budget burning slowly

`slo:<target>:ticket`, warning

Burn is above 6x over 6 hours and 30 minutes. Nothing is on fire, but the objective will be missed if this continues. Create a ticket, then look for a persistent low error rate or a latency condition that fails occasionally.

---

## Latency anomaly

`anomaly:<target>`, warning

Latency is at least 4 standard deviations above the target's learned baseline. Checks may still be passing.

1. Compare with recent deploys and traffic for that service.
2. If the new latency is expected (for example a deliberate change), no action is needed. After 30 consecutive anomalous samples the detector accepts the new level and the alert stops.

---

## Monitor host resources

`host:<resource>`, warning

The machine running sremon is above its CPU, memory or disk limit. High CPU on the monitor causes late checks (see `SremonSkippingChecks`). For disk, check the database size and `server.retention`.

---

## SremonDown

Prometheus cannot scrape sremon, so **no checks are running and no alerts will be sent**.

1. `docker compose ps sremon` and `docker compose logs --tail=100 sremon`
2. A config error exits at startup with a specific message. Validate with `sremon check-config -c <file>`.
3. Restart: `docker compose up -d sremon`. Incidents and alert cooldowns are restored from the database.

## SremonEvaluationStalled

The process is up, but SLOs have not been evaluated for over 2 minutes. Usually the database is blocked (disk full or a locked file) or the event loop is starved. Check the logs for `evaluation failed`, then check free disk space on the `/data` volume.

## SremonSkippingChecks

Scheduled checks were skipped because the previous one overran, or the process is CPU-bound. Check `sremon_probe_schedule_lag_seconds` and CPU. Per the benchmark, one process handles about 400 checks/s per core. Reduce check frequency, or split targets across monitor instances.

## ErrorBudgetExhausted

A target has used its entire error budget for the window. Apply the error budget policy: pause risky releases for that service and prioritise reliability work until budget recovers.
