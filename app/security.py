import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from . import models
from .db import SessionLocal

logger = logging.getLogger("kpf")

PBKDF2_ITERATIONS = 310_000
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128
MAX_TRACKED_KEYS = 4096


def utcnow():
    return datetime.now(UTC)


def validate_password(password: str) -> str | None:
    """Return an error message when a password breaks the shared policy.

    Registration and the admin CLI both call this so the rules stay identical.
    """
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Kata sandi minimal {MIN_PASSWORD_LENGTH} karakter."
    if len(password) > MAX_PASSWORD_LENGTH:
        return f"Kata sandi maksimal {MAX_PASSWORD_LENGTH} karakter."
    if not any(ch.isalpha() for ch in password) or not re.search(r"\d", password):
        return "Kata sandi harus mengandung huruf dan angka."
    return None


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_hex, expected_hex = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), bytes.fromhex(salt_hex), int(iterations)
        )
        return hmac.compare_digest(digest.hex(), expected_hex)
    except (ValueError, TypeError):
        return False


def token_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


def session_expiry(days: int = 14):
    return utcnow() + timedelta(days=days)


class SlidingWindowLimiter:
    """Sliding-window rate limiter backed by the shared application database.

    Every worker reads and writes the same ``rate_limit_buckets`` rows, so
    limits hold behind multi-worker servers running against SQLite or
    PostgreSQL. Each key is stored as a SHA-256 hash instead of a raw IP.
    Database failures fail open with a warning so a storage hiccup cannot turn
    the login/rating forms into an outage.
    """

    def __init__(
        self,
        max_events: int,
        window_seconds: float,
        max_keys: int = MAX_TRACKED_KEYS,
        *,
        scope: str = "default",
        session_factory=None,
        clock=None,
    ):
        self.max_events = max_events
        self.window_seconds = window_seconds
        self.max_keys = max_keys
        self.scope = scope
        self._session_factory = session_factory or SessionLocal
        self._clock = clock or time.time

    @staticmethod
    def _hash_key(key: str) -> str:
        return hashlib.sha256(key.encode("utf-8")).hexdigest()

    def _lock_bucket(self, session: Session, key_hash: str, now: float) -> None:
        """Serialize workers on one bucket before reading its event list.

        The no-op UPDATE takes SQLite's write lock or PostgreSQL's row lock.
        A missing bucket is inserted with ON CONFLICT DO NOTHING so a worker
        that loses the insert race waits on the unique key instead of failing,
        then takes the row lock before reading.
        """
        condition = (
            models.RateLimitBucket.scope == self.scope,
            models.RateLimitBucket.key_hash == key_hash,
        )
        lock_statement = (
            update(models.RateLimitBucket)
            .where(*condition)
            .values(updated_at=models.RateLimitBucket.updated_at)
            .execution_options(synchronize_session=False)
        )
        if session.execute(lock_statement).rowcount:
            return
        dialect = session.get_bind().dialect.name
        insert_fn = pg_insert if dialect == "postgresql" else sqlite_insert
        session.execute(
            insert_fn(models.RateLimitBucket)
            .values(scope=self.scope, key_hash=key_hash, events="[]", updated_at=now)
            .on_conflict_do_nothing(index_elements=["scope", "key_hash"])
        )
        session.execute(lock_statement)

    def _allow(self, session: Session, key_hash: str, now: float) -> bool:
        cutoff = now - self.window_seconds
        self._lock_bucket(session, key_hash, now)
        row = session.execute(
            select(models.RateLimitBucket).where(
                models.RateLimitBucket.scope == self.scope,
                models.RateLimitBucket.key_hash == key_hash,
            )
        ).scalar_one()
        events = [float(ts) for ts in json.loads(row.events or "[]")]
        events = [ts for ts in events if ts > cutoff]
        allowed = len(events) < self.max_events
        if allowed:
            events.append(now)
        row.events = json.dumps(events)
        row.updated_at = now
        session.flush()
        session.execute(
            delete(models.RateLimitBucket).where(
                models.RateLimitBucket.scope == self.scope,
                models.RateLimitBucket.updated_at <= cutoff,
                models.RateLimitBucket.key_hash != key_hash,
            )
        )
        count = session.scalar(
            select(func.count())
            .select_from(models.RateLimitBucket)
            .where(models.RateLimitBucket.scope == self.scope)
        )
        if count > self.max_keys:
            excess = count - self.max_keys
            stale = session.scalars(
                select(models.RateLimitBucket.key_hash)
                .where(
                    models.RateLimitBucket.scope == self.scope,
                    models.RateLimitBucket.key_hash != key_hash,
                )
                .order_by(models.RateLimitBucket.updated_at)
                .limit(excess)
            ).all()
            if stale:
                session.execute(
                    delete(models.RateLimitBucket).where(
                        models.RateLimitBucket.scope == self.scope,
                        models.RateLimitBucket.key_hash.in_(stale),
                    )
                )
        return allowed

    def allow(self, key: str) -> bool:
        key_hash = self._hash_key(key)
        now = self._clock()
        try:
            with self._session_factory() as session:
                allowed = self._allow(session, key_hash, now)
                session.commit()
            return allowed
        except Exception as exc:
            logger.warning(
                "Pembatas laju tidak dapat memeriksa penyimpanan bersama: %s",
                exc.__class__.__name__,
            )
            return True

    def clear(self) -> None:
        with self._session_factory() as session:
            session.execute(
                delete(models.RateLimitBucket).where(models.RateLimitBucket.scope == self.scope)
            )
            session.commit()
