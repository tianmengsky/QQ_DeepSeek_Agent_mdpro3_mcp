import asyncio
import contextlib
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from decks import DeckError, DeckStore, safe_filename
from rooms import RoomManager

HERE = Path(__file__).resolve().parent


def ydk(main=None, extra=None, side=None):
    main = [1] * 40 if main is None else main
    extra = [2] if extra is None else extra
    side = [] if side is None else side
    return "#created by test\n#main\n" + "\n".join(map(str, main)) + "\n#extra\n" + "\n".join(map(str, extra)) + "\n!side\n" + "\n".join(map(str, side)) + "\n"


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.game = self.root / "game"
        self.project = self.root / "decks"
        self.game.mkdir()
        database = self.root / "cards.cdb"
        with contextlib.closing(sqlite3.connect(database)) as connection:
            connection.execute("CREATE TABLE datas(id INTEGER PRIMARY KEY,type INTEGER)")
            connection.executemany("INSERT INTO datas VALUES(?,?)", [(1, 1), (2, 0x40), (3, 0x2000), (4, 0x800000), (5, 0x4000000)])
            connection.commit()
        self.store = DeckStore({"game": self.game, "project": self.project}, self.project, database)
        (self.game / "good.ydk").write_text(ydk(), encoding="utf-8")
        self.process = Mock(pid=5678)
        self.process.poll.return_value = None
        self.spawn = Mock(return_value=self.process)
        self.manager = RoomManager(self.store, self.root / "WindBot.exe", self.root / "sessions", self.spawn)

    def tearDown(self):
        self.process.poll.return_value = 0
        self.manager.close()
        self.temp.cleanup()

    def join(self, password="secret-123"):
        return self.manager.join("127.0.0.1", 7911, "test", password, "game/good.ydk", wait_seconds=0, control_mode="room_only")

    def snapshot(self, session_id, **updates):
        data = {"phase": "room", "connected": True, "joined": True, "deck_uploaded": True,
                "seat": 1, "is_host": False, "ready_confirmed": False, "players": [],
                "updated_at": "2026-11-13T00:00:00Z", "error": None}
        data.update(updates)
        (self.manager.sessions[session_id].directory / "status.json").write_text(json.dumps(data), encoding="utf-8")


class DeckTests(Fixture):
    def test_utf8_bom_and_extra_masks(self):
        result = self.store.validate("\ufeff" + ydk(extra=[2, 3, 4, 5]))
        self.assertTrue(result["valid"], result)

    def test_invalid_counts_unknown_ids_and_misplaced_types(self):
        for text, expected in [
            (ydk(main=[1] * 39), "main_count_must_be_40_to_60"),
            (ydk(extra=[2] * 16), "extra_count_exceeds_15"),
            (ydk(side=[1] * 16), "side_count_exceeds_15"),
            (ydk(main=[999] * 40), "unknown_card:999"),
            (ydk(main=[2] * 40), "extra_card_in_main:2"),
            (ydk(extra=[1]), "non_extra_card_in_extra:1"),
            (ydk(main=[0] * 40), "invalid_card_or_section"),
        ]:
            with self.subTest(expected=expected):
                validation = self.store.validate(text)
                self.assertFalse(validation["valid"])
                self.assertIn(expected, " ".join(validation["errors"]))

    def test_markers_and_numeric_only(self):
        for text in [ydk().replace("#main", "#extra"), ydk().replace("!side", ""), ydk().replace("\n1\n", "\nnot-a-card\n", 1)]:
            self.assertFalse(self.store.validate(text)["valid"])

    def test_import_safe_names_exact_source_and_no_overwrite(self):
        for name in ["../bad", "x\\y", "CON", "NUL.ydk", "LPT1", "COM9.ydk", "CONIN$", "CONOUT$", "COM¹", "bad:", "a.", "a ", ".", "..", "a\x00"]:
            with self.subTest(name=name), self.assertRaises(DeckError):
                safe_filename(name)
        with self.assertRaises(DeckError):
            self.store.add("new")
        with self.assertRaises(DeckError):
            self.store.add("new", path=str(self.game / "good.ydk"), ydk_text=ydk())
        result = self.store.add("测试", ydk_text="\ufeff" + ydk())
        self.assertTrue(result["ok"])
        self.assertEqual(result["deck_id"], "project/测试.ydk")
        with self.assertRaises(DeckError):
            self.store.add("测试", ydk_text=ydk())
        self.assertEqual(len(list(self.project.iterdir())), 1)

    def test_import_path_and_invalid_list_join_refusal(self):
        self.assertTrue(self.store.add("copy", path=str(self.game / "good.ydk"))["ok"])
        (self.game / "bad.ydk").write_text(ydk(main=[999] * 40), encoding="utf-8")
        rows = {row["deck_id"]: row for row in self.store.list()["decks"]}
        self.assertFalse(rows["game/bad.ydk"]["validation"]["valid"])
        result = self.manager.join("127.0.0.1", 7911, "t", "secret", "game/bad.ydk", wait_seconds=0)
        self.assertFalse(result["ok"])
        self.spawn.assert_not_called()
        with self.assertRaises(DeckError):
            self.store.selected("game/../cards.cdb")

    def test_database_missing_never_created(self):
        self.store.database = self.root / "missing.cdb"
        self.assertIn("card_database_unavailable", self.store.validate(ydk())["errors"])
        self.assertFalse(self.store.database.exists())


