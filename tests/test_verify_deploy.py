"""Operator smoke verification for a deployed target."""

import json
import runpy
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import verify_deploy as kpf_verify
from app.verify_deploy import Check, HttpResult, Target

GOOD_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "same-origin",
    "permissions-policy": "geolocation=(self), camera=(), microphone=()",
    "content-security-policy": (
        "default-src 'self'; img-src 'self' data: https://tile.openstreetmap.org; "
        "style-src 'self'; script-src 'self'; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    ),
    "strict-transport-security": "max-age=31536000; includeSubDomains",
    "cache-control": "no-store, private",
}


def _good_responses() -> dict[str, HttpResult]:
    return {
        "/health": HttpResult(
            200, {}, json.dumps({"status": "ok", "database": "ok"}).encode("utf-8")
        ),
        "/": HttpResult(200, GOOD_HEADERS, b"<html>beranda</html>"),
        "/masuk": HttpResult(200, GOOD_HEADERS, b"<html>masuk</html>"),
        "/robots.txt": HttpResult(
            200,
            {},
            (
                b"User-agent: *\n"
                b"Disallow: /internal\n"
                b"Disallow: /admin\n"
                b"Disallow: /nilai\n"
                b"Disallow: /akun\n"
                b"Disallow: /photos\n"
            ),
        ),
        "/admin": HttpResult(303, {**GOOD_HEADERS, "location": "/masuk"}, b""),
        "/internal": HttpResult(303, {**GOOD_HEADERS, "location": "/masuk"}, b""),
    }


def _install_responses(monkeypatch, responses):
    seen: list[str] = []

    def fake_get(target, path, timeout):
        seen.append(path)
        return responses[path]

    monkeypatch.setattr(kpf_verify, "_get", fake_get)
    return seen


def test_verify_passes_http_when_explicitly_allowed(monkeypatch):
    seen = _install_responses(monkeypatch, _good_responses())

    checks = kpf_verify.verify("http://127.0.0.1:8001", allow_http=True)

    assert all(check.ok for check in checks)
    assert [check.name for check in checks] == [
        "https",
        "health",
        "home",
        "login",
        "robots",
        "admin_redirect",
        "internal_redirect",
        "security_headers",
        "no_store_admin",
    ]
    assert set(seen) == {"/health", "/", "/masuk", "/robots.txt", "/admin", "/internal"}


def test_verify_requires_https_by_default(monkeypatch):
    _install_responses(monkeypatch, _good_responses())

    checks = kpf_verify.verify("http://127.0.0.1:8001")

    failed = [check for check in checks if not check.ok]
    assert [check.name for check in failed] == ["https"]
    assert "HTTPS" in failed[0].detail


def test_verify_https_requires_hsts_header(monkeypatch):
    responses = _good_responses()
    _install_responses(monkeypatch, responses)

    checks = kpf_verify.verify("https://kpf.example.com")
    assert all(check.ok for check in checks)
    assert "hsts" in [check.name for check in checks]

    responses["/"] = HttpResult(
        200, {k: v for k, v in GOOD_HEADERS.items() if k != "strict-transport-security"}, b"ok"
    )
    checks = kpf_verify.verify("https://kpf.example.com")
    failed = [check for check in checks if not check.ok]
    assert [check.name for check in failed] == ["hsts"]


def test_verify_reports_actionable_failures(monkeypatch):
    responses = _good_responses()
    responses["/health"] = HttpResult(500, {}, b"database down")
    responses["/"] = HttpResult(200, {"x-frame-options": "SAMEORIGIN"}, b"ok")
    responses["/masuk"] = HttpResult(404, {}, b"")
    responses["/robots.txt"] = HttpResult(200, {}, b"User-agent: *\nDisallow: /internal\n")
    responses["/admin"] = HttpResult(200, GOOD_HEADERS, b"dashboard bocor")
    responses["/internal"] = HttpResult(302, {"location": "/"}, b"")
    _install_responses(monkeypatch, responses)

    checks = kpf_verify.verify("https://kpf.example.com", allow_http=True)
    by_name = {check.name: check for check in checks}

    assert checks[0].name == "https" and checks[0].ok
    assert not by_name["health"].ok and "500" in by_name["health"].detail
    assert not by_name["login"].ok and "404" in by_name["login"].detail
    assert not by_name["robots"].ok
    for missing in ("/admin", "/nilai", "/akun", "/photos"):
        assert missing in by_name["robots"].detail
    assert not by_name["admin_redirect"].ok
    assert not by_name["internal_redirect"].ok
    assert not by_name["security_headers"].ok
    for missing in (
        "X-Frame-Options",
        "Referrer-Policy",
        "Permissions-Policy",
        "Content-Security-Policy",
    ):
        assert missing in by_name["security_headers"].detail

    responses = _good_responses()
    responses["/"] = HttpResult(200, GOOD_HEADERS, b"")
    responses["/robots.txt"] = HttpResult(500, {}, b"")
    _install_responses(monkeypatch, responses)
    checks = kpf_verify.verify("https://kpf.example.com")
    by_name = {check.name: check for check in checks}
    assert not by_name["home"].ok
    assert not by_name["robots"].ok and "500" in by_name["robots"].detail


