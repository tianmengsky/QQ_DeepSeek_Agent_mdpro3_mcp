"""Loopback protocol tests for the compiled Host WindBot, with no external services."""
import contextlib
import datetime
import json
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest

from test_agent_control import answer, request
from test_managed_room import EXE, frame, recv_packet, wait_status


YESNO = bytes([13, 0]) + struct.pack("<i", 777)
OPTION = bytes([14, 0, 2]) + struct.pack("<ii", 1, 2)
IDLE = bytes([11, 0]) + bytes(6) + bytes([1, 1, 0])
BATTLE = bytes([10, 0, 0, 0, 1, 1])
POSITION = bytes([19, 0]) + struct.pack("<iB", 89631139, 5)


@contextlib.contextmanager
def host_client(managed=True):
    with tempfile.TemporaryDirectory(prefix="md-host-protocol-") as folder, socket.socket() as listener:
        root = Path(folder)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(5)
        bridge = root / "brain"
        (bridge / "req").mkdir(parents=True)
        (bridge / "res").mkdir()
        argv = [str(EXE), "Host=127.0.0.1", f"Port={listener.getsockname()[1]}", "Name=HostTest",
                "Deck=Swordsoul", "Chat=False", "AutoReady=False",
                f"ManagedStatusFile={root / 'status.json'}"]
        if managed:
            argv.extend(["HostMode=True", f"HostDir={root}", f"BrainDir={bridge}"])
        with (root / "output.log").open("wb") as log:
            proc = subprocess.Popen(argv, cwd=EXE.parent, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            try:
                conn, _ = listener.accept()
                with conn:
                    conn.settimeout(4)
                    for _ in range(3):
                        recv_packet(conn)
                    conn.sendall(frame(0x12, struct.pack("<IBBB", 0, 0, 0, 5)) + frame(0x13, b"\x10"))
                    assert recv_packet(conn)[0] == 0x02
                    wait_status(root / "status.json", lambda s: s.get("seat") == 0)
                    game(conn, b"\x04\x00\x05" + struct.pack("<iihhhh", 8000, 8000, 40, 15, 40, 15))
                    yield conn, root
            finally:
                if proc.poll() is None:
                    proc.terminate()
                proc.wait(timeout=5)


def game(conn, data):
    conn.sendall(frame(0x01, data))


def clock(conn, seconds):
    conn.sendall(frame(0x18, struct.pack("<BBh", 0, 0, seconds)))
    assert recv_packet(conn) == b"\x15"


def policy(root, takeover=None, directives=()):
    temporary = root / "host-control.tmp"
    temporary.write_text(json.dumps({"takeover": takeover, "directives": list(directives)}), encoding="utf-8")
    temporary.replace(root / "host-control.json")


def takeover(id, scope="next_decision", timeout=1.5):
    return {"id": id, "scope": scope, "timeout_seconds": timeout, "kinds": [], "turn": 0, "duel_id": None}


def directive(id, type, **params):
    return {"id": id, "type": type, "params": params, "expiry": "this_duel", "duel_id": None}


def receipt(root, event, reason):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        for path in (root / "duels").glob("*.jsonl"):
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if item["type"] == event and item["fields"].get("reason") == reason:
                    return item["fields"]
        time.sleep(0.02)
    raise AssertionError(f"missing receipt {event}/{reason}")


def response(conn):
    packet = recv_packet(conn)
    assert packet[:1] == b"\x01", packet
    return packet[1:]


def card(code, side, location, sequence, param=0):
    return struct.pack("<iBBBB", code, side, location, sequence, param)


class HostDecisionTests(unittest.TestCase):
    def test_native_without_clock_then_valid_one_shot(self):
        with host_client() as (conn, root):
            game(conn, YESNO)
            response(conn)  # The first generic prompt consumes the native preselection slot.
            game(conn, YESNO)
            native = response(conn)
            policy(root, takeover("no-clock"))
            game(conn, YESNO)
            self.assertEqual(response(conn), native)
            no_time = receipt(root, "takeover_receipt", "no_time")
            self.assertTrue(no_time["consumed"])
            self.assertEqual(no_time["wait_ms"], 0)
            self.assertFalse(list((root / "brain" / "req").glob("*.json")))
            clock(conn, 30)
            policy(root, takeover("operator"))
            game(conn, YESNO)
            req = request(root, 1)
            original = bool(struct.unpack("<i", native)[0])
            self.assertEqual(req["proposal"], {"kind": "yesno", "yes": original})
            self.assertEqual(req["fallback"], req["proposal"])
            self.assertEqual(req["takeover_id"], "operator")
            self.assertIsNotNone(datetime.datetime.fromisoformat(req["deadline_utc"]).tzinfo)
            answer(root, 1, {"seq": 1, "kind": "yesno", "yes": not original})
            self.assertEqual(response(conn), struct.pack("<i", not original))
            self.assertTrue(receipt(root, "takeover_receipt", "answered")["consumed"])
            game(conn, YESNO)
            self.assertEqual(response(conn), native)
            self.assertFalse(list((root / "brain" / "req").glob("*.json")))

    def test_invalid_timeout_and_revoked_fall_back_to_native(self):
        with host_client() as (conn, root):
            game(conn, OPTION)
            native = response(conn)
            clock(conn, 30)
            policy(root, takeover("bad"))
            game(conn, OPTION)
            request(root, 1)
            answer(root, 1, {"seq": 1, "kind": "option", "index": 99})
            self.assertEqual(response(conn), native)
            receipt(root, "takeover_receipt", "invalid_answer")
            policy(root, takeover("slow", timeout=0.22))
            start = time.monotonic()
            game(conn, OPTION)
            self.assertEqual(response(conn), native)
            self.assertLess(time.monotonic() - start, 1)
            timed = receipt(root, "takeover_receipt", "timeout")
            self.assertGreaterEqual(timed["wait_ms"], 120)
            self.assertLessEqual(timed["budget_ms"], 220)
            policy(root, takeover("revoked"))
            game(conn, OPTION)
            request(root, 3)
            policy(root)
            self.assertEqual(response(conn), native)
            receipt(root, "takeover_receipt", "revoked")
            clock(conn, 2)
            policy(root, takeover("game-clock"))
            game(conn, OPTION)
            self.assertEqual(response(conn), native)
            self.assertEqual(receipt(root, "takeover_receipt", "no_time")["budget_ms"], 0)

    def test_all_other_kinds_and_hidden_opponent_card(self):
        with host_client() as (conn, root):
            clock(conn, 30)
            policy(root, takeover("operator", scope="until_revoked"))
            game(conn, bytes([90, 0, 1]) + struct.pack("<i", 89631139))
            chain = bytes([16, 0, 1, 0]) + bytes(8) + bytes(2) + card(89631139, 0, 2, 0) + struct.pack("<i", 42)
            hidden_card = bytes([15, 0, 0, 1, 1, 1]) + card(46986414, 1, 2, 0)
            cases = [(IDLE, "idle", {"op": "battle", "index": 0}, 6),
                     (BATTLE, "battle", {"op": "main2", "index": 0}, 2),
                     (POSITION, "position", {"index": 1}, 4),
                     (chain, "chain", {"index": -1}, -1),
                     (hidden_card, "card", {"indices": [0]}, b"\x01\x00")]
            for seq, (packet, kind, override, expected) in enumerate(cases, 1):
                game(conn, packet)
                req = request(root, seq)
                self.assertEqual(req["proposal"]["kind"], kind)
                self.assertEqual(req["kind"], kind)
                if kind == "card":
                    candidate = req["question"]["cards"][0]
                    self.assertTrue(candidate["hidden"])
                    self.assertNotIn("id", candidate)
                    self.assertNotIn("name", candidate)
                    self.assertNotIn("atk", candidate)
                answer(root, seq, dict(override, kind=kind, decision_id=seq, takeover_id="operator"))
                self.assertEqual(response(conn), struct.pack("<i", expected) if isinstance(expected, int) else expected)

    def test_battle_directives_report_original_and_fallback(self):
        with host_client() as (conn, root):
            game(conn, bytes([50]) + card(89631139, 0, 0, 0) + bytes([0, 4, 0, 1]) + bytes(4))
            game(conn, bytes([7, 0, 4, 0]) + struct.pack("<iii", 12, 0x100, 3000))
            game(conn, bytes([91, 1]) + struct.pack("<i", 6000))
            battle = bytes([10, 0, 0, 1]) + card(89631139, 0, 4, 0, 1) + bytes([1, 1])
            game(conn, battle)
            self.assertEqual(response(conn), struct.pack("<i", 1))
            clock(conn, 30)
            policy(root, takeover("lethal"), [directive("no-lethal", "no_lethal")])
            game(conn, battle)
            req = request(root, 1)
            self.assertEqual(req["proposal"]["op"], "attack")
            self.assertEqual(req["fallback"]["op"], "main2")
            answer(root, 1, {"kind": "battle", "op": "attack", "index": 0, "target": -1})
            self.assertEqual(response(conn), struct.pack("<i", 2))
            self.assertEqual(receipt(root, "takeover_receipt", "invalid_answer")["actual"]["op"], "main2")
            for rule in [directive("no-attack", "no_attack"), directive("soft", "style", mode="soft")]:
                policy(root, directives=[rule])
                game(conn, battle)
                self.assertEqual(response(conn), struct.pack("<i", 2))

    def test_weighted_tribute_keeps_protected_card(self):
        with host_client() as (conn, root):
            # Either one of these cards can contribute two tribute units on its own.
            cards = card(89631139, 0, 4, 0, 2) + card(46986414, 0, 4, 1, 2)
            select = bytes([20, 0, 0, 2, 2, 2]) + cards
            game(conn, select)
            native = response(conn)
            picked = native[1]
            keep = (89631139, 46986414)[picked]
            policy(root, directives=[directive("protect", "keep_card", card=keep)])
            game(conn, select)
            self.assertEqual(response(conn), bytes([1, 1 - picked]))
            applied = receipt(root, "directive_receipt", "applied")
            self.assertEqual(applied["kind"], "tribute")
            self.assertEqual(applied["actual"]["indices"], [1 - picked])

    def test_keep_card_changes_mandatory_selection_safely(self):
        with host_client() as (conn, root):
            cards = card(89631139, 0, 2, 0) + card(46986414, 0, 2, 1)
            select = bytes([15, 0, 0, 1, 1, 2]) + cards
            hint = bytes([2, 3, 0]) + struct.pack("<i", 501)
            game(conn, hint)
            game(conn, select)
            native = response(conn)
            picked = native[1]
            keep = (89631139, 46986414)[picked]
            policy(root, directives=[directive("protect", "keep_card", card=keep)])
            game(conn, hint)
            game(conn, select)
            self.assertEqual(response(conn), bytes([1, 1 - picked]))
            used = receipt(root, "directive_receipt", "applied")
            self.assertEqual(used["original"]["indices"], [picked])
            self.assertEqual(used["actual"]["indices"], [1 - picked])
            game(conn, hint)
            game(conn, bytes([15, 0, 0, 1, 1, 1]) + cards[8*picked:8*picked+8])
            self.assertEqual(response(conn), b"\x01\x00")
            receipt(root, "directive_receipt", "no_legal_alternative")


def benchmark():
    from statistics import median

    baseline, host = [], []
    for _ in range(3):
        for managed, samples in [(False, baseline), (True, host)]:
            with host_client(managed) as (conn, root):
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                if managed:
                    policy(root)
                for i in range(110):
                    start = time.perf_counter_ns()
                    game(conn, OPTION)
                    assert response(conn) == b"\x00\x00\x00\x00"
                    if i >= 10:
                        samples.append((time.perf_counter_ns() - start) / 1e6)
    stats = lambda samples: (median(samples), sorted(samples)[int(len(samples)*0.95)-1])
    for name, samples in [("native", baseline), ("host_default", host)]:
        p50, p95 = stats(samples)
        print(f"{name}: n={len(samples)} median={p50:.3f} ms p95={p95:.3f} ms")
    print("Wall clock: local TCP send to valid response; synthetic option prompt, no takeover.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--benchmark"]:
        benchmark()
    else:
        unittest.main(verbosity=2)
