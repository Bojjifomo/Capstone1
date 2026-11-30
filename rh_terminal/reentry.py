"""Auto re-entry per ladder (ported from dlmm-flip-terminal's reentry.py).

When the price has run up out of a USDG ladder (every slice is USDG again, state "above") and sits at least
`abovePct` % over the ladder's top, close it and open the same ladder again at the current price: as many
slices, from the price down to the same depth.

Armed per pool in Portfolio (off / on), checked by the web server on the auto-exit clock. It waits for the
move to hold (`confirmChecks` checks in a row) and, by default, for the pool to pass the entry check. It stays
armed after a re-entry, so it can follow the price up again, at most `maxPer24h` times per pool and never
sooner than `cooldownMin` after the last one. A failure turns it off (you look first).

Pure: a portfolio row + this pool's saved state in, a decision out.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

DEFAULTS = {"abovePct": 5.0, "confirmChecks": 2, "respectEntryCheck": True, "cooldownMin": 30, "maxPer24h": 6}


@dataclass
class Decision:
    kind: str              # "wait" | "fire"
    msg: str
    checks: int = 0


def depth_pct(tick_lower: int, tick_upper: int) -> float:
    """How far below its top a ladder reaches, in % of the token price (same in either pool orientation)."""
    span = max(0, tick_upper - tick_lower)
    return round(min(95.0, max(5.0, (1 - 1.0001 ** -span) * 100)), 1)


def plan(row: dict) -> dict:
    """The ladder to open again: same slice count, from the price down to the same depth."""
    return {"slices": int(row.get("posCount") or len(row.get("positions") or []) or 1),
            "bottom": depth_pct(row["tickLower"], row["tickUpper"])}


def over_top_pct(row: dict) -> float | None:
    """Price vs the top of the ladder, in %. Market cap moves with the price, so mcap / mcap at the top."""
    if row.get("mcapUsd") and row.get("capHi"):
        return (row["mcapUsd"] / row["capHi"] - 1) * 100
    return None


def evaluate(now: float, row: dict | None, st: dict, cfg: dict, fired_24h: int,
             entry_failed: list[str] | None) -> Decision:
    c = {**DEFAULTS, **(cfg or {})}
    if not row:
        return Decision("wait", "nggak ada posisi")
    if row.get("side") == "ask":
        return Decision("wait", "ladder ini ask (token di atas harga, hasil flip): re-entry cuma buat ladder USDG")
    if row.get("state") != "above":
        where = {"in": "harga masih di dalam ladder", "below": "harga di bawah ladder (pegang token)",
                 "gap": "harga di celah antar slice"}.get(row.get("state"), "nunggu")
        return Decision("wait", f"{where} · nembak kalau harga +{c['abovePct']:g}% di atas ladder")
    over = over_top_pct(row)
    if over is None or not math.isfinite(over):
        return Decision("wait", "harga vs atas ladder belum kebaca")
    if over < c["abovePct"]:
        return Decision("wait", f"harga {over:+.1f}% vs atas ladder · nembak di +{c['abovePct']:g}%")
    checks = int(st.get("checks") or 0) + 1
    if checks < c["confirmChecks"]:
        return Decision("wait", f"harga +{over:.1f}% di atas ladder, konfirmasi {checks}/{c['confirmChecks']}", checks)
    last = float(st.get("lastAt") or 0)
    if last and now - last < c["cooldownMin"] * 60:
        return Decision("wait", f"cooldown: re-entry terakhir {int((now - last) / 60)} menit lalu (min {c['cooldownMin']:g})", checks)
    if fired_24h >= c["maxPer24h"]:
        return Decision("wait", f"udah {fired_24h}x re-entry 24 jam terakhir (maks {c['maxPer24h']})", checks)
    if c["respectEntryCheck"] and entry_failed:
        return Decision("wait", "nunggu entry check lolos: " + "; ".join(entry_failed), checks)
    return Decision("fire", f"harga +{over:.1f}% di atas ladder → re-entry", checks)