class RoomTests(Fixture):
    def test_argument_contract_and_no_password_output(self):
        capture = io.StringIO()
        with contextlib.redirect_stdout(capture), contextlib.redirect_stderr(capture):
            result = self.join()
        serialized = json.dumps(result) + capture.getvalue()
        self.assertNotIn("secret-123", serialized)
        args = self.spawn.call_args.args[0]
        self.assertIn("HostInfo=secret-123", args)
        for required in ["Deck=Swordsoul", "Version=0x1362", "Chat=False", "Debug=False", "AutoReady=False", "RoomOnly=True"]:
            self.assertIn(required, args)
        self.assertIs(self.spawn.call_args.kwargs["shell"], False)
        self.assertEqual(self.spawn.call_args.kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(self.spawn.call_args.kwargs["stderr"], subprocess.DEVNULL)
        self.assertFalse(result["joined_confirmed"])
        self.assertFalse(result["ready_confirmed"])
        self.assertFalse(result["telemetry_available"])

    def test_tcp_vs_joined_and_deck_upload_not_acceptance(self):
        sid = self.join()["session_id"]
        self.snapshot(sid, phase="connected", joined=False, seat=None)
        result = self.manager.status(sid)
        self.assertTrue(result["connected"])
        self.assertFalse(result["joined_confirmed"])
        self.snapshot(sid)
        result = self.manager.status(sid)
        self.assertTrue(result["joined_confirmed"])
        self.assertTrue(result["deck_uploaded"])
        self.assertFalse(result["ready_confirmed"])
        self.assertEqual(result["deck_acceptance"], "not_asserted_from_upload")

    def test_error_exit_partial_write_and_password_redaction(self):
        sid = self.join()["session_id"]
        self.snapshot(sid, phase="error", error={"code": 3, "type": "secret-123"}, players=[{"seat": 1, "name": "secret-123", "ready": False}])
        result = self.manager.status(sid)
        self.assertFalse(result["joined_confirmed"])
        self.assertNotIn("secret-123", json.dumps(result))
        (self.manager.sessions[sid].directory / "status.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.manager.status(sid)["telemetry_issue"], "temporarily_unreadable")
        self.process.poll.return_value = 7
        result = self.manager.status(sid)
        self.assertEqual(result["phase"], "error")
        self.assertFalse(result["joined_confirmed"])
        self.assertEqual(result["exit_code"], 7)

    def test_join_waits_only_for_packet_proof_and_errors(self):
        def spawn_with_telemetry(command, **kwargs):
            path = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("ManagedStatusFile=")))
            path.write_text(json.dumps({"phase": "room", "connected": True, "joined": True, "seat": 0}), encoding="utf-8")
            return self.process
        self.manager._popen = spawn_with_telemetry
        self.assertTrue(self.manager.join("localhost", 7911, "t", "p", "game/good.ydk", wait_seconds=0.2)["joined_confirmed"])

    def test_safe_failures_and_only_owned_process_cleanup(self):
        self.spawn.side_effect = OSError("secret-123 in command")
        self.assertEqual(self.join(), {"ok": False, "error": "client_launch_failed"})
        self.spawn.side_effect = None
        result = self.join()
        self.assertEqual(self.manager.leave("unknown"), {"ok": False, "error": "unknown_session"})
        self.process.terminate.side_effect = lambda: setattr(self.process.poll, "return_value", 0)
        self.assertTrue(self.manager.leave(result["session_id"])["left"])
        self.process.terminate.assert_called_once()
        self.manager.close()
        self.process.terminate.assert_called_once()
        self.assertEqual(self.join()["error"], "server_stopping")

    def test_duel_blocked_never_claims_current_room_success(self):
        sid = self.join()["session_id"]
        self.snapshot(sid, phase="duel_blocked", last_packet="DuelStart")
        result = self.manager.status(sid)
        self.assertFalse(result["joined_confirmed"])
        self.assertEqual(result["last_packet"], "DuelStart")
        self.process.poll.return_value = 0
        self.assertEqual(self.manager.status(sid)["phase"], "duel_blocked")

    def test_cleanup_timeout_returns_no_secret_command(self):
        sid = self.join()["session_id"]
        self.process.wait.side_effect = subprocess.TimeoutExpired("HostInfo=secret-123", 3)
        result = self.manager.leave(sid)
        self.assertEqual(result["error"], "owned_process_stop_failed")
        self.assertNotIn("secret-123", json.dumps(result))
        self.process.kill.assert_called_once()

    def test_reject_invalid_endpoint_and_wire_lengths(self):
        for changes in [{"port": 0}, {"host": "hello\nworld"}, {"name": "x" * 20}, {"password": "x" * 20}, {"wait_seconds": 21}, {"wait_seconds": float("nan")}, {"version": "nope"}]:
            args = dict(host="localhost", port=7911, name="test", password="secret-123", deck_id="game/good.ydk", wait_seconds=0)
            args.update(changes)
            result = self.manager.join(**args)
            self.assertFalse(result["ok"])
            self.assertNotIn("secret-123", json.dumps(result))
        self.spawn.assert_not_called()


