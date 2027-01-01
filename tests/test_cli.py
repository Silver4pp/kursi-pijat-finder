"""CLI tests: bootstrapping the first admin without demo accounts (analysis 1.2)."""

import runpy
import sys
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import cli, models
from app.db import REQUESTED_DATABASE_URL, SessionLocal
from app.security import validate_password, verify_password


def _run_cli(monkeypatch, replies: list[str], argv: list[str]) -> int:
    monkeypatch.setattr(cli, "_is_interactive", lambda: True)
    remaining = iter(replies)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(remaining))
    return cli.main(argv)


@pytest.mark.parametrize(
    ("password", "expected"),
    [
        ("Sandal99", None),
        ("ñúñú1234", None),
        ("a1" * 64, None),
        ("a1" * 64 + "x", "maksimal 128"),
        ("Pendek1", "minimal 8"),
        ("sandalyangpanjang", "huruf dan angka"),
        ("ñúñúñúñú", "huruf dan angka"),
        ("12345678", "huruf dan angka"),
    ],
)
def test_validate_password_matches_registration_policy(password, expected):
    result = validate_password(password)
    if expected is None:
        assert result is None
    else:
        assert result is not None
        assert expected in result


def test_create_admin_creates_admin_account(monkeypatch, capsys):
    email = "cli-admin@example.com"
    code = _run_cli(
        monkeypatch,
        ["Rahasia99", "Rahasia99"],
        ["create-admin", "--name", "Admin CLI", "--email", " CLI-Admin@Example.com "],
    )

    assert code == 0
    output = capsys.readouterr()
    assert email in output.out
    assert "Rahasia99" not in output.out
    assert "Rahasia99" not in output.err

    with SessionLocal() as db:
        user = db.scalar(select(models.User).where(models.User.email == email))
        assert user is not None
        assert user.name == "Admin CLI"
        assert user.role == "admin"
        assert user.is_active
        assert verify_password("Rahasia99", user.password_hash)


def test_create_admin_rejects_weak_password(monkeypatch):
    email = "cli-weak@example.com"
    code = _run_cli(
        monkeypatch,
        ["sandalyangpanjang", "sandalyangpanjang"],
        ["create-admin", "--name", "Admin Lemah", "--email", email],
    )

    assert code == 1
    with SessionLocal() as db:
        assert db.scalar(select(models.User).where(models.User.email == email)) is None


def test_create_admin_rejects_mismatched_confirmation(monkeypatch):
    email = "cli-mismatch@example.com"
    code = _run_cli(
        monkeypatch,
        ["Rahasia99", "Rahasia98"],
        ["create-admin", "--name", "Admin Beda", "--email", email],
    )

    assert code == 1
    with SessionLocal() as db:
        assert db.scalar(select(models.User).where(models.User.email == email)) is None


def test_create_admin_rejects_existing_email_without_changing_password(monkeypatch):
    with SessionLocal() as db:
        before = db.scalar(select(models.User).where(models.User.email == "admin@example.com"))
        original_hash = before.password_hash

    code = _run_cli(
        monkeypatch,
        ["GantiAdmin99", "GantiAdmin99"],
        ["create-admin", "--name", "Admin Baru", "--email", "admin@example.com"],
    )

    assert code == 1
    with SessionLocal() as db:
        after = db.scalar(select(models.User).where(models.User.email == "admin@example.com"))
        assert after.password_hash == original_hash
        assert verify_password("Admin123!", after.password_hash)


def test_create_admin_requires_interactive_terminal(monkeypatch):
    monkeypatch.setattr(cli, "_is_interactive", lambda: False)
    monkeypatch.setattr(
        "getpass.getpass",
        lambda prompt="": pytest.fail("getpass must not run without a terminal"),
    )

    code = cli.main(["create-admin", "--name", "Admin TTY", "--email", "cli-tty@example.com"])

    assert code == 1
    with SessionLocal() as db:
        assert (
            db.scalar(select(models.User).where(models.User.email == "cli-tty@example.com")) is None
        )


def test_create_admin_refuses_invalid_runtime_config(monkeypatch, capsys):
    email = "cli-config@example.com"
    seen: dict[str, str | None] = {}

    def invalid(url):
        seen["url"] = url
        return ["COOKIE_SECURE must be 1 in production"]

    monkeypatch.setattr(cli.config, "validate_runtime_config", invalid)
    monkeypatch.setattr(cli, "_is_interactive", lambda: pytest.fail("must not prompt"))

    code = cli.main(["create-admin", "--name", "Admin Config", "--email", email])

    assert code == 1
    assert seen["url"] == REQUESTED_DATABASE_URL
    err = capsys.readouterr().err
    assert "Konfigurasi tidak valid" in err
    assert "COOKIE_SECURE must be 1 in production" in err
    with SessionLocal() as db:
        assert db.scalar(select(models.User).where(models.User.email == email)) is None


