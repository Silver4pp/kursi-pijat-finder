"""Operator backup and restore for SQLite/PostgreSQL plus uploaded photos."""

import contextlib
import json
import runpy
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app import backup as kpf_backup


def _create_sqlite_db(path: Path, names: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE items (name TEXT NOT NULL)")
        conn.executemany("INSERT INTO items (name) VALUES (?)", [(name,) for name in names])
        conn.commit()


def _sqlite_names(path: Path) -> list[str]:
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return [row[0] for row in conn.execute("SELECT name FROM items ORDER BY name")]


def test_sqlite_backup_and_restore_roundtrip_with_uploads(tmp_path):
    db_path = tmp_path / "data" / "app.db"
    uploads = tmp_path / "data" / "uploads"
    _create_sqlite_db(db_path, ["jalan"])
    uploads.mkdir(parents=True)
    (uploads / "foto.jpg").write_bytes(b"foto-lama")
    env = {
        "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
        "UPLOAD_DIR": str(uploads),
    }

    destination = kpf_backup.backup(tmp_path / "backup", env)

    assert destination.parent == tmp_path / "backup"
    assert (destination / "database.sqlite3").is_file()
    assert (destination / "uploads" / "foto.jpg").read_bytes() == b"foto-lama"
    manifest_text = (destination / "manifest.json").read_text(encoding="utf-8")
    manifest = json.loads(manifest_text)
    assert manifest["format"] == 1
    assert manifest["database"] == "sqlite"
    assert manifest["uploads_included"] is True
    assert "DATABASE_URL" not in manifest_text
    assert "foto.jpg" not in manifest_text

    _create_sqlite_db_extra(db_path, "berubah")
    (uploads / "foto.jpg").unlink()
    (uploads / "foto-baru.jpg").write_bytes(b"baru")
    (db_path.parent / "app.db-wal").write_text("stale", encoding="utf-8")
    (db_path.parent / "app.db-shm").write_text("stale", encoding="utf-8")

    with pytest.raises(kpf_backup.BackupError, match="sudah berisi data"):
        kpf_backup.restore(destination, env, force=False)

    kpf_backup.restore(destination, env, force=True)

    assert _sqlite_names(db_path) == ["jalan"]
    assert (uploads / "foto.jpg").read_bytes() == b"foto-lama"
    assert not (uploads / "foto-baru.jpg").exists()
    assert not (db_path.parent / "app.db-wal").exists()
    assert not (db_path.parent / "app.db-shm").exists()


def _create_sqlite_db_extra(path: Path, name: str) -> None:
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute("INSERT INTO items (name) VALUES (?)", (name,))
        conn.commit()


def test_backup_includes_no_uploads_directory_when_missing(tmp_path):
    db_path = tmp_path / "app.db"
    _create_sqlite_db(db_path, ["jalan"])
    env = {
        "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
        "UPLOAD_DIR": str(tmp_path / "tidak-ada"),
    }

    destination = kpf_backup.backup(tmp_path / "backup", env)

    manifest = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["uploads_included"] is False
    assert not (destination / "uploads").exists()


def test_backup_removes_partial_directory_and_never_prints_database_url(tmp_path):
    env = {
        "DATABASE_URL": f"sqlite:///{(tmp_path / 'hilang.db').as_posix()}",
        "UPLOAD_DIR": str(tmp_path / "uploads"),
    }

    with pytest.raises(kpf_backup.BackupError, match="tidak ditemukan"):
        kpf_backup.backup(tmp_path / "backup", env)

    assert list((tmp_path / "backup").iterdir()) == []


def test_database_url_and_upload_dir_defaults(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("UPLOAD_DIR", raising=False)

    assert kpf_backup.database_url_from_env() == kpf_backup.DEFAULT_DATABASE_URL
    assert kpf_backup.upload_dir_from_env() == (kpf_backup.DATA_DIR / "uploads").resolve()

    monkeypatch.setenv("DATABASE_URL", " sqlite:///custom.db ")
    monkeypatch.setenv("UPLOAD_DIR", str(Path.cwd() / "custom-uploads"))
    assert kpf_backup.database_url_from_env() == "sqlite:///custom.db"
    assert kpf_backup.upload_dir_from_env() == (Path.cwd() / "custom-uploads").resolve()


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("sqlite:///:memory:", "in-memory"),
        ("mysql://user:pass@localhost/db", "SQLite atau PostgreSQL"),
    ],
)
def test_backup_rejects_memory_sqlite_and_unknown_schemes(tmp_path, url, message):
    env = {"DATABASE_URL": url, "UPLOAD_DIR": str(tmp_path / "uploads")}

    with pytest.raises(kpf_backup.BackupError, match=message):
        kpf_backup.backup(tmp_path / "backup", env)

    assert not (tmp_path / "backup").exists()


