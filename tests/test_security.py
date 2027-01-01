"""Security helpers: password hashing and shared-store rate limiting."""

import hashlib
import threading

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import models
from app.security import SlidingWindowLimiter, hash_password, verify_password


def _key_hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _stored_keys(engine, scope: str = "login") -> list[str]:
    with sessionmaker(bind=engine)() as db:
        return list(
            db.scalars(
                select(models.RateLimitBucket.key_hash)
                .where(models.RateLimitBucket.scope == scope)
                .order_by(models.RateLimitBucket.updated_at)
            ).all()
        )


@pytest.fixture
def limiter_engine(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'limits.db'}")
    models.RateLimitBucket.__table__.create(engine)
    yield engine
    engine.dispose()


def test_hash_password_roundtrip_and_wrong_password():
    encoded = hash_password("Rahasia99")
    assert encoded.startswith("pbkdf2_sha256$")
    assert verify_password("Rahasia99", encoded) is True
    assert verify_password("Rahasia98", encoded) is False


@pytest.mark.parametrize(
    "encoded",
    [
        "",
        "not-a-hash",
        "pbkdf2_sha256$310000$00",
        "md5$1000$00$00",
        "pbkdf2_sha256$not-a-number$00$00",
        "pbkdf2_sha256$1000$zz$00",
        "pbkdf2_sha256$1000$00$zz",
    ],
)
def test_verify_password_rejects_malformed_hash(encoded):
    assert verify_password("Rahasia99", encoded) is False


def test_limiter_blocks_after_limit_and_releases_after_window(limiter_engine):
    now = [1000.0]
    factory = sessionmaker(bind=limiter_engine, expire_on_commit=False)
    limiter = SlidingWindowLimiter(
        max_events=2,
        window_seconds=10,
        scope="login",
        session_factory=factory,
        clock=lambda: now[0],
    )

    assert limiter.allow("ip") is True
    now[0] += 1
    assert limiter.allow("ip") is True
    now[0] += 1
    assert limiter.allow("ip") is False

    now[0] += 11  # both recorded events have left the window
    assert limiter.allow("ip") is True


def test_limiter_bounds_tracked_buckets_and_prunes_expired_ones(limiter_engine):
    now = [1000.0]
    factory = sessionmaker(bind=limiter_engine, expire_on_commit=False)
    limiter = SlidingWindowLimiter(
        max_events=1,
        window_seconds=10,
        max_keys=3,
        scope="login",
        session_factory=factory,
        clock=lambda: now[0],
    )

    for index in range(5):
        now[0] += 1
        assert limiter.allow(f"ip-{index}") is True
    assert _stored_keys(limiter_engine) == [_key_hash(f"ip-{index}") for index in (2, 3, 4)]

    # A blocked attempt still refreshes the key's recency, so the next new key
    # evicts the least recently used bucket instead of this one.
    now[0] += 1
    assert limiter.allow("ip-2") is False
    assert _stored_keys(limiter_engine) == [_key_hash(f"ip-{index}") for index in (3, 4, 2)]
    now[0] += 1
    assert limiter.allow("ip-5") is True
    assert _stored_keys(limiter_engine) == [_key_hash(f"ip-{index}") for index in (4, 2, 5)]

    now[0] += 60  # every recorded event has expired
    assert limiter.allow("fresh-ip") is True
    assert _stored_keys(limiter_engine) == [_key_hash("fresh-ip")]


def test_limiter_state_is_shared_across_worker_engines(tmp_path):
    db_path = tmp_path / "shared.db"
    first_engine = create_engine(f"sqlite:///{db_path}")
    second_engine = create_engine(f"sqlite:///{db_path}")
    models.RateLimitBucket.__table__.create(first_engine)
    now = [5000.0]
    worker_a = SlidingWindowLimiter(
        max_events=2,
        window_seconds=10,
        scope="rating",
        session_factory=sessionmaker(bind=first_engine, expire_on_commit=False),
        clock=lambda: now[0],
    )
    worker_b = SlidingWindowLimiter(
        max_events=2,
        window_seconds=10,
        scope="rating",
        session_factory=sessionmaker(bind=second_engine, expire_on_commit=False),
        clock=lambda: now[0],
    )
    try:
        assert worker_a.allow("rating:203.0.113.5") is True
        now[0] += 1
        assert worker_a.allow("rating:203.0.113.5") is True
        now[0] += 1
        assert worker_b.allow("rating:203.0.113.5") is False

        stored = _stored_keys(second_engine, scope="rating")
        assert stored == [_key_hash("rating:203.0.113.5")]
        assert "rating:203.0.113.5" not in stored

        now[0] += 11
        assert worker_b.allow("rating:203.0.113.5") is True
    finally:
        first_engine.dispose()
        second_engine.dispose()


def test_limiter_serializes_concurrent_worker_attempts(tmp_path):
    db_path = tmp_path / "concurrent.db"
    first_engine = create_engine(f"sqlite:///{db_path}", connect_args={"timeout": 10})
    second_engine = create_engine(f"sqlite:///{db_path}", connect_args={"timeout": 10})
    models.RateLimitBucket.__table__.create(first_engine)
    limiters = [
        SlidingWindowLimiter(
            max_events=1,
            window_seconds=10,
            scope="login",
            session_factory=sessionmaker(bind=engine, expire_on_commit=False),
            clock=lambda: 1000.0,
        )
        for engine in (first_engine, second_engine)
    ]
    barrier = threading.Barrier(2)
    results = []

    def attempt(limiter):
        barrier.wait(timeout=5)
        results.append(limiter.allow("ip"))

    try:
        threads = [threading.Thread(target=attempt, args=(limiter,)) for limiter in limiters]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        assert sorted(results) == [False, True]
    finally:
        first_engine.dispose()
        second_engine.dispose()


def test_limiter_clear_only_removes_its_scope(limiter_engine):
    factory = sessionmaker(bind=limiter_engine, expire_on_commit=False)
    login = SlidingWindowLimiter(5, 60, scope="login", session_factory=factory, clock=lambda: 1.0)
    rating = SlidingWindowLimiter(5, 60, scope="rating", session_factory=factory, clock=lambda: 1.0)
    login.allow("ip")
    rating.allow("ip")

    login.clear()

    assert _stored_keys(limiter_engine, scope="login") == []
    assert _stored_keys(limiter_engine, scope="rating") == [_key_hash("ip")]


def test_limiter_fails_open_when_shared_store_is_unavailable(caplog):
    def broken_factory():
        raise RuntimeError("database tidak tersedia")

    limiter = SlidingWindowLimiter(1, 10, scope="login", session_factory=broken_factory)
    with caplog.at_level("WARNING"):
        assert limiter.allow("ip") is True
    assert "RuntimeError" in caplog.text


def test_limiter_has_a_default_key_cap():
    limiter = SlidingWindowLimiter(max_events=1, window_seconds=10)
    assert limiter.max_keys == 4096
