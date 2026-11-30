"""Bid-ask flip per ladder (ported from dlmm-flip-terminal's flip.py, for Uniswap V4 ladders on RH).

  bid = USDG-only ladder below the price (what Zap opens). The price falls through all of it -> it is all token.
        Flip: close it, put that token in a token-only ladder ABOVE the price, same depth and slice count
        (it sells back as the price comes up, earning fees on the way, instead of a market sale).
  ask = token-only ladder above the price. The price runs up through it -> it is all USDG again.
        Flip: close it, put the USDG in a USDG-only ladder BELOW the price, same depth (buy lower again).

A flip only fires after the price has stayed past the ladder for `confirmMinutes` AND `confirmChecks` checks
in a row (a wick does not count), at most `maxFlipsPer24h` times per pool. Modes per pool: off / alert
(Telegram, you press Flip) / auto. The whole ladder flips together (a row is one pool's ladder).

A stale ask (the price sits under an ask ladder, so it earns nothing) for `staleAskHours` gets one alert.

Pure: a portfolio row + this pool's saved state in, a decision out.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

DEFAULTS = {"confirmMinutes": 4, "confirmChecks": 2, "maxFlipsPer24h": 8, "staleAskHours": 12}
MODES = ("off", "alert", "auto")


@dataclass
class Decision:
    kind: str                  # "wait" | "confirming" | "flip" | "limit"
    to: str | None = None
    msg: str = ""


def is_crossed(side: str, state: str | None) -> bool:
    """bid: the price fell under the whole ladder (all token). ask: the price ran over it (all USDG)."""
    return (side == "bid" and state == "below") or (side == "ask" and state == "above")


def evaluate(now: float, row: dict, st: dict, cfg: dict, flips_24h: int) -> Decision:
    """st (this pool's saved state) is updated in place: crossedSince, checks, notified."""
    c = {**DEFAULTS, **(cfg or {})}
    side = row.get("side") or "bid"
    if not is_crossed(side, row.get("state")):
        st.update(crossedSince=None, checks=0, notified=False)
        where = "nunggu harga turun nembus seluruh ladder" if side == "bid" else "nunggu harga naik nembus ask"
        return Decision("wait", msg=f"{side} · {where}")
    to = "ask" if side == "bid" else "bid"
    if st.get("crossedSince") is None:
        st["crossedSince"] = now
    st["checks"] = int(st.get("checks") or 0) + 1
    held = (now - st["crossedSince"]) / 60
    need_min, need_checks = float(c["confirmMinutes"]), int(c["confirmChecks"])
    if held < need_min or st["checks"] < need_checks:
        return Decision("confirming", to, f"{side} ketembus: konfirmasi {st['checks']}/{need_checks} cek, "
                                          f"{held:.1f}/{need_min:g} menit → {to}")
    if flips_24h >= int(c["maxFlipsPer24h"]):
        return Decision("limit", to, f"udah {flips_24h} flip di pool ini 24 jam terakhir (maks {c['maxFlipsPer24h']})")
    return Decision("flip", to, f"{side} ketembus {held:.0f} menit → flip ke {to}")


def check_stale_ask(now: float, row: dict, st: dict, cfg: dict) -> dict | None:
    """An ask the price sits under (it earns nothing) for >= staleAskHours: one alert, then quiet until it clears."""
    c = {**DEFAULTS, **(cfg or {})}
    hours_limit = c.get("staleAskHours")
    if not hours_limit or (row.get("side") or "bid") != "ask" or row.get("state") != "below":
        st.pop("staleSince", None)
        st.pop("staleNotified", None)
        return None
    st.setdefault("staleSince", now)
    hours = (now - st["staleSince"]) / 3600
    if hours < float(hours_limit):
        return None
    first = not st.get("staleNotified")
    st["staleNotified"] = True
    return {"hours": round(hours, 1), "notify": first,
            "msg": f"🧊 ASK nganggur {hours:.1f} jam (harga di bawah ask, nggak dapet fee): pertimbangkan Close+swap"}


def load(path) -> dict:
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        d = {}
    d.setdefault("pools", {})        # pool -> {"mode", "symbol", "armedAt", state...}
    d.setdefault("positions", {})    # tokenId -> {"pool", "side": "ask", "depositUsd"}: what a flip opened
    d.setdefault("history", [])
    return d


def flips_24h(d: dict, pool: str, now: float) -> int:
    return sum(1 for h in d.get("history") or [] if h.get("pool") == pool and h.get("ok") and now - (h.get("at") or 0) < 86400)
