# Design decisions

Short records of the choices that shape the system, with the alternatives considered.

---

## 1. Alert on error-budget burn rate, not on individual failures

**Decision.** Pages come from multi-window, multi-burn-rate rules (Google SRE Workbook, ch. 5). A page fires when the 1h and 5m windows both exceed 14.4x, and a ticket when the 6h and 30m windows both exceed 6x. Windows are expressed as fractions of the SLO window.

**Why.** Threshold alerts ("3 failures in a row") are either noisy or slow. Burn rate ties alerting to user impact relative to the objective. The long window gives significance, and the short window lets the alert reset quickly after recovery.

**Also.** No rule is evaluated until its long window holds at least 50% of expected data, so a freshly started monitor cannot page on three checks. Windows are never shorter than two probe intervals. Without that, a window can be empty and the alert flaps. That failure mode was found while running the demo with 30s probes and a 10s short window.

**Incidents are still opened on consecutive failures.** That signal answers "is it down right now?" for humans. Burn rate answers "should someone be woken up?".

---

## 2. Time-based error budget

**Decision.** Each check carries `weight_s` (its interval). Budget = `(1 - objective) × window` seconds, and spent = the sum of `weight_s` over failed checks.

**Rejected: ratio of failed checks.** With an event ratio, the first failed check after startup is 100% of failures and the budget reads "exhausted". A time-based budget makes it 30s of a 43m budget, which is the truth. It also stays correct if a target's interval changes.

---

## 3. SQLite, not Postgres or a TSDB

**Decision.** One SQLite file in WAL mode, with `(target, ts)` indexes and migrations via `PRAGMA user_version`.

**Why.** Zero operational cost and transactional. The workload is append-mostly with indexed range scans. At 400 checks/s (the CPU ceiling of one process, see the benchmark) it is not the bottleneck. Long-term metric history lives in Prometheus anyway.

**When to change.** Several monitor instances sharing incident state, or HA. Then: Postgres for incidents and alerts, and Prometheus or VictoriaMetrics for check history.

---

## 4. One scheduling loop per target with a hard deadline

**Decision.** Each target has its own asyncio task with `next_run += interval`. Probe attempts share a deadline of one interval. Overruns skip slots and increment a counter.

**Rejected: one global "check everything every N seconds" loop.** That cycle is as slow as the slowest target, and all targets must share one interval. Catch-up bursts after an overrun would also hammer a recovering service.

---

## 5. EWMA z-score for anomaly detection

**Decision.** A per-target exponentially weighted mean and variance. A sample is anomalous at z ≥ 4, upward only. Anomalous samples are excluded from the baseline. After 30 consecutive anomalies the detector accepts the new level.

**Why not an ML model.** No training data or model lifecycle, O(1) memory, adapts to drift, and the output is explainable ("458 ms is 32 std-devs above a 95 ms baseline"). The std-dev is floored at 10% of the mean so very stable services don't alert on jitter.

**Known gap.** No seasonality. A service that is slower every night at 02:00 will alert at 02:00. Holt-Winters or a per-hour-of-week baseline would address that.

---

## 6. Alert delivery through a queue

**Decision.** Producers call `submit()`, which never blocks, and one worker delivers. De-duplication keys look like `slo:payments:page`. Cooldown state is persisted.

**Why.** Delivery depends on third parties. A Slack timeout must not delay health checks. Persisting cooldowns avoids re-sending every active alert on restart.

---

## 7. No web frontend. Grafana for graphs, server-rendered status page

**Decision.** The service is Python only: JSON API, Prometheus metrics, a static HTML status page with no JavaScript, and a terminal client.

**Why.** Graphs and ad-hoc exploration are what Grafana does best, and most teams already run it. A status page must stay up when everything else is failing, so it has no client-side dependencies.

---

## 8. Demo services in a separate process

**Decision.** `sremon demo` is its own process and container, and faults expire automatically.

**Why.** A monitor that probes endpoints inside its own process tests nothing real and shares its failure domain. Auto-expiry is standard chaos-engineering hygiene: a forgotten experiment must not become a permanent outage.

---

## 9. Write API disabled by default

**Decision.** Acknowledging incidents requires `Authorization: Bearer $SREMON_API_TOKEN`, compared in constant time. With no token configured, writes return 403.

**Why.** Secure by default. Forgetting to configure auth must not leave an open write endpoint.
