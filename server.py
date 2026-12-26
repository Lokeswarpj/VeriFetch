"""Foreground HTTP server entrypoint for VeriFetch AI (agent-search/1)."""

from __future__ import annotations

import argparse
import os

import uvicorn

from app.config import load_settings


def main() -> int:
    parser = argparse.ArgumentParser(description="Run VeriFetch AI HTTP engine")
    parser.add_argument("--host", default=None, help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Bind port (default: 8787)")
    parser.add_argument("--log-level", default=None, help="Uvicorn log level")
    args = parser.parse_args()

    settings = load_settings()
    host = args.host or settings.host
    port = args.port or settings.port
    log_level = args.log_level or settings.log_level

    os.environ["HOST"] = host
    os.environ["PORT"] = str(port)

    uvicorn.run(
        "app.main:app",
        host=host,
        port=port,
        log_level=log_level,
        access_log=False,
        timeout_keep_alive=15,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
