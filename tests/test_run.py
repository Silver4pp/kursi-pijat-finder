"""Tests for the root-level local launcher (`python run.py`)."""

import pytest
import uvicorn

import run as run_script
from app import config


def _capture_uvicorn(monkeypatch):
    calls = []

    def fake_run(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(uvicorn, "run", fake_run)
    return calls


def test_run_defaults_to_reload_and_enables_demo_accounts(monkeypatch):
    monkeypatch.delenv("ALLOW_DEMO_ACCOUNTS", raising=False)
    monkeypatch.setenv("APP_ENV", "development")
    calls = _capture_uvicorn(monkeypatch)

    assert run_script.main([]) == 0

    (args, kwargs) = calls[0]
    assert args == ("app.main:app",)
    assert kwargs["host"] == config.HOST
    assert kwargs["port"] == config.PORT
    assert kwargs["reload"] is True
    assert kwargs["log_level"] == config.LOG_LEVEL.lower()
    assert run_script.os.environ["ALLOW_DEMO_ACCOUNTS"] == "1"


def test_run_accepts_port_argument_and_no_reload_flag(monkeypatch):
    calls = _capture_uvicorn(monkeypatch)

    assert run_script.main(["8002", "--no-reload"]) == 0

    (_, kwargs) = calls[0]
    assert kwargs["port"] == 8002
    assert kwargs["reload"] is False


def test_run_leaves_demo_accounts_off_without_demo_flag_or_in_production(monkeypatch):
    monkeypatch.delenv("ALLOW_DEMO_ACCOUNTS", raising=False)
    monkeypatch.setenv("APP_ENV", "development")
    calls = _capture_uvicorn(monkeypatch)

    run_script.main(["--no-reload", "--no-demo"])
    assert "ALLOW_DEMO_ACCOUNTS" not in run_script.os.environ

    monkeypatch.setenv("APP_ENV", "production")
    run_script.main(["--no-reload"])
    assert "ALLOW_DEMO_ACCOUNTS" not in run_script.os.environ
    assert len(calls) == 2


def test_run_rejects_out_of_range_port(monkeypatch):
    _capture_uvicorn(monkeypatch)
    with pytest.raises(SystemExit) as excinfo:
        run_script.main(["70000"])
    assert excinfo.value.code == 2
