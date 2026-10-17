from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from sremon import logs
from sremon.cli import main

CONFIG = Path(__file__).parent.parent / "config" / "sremon.yaml"


def test_check_config_prints_error_budgets(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["check-config", "-c", str(CONFIG)])
    assert exit_info.value.code == 0
    out = capsys.readouterr().out
    assert "OK, 3 targets" in out
    assert "43m 12s" in out  # 99.9% over 30 days


def test_check_config_reports_invalid_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("targets: []\n")
    with pytest.raises(SystemExit) as exit_info:
        main(["check-config", "-c", str(bad)])
    assert exit_info.value.code == 1
    assert "invalid config" in capsys.readouterr().err


def test_json_logs_are_one_object_per_line(capsys: pytest.CaptureFixture[str]) -> None:
    logs.configure("json")
    logging.getLogger("sremon.test").warning("disk at %d%%", 91, extra={"target": "db"})
    line = capsys.readouterr().err.strip().splitlines()[-1]
    entry = json.loads(line)
    assert entry["msg"] == "disk at 91%" and entry["level"] == "warning" and entry["target"] == "db"
    logs.configure("text")
