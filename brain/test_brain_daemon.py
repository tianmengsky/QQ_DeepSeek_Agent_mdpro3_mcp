import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

import brain_daemon


class BrainDaemonWakeupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = self.temp.name
        brain_daemon.ensure(self.root)
        request = {
            "seq": 42,
            "kind": "idle",
            "question": {
                "prompt": "Main phase: pick exactly one action.",
                "options": [{"op": "end", "index": 0, "name": "end phase"}],
            },
            "state": {"turn": 1, "phase": "Main1", "me": {}, "enemy": {}},
        }
        with open(os.path.join(self.root, "req", "000042.json"), "w", encoding="utf-8") as f:
            json.dump(request, f)

    def tearDown(self):
        self.temp.cleanup()

    @patch.object(brain_daemon, "load_key")
    @patch.object(brain_daemon, "ask_dsh", return_value=(
        '{"kind":"idle","op":"end","index":0}', ""))
    def test_event_submits_to_dsh_and_returns_correlated_response(self, ask_dsh, _load_key):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = brain_daemon.main(["--dir", self.root, "--once"])

        self.assertEqual(status, 0)
        prompt = ask_dsh.call_args.args[0]
        self.assertIn("游戏决策事件 #42", prompt)
        with open(os.path.join(self.root, "res", "000042.json"), encoding="utf-8") as f:
            answer = json.load(f)
        self.assertEqual(answer["op"], "end")
        self.assertEqual(answer["_meta"], {"seq": 42, "source": "dsh"})
        self.assertIn("seq 42 kind=idle", output.getvalue())

    @patch.object(brain_daemon, "load_key")
    @patch.object(brain_daemon, "ask_dsh", return_value=("not json", "model error"))
    def test_invalid_dsh_answer_is_marked_as_heuristic(self, ask_dsh, _load_key):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = brain_daemon.main(["--dir", self.root, "--once"])

        self.assertEqual(status, 0)
        self.assertEqual(ask_dsh.call_count, 1)
        with open(os.path.join(self.root, "res", "000042.json"), encoding="utf-8") as f:
            answer = json.load(f)
        self.assertEqual(answer["_meta"], {"seq": 42, "source": "heuristic"})


