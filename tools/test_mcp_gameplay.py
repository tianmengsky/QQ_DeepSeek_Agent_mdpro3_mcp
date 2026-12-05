"""End-to-end MCP -> compiled client -> loopback game protocol.

Run with mcp/.venv Python. Never contacts a public game server.
MDPRO3_LIVE_DSH=1 additionally verifies automatic real-model event wakeup.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import socket
import struct
import sys
import threading
import time
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from test_managed_room import frame, recv_packet

ROOT = Path(__file__).resolve().parents[1]
REPORT = {"transport": "official_mcp_sdk_stdio", "game_peer": "127.0.0.1_only", "cases": {}}


def structured(result):
    if result.structuredContent is not None:
        return result.structuredContent
    for block in result.content:
        if getattr(block, "type", None) == "text":
            return json.loads(block.text)
    raise AssertionError("MCP returned no structured result")


class LoopbackGame:
    def __init__(self, rps_only=False):
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.listener.settimeout(10)
        self.port = self.listener.getsockname()[1]
        self.rps_only = rps_only
        self.packets = []
        self.finished = threading.Event()
        self.release = threading.Event()
        self.error = None
        self.connection = None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def expect(self, message, payload=None):
        packet = recv_packet(self.connection)
        self.packets.append(packet.hex())
        if packet[0] != message or (payload is not None and packet[1:] != payload):
            raise AssertionError(f"unexpected protocol packet: {packet.hex()}")
        return packet

    def run(self):
        try:
            with self.listener.accept()[0] as conn:
                self.connection = conn
                conn.settimeout(85 if self.rps_only else 15)
                for _ in range(3):
                    recv_packet(conn)
                conn.sendall(frame(0x12, struct.pack("<IBBB", 0, 0, 0, 5)) + frame(0x13, b"\x10"))
                self.expect(0x02)  # deck uploaded
                for seat in (0, 1):
                    name = f"loopback-{seat}".encode("utf-16-le").ljust(40, b"\0")
                    conn.sendall(frame(0x20, name + bytes([seat])))
                conn.sendall(frame(0x21, b"\x19"))  # opponent ready
                self.expect(0x22)  # only an explicit duel_ready can send READY
                conn.sendall(frame(0x21, b"\x09"))
                self.expect(0x25)  # explicit duel_start
                conn.sendall(frame(0x15) + frame(0x03))
                rps = self.expect(0x03)
                if len(rps) != 5 or struct.unpack("<i", rps[1:])[0] not in (1, 2, 3):
                    raise AssertionError("illegal RPS response")
                if not self.rps_only:
                    conn.sendall(frame(0x04))
                    self.expect(0x04, struct.pack("<i", 1))  # chosen first player
                    start = bytes([4, 0, 5]) + struct.pack("<iiHHHH", 8000, 8000, 40, 15, 40, 15)
                    idle = bytes([11, 0, 0, 0, 0, 0, 0, 0, 1, 1, 0])
                    conn.sendall(frame(0x01, start) + frame(0x01, idle))
                    self.expect(0x01, struct.pack("<i", 7))  # Agent chose End Phase
                self.finished.set()
                self.release.wait(10)
        except Exception as exc:
            self.error = repr(exc)
            self.finished.set()
        finally:
            self.listener.close()

    def close(self):
        self.release.set()
        if self.connection is not None:
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.listener.close()
        self.thread.join(timeout=3)


class McpGameLoopTests(unittest.IsolatedAsyncioTestCase):
    async def play(self, mode):
        game = LoopbackGame(rps_only=mode == "dsh")
        record = {"control_mode": mode}
        sid = None
        try:
            params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "mcp" / "server.py")], cwd=str(ROOT / "mcp"))
            with open(os.devnull, "w") as errors:
                async with stdio_client(params, errlog=errors) as (reader, writer):
                    async with ClientSession(reader, writer) as client:
                        await client.initialize()
                        async def call(tool_name, **arguments):
                            return structured(await client.call_tool(tool_name, arguments))
                        record["tools"] = [tool.name for tool in (await client.list_tools()).tools]
                        self.assertEqual(len(record["tools"]), 17)
                        joined = await call("duel_join", host="127.0.0.1", port=game.port,
                                            name="MCP-loopback", password="loopback-only", deck_id="game/相剑.ydk",
                                            control_mode=mode, decision_timeout=90 if mode == "dsh" else 15, wait_seconds=5)
                        record["join"] = joined
                        sid = joined.get("session_id")
                        self.assertTrue(joined.get("joined_confirmed"), joined)
                        try:
                            ready = await call("duel_ready", session_id=sid)
                            self.assertTrue(ready.get("acknowledged") and ready.get("ok"), ready)
                            limit = time.monotonic() + 5
                            while True:
                                state = await call("duel_status", session_id=sid)
                                if state.get("ready_confirmed") and len(state.get("players", [])) == 2:
                                    break
                                self.assertLess(time.monotonic(), limit, state)
                                await asyncio.sleep(0.05)
                            started = await call("duel_start", session_id=sid)
                            self.assertTrue(started.get("acknowledged") and started.get("ok"), started)
                            record["ready"] = ready
                            record["start"] = started
                            if mode == "agent":
                                record["decisions"] = []
                                for kind, answer in (("rps", {"kind": "rps", "index": 2}),
                                                     ("turn", {"kind": "turn", "index": 1}),
                                                     ("idle", {"kind": "idle", "op": "end", "index": 0})):
                                    deadline = time.monotonic() + 6
                                    while True:
                                        observation = await call("duel_observe", session_id=sid)
                                        pending = observation.get("pending_decisions", [])
                                        if pending and pending[0].get("kind") == kind:
                                            break
                                        self.assertLess(time.monotonic(), deadline, observation)
                                        await asyncio.sleep(0.05)
                                    decision = pending[0]
                                    record["decisions"].append(decision)
                                    if kind == "rps":
                                        invalid = await call("duel_act", session_id=sid, decision_id=decision["decision_id"], answer={"kind": "rps", "index": 99})
                                        self.assertFalse(invalid.get("ok"), invalid)
                                    result = await call("duel_act", session_id=sid, decision_id=decision["decision_id"], answer=answer)
                                    self.assertTrue(result.get("submitted"), result)
                                    if kind == "rps":
                                        duplicate = await call("duel_act", session_id=sid, decision_id=decision["decision_id"], answer=answer)
                                        self.assertFalse(duplicate.get("ok"), duplicate)
                            deadline = time.monotonic() + (85 if mode == "dsh" else 5)
                            while not game.finished.is_set():
                                self.assertLess(time.monotonic(), deadline, await call("duel_observe", session_id=sid))
                                await asyncio.sleep(0.1)
                            self.assertIsNone(game.error, game.error)
                            if mode == "dsh":
                                responses = list((ROOT / "mcp" / "runtime" / "sessions" / sid / "brain" / "res").glob("*.json"))
                                self.assertEqual(len(responses), 1)
                                response = json.loads(responses[0].read_text(encoding="utf-8"))
                                self.assertEqual(response.get("_meta", {}).get("source"), "dsh", response)
                                record["real_model_response"] = response
                            record["wire_packets"] = game.packets
                            record["passed"] = True
                        finally:
                            record["leave"] = await call("duel_leave", session_id=sid)
                            self.assertFalse(record["leave"].get("process_alive"), record["leave"])
                            if mode == "dsh":
                                self.assertFalse(record["leave"].get("daemon_alive"), record["leave"])
        finally:
            game.close()
            REPORT["cases"][mode] = record

    async def test_agent_mcp_controls_reach_game_protocol(self):
        await self.play("agent")

    @unittest.skipUnless(os.environ.get("MDPRO3_LIVE_DSH") == "1", "opt-in real DSH request")
    async def test_dsh_mode_event_wakes_real_model(self):
        await self.play("dsh")


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(McpGameLoopTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    REPORT["passed"] = result.wasSuccessful()
    path = ROOT / "logs" / "mcp-gameplay-loopback-20261113.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(REPORT, ensure_ascii=False, indent=2), encoding="utf-8")
    raise SystemExit(0 if result.wasSuccessful() else 1)