class GameplayTests(Fixture):
    def agent(self, **kwargs):
        kwargs.setdefault("control_mode", "agent")
        return self.manager.join("127.0.0.1", 7911, "test", "secret-123", "game/good.ydk", wait_seconds=0, **kwargs)

    def request(self, sid, seq=1, **overrides):
        from datetime import datetime, timedelta, timezone
        req = {"seq": seq, "decision_id": seq, "kind": "idle", "question": {"options": [{"op": "end", "index": 0}]},
               "state": {"turn": 1, "phase": "Main1"},
               "deadline_utc": (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()}
        req.update(overrides)
        path = self.manager.sessions[sid].directory / "brain" / "req" / f"{seq:06d}.json"
        path.write_text(json.dumps(req), encoding="utf-8")
        return path

    def test_host_directives_position_events_and_no_opponent_hand_leak(self):
        sid = self.manager.join("127.0.0.1", 7911, "test", "", "game/good.ydk", wait_seconds=0)["session_id"]
        directory = self.manager.sessions[sid].directory
        state = {"duel_id": "a" * 32, "turn": 1, "phase": "Battle", "player": 0,
                 "lp": [8000, 2300], "status": "duel", "zones": [
                     {"hand": 2, "hand_cards": [{"id": 12345, "name": "本机手牌测试卡"}], "hidden_slots": [], "public_cards": [
                         {"id": 1, "name": "相剑师-莫邪", "zone": "monster", "slot": 0, "position": "FaceUpAttack", "attack": 1800, "defense": 1500}]},
                     {"hand": 5, "hand_cards": [{"id": 99999, "name": "OPPONENT_HIDDEN_CARD"}], "hidden_slots": [{"zone": "monster", "slot": 2}], "public_cards": []}]}
        (directory / "host-state.json").write_text(json.dumps(state), encoding="utf-8")
        config = self.manager.host_add_directive(sid, "no_attack", {}, "qq:group:1", "this_turn")
        self.assertTrue(config["ok"])
        self.assertEqual(len(self.manager.host_directives(sid)["directives"]), 1)
        (directory / "duels" / ("a" * 32 + ".jsonl")).write_text(
            json.dumps({"seq": 1, "time": "now", "turn": 1, "type": "summon", "importance": "high", "text": "莫邪召唤", "fields": {}}) + "\n", encoding="utf-8")
        events = self.manager.host_events(sid)
        self.assertEqual(events["events"][0]["seq"], 1)
        card = self.manager.host_position(sid)
        self.assertTrue(card["ok"])
        self.assertIn("手牌 5", card["text"])
        self.assertIn("本机手牌测试卡", card["text"])
        self.assertNotIn("OPPONENT_HIDDEN_CARD", json.dumps(card))
        self.assertNotIn("secret", json.dumps(card))
        self.assertEqual(card["position"]["state"]["zones"][1]["hand"], 5)
        self.assertEqual(card["position"]["state"]["zones"][0]["hand_cards"][0]["id"], 12345)
        self.assertNotIn("hand_cards", card["position"]["state"]["zones"][1])
        self.assertNotIn("hidden", json.dumps(card["position"]["state"]["zones"][1]["public_cards"]))
        self.assertEqual(self.manager.host_remove_directive(sid, config["directive"]["id"])["ok"], True)

    def test_takeover_gate_and_invalid_answer_sentinel(self):
        sid = self.manager.join("127.0.0.1", 7911, "test", "", "game/good.ydk", wait_seconds=0)["session_id"]
        self.request(sid, takeover_id="gate-1")
        self.manager._validator = lambda req, ans: ans.get("op") == "end"
        self.assertTrue(self.manager.host_takeover(sid, "next_decision")["ok"])
        invalid = self.manager.act(sid, 1, {"kind": "idle", "op": "draw", "index": 0})
        self.assertTrue(invalid["fallback_requested"])
        self.assertEqual(json.loads((self.manager.sessions[sid].directory / "brain" / "res" / "000001.json").read_text())["_error"], "invalid_answer")

    def test_default_host_launches_without_brain_daemon(self):
        result = self.manager.join("127.0.0.1", 7911, "test", "", "game/good.ydk", wait_seconds=0)
        self.assertEqual(result["control_mode"], "host")
        self.assertTrue(result["windbot_fallback"])
        args = self.spawn.call_args.args[0]
        self.assertIn("HostMode=True", args)
        self.assertNotIn("Brain=True", args)
        self.assertIsNone(result["daemon_alive"])

    def test_explicit_agent_launch_strict_and_unique_dirs(self):
        sid = self.agent()["session_id"]
        args = self.spawn.call_args.args[0]
        for flag in ["RoomOnly=False", "Brain=True", "BrainStrict=True", "AutoReady=False", "BrainTimeout=60000"]:
            self.assertIn(flag, args)
        self.assertEqual(self.manager.sessions[sid].control_mode, "agent")
        sid2 = self.agent()["session_id"]
        self.assertNotEqual(sid, sid2)
        self.assertNotEqual(self.manager.sessions[sid].directory, self.manager.sessions[sid2].directory)
        self.assertFalse(self.manager.status(sid)["windbot_fallback"])

    def test_current_observe_and_valid_act_exactly_once(self):
        sid = self.agent()["session_id"]
        self.request(sid)
        observed = self.manager.observe(sid)
        self.assertEqual(observed["pending_decisions"][0]["decision_id"], 1)
        self.assertEqual(observed["pending_decisions"][0]["state"]["turn"], 1)
        self.manager._validator = lambda req, ans: ans.get("op") == "end" and ans.get("index") == 0
        result = self.manager.act(sid, 1, {"kind": "idle", "op": "end", "index": 0})
        self.assertTrue(result["submitted"])
        self.assertFalse(result["server_confirmed"])
        self.assertFalse(result["bridge_acknowledged"])
        answer = json.loads((self.manager.sessions[sid].directory / "brain" / "res" / "000001.json").read_text())
        self.assertEqual(answer["_meta"], {"seq": 1, "source": "agent"})
        second = self.manager.act(sid, 1, {"op": "end", "index": 0})
        self.assertFalse(second["ok"])
        self.assertEqual(json.loads((self.manager.sessions[sid].directory / "brain" / "res" / "000001.json").read_text()), answer)
        observed = self.manager.observe(sid)
        self.assertEqual(observed["pending_decisions"], [])
        self.assertFalse(observed["last_acknowledged_or_submitted"]["bridge_acknowledged"])

    def test_expired_mismatched_and_consumed_requests_rejected(self):
        sid = self.agent()["session_id"]
        cases = [
            {"deadline_utc": "2000-01-01T00:00:00Z"},
            {"deadline_utc": "2030-01-01T00:00:00"},
            {"decision_id": 99}, {"seq": 99}, {"deadline_utc": None},
        ]
        for num, overrides in enumerate(cases, 1):
            self.request(sid, num, **overrides) if "seq" not in overrides else self.request(sid, num, decision_id=99)
            self.assertFalse(self.manager.act(sid, num, {"op": "end", "index": 0})["ok"])
        self.request(sid, 20)
        brain = self.manager.sessions[sid].directory / "brain"
        (brain / "req" / "000020.json").rename(brain / "timeout" / "000020.json")
        self.assertFalse(self.manager.act(sid, 20, {"op": "end", "index": 0})["ok"])
        for invalid_id in [True, 0, -1, "1"]:
            self.assertFalse(self.manager.act(sid, invalid_id, {})["ok"])

    def test_invalid_answer_and_wrong_mode_are_rejected(self):
        sid = self.agent()["session_id"]
        self.request(sid)
        self.manager._validator = lambda req, ans: False
        for answer in [{"kind": "card", "indices": [0]}, {"op": "bad"}, {"_error": "failed"}, {"_meta": {"source": "dsh"}}]:
            self.assertFalse(self.manager.act(sid, 1, answer)["ok"])
        self.assertFalse((self.manager.sessions[sid].directory / "brain" / "res" / "000001.json").exists())
        room_sid = self.join()["session_id"]
        self.assertEqual(self.manager.act(room_sid, 1, {})["error"], "duel_act_requires_agent_mode")

    def test_observe_done_snapshot_and_oversized_file_bounds(self):
        sid = self.agent()["session_id"]
        path = self.request(sid)
        path.rename(path.parent.parent / "done" / path.name)
        result = self.manager.observe(sid)
        self.assertTrue(result["last_acknowledged_or_submitted"]["bridge_acknowledged"])
        self.assertFalse(result["last_acknowledged_or_submitted"]["server_confirmed"])
        self.request(sid, 2).write_text("x" * (1024 * 1024 + 1))
        result = self.manager.observe(sid)
        self.assertEqual(result["pending_decisions"], [])
        self.assertTrue(result["observation_errors"])

    def test_gameplay_timeout_bounds(self):
        for timeout in [0, 301, float("nan"), True]:
            self.assertFalse(self.agent(decision_timeout=timeout)["ok"])
        self.assertFalse(self.agent(control_mode="builtin")["ok"])
        self.spawn.assert_not_called()

    def test_dsh_launches_owned_strict_daemon_and_reaps_on_game_exit(self):
        from unittest.mock import patch
        daemon = Mock(pid=6789)
        daemon.poll.return_value = None
        daemon.wait.side_effect = lambda timeout: setattr(daemon.poll, "return_value", 0)
        self.spawn.side_effect = [daemon, self.process]
        result = self.agent(control_mode="dsh", decision_timeout=10)
        sid = result["session_id"]
        command = self.spawn.call_args_list[0].args[0]
        self.assertIn("--strict", command)
        self.assertIn("8.0", command)
        self.assertEqual(self.manager.sessions[sid].daemon, daemon)
        self.process.poll.return_value = 0
        with patch("rooms.subprocess.run") as taskkill:
            self.manager.status(sid)
            taskkill.assert_called_once()
            self.assertIn(str(daemon.pid), taskkill.call_args.args[0])
        self.assertEqual(daemon.poll(), 0)

    def test_dsh_failed_game_start_reaps_daemon(self):
        from unittest.mock import patch
        daemon = Mock(pid=6789)
        daemon.poll.return_value = None
        daemon.wait.side_effect = lambda timeout: setattr(daemon.poll, "return_value", 0)
        self.spawn.side_effect = [daemon, OSError("HostInfo=secret-123")]
        with patch("rooms.subprocess.run") as taskkill:
            result = self.agent(control_mode="dsh")
        self.assertFalse(result["ok"])
        self.assertNotIn("secret-123", json.dumps(result))
        taskkill.assert_called_once()
        self.assertEqual(self.manager.sessions, {})

    def test_actual_shared_validator_checks_candidates_and_types(self):
        sid = self.agent()["session_id"]
        self.request(sid)
        for answer in [{"kind": "idle", "op": "end", "index": 99},
                       {"kind": "idle", "op": "end", "index": True},
                       {"kind": "idle", "op": "summon", "index": 0},
                       {"kind": "idle", "op": [], "index": 0}]:
            self.assertEqual(self.manager.act(sid, 1, answer)["error"], "invalid_answer")
        result = self.manager.act(sid, 1, {"kind": "idle", "op": "end", "index": 0})
        self.assertTrue(result["submitted"], result)

    def test_control_pending_has_no_success_claim(self):
        from unittest.mock import patch
        sid = self.agent()["session_id"]
        with patch("rooms.time.monotonic", side_effect=[0, 4]):
            result = self.manager.control(sid, "start")
        self.assertTrue(result["pending"])
        self.assertFalse(result["acknowledged"])
        self.assertFalse(result["server_confirmed"])
        request_path = self.manager.sessions[sid].directory / "control" / "req" / (result["request_id"] + ".json")
        self.assertEqual(json.loads(request_path.read_text())["action"], "start")

    def test_control_ack_is_not_server_confirmation(self):
        import threading
        sid = self.agent()["session_id"]
        self.snapshot(sid)
        directory = self.manager.sessions[sid].directory / "control"
        def acknowledge():
            import time
            for _ in range(100):
                requests = list((directory / "req").glob("*.json"))
                if requests:
                    req = json.loads(requests[0].read_text())
                    (directory / "res" / requests[0].name).write_text(json.dumps({"id": req["id"], "ok": True}))
                    return
                time.sleep(0.01)
        thread = threading.Thread(target=acknowledge)
        thread.start()
        result = self.manager.control(sid, "ready")
        thread.join()
        self.assertTrue(result["acknowledged"])
        self.assertFalse(result["server_confirmed"])
        self.assertFalse(result["status"]["ready_confirmed"])
        self.assertEqual(self.manager.control(self.join()["session_id"], "ready")["error"], "room_only_session")


class OfficialSdkTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_stdio_tool_discovery_and_catalogue_without_network(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        from smoke_client import structured
        params = StdioServerParameters(command=sys.executable, args=[str(HERE / "server.py")], cwd=str(HERE))
        with open(__import__("os").devnull, "w") as error_log:
            async with stdio_client(params, errlog=error_log) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    names = {tool.name for tool in (await session.list_tools()).tools}
                    self.assertEqual(names, {"duel_capabilities", "duel_list_decks", "duel_add_deck", "duel_join", "duel_status", "duel_leave", "duel_ready", "duel_start", "duel_observe", "duel_act", "duel_list_directives", "duel_add_directive", "duel_remove_directive", "duel_takeover", "duel_events", "duel_position", "duel_chat"})
                    caps = structured(await session.call_tool("duel_capabilities", {}))
                    self.assertTrue(caps["gameplay"])
                    self.assertEqual(caps["default_control_mode"], "host")
                    self.assertFalse(caps["auto_ready"])
                    decks = structured(await session.call_tool("duel_list_decks", {}))
                    self.assertIn("decks", decks)
                    result = structured(await session.call_tool("duel_join", {"host": "localhost", "port": 0, "name": "t", "password": "sdk-secret", "deck_id": "missing"}))
                    self.assertFalse(result["ok"])
                    self.assertNotIn("sdk-secret", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
