"""Local launcher: `python run.py` starts the development server.

Convenience wrapper around Uvicorn for local work. Demo accounts and sample
data are enabled by default unless APP_ENV=production or --no-demo is passed,
so a fresh checkout opens with the documented demo logins.
"""

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Kursi Pijat Finder locally.")
    parser.add_argument(
        "port",
        nargs="?",
        type=int,
        help="Port to listen on (default: PORT env var or 8001).",
    )
    parser.add_argument("--no-reload", action="store_true", help="Disable auto-reload.")
    parser.add_argument(
        "--no-demo",
        action="store_true",
        help="Do not enable ALLOW_DEMO_ACCOUNTS for this run.",
    )
    args = parser.parse_args(argv)

    if not args.no_demo and os.getenv("APP_ENV", "").strip().lower() != "production":
        os.environ.setdefault("ALLOW_DEMO_ACCOUNTS", "1")

    from app import config

    port = args.port if args.port is not None else config.PORT
    if not 1 <= port <= 65535:
        parser.error("port must be between 1 and 65535")

    import uvicorn

    print(f"Menjalankan Kursi Pijat Finder di http://{config.HOST}:{port}")
    uvicorn.run(
        "app.main:app",
        host=config.HOST,
        port=port,
        reload=not args.no_reload,
        log_level=config.LOG_LEVEL.lower(),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
