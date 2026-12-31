"""Production environment template stays in sync with the documented variables."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, _, value = stripped.partition("=")
        values[key.strip()] = value.strip()
    return values


def test_production_template_lists_every_documented_variable_and_safe_values():
    development = _parse_env_file(ROOT / ".env.example")
    production = _parse_env_file(ROOT / ".env.production.example")

    assert set(production) == set(development)
    assert production["APP_ENV"] == "production"
    assert production["COOKIE_SECURE"] == "1"
    assert production["ALLOW_DEMO_ACCOUNTS"] == "0"
    assert production["ALLOW_DATABASE_FALLBACK"] == "0"
    assert production["RATE_LIMIT_ENABLED"] == "1"
    assert production["FLASH_SECRET"] == ""
    assert production["DATABASE_URL"].startswith("postgresql://")


def test_production_template_passes_validation_once_secret_is_filled():
    template = _parse_env_file(ROOT / ".env.production.example")
    env = {**os.environ, **template}
    env.pop("FLASH_SECRET", None)

    def problems() -> str:
        return subprocess.run(
            [
                sys.executable,
                "-c",
                "from app import config; print(config.validate_runtime_config())",
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    assert "FLASH_SECRET" in problems()

    env["FLASH_SECRET"] = "s" * 48
    assert problems() == "[]"
