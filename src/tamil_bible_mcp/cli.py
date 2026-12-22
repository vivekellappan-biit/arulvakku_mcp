"""CLI entrypoint for running the Tamil Bible MCP server (stdio or Streamable HTTP)."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import uvicorn

from tamil_bible_mcp.config import get_settings
from tamil_bible_mcp.server import create_http_app, create_mcp_server


def _configure_logging(level: str) -> None:
    """Always log to stderr so stdio JSON-RPC stdout remains spotless."""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(
        prog="tamil-bible-mcp",
        description="Production MCP server for the Tamil Catholic Bible (திருவிவிலியம்).",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default=settings.mcp_transport,
        help="MCP transport protocol (default from MCP_TRANSPORT or stdio).",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=settings.tamil_bible_db_path,
        help="Path to the read-only SQLite FTS5 database.",
    )
    parser.add_argument(
        "--host",
        default=settings.mcp_host,
        help="Bind host for streamable-http transport.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=settings.mcp_port,
        help="Bind port for streamable-http transport.",
    )
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default=settings.log_level,
        help="Logging level (written to stderr).",
    )
    args = parser.parse_args(argv)

    updated = settings.model_copy(
        update={
            "mcp_transport": args.transport,
            "tamil_bible_db_path": args.db_path,
            "mcp_host": args.host,
            "mcp_port": args.port,
            "log_level": args.log_level,
        }
    )
    _configure_logging(updated.log_level)

    logger = logging.getLogger(__name__)
    if updated.mcp_transport == "stdio":
        logger.info("Starting Tamil Bible MCP server over stdio")
        mcp = create_mcp_server(updated)
        mcp.run(transport="stdio")
        return 0

    if not updated.mcp_api_key and updated.mcp_host not in ("127.0.0.1", "localhost", "::1"):
        logger.warning(
            "MCP_API_KEY is empty while binding to %s! "
            "Set MCP_API_KEY for production/remote deployments.",
            updated.mcp_host,
        )

    logger.info(
        "Starting Tamil Bible MCP server over Streamable HTTP at http://%s:%d%s",
        updated.mcp_host,
        updated.mcp_port,
        updated.mcp_http_path,
    )
    app = create_http_app(updated)
    uvicorn.run(
        app,
        host=updated.mcp_host,
        port=updated.mcp_port,
        log_level=updated.log_level.lower(),
        access_log=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
