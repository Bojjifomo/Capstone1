"""📡 Aktivitas: what the executor is doing right now, step by step, for the panel in the corner.

Every trade the server runs (a click or an auto rule) is one activity. The executor reports its steps
on stderr (`@@P {...}` lines, see executor/lib.mjs `progress`), node.run hands them here as they come,
and the page polls /api/activity. The last MAX activities stay in memory until the server restarts.
Nothing here decides anything.
"""
from __future__ import annotations

import itertools
import threading
import time
from collections import deque

MAX = 40
_lock = threading.Lock()
_items: deque = deque(maxlen=MAX)
_ids = itertools.count(1)


def start(kind: str, title: str, symbol: str | None = None, auto: bool = False, practice: bool = False) -> dict:
    a = {"id": next(_ids), "kind": kind, "title": title, "symbol": symbol, "auto": bool(auto), "practice": bool(practice),
         "status": "running", "startedAt": time.time(), "endedAt": None, "steps": [], "result": None}
    with _lock:
        _items.append(a)
    return a


def step(a: dict | None, msg: str, **extra) -> None:
    if a is None or not msg:
        return
    with _lock:
        a["steps"].append({"t": time.time(), "msg": str(msg)[:240], **{k: v for k, v in extra.items() if v is not None}})
        del a["steps"][:-60]


def finish(a: dict | None, res: dict | None) -> None:
    if a is None:
        return
    res = res or {}
    with _lock:
        a["endedAt"] = time.time()
        if res.get("noop"):
            a["status"] = "noop"
        elif res.get("ok"):
            a["status"] = "simulated" if res.get("dryRun") else "done"
        else:
            a["status"] = "failed"
        a["result"] = {"error": (res.get("error") or "")[:300] or None, "note": (res.get("note") or "")[:300] or None,
                       "hashes": [s.get("hash") for s in res.get("steps") or [] if isinstance(s, dict) and s.get("hash")]
                       or ([res["hash"]] if res.get("hash") else [])}


def recent(since_id: int = 0) -> dict:
    with _lock:
        items = [dict(a, steps=list(a["steps"])) for a in _items]
    return {"items": items[::-1], "running": sum(1 for a in items if a["status"] == "running"), "t": time.time()}
