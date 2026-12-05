"""Loopback protocol tests against the compiled .NET client; never contacts a public room."""
import contextlib
import json
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "out" / "windbot" / "WindBot.exe"


def frame(message, payload=b""):
    data = bytes([message]) + payload
    return struct.pack("<H", len(data)) + data


def recv_exact(conn, count):
    data = b""
    while len(data) < count:
        part = conn.recv(count - len(data))
        if not part:
            raise EOFError("client closed")
        data += part
    return data


def recv_packet(conn):
    size, = struct.unpack("<H", recv_exact(conn, 2))
    return recv_exact(conn, size)


def wait_status(path, predicate):
    deadline = time.monotonic() + 5
    state = {}
    while time.monotonic() < deadline:
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            if predicate(state):
                return state
        except (OSError, ValueError):
            pass
        time.sleep(0.02)
    raise AssertionError(f"status deadline: {state}")


@contextlib.contextmanager
def client():
    with tempfile.TemporaryDirectory(prefix="md-room-protocol-") as folder, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(5)
        status = Path(folder) / "status.json"
        # Synthetic password checks punctuation and quoting across the actual protocol.
        argv = [str(EXE), "Host=127.0.0.1", f"Port={listener.getsockname()[1]}",
                "Name=MCP-test", "HostInfo=DR2,T,TM999,#test", "Deck=Swordsoul",
                "Chat=False", "AutoReady=False", "RoomOnly=True", f"ManagedStatusFile={status}"]
        proc = subprocess.Popen(argv, cwd=EXE.parent, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(3)
                initial = [recv_packet(conn) for _ in range(3)]
                yield conn, status, proc, initial
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=5)


class ManagedRoomProtocolTests(unittest.TestCase):
    def test_server_confirmed_join_upload_and_no_automatic_start(self):
        with client() as (conn, path, proc, initial):
            by_id = {p[0]: p[1:] for p in initial}
            self.assertEqual(by_id[0x10].decode("utf-16-le").rstrip("\0"), "MCP-test")
            self.assertEqual(by_id[0x12][8:].decode("utf-16-le").rstrip("\0"), "DR2,T,TM999,#test")
            state = wait_status(path, lambda s: s["connected"])
            self.assertFalse(state["joined"])
            conn.sendall(frame(0x12, struct.pack("<IBBB", 0, 0, 0, 5)) + frame(0x13, b"\x10"))
            packet = recv_packet(conn)
            self.assertEqual(packet[0], 0x02)  # UPDATE_DECK
            main_extra, side = struct.unpack("<ii", packet[1:9])
            self.assertGreaterEqual(main_extra, 40)
            self.assertEqual(len(packet), 9 + 4 * (main_extra + side))
            state = wait_status(path, lambda s: s.get("seat") == 0)
            self.assertTrue(state["joined"])
            self.assertTrue(state["deck_uploaded"])
            self.assertFalse(state["ready_confirmed"])
            self.assertTrue(state["is_host"])
            for seat in (0, 1):
                name = f"player-{seat}".encode("utf-16-le").ljust(40, b"\0")
                conn.sendall(frame(0x20, name + bytes([seat])) + frame(0x21, bytes([(seat << 4) | 9])))
            state = wait_status(path, lambda s: s["ready_confirmed"] and len(s["players"]) == 2)
            self.assertTrue(all(p["ready"] for p in state["players"]))
            conn.settimeout(0.25)
            with self.assertRaises(socket.timeout):
                conn.recv(1)  # Neither READY nor START, even if the server marks both ready.
            self.assertIsNone(proc.poll())

    def test_rejection_survives_disconnect(self):
        with client() as (conn, path, proc, initial):
            conn.sendall(frame(0x02, b"\x04\0\0\0" + struct.pack("<i", 0x1360)))
            proc.wait(timeout=5)
            state = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(state["phase"], "error")
            self.assertEqual(state["error"], {"type": 4, "code": 0x1360})
            self.assertFalse(state["connected"])
            self.assertFalse(state["joined"])

    def test_room_only_never_answers_game_decision(self):
        with client() as (conn, path, proc, initial):
            conn.sendall(frame(0x03))  # SELECT_HAND; no WindBot rock/paper/scissors allowed.
            proc.wait(timeout=5)
            state = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(state["phase"], "duel_blocked")
            self.assertFalse(state["connected"])
            try:
                self.assertEqual(conn.recv(10), b"")
            except ConnectionResetError:
                pass  # Windows may reset a socket closed immediately after receiving data.


if __name__ == "__main__":
    unittest.main(verbosity=2)
