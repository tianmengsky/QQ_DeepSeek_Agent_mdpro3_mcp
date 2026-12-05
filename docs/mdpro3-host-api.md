# MDPro3 Host API

The host is a persistent local process. It binds only to `127.0.0.1` (default port `8765`); it never readies or starts a room automatically. From the project root run `mcp\.venv\Scripts\python.exe mcp\host_http.py --port 8765`. MCP can use the same process by setting `MDPRO3_HOST_PORT=8765` before starting `server.py`. With no such setting, MCP retains its standalone mode and owns its own room processes.

All endpoints accept `POST application/json` at `http://127.0.0.1:8765/v1/<endpoint>`. Responses are JSON. There is no authentication; the service rejects non-loopback Host and Origin headers, and is intended for a trusted local machine only. HTTP errors use 400 invalid request/argument, 404 unknown resource, 409 invalid lifecycle/conflict, 413 body over 1 MiB, 415 content type, 503 host unavailable, and 403 non-loopback/browser-origin requests. Error bodies are `{ "ok": false, "error": "stable_code" }`. Secrets such as room passwords are never returned or logged.

## Endpoints

- `capabilities` `{}`: modes, selection coverage and policies.
- `decks/list` `{}`: available decks and validation.
- `decks/add` `{name, path?, ydk_text?}`: import exactly one source.
- `rooms/join` `{host,port,name,password,deck_id,version?,wait_seconds?,control_mode?,decision_timeout?}`: launches a client. `control_mode` defaults to `host`; choices `host`, `agent`, `dsh`, `room_only`. Password is used for joining but is not stored in telemetry/logs. No automatic ready/start.
- `rooms/status` `{session_id}`: managed room packet status.
- `rooms/ready` `{session_id,ready?}` and `rooms/start` `{session_id}`: explicit requests, not server-side confirmations.
- `rooms/leave` `{session_id}`: terminates only the owned client.
- `decisions/pending` `{session_id}`: pending decision requests and recent acknowledgement.
- `decisions/submit` `{session_id,decision_id,answer}`: submit legal candidate to an active takeover (or strict agent decision). Host submissions are validated locally and again by WindBot; invalid submissions request native fallback.
- `directives/list` `{session_id}`; `directives/add` `{session_id,type,params?,source?,expiry?}`; `directives/remove` `{session_id,directive_id}`.
- `takeover` `{session_id,scope?,kinds?,timeout_seconds?}`: set gate; `scope:null` revokes. Scopes are `next_decision`, `this_turn`, `kinds` (requires kinds), `until_revoked`. Default timeout 15 sec; WindBot caps by remaining decision time. Kinds: `idle`, `battle`, `card`, `chain`, `yesno`, `option`, `position`.
- `events` `{session_id,after_seq?,limit?,duel_id?}`: JSONL-backed incremental events. `seq` is per duel; default limit 100, max 500.
- `position` `{session_id,max_chars?,receipt_limit?}`: compact Chinese player-view text and structured JSON. Default text budget 1500 chars.
- `chat` `{session_id,text}`: send game chat as the local client; acknowledgement means accepted by client, not confirmed delivery.

Directive types: `no_attack`, `no_lethal`, `keep_card` with `{card: <id or localized name>}`, and `style` with `{mode:"soft"|"normal"}`. Expiry: `this_turn`, `this_duel`, `until_revoked`. `no_attack` blocks attack declarations; `no_lethal` estimates only direct attacks and attack-position vs attack-position battle damage from visible current ATK and LP. Effects, replacement effects, piercing and hidden information are not modeled. `keep_card` protects your identified cards for supported cost/material prompts and tribute selection; other prompt types and cards whose identities are unknown are not inferred. `soft` skips an optional battle phase or optional attack when there is a legal phase exit. If a preference cannot be obeyed, the host preserves a legal choice and records a `directive_receipt`.

A takeover uses at most the requested timeout and leaves at least a two-second reserve against a known server clock. With no dependable clock, it does not wait. Pending decisions expose the original native proposal and legal fallback; `takeover_receipt` records whether the answer was adopted, rejected, revoked, timed out, or skipped. When an external answer replaces a proposal, the implementation restores tracked `GameAI` queues/counters; arbitrary private state mutations inside a deck executor cannot be reversed. `submitted` is not an execution confirmation; consume the receipt and protocol events to check what happened.

Example:

```json
POST /v1/rooms/join
{"host":"127.0.0.1","port":7911,"name":"Host","password":"","deck_id":"game/相剑.ydk"}
```

```json
POST /v1/directives/add
{"session_id":"<id>","type":"no_attack","source":"qq:group:123/user:456","expiry":"this_turn"}
```

```json
POST /v1/position
{"session_id":"<id>","max_chars":1500}
```

The room state is authoritative. External chat/session history is not needed to recover the event journal, active directive table, receipts, pending takeover, or position card. JSONL files are under the manager runtime session's `duels/<duel_id>.jsonl`; lobby chat/events use `room-events.jsonl`.