def test_postgres_url_parsing_maps_credentials_to_libpq_env_and_hides_password(tmp_path):
    env = kpf_backup._postgres_env(
        "postgresql+psycopg://user:p%40ss@db.example.com:6543/kpf?sslmode=require"
    )

    assert env["PGHOST"] == "db.example.com"
    assert env["PGPORT"] == "6543"
    assert env["PGDATABASE"] == "kpf"
    assert env["PGUSER"] == "user"
    assert env["PGPASSWORD"] == "p@ss"
    assert env["PGSSLMODE"] == "require"

    minimal = kpf_backup._postgres_env("postgresql://db.example.com/kpf")
    assert minimal == {"PGHOST": "db.example.com", "PGPORT": "5432", "PGDATABASE": "kpf"}

    with pytest.raises(kpf_backup.BackupError, match="nama database"):
        kpf_backup._postgres_env("postgresql://db.example.com/")
    with pytest.raises(kpf_backup.BackupError, match="host"):
        kpf_backup._postgres_env("postgresql:///kpf")


def test_postgres_backup_and_restore_use_tools_without_url_in_argv(tmp_path, monkeypatch):
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(command, env, capture_output, text, check):
        calls.append((command, env))
        if command[0] == "pg_dump":
            Path(command[command.index("--file") + 1]).write_text("dump", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(kpf_backup.subprocess, "run", fake_run)
    url = "postgresql://user:rahasia@db.example.com:6543/kpf?sslmode=require"
    env = {"DATABASE_URL": url, "UPLOAD_DIR": str(tmp_path / "uploads")}

    destination = kpf_backup.backup(tmp_path / "backup", env)

    dump_command, dump_env = calls[0]
    assert dump_command[:4] == ["pg_dump", "--format=custom", "--no-owner", "--file"]
    assert not any("rahasia" in arg or "postgresql://" in arg for arg in dump_command)
    assert dump_env["PGPASSWORD"] == "rahasia"
    assert (destination / "database.dump").read_text(encoding="utf-8") == "dump"
    manifest = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["database"] == "postgresql"
    assert manifest["uploads_included"] is False

    with pytest.raises(kpf_backup.BackupError, match="--force"):
        kpf_backup.restore(destination, env, force=False)
    assert len(calls) == 1

    kpf_backup.restore(destination, env, force=True)

    restore_command, restore_env = calls[1]
    assert restore_command[:5] == [
        "pg_restore",
        "--clean",
        "--if-exists",
        "--no-owner",
        "--exit-on-error",
    ]
    assert restore_command[5:7] == ["--dbname", "kpf"]
    assert not any("rahasia" in arg or "postgresql://" in arg for arg in restore_command)
    assert restore_env["PGPASSWORD"] == "rahasia"


def test_tool_failures_are_reported_without_crashing(tmp_path, monkeypatch):
    def missing(command, **kwargs):
        raise FileNotFoundError(command[0])

    monkeypatch.setattr(kpf_backup.subprocess, "run", missing)
    env = {
        "DATABASE_URL": "postgresql://u:p@db.example.com/kpf",
        "UPLOAD_DIR": str(tmp_path / "uploads"),
    }

    with pytest.raises(kpf_backup.BackupError, match="tidak ditemukan"):
        kpf_backup.backup(tmp_path / "backup", env)

    def failed(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, "", "koneksi ditolak\n")

    monkeypatch.setattr(kpf_backup.subprocess, "run", failed)
    with pytest.raises(kpf_backup.BackupError, match="koneksi ditolak"):
        kpf_backup.backup(tmp_path / "backup", env)


def test_restore_rejects_mismatched_backup_and_bad_manifest(tmp_path):
    destination = tmp_path / "backup"
    destination.mkdir()
    (destination / "manifest.json").write_text("bukan json", encoding="utf-8")
    env = {
        "DATABASE_URL": f"sqlite:///{(tmp_path / 'app.db').as_posix()}",
        "UPLOAD_DIR": str(tmp_path),
    }

    with pytest.raises(kpf_backup.BackupError, match="Manifest"):
        kpf_backup.restore(destination, env, force=True)

    (destination / "manifest.json").write_text(
        json.dumps({"format": 2, "database": "sqlite", "uploads_included": False}),
        encoding="utf-8",
    )
    with pytest.raises(kpf_backup.BackupError, match="tidak dikenali"):
        kpf_backup.restore(destination, env, force=True)

    (destination / "manifest.json").write_text(
        json.dumps({"format": 1, "database": "postgresql", "uploads_included": False}),
        encoding="utf-8",
    )
    with pytest.raises(kpf_backup.BackupError, match="bukan sqlite"):
        kpf_backup.restore(destination, env, force=True)

    (destination / "manifest.json").write_text(
        json.dumps({"format": 1, "database": "sqlite", "uploads_included": False}),
        encoding="utf-8",
    )
    with pytest.raises(kpf_backup.BackupError, match="tidak ditemukan"):
        kpf_backup.restore(destination, env, force=True)


def test_main_cli_reports_backup_restore_and_errors(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "app.db"
    _create_sqlite_db(db_path, ["jalan"])
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))

    out_dir = tmp_path / "backup"
    assert kpf_backup.main(["backup", "--output-dir", str(out_dir)]) == 0
    created = next(out_dir.iterdir())
    assert "Backup tersimpan di" in capsys.readouterr().out

    assert kpf_backup.main(["restore", str(created)]) == 1
    assert "Kesalahan:" in capsys.readouterr().err

    assert kpf_backup.main(["restore", str(created), "--force"]) == 0
    assert "Restore selesai dari" in capsys.readouterr().out


