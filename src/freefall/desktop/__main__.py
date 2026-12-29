"""Launch the local ATLAS Windows desktop UI on 127.0.0.1."""

from __future__ import annotations

import argparse
import os
import sys

from .app import run_server


def main() -> None:
    # pythonw.exe has no console handles; uvicorn expects writable streams.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    parser = argparse.ArgumentParser(description="ATLAS — Freefall local Windows desktop UI (loopback only)")
    parser.add_argument("--port", type=int, default=8787, help="loopback port (default: 8787)")
    parser.add_argument("--no-open", action="store_true", help="do not open the browser automatically")
    args = parser.parse_args()
    run_server(host="127.0.0.1", port=args.port, open_browser=not args.no_open)


if __name__ == "__main__":
    main()
