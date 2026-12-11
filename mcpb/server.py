"""Расширение Claude Desktop: MCP-сервер bormo (stdio) из пакета bormotograf с PyPI."""

import sys

from bormotograf.mcp import serve

sys.exit(serve())