def test_url_parsers_reject_unsupported_forms(tmp_path):
    env = {"DATABASE_URL": "sqlite+pysqlite:///app.db", "UPLOAD_DIR": str(tmp_path)}
    with pytest.raises(kpf_backup.BackupError, match="sqlite:///path"):
        kpf_backup.backup(tmp_path / "backup", env)

    with pytest.raises(kpf_backup.BackupError, match="skema postgresql://"):
        kpf_backup._postgres_env("mysql://user:pass@localhost/kpf")


def test_corrupt_sqlite_file_is_reported_and_partial_backup_removed(tmp_path):
    db_path = tmp_path / "app.db"
    db_path.write_bytes(b"bukan database sqlite")
    env = {
        "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
        "UPLOAD_DIR": str(tmp_path / "uploads"),
    }

    with pytest.raises(kpf_backup.BackupError, match="Gagal mencadangkan SQLite"):
        kpf_backup.backup(tmp_path / "backup", env)

    assert list((tmp_path / "backup").iterdir()) == []


def test_backup_refuses_a_destination_that_already_exists(tmp_path, monkeypatch):
    class FixedDateTime:
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    monkeypatch.setattr(kpf_backup, "datetime", FixedDateTime)
    db_path = tmp_path / "app.db"
    _create_sqlite_db(db_path, ["jalan"])
    output_dir = tmp_path / "backup"
    (output_dir / "kpf-20260102-030405").mkdir(parents=True)
    env = {
        "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
        "UPLOAD_DIR": str(tmp_path / "uploads"),
    }

    with pytest.raises(kpf_backup.BackupError, match="sudah ada"):
        kpf_backup.backup(output_dir, env)


def test_restore_cleans_temp_file_and_reports_replace_failure(tmp_path, monkeypatch):
    db_path = tmp_path / "app.db"
    _create_sqlite_db(db_path, ["jalan"])
    env = {
        "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
        "UPLOAD_DIR": str(tmp_path / "uploads"),
    }
    destination = kpf_backup.backup(tmp_path / "backup", env)
    temp = db_path.with_name("app.db.restore-tmp")

    def fail_replace(src, dst):
        raise OSError("disk penuh")

    monkeypatch.setattr(kpf_backup.os, "replace", fail_replace)
    with pytest.raises(kpf_backup.BackupError, match="Gagal memulihkan berkas"):
        kpf_backup.restore(destination, env, force=True)

    assert not temp.exists()
    assert _sqlite_names(db_path) == ["jalan"]


