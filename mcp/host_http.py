"""Loopback-only HTTP transport for a single long-lived room manager."""
from __future__ import annotations

import argparse
import inspect
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

ROUTES = {
    "capabilities": "capabilities", "decks/list": "list_decks", "decks/add": "add_deck",
    "rooms/join": "join", "rooms/leave": "leave", "rooms/ready": "control",
    "rooms/status": "status", "decisions/pending": "observe", "decisions/submit": "act",
    "directives/list": "host_directives", "directives/add": "host_add_directive",
    "directives/remove": "host_remove_directive", "takeover": "host_takeover",
    "events": "host_events", "position": "host_position", "chat": "host_chat",
}
MAX_BODY = 1024 * 1024


def status_for(result):
    if result.get("ok"):
        return 200
    error = result.get("error", "")
    if error.startswith("unknown_") or error == "decision_not_pending":
        return 404
    if error in {"client_not_running", "duel_ended", "decision_expired", "decision_changed",
                 "decision_already_answered_or_expired", "host_mode_required", "room_only_session",
                 "duel_act_requires_agent_mode", "directive_limit_reached"}:
        return 409
    if error.endswith("_failed") or error in {"server_stopping", "decision_validation_unavailable"}:
        return 503
    return 400


def make_http(manager, port: int):
    from decks import DeckError

    def add_deck(name: str, path: str | None = None, ydk_text: str | None = None):
        try:
            return manager.decks.add(name, path, ydk_text)
        except (DeckError, OSError) as exc:
            return {"ok": False, "error": str(exc) if isinstance(exc, DeckError) else "deck_import_failed"}

    def ready(session_id: str, ready: bool = True):
        if type(ready) is not bool:
            return {"ok": False, "error": "invalid_ready"}
        return manager.control(session_id, "ready" if ready else "unready")

    def start(session_id: str):
        return manager.control(session_id, "start")

    routes = {"/v1/" + path: getattr(manager, method) for path, method in ROUTES.items()
              if path not in {"rooms/ready", "decks/list", "decks/add"}}
    routes.update({"/v1/decks/list": manager.decks.list, "/v1/decks/add": add_deck,
                   "/v1/rooms/ready": ready, "/v1/rooms/start": start})

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(25)
            super().setup()

        def log_message(self, format, *args):
            pass  # Request targets and bodies may contain user data.

        def send_json(self, code, data):
            body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_POST(self):
            # Reject cross-origin browser calls and nonlocal Host headers (including DNS rebinding).
            authority = self.headers.get("Host", "")
            if self.headers.get("Origin") is not None or authority not in {"127.0.0.1", f"127.0.0.1:{self.server.server_port}"}:
                self.send_json(403, {"ok": False, "error": "loopback_client_required"})
                return
            method = routes.get(self.path)
            if method is None:
                self.send_json(404, {"ok": False, "error": "unknown_endpoint"})
                return
            if self.headers.get_content_type() != "application/json":
                self.send_json(415, {"ok": False, "error": "json_required"})
                return
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                length = -1
            if not 0 <= length <= MAX_BODY:
                self.send_json(413, {"ok": False, "error": "invalid_body_length"})
                return
            try:
                args = json.loads(self.rfile.read(length))
                if not isinstance(args, dict):
                    raise ValueError
                inspect.signature(method).bind(**args)
            except (ValueError, TypeError, OSError, RecursionError):
                self.send_json(400, {"ok": False, "error": "invalid_request"})
                return
            try:
                result = method(**args)
                code = status_for(result) if "ok" in result else 200
            except (TypeError, AttributeError, OverflowError):
                code, result = 400, {"ok": False, "error": "invalid_request"}
            except Exception:
                code, result = 503, {"ok": False, "error": "host_operation_failed"}
            self.send_json(code, result)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


class HostClient:
    """RoomManager-shaped adapter used by MCP when an HTTP host is configured."""

    def __init__(self, port: int):
        if not 1 <= port <= 65535:
            raise ValueError("invalid_host_port")
        self.url = f"http://127.0.0.1:{port}/v1/"
        self.opener = build_opener(ProxyHandler({}))
        self.decks = self

    def call(self, path, args):
        try:
            data = json.dumps(args, ensure_ascii=False, allow_nan=False).encode("utf-8")
            request = Request(self.url + path, data=data, headers={"Content-Type": "application/json"})
            try:
                response = self.opener.open(request, timeout=25)
            except HTTPError as exc:
                response = exc
            with response:
                return json.load(response)
        except (OSError, URLError, ValueError):
            return {"ok": False, "error": "host_unavailable"}

    def close(self):
        pass

    def control(self, session_id, action):
        if action == "start":
            return self.call("rooms/start", {"session_id": session_id})
        return self.call("rooms/ready", {"session_id": session_id, "ready": action == "ready"})

    def list(self):
        return self.call("decks/list", {})

    def add(self, name, path, ydk_text):
        return self.call("decks/add", {"name": name, "path": path, "ydk_text": ydk_text})

    def __getattr__(self, name):
        for path, method in ROUTES.items():
            if name == method:
                return lambda **kwargs: self.call(path, kwargs)
        raise AttributeError(name)


def main():
    from server import make_manager

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    manager = make_manager()
    try:
        with make_http(manager, args.port) as server:
            print(f"MDPro3 host: http://127.0.0.1:{server.server_port}/v1/", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        manager.close()


if __name__ == "__main__":
    main()
