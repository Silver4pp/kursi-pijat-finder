"""Operator backup, verification, retention, and restore for the database and uploads.

Run with ``python -m app.backup backup``, ``verify <backup-dir>``,
``restore <backup-dir> --force``, or ``prune --keep N``. Database credentials
are read from ``DATABASE_URL`` and never printed; PostgreSQL tools receive
libpq environment variables so passwords do not appear in process arguments.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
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


def _remove_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)


def _restore_sqlite(backup_file: Path, target: Path) -> Path | None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f"{target.name}.restore-tmp")
    previous = target.with_name(f"{target.name}.restore-old")
    if previous.exists():
        previous.unlink()
    had_target = target.exists()
    try:
        shutil.copy2(backup_file, temp)
        if had_target:
            os.replace(target, previous)
        try:
            os.replace(temp, target)
        except OSError:
            if had_target:
                os.replace(previous, target)
            raise
    finally:
        if temp.exists():
            temp.unlink()
    return previous if had_target else None


def _rollback_sqlite(previous: Path | None, target: Path) -> None:
    if target.exists():
        target.unlink()
    if previous is not None and previous.exists():
        os.replace(previous, target)


def _finalize_sqlite(previous: Path | None, target: Path) -> None:
    if previous is not None and previous.exists():
        previous.unlink()
    for suffix in ("-wal", "-shm"):
        stale = target.with_name(f"{target.name}{suffix}")
        if stale.exists():
            stale.unlink()


def _backup_uploads(source: Path, target: Path) -> bool:
    if not source.is_dir():
        return False
    shutil.copytree(source, target, dirs_exist_ok=True)
    return True


def _stage_uploads(source: Path, target: Path) -> Path:
    staging = target.with_name(f"{target.name}.restore-tmp")
    _remove_dir(staging)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copytree(source, staging)
    except Exception:
        _remove_dir(staging)
        raise
    return staging


def _commit_uploads(staging: Path, target: Path) -> None:
    previous = target.with_name(f"{target.name}.restore-old")
    _remove_dir(previous)
    had_target = target.exists()
    if had_target:
        os.replace(target, previous)
    try:
        os.replace(staging, target)
    except OSError:
        if had_target:
            os.replace(previous, target)
        raise
    _remove_dir(previous)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _uploads_digest(directory: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in directory.rglob("*") if p.is_file()):
        digest.update(path.relative_to(directory).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(_sha256_file(path).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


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
        database_name = SQLITE_BACKUP_NAME if sqlite_source is not None else POSTGRES_BACKUP_NAME
        manifest = {
            "format": 1,
            "created_at": datetime.now(UTC).isoformat(),
            "database": kind,
            "uploads_included": uploads_included,
            "database_sha256": _sha256_file(destination / database_name),
        }
        if uploads_included:
            manifest["uploads_sha256"] = _uploads_digest(destination / UPLOADS_BACKUP_NAME)
        (destination / MANIFEST_NAME).write_text(
            json.dumps(manifest, indent=2) + "\n",
            encoding="utf-8",
        )
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    return destination


def _database_backup_name(manifest: dict) -> str:
    backup_kind = manifest.get("database")
    if backup_kind == "sqlite":
        return SQLITE_BACKUP_NAME
    if backup_kind == "postgresql":
        return POSTGRES_BACKUP_NAME
    raise BackupError("Jenis database backup tidak dikenali.")


def _verify_legacy_database(database_file: Path, database_kind: str) -> None:
    """Check a pre-checksum backup structurally since no reference hash exists."""
    if database_kind == "sqlite":
        try:
            uri = f"{database_file.resolve().as_uri()}?mode=ro"
            with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
                rows = conn.execute("PRAGMA integrity_check").fetchall()
        except sqlite3.Error as exc:
            raise BackupError(f"Berkas database SQLite pada backup rusak: {database_file}") from exc
        if rows != [("ok",)]:
            raise BackupError(f"Berkas database SQLite pada backup rusak: {database_file}")
        return
    _run_tool(["pg_restore", "--list", str(database_file)], {})


def _verify_backup(backup_dir: Path, manifest: dict) -> tuple[Path, Path]:
    database_file = backup_dir / _database_backup_name(manifest)
    if not database_file.is_file():
        raise BackupError(f"Berkas database pada backup tidak ditemukan: {database_file}")
    expected_database = manifest.get("database_sha256")
    if expected_database:
        if _sha256_file(database_file) != expected_database:
            raise BackupError(f"Checksum database backup tidak cocok: {database_file}")
    else:
        _verify_legacy_database(database_file, manifest["database"])
    uploads_source = backup_dir / UPLOADS_BACKUP_NAME
    if manifest.get("uploads_included"):
        if not uploads_source.is_dir():
            raise BackupError(f"Folder unggahan pada backup tidak ditemukan: {uploads_source}")
        expected_uploads = manifest.get("uploads_sha256")
        if expected_uploads and _uploads_digest(uploads_source) != expected_uploads:
            raise BackupError(f"Checksum folder unggahan backup tidak cocok: {uploads_source}")
    return database_file, uploads_source


def verify(backup_dir: Path) -> None:
    """Validate manifest, database file, uploads presence, and recorded checksums."""
    _verify_backup(backup_dir, _read_manifest(backup_dir))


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
    database_file, uploads_source = _verify_backup(backup_dir, manifest)
    staged_uploads: Path | None = None
    previous_sqlite: Path | None = None
    sqlite_restored = False
    try:
        if manifest.get("uploads_included"):
            staged_uploads = _stage_uploads(uploads_source, uploads_target)
        if sqlite_target is not None:
            previous_sqlite = _restore_sqlite(database_file, sqlite_target)
            sqlite_restored = True
        else:
            pg_env = _postgres_env(url)
            _run_tool(
                [
                    "pg_restore",
                    "--clean",
                    "--if-exists",
                    "--no-owner",
                    "--exit-on-error",
                    "--dbname",
                    pg_env["PGDATABASE"],
                    str(database_file),
                ],
                pg_env,
            )
        if staged_uploads is not None:
            _commit_uploads(staged_uploads, uploads_target)
    except Exception as exc:
        if staged_uploads is not None and staged_uploads.exists():
            _remove_dir(staged_uploads)
        if sqlite_restored and sqlite_target is not None:
            _rollback_sqlite(previous_sqlite, sqlite_target)
        if isinstance(exc, OSError):
            raise BackupError(f"Gagal memulihkan berkas: {exc}") from exc
        raise
    if sqlite_target is not None:
        _finalize_sqlite(previous_sqlite, sqlite_target)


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
    verify_parser = subparsers.add_parser("verify", help="Periksa integritas backup")
    verify_parser.add_argument("backup_dir", type=Path, help="Folder backup yang akan diperiksa")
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
        elif args.command == "verify":
            verify(args.backup_dir)
            print(f"Backup valid: {args.backup_dir}")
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
