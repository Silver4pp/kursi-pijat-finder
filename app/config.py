"""Runtime configuration read from environment variables.

Keep this module dependency-free so it can be imported before the app.
"""

import os


def _env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
IS_PRODUCTION = APP_ENV == "production"

# Demo accounts carry known passwords. They are created only when this flag is
# explicitly enabled, never because a deployment forgot to set APP_ENV.
ALLOW_DEMO_ACCOUNTS = _env_bool("ALLOW_DEMO_ACCOUNTS")

# When an external DATABASE_URL cannot be reached, the app can start on a local
# SQLite file instead. Production defaults to failing fast: an empty local
# database would otherwise look like a healthy deployment with lost data.
ALLOW_DATABASE_FALLBACK = _env_bool("ALLOW_DATABASE_FALLBACK", not IS_PRODUCTION)

# Set COOKIE_SECURE=1 in production so session cookies are only sent over HTTPS.
# Defaults to off because local development and the test client run over HTTP.
COOKIE_SECURE = _env_bool("COOKIE_SECURE")
COOKIE_SAMESITE = os.getenv("COOKIE_SAMESITE", "lax").strip().lower() or "lax"
SESSION_COOKIE_DAYS = _env_int("SESSION_COOKIE_DAYS", 14)
# Signs the short-lived flash cookie. When empty, a random per-process key is
# used; production must set a shared value so every worker verifies the same
# signatures.
FLASH_SECRET = os.getenv("FLASH_SECRET", "").strip()

# Per-IP abuse guards for public form endpoints. Disable with RATE_LIMIT_ENABLED=0.
RATE_LIMIT_ENABLED = _env_bool("RATE_LIMIT_ENABLED", True)
RATE_LIMIT_LOGIN = _env_int("RATE_LIMIT_LOGIN", 10)  # attempts per window
RATE_LIMIT_REGISTER = _env_int("RATE_LIMIT_REGISTER", 5)
RATE_LIMIT_RATING = _env_int("RATE_LIMIT_RATING", 20)
RATE_LIMIT_WINDOW_MINUTES = _env_int("RATE_LIMIT_WINDOW_MINUTES", 15)

# Only trust X-Forwarded-For when the direct peer is a proxy we control;
# otherwise the header is user input and lets clients rotate rate-limit keys.
# Comma-separated list, e.g. TRUSTED_PROXIES="10.0.0.1,10.0.0.2".
TRUSTED_PROXIES = {ip.strip() for ip in os.getenv("TRUSTED_PROXIES", "").split(",") if ip.strip()}

# Staged proposal photos that were never reviewed are deleted after this many days.
STAGED_PHOTO_TTL_DAYS = _env_int("STAGED_PHOTO_TTL_DAYS", 30)

# Level for the application logger. Uvicorn configures only its own loggers, so the
# app has to install its own handler or logger.info() is dropped on the floor.
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO"

# Bind address for `python app/main.py`. Uvicorn started from the CLI takes its
# own --host/--port, so these only apply to the direct-entry path.
HOST = os.getenv("HOST", "127.0.0.1").strip() or "127.0.0.1"
PORT = _env_int("PORT", 8001)

_VALID_SAMESITE = {"lax", "strict", "none"}
_VALID_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
FLASH_SECRET_MIN_LENGTH = 32
_NUMERIC_ENV_NAMES = (
    "SESSION_COOKIE_DAYS",
    "RATE_LIMIT_LOGIN",
    "RATE_LIMIT_REGISTER",
    "RATE_LIMIT_RATING",
    "RATE_LIMIT_WINDOW_MINUTES",
    "STAGED_PHOTO_TTL_DAYS",
    "PORT",
)


