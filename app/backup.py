"""Operator backup and restore for the database and uploaded photos.

Run with ``python -m app.backup backup`` or ``python -m app.backup restore
<backup-dir> --force``. Database credentials are read from ``DATABASE_URL`` and
never printed; PostgreSQL tools receive libpq environment variables so passwords
do not appear in process arguments.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

BASE_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = BASE_DIR / "data"
DEFAULT_DATABASE_URL = f"sqlite:///{DATA_DIR / 'app.db'}"
DEFAULT_OUTPUT_DIR = BASE_DIR / "backup"
MANIFEST_NAME = "manifest.json"
SQLITE_BACKUP_NAME = "database.sqlite3"
POSTGRES_BACKUP_NAME = "database.dump"
UPLOADS_BACKUP_NAME = "uploads"
BACKUP_DIR_PATTERN = re.compile(r"^kpf-\d{8}-\d{6}$")
DEFAULT_KEEP_BACKUPS = 7


class BackupError(Exception):
    """Operator-facing backup or restore failure."""


def database_url_from_env(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    return (env.get("DATABASE_URL") or "").strip() or DEFAULT_DATABASE_URL


def upload_dir_from_env(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    raw = (env.get("UPLOAD_DIR") or "").strip()
    return Path(raw).resolve() if raw else (DATA_DIR / "uploads").resolve()


def _database_kind(url: str) -> str:
    if url.startswith("sqlite"):
        return "sqlite"
    if url.startswith(("postgresql://", "postgresql+psycopg://")):
        return "postgresql"
    raise BackupError("DATABASE_URL harus memakai SQLite atau PostgreSQL.")


def _sqlite_path(url: str) -> Path:
    if not url.startswith("sqlite:///"):
        raise BackupError("URL SQLite harus berbentuk sqlite:///path.")
    raw = url.removeprefix("sqlite:///")
    if not raw or raw.startswith(":memory:"):
        raise BackupError("Database SQLite in-memory tidak dapat dicadangkan.")
    return Path(raw).resolve()


def _postgres_env(url: str) -> dict[str, str]:
    if url.startswith("postgresql+psycopg://"):
        normalized = "postgresql://" + url.removeprefix("postgresql+psycopg://")
    elif url.startswith("postgresql://"):
        normalized = url
    else:
        raise BackupError("URL PostgreSQL harus memakai skema postgresql://.")
    parts = urlsplit(normalized)
    database = unquote(parts.path.lstrip("/"))
    if not parts.hostname or not database:
        raise BackupError("URL PostgreSQL harus memuat host dan nama database.")
    env = {
        "PGHOST": parts.hostname,
        "PGPORT": str(parts.port or 5432),
        "PGDATABASE": database,
    }
    if parts.username:
        env["PGUSER"] = unquote(parts.username)
    if parts.password:
        env["PGPASSWORD"] = unquote(parts.password)
    sslmode = parse_qs(parts.query).get("sslmode")
    if sslmode:
        env["PGSSLMODE"] = sslmode[-1]
    return env


def _run_tool(command: list[str], extra_env: dict[str, str]) -> None:
    env = {**os.environ, **extra_env}
    try:
        completed = subprocess.run(
            command,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise BackupError(
            f"Perintah {command[0]} tidak ditemukan; pasang alat PostgreSQL client."
        ) from exc
    if completed.returncode != 0:
        lines = (completed.stderr or completed.stdout).strip().splitlines()
        detail = lines[-1] if lines else "tanpa detail"
        raise BackupError(f"{command[0]} gagal: {detail}")


def _backup_sqlite(source: Path, target: Path) -> None:
    if not source.is_file():
        raise BackupError(f"Database SQLite tidak ditemukan: {source}")
    try:
        with (
            contextlib.closing(sqlite3.connect(source)) as src,
            contextlib.closing(sqlite3.connect(target)) as dst,
        ):
            src.backup(dst)
    except sqlite3.Error as exc:
        raise BackupError(f"Gagal mencadangkan SQLite: {exc}") from exc


def _restore_sqlite(backup_file: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f"{target.name}.restore-tmp")
    try:
        shutil.copy2(backup_file, temp)
        os.replace(temp, target)
    finally:
        if temp.exists():
            temp.unlink()
    for suffix in ("-wal", "-shm"):
        stale = target.with_name(f"{target.name}{suffix}")
        if stale.exists():
            stale.unlink()


def _backup_uploads(source: Path, target: Path) -> bool:
    if not source.is_dir():
        return False
    shutil.copytree(source, target, dirs_exist_ok=True)
    return True


def _restore_uploads(source: Path, target: Path) -> None:
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target)


def _read_manifest(backup_dir: Path) -> dict:
    manifest_path = backup_dir / MANIFEST_NAME
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BackupError(f"Manifest backup tidak dapat dibaca: {manifest_path}") from exc
    if not isinstance(data, dict) or data.get("format") != 1:
        raise BackupError("Format manifest backup tidak dikenali.")
    return data


def backup(output_dir: Path, env: Mapping[str, str]) -> Path:
    url = database_url_from_env(env)
    upload_dir = upload_dir_from_env(env).resolve()
    kind = _database_kind(url)
    sqlite_source = _sqlite_path(url) if kind == "sqlite" else None
    timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    destination = output_dir / f"kpf-{timestamp}"
    if destination.resolve().is_relative_to(upload_dir):
        raise BackupError("Folder backup tidak boleh berada di dalam folder unggahan.")
    if destination.exists():
        raise BackupError(f"Direktori backup sudah ada: {destination}")
    output_dir.mkdir(parents=True, exist_ok=True)
    destination.mkdir()
    try:
        if sqlite_source is not None:
            _backup_sqlite(sqlite_source, destination / SQLITE_BACKUP_NAME)
        else:
            _run_tool(
                [
                    "pg_dump",
                    "--format=custom",
                    "--no-owner",
                    "--file",
                    str(destination / POSTGRES_BACKUP_NAME),
                ],
                _postgres_env(url),
            )
        uploads_included = _backup_uploads(upload_dir, destination / UPLOADS_BACKUP_NAME)
        manifest = {
            "format": 1,
            "created_at": datetime.now(UTC).isoformat(),
            "database": kind,
            "uploads_included": uploads_included,
        }
        (destination / MANIFEST_NAME).write_text(
            json.dumps(manifest, indent=2) + "\n",
            encoding="utf-8",
        )
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    return destination


def restore(backup_dir: Path, env: Mapping[str, str], *, force: bool) -> None:
    manifest = _read_manifest(backup_dir)
    url = database_url_from_env(env)
    kind = _database_kind(url)
    backup_kind = manifest.get("database")
    if backup_kind != kind:
        raise BackupError(f"Backup berisi database {backup_kind}, bukan {kind}.")
    uploads_target = upload_dir_from_env(env)
    sqlite_target = _sqlite_path(url) if kind == "sqlite" else None
    if not force:
        if sqlite_target is None:
            raise BackupError("Restore PostgreSQL menimpa database; jalankan ulang dengan --force.")
        uploads_conflict = uploads_target.exists() and any(uploads_target.iterdir())
        if sqlite_target.exists() or uploads_conflict:
            raise BackupError("Target restore sudah berisi data; jalankan ulang dengan --force.")
    filename = SQLITE_BACKUP_NAME if kind == "sqlite" else POSTGRES_BACKUP_NAME
    database_file = backup_dir / filename
    if not database_file.is_file():
        raise BackupError(f"Berkas database pada backup tidak ditemukan: {database_file}")
    uploads_source = backup_dir / UPLOADS_BACKUP_NAME
    try:
        if sqlite_target is not None:
            _restore_sqlite(database_file, sqlite_target)
        else:
            _run_tool(
                [
                    "pg_restore",
                    "--clean",
                    "--if-exists",
                    "--no-owner",
                    "--exit-on-error",
                    str(database_file),
                ],
                _postgres_env(url),
            )
        if manifest.get("uploads_included") and uploads_source.is_dir():
            _restore_uploads(uploads_source, uploads_target)
    except OSError as exc:
        raise BackupError(f"Gagal memulihkan berkas: {exc}") from exc


def _is_backup_directory(path: Path) -> bool:
    return (
        path.is_dir()
        and BACKUP_DIR_PATTERN.fullmatch(path.name) is not None
        and (path / MANIFEST_NAME).is_file()
    )


def prune(output_dir: Path, *, keep: int) -> list[Path]:
    """Delete older timestamped backups while keeping the newest ``keep`` ones."""
    if keep < 1:
        raise BackupError("--keep minimal 1.")
    if not output_dir.is_dir():
        return []
    backups = sorted(
        (path for path in output_dir.iterdir() if _is_backup_directory(path)),
        key=lambda path: path.name,
    )
    doomed = backups[:-keep] if len(backups) > keep else []
    removed: list[Path] = []
    for path in doomed:
        try:
            shutil.rmtree(path)
        except OSError as exc:
            raise BackupError(f"Gagal menghapus backup {path}: {exc}") from exc
        removed.append(path)
    return removed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.backup",
        description="Backup atau restore database dan folder unggahan aplikasi.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    backup_parser = subparsers.add_parser("backup", help="Buat backup baru")
    backup_parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Folder tujuan backup (bawaan: backup/)",
    )
    restore_parser = subparsers.add_parser("restore", help="Pulihkan backup")
    restore_parser.add_argument("backup_dir", type=Path, help="Folder backup hasil perintah backup")
    restore_parser.add_argument(
        "--force",
        action="store_true",
        help="Izinkan menimpa database/folder unggahan yang sudah ada",
    )
    prune_parser = subparsers.add_parser("prune", help="Hapus backup lama")
    prune_parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Folder yang berisi backup (bawaan: backup/)",
    )
    prune_parser.add_argument(
        "--keep",
        type=int,
        default=DEFAULT_KEEP_BACKUPS,
        help=f"Jumlah backup terbaru yang dipertahankan (bawaan: {DEFAULT_KEEP_BACKUPS})",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "backup":
            destination = backup(args.output_dir, os.environ)
            print(f"Backup tersimpan di {destination}")
        elif args.command == "prune":
            removed = prune(args.output_dir, keep=args.keep)
            print(f"{len(removed)} backup lama dihapus dari {args.output_dir}")
        else:
            restore(args.backup_dir, os.environ, force=args.force)
            print(f"Restore selesai dari {args.backup_dir}")
    except BackupError as exc:
        print(f"Kesalahan: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
