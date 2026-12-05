"""Official SDK stdio smoke client; only connects to a game server with --host.

Never writes the supplied password to source, reports, or standard output.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from rooms import redact

HERE = Path(__file__).resolve().parent


def structured(result):
    if result.structuredContent is not None:
        return result.structuredContent
    for block in result.content:
        if getattr(block, "type", None) == "text":
            try:
                return json.loads(block.text)
            except ValueError:
                pass
    return {"is_error": result.isError, "error": "no_structured_result"}


async def run(args):
    password = args.password if args.password is not None else os.environ.get(args.password_env, "")
    parameters = StdioServerParameters(command=sys.executable, args=[str(HERE / "server.py")], cwd=str(HERE))
    report = {"transport": "official_python_mcp_sdk_stdio", "remote_attempted": bool(args.host)}
    # Server logging is protocol diagnostics only; discard it in smoke output as an extra guard.
    with open(os.devnull, "w") as error_log:
        async with stdio_client(parameters, errlog=error_log) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                report["tools"] = [tool.name for tool in (await session.list_tools()).tools]
                report["capabilities"] = structured(await session.call_tool("duel_capabilities", {}))
                catalogue = structured(await session.call_tool("duel_list_decks", {}))
                report["decks"] = catalogue
                if not args.host:
                    print(json.dumps(redact(report, password), ensure_ascii=False, indent=2))
                    return 0
                if not args.deck_id:
                    raise ValueError("--deck-id is required with --host")
                session_id = None
                try:
                    result = structured(await session.call_tool("duel_join", {
                        "host": args.host, "port": args.port, "name": args.name,
                        "password": password, "deck_id": args.deck_id,
                        "version": args.version, "wait_seconds": args.wait_seconds,
                        "control_mode": "room_only",
                    }))
                    report["join"] = result
                    session_id = result.get("session_id")
                    if session_id:
                        if args.hold_seconds:
                            await asyncio.sleep(args.hold_seconds)
                        report["status"] = structured(await session.call_tool("duel_status", {"session_id": session_id}))
                    report["passed"] = bool(report.get("status", result).get("joined_confirmed"))
                finally:
                    if session_id:
                        report["leave"] = structured(await session.call_tool("duel_leave", {"session_id": session_id}))
                print(json.dumps(redact(report, password), ensure_ascii=False, indent=2))
                return 0 if report["passed"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", help="Omit to inspect MCP tools/decks without any game connection")
    parser.add_argument("--port", type=int, default=7911)
    parser.add_argument("--name", default="DSH")
    parser.add_argument("--deck-id")
    parser.add_argument("--password", help="Prefer --password-env to keep shell history clean")
    parser.add_argument("--password-env", default="MDPRO3_ROOM_PASSWORD")
    parser.add_argument("--version", default="0x1362")
    parser.add_argument("--wait-seconds", type=float, default=10)
    parser.add_argument("--hold-seconds", type=float, default=0)
    args = parser.parse_args()
    if not 0 <= args.hold_seconds <= 60:
        parser.error("hold-seconds must be between 0 and 60")
    try:
        return asyncio.run(run(args))
    except Exception:
        # SDK exception groups can include call arguments: do not print them.
        print(json.dumps({"passed": False, "error": "smoke_client_failed"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