class StrictBrainTests(unittest.TestCase):
    setUp = BrainDaemonWakeupTests.setUp
    tearDown = BrainDaemonWakeupTests.tearDown

    @patch.object(brain_daemon, "heuristic")
    @patch.object(brain_daemon, "ask_dsh", return_value=("not json", "model failed"))
    @patch.object(brain_daemon, "load_key")
    def test_strict_failure_never_chooses_heuristic(self, _key, ask, heuristic):
        with contextlib.redirect_stdout(io.StringIO()):
            status = brain_daemon.main(["--dir", self.root, "--once", "--strict"])
        self.assertEqual(status, 2)
        heuristic.assert_not_called()
        with open(os.path.join(self.root, "res", "000042.json"), encoding="utf-8") as f:
            answer = json.load(f)
        self.assertEqual(answer["_meta"], {"seq": 42, "source": "error"})
        self.assertIn("_error", answer)
        self.assertNotIn("op", answer)

    @patch.object(brain_daemon, "ask_dsh")
    @patch.object(brain_daemon, "load_key")
    def test_expired_event_does_not_wake_model_or_write_late_response(self, _key, ask):
        path = os.path.join(self.root, "req", "000042.json")
        with open(path, encoding="utf-8") as f:
            req = json.load(f)
        req["deadline_utc"] = "2000-01-01T00:00:00Z"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(req, f)
        with contextlib.redirect_stdout(io.StringIO()):
            status = brain_daemon.main(["--dir", self.root, "--once", "--strict"])
        self.assertEqual(status, 2)
        ask.assert_not_called()
        self.assertFalse(os.path.exists(os.path.join(self.root, "res", "000042.json")))

    def test_strict_success_records_model_source_without_fallback(self):
        with patch.object(brain_daemon, "ask_dsh", return_value=(
                '{"kind":"idle","op":"end","index":0}', "")), \
             patch.object(brain_daemon, "heuristic") as heuristic, \
             contextlib.redirect_stdout(io.StringIO()):
            answer = brain_daemon.process_request(self.root, "000042.json", "dsh", 5, io.StringIO(), strict=True)
        self.assertEqual(answer["_meta"]["source"], "dsh")
        heuristic.assert_not_called()

    def test_exclusive_result_write_preserves_first_answer(self):
        first = {"kind": "idle", "op": "end", "index": 0}
        brain_daemon.write_res(self.root, 42, first, overwrite=False)
        with self.assertRaises(FileExistsError):
            brain_daemon.write_res(self.root, 42, {"bad": True}, overwrite=False)
        with open(os.path.join(self.root, "res", "000042.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), first)


class DecisionValidationTests(unittest.TestCase):
    def test_candidates_types_and_card_count_are_enforced(self):
        idle = {"kind": "idle", "question": {"options": [{"op": "summon", "index": 2}]}}
        self.assertTrue(brain_daemon.valid(idle, {"kind": "idle", "op": "summon", "index": 2}))
        for index in (0, -1, True, "2", [], {}):
            with self.subTest(index=index):
                self.assertFalse(brain_daemon.valid(idle, {"kind": "idle", "op": "summon", "index": index}))
        card = {"kind": "card", "question": {"cards": [{"index": 0}, {"index": 1}], "min": 1, "max": 2, "cancelable": False}}
        for indices in ([], [0, 0], [2], [True], "0", {}, [0, 1, 2]):
            with self.subTest(indices=indices):
                self.assertFalse(brain_daemon.valid(card, {"kind": "card", "indices": indices}))
        self.assertTrue(brain_daemon.valid(card, {"kind": "card", "indices": [0, 1]}))
        card["question"]["cancelable"] = True
        self.assertTrue(brain_daemon.valid(card, {"kind": "card", "indices": []}))

    def test_forced_chain_yesno_and_start_choices(self):
        chain = {"kind": "chain", "question": {"options": [{"index": 0, "forced": True}]}}
        self.assertFalse(brain_daemon.valid(chain, {"kind": "chain", "index": -1}))
        self.assertTrue(brain_daemon.valid(chain, {"kind": "chain", "index": 0}))
        for value in ("false", 0, 1, None, []):
            self.assertFalse(brain_daemon.valid({"kind": "yesno", "question": {}}, {"kind": "yesno", "yes": value}))
        self.assertTrue(brain_daemon.valid({"kind": "yesno", "question": {}}, {"kind": "yesno", "yes": False}))
        for kind, options in (("rps", [1, 2, 3]), ("turn", [0, 1]), ("position", [0]), ("option", [2, 5])):
            req = {"kind": kind, "question": {"options": [{"index": i} for i in options]}}
            self.assertTrue(brain_daemon.valid(req, {"kind": kind, "index": options[0]}))
            self.assertFalse(brain_daemon.valid(req, {"kind": kind, "index": 99}))

    def test_malformed_json_shapes_are_rejected_without_exceptions(self):
        for req in (None, [], {}, {"kind": "idle", "question": []}, {"kind": "card", "question": {"cards": [None]}}):
            for answer in (None, [], {}, {"kind": "idle", "op": {}, "index": {}}):
                with self.subTest(req=req, answer=answer):
                    self.assertFalse(brain_daemon.valid(req, answer))


class DshProcessTests(unittest.TestCase):
    @patch.object(brain_daemon.subprocess, "Popen")
    def test_launches_electron_cli_without_cmd_shell(self, popen):
        process = Mock(returncode=0)
        popen.return_value = process

        output, error = brain_daemon.ask_dsh("synthetic prompt", 5)

        self.assertEqual((output, error), ("", ""))
        command = popen.call_args.args[0]
        self.assertEqual(command, [
            brain_daemon.DSH_EXE, "--expose-internals", brain_daemon.DSH_CLI,
            "headless", "synthetic prompt",
        ])
        self.assertEqual(popen.call_args.kwargs["env"]["ELECTRON_RUN_AS_NODE"], "1")
        self.assertNotEqual(command[0], "cmd")

    @patch.object(brain_daemon.subprocess, "Popen")
    def test_nonzero_exit_rejects_even_valid_leftover_json(self, popen):
        def launch(*_args, **kwargs):
            kwargs["stdout"].write(b'{"kind":"idle","op":"end","index":0}')
            return Mock(returncode=1)
        popen.side_effect = launch
        output, error = brain_daemon.ask_dsh("synthetic prompt", 5)
        self.assertIsNone(output)
        self.assertIn("exit code 1", error)

    @patch.object(brain_daemon, "_kill_process_tree")
    @patch.object(brain_daemon.subprocess, "Popen")
    def test_timeout_terminates_process_tree(self, popen, kill_tree):
        process = Mock(pid=1234, returncode=None)
        process.wait.side_effect = [
            brain_daemon.subprocess.TimeoutExpired("dsh", 0.01),
            brain_daemon.subprocess.TimeoutExpired("dsh", 5),
        ]
        popen.return_value = process

        output, error = brain_daemon.ask_dsh("synthetic prompt", 0.01)

        self.assertIsNone(output)
        self.assertIn("timeout", error)
        kill_tree.assert_called_once_with(1234)
        process.kill.assert_called_once_with()


@unittest.skipUnless(os.environ.get("MDPRO3_LIVE_DSH") == "1", "set MDPRO3_LIVE_DSH=1 for a real DSH request")
class LiveDshWakeupTests(unittest.TestCase):
    def test_synthetic_game_event_reaches_dsh_and_returns(self):
        with tempfile.TemporaryDirectory() as root:
            brain_daemon.ensure(root)
            request = {
                "seq": 901,
                "kind": "idle",
                "question": {
                    "prompt": "Main phase: pick exactly one action.",
                    "options": [{"op": "end", "index": 0, "name": "end phase"}],
                },
                "state": {"turn": 1, "phase": "Main1", "me": {}, "enemy": {}},
            }
            with open(os.path.join(root, "req", "000901.json"), "w", encoding="utf-8") as f:
                json.dump(request, f)

            status = brain_daemon.main(["--dir", root, "--once", "--timeout", "90"])
            self.assertEqual(status, 0)
            with open(os.path.join(root, "res", "000901.json"), encoding="utf-8") as f:
                answer = json.load(f)
            self.assertEqual(answer["op"], "end")
            with open(os.path.join(root, "daemon.log"), encoding="utf-8") as log_file:
                diagnostics = log_file.read()
            self.assertEqual(
                answer.get("_meta"),
                {"seq": 901, "source": "dsh"},
                diagnostics,
            )


if __name__ == "__main__":
    unittest.main()
