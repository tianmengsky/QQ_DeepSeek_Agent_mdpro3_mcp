"""Loopback HTTP -> RoomManager -> real WindBot -> mocked MDPro3 packets."""
import contextlib
import json
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from test_managed_room import EXE, ROOT, frame, recv_packet

sys.path.insert(0, str(ROOT / "mcp"))
from decks import DeckStore
from host_http import HostClient, make_http
from rooms import RoomManager


def expect(fn, predicate):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        value = fn()
        if predicate(value):
            return value
        time.sleep(0.02)
    raise AssertionError(value)


def game(msg, data=b""):
    return frame(0x01, bytes([msg]) + data)


@contextlib.contextmanager
def host_room():
    with tempfile.TemporaryDirectory(prefix="md-host-http-") as folder, socket.socket() as listener:
        root = Path(folder)
        store = DeckStore({"builtin": EXE.parent / "Decks"}, root / "decks", EXE.parent / "cards.cdb")
        manager = RoomManager(store, EXE, root / "sessions")
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(5)
        with make_http(manager, 0) as http:
            thread = threading.Thread(target=http.serve_forever, daemon=True)
            thread.start()
            api = HostClient(http.server_port)
            try:
                join = api.call("rooms/join", {"host": "127.0.0.1", "port": listener.getsockname()[1],
                                                "name": "Host-test", "password": "mock-secret-123",
                                                "deck_id": "builtin/AI_Swordsoul.ydk", "wait_seconds": 0})
                assert join["ok"], join
                conn, _ = listener.accept()
                with conn:
                    conn.settimeout(3)
                    for _ in range(3):
                        recv_packet(conn)
                    conn.sendall(frame(0x12, struct.pack("<IBBB", 0, 0, 0, 5)) + frame(0x13, b"\x10"))
                    assert recv_packet(conn)[0] == 0x02
                    sid = join["session_id"]
                    status = expect(lambda: api.status(session_id=sid), lambda s: s.get("joined_confirmed"))
                    assert status["control_mode"] == "host", status
                    yield api, sid, conn, root / "sessions" / sid
            finally:
                http.shutdown()
                thread.join(5)
                manager.close()


class HostHttpProtocolTests(unittest.TestCase):
    def test_visible_position_journal_chat_and_lifecycle(self):
        with host_room() as (api, sid, conn, directory):
            conn.settimeout(0.2)
            with self.assertRaises(socket.timeout):
                conn.recv(1)  # No ready or start merely because we joined.
            conn.settimeout(3)
            self.assertTrue(api.control(sid, "ready")["ok"])
            self.assertEqual(recv_packet(conn), b"\x22")
            self.assertTrue(api.control(sid, "start")["ok"])
            self.assertEqual(recv_packet(conn), b"\x25")

            self.assertTrue(api.host_chat(session_id=sid, text="收到")["ok"])
            chat = recv_packet(conn)
            self.assertEqual(chat[0], 0x16)
            self.assertEqual(chat[1:].decode("utf-16-le").rstrip("\0"), "收到")
            conn.sendall(frame(0x19, struct.pack("<H", 1) + "你好 mock-secret-123\0".encode("utf-16-le")))
            room = expect(lambda: api.host_events(session_id=sid, duel_id="room"), lambda page: len(page["events"]) >= 2)
            self.assertIn("你好", json.dumps(room, ensure_ascii=False))
            self.assertNotIn("mock-secret-123", json.dumps(room))
            self.assertTrue(api.host_position(session_id=sid)["ok"])

            config = api.host_add_directive(session_id=sid, type="no_attack", source="test", expiry="this_turn")
            self.assertTrue(config["ok"])
            conn.sendall(game(4, b"\x00\x05" + struct.pack("<iihhhh", 8000, 8000, 40, 15, 40, 15)) +
                         game(40, b"\x00") + game(41, struct.pack("<H", 4)) +
                         game(90, b"\x01\x01" + struct.pack("<I", 20001443)) +
                         game(91, b"\x01" + struct.pack("<I", 5678)))
            card = expect(lambda: api.host_position(session_id=sid), lambda card: card.get("position", {}).get("state", {}).get("lp") == [8000, 2322])
            self.assertIn("手牌 1", card["text"])
            self.assertIn("2322", card["text"])
            self.assertNotIn("20001443", json.dumps(card, ensure_ascii=False))
            self.assertTrue(card["position"]["directives"])
            duel_id = card["position"]["state"]["duel_id"]

            conn.sendall(game(5, b"\x00\x01"))
            final = expect(lambda: api.host_position(session_id=sid), lambda card: card.get("position", {}).get("state", {}).get("result") == "win")
            self.assertIn("我方获胜", final["text"])
            page = api.host_events(session_id=sid, limit=2)
            self.assertTrue(page["has_more"])
            rest = api.host_events(session_id=sid, after_seq=page["next_seq"], duel_id=duel_id)
            combined = page["events"] + rest["events"]
            self.assertEqual([e["seq"] for e in combined], list(range(1, len(combined) + 1)))
            self.assertTrue({"duel_start", "turn", "phase", "draw", "lp", "duel_result"} <= {e["type"] for e in combined})
            self.assertEqual(len((directory / "duels" / (duel_id + ".jsonl")).read_text(encoding="utf-8").splitlines()), len(combined))

    def test_http_takeover_valid_invalid_and_timeout(self):
        with host_room() as (api, sid, conn, _):
            conn.sendall(game(4, b"\x00\x05" + struct.pack("<iihhhh", 8000, 8000, 40, 15, 40, 15)))
            prompt = game(14, b"\x00\x02" + struct.pack("<ii", 1, 2))
            conn.sendall(prompt)
            native = recv_packet(conn)
            self.assertEqual(native[:1], b"\x01")
            alternate = 1 - struct.unpack("<i", native[1:])[0]
            conn.sendall(frame(0x18, struct.pack("<BBh", 0, 0, 30)))
            self.assertEqual(recv_packet(conn), b"\x15")
            for index, reason, expected in [(alternate, "answered", b"\x01" + struct.pack("<i", alternate)),
                                             (99, "invalid_answer", native), (None, "timeout", native)]:
                armed = api.host_takeover(session_id=sid, scope="next_decision", timeout_seconds=2 if index is not None else 0.25)
                self.assertTrue(armed["ok"], armed)
                conn.sendall(prompt)
                if index is not None:
                    observed = expect(lambda: api.observe(session_id=sid), lambda value: value.get("pending_decisions"))
                    decision = observed["pending_decisions"][0]
                    self.assertIn("proposal", decision)
                    submitted = api.act(session_id=sid, decision_id=decision["decision_id"], answer={"kind": "option", "index": index})
                    self.assertEqual(submitted["ok"], index != 99, submitted)
                    if index == 99:
                        self.assertTrue(submitted["fallback_requested"], submitted)
                self.assertEqual(recv_packet(conn), expected)
                value = expect(lambda: api.host_position(session_id=sid), lambda v: any(
                    event["fields"].get("reason") == reason for event in v.get("position", {}).get("receipts", [])))
                self.assertIsNone(value["position"]["takeover"])

    def test_http_rejects_browser_origin_and_unknown_session(self):
        with host_room() as (api, sid, conn, directory):
            request = Request(api.url + "position", data=b"{}", headers={"Content-Type": "application/json", "Origin": "http://example.test"})
            with self.assertRaises(HTTPError) as raised:
                urlopen(request, timeout=2)
            self.assertEqual(raised.exception.code, 403)
            self.assertEqual(api.host_position(session_id="missing")["error"], "unknown_session")


if __name__ == "__main__":
    unittest.main(verbosity=2)
