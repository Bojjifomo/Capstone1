"""KyberSwap aggregator quotes for the 🔁 Swap window (read only; the sale itself runs in executor/swap.mjs).

Keyless. Kyber names Elysium by the slug "elysium" (the numeric chain id returns 404) and wants an
x-client-id header, which identifies the integrator and is not a secret.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request

from . import chain

API = "https://aggregator-api.kyberswap.com/elysium/api/v1"
CLIENT = "elysium-terminal"
NATIVE = "0xEeeeeEeeeEeEeeEeEeEeeEEEeeeeEeeeeeeeEEeE"


def quote(token_in: str, token_out: str, amount: int) -> dict:
    addr = lambda a: NATIVE if a.lower() == chain.ZERO else a
    qs = urllib.parse.urlencode({"tokenIn": addr(token_in), "tokenOut": addr(token_out), "amountIn": str(amount), "gasInclude": "true"})
    req = urllib.request.Request(f"{API}/routes?{qs}", headers={"Accept": "application/json", "x-client-id": CLIENT, "User-Agent": chain.UA})
    with chain.urlopen(req, timeout=20) as r:
        j = json.load(r)
    if j.get("code") != 0 or not (j.get("data") or {}).get("routeSummary"):
        raise RuntimeError(f"KyberSwap: {j.get('message') or 'no route'}")
    rs = j["data"]["routeSummary"]
    dexes = []
    for leg in rs.get("route") or []:
        for hop in (leg if isinstance(leg, list) else [leg]):
            if hop and hop.get("exchange") and hop["exchange"] not in dexes:
                dexes.append(hop["exchange"])
    return {"amountOut": int(rs["amountOut"]), "amountInUsd": float(rs.get("amountInUsd") or 0) or None, "dexes": dexes,
            "gasUsd": float(rs.get("gasUsd") or 0) or None}
