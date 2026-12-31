"""Post-deploy smoke checks for an operator-visible target URL.

Run with ``python -m app.verify_deploy https://kpf.example.com``. The script
performs plain HTTP GET requests without authentication and reports whether
the health endpoint, public pages, redirects, robots rules, and hardening
headers match the expected production behaviour.
"""

from __future__ import annotations

import argparse
import http.client
import json
import sys
from dataclasses import dataclass
from urllib.parse import urlsplit

DEFAULT_TIMEOUT_SECONDS = 10.0
USER_AGENT = "kpf-verify-deploy/1"

EXPECTED_CSP = {
    "default-src 'self'",
    "img-src 'self' data: https://tile.openstreetmap.org",
    "style-src 'self'",
    "script-src 'self'",
    "connect-src 'self'",
    "frame-ancestors 'none'",
    "base-uri 'self'",
    "form-action 'self'",
}

EXPECTED_ROBOTS_DISALLOWS = ("/internal", "/admin", "/nilai", "/akun", "/photos")


class VerifyError(Exception):
    """Invalid verification request or unsupported target URL."""


@dataclass(frozen=True)
class Target:
    scheme: str
    host: str
    port: int
    base_url: str


@dataclass(frozen=True)
class HttpResult:
    status: int
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


def _parse_target(base_url: str) -> Target:
    raw = (base_url or "").strip()
    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise VerifyError("Base URL harus diawali http:// atau https://.")
    if parts.username is not None or parts.password is not None:
        raise VerifyError("Base URL tidak boleh memuat kredensial.")
    if not parts.hostname:
        raise VerifyError("Base URL harus memuat host.")
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        raise VerifyError("Base URL harus tanpa path, query, atau fragment.")
    port = parts.port or (443 if scheme == "https" else 80)
    return Target(scheme, parts.hostname, port, f"{scheme}://{parts.hostname}:{port}")


def _connect(target: Target, timeout: float) -> http.client.HTTPConnection:
    if target.scheme == "https":
        return http.client.HTTPSConnection(target.host, target.port, timeout=timeout)
    if target.scheme == "http":
        return http.client.HTTPConnection(target.host, target.port, timeout=timeout)
    raise VerifyError("Base URL harus diawali http:// atau https://.")


def _get(target: Target, path: str, timeout: float) -> HttpResult:
    connection = _connect(target, timeout)
    try:
        connection.request(
            "GET",
            path,
            headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
        )
        response = connection.getresponse()
        body = response.read()
        headers = {key.lower(): value for key, value in response.getheaders()}
        return HttpResult(response.status, headers, body)
    finally:
        connection.close()


def _https_check(target: Target, allow_http: bool) -> Check:
    if target.scheme == "https":
        return Check("https", True, "target memakai HTTPS")
    if allow_http:
        return Check("https", True, "HTTP diizinkan eksplisit (--allow-http)")
    return Check(
        "https",
        False,
        "Target masih memakai HTTP; gunakan HTTPS atau --allow-http untuk uji lokal.",
    )


def _hsts_check(root: HttpResult) -> Check:
    value = root.headers.get("strict-transport-security", "")
    if "max-age=" in value.lower():
        return Check("hsts", True, value)
    return Check(
        "hsts", False, "Header Strict-Transport-Security (HSTS) hilang atau tanpa max-age."
    )


def _health_check(result: HttpResult) -> Check:
    if result.status != 200:
        return Check("health", False, f"GET /health mengembalikan {result.status}.")
    try:
        payload = json.loads(result.body)
    except (ValueError, UnicodeDecodeError):
        return Check("health", False, "Respons /health bukan JSON yang valid.")
    if not isinstance(payload, dict) or payload.get("status") != "ok":
        return Check("health", False, "JSON /health tidak berisi status 'ok'.")
    if payload.get("database") != "ok":
        return Check("health", False, "JSON /health tidak berisi database 'ok'.")
    return Check("health", True, "200 JSON status=ok database=ok")


def _status_check(name: str, path: str, result: HttpResult) -> Check:
    if result.status != 200:
        return Check(name, False, f"GET {path} mengembalikan {result.status}.")
    if not result.body.strip():
        return Check(name, False, f"GET {path} mengembalikan 200 tetapi body kosong.")
    return Check(name, True, f"200 GET {path}")


