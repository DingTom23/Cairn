"""Local stdio MCP server entrypoint for Cairn projects."""

from pathlib import Path
import sys

ROOT = str(Path(__file__).resolve().parent)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from cairn.mcp_server import create_server, load_projects, main  # noqa: E402

__all__ = ["create_server", "load_projects", "main"]


if __name__ == "__main__":
    main()
