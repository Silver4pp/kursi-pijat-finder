"""Runtime configuration: environment parsing and startup validation."""

import pytest

from app import config


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1", True),
        ("true", True),
        ("YES", True),
        (" on ", True),
        ("0", False),
        ("off", False),
        ("", False),
    ],
)
def test_env_bool_parses_common_truthy_values(monkeypatch, raw, expected):
    monkeypatch.setenv("KPF_TEST_FLAG", raw)
    assert config._env_bool("KPF_TEST_FLAG", not expected) is expected


def test_env_int_falls_back_to_default_on_unparsable_value(monkeypatch):
    monkeypatch.setenv("KPF_TEST_NUMBER", "not-a-number")
    assert config._env_int("KPF_TEST_NUMBER", 7) == 7
    monkeypatch.setenv("KPF_TEST_NUMBER", "12")
    assert config._env_int("KPF_TEST_NUMBER", 7) == 12


def test_validate_runtime_config_accepts_the_test_environment():
    assert config.validate_runtime_config() == []


@pytest.mark.parametrize(
    "name",
    [
        "SESSION_COOKIE_DAYS",
        "RATE_LIMIT_LOGIN",
        "RATE_LIMIT_REGISTER",
        "RATE_LIMIT_RATING",
        "RATE_LIMIT_WINDOW_MINUTES",
        "STAGED_PHOTO_TTL_DAYS",
        "PORT",
    ],
)
def test_validate_runtime_config_reports_unparsable_numeric_env(monkeypatch, name):
    monkeypatch.setenv(name, "not-a-number")

    problems = config.validate_runtime_config()

    assert any(name in problem and "integer" in problem for problem in problems)


def test_validate_runtime_config_accepts_valid_numeric_env_strings(monkeypatch):
    monkeypatch.setenv("PORT", "8010")
    monkeypatch.setenv("RATE_LIMIT_LOGIN", " 12 ")

    assert config.validate_runtime_config() == []


def test_validate_runtime_config_reports_each_invalid_scalar(monkeypatch):
    monkeypatch.setattr(config, "SESSION_COOKIE_DAYS", 0)
    monkeypatch.setattr(config, "RATE_LIMIT_WINDOW_MINUTES", 0)
    monkeypatch.setattr(config, "RATE_LIMIT_LOGIN", -1)
    monkeypatch.setattr(config, "COOKIE_SAMESITE", "bogus")
    monkeypatch.setattr(config, "STAGED_PHOTO_TTL_DAYS", 0)
    monkeypatch.setattr(config, "PORT", 70000)
    monkeypatch.setattr(config, "LOG_LEVEL", "TRACE")

    problems = config.validate_runtime_config()

    assert any("SESSION_COOKIE_DAYS" in problem for problem in problems)
    assert any("RATE_LIMIT_WINDOW_MINUTES" in problem for problem in problems)
    assert any("RATE_LIMIT_*" in problem for problem in problems)
    assert any("COOKIE_SAMESITE" in problem for problem in problems)
    assert any("STAGED_PHOTO_TTL_DAYS" in problem for problem in problems)
    assert any("PORT" in problem for problem in problems)
    assert any("LOG_LEVEL" in problem for problem in problems)


def test_runtime_config_rejects_rate_limit_disabled_in_production(monkeypatch):
    monkeypatch.setattr(config, "IS_PRODUCTION", True)
    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    monkeypatch.setattr(config, "ALLOW_DEMO_ACCOUNTS", False)
    monkeypatch.setattr(config, "RATE_LIMIT_ENABLED", False)
    monkeypatch.setattr(config, "FLASH_SECRET", "test-flash-secret-0123456789abcdef")
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/app")

    problems = config.validate_runtime_config()

    assert any("RATE_LIMIT_ENABLED" in problem for problem in problems)


def test_runtime_config_requires_flash_secret_in_production(monkeypatch):
    monkeypatch.setattr(config, "IS_PRODUCTION", True)
    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    monkeypatch.setattr(config, "ALLOW_DEMO_ACCOUNTS", False)
    monkeypatch.setattr(config, "FLASH_SECRET", "")
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/app")

    problems = config.validate_runtime_config()

    assert any("FLASH_SECRET" in problem for problem in problems)

    monkeypatch.setattr(config, "FLASH_SECRET", "test-flash-secret-0123456789abcdef")
    assert config.validate_runtime_config() == []


def test_runtime_config_rejects_short_flash_secret_in_production(monkeypatch):
    monkeypatch.setattr(config, "IS_PRODUCTION", True)
    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    monkeypatch.setattr(config, "ALLOW_DEMO_ACCOUNTS", False)
    monkeypatch.setattr(config, "FLASH_SECRET", "short-secret")
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/app")

    problems = config.validate_runtime_config()
    assert any("FLASH_SECRET" in problem and "32" in problem for problem in problems)

    monkeypatch.setattr(config, "FLASH_SECRET", "test-flash-secret-0123456789abcdef")
    assert config.validate_runtime_config() == []