def test_backup_refuses_output_directory_inside_uploads(tmp_path):
    db_path = tmp_path / "app.db"
    _create_sqlite_db(db_path, ["jalan"])
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    env = {"DATABASE_URL": f"sqlite:///{db_path.as_posix()}", "UPLOAD_DIR": str(uploads)}

    with pytest.raises(kpf_backup.BackupError, match="di dalam folder unggahan"):
        kpf_backup.backup(uploads / "backup", env)

    assert not (uploads / "backup").exists()


def _make_backup_dir(root: Path, name: str, *, manifest: bool = True) -> Path:
    path = root / name
    path.mkdir(parents=True)
    if manifest:
        (path / "manifest.json").write_text("{}", encoding="utf-8")
    return path


def test_prune_keeps_newest_backups_and_ignores_unrelated_entries(tmp_path):
    out_dir = tmp_path / "backup"
    oldest = _make_backup_dir(out_dir, "kpf-20260101-120000")
    middle = _make_backup_dir(out_dir, "kpf-20260102-120000")
    newest = _make_backup_dir(out_dir, "kpf-20260103-120000")
    manual = out_dir / "manual"
    manual.mkdir()
    incomplete = _make_backup_dir(out_dir, "kpf-20250101-000000", manifest=False)
    note = out_dir / "catatan.txt"
    note.write_text("x", encoding="utf-8")

    removed = kpf_backup.prune(out_dir, keep=2)

    assert removed == [oldest]
    assert not oldest.exists()
    assert middle.exists()
    assert newest.exists()
    assert manual.exists()
    assert incomplete.exists()
    assert note.exists()


@pytest.mark.parametrize("keep", [0, -1])
def test_prune_rejects_non_positive_keep(tmp_path, keep):
    out_dir = tmp_path / "backup"
    existing = _make_backup_dir(out_dir, "kpf-20260101-120000")

    with pytest.raises(kpf_backup.BackupError, match="minimal 1"):
        kpf_backup.prune(out_dir, keep=keep)

    assert existing.exists()


def test_prune_returns_empty_when_directory_missing_or_not_enough_backups(tmp_path):
    assert kpf_backup.prune(tmp_path / "missing", keep=2) == []

    out_dir = tmp_path / "backup"
    out_dir.mkdir()
    _make_backup_dir(out_dir, "kpf-20260101-120000")
    assert kpf_backup.prune(out_dir, keep=2) == []


def test_prune_reports_removal_failure(tmp_path, monkeypatch):
    out_dir = tmp_path / "backup"
    oldest = _make_backup_dir(out_dir, "kpf-20260101-120000")
    _make_backup_dir(out_dir, "kpf-20260102-120000")

    def fail_rmtree(path):
        raise OSError("akses ditolak")

    monkeypatch.setattr(kpf_backup.shutil, "rmtree", fail_rmtree)

    with pytest.raises(kpf_backup.BackupError, match="Gagal menghapus backup"):
        kpf_backup.prune(out_dir, keep=1)
    assert oldest.exists()


def test_main_prune_cli_removes_old_backups_and_reports_errors(tmp_path, capsys):
    out_dir = tmp_path / "backup"
    oldest = _make_backup_dir(out_dir, "kpf-20260101-120000")
    _make_backup_dir(out_dir, "kpf-20260102-120000")

    assert kpf_backup.main(["prune", "--output-dir", str(out_dir), "--keep", "1"]) == 0
    assert "1 backup lama dihapus" in capsys.readouterr().out
    assert not oldest.exists()

    assert kpf_backup.main(["prune", "--output-dir", str(out_dir), "--keep", "0"]) == 1
    assert "Kesalahan:" in capsys.readouterr().err