def test_verify_reports_missing_csp_directive_and_cache_control(monkeypatch):
    responses = _good_responses()
    broken_headers = dict(GOOD_HEADERS)
    broken_headers["content-security-policy"] = "default-src 'self'"
    broken_headers.pop("cache-control", None)
    responses["/"] = HttpResult(200, broken_headers, b"ok")
    responses["/admin"] = HttpResult(303, {**broken_headers, "location": "/masuk"}, b"")
    _install_responses(monkeypatch, responses)

    checks = kpf_verify.verify("https://kpf.example.com")
    by_name = {check.name: check for check in checks}
    assert not by_name["security_headers"].ok
    assert "CSP" in by_name["security_headers"].detail
    assert not by_name["no_store_admin"].ok


def test_verify_reports_invalid_health_json(monkeypatch):
    responses = _good_responses()
    responses["/health"] = HttpResult(200, {}, b"bukan json")
    _install_responses(monkeypatch, responses)

    checks = kpf_verify.verify("https://kpf.example.com")
    by_name = {check.name: check for check in checks}
    assert not by_name["health"].ok
    assert "JSON" in by_name["health"].detail

    responses["/health"] = HttpResult(200, {}, json.dumps({"status": "ok"}).encode("utf-8"))
    _install_responses(monkeypatch, responses)
    checks = kpf_verify.verify("https://kpf.example.com")
    by_name = {check.name: check for check in checks}
    assert not by_name["health"].ok

    responses["/health"] = HttpResult(200, {}, json.dumps({"status": "degraded"}).encode("utf-8"))
    _install_responses(monkeypatch, responses)
    checks = kpf_verify.verify("https://kpf.example.com")
    by_name = {check.name: check for check in checks}
    assert not by_name["health"].ok and "status" in by_name["health"].detail


def test_verify_reports_non_200_home_as_security_header_failure(monkeypatch):
    responses = _good_responses()
    responses["/"] = HttpResult(503, {}, b"down")
    _install_responses(monkeypatch, responses)

    checks = kpf_verify.verify("https://kpf.example.com")
    by_name = {check.name: check for check in checks}

    assert not by_name["security_headers"].ok
    assert "503" in by_name["security_headers"].detail
    assert not by_name["hsts"].ok


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("", "http:// atau https://"),
        ("ftp://example.com", "http:// atau https://"),
        ("https://", "host"),
        ("https://user:pass@example.com", "kredensial"),
        ("https://example.com/kpf", "tanpa path"),
        ("https://example.com?x=1", "tanpa path"),
    ],
)
def test_verify_rejects_unsupported_base_urls(url, message):
    with pytest.raises(kpf_verify.VerifyError, match=message):
        kpf_verify.verify(url)


def test_verify_reports_connection_errors_as_single_failure(monkeypatch):
    def fail(target, path, timeout):
        raise OSError("connection refused")

    monkeypatch.setattr(kpf_verify, "_get", fail)

    checks = kpf_verify.verify("https://kpf.example.com")

    assert checks == [Check("koneksi", False, "Tidak dapat menghubungi target: connection refused")]


def test_connect_builds_http_and_https_connections_and_rejects_other_schemes():
    https_conn = kpf_verify._connect(
        Target("https", "example.com", 443, "https://example.com"), 5.0
    )
    assert isinstance(https_conn, kpf_verify.http.client.HTTPSConnection)
    http_conn = kpf_verify._connect(Target("http", "example.com", 80, "http://example.com"), 5.0)
    assert isinstance(http_conn, kpf_verify.http.client.HTTPConnection)

    with pytest.raises(kpf_verify.VerifyError, match="http:// atau https://"):
        kpf_verify._connect(Target("ftp", "example.com", 21, "ftp://example.com"), 5.0)


def test_get_fetches_real_http_target_with_lowercased_headers():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"status":"ok","database":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        target = kpf_verify._parse_target(f"http://127.0.0.1:{port}")
        result = kpf_verify._get(target, "/health", 5.0)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert result.status == 200
    assert result.headers["x-frame-options"] == "DENY"
    assert json.loads(result.body) == {"status": "ok", "database": "ok"}


def test_main_prints_checks_and_exit_codes(monkeypatch, capsys):
    monkeypatch.setattr(
        kpf_verify,
        "verify",
        lambda base_url, timeout, allow_http: [
            Check("health", True, "200"),
            Check("hsts", False, "header hilang"),
        ],
    )

    assert kpf_verify.main(["https://kpf.example.com"]) == 1
    captured = capsys.readouterr()
    assert "[OK] health: 200" in captured.out
    assert "[GAGAL] hsts: header hilang" in captured.out
    assert "1 dari 2 pemeriksaan gagal." in captured.err

    monkeypatch.setattr(
        kpf_verify,
        "verify",
        lambda base_url, timeout, allow_http: [Check("health", True, "200")],
    )
    assert kpf_verify.main(["https://kpf.example.com", "--allow-http"]) == 0
    captured = capsys.readouterr()
    assert "Semua 1 pemeriksaan lulus." in captured.out

    assert kpf_verify.main(["bukan-url"]) == 1
    assert "Kesalahan:" in capsys.readouterr().err


def test_verify_module_entrypoint_exits_with_status(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["python -m app.verify_deploy", "bukan-url"])

    with (
        pytest.warns(RuntimeWarning, match="found in sys.modules"),
        pytest.raises(SystemExit) as excinfo,
    ):
        runpy.run_module("app.verify_deploy", run_name="__main__")
    assert excinfo.value.code == 1
