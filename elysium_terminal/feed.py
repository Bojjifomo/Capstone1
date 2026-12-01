"""📡 Aktivitas: what the executor is doing right now, step by step, for the panel in the corner.

Every trade the server runs (a click or an auto rule) is one activity. The executor reports its steps
on stderr (`@@P {...}` lines, see executor/lib.mjs `progress`), node.run hands them here as they come,
and the page polls /api/activity. Finished activities are appended to data/activity_log.jsonl, so the
panel still shows the last MAX after a restart; "hapus" on the page drops the finished ones.
Nothing here decides anything.
"""
from __future__ import annotations

import itertools
import json
import threading
import time
from collections import deque
from pathlib import Path

MAX = 40
_lock = threading.Lock()
_items: deque = deque(maxlen=MAX)
_ids = itertools.count(1)
_log: Path | None = None
LOG = "activity_log.jsonl"
KEEP_LINES = 400


def configure(data: Path) -> None:
    """Load the last MAX finished activities from disk and append new ones there."""
    global _log, _ids
    _log = Path(data) / LOG
    try:
        lines = _log.read_text().splitlines()[-MAX:]
    except OSError:
        lines = []
    old = []
    for ln in lines:
        try:
            a = json.loads(ln)
        except ValueError:
            continue
        if isinstance(a, dict) and a.get("id"):
            old.append(a)
    with _lock:
        _items.clear()
        _items.extend(old)
        _ids = itertools.count(max([a["id"] for a in old] + [0]) + 1)


def _persist(a: dict) -> None:
    if _log is None:
        return
    try:
        _log.parent.mkdir(parents=True, exist_ok=True)
        with open(_log, "a") as f:
            f.write(json.dumps(a) + "\n")
        lines = _log.read_text().splitlines()
        if len(lines) > KEEP_LINES:
            _log.write_text("\n".join(lines[-MAX:]) + "\n")
    except OSError:
        pass


def clear() -> int:
    """Drop the finished activities (memory and disk); running ones stay."""
    with _lock:
        keep = [a for a in _items if a["status"] == "running"]
        n = len(_items) - len(keep)
        _items.clear()
        _items.extend(keep)
    if _log is not None:
        try:
            _log.write_text("")
        except OSError:
            pass
    return n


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
        snap = dict(a, steps=list(a["steps"]))
    _persist(snap)


def recent(since_id: int = 0) -> dict:
    with _lock:
        items = [dict(a, steps=list(a["steps"])) for a in _items]
    return {"items": items[::-1], "running": sum(1 for a in items if a["status"] == "running"), "t": time.time()}