def test_backup_manifest_includes_integrity_checksums_without_upload_names(tmp_path):
    db_path = tmp_path / "app.db"
    uploads = tmp_path / "uploads"
    _create_sqlite_db(db_path, ["jalan"])
    uploads.mkdir()
    (uploads / "foto-rahasia.jpg").write_bytes(b"foto-lama")
    env = {"DATABASE_URL": f"sqlite:///{db_path.as_posix()}", "UPLOAD_DIR": str(uploads)}

    destination = kpf_backup.backup(tmp_path / "backup", env)

    manifest_text = (destination / "manifest.json").read_text(encoding="utf-8")
    manifest = json.loads(manifest_text)
    assert len(manifest["database_sha256"]) == 64
    assert len(manifest["uploads_sha256"]) == 64
    assert "foto-rahasia.jpg" not in manifest_text

    kpf_backup.verify(destination)


def test_verify_accepts_legacy_manifest_without_checksums(tmp_path):
    backup_dir = tmp_path / "kpf-20260101-120000"
    backup_dir.mkdir()
    _create_sqlite_db(backup_dir / "database.sqlite3", ["lama"])
    (backup_dir / "manifest.json").write_text(
        json.dumps({"format": 1, "database": "sqlite", "uploads_included": False}),
        encoding="utf-8",
    )

    assert kpf_backup.verify(backup_dir) is None


def _write_legacy_manifest(backup_dir: Path, database: str) -> None:
    (backup_dir / "manifest.json").write_text(
        json.dumps({"format": 1, "database": database, "uploads_included": False}),
        encoding="utf-8",
    )


def test_verify_and_restore_reject_legacy_sqlite_backup_that_is_not_a_database(tmp_path):
    backup_dir = tmp_path / "kpf-20260101-120000"
    backup_dir.mkdir()
    (backup_dir / "database.sqlite3").write_bytes(b"bukan database sqlite")
    _write_legacy_manifest(backup_dir, "sqlite")

    with pytest.raises(kpf_backup.BackupError, match="SQLite pada backup rusak"):
        kpf_backup.verify(backup_dir)

    db_path = tmp_path / "app.db"
    _create_sqlite_db(db_path, ["target"])
    env = {
        "DATABASE_URL": f"sqlite:///{db_path.as_posix()}",
        "UPLOAD_DIR": str(tmp_path / "uploads"),
    }
    with pytest.raises(kpf_backup.BackupError, match="SQLite pada backup rusak"):
        kpf_backup.restore(backup_dir, env, force=True)
    assert _sqlite_names(db_path) == ["target"]


def test_verify_rejects_legacy_sqlite_backup_failing_integrity_check(tmp_path):
    backup_dir = tmp_path / "kpf-20260101-120000"
    backup_dir.mkdir()
    database_file = backup_dir / "database.sqlite3"
    _create_sqlite_db(database_file, ["jalan"])
    corrupted = bytearray(database_file.read_bytes())
    corrupted[32:36] = (2).to_bytes(4, "big")
    database_file.write_bytes(bytes(corrupted))
    _write_legacy_manifest(backup_dir, "sqlite")

    with pytest.raises(kpf_backup.BackupError, match="SQLite pada backup rusak"):
        kpf_backup.verify(backup_dir)


def test_verify_checks_legacy_postgres_backup_with_pg_restore_list(tmp_path, monkeypatch):
    backup_dir = tmp_path / "kpf-20260101-120000"
    backup_dir.mkdir()
    dump_file = backup_dir / "database.dump"
    dump_file.write_bytes(b"dump-lama")
    _write_legacy_manifest(backup_dir, "postgresql")
    calls: list[list[str]] = []

    def ok_run(command, env, capture_output, text, check):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "Archive created\n", "")

    monkeypatch.setattr(kpf_backup.subprocess, "run", ok_run)
    assert kpf_backup.verify(backup_dir) is None
    assert calls == [["pg_restore", "--list", str(dump_file)]]

    def failed_run(command, env, capture_output, text, check):
        return subprocess.CompletedProcess(command, 1, "", "invalid archive\n")

    monkeypatch.setattr(kpf_backup.subprocess, "run", failed_run)
    with pytest.raises(kpf_backup.BackupError, match="pg_restore gagal: invalid archive"):
        kpf_backup.verify(backup_dir)


