"""Configuration schema and loader.

The whole service is driven by one YAML file. Pydantic validates it at
startup so mistakes (duplicate target names, a timeout longer than the check
interval, retention shorter than the SLO window) fail fast with a clear
message instead of surfacing as wrong numbers weeks later.

``${VAR}`` and ``${VAR:-default}`` placeholders are expanded from the
environment, which keeps secrets such as webhook URLs out of the file.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from .conditions import Condition, parse_condition

_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h|d)\s*$")
_UNITS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400}
_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def parse_duration(value: Any) -> float:
    """'30s' -> 30.0, '5m' -> 300.0, '30d' -> 2592000.0. Plain numbers are seconds."""
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str) and (m := _DURATION.match(value)):
        return float(m.group(1)) * _UNITS[m.group(2)]
    raise ValueError(f"invalid duration {value!r}; use e.g. 500ms, 30s, 5m, 1h, 30d")


Duration = Annotated[float, BeforeValidator(parse_duration)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SLOConfig(_Model):
    objective: float = Field(99.9, gt=0, lt=100, description="target availability in percent")
    window: Duration = 30 * 86400

    @property
    def error_budget_seconds(self) -> float:
        return (1 - self.objective / 100) * self.window


class TargetConfig(_Model):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")
    type: Literal["http", "tcp"] = "http"
    url: str | None = None
    method: Literal["GET", "HEAD", "POST"] = "GET"
    headers: dict[str, str] = Field(default_factory=dict)
    host: str | None = None
    port: int | None = Field(None, ge=1, le=65535)
    interval: Duration = 30
    timeout: Duration = 5
    retries: int = Field(1, ge=0, le=5)
    expect: list[str] = Field(default_factory=lambda: ["status == 200"])
    slo: SLOConfig = Field(default_factory=SLOConfig)
    labels: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> TargetConfig:
        if self.type == "http" and not self.url:
            raise ValueError(f"target {self.name!r}: http targets need 'url'")
        if self.type == "tcp" and not (self.host and self.port):
            raise ValueError(f"target {self.name!r}: tcp targets need 'host' and 'port'")
        if self.type == "tcp" and any(not c.strip().startswith("latency") for c in self.expect):
            raise ValueError(f"target {self.name!r}: tcp targets only support 'latency' conditions")
        if self.timeout >= self.interval:
            raise ValueError(f"target {self.name!r}: timeout must be shorter than interval")
        for c in self.expect:
            parse_condition(c)
        return self

    @property
    def conditions(self) -> list[Condition]:
        return [parse_condition(c) for c in self.expect]

    @property
    def endpoint(self) -> str:
        return self.url if self.type == "http" and self.url else f"{self.host}:{self.port}"


class IncidentConfig(_Model):
    open_after: int = Field(3, ge=1, description="consecutive failures before an incident opens")
    resolve_after: int = Field(2, ge=1, description="consecutive successes before it resolves")


class AnomalyConfig(_Model):
    enabled: bool = True
    alpha: float = Field(0.2, gt=0, le=1)
    threshold: float = Field(4.0, gt=0, description="z-score above which a sample is anomalous")
    warmup: int = Field(20, ge=2)
    rebaseline_after: int = Field(30, ge=1, description="consecutive anomalies before accepting a new level")


class HostConfig(_Model):
    enabled: bool = True
    cpu_percent: float = 90
    memory_percent: float = 90
    disk_percent: float = 90


class ChannelConfig(_Model):
    type: Literal["slack", "discord", "webhook"]
    url: str = ""


class AlertingConfig(_Model):
    cooldown: Duration = 900
    channels: list[ChannelConfig] = Field(default_factory=list)

    @property
    def active_channels(self) -> list[ChannelConfig]:
        return [c for c in self.channels if c.url]


class ServerConfig(_Model):
    database: str = "data/sremon.db"
    retention: Duration = 35 * 86400
    evaluation_interval: Duration = 15
    log_format: Literal["text", "json"] = "text"


class Config(_Model):
    server: ServerConfig = Field(default_factory=ServerConfig)
    targets: list[TargetConfig] = Field(min_length=1)
    incidents: IncidentConfig = Field(default_factory=IncidentConfig)
    anomaly: AnomalyConfig = Field(default_factory=AnomalyConfig)
    host: HostConfig = Field(default_factory=HostConfig)
    alerting: AlertingConfig = Field(default_factory=AlertingConfig)

    @model_validator(mode="after")
    def _check(self) -> Config:
        names = [t.name for t in self.targets]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"duplicate target names: {', '.join(dupes)}")
        longest = max(t.slo.window for t in self.targets)
        if self.server.retention < longest:
            raise ValueError(
                "server.retention must be at least as long as the longest SLO window, "
                "otherwise availability would be computed over missing data"
            )
        return self

    def target(self, name: str) -> TargetConfig:
        for t in self.targets:
            if t.name == name:
                return t
        raise KeyError(name)


def _expand_env(value: Any) -> Any:
    if isinstance(value, str):
        return _ENV.sub(lambda m: os.environ.get(m.group(1)) or m.group(2) or "", value)
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    return value


def load_config(path: str | Path) -> Config:
    raw = yaml.safe_load(Path(path).read_text()) or {}
    return Config.model_validate(_expand_env(raw))