def validate_runtime_config(database_url: str | None = None) -> list[str]:
    """Return blocking configuration problems. An empty list means safe to start.

    Called once at startup so a misconfigured deployment fails loudly instead of
    running with insecure defaults. ``database_url`` is the URL the operator
    requested (before any unreachable-database fallback), so the checks judge
    intent rather than the SQLite file a failed connection may have fallen back
    to; when omitted, the raw environment is read instead.
    """
    problems: list[str] = []

    for name in _NUMERIC_ENV_NAMES:
        raw = os.getenv(name)
        if raw is None:
            continue
        try:
            int(raw)
        except ValueError:
            problems.append(f"{name} must be an integer, got {raw!r}.")

    if SESSION_COOKIE_DAYS <= 0:
        problems.append("SESSION_COOKIE_DAYS must be greater than 0.")
    if RATE_LIMIT_WINDOW_MINUTES <= 0:
        problems.append("RATE_LIMIT_WINDOW_MINUTES must be greater than 0.")
    if any(value < 0 for value in (RATE_LIMIT_LOGIN, RATE_LIMIT_REGISTER, RATE_LIMIT_RATING)):
        problems.append("RATE_LIMIT_* values must not be negative.")
    if COOKIE_SAMESITE not in _VALID_SAMESITE:
        problems.append(
            f"COOKIE_SAMESITE must be one of {sorted(_VALID_SAMESITE)}, got {COOKIE_SAMESITE!r}."
        )
    if COOKIE_SAMESITE == "none" and not COOKIE_SECURE:
        problems.append(
            "COOKIE_SAMESITE=none requires COOKIE_SECURE=1; browsers reject the cookie otherwise."
        )
    if STAGED_PHOTO_TTL_DAYS <= 0:
        problems.append("STAGED_PHOTO_TTL_DAYS must be greater than 0.")
    if not 1 <= PORT <= 65535:
        problems.append(f"PORT must be between 1 and 65535, got {PORT}.")
    if LOG_LEVEL not in _VALID_LOG_LEVELS:
        problems.append(f"LOG_LEVEL must be one of {sorted(_VALID_LOG_LEVELS)}, got {LOG_LEVEL!r}.")

    if IS_PRODUCTION:
        if not COOKIE_SECURE:
            problems.append(
                "COOKIE_SECURE must be 1 in production: session cookies would otherwise "
                "travel over plain HTTP."
            )
        if not os.getenv("DATABASE_URL"):
            problems.append(
                "DATABASE_URL must be set in production; the default is a local SQLite file."
            )
        if not RATE_LIMIT_ENABLED:
            problems.append(
                "RATE_LIMIT_ENABLED must stay on in production (it is the brute-force guard)."
            )
        if not FLASH_SECRET:
            problems.append(
                "FLASH_SECRET must be set in production: flash cookies would otherwise be "
                "signed with a per-process key other workers cannot verify."
            )
        elif len(FLASH_SECRET) < FLASH_SECRET_MIN_LENGTH:
            problems.append(
                f"FLASH_SECRET must be at least {FLASH_SECRET_MIN_LENGTH} characters in "
                "production so the flash cookie signature cannot be guessed."
            )
        if ALLOW_DEMO_ACCOUNTS:
            problems.append(
                "ALLOW_DEMO_ACCOUNTS=1 seeds admin@example.com with a known password. "
                "Remove it before going live."
            )

    # A non-SQLite database strongly implies a real deployment. Refuse to run it
    # while APP_ENV was never set explicitly: the production guardrails above
    # would then never be declared. APP_ENV explicitly set (development, test,
    # or production) is a deliberate choice, so an external database such as
    # Supabase may be used with it in any of those modes.
    if database_url is None:
        database_url = (os.getenv("DATABASE_URL") or "").strip()
    if (
        not IS_PRODUCTION
        and database_url
        and not database_url.startswith("sqlite")
        and not (os.getenv("APP_ENV") or "").strip()
    ):
        problems.append(
            "DATABASE_URL is not SQLite but APP_ENV is not set. "
            "Set APP_ENV=production for a deployment, or APP_ENV=development "
            "to use an external database locally."
        )

    return problems