def test_verify_rejects_tampered_database_and_uploads(tmp_path):
    db_path = tmp_path / "app.db"
    uploads = tmp_path / "uploads"
    _create_sqlite_db(db_path, ["jalan"])
    uploads.mkdir()
    (uploads / "foto.jpg").write_bytes(b"foto-lama")
    env = {"DATABASE_URL": f"sqlite:///{db_path.as_posix()}", "UPLOAD_DIR": str(uploads)}
    destination = kpf_backup.backup(tmp_path / "backup", env)

    (destination / "uploads" / "foto.jpg").write_bytes(b"foto-diubah")
    with pytest.raises(kpf_backup.BackupError, match="Checksum folder unggahan"):
        kpf_backup.verify(destination)
    (destination / "uploads" / "foto.jpg").write_bytes(b"foto-lama")

    (destination / "database.sqlite3").write_bytes(b"database-diubah")
    with pytest.raises(kpf_backup.BackupError, match="Checksum database"):
        kpf_backup.verify(destination)


def test_verify_rejects_missing_claimed_uploads_and_unknown_database(tmp_path):
    db_path = tmp_path / "app.db"
    uploads = tmp_path / "uploads"
    _create_sqlite_db(db_path, ["jalan"])
    uploads.mkdir()
    (uploads / "foto.jpg").write_bytes(b"foto-lama")
    env = {"DATABASE_URL": f"sqlite:///{db_path.as_posix()}", "UPLOAD_DIR": str(uploads)}
    destination = kpf_backup.backup(tmp_path / "backup", env)

    for child in (destination / "uploads").iterdir():
        child.unlink()
    (destination / "uploads").rmdir()
    with pytest.raises(kpf_backup.BackupError, match="Folder unggahan pada backup tidak ditemukan"):
        kpf_backup.verify(destination)

    manifest_path = destination / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["database"] = "mysql"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(kpf_backup.BackupError, match="Jenis database backup tidak dikenali"):
        kpf_backup.verify(destination)


def test_restore_removes_stale_staging_and_old_artifacts_after_swap(tmp_path):
    db_path = tmp_path / "data" / "app.db"
    uploads = tmp_path / "data" / "uploads"
    _create_sqlite_db(db_path, ["jalan"])
    uploads.mkdir(parents=True)
    (uploads / "foto.jpg").write_bytes(b"foto-lama")
    env = {"DATABASE_URL": f"sqlite:///{db_path.as_posix()}", "UPLOAD_DIR": str(uploads)}
    destination = kpf_backup.backup(tmp_path / "backup", env)

    _create_sqlite_db_extra(db_path, "target")
    (uploads / "foto.jpg").write_bytes(b"foto-target")
    (db_path.with_name("app.db.restore-old")).write_text("stale", encoding="utf-8")
    staging = uploads.with_name("uploads.restore-tmp")
    staging.mkdir()
    (staging / "stale.txt").write_text("stale", encoding="utf-8")
    old = uploads.with_name("uploads.restore-old")
    old.mkdir()
    (old / "stale.txt").write_text("stale", encoding="utf-8")

    kpf_backup.restore(destination, env, force=True)

    assert _sqlite_names(db_path) == ["jalan"]
    assert (uploads / "foto.jpg").read_bytes() == b"foto-lama"
    for leftover in (
        db_path.with_name("app.db.restore-tmp"),
        db_path.with_name("app.db.restore-old"),
        staging,
        old,
    ):
        assert not leftover.exists()


def test_restore_restores_uploads_when_target_directory_is_missing(tmp_path):
    db_path = tmp_path / "data" / "app.db"
    uploads = tmp_path / "data" / "uploads"
    _create_sqlite_db(db_path, ["jalan"])
    uploads.mkdir(parents=True)
    (uploads / "foto.jpg").write_bytes(b"foto-lama")
    env = {"DATABASE_URL": f"sqlite:///{db_path.as_posix()}", "UPLOAD_DIR": str(uploads)}
    destination = kpf_backup.backup(tmp_path / "backup", env)

    db_path.unlink()
    (uploads / "foto.jpg").unlink()
    uploads.rmdir()

    kpf_backup.restore(destination, env, force=True)

    assert _sqlite_names(db_path) == ["jalan"]
    assert (uploads / "foto.jpg").read_bytes() == b"foto-lama"
    assert not uploads.with_name("uploads.restore-tmp").exists()
    assert not uploads.with_name("uploads.restore-old").exists()


