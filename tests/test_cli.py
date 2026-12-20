"""CLI tests: bootstrapping the first admin without demo accounts (analysis 1.2)."""

import pytest
from sqlalchemy import select

from app import cli, models
from app.db import SessionLocal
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
