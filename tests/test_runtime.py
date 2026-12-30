"""Runtime startup, logging, database probe, and script entrypoint branches."""

import logging
import runpy
import sys
import tempfile
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db as app_db
from app import main


def test_database_reachable_probes_external_url_and_disposes_engine(monkeypatch):
    executed: list[str] = []

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, statement):
            executed.append(str(statement))

    class FakeEngine:
        def __init__(self, fail: bool = False):
            self.fail = fail
            self.disposed = False

        def connect(self):
            if self.fail:
                raise OSError("unreachable")
            return FakeConnection()

        def dispose(self):
            self.disposed = True

    ok_engine = FakeEngine()
    monkeypatch.setattr(app_db, "create_engine", lambda url, **kwargs: ok_engine)
    assert app_db._database_reachable("postgresql+psycopg://example.invalid/app") is True
    assert executed == ["SELECT 1"]
    assert ok_engine.disposed is True

    broken_engine = FakeEngine(fail=True)
    monkeypatch.setattr(app_db, "create_engine", lambda url, **kwargs: broken_engine)
    assert app_db._database_reachable("postgresql+psycopg://example.invalid/app") is False
    assert broken_engine.disposed is True


def test_ensure_data_dirs_reports_unwritable_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(app_db, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(app_db, "IS_SQLITE", False)

    def deny(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", deny)

    with pytest.raises(RuntimeError, match="tidak dapat ditulis"):
        app_db.ensure_data_dirs()


def test_configure_logging_configures_root_only_when_unhandled(monkeypatch):
    root = logging.getLogger()
    calls: list[dict] = []
    monkeypatch.setattr(logging, "basicConfig", lambda **kwargs: calls.append(kwargs))

    monkeypatch.setattr(root, "handlers", [logging.NullHandler()])
    main.configure_logging()
    assert calls == []

    monkeypatch.setattr(root, "handlers", [])
    main.configure_logging()
    assert len(calls) == 1
    assert calls[0]["level"] == main.config.LOG_LEVEL
    assert "format" in calls[0]


def test_lifespan_rejects_invalid_runtime_config(monkeypatch):
    monkeypatch.setattr(main.config, "validate_runtime_config", lambda url: ["LOG_LEVEL=ngawur"])

    with pytest.raises(RuntimeError, match="Konfigurasi tidak valid"), TestClient(main.app):
        pass


def test_lifespan_logs_fallback_cleanup_and_proxy_warning(monkeypatch, caplog):
    monkeypatch.setattr(main.config, "validate_runtime_config", lambda url: [])
    monkeypatch.setattr(main, "fallback_block_reason", lambda allow: None)
    monkeypatch.setattr(
        main, "fallback_warning", lambda: "Database eksternal turun; memakai SQLite."
    )
    monkeypatch.setattr(main.config, "IS_PRODUCTION", True)
    monkeypatch.setattr(main.config, "TRUSTED_PROXIES", set())
    monkeypatch.setattr(main.services, "purge_expired_auth_records", lambda db: 2)
    monkeypatch.setattr(main.services, "purge_stale_staged_photos", lambda db, days: 3)

    with caplog.at_level(logging.INFO, logger="kpf"), TestClient(main.app):
        pass

    assert "Database eksternal turun; memakai SQLite." in caplog.text
    assert "Pembersihan awal menghapus 2 sesi/subjek anonim kedaluwarsa" in caplog.text
    assert "Pembersihan awal menghapus 3 foto usulan yang tidak diproses" in caplog.text
    assert "TRUSTED_PROXIES kosong" in caplog.text


def test_main_script_entrypoint_runs_uvicorn(monkeypatch):
    calls: dict = {}
    fake_uvicorn = types.SimpleNamespace(
        run=lambda app_obj, **kwargs: calls.update(app=app_obj, **kwargs)
    )
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    script = Path(__file__).resolve().parents[1] / "app" / "main.py"

    runpy.run_path(str(script), run_name="__main__")

    assert calls["app"] is not None
    assert calls["host"] == main.config.HOST
    assert calls["port"] == main.config.PORT
    assert calls["log_level"] == main.config.LOG_LEVEL.lower()
