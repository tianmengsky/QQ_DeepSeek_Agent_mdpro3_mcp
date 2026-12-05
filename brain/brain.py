#!/usr/bin/env python3
"""Brain side of the WindBot remote bridge.

WindBot (Brain=1 BrainDir=<this dir>) writes a request to req\\NNNNNN.json and
blocks until res\\NNNNNN.json appears.  This script is the other end.

  python brain.py next [--wait 30] [--dir DIR]   print the oldest unanswered request
  python brain.py answer SEQ JSON [--dir DIR]   answer request SEQ
  python brain.py status [--dir DIR]            counts of req/res/done/timeout
  python brain.py auto [--dir DIR]              demo loop with simple heuristics

Answers by kind:
  idle     {"kind":"idle","op":"summon|spsummon|set_monster|set_spell|activate|repos|battle|end","index":N}
  battle   {"kind":"battle","op":"attack|activate|end","index":N,"target":M}   target -1 = direct
  card     {"kind":"card","indices":[0,1]}
  chain    {"kind":"chain","index":N}      -1 = do not chain
  yesno    {"kind":"yesno","yes":true}
  option   {"kind":"option","index":N}
  position {"kind":"position","index":N}
"""
import json
import os
import sys
import time

DEFAULT_DIR = os.path.dirname(os.path.abspath(__file__))


def dirs(root):
    return {k: os.path.join(root, k) for k in ("req", "res", "done", "timeout")}


def ensure(root):
    d = dirs(root)
    for p in d.values():
        os.makedirs(p, exist_ok=True)
    return d


def pending(root):
    d = ensure(root)
    reqs = sorted(f for f in os.listdir(d["req"]) if f.endswith(".json"))
    out = []
    for name in reqs:
        if not os.path.exists(os.path.join(d["res"], name)):
            out.append(name)
    return out


def read(root, name):
    with open(os.path.join(dirs(root)["req"], name), "r", encoding="utf-8") as f:
        return json.load(f)


def answer(root, seq, payload):
    d = ensure(root)
    name = "%06d.json" % int(seq)
    tmp = os.path.join(d["res"], name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, os.path.join(d["res"], name))
    return name


def cmd_next(argv):
    root = DEFAULT_DIR
    wait = 30.0
    i = 0
    while i < len(argv):
        if argv[i] == "--dir":
            root = argv[i + 1]
            i += 2
        elif argv[i] == "--wait":
            wait = float(argv[i + 1])
            i += 2
        else:
            i += 1
    deadline = time.time() + wait
    while True:
        p = pending(root)
        if p:
            name = p[0]
            print("SEQ", int(name[:-5]))
            print(json.dumps(read(root, name), ensure_ascii=False, indent=1))
            return 0
        if time.time() > deadline:
            print("NO_PENDING_REQUEST")
            return 1
        time.sleep(0.15)


def cmd_answer(argv):
    root = DEFAULT_DIR
    args = []
    i = 0
    while i < len(argv):
        if argv[i] == "--dir":
            root = argv[i + 1]
            i += 2
        else:
            args.append(argv[i])
            i += 1
    if len(args) < 2:
        print("usage: answer SEQ JSON | answer SEQ op=summon index=0 [kind=idle]")
        return 2
    seq = args[0]
    tail = " ".join(args[1:]).strip()
    name = "%06d.json" % int(seq)
    req_path = os.path.join(dirs(root)["req"], name)
    kind = None
    if os.path.exists(req_path):
        kind = read(root, name).get("kind")
    if tail.startswith("{"):
        payload = json.loads(tail)
    else:
        payload = {}
        for tok in tail.split():
            if "=" not in tok:
                continue
            k, v = tok.split("=", 1)
            if v.lower() in ("true", "false"):
                payload[k] = v.lower() == "true"
            elif k == "indices":
                payload[k] = [int(x) for x in v.split(",") if x != ""]
            else:
                try:
                    payload[k] = int(v)
                except ValueError:
                    payload[k] = v
        if "kind" not in payload and kind:
            payload["kind"] = kind
    print("wrote", answer(root, seq, payload), json.dumps(payload, ensure_ascii=False))
    return 0


def cmd_status(argv):
    root = argv[argv.index("--dir") + 1] if "--dir" in argv else DEFAULT_DIR
    d = ensure(root)
    for k, p in d.items():
        n = len([f for f in os.listdir(p) if f.endswith(".json")])
        print("%-8s %4d" % (k, n))
    print("pending  %4d" % len(pending(root)))
    return 0


