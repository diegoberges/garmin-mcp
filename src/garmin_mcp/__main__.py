"""Entry point: `garmin-mcp` (stdio, local) or `garmin-mcp --http` (remote)."""

from __future__ import annotations

import argparse
import logging
import sys

from .config import ConfigError, load_settings
from .server import build_server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="garmin-mcp", description="Garmin Connect MCP server")
    parser.add_argument("--http", action="store_true", help="Serve streamable HTTP instead of stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--no-auth",
        action="store_true",
        help="HTTP without login (only for local testing on 127.0.0.1)",
    )
    args = parser.parse_args(argv)

    # stdout is the MCP channel in stdio mode: log to stderr only.
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)

    if args.no_auth and args.host not in ("127.0.0.1", "localhost"):
        parser.error("--no-auth is only allowed when binding to 127.0.0.1/localhost")

    try:
        settings = load_settings(require_auth_config=args.http and not args.no_auth)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        sys.exit(2)

    mcp = build_server(settings)
    if args.http:
        mcp.run(transport="http", host=args.host, port=args.port)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
