import hashlib
import hmac
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
from datetime import UTC, datetime, timedelta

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
    """Small in-process sliding-window rate limiter keyed by arbitrary strings.

    Suitable for single-process deployments; a shared store is needed when the
    app runs behind several workers.
    """

    def __init__(self, max_events: int, window_seconds: float, max_keys: int = MAX_TRACKED_KEYS):
        self.max_events = max_events
        self.window_seconds = window_seconds
        self.max_keys = max_keys
        # Ordered from least to most recently attempted so the cap can evict
        # the oldest bucket in O(1) when new keys keep arriving.
        self._events: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            events = self._events.get(key)
            if events is None:
                if len(self._events) >= self.max_keys:
                    # Prefer dropping expired buckets from the oldest end before
                    # evicting the least recently used active bucket.
                    while self._events:
                        oldest = self._events[next(iter(self._events))]
                        if oldest and oldest[-1] > cutoff:
                            break
                        self._events.popitem(last=False)
                    if len(self._events) >= self.max_keys:
                        self._events.popitem(last=False)
                events = deque()
                self._events[key] = events
            else:
                self._events.move_to_end(key)
            while events and events[0] <= cutoff:
                events.popleft()
            if len(events) >= self.max_events:
                return False
            events.append(now)
            return True