def decide(req):
    """Deliberately dumb but legal heuristics, just to prove the plumbing."""
    kind = req.get("kind")
    if kind == "idle":
        opts = req.get("options") or []
        for want in ("summon", "spsummon", "set_spell", "set_monster", "activate"):
            for o in opts:
                if o.get("op") == want:
                    return {"kind": "idle", "op": want, "index": o.get("index", 0)}
        for o in opts:
            if o.get("op") == "battle":
                return {"kind": "idle", "op": "battle", "index": 0}
        return {"kind": "idle", "op": "end", "index": 0}
    if kind == "battle":
        opts = req.get("options") or []
        for o in opts:
            if o.get("op") == "attack":
                return {"kind": "battle", "op": "attack", "index": o.get("index", 0), "target": -1}
        return {"kind": "battle", "op": "end", "index": 0}
    if kind == "card":
        n = max(1, int(req.get("min") or 1))
        return {"kind": "card", "indices": list(range(n))}
    if kind == "chain":
        return {"kind": "chain", "index": -1}
    if kind == "yesno":
        return {"kind": "yesno", "yes": True}
    if kind == "option":
        return {"kind": "option", "index": 0}
    if kind == "position":
        return {"kind": "position", "index": 0}
    return None


def cmd_show(argv):
    root = DEFAULT_DIR
    wait = 30.0
    i = 0
    while i < len(argv):
        if argv[i] == "--dir":
            root = argv[i + 1]
            i += 2
        elif argv[i] == "--wait":
            wait = float(argv[i + 1])
            i += 2
        else:
            i += 1
    deadline = time.time() + wait
    while True:
        p = pending(root)
        if p:
            break
        if time.time() > deadline:
            print("NO_PENDING_REQUEST")
            return 1
        time.sleep(0.15)
    name = p[0]
    req = read(root, name)
    st = req.get("state") or {}
    me = st.get("me") or {}
    en = st.get("enemy") or {}
    print("SEQ %d  kind=%s  turn=%s  phase=%s" % (int(name[:-5]), req.get("kind"), st.get("turn"), st.get("phase")))
    if req.get("prompt"):
        print("PROMPT", req["prompt"])
    for k in ("min", "max", "hint", "cancelable"):
        if k in req.get("question", {}):
            print(" ", k, req["question"][k])
    for o in (req.get("question") or {}).get("options") or []:
        print("  opt %-12s %-2s %s" % (o.get("op"), o.get("index"), o.get("name")))
    for c in (req.get("question") or {}).get("cards") or []:
        print("  card %-2s %s (%s) atk=%s def=%s lv=%s %s" % (
            c.get("index"), c.get("name"), c.get("id"), c.get("atk"), c.get("def"), c.get("lv"), c.get("loc")))
    if req.get("kind") in ("chain", "yesno", "option", "position"):
        print("  raw:", json.dumps(req.get("question"), ensure_ascii=False))
    def side(tag, s):
        hand = ", ".join("%s(%s)" % (c.get("name"), c.get("id")) for c in s.get("hand") or [])
        mon = ", ".join("%s %s atk%s pos%s" % (c.get("name"), c.get("id"), c.get("atk"), c.get("pos")) for c in s.get("monsters") or [])
        sp = ", ".join("%s%s" % (c.get("name"), c.get("id")) for c in s.get("spells") or [])
        print("%s lp=%s hand[%s] monsters[%s] spells[%s] gy%d ban%d deck%s extra%s" % (
            tag, s.get("lp"), hand, mon, sp, len(s.get("gy") or []), len(s.get("banished") or []),
            s.get("deckCount"), s.get("extraCount")))
    side("ME ", me)
    side("OPP", en)
    return 0


def cmd_auto(argv):
    root = argv[argv.index("--dir") + 1] if "--dir" in argv else DEFAULT_DIR
    d = ensure(root)
    seen = set()
    print("auto brain watching", root, flush=True)
    while True:
        p = pending(root)
        for name in p:
            if name in seen:
                continue
            seen.add(name)
            req = read(root, name)
            ans = decide(req)
            if ans is None:
                ans = {"kind": req.get("kind"), "index": -1}
            answer(root, name[:-5], ans)
            print("%s %s -> %s" % (name, req.get("kind"), json.dumps(ans, ensure_ascii=False)), flush=True)
        time.sleep(0.12)


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    cmd, rest = sys.argv[1], sys.argv[2:]
    table = {"next": cmd_next, "answer": cmd_answer, "status": cmd_status, "auto": cmd_auto, "show": cmd_show}
    if cmd not in table:
        print(__doc__)
        return 2
    return table[cmd](rest)


if __name__ == "__main__":
    sys.exit(main())
