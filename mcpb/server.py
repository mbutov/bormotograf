"""Расширение Claude Desktop: MCP-сервер bormo (stdio) из пакета bormotograf с PyPI."""

import sys

from bormotograf.cli import main

sys.argv[1:] = ["mcp"]
main()
