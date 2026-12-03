#!/usr/bin/env python3
"""Stdio MCP bridge to AIVORA, for clients that only launch local MCP servers (Claude Desktop).

Run it with the AIVORA venv Python:
  backend/.venv/Scripts/python.exe scripts/AIVORA_mcp_stdio.py [--agent claude]

It reads the agent's token from %USERPROFILE%/.aivora/agents/<agent>.token, starts the AIVORA server
if needed, and forwards list_tools / call_tool to http://127.0.0.1:8000/mcp/.
Nothing is printed to stdout except MCP protocol messages.
"""

import argparse
import asyncio
import contextlib
import io
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import aivora as cli  # noqa: E402  (stdlib helpers: ensure_server, URL, DATA)
from mcp import ClientSession, types  # noqa: E402
from mcp.client.streamable_http import streamablehttp_client  # noqa: E402
from mcp.server.lowlevel import Server  # noqa: E402
from mcp.server.stdio import stdio_server  # noqa: E402


def _token(agent: str) -> str:
    p = cli.DATA / "agents" / f"{agent}.token"
    if not p.exists():
        raise SystemExit(f"No token for agent '{agent}' at {p}. Run scripts/AIVORA.py setup-project first.")
    return p.read_text(encoding="utf-8").strip()


async def run(agent: str) -> None:
    # ensure_server prints nothing on success; keep stdout clean for MCP anyway.
    with contextlib.redirect_stdout(io.StringIO()):
        cli.ensure_server()
    headers = {"Authorization": f"Bearer {_token(agent)}"}
    async with streamablehttp_client(cli.URL + "/mcp/", headers=headers) as (r, w, _):
        async with ClientSession(r, w) as upstream:
            await upstream.initialize()
            server = Server("AIVORA")

            @server.list_tools()
            async def list_tools() -> list[types.Tool]:
                # Forward as plain-text tools: drop outputSchema so the bridge needn't re-validate structured output.
                return [t.model_copy(update={"outputSchema": None}) for t in (await upstream.list_tools()).tools]

            @server.call_tool()
            async def call_tool(name: str, arguments: dict) -> list:
                res = await upstream.call_tool(name, arguments or {})
                if res.isError:
                    text = " ".join(getattr(c, "text", "") for c in res.content) or "AIVORA tool error"
                    raise RuntimeError(text)
                return res.content

            async with stdio_server() as (sr, sw):
                await server.run(sr, sw, server.create_initialization_options())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", default=os.environ.get("AIVORA_AGENT", "claude"))
    args = ap.parse_args()
    asyncio.run(run(args.agent))


if __name__ == "__main__":
    main()
