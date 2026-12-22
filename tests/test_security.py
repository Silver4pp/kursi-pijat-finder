"""Security helpers: password hashing verification and rate-limiter state hygiene."""

import time

import pytest

from app.security import SlidingWindowLimiter, hash_password, verify_password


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


def test_limiter_blocks_after_limit_and_releases_after_window(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    limiter = SlidingWindowLimiter(max_events=2, window_seconds=10)

    assert limiter.allow("ip") is True
    assert limiter.allow("ip") is True
    assert limiter.allow("ip") is False

    now[0] += 11  # both recorded events have left the window
    assert limiter.allow("ip") is True


def test_limiter_prunes_expired_buckets_when_many_keys_rotate(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    limiter = SlidingWindowLimiter(max_events=1, window_seconds=10)

    for index in range(4097):
        assert limiter.allow(f"ip-{index}") is True
    assert len(limiter._events) > 4096

    now[0] += 60  # every recorded event has expired
    assert limiter.allow("fresh-ip") is True
    assert set(limiter._events) == {"fresh-ip"}
