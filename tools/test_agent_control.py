"""Real binary loopback tests for strict Agent decisions and lobby commands."""
import contextlib
import json
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import time
import unittest

from test_managed_room import EXE, frame, recv_packet, wait_status


@contextlib.contextmanager
def agent_client(timeout=1500):
    with tempfile.TemporaryDirectory(prefix="md-agent-control-") as folder, socket.socket() as listener:
        root = Path(folder)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(5)
        for directory in [root / "brain" / "req", root / "brain" / "res", root / "control" / "req"]:
            directory.mkdir(parents=True)
        argv = [str(EXE), "Host=127.0.0.1", f"Port={listener.getsockname()[1]}", "Name=StrictAgent",
                "Deck=Swordsoul", "Chat=False", "RoomOnly=False", "AutoReady=False", "Brain=True", "BrainStrict=True",
                f"BrainDir={root / 'brain'}", f"BrainTimeout={timeout}", f"ManagedStatusFile={root / 'status.json'}",
                f"ManagedControlDir={root / 'control'}"]
        process = subprocess.Popen(argv, cwd=EXE.parent, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(4)
                for _ in range(3):
                    recv_packet(connection)
                connection.sendall(frame(0x12, struct.pack("<IBBB", 0, 0, 0, 5)) + frame(0x13, b"\x10"))
                assert recv_packet(connection)[0] == 0x02
                wait_status(root / "status.json", lambda s: s.get("seat") == 0)
                yield connection, root, process
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=5)


def request(root, seq):
    path = root / "brain" / "req" / f"{seq:06d}.json"
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        time.sleep(0.01)
    raise AssertionError("request missing: " + (root / "status.json").read_text())


def answer(root, seq, payload):
    path = root / "brain" / "res" / f"{seq:06d}.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload), encoding="utf-8")
    temporary.replace(path)


def control(root, identity, action):
    path = root / "control" / "req" / f"{identity}.json"
    path.write_text(json.dumps({"id": identity, "action": action}), encoding="utf-8")
    return root / "control" / "res" / path.name


class StrictAgentControlTests(unittest.TestCase):
    def test_explicit_ready_unready_start_and_external_rps_turn_yesno(self):
        with agent_client() as (connection, root, process):
            for ident, action, packet_id in [("r", "ready", 0x22), ("u", "unready", 0x23), ("s", "start", 0x25)]:
                response = control(root, ident, action)
                self.assertEqual(recv_packet(connection), bytes([packet_id]))
                wait_status(response, lambda s: s["ok"] is True)
            connection.sendall(frame(0x03))
            req = request(root, 1)
            self.assertEqual(req["kind"], "rps")
            self.assertEqual(req["decision_id"], 1)
            self.assertTrue(req["deadline_utc"].endswith("Z"))
            answer(root, 1, {"kind": "rps", "index": 2, "seq": 1})
            self.assertEqual(recv_packet(connection), b"\x03" + struct.pack("<i", 2))
            connection.sendall(frame(0x04))
            self.assertEqual(request(root, 2)["kind"], "turn")
            answer(root, 2, {"kind": "turn", "index": 1, "seq": 2})
            self.assertEqual(recv_packet(connection), b"\x04" + struct.pack("<i", 1))
            connection.sendall(frame(0x01, b"\x04\x00\x05" + struct.pack("<iihhhh", 8000, 8000, 40, 15, 40, 15)))
            connection.sendall(frame(0x01, b"\x0d\x00" + struct.pack("<i", 30)))
            self.assertEqual(request(root, 3)["kind"], "yesno")
            answer(root, 3, {"kind": "yesno", "yes": False, "seq": 3})
            self.assertEqual(recv_packet(connection), b"\x01" + struct.pack("<i", 0))
            self.assertIsNone(process.poll())

    def test_no_local_response_on_timeout(self):
        with agent_client(timeout=150) as (connection, root, process):
            connection.sendall(frame(0x03))
            request(root, 1)
            process.wait(timeout=5)
            status = json.loads((root / "status.json").read_text())
            self.assertEqual(status["phase"], "decision_error")
            self.assertEqual(status["decision_error"], "external_decision_timeout")
            self.assert_closed_without_response(connection)

    def test_no_local_response_on_wrong_index_or_identity(self):
        for payload in [{"kind": "rps", "index": 99}, {"kind": "turn", "index": 1},
                        {"kind": "rps", "index": 1, "seq": 7}, {"_error": "model_failed"}]:
            with self.subTest(payload=payload), agent_client() as (connection, root, process):
                connection.sendall(frame(0x03))
                request(root, 1)
                answer(root, 1, payload)
                process.wait(timeout=5)
                self.assertEqual(json.loads((root / "status.json").read_text())["phase"], "decision_error")
                self.assert_closed_without_response(connection)

    def test_unsupported_place_never_uses_local_executor(self):
        with agent_client() as (connection, root, process):
            connection.sendall(frame(0x01, b"\x12"))
            process.wait(timeout=5)
            status = json.loads((root / "status.json").read_text())
            self.assertEqual(status["phase"], "decision_error")
            self.assertIn("unsupported", status["decision_error"])
            self.assert_closed_without_response(connection)

    def assert_closed_without_response(self, connection):
        try:
            self.assertEqual(connection.recv(20), b"")
        except ConnectionResetError:
            pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
