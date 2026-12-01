"""LP tape (from LP Web): who added or pulled liquidity in a pool lately, how much, and where.

Read only, per pool and only when asked (the pool detail): one eth_getLogs pass over the last few hours,
filtered to that pool, plus one eth_getTransactionByHash per transaction to learn the wallet behind it
(the event itself only names the PositionManager / NPM). Wallets are cached on disk, so a refresh costs
only the new transactions. A fee collect (zero liquidity) is not a move and is left out.

  v4  PoolManager ModifyLiquidity(id, sender, tickLower, tickUpper, liquidityDelta, salt)
  v3  pool Mint(sender, owner, tickLower, tickUpper, amount, amount0, amount1)
      pool Burn(owner, tickLower, tickUpper, amount, amount0, amount1)

Size: v3 events carry the token amounts of the move itself. v4 only carries liquidity, so its size is
that liquidity valued at the price now (marked "≈ sekarang"), which drifts from what moved for an old event.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from . import chain
from .keccak import topic

T_MODIFY = topic("ModifyLiquidity(bytes32,address,int24,int24,int256,bytes32)")
T_MINT = topic("Mint(address,address,int24,int24,uint128,uint256,uint256)")
T_BURN = topic("Burn(address,int24,int24,uint128,uint256,uint256)")
MAX_TX_LOOKUPS = 40
_lock = threading.Lock()


def _sqrt_at(t: int) -> float:
    return 1.0001 ** (t / 2)


def amounts(liq: float, lo: int, hi: int, tick: int, sqrt_x96: int | None = None) -> tuple[float, float]:
    """Raw (token0, token1) a liquidity holds between two ticks at the current price."""
    sa, sb = _sqrt_at(lo), _sqrt_at(hi)
    sp = sqrt_x96 / 2 ** 96 if sqrt_x96 else _sqrt_at(tick)
    if tick < lo:
        return liq * (1 / sa - 1 / sb), 0.0
    if tick >= hi:
        return 0.0, liq * (sb - sa)
    return liq * (1 / sp - 1 / sb), liq * (sp - sa)


def decode(log: dict, dex: str) -> dict | None:
    """One log -> {kind add|remove, tickLower, tickUpper, liquidity, amount0?, amount1?, tx, block}. None = not a move."""
    t = log.get("topics") or []
    w = chain.words(log.get("data") or "0x")
    base = {"tx": log.get("transactionHash"), "block": int(log.get("blockNumber") or "0x0", 16), "logIndex": log.get("logIndex")}
    if dex == "v4":
        if len(t) < 2 or t[0] != T_MODIFY or len(w) < 3:
            return None
        lo, hi = chain.to_int(w[0], 24, True), chain.to_int(w[1], 24, True)
        d = chain.to_int(w[2], 256, True)
        if d == 0:
            return None
        return {**base, "kind": "add" if d > 0 else "remove", "tickLower": lo, "tickUpper": hi, "liquidity": abs(d)}
    if not t or len(t) < 4:
        return None
    lo, hi = chain.to_int(t[2][2:], 24, True), chain.to_int(t[3][2:], 24, True)
    if t[0] == T_MINT and len(w) >= 4:
        liq, a0, a1 = chain.to_int(w[1]), chain.to_int(w[2]), chain.to_int(w[3])
        kind = "add"
    elif t[0] == T_BURN and len(w) >= 3:
        liq, a0, a1 = chain.to_int(w[0]), chain.to_int(w[1]), chain.to_int(w[2])
        kind = "remove"
    else:
        return None
    if liq == 0:
        return None
    return {**base, "kind": kind, "tickLower": lo, "tickUpper": hi, "liquidity": liq, "amount0": a0, "amount1": a1}


class Tape:
    """Wallet-per-transaction cache on disk + a short per-pool result cache in memory."""

    def __init__(self, data: Path, ttl: float = 60):
        self.path = Path(data) / "txfrom.json"
        self.ttl = ttl
        self.cache: dict = {}
        try:
            self.txfrom = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.txfrom = {}

    def _save(self) -> None:
        if len(self.txfrom) > 20000:                       # keep the newest half
            self.txfrom = dict(list(self.txfrom.items())[-10000:])
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.txfrom))
        except OSError:
            pass

    def wallets(self, hashes: list[str]) -> None:
        need = [h for h in dict.fromkeys(hashes) if h and h not in self.txfrom][:MAX_TX_LOOKUPS]
        for h in need:
            try:
                tx = chain.rpc("eth_getTransactionByHash", [h], timeout=15) or {}
            except Exception:
                continue
            if tx.get("from"):
                self.txfrom[h] = tx["from"].lower()
        if need:
            self._save()

    def read(self, pool: str, dex: str, head: int, hours: float, spb: float) -> list[dict]:
        span = int(hours * 3600 / max(spb, 0.02))
        start = max(1, head - span)
        if dex == "v4":
            logs = chain.get_logs(chain.V4_POOL_MANAGER, [T_MODIFY, pool], start, head, chunk=100_000, pause=0.02)
        else:
            logs = chain.get_logs(pool, [[T_MINT, T_BURN]], start, head, chunk=100_000, pause=0.02)
        return [e for e in (decode(lg, dex) for lg in logs) if e]

    def pool(self, row: dict, ix, hours: float = 6, limit: int = 40, me: str | None = None) -> dict:
        """The tape of one pool row from the pool table (needs pool, dex, tick, key, quoteUsd, tokenUsd, decimals)."""
        pid, dex = row["pool"], row.get("dex") or "v4"
        key = (pid, hours)
        with _lock:
            hit = self.cache.get(key)
        if hit and time.time() - hit["t"] < self.ttl:
            out = hit["data"]
        else:
            head = chain.block_number()
            events = self.read(pid, dex, head, hours, getattr(ix, "spb", 0.1) or 0.1)
            events.sort(key=lambda e: (e["block"], int(e.get("logIndex") or "0x0", 16)), reverse=True)
            events = events[:limit]
            self.wallets([e["tx"] for e in events])
            out = {"t": time.time(), "hours": hours, "events": events, "head": head}
            with _lock:
                self.cache[key] = {"t": out["t"], "data": out}
        return self.price(out, row, ix, me)

    def price(self, out: dict, row: dict, ix, me: str | None) -> dict:
        """Sizes in USD, ranges against the price now, wallet and time. Pure on the cached events."""
        tick = row.get("tick")
        k = row.get("key") or {}
        q_is_0 = k.get("currency0") == row.get("quote")
        dq = chain.DECIMALS.get(row.get("quote"), 18)
        dt = row.get("decimals") or 18
        qusd, tusd = row.get("quoteUsd"), row.get("priceUsd")
        rows = []
        for e in out["events"]:
            if e.get("amount0") is not None:
                a0, a1, approx = e["amount0"], e["amount1"], False
            elif tick is not None:
                a0, a1 = amounts(e["liquidity"], e["tickLower"], e["tickUpper"], tick)
                approx = True
            else:
                a0 = a1 = None
                approx = True
            usd = None
            if a0 is not None and qusd and tusd:
                aq, at = (a0, a1) if q_is_0 else (a1, a0)
                usd = aq / 10 ** dq * qusd + at / 10 ** dt * tusd
            # where the range sits against the token price now (+ above, - below)
            lo_pct = hi_pct = None
            if tick is not None:
                def pct(t):
                    r = 1.0001 ** (t - tick)
                    return ((1 / r) - 1) * 100 if q_is_0 else (r - 1) * 100
                lo_pct, hi_pct = sorted((pct(e["tickLower"]), pct(e["tickUpper"])))
            who = self.txfrom.get(e["tx"])
            rows.append({"kind": e["kind"], "wallet": who, "me": bool(me and who == me.lower()), "usd": usd, "approx": approx,
                         "loPct": lo_pct, "hiPct": hi_pct, "full": e["tickUpper"] - e["tickLower"] > 1_500_000,
                         "tx": e["tx"], "block": e["block"], "at": ix.ts_of(e["block"]) if ix is not None else None})
        adds = [r for r in rows if r["kind"] == "add" and r["usd"]]
        rems = [r for r in rows if r["kind"] == "remove" and r["usd"]]
        return {"pool": row["pool"], "hours": out["hours"], "t": out["t"], "rows": rows,
                "addUsd": sum(r["usd"] for r in adds), "removeUsd": sum(r["usd"] for r in rems),
                "wallets": len({r["wallet"] for r in rows if r["wallet"]}),
                "note": "v4: ukuran = likuiditas itu dihitung di harga sekarang (≈). v3: jumlah token pas transaksi."}