def _robots_check(result: HttpResult) -> Check:
    if result.status != 200:
        return Check("robots", False, f"GET /robots.txt mengembalikan {result.status}.")
    body = result.body.decode("utf-8", errors="replace")
    missing = [token for token in EXPECTED_ROBOTS_DISALLOWS if f"Disallow: {token}" not in body]
    if missing:
        return Check(
            "robots",
            False,
            "robots.txt tidak memblokir: " + ", ".join(missing),
        )
    return Check("robots", True, "Semua jalur privat diblokir")


def _redirect_check(name: str, path: str, result: HttpResult) -> Check:
    location = result.headers.get("location", "")
    if result.status != 303 or location != "/masuk":
        return Check(
            name,
            False,
            f"GET {path} mengembalikan {result.status} Location={location or '-'}; "
            "diharapkan 303 ke /masuk.",
        )
    return Check(name, True, "303 ke /masuk")


def _headers_check(result: HttpResult) -> Check:
    if result.status != 200:
        return Check(
            "security_headers",
            False,
            f"GET / mengembalikan {result.status}; header tidak dapat diperiksa.",
        )
    problems: list[str] = []
    if result.headers.get("x-content-type-options", "").lower() != "nosniff":
        problems.append("X-Content-Type-Options bukan nosniff")
    if result.headers.get("x-frame-options", "").upper() != "DENY":
        problems.append("X-Frame-Options bukan DENY")
    if result.headers.get("referrer-policy", "").lower() != "same-origin":
        problems.append("Referrer-Policy bukan same-origin")
    if "geolocation=(self)" not in result.headers.get("permissions-policy", ""):
        problems.append("Permissions-Policy hilang atau tidak membatasi geolocation")
    csp = result.headers.get("content-security-policy", "")
    if not csp:
        problems.append("Content-Security-Policy (CSP) hilang")
    else:
        missing_csp = sorted(part for part in EXPECTED_CSP if part not in csp)
        if missing_csp:
            problems.append("CSP tidak memuat: " + ", ".join(missing_csp))
    if problems:
        return Check("security_headers", False, "; ".join(problems))
    return Check("security_headers", True, "Semua header keamanan sesuai")


def _no_store_check(result: HttpResult) -> Check:
    cache_control = result.headers.get("cache-control", "").lower()
    if "no-store" not in cache_control:
        return Check(
            "no_store_admin",
            False,
            "Respons /admin tidak memakai Cache-Control: no-store.",
        )
    return Check("no_store_admin", True, cache_control)


def verify(
    base_url: str, *, timeout: float = DEFAULT_TIMEOUT_SECONDS, allow_http: bool = False
) -> list[Check]:
    target = _parse_target(base_url)
    paths = ["/health", "/", "/masuk", "/robots.txt", "/admin", "/internal"]
    responses: dict[str, HttpResult] = {}
    for path in paths:
        try:
            responses[path] = _get(target, path, timeout)
        except OSError as exc:
            return [Check("koneksi", False, f"Tidak dapat menghubungi target: {exc}")]

    checks = [_https_check(target, allow_http)]
    if target.scheme == "https":
        checks.append(_hsts_check(responses["/"]))
    checks.extend(
        [
            _health_check(responses["/health"]),
            _status_check("home", "/", responses["/"]),
            _status_check("login", "/masuk", responses["/masuk"]),
            _robots_check(responses["/robots.txt"]),
            _redirect_check("admin_redirect", "/admin", responses["/admin"]),
            _redirect_check("internal_redirect", "/internal", responses["/internal"]),
            _headers_check(responses["/"]),
            _no_store_check(responses["/admin"]),
        ]
    )
    return checks


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.verify_deploy",
        description="Verifikasi HTTP pascadeploy untuk kursi-pijat-finder.",
    )
    parser.add_argument("base_url", help="URL target, misal https://kpf.example.com")
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Batas waktu tiap permintaan dalam detik (default: 10).",
    )
    parser.add_argument(
        "--allow-http",
        action="store_true",
        help="Izinkan target HTTP tanpa TLS (hanya untuk uji lokal).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        _parse_target(args.base_url)
        checks = verify(args.base_url, timeout=args.timeout, allow_http=args.allow_http)
    except VerifyError as exc:
        print(f"Kesalahan: {exc}", file=sys.stderr)
        return 1

    for check in checks:
        label = "[OK]" if check.ok else "[GAGAL]"
        print(f"{label} {check.name}: {check.detail}")
    failed = [check for check in checks if not check.ok]
    if failed:
        print(f"{len(failed)} dari {len(checks)} pemeriksaan gagal.", file=sys.stderr)
        return 1
    print(f"Semua {len(checks)} pemeriksaan lulus.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
