from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from sremon.config import load_config, parse_duration
from tests.conftest import make_config


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("500ms", 0.5), ("30s", 30), ("5m", 300), ("1h", 3600), ("30d", 2_592_000), (15, 15)],
)
def test_parse_duration(text: str | int, seconds: float) -> None:
    assert parse_duration(text) == seconds


def test_parse_duration_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="invalid duration"):
        parse_duration("soon")


def test_error_budget_for_three_nines_over_30_days() -> None:
    cfg = make_config(
        targets=[{"name": "a", "url": "http://a", "slo": {"objective": 99.9, "window": "30d"}}],
        server={"retention": "35d"},
    )
    assert cfg.targets[0].slo.error_budget_seconds == pytest.approx(43 * 60 + 12)


def test_duplicate_names_rejected() -> None:
    t = {"name": "a", "url": "http://a"}
    with pytest.raises(ValidationError, match="duplicate target names: a"):
        make_config(targets=[t, t])


def test_retention_must_cover_slo_window() -> None:
    with pytest.raises(ValidationError, match="retention"):
        make_config(server={"retention": "7d"}, targets=[{"name": "a", "url": "http://a", "slo": {"window": "30d"}}])


def test_timeout_must_be_shorter_than_interval() -> None:
    with pytest.raises(ValidationError, match="timeout must be shorter"):
        make_config(targets=[{"name": "a", "url": "http://a", "interval": "5s", "timeout": "5s"}])


def test_tcp_target_needs_host_and_port_and_latency_only_conditions() -> None:
    with pytest.raises(ValidationError, match="host"):
        make_config(targets=[{"name": "db", "type": "tcp", "host": "db"}])
    with pytest.raises(ValidationError, match="only support 'latency'"):
        make_config(targets=[{"name": "db", "type": "tcp", "host": "db", "port": 5432}])


def test_invalid_condition_rejected_at_load() -> None:
    with pytest.raises(ValidationError, match="invalid condition"):
        make_config(targets=[{"name": "a", "url": "http://a", "expect": ["__import__('os')"]}])


def test_unknown_keys_rejected() -> None:
    with pytest.raises(ValidationError, match="Extra inputs"):
        make_config(targets=[{"name": "a", "url": "http://a", "intervall": "5s"}])


def test_env_expansion_with_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "c.yaml"
    path.write_text(
        "targets:\n"
        "  - name: a\n"
        "    url: http://${HOST:-localhost}:9000/\n"
        "alerting:\n"
        "  channels:\n"
        "    - {type: slack, url: '${SLACK_URL}'}\n"
    )
    cfg = load_config(path)
    assert cfg.targets[0].url == "http://localhost:9000/"
    assert cfg.alerting.active_channels == []  # unset secret -> channel disabled

    monkeypatch.setenv("HOST", "demo")
    monkeypatch.setenv("SLACK_URL", "https://hooks.slack.com/x")
    cfg = load_config(path)
    assert cfg.targets[0].url == "http://demo:9000/"
    assert [c.type for c in cfg.alerting.active_channels] == ["slack"]


def test_shipped_configs_are_valid() -> None:
    root = Path(__file__).parent.parent / "config"
    for path in root.glob("*.yaml"):
        load_config(path)
