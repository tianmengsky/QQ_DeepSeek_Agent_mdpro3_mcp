"""Managed WindBot lifecycle, packet telemetry, and strict Agent/DSH decision bridge."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from decks import DeckError, DeckStore
from host_features import HostFeatures, HOST_KINDS, DIRECTIVE_TYPES

PHASES = {"starting", "connected", "joined", "room", "ready", "duel_blocked", "error", "disconnected", "duel", "decision", "ended", "decision_error"}
TERMINAL_PHASES = {"error", "duel_blocked", "ended", "decision_error"}
MODES = {"agent", "dsh", "room_only", "host"}
MAX_JSON_BYTES = 1024 * 1024


@dataclass
class Session:
    session_id: str
    process: object
    directory: Path
    host: str
    port: int
    name: str
    deck_id: str
    deck_sha256: str
    password: str = field(repr=False)
    control_mode: str = "agent"
    daemon: object | None = None
    last_snapshot: dict | None = None
    last_decision: dict | None = None
    left: bool = False
    lifecycle_error: str | None = None


def redact(value, secret: str):
    if not secret:
        return value
    if isinstance(value, str):
        return value.replace(secret, "[redacted]")
    if isinstance(value, dict):
        return {key: redact(item, secret) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, secret) for item in value]
    return value


def read_json(path: Path) -> dict:
    if path.stat().st_size > MAX_JSON_BYTES:
        raise ValueError("oversized_json")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("expected_json_object")
    return data


def atomic_new_json(path: Path, data: dict):
    """Publish a complete file without replacing an existing response, including across processes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, allow_nan=False)
        os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def decision_deadline(req: dict) -> datetime:
    raw = req.get("deadline_utc")
    if not isinstance(raw, str):
        raise ValueError("missing_deadline")
    deadline = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if deadline.tzinfo is None:
        raise ValueError("deadline_requires_timezone")
    return deadline


