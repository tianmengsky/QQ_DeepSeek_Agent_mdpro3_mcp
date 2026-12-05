"""Official FastMCP stdio entry point. Importing this module never starts a server."""
from __future__ import annotations

import atexit
import os
from contextlib import asynccontextmanager
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from decks import DeckError, DeckStore
from rooms import RoomManager

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
WORKSPACE = PROJECT.parent


def make_manager() -> RoomManager:
    decks = DeckStore({"game": WORKSPACE / "mdpro3" / "Deck", "project": HERE / "decks",
                       "builtin": PROJECT / "out" / "windbot" / "Decks"},
                      HERE / "decks", PROJECT / "out" / "windbot" / "cards.cdb")
    return RoomManager(decks, PROJECT / "out" / "windbot" / "WindBot.exe", HERE / "runtime" / "sessions")


def create_server(manager: RoomManager | None = None) -> FastMCP:
    if manager is None:
        port = os.environ.get("MDPRO3_HOST_PORT")
        if port:
            from host_http import HostClient
            manager = HostClient(int(port))
        else:
            manager = make_manager()

    @asynccontextmanager
    async def lifespan(_server):
        try:
            yield {}
        finally:
            manager.close()

    app = FastMCP("MDPro3 rooms", lifespan=lifespan)

    @app.tool()
    def duel_capabilities() -> dict:
        """Describe managed gameplay modes, strict decision coverage, explicit ready and join-only support."""
        return manager.capabilities()

    @app.tool()
    def duel_list_decks() -> dict:
        """List stable deck IDs and validation, including invalid decks; banlist legality is not checked."""
        return manager.decks.list()

    @app.tool()
    def duel_add_deck(name: str, path: str | None = None, ydk_text: str | None = None) -> dict:
        """Import a valid UTF-8 YDK with exactly one source (absolute path or text); never overwrite."""
        try:
            return manager.decks.add(name, path, ydk_text)
        except (DeckError, OSError) as exc:
            return {"ok": False, "error": str(exc) if isinstance(exc, DeckError) else "deck_import_failed"}

    @app.tool()
    def duel_join(host: str, port: int, name: str, password: str, deck_id: str,
                  version: str = "0x1362", wait_seconds: float = 10,
                  control_mode: str = "host", decision_timeout: float = 60) -> dict:
        """Join a room without readying; host defaults to local AI, agent/dsh are strict, room_only is join-only."""
        return manager.join(host=host, port=port, name=name, password=password, deck_id=deck_id,
                            version=version, wait_seconds=wait_seconds, control_mode=control_mode,
                            decision_timeout=decision_timeout)

    @app.tool()
    def duel_status(session_id: str) -> dict:
        """Read packet-derived telemetry for an owned session. TCP connection alone is not a room join."""
        return manager.status(session_id=session_id)

    @app.tool()
    def duel_leave(session_id: str) -> dict:
        """Leave by terminating only the client process owned by this server session."""
        return manager.leave(session_id=session_id)

    @app.tool()
    def duel_ready(session_id: str, ready: bool = True) -> dict:
        """Request ready/unready on a gameplay session. Client acknowledgement is not server confirmation."""
        return manager.control(session_id, "ready" if ready else "unready")

    @app.tool()
    def duel_start(session_id: str) -> dict:
        """Request start as room host. Check packet telemetry for actual server state; may be rejected."""
        return manager.control(session_id, "start")

    @app.tool()
    def duel_observe(session_id: str) -> dict:
        """Read pending decision IDs, original player-visible state, legal candidates and deadlines.

        Includes bounded latest submitted/bridge-acknowledged request when no decision is pending.
        A bridge acknowledgement does not prove server execution. No hidden state is fetched.
        """
        return manager.observe(session_id=session_id)

    @app.tool()
    def duel_act(session_id: str, decision_id: int, answer: dict) -> dict:
        """Answer a strict agent decision or an active host takeover; the bridge revalidates before sending."""
        return manager.act(session_id=session_id, decision_id=decision_id, answer=answer)

    @app.tool()
    def duel_list_directives(session_id: str) -> dict:
        """List host directives, including which are active."""
        return manager.host_directives(session_id=session_id)

    @app.tool()
    def duel_add_directive(session_id: str, type: str, params: dict | None = None,
                           source: str = "local", expiry: str = "this_duel") -> dict:
        """Add no_attack, no_lethal, keep_card, or style to a host session."""
        return manager.host_add_directive(session_id=session_id, type=type, params=params, source=source, expiry=expiry)

    @app.tool()
    def duel_remove_directive(session_id: str, directive_id: str) -> dict:
        """Revoke one host directive by ID."""
        return manager.host_remove_directive(session_id=session_id, directive_id=directive_id)

    @app.tool()
    def duel_takeover(session_id: str, scope: str | None = None, kinds: list[str] | None = None,
                      timeout_seconds: float = 15) -> dict:
        """Set the host takeover gate; use null scope to revoke. Poll duel_observe for pending decisions."""
        return manager.host_takeover(session_id=session_id, scope=scope, kinds=kinds, timeout_seconds=timeout_seconds)

    @app.tool()
    def duel_events(session_id: str, after_seq: int = 0, limit: int = 100, duel_id: str | None = None) -> dict:
        """Read incremental player-visible events and receipts, scoped to one duel."""
        return manager.host_events(session_id=session_id, after_seq=after_seq, limit=limit, duel_id=duel_id)

    @app.tool()
    def duel_position(session_id: str, max_chars: int = 1500, receipt_limit: int = 6) -> dict:
        """Get the player-visible position card in both compact Chinese text and structured JSON."""
        return manager.host_position(session_id=session_id, max_chars=max_chars, receipt_limit=receipt_limit)

    @app.tool()
    def duel_chat(session_id: str, text: str) -> dict:
        """Send game chat as the host client; packet send acknowledgement is not delivery confirmation."""
        return manager.host_chat(session_id=session_id, text=text)

    return app


def main():
    create_server().run(transport="stdio")


if __name__ == "__main__":
    main()
