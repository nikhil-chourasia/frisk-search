"""Foreground HTTP server entrypoint compatible with official run-benchmark.sh.

Example:
    python server.py --port 8787
"""

from __future__ import annotations

import argparse

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="Run AgentSearch HTTP server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    uvicorn.run("agentsearch.api:app", host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
