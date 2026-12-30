"""Deployment CLI, run as `python -m app.cli <command>`.

First boot of the server creates the schema, applies migrations, and seeds
reference data, but deliberately creates no accounts unless demo mode is on.
`create-admin` is the supported way to create the first admin on a real
deployment. Passwords are only read from an interactive prompt, never from
command-line arguments, so they stay out of shell history and process lists.
"""

import argparse
import getpass
import sys

from sqlalchemy import select

from . import config, models
from .db import (
    REQUESTED_DATABASE_URL,
    Base,
    SessionLocal,
    engine,
    ensure_data_dirs,
    fallback_block_reason,
    fallback_warning,
    run_migrations,
)
from .security import hash_password, validate_password
from .seed import seed_database

NAME_MAX_LENGTH = 120
EMAIL_MAX_LENGTH = 254


def _is_interactive() -> bool:
    return sys.stdin.isatty()


def _read_password() -> str | None:
    password = getpass.getpass("Kata sandi admin: ")
    confirm = getpass.getpass("Ulangi kata sandi: ")
    if password != confirm:
        print("Konfirmasi kata sandi tidak sama.", file=sys.stderr)
        return None
    error = validate_password(password)
    if error:
        print(error, file=sys.stderr)
        return None
    return password


def _create_admin(name: str, email: str, password: str) -> int:
    ensure_data_dirs()
    Base.metadata.create_all(bind=engine)
    run_migrations()
    with SessionLocal() as db:
        seed_database(db)
        existing = db.scalar(select(models.User).where(models.User.email == email))
        if existing is not None:
            print(
                f"Email {email} sudah terdaftar; kata sandi tidak diubah.",
                file=sys.stderr,
            )
            return 1
        db.add(
            models.User(
                name=name,
                email=email,
                password_hash=hash_password(password),
                role="admin",
            )
        )
        db.commit()
    print(f"Akun admin {email} dibuat.")
    return 0


def _cmd_create_admin(args: argparse.Namespace) -> int:
    name = args.name.strip()
    email = args.email.strip().lower()
    if len(name) < 2 or "@" not in email:
        print("Nama minimal 2 karakter dan email harus valid.", file=sys.stderr)
        return 1
    if len(name) > NAME_MAX_LENGTH or len(email) > EMAIL_MAX_LENGTH:
        print("Nama atau email terlalu panjang.", file=sys.stderr)
        return 1
    problems = config.validate_runtime_config(REQUESTED_DATABASE_URL)
    if problems:
        print("Konfigurasi tidak valid:\n- " + "\n- ".join(problems), file=sys.stderr)
        return 1
    block_reason = fallback_block_reason(config.ALLOW_DATABASE_FALLBACK)
    if block_reason:
        print(block_reason, file=sys.stderr)
        return 1
    notice = fallback_warning()
    if notice:
        print(notice, file=sys.stderr)
    if not _is_interactive():
        print(
            "create-admin butuh terminal interaktif; "
            "kata sandi tidak pernah diterima lewat argumen.",
            file=sys.stderr,
        )
        return 1
    password = _read_password()
    if password is None:
        return 1
    return _create_admin(name, email, password)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    subparsers = parser.add_subparsers(dest="command", required=True)

    create_admin = subparsers.add_parser(
        "create-admin", help="Buat akun admin pertama pada database yang dikonfigurasi"
    )
    create_admin.add_argument("--name", required=True, help="Nama tampilan admin")
    create_admin.add_argument("--email", required=True, help="Email login admin")
    create_admin.set_defaults(handler=_cmd_create_admin)

    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
