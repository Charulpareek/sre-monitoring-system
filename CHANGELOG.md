# Changelog

## 2.0.0

Rewrite of the original single-URL CPU monitor into an SLO-based monitoring service.

### Added
- Multiple HTTP and TCP targets with conditions on status, latency and response body.
- Per-target scheduling with retry backoff and a hard per-check deadline.
- Time-based error budgets and multi-window, multi-burn-rate alerting.
- EWMA latency anomaly detection.
- Incident lifecycle (open, acknowledge, resolve) with MTTA/MTTR and post-mortem drafts.
- Slack, Discord and generic webhook alerting with de-duplication and persisted cooldowns.
- SQLite persistence with schema migrations and retention.
- HTTP API, public status page, terminal dashboard.
- Prometheus metrics, Grafana dashboard and meta-monitoring alert rules.
- Demo services with auto-expiring fault injection.
- Config validation (`sremon check-config`), JSON logging.
- Test suite, strict type checking, CI with a Docker end-to-end smoke test, load benchmark.

### Changed
- Docker image: multi-stage build, hash-pinned dependencies, non-root user, health check.
- `config.json` replaced by validated YAML.

## 1.0.0

- CPU and memory monitoring with a single URL health check, Rich CLI dashboard and JSON log file.
