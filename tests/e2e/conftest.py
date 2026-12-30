"""Fixtures for browser E2E tests.

Each session starts the real application in a subprocess against a throwaway
SQLite database and upload directory, so the browser talks to the same HTTP
stack operators run in production. Playwright is imported lazily here: default
unit/integration runs exclude the ``e2e`` marker and never need the browser.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_until_healthy(
    base_url: str,
    process: subprocess.Popen[bytes],
    log_path: Path,
    timeout: float = 30.0,
) -> None:
    """Poll /health until the server answers or report its startup log."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        try:
            with opener.open(f"{base_url}/health", timeout=2) as response:
                if response.status == 200:
                    return
        except (OSError, urllib.error.URLError) as exc:
            last_error = exc
        time.sleep(0.2)
    log_text = ""
    with contextlib.suppress(OSError):
        log_text = log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
    pytest.fail(
        f"E2E server did not become healthy at {base_url} "
        f"(exit={process.poll()}, last_error={last_error!r}).\n{log_text}"
    )


@pytest.fixture(scope="session")
def live_server() -> Iterator[str]:
    tmp_dir = Path(tempfile.mkdtemp(prefix="kpf-e2e-"))
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    log_path = tmp_dir / "server.log"
    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": f"sqlite:///{tmp_dir / 'e2e.db'}",
            "UPLOAD_DIR": str(tmp_dir / "uploads"),
            "APP_ENV": "test",
            "ALLOW_DEMO_ACCOUNTS": "1",
            "COOKIE_SECURE": "0",
            "RATE_LIMIT_ENABLED": "0",
            "LOG_LEVEL": "WARNING",
        }
    )
    with log_path.open("wb") as log_file:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=PROJECT_ROOT,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        try:
            _wait_until_healthy(base_url, process, log_path)
            yield base_url
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
    shutil.rmtree(tmp_dir, ignore_errors=True)


@pytest.fixture(scope="session")
def browser() -> Iterator[object]:
    sync_api = pytest.importorskip(
        "playwright.sync_api",
        reason="install dev dependencies and run: python -m playwright install chromium",
    )
    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def page(browser: object, live_server: str) -> Iterator[object]:
    context = browser.new_context(base_url=live_server)
    page = context.new_page()
    page.on("dialog", lambda dialog: dialog.accept())
    yield page
    context.close()