class RoomManager(HostFeatures):
    def __init__(self, decks: DeckStore, executable: Path, runtime: Path, popen=None,
                 brain_script: Path | None = None, validator=None):
        self.decks = decks
        self.executable = Path(executable).resolve()
        self.runtime = Path(runtime).resolve()
        self.brain_script = brain_script or Path(__file__).resolve().parent.parent / "brain" / "brain_daemon.py"
        self._validator = validator
        self._popen = popen or subprocess.Popen
        self.sessions: dict[str, Session] = {}
        self._lock = threading.RLock()
        self._closed = False
        self._stop = threading.Event()
        self._monitor = None

    def capabilities(self) -> dict:
        return {
            "implementation": "mdpro3-managed-mcp/2", "transport": "stdio",
            "tools": ["duel_capabilities", "duel_list_decks", "duel_add_deck", "duel_join", "duel_status", "duel_leave",
                      "duel_ready", "duel_start", "duel_observe", "duel_act", "duel_list_directives", "duel_add_directive",
                      "duel_remove_directive", "duel_takeover", "duel_events", "duel_position", "duel_chat"],
            "room_only": False, "gameplay": True, "control_modes": sorted(MODES), "default_control_mode": "host",
            "auto_ready": False, "windbot_fallback": True,
            "selection_support": [*HOST_KINDS, "rps", "turn", "place", "sum", "tribute", "counter", "sorting", "announce"],
            "selection_support_scope": "host_uses_native_executor_for_all_selection_types; directives_and_takeover_cover_supported_kinds",
            "directive_types": sorted(DIRECTIVE_TYPES),
            "keep_card_match": "identified own card id or localized card name; no hidden identity inference",
            "keep_card_scope": "supported cost/material selection and tribute selection",
            "no_lethal_scope": "direct or attack-position-vs-attack-position battle damage only; excludes effect damage",
            "takeover_supported_kinds": list(HOST_KINDS),
            "style_soft": "skip_optional_battle_or_attack_when_a_phase_exit_is_legal",
            "ready_policy": "explicit_tool_request; server_may_independently_mark_ready; ready_confirmed_is_packet_observation",
            "join_proof": "packet_telemetry_joined_and_player_seat",
            "deck_upload_is_acceptance": False, "max_join_wait_seconds": 20,
            "decision_timeout_seconds": {"minimum": 1, "maximum": 300, "default": 60},
            "takeover_timeout_seconds": {"minimum": 0.1, "maximum": 60, "default": 15, "bounded_by_remaining_turn_time": True},
            "host_decision_path": "in_process_native_executor_then_directive_filter_then_optional_file_takeover",
            "remote_compatibility": "must_be_verified_per_server",
        }

    @staticmethod
    def _validate(host, port, name, password, version, wait_seconds):
        if not isinstance(host, str) or not host or len(host) > 253 or any(c.isspace() or ord(c) < 32 for c in host):
            return "invalid_host"
        if type(port) is not int or not 1 <= port <= 65535:
            return "invalid_port"
        if not isinstance(name, str) or not name or name != name.strip() or any(ord(c) < 32 for c in name) or len(name.encode("utf-16-le")) > 38:
            return "invalid_name"
        if not isinstance(password, str) or password != password.strip() or any(ord(c) < 32 for c in password) or len(password.encode("utf-16-le")) > 38:
            return "invalid_password_length_or_characters"
        try:
            protocol = int(version, 0) if isinstance(version, str) else version
            if type(protocol) is not int or not 0 <= protocol <= 65535:
                return "invalid_version"
        except ValueError:
            return "invalid_version"
        if isinstance(wait_seconds, bool) or not isinstance(wait_seconds, (int, float)) or not math.isfinite(wait_seconds) or not 0 <= wait_seconds <= 20:
            return "wait_seconds_must_be_between_0_and_20"
        return None

    def _spawn(self, command, cwd, daemon=False):
        options = dict(cwd=str(cwd), shell=False, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if daemon:
            if os.name == "nt":
                options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                options["start_new_session"] = True
        return self._popen(command, **options)

    def _stop_process(self, process, descendants=False) -> bool:
        if process is None or process.poll() is not None:
            return True
        try:
            if descendants and os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False)
            elif descendants:
                os.killpg(process.pid, signal.SIGTERM)
            else:
                process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                if descendants and os.name != "nt":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
                process.wait(timeout=3)
            return process.poll() is not None
        except (OSError, subprocess.TimeoutExpired):
            return False

    def _maintain(self, session: Session):
        if session.process.poll() is not None:
            self._stop_process(session.daemon, descendants=True)
        elif session.daemon is not None and session.daemon.poll() is not None and not session.left:
            session.lifecycle_error = "decision_daemon_exited"
            self._stop_process(session.process)

    def _start_monitor(self):
        if self._monitor is not None:
            return
        def monitor():
            while not self._stop.wait(0.5):
                with self._lock:
                    for session in list(self.sessions.values()):
                        self._maintain(session)
        self._monitor = threading.Thread(target=monitor, name="mdpro3-owned-process-monitor", daemon=True)
        self._monitor.start()

    def join(self, host: str, port: int, name: str, password: str, deck_id: str,
             version: str = "0x1362", wait_seconds: float = 10,
             control_mode: str = "host", decision_timeout: float = 60) -> dict:
        error = self._validate(host, port, name, password, version, wait_seconds)
        if error:
            return {"ok": False, "error": error}
        if control_mode not in MODES:
            return {"ok": False, "error": "invalid_control_mode"}
        if isinstance(decision_timeout, bool) or not isinstance(decision_timeout, (int, float)) or not math.isfinite(decision_timeout) or not 1 <= decision_timeout <= 300:
            return {"ok": False, "error": "decision_timeout_must_be_between_1_and_300"}
        try:
            _, text, _ = self.decks.selected(deck_id)
        except (DeckError, OSError) as exc:
            return redact({"ok": False, "error": str(exc) if isinstance(exc, DeckError) else "deck_read_failed"}, password)
        session_id = uuid.uuid4().hex
        with self._lock:
            if self._closed:
                return {"ok": False, "error": "server_stopping"}
            directory = self.runtime / session_id
            daemon = process = None
            try:
                directory.mkdir(parents=True, exist_ok=False)
                deckfile = directory / "deck.ydk"
                deckfile.write_text(text, encoding="utf-8")
                brain = directory / "brain"
                control = directory / "control"
                for subdir in ("req", "res", "done", "timeout"):
                    (brain / subdir).mkdir(parents=True)
                (directory / "duels").mkdir()
                for subdir in ("req", "res"):
                    (control / subdir).mkdir(parents=True)
                if control_mode == "host":
                    publish_host_control = {"directives": [], "takeover": None}
                    (directory / "host-control.json").write_text(json.dumps(publish_host_control), encoding="utf-8")
                if control_mode == "dsh":
                    # The daemon's model budget ends before the bridge's hard deadline.
                    daemon_budget = max(0.5, decision_timeout * 0.8)
                    daemon = self._spawn([sys.executable, str(self.brain_script), "--dir", str(brain),
                                          "--mode", "dsh", "--timeout", str(daemon_budget), "--strict"],
                                         self.brain_script.parent, daemon=True)
                command = [str(self.executable), f"Name={name}", f"Host={host}", f"Port={port}",
                           f"HostInfo={password}", "Deck=Swordsoul", f"DeckFile={deckfile}",
                           f"Version={version}", "Chat=False", "Debug=False", "AutoReady=False",
                           f"RoomOnly={control_mode == 'room_only'}", f"ManagedStatusFile={directory / 'status.json'}",
                           f"ManagedControlDir={control}"]
                if control_mode == "host":
                    command += ["HostMode=True", f"HostDir={directory}", f"BrainDir={brain}"]
                elif control_mode != "room_only":
                    command += ["Brain=True", "BrainStrict=True", f"BrainDir={brain}",
                                f"BrainTimeout={int(decision_timeout * 1000)}"]
                process = self._spawn(command, self.executable.parent)
            except Exception:
                self._stop_process(daemon, descendants=True)
                self._stop_process(process)
                # Never serialize exceptions: they may include secret-bearing argv.
                return {"ok": False, "error": "client_launch_failed"}
            self.sessions[session_id] = Session(session_id, process, directory, host, port, name,
                                                deck_id, hashlib.sha256(text.encode("utf-8")).hexdigest(), password,
                                                control_mode=control_mode, daemon=daemon)
            self._start_monitor()
        deadline = time.monotonic() + wait_seconds
        while True:
            result = self.status(session_id)
            if result.get("joined_confirmed") or result.get("error") or not result.get("process_alive") or time.monotonic() >= deadline:
                return result
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))

    def status(self, session_id: str) -> dict:
        with self._lock:
            session = self.sessions.get(session_id)
            if session is None:
                return {"ok": False, "error": "unknown_session"}
            self._maintain(session)
            path = session.directory / "status.json"
            telemetry_issue = None
            try:
                snapshot = read_json(path)
                if snapshot.get("phase") not in PHASES:
                    raise ValueError("invalid")
                session.last_snapshot = snapshot
            except FileNotFoundError:
                telemetry_issue = "not_received"
            except (ValueError, OSError):
                telemetry_issue = "temporarily_unreadable"
            snapshot = session.last_snapshot or {}
            alive = session.process.poll() is None
            seat = snapshot.get("seat")
            seat = seat if type(seat) is int and 0 <= seat <= 3 else None
            error = snapshot.get("error")
            error = {"code": error.get("code"), "type": str(error.get("type", "unknown"))[:120]} if isinstance(error, dict) else None
            if session.lifecycle_error:
                error = {"code": "daemon_exited", "type": session.lifecycle_error}
            players = []
            for player in (snapshot.get("players") or [])[:8]:
                if isinstance(player, dict):
                    players.append({"seat": player.get("seat"), "name": str(player.get("name", ""))[:80], "ready": player.get("ready") is True})
            phase = snapshot.get("phase", "starting")
            joined_confirmed = alive and phase in {"joined", "room", "ready", "duel", "decision"} and snapshot.get("connected") is True and snapshot.get("joined") is True and seat is not None and error is None
            result = {
                "ok": True, "session_id": session_id, "pid": session.process.pid,
                "host": session.host, "port": session.port, "name": session.name,
                "deck_id": session.deck_id, "deck_sha256": session.deck_sha256,
                "control_mode": session.control_mode, "room_only": session.control_mode == "room_only",
                "auto_ready": False, "windbot_fallback": session.control_mode == "host", "process_alive": alive,
                "daemon_alive": session.daemon.poll() is None if session.daemon is not None else None,
                "phase": phase if alive or phase in TERMINAL_PHASES else "disconnected",
                "connected": alive and snapshot.get("connected") is True,
                "joined": snapshot.get("joined") is True, "joined_confirmed": bool(joined_confirmed),
                "deck_uploaded": snapshot.get("deck_uploaded") is True,
                "deck_acceptance": "not_asserted_from_upload", "seat": seat,
                "is_host": snapshot.get("is_host") is True, "ready_confirmed": snapshot.get("ready_confirmed") is True,
                "players": players, "updated_at": snapshot.get("updated_at"), "last_packet": snapshot.get("last_packet"),
                "telemetry_available": session.last_snapshot is not None, "telemetry_issue": telemetry_issue,
                "error": error, "exit_code": session.process.poll(), "left": session.left,
            }
            return redact(result, session.password)

    def control(self, session_id: str, action: str, text: str | None = None) -> dict:
        with self._lock:
            session = self.sessions.get(session_id)
            if session is None:
                return {"ok": False, "error": "unknown_session"}
            if action not in {"ready", "unready", "start", "chat"}:
                return {"ok": False, "error": "invalid_control_action"}
            if action == "chat" and session.control_mode != "host":
                return {"ok": False, "error": "host_mode_required"}
            if session.control_mode == "room_only":
                return {"ok": False, "error": "room_only_session"}
            status = self.status(session_id)
            if not status["process_alive"]:
                return {"ok": False, "error": "client_not_running"}
            request_id = uuid.uuid4().hex
            root = session.directory / "control"
            try:
                payload = {"id": request_id, "action": action}
                if action == "chat":
                    payload["message"] = text
                atomic_new_json(root / "req" / f"{request_id}.json", payload)
            except (OSError, ValueError):
                return {"ok": False, "error": "control_write_failed"}
        deadline = time.monotonic() + 3
        while True:
            try:
                acknowledgement = read_json(root / "res" / f"{request_id}.json")
                if acknowledgement.get("id") == request_id:
                    result = {"ok": acknowledgement.get("ok") is True, "session_id": session_id,
                              "request_id": request_id, "action": action, "acknowledged": True,
                              "server_confirmed": False, "status": self.status(session_id)}
                    if acknowledgement.get("error") is not None:
                        result["error"] = acknowledgement["error"]
                    return redact(result, session.password)
            except (OSError, ValueError):
                pass
            if time.monotonic() >= deadline:
                return {"ok": True, "session_id": session_id, "request_id": request_id, "action": action,
                        "pending": True, "acknowledged": False, "server_confirmed": False}
            time.sleep(0.05)

    def _request(self, session: Session, decision_id: int) -> tuple[Path, dict]:
        if type(decision_id) is not int or decision_id <= 0:
            raise ValueError("invalid_decision_id")
        brain = session.directory / "brain"
        filename = f"{decision_id:06d}.json"
        if any((brain / category / filename).exists() for category in ("res", "done", "timeout")):
            raise ValueError("decision_already_answered_or_expired")
        path = brain / "req" / filename
        try:
            req = read_json(path)
        except FileNotFoundError as exc:
            raise ValueError("decision_not_pending") from exc
        if req.get("seq") != decision_id or req.get("decision_id") != decision_id:
            raise ValueError("decision_identity_mismatch")
        if decision_deadline(req) <= datetime.now(timezone.utc):
            raise ValueError("decision_expired")
        return path, req

    def observe(self, session_id: str) -> dict:
        with self._lock:
            session = self.sessions.get(session_id)
            if session is None:
                return {"ok": False, "error": "unknown_session"}
            status = self.status(session_id)
            brain = session.directory / "brain"
            requests = []
            errors = []
            for path in sorted((brain / "req").glob("*.json"))[:16]:
                try:
                    _, req = self._request(session, int(path.stem))
                    requests.append(req)
                except (OSError, ValueError):
                    errors.append({"file": path.name, "error": "not_current_or_unreadable"})
            # Recover the most recently bridge-acknowledged request even after an MCP restart-free gap.
            latest = sorted((brain / "done").glob("*.json"), key=lambda path: path.name, reverse=True)
            last = session.last_decision
            if latest:
                try:
                    acknowledged = read_json(latest[0])
                    last = {"request": acknowledged, "bridge_acknowledged": True, "server_confirmed": False}
                    session.last_decision = last
                except (OSError, ValueError):
                    pass
            if last and "decision_id" in last:
                filename = f"{last['decision_id']:06d}.json"
                last = dict(last, bridge_acknowledged=(brain / "done" / filename).exists(), server_confirmed=False)
                session.last_decision = last
            result = {"ok": True, "session_id": session_id, "status": status,
                      "pending_decisions": requests, "scan_limit": 16,
                      "last_acknowledged_or_submitted": last, "observation_errors": errors}
            return redact(result, session.password)

    def _valid(self, req: dict, answer: dict) -> bool:
        if self._validator is None:
            spec = importlib.util.spec_from_file_location("mdpro3_shared_brain_validation", self.brain_script)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self._validator = module.valid
        try:
            return self._validator(req, answer) is True
        except Exception:
            return False

    def act(self, session_id: str, decision_id: int, answer: dict) -> dict:
        with self._lock:
            session = self.sessions.get(session_id)
            if session is None:
                return {"ok": False, "error": "unknown_session"}
            host = session.control_mode == "host"
            if session.control_mode not in {"agent", "host"}:
                return {"ok": False, "error": "duel_act_requires_agent_mode"}
            if not self.status(session_id)["process_alive"]:
                return {"ok": False, "error": "client_not_running"}
            source = "host" if host else "agent"
            try:
                path, req = self._request(session, decision_id)
                if host and not req.get("takeover_id"):
                    return {"ok": False, "error": "decision_not_pending"}
                valid = (isinstance(answer, dict) and answer.get("_error") is None and "_meta" not in answer
                         and answer.get("kind", req.get("kind")) == req.get("kind") and self._valid(req, answer))
                if not valid and not host:
                    return {"ok": False, "error": "invalid_answer"}
                payload = ({"_error": "invalid_answer"} if not valid else dict(answer, kind=req["kind"]))
                payload["_meta"] = {"seq": decision_id, "source": source}
                # Recheck after validation: the bridge may have timed out or consumed the request.
                _, current = self._request(session, decision_id)
                if current != req:
                    return {"ok": False, "error": "decision_changed"}
                atomic_new_json(session.directory / "brain" / "res" / path.name, payload)
            except FileExistsError:
                return {"ok": False, "error": "decision_already_answered_or_expired"}
            except (OSError, ValueError) as exc:
                return {"ok": False, "error": str(exc) if isinstance(exc, ValueError) else "decision_io_failed"}
            except Exception:
                return {"ok": False, "error": "decision_validation_unavailable"}
            if not valid:
                return {"ok": False, "error": "invalid_answer", "fallback_requested": True}
            session.last_decision = {"decision_id": decision_id, "request": req, "answer": payload}
            return {"ok": True, "session_id": session_id, "decision_id": decision_id, "submitted": True,
                    "bridge_acknowledged": (session.directory / "brain" / "done" / path.name).exists(),
                    "server_confirmed": False, "source": source}

    def leave(self, session_id: str) -> dict:
        with self._lock:
            session = self.sessions.get(session_id)
            if session is None:
                return {"ok": False, "error": "unknown_session"}
            session.left = True
            daemon_stopped = self._stop_process(session.daemon, descendants=True)
            game_stopped = self._stop_process(session.process)
            if not (daemon_stopped and game_stopped):
                return {"ok": False, "session_id": session_id, "error": "owned_process_stop_failed"}
            return {"ok": True, "session_id": session_id, "process_alive": session.process.poll() is None,
                    "daemon_alive": session.daemon.poll() is None if session.daemon is not None else None, "left": True}

    def close(self):
        self._stop.set()
        with self._lock:
            self._closed = True
            for session_id in list(self.sessions):
                self.leave(session_id)
