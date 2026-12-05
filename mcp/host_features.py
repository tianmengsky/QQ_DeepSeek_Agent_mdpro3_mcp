"""Durable host control, journal queries, and player-view position cards."""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import uuid

HOST_KINDS = ("idle", "battle", "card", "chain", "yesno", "option", "position")
HOST_SCOPES = {"next_decision", "this_turn", "kinds", "until_revoked"}
EXPIRIES = {"this_turn", "this_duel", "until_revoked"}
DIRECTIVE_TYPES = {"no_attack", "no_lethal", "keep_card", "style"}
SESSION_ID = re.compile(r"[0-9a-f]{32}\Z")
DUEL_ID = re.compile(r"[A-Za-z0-9_-]{1,80}\Z")
MAX_DIRECTIVES = 32


def failure(error: str) -> dict:
    return {"ok": False, "error": error}


def read_object(path: Path, missing: dict | None = None) -> dict:
    try:
        with path.open(encoding="utf-8-sig") as stream:
            raw = stream.read(1024 * 1024 + 1)
        obj = json.loads(raw) if len(raw) <= 1024 * 1024 else None
        if not isinstance(obj, dict):
            raise ValueError("expected_object")
        return obj
    except FileNotFoundError:
        if missing is None:
            raise
        return missing


def publish(path: Path, obj: dict) -> None:
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temp.open("x", encoding="utf-8") as stream:
            json.dump(obj, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def control_file(directory: Path) -> Path:
    return directory / "host-control.json"


def read_control(directory: Path) -> dict:
    return read_object(control_file(directory), {"directives": [], "takeover": None})


def read_state(directory: Path) -> dict:
    return read_object(directory / "host-state.json", {})


def active(item: dict, state: dict, live: bool, scope: str) -> bool:
    if not live:
        return False
    if state.get("status") in {"finished", "side_deck", "ended", "disconnected"}:
        return False
    if scope in {"until_revoked", "kinds", "next_decision"}:
        return True
    if item.get("duel_id") != state.get("duel_id") and item.get("duel_id") is not None:
        return False
    turn = state.get("turn", 0)
    return scope == "this_duel" or item.get("turn") == turn or item.get("turn") == 0 and turn == 1


def read_events(path: Path):
    try:
        with path.open("rb") as stream:
            for raw in stream:
                if not raw.endswith(b"\n"):
                    break  # Writer may still be appending the final record.
                event = json.loads(raw.decode("utf-8-sig"))
                if not isinstance(event, dict) or type(event.get("seq")) is not int:
                    raise ValueError("invalid_event")
                yield event
    except FileNotFoundError:
        return


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def one_line(value, limit=160) -> str:
    return " ".join(str(value).split())[:limit]


def _position_state(state: dict) -> dict:
    safe = dict(state) if isinstance(state, dict) else {}
    zones = safe.get("zones")
    if not isinstance(zones, list):
        return safe
    clean_zones = []
    for index, side in enumerate(zones):
        if not isinstance(side, dict):
            clean_zones.append(side)
            continue
        clean = dict(side)
        if index == 0:
            cards = clean.get("hand_cards")
            if isinstance(cards, list):
                clean["hand_cards"] = [
                    {"id": card["id"], **({"name": one_line(card.get("name"), 80)} if card.get("name") else {})}
                    for card in cards if isinstance(card, dict) and type(card.get("id")) is int and card["id"] > 0
                ]
            else:
                clean.pop("hand_cards", None)
        else:
            clean.pop("hand_cards", None)
        clean_zones.append(clean)
    safe["zones"] = clean_zones
    return safe


def summarize(state: dict, timeline: list, directives: list, receipts: list, gate, pending: list, budget: int) -> str:
    phase = {"Draw": "抽卡", "Standby": "准备", "Main1": "主要1", "BattleStart": "战斗开始",
             "BattleStep": "战斗", "Damage": "伤害", "DamageCalc": "伤害计算", "Battle": "战斗",
             "Main2": "主要2", "End": "结束"}
    lines = []
    if not state:
        lines.append("尚未收到对局局面。")
    else:
        player = {0: "我方", 1: "对手"}.get(state.get("player"), "未知")
        lines.append(f"第 {state.get('turn', 0)} 回合｜{player}｜{phase.get(state.get('phase'), state.get('phase', '未知'))}｜{state.get('status', '')}")
        for i, side in enumerate(state.get("zones") or []):
            cards = side.get("public_cards", [])
            field = [c for c in cards if str(c.get("zone", "")).lower() in {"monster", "spell", "field", "monsterzone", "spellzone", "spelltrapzone"}]
            field.extend(c if isinstance(c, dict) else {} for c in side.get("hidden_slots", []))
            def names(cards, stats=False):
                def label(card):
                    name = card.get("name") or (f"#{card['id']}" if card.get("id") else "盖卡")
                    position = card.get("position")
                    if stats and card.get("attack") is not None:
                        name += f" {card['attack']}/{card.get('defense', '?')}"
                    if stats and position:
                        name += " " + {"FaceUpAttack": "攻", "FaceUpDefence": "守", "FaceDownDefence": "里守"}.get(position, str(position))
                    return one_line(name, 60)
                return "、".join(label(card) for card in cards[:12]) or "无"
            lp = (state.get("lp", []) + ["?", "?"])[i]
            grave = [c for c in cards if str(c.get("zone", "")).lower() in {"grave", "graveyard"}]
            banished = [c for c in cards if str(c.get("zone", "")).lower() in {"banished", "removed"}]
            lines.append(f"{('我方', '对手')[min(i, 1)]} LP {lp}｜手牌 {side.get('hand', '?')}｜场上 {names(field, True)}")
            if i == 0 and isinstance(side.get("hand_cards"), list):
                lines.append("我方手牌：" + names(side["hand_cards"]))
            lines.append(f"墓地 {names(grave[-5:])}｜除外 {names(banished[-5:])}")
    dlabels = [one_line(f"{d['type']}:{d['id'][:8]} {d['params']} ({d['expiry']})", 105) for d in directives]
    lines.append("指令：" + ("；".join(dlabels[:6]) + (f" 等 {len(dlabels)} 条" if len(dlabels) > 6 else "") if dlabels else "无"))
    lines.append("接管：" + (one_line(f"{gate['scope']} {','.join(gate.get('kinds', []))}") if gate else "关闭"))
    for req in pending[:1]:
        lines.append(f"待决策 #{req['decision_id']} {req.get('kind')}｜截止 {req.get('deadline_utc')}｜提案 {one_line(req.get('proposal'), 120)}")
    for event in receipts[-4:]:
        lines.append(f"回执 #{event['seq']} {one_line(event.get('text', ''))}")
    text = "\n".join(lines)
    if len(text) >= budget:
        return text[:budget-1] + "…"
    # Favor important and recent entries; then present the surviving ones in chronological order.
    chosen = []
    remaining = budget - len(text) - len("\n时间线：")
    recent = timeline[-2:]
    ranked = recent + [e for e in reversed(timeline) if e["seq"] not in {r["seq"] for r in recent}]
    ranked[2:] = sorted(ranked[2:], key=lambda e: e.get("importance") != "high")
    for event in ranked:
        line = f"#{event['seq']} {one_line(event.get('text', ''))}"
        if len(line) + 1 <= remaining:
            chosen.append((event["seq"], line))
            remaining -= len(line) + 1
    return text + ("\n时间线：\n" + "\n".join(line for _, line in sorted(chosen)) if chosen else "")


class HostFeatures:
    """RoomManager extension. Public methods serialize config writes with its lifecycle lock."""

    def _host_directory(self, session_id, mutate=False):
        if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
            return None, None, "unknown_session"
        session = self.sessions.get(session_id)
        if session is None:
            path = self.runtime / session_id
            if not mutate and control_file(path).is_file():
                return path, None, None
            return None, None, "unknown_session"
        if session.control_mode != "host":
            return None, session, "host_mode_required"
        if mutate and session.process.poll() is not None:
            return None, session, "client_not_running"
        return session.directory, session, None

    def host_directives(self, session_id: str) -> dict:
        with self._lock:
            directory, session, err = self._host_directory(session_id)
            if err:
                return failure(err)
            state = read_state(directory)
            live = session is not None and session.process.poll() is None
            return {"ok": True, "directives": [dict(d, active=active(d, state, live, d["expiry"]))
                                              for d in read_control(directory)["directives"]]}

    def host_add_directive(self, session_id: str, type: str, params: dict | None = None,
                           source: str = "local", expiry: str = "this_duel") -> dict:
        kind = type
        if not isinstance(kind, str) or kind not in DIRECTIVE_TYPES:
            return failure("invalid_directive_type")
        if not isinstance(expiry, str) or expiry not in EXPIRIES:
            return failure("invalid_expiry")
        if not isinstance(source, str) or not source.strip() or len(source) > 256 or not source.isprintable():
            return failure("invalid_source")
        params = {} if params is None else params
        if not isinstance(params, dict):
            return failure("invalid_directive_params")
        if kind in {"no_attack", "no_lethal"} and params:
            return failure("invalid_directive_params")
        if kind == "keep_card":
            card = params.get("card")
            if set(params) != {"card"} or not ((isinstance(card, str) and card.strip() and card.isprintable() and len(card) <= 160)
                                               or (isinstance(card, int) and not isinstance(card, bool) and 0 < card <= 2147483647)):
                return failure("invalid_directive_params")
            if isinstance(card, str):
                params = {"card": card.strip()}
        if kind == "style" and (set(params) != {"mode"} or params.get("mode") not in ("soft", "normal")):
            return failure("invalid_directive_params")
        with self._lock:
            directory, session, err = self._host_directory(session_id, mutate=True)
            if err:
                return failure(err)
            state = read_state(directory)
            if expiry != "until_revoked" and state.get("status") in {"ended", "disconnected"}:
                return failure("duel_ended")
            config = read_control(directory)
            if len(config["directives"]) >= MAX_DIRECTIVES:
                return failure("directive_limit_reached")
            # Do not let the room secret enter the persisted rule or its later receipts.
            if session.password and any(session.password in v for v in (source, params.get("card", "")) if isinstance(v, str)):
                return failure("secret_in_content")
            directive = {"id": uuid.uuid4().hex, "type": kind, "params": params, "source": source,
                         "expiry": expiry, "created_utc": now_iso(), "turn": state.get("turn", 0),
                         "duel_id": state.get("duel_id")}
            config["directives"].append(directive)
            publish(control_file(directory), config)
            return {"ok": True, "directive": directive}

    def host_remove_directive(self, session_id: str, directive_id: str) -> dict:
        with self._lock:
            directory, _, err = self._host_directory(session_id, mutate=True)
            if err:
                return failure(err)
            config = read_control(directory)
            entries = config["directives"]
            config["directives"] = [d for d in entries if d["id"] != directive_id]
            if len(config["directives"]) == len(entries):
                return failure("unknown_directive")
            publish(control_file(directory), config)
            return {"ok": True, "removed": directive_id}

    def host_takeover(self, session_id: str, scope: str | None = None, kinds: list | None = None,
                      timeout_seconds: float = 15) -> dict:
        if scope is not None and (not isinstance(scope, str) or scope not in HOST_SCOPES):
            return failure("invalid_takeover_scope")
        if kinds is not None and (not isinstance(kinds, list) or any(k not in HOST_KINDS for k in kinds)
                                  or len(set(kinds)) != len(kinds)):
            return failure("invalid_takeover_kinds")
        if (scope == "kinds") != bool(kinds):
            return failure("invalid_takeover_kinds")
        if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
                or not 0.1 <= timeout_seconds <= 60 or not math.isfinite(timeout_seconds)):
            return failure("invalid_takeover_timeout")
        with self._lock:
            directory, _, err = self._host_directory(session_id, mutate=True)
            if err:
                return failure(err)
            state = read_state(directory)
            if scope is not None and state.get("status") in {"ended", "disconnected"}:
                return failure("duel_ended")
            config = read_control(directory)
            gate = None if scope is None else {"id": uuid.uuid4().hex, "scope": scope, "kinds": kinds or [],
                    "timeout_seconds": timeout_seconds, "turn": state.get("turn", 0), "duel_id": state.get("duel_id"),
                    "created_utc": now_iso()}
            config["takeover"] = gate
            publish(control_file(directory), config)
            return {"ok": True, "takeover": gate}

    def host_events(self, session_id: str, after_seq: int = 0, limit: int = 100, duel_id: str | None = None) -> dict:
        if not isinstance(after_seq, int) or isinstance(after_seq, bool) or after_seq < 0:
            return failure("invalid_after_seq")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 500:
            return failure("invalid_event_limit")
        with self._lock:
            directory, _, err = self._host_directory(session_id)
            if err:
                return failure(err)
            current = read_state(directory).get("duel_id")
        selected = current if duel_id is None else (None if duel_id == "room" else duel_id)
        batch = []
        if selected is not None:
            if not isinstance(selected, str) or not DUEL_ID.fullmatch(selected):
                return failure("invalid_duel_id")
            path = directory / "duels" / (selected + ".jsonl")
            if selected != current and not path.is_file():
                return failure("unknown_duel")
        else:
            path = directory / "room-events.jsonl"
        for event in read_events(path):
            if event["seq"] > after_seq:
                batch.append(event)
                if len(batch) > limit:
                    break
        return {"ok": True, "duel_id": selected, "events": batch[:limit], "has_more": len(batch) > limit,
                "next_seq": batch[min(len(batch), limit)-1]["seq"] if batch else after_seq}

    def host_position(self, session_id: str, max_chars: int = 1500, receipt_limit: int = 6) -> dict:
        if not isinstance(max_chars, int) or not 200 <= max_chars <= 8000:
            return failure("invalid_max_chars")
        if not isinstance(receipt_limit, int) or isinstance(receipt_limit, bool) or not 0 <= receipt_limit <= 30:
            return failure("invalid_receipt_limit")
        with self._lock:
            directory, session, err = self._host_directory(session_id)
            if err:
                return failure(err)
            live = session is not None and session.process.poll() is None
            state = _position_state(read_state(directory))
            config = read_control(directory)
            directives = [d for d in config["directives"] if active(d, state, live, d["expiry"])]
            gate = config.get("takeover")
            if gate and (not active(gate, state, live, gate["scope"]) or state.get("status") == "ended"):
                gate = None
            pending = self.observe(session_id)["pending_decisions"] if live else []
        recent_high, recent_normal, receipts = deque(maxlen=16), deque(maxlen=20), deque(maxlen=receipt_limit)
        journal = (directory / "duels" / (state["duel_id"] + ".jsonl")
                   if state.get("duel_id") else directory / "room-events.jsonl")
        for event in read_events(journal):
            if event.get("importance") == "high":
                recent_high.append(event)
            elif event.get("importance") == "normal":
                recent_normal.append(event)
            if event.get("type") in {"directive_receipt", "takeover_receipt"}:
                receipts.append(event)
            fields = event.get("fields", {})
            if gate and event.get("type") == "takeover_receipt" and fields.get("consumed") and fields.get("takeover_id") == gate["id"]:
                gate = None
        timeline = sorted([*recent_high, *recent_normal], key=lambda event: event["seq"])
        card = {"state": state, "timeline": timeline, "directives": directives, "receipts": list(receipts),
                "takeover": gate, "pending_decisions": pending, "process_alive": live}
        return {"ok": True, "text": summarize(state, timeline, directives, list(receipts), gate, pending, max_chars), "position": card}

    def host_chat(self, session_id: str, text: str) -> dict:
        if not isinstance(text, str) or not text.strip() or not text.isprintable():
            return failure("invalid_chat_text")
        try:
            if len(text.encode("utf-16-le")) > 510:
                return failure("invalid_chat_text")
        except UnicodeError:
            return failure("invalid_chat_text")
        with self._lock:
            _, session, err = self._host_directory(session_id, mutate=True)
            if err:
                return failure(err)
            if session.password and session.password in text:
                return failure("secret_in_content")
        return self.control(session_id, "chat", text=text)