def test_create_admin_refuses_blocked_database_fallback(monkeypatch, capsys):
    email = "cli-blocked-fallback@example.com"
    monkeypatch.setattr(
        cli,
        "fallback_block_reason",
        lambda allow: "Database eksternal tidak dapat dihubungi dan ALLOW_DATABASE_FALLBACK=0.",
    )
    monkeypatch.setattr(cli, "_is_interactive", lambda: pytest.fail("must not prompt"))

    code = cli.main(["create-admin", "--name", "Admin Fallback", "--email", email])

    assert code == 1
    err = capsys.readouterr().err
    assert "ALLOW_DATABASE_FALLBACK=0" in err
    with SessionLocal() as db:
        assert db.scalar(select(models.User).where(models.User.email == email)) is None


def test_create_admin_warns_when_database_fallback_is_allowed(monkeypatch, capsys):
    email = "cli-fallback-warning@example.com"
    monkeypatch.setattr(
        cli,
        "fallback_warning",
        lambda: "Database eksternal tidak terjangkau; aplikasi memakai SQLite lokal.",
    )

    code = _run_cli(
        monkeypatch,
        ["Rahasia99", "Rahasia99"],
        ["create-admin", "--name", "Admin Warn", "--email", email],
    )

    assert code == 0
    err = capsys.readouterr().err
    assert "memakai SQLite lokal" in err
    with SessionLocal() as db:
        assert db.scalar(select(models.User).where(models.User.email == email)) is not None


def test_is_interactive_reads_stdin_tty(monkeypatch):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    assert cli._is_interactive() is True
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert cli._is_interactive() is False


def test_create_admin_rejects_short_name_or_invalid_email(capsys):
    for name, email in (("A", "valid@example.com"), ("Admin", "bukan-email")):
        code = cli.main(["create-admin", "--name", name, "--email", email])
        assert code == 1
    output = capsys.readouterr()
    assert "Nama minimal 2 karakter dan email harus valid." in output.err


def test_create_admin_rejects_oversized_name_or_email(capsys):
    long_email = "a" * 250 + "@example.com"
    for name, email in (("N" * 121, "valid@example.com"), ("Admin", long_email)):
        code = cli.main(["create-admin", "--name", name, "--email", email])
        assert code == 1
        with SessionLocal() as db:
            assert db.scalar(select(models.User).where(models.User.email == email.lower())) is None
    output = capsys.readouterr()
    assert "Nama atau email terlalu panjang." in output.err


def test_cleanup_runs_purges_and_reports_counts(monkeypatch, capsys):
    calls: list[object] = []
    monkeypatch.setattr(cli, "ensure_data_dirs", lambda: calls.append("dirs"))
    monkeypatch.setattr(cli, "run_migrations", lambda: calls.append("migrations"))
    monkeypatch.setattr(
        cli.Base.metadata,
        "create_all",
        lambda bind: calls.append("create_all"),
    )
    monkeypatch.setattr(
        cli.services,
        "purge_expired_auth_records",
        lambda db: calls.append("auth") or 4,
    )
    monkeypatch.setattr(
        cli.services,
        "purge_stale_staged_photos",
        lambda db, ttl: calls.append(("photos", ttl)) or 2,
    )
    monkeypatch.setattr(cli.config, "STAGED_PHOTO_TTL_DAYS", 45)

    code = cli.main(["cleanup"])

    assert code == 0
    assert calls == ["dirs", "create_all", "migrations", "auth", ("photos", 45)]
    out = capsys.readouterr().out
    assert "4 sesi/subjek anonim" in out
    assert "2 foto usulan" in out


def test_cleanup_refuses_invalid_runtime_config(monkeypatch, capsys):
    monkeypatch.setattr(
        cli.config,
        "validate_runtime_config",
        lambda url: ["COOKIE_SECURE must be 1 in production"],
    )
    monkeypatch.setattr(
        cli,
        "ensure_data_dirs",
        lambda: pytest.fail("cleanup must not touch the database on invalid config"),
    )

    code = cli.main(["cleanup"])

    assert code == 1
    err = capsys.readouterr().err
    assert "Konfigurasi tidak valid" in err
    assert "COOKIE_SECURE must be 1 in production" in err


def test_cleanup_refuses_blocked_database_fallback(monkeypatch, capsys):
    monkeypatch.setattr(
        cli,
        "fallback_block_reason",
        lambda allow: "Database eksternal tidak dapat dihubungi dan ALLOW_DATABASE_FALLBACK=0.",
    )
    monkeypatch.setattr(
        cli,
        "ensure_data_dirs",
        lambda: pytest.fail("cleanup must not touch the database when fallback is blocked"),
    )

    code = cli.main(["cleanup"])

    assert code == 1
    assert "ALLOW_DATABASE_FALLBACK=0" in capsys.readouterr().err


def test_cli_module_entrypoint_exits_with_status(monkeypatch):
    monkeypatch.setattr(
        sys,
        "argv",
        ["python -m app.cli", "create-admin", "--name", "A", "--email", "x@example.com"],
    )
    with (
        pytest.warns(RuntimeWarning, match="found in sys.modules"),
        pytest.raises(SystemExit) as excinfo,
    ):
        runpy.run_module("app.cli", run_name="__main__")
    assert excinfo.value.code == 1