def test_restore_postgres_failure_cleans_staged_uploads(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    (uploads / "foto.jpg").write_bytes(b"foto-lama")
    env = {
        "DATABASE_URL": "postgresql://user:rahasia@db.example.com/kpf",
        "UPLOAD_DIR": str(uploads),
    }

    def fake_dump(command, env, capture_output, text, check):
        if command[0] == "pg_dump":
            Path(command[command.index("--file") + 1]).write_text("dump", encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, "", "")
        return subprocess.CompletedProcess(command, 1, "", "restore ditolak\n")

    monkeypatch.setattr(kpf_backup.subprocess, "run", fake_dump)
    destination = kpf_backup.backup(tmp_path / "backup", env)

    (uploads / "foto.jpg").write_bytes(b"foto-target")
    with pytest.raises(kpf_backup.BackupError, match="pg_restore gagal: restore ditolak"):
        kpf_backup.restore(destination, env, force=True)

    assert (uploads / "foto.jpg").read_bytes() == b"foto-target"
    assert not uploads.with_name("uploads.restore-tmp").exists()
    assert not uploads.with_name("uploads.restore-old").exists()


def test_restore_upload_copy_failure_leaves_database_and_uploads_untouched(tmp_path, monkeypatch):
    db_path = tmp_path / "app.db"
    uploads = tmp_path / "uploads"
    _create_sqlite_db(db_path, ["jalan"])
    uploads.mkdir()
    (uploads / "foto.jpg").write_bytes(b"foto-lama")
    env = {"DATABASE_URL": f"sqlite:///{db_path.as_posix()}", "UPLOAD_DIR": str(uploads)}
    destination = kpf_backup.backup(tmp_path / "backup", env)

    _create_sqlite_db_extra(db_path, "target")
    (uploads / "foto.jpg").write_bytes(b"foto-target")

    def fail_staging_copy(src, dst, *args, **kwargs):
        if Path(dst).name == "uploads.restore-tmp":
            Path(dst).mkdir(parents=True)
            (Path(dst) / "partial.jpg").write_bytes(b"partial")
            raise OSError("disk penuh")
        raise AssertionError("unexpected copytree call")

    monkeypatch.setattr(kpf_backup.shutil, "copytree", fail_staging_copy)
    with pytest.raises(kpf_backup.BackupError, match="Gagal memulihkan berkas"):
        kpf_backup.restore(destination, env, force=True)

    assert _sqlite_names(db_path) == ["jalan", "target"]
    assert (uploads / "foto.jpg").read_bytes() == b"foto-target"
    assert not uploads.with_name("uploads.restore-tmp").exists()


def test_restore_rolls_back_sqlite_when_upload_swap_fails(tmp_path, monkeypatch):
    db_path = tmp_path / "app.db"
    uploads = tmp_path / "uploads"
    _create_sqlite_db(db_path, ["jalan"])
    uploads.mkdir()
    (uploads / "foto.jpg").write_bytes(b"foto-lama")
    env = {"DATABASE_URL": f"sqlite:///{db_path.as_posix()}", "UPLOAD_DIR": str(uploads)}
    destination = kpf_backup.backup(tmp_path / "backup", env)

    _create_sqlite_db_extra(db_path, "target")
    (uploads / "foto.jpg").write_bytes(b"foto-target")
    real_replace = kpf_backup.os.replace

    def fail_upload_commit(src, dst):
        if Path(src).name == "uploads.restore-tmp":
            raise OSError("akses ditolak")
        return real_replace(src, dst)

    monkeypatch.setattr(kpf_backup.os, "replace", fail_upload_commit)
    with pytest.raises(kpf_backup.BackupError, match="Gagal memulihkan berkas"):
        kpf_backup.restore(destination, env, force=True)

    assert _sqlite_names(db_path) == ["jalan", "target"]
    assert (uploads / "foto.jpg").read_bytes() == b"foto-target"
    assert not uploads.with_name("uploads.restore-tmp").exists()
    assert not uploads.with_name("uploads.restore-old").exists()
    assert not db_path.with_name("app.db.restore-old").exists()
    assert not db_path.with_name("app.db.restore-tmp").exists()


def test_restore_rolls_back_sqlite_when_database_replace_fails(tmp_path, monkeypatch):
    db_path = tmp_path / "app.db"
    uploads = tmp_path / "uploads"
    _create_sqlite_db(db_path, ["jalan"])
    uploads.mkdir()
    (uploads / "foto.jpg").write_bytes(b"foto-lama")
    env = {"DATABASE_URL": f"sqlite:///{db_path.as_posix()}", "UPLOAD_DIR": str(uploads)}
    destination = kpf_backup.backup(tmp_path / "backup", env)

    _create_sqlite_db_extra(db_path, "target")
    real_replace = kpf_backup.os.replace

    def fail_temp_replace(src, dst):
        if Path(src).name == "app.db.restore-tmp":
            raise OSError("disk penuh")
        return real_replace(src, dst)

    monkeypatch.setattr(kpf_backup.os, "replace", fail_temp_replace)
    with pytest.raises(kpf_backup.BackupError, match="Gagal memulihkan berkas"):
        kpf_backup.restore(destination, env, force=True)

    assert _sqlite_names(db_path) == ["jalan", "target"]
    assert (uploads / "foto.jpg").read_bytes() == b"foto-lama"
    assert not db_path.with_name("app.db.restore-old").exists()
    assert not db_path.with_name("app.db.restore-tmp").exists()


def test_restore_rejects_corrupt_backup_before_overwriting_target(tmp_path):
    db_path = tmp_path / "app.db"
    uploads = tmp_path / "uploads"
    _create_sqlite_db(db_path, ["jalan"])
    uploads.mkdir()
    (uploads / "foto.jpg").write_bytes(b"foto-lama")
    env = {"DATABASE_URL": f"sqlite:///{db_path.as_posix()}", "UPLOAD_DIR": str(uploads)}
    destination = kpf_backup.backup(tmp_path / "backup", env)

    _create_sqlite_db_extra(db_path, "target")
    (uploads / "foto.jpg").write_bytes(b"foto-target")
    (destination / "database.sqlite3").write_bytes(b"database-rusak")

    with pytest.raises(kpf_backup.BackupError, match="Checksum database"):
        kpf_backup.restore(destination, env, force=True)

    assert _sqlite_names(db_path) == ["jalan", "target"]
    assert (uploads / "foto.jpg").read_bytes() == b"foto-target"


def test_restore_rejects_backup_with_missing_upload_directory(tmp_path):
    db_path = tmp_path / "app.db"
    uploads = tmp_path / "uploads"
    _create_sqlite_db(db_path, ["jalan"])
    uploads.mkdir()
    (uploads / "foto.jpg").write_bytes(b"foto-lama")
    env = {"DATABASE_URL": f"sqlite:///{db_path.as_posix()}", "UPLOAD_DIR": str(uploads)}
    destination = kpf_backup.backup(tmp_path / "backup", env)

    for child in (destination / "uploads").iterdir():
        child.unlink()
    (destination / "uploads").rmdir()

    _create_sqlite_db_extra(db_path, "target")
    with pytest.raises(kpf_backup.BackupError, match="Folder unggahan pada backup tidak ditemukan"):
        kpf_backup.restore(destination, env, force=True)
    assert _sqlite_names(db_path) == ["jalan", "target"]


def test_main_verify_cli_reports_valid_and_corrupt_backups(tmp_path, capsys):
    db_path = tmp_path / "app.db"
    _create_sqlite_db(db_path, ["jalan"])
    env = {"DATABASE_URL": f"sqlite:///{db_path.as_posix()}", "UPLOAD_DIR": str(tmp_path / "u")}
    destination = kpf_backup.backup(tmp_path / "backup", env)

    assert kpf_backup.main(["verify", str(destination)]) == 0
    assert "Backup valid:" in capsys.readouterr().out

    (destination / "database.sqlite3").write_bytes(b"rusak")
    assert kpf_backup.main(["verify", str(destination)]) == 1
    assert "Kesalahan:" in capsys.readouterr().err


def test_backup_module_entrypoint_exits_with_status(tmp_path, monkeypatch):
    db_path = tmp_path / "app.db"
    _create_sqlite_db(db_path, ["jalan"])
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(
        sys,
        "argv",
        ["python -m app.backup", "backup", "--output-dir", str(tmp_path / "backup")],
    )

    with (
        pytest.warns(RuntimeWarning, match="found in sys.modules"),
        pytest.raises(SystemExit) as excinfo,
    ):
        runpy.run_module("app.backup", run_name="__main__")
    assert excinfo.value.code == 0
