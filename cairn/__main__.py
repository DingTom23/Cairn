"""Cairn CLI module and isolated entrypoint for MCP subprocesses."""

from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cairn.cli import console_main  # noqa: E402


if __name__ == "__main__":
    sys.exit(console_main())
