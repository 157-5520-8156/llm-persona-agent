"""Mind v3 — Uvicorn CLI entry point.

Run via:
    python -m companion_daemon.mind_v3.cli --host 127.0.0.1 --port 8787
"""
from __future__ import annotations

import argparse
import logging
from pathlib import Path

import uvicorn

from .app import create_mind_v3_app
from .config import load_mind_v3_config


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the Mind v3 QQ Companion FastAPI server.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8787, help="Bind port (default: 8787)")
    parser.add_argument(
        "--provider",
        choices=("tokenhub", "openrouter", "deepseek", "gemini"),
        default=None,
        help="Override primary LLM provider (default: MIND_V3_PROVIDER or deepseek)",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=None,
        help="Override writable mind_v3 SQLite database path",
    )
    parser.add_argument(
        "--no-scheduler",
        action="store_true",
        help="Disable background scheduler loop (world tick / living check-ins / wakes)",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="Logging level (default: INFO)",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    cfg = load_mind_v3_config(
        db_path=args.db_path,
        primary_provider=args.provider,
    )
    app = create_mind_v3_app(
        config=cfg,
        start_scheduler=not args.no_scheduler,
    )
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        log_level=args.log_level.lower(),
    )


if __name__ == "__main__":
    main()
