"""📊 Jurnal + Review: what each position you closed made, and which entry rules it went against.

journal.jsonl gets one line per real close (button or auto): Close, Close+swap, Re-entry, Flip. A re-entry
or a flip carries the deposit forward to the new position, so one "chain" (same `origin`) can close several
times; each line keeps only the PnL added since the chain's previous line, so sums never count twice.

`entry` is the pool's entry check when the chain was opened from this terminal (level, gates, flags and
the numbers behind them). Review compares the PnL of entries a rule would have flagged with the rest, and
checks that the answer survives leaving the best coin out. Few closes = noise; the page says how many.
Practice runs are never recorded. Pure apart from the file.
"""
from __future__ import annotations

import csv
import io
import json
import threading
import time
from pathlib import Path

FILE = "journal.jsonl"
_lock = threading.Lock()
FIELDS = ("ts", "id", "origin", "pool", "symbol", "quoteSymbol", "dex", "kind", "how", "auto", "openedAt", "heldHours",
          "depositUsd", "depositEst", "valueUsd", "feesUsd", "claimedUsd", "pnlUsd", "pnlPct", "stepPnlUsd", "posCount",
          "newId", "level", "flags", "gates")


def load(data: Path) -> list[dict]:
    try:
        lines = (Path(data) / FILE).read_text().splitlines()
    except OSError:
        return []
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


def record(data: Path, row: dict, how: str, auto: bool = False, new_id: str | None = None, now: float | None = None) -> dict:
    """One closed position (the portfolio row as it was just before the close)."""
    now = now or time.time()
    origin = row.get("origin") or row.get("id")
    with _lock:
        prev = sum(e.get("stepPnlUsd") or 0 for e in load(data) if e.get("origin") == origin)
        pnl = row.get("pnlUsd")
        entry = row.get("entry") or {}
        e = {"ts": now, "id": row.get("id"), "origin": origin, "pool": row.get("pool"), "symbol": row.get("symbol"),
             "quoteSymbol": row.get("quoteSymbol"), "dex": row.get("dex"), "kind": row.get("kind"), "how": how,
             "auto": bool(auto), "openedAt": row.get("openedAt"), "heldHours": row.get("heldHours"),
             "depositUsd": row.get("depositUsd"), "depositEst": bool(row.get("depositEst")), "valueUsd": row.get("valueUsd"),
             "feesUsd": row.get("feesUsd"), "claimedUsd": row.get("claimedUsd"), "pnlUsd": pnl, "pnlPct": row.get("pnlPct"),
             "stepPnlUsd": None if pnl is None else pnl - prev, "posCount": row.get("posCount"), "newId": new_id,
             "carried": how in ("reentry", "flip"), "entry": entry or None}
        Path(data).mkdir(parents=True, exist_ok=True)
        with open(Path(data) / FILE, "a") as f:
            f.write(json.dumps(e, default=str) + "\n")
    return e


def chains(entries: list[dict]) -> list[dict]:
    """One result per chain (origin): PnL = sum of its steps, closed = its last line ended it for good."""
    out: dict[str, dict] = {}
    for e in sorted(entries, key=lambda x: x.get("ts") or 0):
        o = e.get("origin") or e.get("id")
        c = out.setdefault(o, {"origin": o, "symbol": e.get("symbol"), "pool": e.get("pool"), "pnlUsd": 0.0, "feesUsd": 0.0,
                               "depositUsd": e.get("depositUsd"), "steps": 0, "entry": e.get("entry"), "openedAt": e.get("openedAt"),
                               "known": True})
        c["steps"] += 1
        if e.get("stepPnlUsd") is None:
            c["known"] = False
        else:
            c["pnlUsd"] += e["stepPnlUsd"]
        c["feesUsd"] = max(c["feesUsd"], (e.get("feesUsd") or 0) + (e.get("claimedUsd") or 0))
        c["lastHow"], c["closedAt"], c["open"] = e.get("how"), e.get("ts"), bool(e.get("carried"))
        c["entry"] = c["entry"] or e.get("entry")
    return list(out.values())


def _flag_keys(entry: dict | None) -> set[str]:
    """Short names of what the entry check said, so rules can be compared across entries."""
    keys = set()
    for f in (entry or {}).get("flags") or []:
        keys.add(f.split(":")[0].split(" ")[0].lower().replace("kloningan", "clone"))
    for g in (entry or {}).get("gatesFailed") or []:
        keys.add("gate:" + g.split(":")[0])
    if entry and entry.get("level"):
        keys.add("level:" + entry["level"])
    return keys


def review(entries: list[dict], days: float | None = None, now: float | None = None) -> dict:
    now = now or time.time()
    if days:
        entries = [e for e in entries if (e.get("ts") or 0) >= now - days * 86400]
    cs = [c for c in chains(entries) if c["known"]]
    coins: dict[str, dict] = {}
    for c in cs:
        k = c["symbol"] or c["pool"]
        x = coins.setdefault(k, {"symbol": k, "n": 0, "pnlUsd": 0.0, "feesUsd": 0.0, "wins": 0})
        x["n"] += 1
        x["pnlUsd"] += c["pnlUsd"]
        x["feesUsd"] += c["feesUsd"]
        x["wins"] += c["pnlUsd"] > 0
    for x in coins.values():
        x["priceUsd"] = x["pnlUsd"] - x["feesUsd"]      # what the price did to it, once fees are taken out
    rules = []
    with_entry = [c for c in cs if c.get("entry")]
    keys = sorted({k for c in with_entry for k in _flag_keys(c["entry"])})
    best = max(coins.values(), key=lambda x: x["pnlUsd"])["symbol"] if coins else None
    for k in keys:
        hit = [c for c in with_entry if k in _flag_keys(c["entry"])]
        miss = [c for c in with_entry if k not in _flag_keys(c["entry"])]
        avg = lambda xs: sum(c["pnlUsd"] for c in xs) / len(xs) if xs else None
        loo = [c for c in with_entry if (c["symbol"] or c["pool"]) != best]
        hit2 = [c for c in loo if k in _flag_keys(c["entry"])]
        miss2 = [c for c in loo if k not in _flag_keys(c["entry"])]
        a, b, a2, b2 = avg(hit), avg(miss), avg(hit2), avg(miss2)
        worse = a is not None and b is not None and a < b
        holds = None if a2 is None or b2 is None else (a2 < b2) == worse
        rules.append({"rule": k, "n": len(hit), "avgPnlUsd": a, "restN": len(miss), "restAvgPnlUsd": b,
                      "worse": worse, "holdsWithoutBest": holds})
    total = sum(c["pnlUsd"] for c in cs)
    return {"chains": len(cs), "unknown": sum(1 for c in chains(entries) if not c["known"]), "withEntry": len(with_entry),
            "pnlUsd": total, "wins": sum(1 for c in cs if c["pnlUsd"] > 0), "bestCoin": best,
            "coins": sorted(coins.values(), key=lambda x: -x["pnlUsd"]), "rules": rules,
            "note": "Sedikit posisi = noise. Aturan dihitung dari entry check pas posisi dibuka dari terminal ini."}


def to_csv(entries: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(FIELDS)
    for e in entries:
        ent = e.get("entry") or {}
        row = dict(e, level=ent.get("level"), flags=" | ".join(ent.get("flags") or []), gates=" | ".join(ent.get("gatesFailed") or []))
        row["ts"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(e.get("ts") or 0))
        if e.get("openedAt"):
            row["openedAt"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(e["openedAt"]))
        w.writerow([row.get(k) for k in FIELDS])
    return buf.getvalue()
