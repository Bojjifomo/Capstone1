"""Elysium Terminal, web version: Uniswap v4 and v3 pools on Elysium with the entry check, PING,
watchlist, ladder zap, and your wallet's positions (one row per open) with close,
claim, re-entry, cleanup and per-position auto rules (TP, SL, re-entry or close out of range).

  python3 -m elysium_terminal web                  # http://localhost:8893 (ELYSIUM_WEB_PORT in .env)
  python3 -m elysium_terminal web --host 0.0.0.0   # reachable over Tailscale (phone, MacBook)

Trading: the key in elysium_terminal/.env (ELYSIUM_PRIVATE_KEY) stays in the Node executor;
the browser only sees the address. Python never reads it. Who may trade:
  * only this Mac and Tailscale devices reach the page at all (plain Wi-Fi: ELYSIUM_WEB_ALLOW_LAN=true)
  * without ELYSIUM_WEB_PIN: all of those trade, no PIN
  * with ELYSIUM_WEB_PIN: this Mac without it, every other device with the PIN
Trade requests also need the X-ELY-Trade header, which another website open in your browser
cannot add without a CORS preflight this server never answers.
ELYSIUM_PRACTICE_MODE defaults to true: every button only simulates (eth_call), nothing is sent.
"""
from __future__ import annotations

import gzip
import hmac
import ipaddress
import json
import os
import sys
import threading
import time
import traceback
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import auto, chain, depth, feed, filters, groups, journal, kyber, lptape, narrative, node, pools, portfolio, settings, tight
from .cli import DATA, append, env_report, load_config, load_env, make_index, notify, practice_mode

STATIC = Path(__file__).resolve().parent / "web"


def code_version() -> dict:
    """The commit this server runs, so the page can say when it is not the latest one pulled."""
    import subprocess
    root = Path(__file__).resolve().parent
    try:
        out = subprocess.run(["git", "-C", str(root), "log", "-1", "--format=%h %cs"], capture_output=True,
                             text=True, timeout=5).stdout.split()
        br = subprocess.run(["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True,
                            text=True, timeout=5).stdout.strip()
        return {"commit": out[0], "date": out[1], "branch": br} if len(out) == 2 else {}
    except Exception:
        return {}


VERSION = code_version()
POOL_TTL = 30
PF_TTL = 25
LAST_CLIENT = 0.0

_lock = threading.Lock()
_cache: dict = {}
STATE: dict = {"ix": None, "book": None}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ------------------------------------------------------------- json files ----
def _jload(name: str, default):
    try:
        return json.loads((DATA / name).read_text())
    except (OSError, ValueError):
        return default


def _jsave(name: str, obj) -> None:
    DATA.mkdir(exist_ok=True)
    (DATA / name).write_text(json.dumps(obj, indent=1))


PREF_KEYS = {"unit", "mode", "win", "sort", "tvl", "filters", "view", "wallet"}


def prefs_set(changes: dict) -> dict:
    p = _jload("ui_prefs.json", {})
    p.update({k: v for k, v in changes.items() if k in PREF_KEYS and len(json.dumps(v)) < 200})
    _jsave("ui_prefs.json", p)
    return p


def watchlist() -> list[dict]:
    return _jload("watchlist.json", [])


def watch_set(pool: str, symbol: str, on: bool) -> list[dict]:
    cur = [w for w in watchlist() if w.get("pool") != pool]
    if on:
        cur.append({"pool": pool, "symbol": symbol, "addedAt": time.time()})
    _jsave("watchlist.json", cur)
    with _lock:
        _cache.pop("pools", None)
    return cur


# ------------------------------------------------------------------ pools ----
_build = threading.Lock()


def pool_rows(force: bool = False) -> dict:
    with _lock:
        hit = _cache.get("pools")
        if hit and not force and time.time() - hit["t"] < POOL_TTL:
            return hit["data"]
    with _build:                     # one build at a time; whoever waited gets the fresh one
        with _lock:
            hit = _cache.get("pools")
            if hit and time.time() - hit["t"] < 3:
                return hit["data"]
        data = STATE["book"].rows(watch=[w["pool"] for w in watchlist()])
        with _lock:
            _cache["pools"] = {"t": time.time(), "data": data}
    _ping_notify(data)
    return data


_ping_sent: dict = {}
_blast_at = {"t": 0.0}


def _fmt_usd(v) -> str:
    if v is None:
        return "?"
    return f"${v / 1e6:.2f}M" if v >= 1e6 else f"${v / 1e3:.1f}k" if v >= 1e3 else f"${v:.0f}"


def blast_text(data: dict) -> str | None:
    """DLMM-style top-N card: one block per PING pool, best first."""
    rows = {r["pool"]: r for r in data["rows"]}
    ping = [rows[x["pool"]] for x in data["ping"].get("rows") or [] if x["pool"] in rows]
    if not ping:
        return None
    out = [f"📡 ELYSIUM TOP {len(ping)} POOLS · {datetime.now():%H:%M}", f"filter: {data['ping'].get('filter', '')}", ""]
    for n, r in enumerate(ping, 1):
        c1 = (r.get("chg") or {}).get("1h")
        vm = r.get("volMcap24h")
        out += [f"{n}. {r['symbol']}/{r['quoteSymbol']} {r.get('dex') or ''} · fee {r['lpFeePct']}% · {r['verdict']['level']}",
                f"   🧹 {r.get('feePace24h') or 0:.1f}%/hari · 💰 fee 1j {_fmt_usd(r['fees'].get('1h'))} · 📊 TVL {_fmt_usd(r['tvlUsd'])}",
                f"   📌 mcap {_fmt_usd(r['mcapUsd'])} · 🥩 vol/mcap {vm if vm is not None else '?'}x · ⏳ 1j {f'{c1:+.1f}' if c1 is not None else '?'}% · ⏰ {r['ageHours'] or 0:.0f}j",
                f"   https://dexscreener.com/elysium/{r['pool']}"]
    return "\n".join(out)


def _ping_notify(data: dict) -> None:
    """Telegram (if set). ping.mode new: once per pool per 6 hours when it newly enters PING.
    blast: the whole top N every ping.blastEveryMin minutes (DLMM's card)."""
    p = Handler.cfg.get("ping") or {}
    if p.get("mode") == "blast":
        if time.time() - _blast_at["t"] >= float(p.get("blastEveryMin") or 30) * 60:
            txt = blast_text(data)
            if txt:
                _blast_at["t"] = time.time()
                notify(txt)
        return
    rows = {r["pool"]: r for r in data["rows"]}
    for p in data["ping"].get("new") or []:
        if time.time() - _ping_sent.get(p, 0) < 6 * 3600 or p not in rows:
            continue
        _ping_sent[p] = time.time()
        r = rows[p]
        notify(f"📡 PING baru: {r['symbol']}/{r['quoteSymbol']} fee {r['lpFeePct']}% · TVL ${r['tvlUsd'] or 0:,.0f} · "
               f"fee 1 jam ${r['fees'].get('1h') or 0:,.0f} ({(r['feePctDay'].get('1h') or 0):.1f}%/hari)\n"
               f"https://dexscreener.com/elysium/{p}")


# -------------------------------------------------------------- portfolio ----
_pf_build = threading.Lock()


def portfolio_of(wallet: str, force: bool = False) -> dict:
    key = ("pf", wallet.lower())
    with _lock:
        hit = _cache.get(key)
        if hit and not force and time.time() - hit["t"] < PF_TTL:
            return hit["data"]
    with _pf_build:                  # two tabs (or a tab and the auto loop) share one chain read
        with _lock:
            hit = _cache.get(key)
            if hit and time.time() - hit["t"] < 3:
                return hit["data"]
        cfg = Handler.cfg
        pf = portfolio.portfolio(wallet, cfg, DATA, STATE["book"])
        with _lock:
            _cache[key] = {"t": time.time(), "data": pf}
    _seen_tokens([r["token"] for r in pf["rows"]], [r["pool"] for r in pf["rows"]])
    return pf


def _pf_view(pf: dict) -> dict:
    """The portfolio plus the auto rules, which change without a chain read."""
    store = _auto_store()
    tw = node.trade_wallet() if node.key_configured() else {}
    if tw.get("ok") and tw.get("address", "").lower() == pf.get("wallet") and not pf.get("partial"):
        store.adopt_legacy(pf["rows"], time.time())
    left = [v for v in leftovers().values() if v.get("status") != "done" or time.time() - (v.get("checkedAt") or v.get("at") or 0) < 6 * 3600]
    return {**pf, "auto": store.view(), "autoCheckSec": _auto_check_sec(), "practice": practice_mode(), "leftovers": left,
            "tpChoices": list(TP_CHOICES)}


def _drop_pf_cache() -> None:
    with _lock:
        for k in [k for k in _cache if isinstance(k, tuple)]:
            _cache.pop(k, None)


def _seen_tokens(tokens: list[str], pool_ids: list[str]) -> None:
    """Remember every token a position held (and its pool), so Cleanup can find leftovers later."""
    d = _jload("tokens_seen.json", {})
    n = len(d)
    for t, p in zip(tokens, pool_ids):
        d.setdefault(t, p)
    if len(d) != n:
        _jsave("tokens_seen.json", d)


# ------------------------------------------------------------------ depth ----
DEPTH_TTL = 20
_spacing_v3: dict[str, int] = {}


def depth_of(wallet: str, gid: str) -> dict:
    """Liquidity depth of the pool around one position, plus that position's share of it."""
    row = next((r for r in portfolio_of(wallet)["rows"] if r["id"] == gid), None)
    if row is None:
        raise ValueError("posisi tidak ketemu (refresh portfolio)")
    pool, lo, hi = row["pool"], row["tickLower"], row["tickUpper"]
    if hi - lo > portfolio.LADDER_MAX_TICKS:
        raise ValueError("range posisi ini terlalu lebar buat digambar (full range)")
    key = ("depth", pool, lo, hi)
    with _lock:
        hit = _cache.get(key)
    if hit and time.time() - hit["t"] < DEPTH_TTL:
        d = hit["data"]
    else:
        if row["dex"] == "v4":
            spacing = int(row["key"].get("tickSpacing") or 0)
            tick = (chain.slot0s_v4([pool]).get(pool) or {}).get("tick")
        else:
            if pool not in _spacing_v3:
                _spacing_v3[pool] = chain.to_int(chain.words(chain.eth_call(pool, "0x" + chain.SEL["tickSpacing"]))[0], 24, True)
            spacing = _spacing_v3[pool]
            tick = (chain.slot0s_v3([pool]).get(pool) or {}).get("tick")
        if tick is None:
            raise chain.RpcError("harga pool gagal dibaca")
        d = depth.read(pool, row["dex"], spacing, tick, lo, hi)
        d["t"] = time.time()
        with _lock:
            _cache[key] = {"t": d["t"], "data": d}
    mine = sum(int(p["liquidity"]) for p in row["positions"] if p["tickLower"] <= d["tick"] < p["tickUpper"])
    return {**d, "id": gid, "mine": mine, "sharePct": mine / d["active"] * 100 if d["active"] else None,
            "ranges": [[p["tickLower"], p["tickUpper"]] for p in row["positions"]]}


# ------------------------------------------------------------- executor ----
# One wallet, one nonce sequence: a manual click and the auto loop never sign at the same time.
_trade_lock = threading.Lock()


def _key_args(pool: str) -> list[str]:
    """Hand the executor a v4 pool key we already have, so it does not look it up again."""
    pid = str(pool or "").lower()
    if len(pid) != 66:
        return []
    book, ix = STATE.get("book"), STATE.get("ix")
    key = (ix.keys.get(pid) if ix is not None else None) or (book.extra.get(pid) if book is not None else None)
    if not key or key.get("dex") == "v3":
        return []
    try:
        return ["--key", json.dumps({k: key[k] for k in ("currency0", "currency1", "fee", "tickSpacing", "hooks")})]
    except KeyError:
        return []


def sell_routes(pool: str | None, limit: int = 8) -> list[str]:
    """Other v4 pools of the same token with a USDC / HYPE / WHYPE side, busiest first, for the sale after a
    close: the position's own pool is often thin right after its liquidity left (see executor/swap.mjs)."""
    ix = STATE.get("ix")
    if not ix or not pool:
        return []
    pool = pool.lower()
    key = ix.keys.get(pool)
    q = chain.quote_side(key) if key else None
    if q is None:
        return []
    token = key["currency1" if q == 0 else "currency0"].lower()
    out = []
    for r in ix.rows():
        k = r.get("key") or {}
        pid = r["pool"].lower()
        if pid == pool or len(pid) != 66 or token not in (str(k.get("currency0", "")).lower(), str(k.get("currency1", "")).lower()):
            continue
        out.append(((r["win"]["24h"]["volQuote"] or 0) * (r.get("quoteUsd") or 0), pid))
    return [pid for _, pid in sorted(out, reverse=True)[:limit]]


def run_trade(script: str, args: list[str], wallet: str, timeout: int = 600, pool: str | None = None,
              title: str | None = None, symbol: str | None = None, auto_: bool = False, kind: str | None = None) -> dict:
    """Run an executor script for this wallet. Each run is one 📡 activity; its steps stream in as they happen."""
    args = list(args) + (_key_args(pool) if pool else [])
    if script in ("swap.mjs", "reenter.mjs", "cleanup.mjs"):
        tr = (getattr(Handler, "cfg", None) or {}).get("trade") or {}
        for flag, key, dflt in (("--slippage", "slippagePct", 1), ("--via", "swapVia", "auto"), ("--maxbelow", "maxBelowMarketPct", 15)):
            if flag not in args:
                args += [flag, str(tr.get(key, dflt))]
    if script in ("swap.mjs", "reenter.mjs") and pool and "--routes" not in args:
        routes = sell_routes(pool)
        if routes:
            args += ["--routes", ",".join(routes)]
    if practice_mode():
        args += ["--dry-run", "--owner", wallet]
    act = feed.start(kind or script.replace(".mjs", ""), title or script, symbol, auto_, practice_mode())
    if _trade_lock.locked():
        feed.step(act, "nunggu transaksi lain selesai (satu wallet, satu antrean)")
    with _trade_lock:
        res = node.run(script, args, timeout=timeout, on_progress=lambda p: feed.step(act, p.get("msg"), hash=p.get("hash"), ok=p.get("ok")))
    res["practice"] = practice_mode()
    res["activity"] = act["id"]
    feed.finish(act, res)
    _drop_pf_cache()
    return res


def _entry_snapshot(pool: str) -> dict | None:
    """The pool's entry check at the moment a position is opened, kept with it for 📊 Review."""
    r = _snapshot_row(str(pool or "").lower())
    if not r:
        return None
    v = r.get("verdict") or {}
    return {"level": v.get("level"), "gatesFailed": v.get("gatesFailed") or [], "flags": v.get("flags") or [],
            "feePace24h": r.get("feePace24h"), "chg1h": (r.get("chg") or {}).get("1h"), "ageHours": r.get("ageHours"),
            "volMcap24h": r.get("volMcap24h"), "tvlUsd": r.get("tvlUsd"), "mcapUsd": r.get("mcapUsd"),
            "clone": bool(r.get("clone")), "at": time.time()}


def _register(res: dict, kind: str, ids=None, **meta) -> str | None:
    """Remember what a successful, real open minted, so it shows as its own row."""
    ids = ids if ids is not None else res.get("positions")
    if not res.get("ok") or res.get("dryRun") or not ids:
        return None
    venue = res.get("venue")
    manager = res.get("manager")
    if not venue or not manager:
        return None
    try:
        return groups.register(DATA, venue, manager, ids, kind, **meta)
    except (OSError, ValueError) as exc:
        print(f"[groups] {exc}", file=sys.stderr, flush=True)
        return None


# ------------------------------------------------------------------ auto ----
# data/auto.json: one rule per position (see auto.py). While this process runs, a thread
# reads the portfolio every web.autoExitCheckMin minutes (default 1) and acts on armed rules. Nothing runs in the browser.
AUTO_CHECK_SEC = 60
TP_CHOICES = (3, 5, 10, 20)


def _auto_check_sec() -> int:
    try:
        return int(max(1, min(60, float(Handler.cfg["web"].get("autoExitCheckMin", 1)))) * 60)
    except (KeyError, TypeError, ValueError):
        return AUTO_CHECK_SEC


def _auto_store() -> auto.Store:
    return auto.Store(DATA)


def _find_row(wallet: str, gid: str, force: bool = False) -> dict | None:
    pf = portfolio_of(wallet, force=force)
    return next((r for r in pf["rows"] if r["id"] == gid), None)


def _ids(row: dict) -> str:
    return ",".join(str(p["tokenId"]) for p in row["positions"])


# ------------------------------------------------------------- leftovers ----
# data/leftovers.json: {"<pool>|<token>": {"pool", "token", "symbol", "amount", "tries", "status", "msg", "at"}}
# A close went through but the token did not sell (pool too thin, price moved, node lagging):
# the server tries the sale again on every auto check, up to SELL_TRIES times, then leaves it
# for Cleanup. (RH Terminal / DLMM)
SELL_TRIES = 6
_left_lock = threading.Lock()


def leftovers() -> dict:
    return _jload("leftovers.json", {})


def queue_leftover(res: dict, row: dict) -> bool:
    left = res.get("leftover")
    if res.get("dryRun") or not left or not left.get("amount") or int(left["amount"]) <= 0:
        return False
    k = f"{left['pool']}|{left['token']}"
    with _left_lock:
        d = leftovers()
        d[k] = {"pool": left["pool"], "token": left["token"], "symbol": row.get("symbol"), "amount": str(left["amount"]),
                "tries": 0, "status": "selling", "at": time.time(),
                "msg": f"closed, token belum kejual ({(res.get('saleError') or 'sebagian sisa')[:100]}): dicoba jual lagi tiap cek"}
        _jsave("leftovers.json", d)
    notify(f"⚠ {row.get('symbol')}: posisi ketutup tapi token belum kejual. Dicoba lagi tiap cek, maks {SELL_TRIES}x.")
    return True


def retry_sells(cfg: dict, wallet: str) -> None:
    with _left_lock:
        todo = {k: v for k, v in leftovers().items() if v.get("status") == "selling"}
    for k, v in todo.items():
        args = ["--pool", v["pool"], "--token", v["token"], "--to", "usdc", "--amount", str(v["amount"]),
                "--cap-balance", "--maxloss", str(cfg["trade"]["maxLossPct"])]
        res = run_trade("swap.mjs", args, wallet, 300, pool=v["pool"], kind="sell", auto_=True, symbol=v.get("symbol"),
                        title=f"Jual sisa {v.get('symbol') or 'token'} → USDC (coba {int(v.get('tries') or 0) + 1}/{SELL_TRIES})")
        tries = int(v.get("tries") or 0) + 1
        ok = bool(res.get("ok"))
        with _left_lock:
            d = leftovers()
            if k not in d:
                continue
            e = d[k]
            if res.get("dryRun"):
                e.update(tries=tries, msg=f"practice: jual {tries}x disimulasikan, tidak ada yang dikirim")
                if tries >= SELL_TRIES:
                    e["status"] = "done"
            elif ok and res.get("left") and int(res["left"]) > 0 and tries < SELL_TRIES:
                e.update(amount=str(res["left"]), tries=tries, msg=f"sebagian kejual, sisa dicoba lagi ({tries}/{SELL_TRIES})")
            elif ok:
                e.update(status="done", tries=tries,
                         msg=f"{'token dijual' if res.get('hash') else 'token udah nggak ada di wallet'} (percobaan {tries})")
            elif tries >= SELL_TRIES:
                e.update(status="failed", tries=tries, msg=f"gagal dijual {tries}x: {(res.get('error') or '')[:120]}. Pakai Cleanup.")
            else:
                e.update(tries=tries, msg=f"belum kejual (coba {tries}/{SELL_TRIES}): {(res.get('error') or '')[:100]}")
            e["checkedAt"] = time.time()
            _jsave("leftovers.json", d)
            status, msg = e["status"], e["msg"]
        if status != "selling":
            append("closes.jsonl", {"ts": _now_iso(), "source": "leftover-sell", "pool": v["pool"], "symbol": v.get("symbol"),
                                    "tries": tries, **{x: res.get(x) for x in ("ok", "error", "hash", "practice")}})
            notify(f"{'✅' if status == 'done' else '❌'} {v.get('symbol')}: {msg}")


def _journal(row: dict, res: dict, how: str, auto_: bool) -> None:
    """A real close (not practice, not a no-op) goes into the journal for 📊 Review."""
    if not res.get("ok") or res.get("dryRun") or res.get("noop") or res.get("notReady"):
        return
    try:
        journal.record(DATA, row, how, auto_, res.get("newId"))
    except Exception as exc:
        print(f"[journal] {exc}", file=sys.stderr, flush=True)


def _carry(row: dict) -> dict:
    """What a re-entry or a flip hands to the next position: the deposit basis, the chain and its entry check."""
    basis = row["depositUsd"] / row["quoteUsd"] if row.get("depositUsd") and row.get("quoteUsd") else None
    return {"depositQuote": basis, "rebalances": int(row.get("rebalances") or 0) + 1, "originAt": row.get("openedAt"),
            "origin": row.get("origin") or row.get("id"), "entry": row.get("entry")}


def do_flip(row: dict, wallet: str, to: str, auto_: bool = False) -> dict:
    """Bid-ask flip: close and re-open on the other side of the price without selling (see auto.py)."""
    args = ["--pool", row["pool"], "--ids", _ids(row), "--flip", to, "--same"]
    res = run_trade("reenter.mjs", args, wallet, 900, pool=row["pool"], kind="flip", auto_=auto_, symbol=row.get("symbol"),
                    title=f"Flip {row.get('symbol')} → {to}")
    if res.get("ok") and not res.get("dryRun"):
        kind = "ask" if to == "ask" else ("ladder" if row.get("posCount", 1) > 1 else "range")
        res["newId"] = _register(res, kind, **_carry(row))
    elif not res.get("ok") and not res.get("notReady"):
        res["sent"] = any(x.get("hash") for x in res.get("steps") or [])
    _journal(row, res, "flip", auto_)
    if res.get("ok") and not res.get("dryRun"):
        append("flips.jsonl", {"ts": _now_iso(), "id": row["id"], "pool": row["pool"], "symbol": row.get("symbol"), "to": to,
                               "auto": auto_, "newId": res.get("newId"), "pnlUsd": row.get("pnlUsd")})
    return res


def do_exit(row: dict, wallet: str, cfg: dict, auto_: bool = False) -> dict:
    """Close every NFT of the position and sell the token back to the quote.

    A close that went through with the token unsold counts as done for the position: the
    sale is queued and retried, so an auto rule does not stop on it.
    """
    args = ["--pool", row["pool"], "--ids", _ids(row), "--maxloss", str(cfg["trade"]["maxLossPct"])]
    res = run_trade("reenter.mjs", args, wallet, 900, pool=row["pool"], kind="closeswap", auto_=auto_,
                    symbol=row.get("symbol"), title=f"Close + swap {row.get('symbol')}")
    if not res.get("ok") and queue_leftover(res, row):
        res.update(ok=True, note=f"closed; token belum kejual, dicoba lagi tiap cek (maks {SELL_TRIES}x)")
    _journal(row, res, "closeswap", auto_)
    return res


def do_reentry(row: dict, wallet: str, cfg: dict, auto_: bool = False) -> dict:
    """Close, sell the token, re-open the same shape (same widths, quote-only) at the current price.

    The deposit basis is carried to the new position, so its PnL spans every re-entry.
    """
    args = ["--pool", row["pool"], "--ids", _ids(row), "--maxloss", str(cfg["trade"]["maxLossPct"]), "--reopen", "--same"]
    res = run_trade("reenter.mjs", args, wallet, 900, pool=row["pool"], kind="reentry", auto_=auto_,
                    symbol=row.get("symbol"), title=f"Re-entry {row.get('symbol')}")
    queue_leftover(res, row)
    if res.get("ok") and not res.get("dryRun") and not res.get("noop"):
        carry = _carry(row)
        carry["depositQuote"] = carry["depositQuote"] or res.get("reopenedQuote")
        res["newId"] = _register(res, "ladder" if row.get("posCount", 1) > 1 else "range", **carry)
    elif not res.get("ok"):
        res["sent"] = any(x.get("hash") for x in res.get("steps") or [])
    _journal(row, res, "reentry", auto_)
    return res


def auto_once(cfg: dict, wallet: str) -> list[dict]:
    store = _auto_store()
    view = store.view()
    if view["global"]["paused"] or not any(r.get("status") == "armed" for r in view["rules"].values()):
        return []
    pf = portfolio_of(wallet, force=True)
    for r in pf["rows"]:                       # the pool's entry check now, for the re-entry gate
        snap = _snapshot_row(r["pool"])
        r["entryGates"] = ((snap or {}).get("verdict") or {}).get("gatesFailed") if snap else None

    def execute(action, rule, row, decision):
        if action == "exit":
            res = do_exit(row, wallet, cfg, auto_=True)
        elif action == "flip":
            res = do_flip(row, wallet, decision["to"], auto_=True)
        else:
            res = do_reentry(row, wallet, cfg, auto_=True)
        append("closes.jsonl", {"ts": _now_iso(), "source": "auto", "id": row["id"], "pool": row["pool"],
                                "symbol": row["symbol"], "ids": _ids(row), "rule": f"{action}: {decision['reason']}",
                                "pnlPct": row.get("pnlPct"), "ok": res.get("ok"), "error": res.get("error"),
                                "practice": res.get("practice"), "newId": res.get("newId")})
        return res

    return auto.run_once(store, pf["rows"], bool(pf.get("partial")), time.time(), execute, notify)


def _auto_loop(cfg: dict) -> None:
    try:
        _auto_store().recover(time.time())
    except Exception as exc:
        print(f"[auto] {exc}", file=sys.stderr, flush=True)
    while True:
        time.sleep(_auto_check_sec())
        try:
            tw = node.trade_wallet() if node.key_configured() else {}
            if tw.get("ok"):
                retry_sells(cfg, tw["address"])
                auto_once(cfg, tw["address"])
        except Exception as exc:
            print(f"[auto] {exc}", file=sys.stderr, flush=True)


def _pool_loop(cfg: dict) -> None:
    """Keep the pool table (and with it PING / blast to Telegram) fresh with no browser open."""
    time.sleep(90)                       # let the swap index read its first hour
    while True:
        try:
            pool_rows(force=True)
        except Exception as exc:
            print(f"[pools] {exc}", file=sys.stderr, flush=True)
        time.sleep(max(1, float(Handler.cfg["web"].get("refreshMin", 2))) * 60)


# ----------------------------------------------------------------- tight ----
def _tight_store() -> tight.Store:
    return tight.Store(DATA)


def _tight_view(width: str | None, target: str | None) -> dict:
    """Signals from the pool snapshot already in memory. Does not start a new chain poll."""
    store = _tight_store()
    cfg = store.config()
    screen = dict(cfg)
    if width not in (None, ""):
        screen["widthPct"] = tight.sanitize_config({"widthPct": width}, screen)["widthPct"]
    if target not in (None, ""):
        screen["targetPctPerHour"] = tight.sanitize_config({"targetPctPerHour": target}, screen)["targetPctPerHour"]
    with _lock:
        hit = _cache.get("pools")
    data = hit["data"] if hit else pool_rows(False)
    ix = STATE.get("ix")
    now = time.time()
    coverage = (data.get("index") or {}).get("coverageHours") or 0
    fee_source = "index" if coverage >= 1 else "perkiraan volume × fee, jendela index belum sejam"
    cards = []
    for r in data.get("rows") or []:
        if r.get("tick") is None:
            continue
        key = r.get("key") or {}
        points = ix.series(r["pool"]) if ix is not None else []
        cards.append(tight.screen_row({
            "pool": r["pool"], "symbol": r.get("symbol"), "quoteSymbol": r.get("quoteSymbol"),
            "dex": r.get("dex"), "tick": r.get("tick"), "tickSpacing": r.get("tickSpacing") or 0,
            "fees1h": (r.get("fees") or {}).get("1h"), "tvlUsd": r.get("tvlUsd"),
            "vol1h": (r.get("vol") or {}).get("1h"), "swaps1h": (r.get("swaps") or {}).get("1h"),
            "feePpm": r.get("lpFee"), "feeSource": fee_source, "feeWindowSec": 3600,
            "hooks": r.get("hooks"), "quoteIsToken0": key.get("currency0") == r.get("quote"),
            "notionalUsd": data.get("sizeUsd"), "dynamicFee": r.get("dynamicFee"),
        }, points, now, screen))
    prev = store.signals()
    nxt = {}
    for c in cards:
        st = tight.apply_hysteresis((prev.get(c["pool"]) if c.get("pool") else None),
                                    bool(c["verdict"]["rawAbove"] and c["supported"]),
                                    now, int(screen["enterPolls"]), int(screen["exitPolls"]))
        if c.get("pool"):
            nxt[c["pool"]] = st
        c["listed"] = bool(st.get("on"))
        c["passes"] = int(st.get("above") or 0)
    store.save_signals(nxt)
    rank = {"lolos filter": 0, "di bawah target": 1}
    tvl = {r["pool"]: r.get("tvlUsd") or 0 for r in data.get("rows") or []}
    for c in cards:
        c["tvlUsd"] = tvl.get(c["pool"])
    keep = [c for c in cards if c["supported"] and c["verdict"]["grossPctPerHour"] is not None
            and (c["listed"] or (c["tvlUsd"] or 0) >= 1000)]
    keep.sort(key=lambda c: (not c["listed"], rank.get(c["verdict"]["status"], 2), -(c["verdict"]["grossPctPerHour"] or -1)))
    age = None if not hit else max(0, now - hit["t"])
    astore = _auto_store()
    return {
        "t": now, "screen": {"widthPct": screen["widthPct"], "targetPctPerHour": screen["targetPctPerHour"]},
        "rows": keep[:40], "scanned": len(cards), "listed": sum(1 for c in cards if c["listed"]),
        "rejected": sum(1 for c in cards if c["verdict"]["status"] == "tidak cocok"),
        "feeSource": fee_source, "snapshotAgeSec": age, "auto": astore.view(), "log": astore.log_tail(12),
        "autoCheckSec": _auto_check_sec(), "practice": practice_mode(),
        "note": "Daftar ini tidak membuka posisi sendiri. %/jam adalah fee seluruh pool dibagi TVL, bukan fee posisi lo.",
    }


# ------------------------------------------------------------- auto view ----
def _auto_view() -> dict:
    """Limits, armed rules and the last decisions, for the ⚙ Auto window in Portfolio."""
    store = _auto_store()
    return {**store.view(), "log": store.log_tail(20), "autoCheckSec": _auto_check_sec(), "practice": practice_mode(),
            "tpChoices": list(TP_CHOICES)}


def _snapshot_row(pool: str) -> dict | None:
    with _lock:
        hit = _cache.get("pools")
    rows = (hit["data"].get("rows") if hit else None) or []
    return next((r for r in rows if r["pool"] == pool), None)


# ---------------------------------------------------------------- cleanup ----
def cleanup_list(wallet: str) -> list[dict]:
    """Tokens this wallet's ladders have held, with a balance now, each with its deepest USDC/HYPE pool."""
    seen = _jload("tokens_seen.json", {})
    toks = [t for t in seen if t not in (chain.USDC, chain.WHYPE, chain.ZERO)]
    if not toks:
        return []
    bals = chain.multicall([(t, chain.SEL["balanceOf"] + chain.addr_word(wallet)) for t in toks])
    book = STATE["book"]
    meta = book.tokens(toks)
    rows = (pool_rows().get("rows") or [])
    out = []
    for t, b in zip(toks, bals):
        raw = chain.to_int(chain.words(b)[0]) if b else 0
        if not raw:
            continue
        cands = [r for r in rows if r["token"] == t and r["tvlUsd"]]
        best = max(cands, key=lambda r: r["tvlUsd"]) if cands else None
        pool = best["pool"] if best else seen[t]
        px = best["priceUsd"] if best else None
        dec = (meta.get(t) or {}).get("decimals", 18)
        out.append({"token": t, "symbol": (meta.get(t) or {}).get("symbol"), "pool": pool, "raw": str(raw), "decimals": dec,
                    "balance": raw / 10 ** dec, "priceUsd": px, "valueUsd": raw / 10 ** dec * px if px else 0})
    return out


def _resolve_swap_token(wallet: str, tokens: list[dict], token: str) -> dict | None:
    """Find a token in cleanup_list, or read balance + metadata on-chain for any ERC-20 address."""
    addr = str(token or "").strip().lower()
    t = next((x for x in tokens if x["token"] == addr), None)
    if t or not (addr.startswith("0x") and len(addr) == 42) or addr == chain.USDC:
        return t
    bals = chain.multicall([(addr, chain.SEL["balanceOf"] + chain.addr_word(wallet))])
    raw = chain.to_int(chain.words(bals[0])[0]) if bals and bals[0] else 0
    if not raw:
        return None
    meta = STATE["book"].tokens([addr]).get(addr) or {}
    rows = (pool_rows().get("rows") or [])
    cands = [r for r in rows if r["token"] == addr and r["tvlUsd"]]
    best = max(cands, key=lambda r: r["tvlUsd"]) if cands else None
    dec = meta.get("decimals", 18)
    px = best["priceUsd"] if best else None
    return {"token": addr, "symbol": meta.get("symbol") or addr[:8], "pool": best["pool"] if best else None,
            "raw": str(raw), "decimals": dec, "balance": raw / 10 ** dec, "priceUsd": px,
            "valueUsd": raw / 10 ** dec * px if px else 0}


def _pool_quote(pool: str) -> str:
    ix = STATE.get("ix")
    key = (ix.keys.get(pool.lower()) if ix else None) or {}
    q = chain.quote_side(key) if key else None
    return key["currency0" if q == 0 else "currency1"].lower() if q is not None else chain.USDC


def swap_quote(tokens: list[dict], token: str, pct: float, slippage: float, to_usdc: bool = True) -> dict:
    """KyberSwap's quote for selling pct% of a wallet token directly into USDC (or pool quote)."""
    t = next((x for x in tokens if x["token"] == token.lower()), None)
    if not t:
        return {"ok": False, "error": "token nggak ada di wallet"}
    raw = int(int(t["raw"]) * max(1.0, min(100.0, pct)) / 100)
    qt = chain.USDC if to_usdc or not t.get("pool") else _pool_quote(t["pool"])
    qdec = chain.DECIMALS.get(qt, 18)
    qusd = 1.0 if qt == chain.USDC else (STATE["ix"].hype_usd() if STATE.get("ix") else None)
    in_usd = raw / 10 ** t["decimals"] * t["priceUsd"] if t.get("priceUsd") else None
    out = {"ok": True, "token": t["token"], "symbol": t.get("symbol"), "amount": raw / 10 ** t["decimals"], "inUsd": in_usd,
           "quote": chain.QUOTE_SYMBOL.get(qt, "USDC"), "slippagePct": slippage}
    try:
        k = kyber.quote(t["token"], qt, raw)
    except Exception as e:
        return {**out, "kyber": None, "error": str(e)[:160]}
    got = k["amountOut"] / 10 ** qdec
    worst = got * (1 - slippage / 100)
    out.update(kyber={"out": got, "min": worst, "dexes": k["dexes"], "gasUsd": k["gasUsd"]},
               outUsd=got * qusd if qusd else None, minUsd=worst * qusd if qusd else None)
    if in_usd and qusd:
        out["belowPct"] = (1 - worst * qusd / in_usd) * 100
    return out


# ---------------------------------------------------------------- handler ----
_TAILSCALE = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))


def lan_allowed() -> bool:
    return os.environ.get("ELYSIUM_WEB_ALLOW_LAN", "").strip().lower() in ("1", "true", "yes")


def is_allowed_address(addr: str) -> bool:
    """This Mac or a Tailscale device. Plain Wi-Fi / LAN only with ELYSIUM_WEB_ALLOW_LAN=true; never public IPs."""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if ip.is_loopback or any(ip.version == n.version and ip in n for n in _TAILSCALE):
        return True
    return lan_allowed() and ip.is_private and not ip.is_global


_REFUSED_PAGE = ("Elysium Terminal cuma bisa dibuka dari Mac ini atau lewat Tailscale.\n"
                 "Nyalain Tailscale di device ini, lalu buka http://<nama-mac>:8893\n").encode()


class ClientGone(Exception):
    """The browser closed the connection (tab closed, phone locked, refresh) before the answer was sent."""


class Handler(BaseHTTPRequestHandler):
    cfg: dict = {}

    def log_message(self, fmt, *a):
        pass

    def handle(self):
        try:
            super().handle()
        except ClientGone:
            pass                    # nothing to answer; not an error worth a traceback

    def _send(self, code: int, body: bytes, ctype: str):
        gz = len(body) > 2048 and "gzip" in (self.headers.get("Accept-Encoding") or "")
        if gz:
            body = gzip.compress(body, 5)   # /api/pools is a few MB of JSON; phones over Tailscale feel it
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            if gz:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            raise ClientGone() from None

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, default=str).encode(), "application/json")

    def _is_local(self) -> bool:
        return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _is_allowed(self) -> bool:
        return is_allowed_address(self.client_address[0])

    def _refuse_outsider(self) -> bool:
        if self._is_allowed():
            return False
        print(f"[{datetime.now():%H:%M:%S}] ditolak: {self.client_address[0]} (bukan Mac ini / Tailscale)",
              file=sys.stderr, flush=True)
        self._send(403, _REFUSED_PAGE, "text/plain; charset=utf-8")
        return True

    def _trade_refused(self, body: dict) -> str | None:
        if self.headers.get("X-ELY-Trade") != "1" or "application/json" not in (self.headers.get("Content-Type") or ""):
            return "missing trade header"
        # The Mac running the server never needs the PIN. Without ELYSIUM_WEB_PIN, Tailscale devices
        # trade without one too; anything else never got past _refuse_outsider.
        if not self._is_allowed():
            return "cuma dari Mac ini atau Tailscale"
        if self._is_local():
            return None
        pin = os.environ.get("ELYSIUM_WEB_PIN")
        if pin:
            return None if hmac.compare_digest(str(body.get("pin") or ""), pin) else "PIN salah"
        return None

    def reload_cfg(self) -> None:
        new = load_config()
        self.cfg.clear()
        self.cfg.update(new)
        with _lock:
            _cache.clear()

    def do_GET(self):
        if self._refuse_outsider():
            return
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        try:
            if u.path == "/api/heartbeat":
                global LAST_CLIENT
                LAST_CLIENT = time.time()
                ix = STATE.get("ix")
                if ix is not None:
                    ix.poll_sec = 30 if time.time() - LAST_CLIENT < 90 else 180
                return self._json({"ok": True})
            if u.path == "/api/tight":
                return self._json(_tight_view(q.get("width"), q.get("target")))
            if u.path == "/api/auto":
                return self._json(_auto_view())
            if u.path == "/api/series":
                pid = (q.get("pool") or "").lower()
                if not pid:
                    return self._json({"error": "pool?"}, 400)
                return self._json({"pool": pid, "points": STATE["ix"].series(pid)})
            if u.path == "/api/pools":
                return self._json(pool_rows(q.get("force") == "1"))
            if u.path == "/api/search":
                return self._json({"rows": STATE["book"].search(q.get("q", ""))})
            if u.path == "/api/portfolio":
                wallet = (q.get("wallet") or "").strip()
                if not (wallet.startswith("0x") and len(wallet) == 42):
                    return self._json({"error": "wallet address 0x… (42 karakter)"}, 400)
                return self._json(_pf_view(portfolio_of(wallet, q.get("force") == "1")))
            if u.path == "/api/balances":
                tw = node.trade_wallet() if node.key_configured() else {}
                if not tw.get("ok"):
                    return self._json({"ok": False, "error": "belum ada key"})
                bal = portfolio.wallet_balances(tw["address"])
                return self._json({"ok": True, "wallet": tw["address"], **bal,
                                   "gasReserveHype": self.cfg["trade"].get("gasReserveHype", 0.01)})
            if u.path == "/api/narrative":
                return self._json({"ok": True, "result": narrative.cached(q.get("mint") or ""),
                                   "claudeCode": bool(narrative.find_claude())})
            if u.path == "/api/lptape":
                pid = (q.get("pool") or "").lower()
                row = _snapshot_row(pid) or next((r for r in STATE["book"].search(pid) if r["pool"] == pid), None)
                if not row:
                    return self._json({"error": "pool ini belum ada di snapshot"}, 400)
                hours = max(0.5, min(24.0, float(q.get("hours") or 6)))
                tw = node.trade_wallet() if node.key_configured() else {}
                if STATE.get("tape") is None:
                    STATE["tape"] = lptape.Tape(DATA)
                return self._json(STATE["tape"].pool(row, STATE["ix"], hours=hours, me=tw.get("address")))
            if u.path == "/api/activity":
                return self._json(feed.recent())
            if u.path in ("/api/swap/tokens", "/api/swap/quote"):
                tw = node.trade_wallet() if node.key_configured() else {}
                if not tw.get("ok"):
                    return self._json({"ok": False, "error": "belum ada key: isi ELYSIUM_PRIVATE_KEY di elysium_terminal/.env"}, 400)
                lst = cleanup_list(tw["address"])
                tr = self.cfg["trade"]
                if u.path == "/api/swap/tokens":
                    return self._json({"ok": True, "tokens": lst, "slippagePct": tr.get("slippagePct", 1), "via": tr.get("swapVia", "auto"),
                                       "maxBelowMarketPct": tr.get("maxBelowMarketPct", 15), "practice": practice_mode()})
                tok = (q.get("token") or "").strip().lower()
                extra = _resolve_swap_token(tw["address"], lst, tok)
                if extra and not any(x["token"] == extra["token"] for x in lst):
                    lst = lst + [extra]
                return self._json(swap_quote(lst, tok, float(q.get("pct") or 100), float(q.get("slippage") or tr.get("slippagePct", 1)), to_usdc=True))
            if u.path == "/api/review":
                days = float(q.get("days") or 0) or None
                return self._json(journal.review(journal.load(DATA), days))
            if u.path == "/api/journal.csv":
                body = journal.to_csv(journal.load(DATA)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="elysium_journal_{datetime.now():%Y%m%d}.csv"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if u.path == "/api/depth":
                try:
                    return self._json(depth_of((q.get("wallet") or "").strip(), q.get("id") or ""))
                except ValueError as exc:
                    return self._json({"error": str(exc)}, 400)
            if u.path == "/api/prefs":
                return self._json(_jload("ui_prefs.json", {}))
            if u.path == "/api/watchlist":
                return self._json({"rows": watchlist()})
            if u.path == "/api/settings":
                return self._json({"form": settings.form(self.cfg, load_config(overlay=False)), "overlay": settings.load()})
            if u.path == "/api/config":
                load_env(reload=True)                       # a key pasted into .env works without a restart
                tw = node.trade_wallet() if not node.ready() else {"ok": False}
                return self._json({"cfg": self.cfg, "version": VERSION, "executor": node.ready(), "index": STATE["book"].index_status(),
                                   "maxPositionUsd": filters.max_position_usd(self.cfg), "rpc": chain.STATS,
                                   "trade": {"enabled": bool(tw.get("ok")), "wallet": tw.get("address"),
                                             "error": None if tw.get("ok") or not node.key_configured() else tw.get("error"),
                                             "pin": bool(os.environ.get("ELYSIUM_WEB_PIN")), "local": self._is_local(),
                                             "practice": practice_mode(),
                                             "envCheck": None if tw.get("ok") or not self._is_local() else env_report()},
                                   "wallet": os.environ.get("ELYSIUM_WALLET")})
        except ClientGone:
            raise
        except Exception as exc:
            print(f"[{datetime.now():%H:%M:%S}] {u.path} failed: {exc}", file=sys.stderr, flush=True)
            if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                print("  → SSL: jalanin `python3 -m pip install certifi`, lalu start ulang.", file=sys.stderr)
            else:
                traceback.print_exc()
            return self._json({"error": str(exc)[:300]}, 502)
        name = "index.html" if u.path in ("/", "") else u.path.lstrip("/")
        f = (STATIC / name).resolve()
        if STATIC not in f.parents or not f.is_file():
            return self._send(404, b"not found", "text/plain")
        ctype = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css",
                 ".svg": "image/svg+xml", ".png": "image/png"}.get(f.suffix, "application/octet-stream")
        self._send(200, f.read_bytes(), ctype)

    def do_POST(self):
        if self._refuse_outsider():
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self._json({"ok": False, "error": "bad json"}, 400)
        cfg = self.cfg
        try:
            if self.path == "/api/activity/clear":
                return self._json({"ok": True, "cleared": feed.clear(), **feed.recent()})
            if self.path == "/api/tight/plan":
                pool = str(body.get("pool") or "").lower()
                row = _snapshot_row(pool)
                if not row or row.get("tick") is None:
                    return self._json({"ok": False, "error": "pool ini belum ada di snapshot (buka tab Pool dulu), atau tick-nya kosong"}, 400)
                key = row.get("key") or {}
                fee, tvl = (row.get("fees") or {}).get("1h"), row.get("tvlUsd")
                gross = (fee / tvl * 100) if fee is not None and tvl else None
                rev = tight.review_open(
                    tick=int(row["tick"]), spacing=int(row.get("tickSpacing") or 0),
                    width_pct=float(body.get("widthPct") or 1), usd=float(body.get("usd") or 0),
                    quote_is_token0=key.get("currency0") == row.get("quote"),
                    fee_ppm=row.get("lpFee"), slippage_bps=int(body.get("slippageBps") or 100),
                    gross_pct_per_hour=gross)
                rev.update(pool=pool, symbol=row.get("symbol"), quoteSymbol=row.get("quoteSymbol"),
                           quoteUsd=row.get("quoteUsd"), tvlUsd=row.get("tvlUsd"))
                hooks = str(row.get("hooks") or chain.ZERO).lower()
                if rev.get("ok") and not ((row.get("dex") in ("v3", "v4")) and hooks == chain.ZERO and not row.get("dynamicFee")):
                    rev.update(ok=False, unsupported=True, error="pool ber-hook atau fee dinamis: tight range tidak didukung")
                return self._json(rev)
            if self.path == "/api/prefs":
                if self.headers.get("X-ELY-Trade") != "1":
                    return self._json({"ok": False, "error": "missing header"}, 403)
                return self._json(prefs_set(body))
            if self.path == "/api/ladder/plan":
                pos = cfg["position"]
                args = node.ladder_args(str(body["pool"]), float(body["usd"]), int(body.get("slices") or pos["ladderSlices"]),
                                        float(body.get("top") if body.get("top") is not None else pos["rangeTopPct"]),
                                        float(body.get("bottom") or pos["rangeBottomPct"]), STATE["ix"].eth_usd())
                return self._json(node.run("open_ladder.mjs", args + ["--plan"] + _key_args(str(body["pool"])), timeout=90))
            if self.path == "/api/decide":
                row = {"ts": _now_iso(), "source": "web", **{k: body.get(k) for k in
                       ("pool", "symbol", "decision", "decisionReason", "sizeUsd", "level", "gatesFailed", "flags")}}
                append("decisions.jsonl", row)
                return self._json({"ok": True})
            why = self._trade_refused(body)
            if why:
                return self._json({"ok": False, "error": why}, 403)
            if self.path == "/api/narrative":
                mint = str(body.get("mint") or "").lower()
                if not (mint.startswith("0x") and len(mint) == 42):
                    return self._json({"ok": False, "error": "alamat token 0x… (42 karakter)"}, 400)
                row = next((r for r in (pool_rows().get("rows") or []) if r.get("token") == mint), {}) if not body.get("pool") else (_snapshot_row(str(body["pool"]).lower()) or {})
                extra = {"mcapUsd": row.get("mcapUsd"), "priceChg1h": (row.get("chg") or {}).get("1h"),
                         "priceChg24h": (row.get("chg") or {}).get("24h"), "vol24hUsd": (row.get("vol") or {}).get("24h")}
                act = feed.start("narrative", f"Riset narasi {body.get('symbol') or mint[:8]}", body.get("symbol"))
                feed.step(act, "Claude Code riset di web (±1–3 menit)")
                res = narrative.research(mint, str(body.get("symbol") or ""), self.cfg, pool=body.get("pool"),
                                         extra={k: v for k, v in extra.items() if v is not None}, force=bool(body.get("force")))
                feed.step(act, f"selesai: {res.get('tag') or '?'}" if res.get("ok") else f"gagal: {res.get('error', '')[:160]}")
                feed.finish(act, {"ok": res.get("ok"), "error": res.get("error")})
                return self._json(res)
            if self.path == "/api/watchlist":
                return self._json({"ok": True, "rows": watch_set(str(body["pool"]), str(body.get("symbol") or ""), bool(body.get("on")))})
            if self.path == "/api/settings":
                if body.get("reset"):
                    settings.reset()
                else:
                    settings.save(load_config(overlay=False), body.get("changes") or {})
                self.reload_cfg()
                return self._json({"ok": True, "form": settings.form(self.cfg, load_config(overlay=False))})
            tw = node.trade_wallet()
            if not tw.get("ok"):
                return self._json({"ok": False, "error": "belum ada key: isi ELYSIUM_PRIVATE_KEY di elysium_terminal/.env"}, 400)
            wallet = tw["address"]
            store = _auto_store()

            # ---- auto rules -------------------------------------------------
            if self.path == "/api/auto/global":
                return self._json({"ok": True, "auto": {**store.view(), "global": store.set_global(body)}})
            if self.path == "/api/auto/rule":
                gid = str(body["id"])
                row = _find_row(wallet, gid)
                if row is None:
                    return self._json({"ok": False, "error": "posisi ini tidak ada di wallet trading (refresh portfolio)"}, 400)
                if body.get("merge"):
                    # one dropdown changed (TP, trailing, re-entry or flip): keep the rest of the rule as it is
                    keys = ("tp", "sl", "trailStart", "trailDrop", "beAt", "above", "below", "flip")
                    cur = store.view()["rules"].get(gid) or {}
                    keep = {k: cur.get(k) for k in keys if cur.get(k) is not None}
                    if cur.get("sl") is not None:
                        keep["sl"] = abs(cur["sl"])
                    body = {**keep, **{k: v for k, v in body.items() if k in keys}}
                    if cur.get("status") not in (None, "armed", "done", "failed"):
                        return self._json({"ok": False, "error": "rule ini lagi jalan atau nunggu dicek: tunggu / lanjutkan dulu"}, 400)
                store.set_rule(gid, body, row, time.time())
                return self._json({"ok": True, "auto": store.view()})
            if self.path == "/api/auto/resume":
                gid = str(body["id"])
                cur = store.view()["rules"].get(gid)
                if not cur:
                    return self._json({"ok": False, "error": "rule tidak ada"}, 400)
                if cur.get("status") == "running":
                    return self._json({"ok": False, "error": "masih jalan, tunggu selesai"}, 400)
                if body.get("remove"):
                    store.set_rule(gid, {}, None, time.time())
                else:
                    store.patch(gid, {"status": "armed", "msg": "dilanjutkan manual", "fails": 0, "outSince": None})
                return self._json({"ok": True, "auto": store.view()})

            # ---- trades -----------------------------------------------------
            if self.path == "/api/trade/tight-open":
                pool = str(body["pool"]).lower()
                usd = float(body["usd"])
                if not usd > 0:
                    return self._json({"ok": False, "error": "ukuran harus > 0"}, 400)
                row = _snapshot_row(pool) or {}
                quote_usd = row.get("quoteUsd") or (1.0 if row.get("quoteSymbol") == "USDC" else STATE["ix"].hype_usd())
                if not quote_usd:
                    return self._json({"ok": False, "error": "harga quote belum kebaca, coba lagi sebentar"}, 400)
                width = tight.sanitize_config({"widthPct": body.get("widthPct")}, {})["widthPct"]
                slip = auto.clean_global({"slippageBps": body.get("slippageBps")}, store.view()["global"])["slippageBps"]
                args = ["--mode", "open", "--pool", pool, "--usd", str(usd), "--quote-usd", str(quote_usd),
                        "--width", f"{width:g}", "--slippage-bps", str(slip)]
                res = run_trade("tight.mjs", args, wallet, 600, pool=pool, kind="open", symbol=body.get("symbol") or row.get("symbol"),
                                title=f"Buka tight {body.get('symbol') or row.get('symbol') or ''} ${usd:,.0f}")
                gid = _register(res, "tight", depositQuote=res.get("depositQuote"), widthPct=width, entry=_entry_snapshot(pool))
                res["id"] = gid
                rule = auto.clean_rule(body.get("rule") or {})
                if gid and not auto.is_empty(rule):
                    store.set_rule(gid, rule,
                                   {"pool": pool, "symbol": body.get("symbol") or row.get("symbol")}, time.time())
                    res["ruleArmed"] = True
                append("decisions.jsonl", {"ts": _now_iso(), "source": "tight", "pool": pool, "symbol": body.get("symbol"),
                                           "decision": "enter", "sizeUsd": usd, "widthPct": width, "id": gid,
                                           **{k: res.get(k) for k in ("ok", "error", "hash", "practice", "stage", "sent")}})
                return self._json(res)
            if self.path == "/api/trade/reenter":
                row = _find_row(wallet, str(body["id"]), force=True)
                if row is None:
                    return self._json({"ok": False, "error": "posisi tidak ketemu (refresh portfolio)"}, 400)
                res = do_reentry(row, wallet, cfg)
                if res.get("newId"):
                    store.move(row["id"], res["newId"], {"lastFire": time.time()})
                append("closes.jsonl", {"ts": _now_iso(), "source": "web", "id": row["id"], "pool": row["pool"], "symbol": row["symbol"],
                                        "ids": _ids(row), "rule": "reenter", "newId": res.get("newId"),
                                        **{k: res.get(k) for k in ("ok", "error", "step", "practice", "sent")}})
                return self._json(res)
            if self.path == "/api/trade/flip":
                row = _find_row(wallet, str(body["id"]), force=True)
                if row is None:
                    return self._json({"ok": False, "error": "posisi tidak ketemu (refresh portfolio)"}, 400)
                to = "bid" if row.get("kind") == "ask" else "ask"
                if row.get("hooked") or row.get("dynamicFee"):
                    return self._json({"ok": False, "error": "pool ber-hook / fee dinamis: flip tidak didukung"}, 400)
                res = do_flip(row, wallet, to)
                if res.get("newId"):
                    store.move(row["id"], res["newId"], {"lastFire": time.time(), "flipReady": None, "flipNotified": None})
                append("closes.jsonl", {"ts": _now_iso(), "source": "web", "id": row["id"], "pool": row["pool"], "symbol": row["symbol"],
                                        "ids": _ids(row), "rule": f"flip → {to}", "newId": res.get("newId"),
                                        **{k: res.get(k) for k in ("ok", "error", "step", "practice", "sent", "notReady")}})
                return self._json(res)
            if self.path == "/api/trade/closeswap":
                row = _find_row(wallet, str(body["id"]), force=True)
                if row is None:
                    return self._json({"ok": False, "error": "posisi tidak ketemu (refresh portfolio)"}, 400)
                res = do_exit(row, wallet, cfg)
                append("closes.jsonl", {"ts": _now_iso(), "source": "web", "id": row["id"], "pool": row["pool"], "symbol": row["symbol"],
                                        "ids": _ids(row), "rule": "close-swap",
                                        **{k: res.get(k) for k in ("ok", "error", "step", "practice")}})
                return self._json(res)
            if self.path == "/api/trade/open":
                pos = cfg["position"]
                usd = float(body["usd"])
                pool = str(body["pool"])
                args = node.ladder_args(pool, usd, int(body.get("slices") or pos["ladderSlices"]),
                                        float(body.get("top") if body.get("top") is not None else pos["rangeTopPct"]),
                                        float(body.get("bottom") or pos["rangeBottomPct"]), STATE["ix"].eth_usd())
                res = run_trade("open_ladder.mjs", args, wallet, pool=pool, kind="open", symbol=body.get("symbol"),
                                title=f"Buka ladder {body.get('symbol') or ''} ${usd:,.0f}")
                plan = res.get("plan") or {}
                res["id"] = _register(res, "ladder", depositQuote=plan.get("total"), entry=_entry_snapshot(pool))
                append("decisions.jsonl", {"ts": _now_iso(), "source": "web", "pool": body.get("pool"), "symbol": body.get("symbol"),
                                           "decision": "enter", "sizeUsd": usd, "override": bool(body.get("override")),
                                           "practice": res.get("practice"), "positions": res.get("positions"), "ok": res.get("ok"),
                                           "hash": res.get("hash"), "error": res.get("error"), "id": res.get("id")})
                return self._json(res)
            if self.path in ("/api/trade/close", "/api/trade/claim"):
                ids = [str(int(x)) for x in body["ids"]]
                claim = self.path.endswith("claim")
                pool = str(body.get("pool") or "")
                row = _find_row(wallet, str(body["id"])) if body.get("id") and not claim else None
                res = run_trade("close.mjs", ["--pool", pool, "--ids", ",".join(ids)] + (["--claim"] if claim else []), wallet, 300, pool=pool,
                                kind="claim" if claim else "close", symbol=body.get("symbol"),
                                title=f"{'Claim fee' if claim else 'Close'} {body.get('symbol') or ''}")
                if row is not None and sorted(ids) == sorted(str(p["tokenId"]) for p in row["positions"]):
                    _journal(row, res, "close", False)
                append("closes.jsonl", {"ts": _now_iso(), "source": "web", "id": body.get("id"), "pool": body.get("pool"), "symbol": body.get("symbol"),
                                        "ids": ids, "rule": "claim" if claim else (body.get("rule") or "close"),
                                        **{k: res.get(k) for k in ("ok", "error", "hash", "practice")}})
                return self._json(res)
            if self.path == "/api/trade/swap":
                tok = str(body.get("token") or "").strip().lower()
                t = _resolve_swap_token(wallet, cleanup_list(wallet), tok)
                if not t:
                    return self._json({"ok": False, "error": "token ini nggak ada saldo di wallet"}, 400)
                pct = max(1.0, min(100.0, float(body.get("pct") or 100)))
                slip = max(0.05, min(50.0, float(body.get("slippage") or cfg["trade"].get("slippagePct", 1))))
                args = ["--token", t["token"], "--to", "usdc", "--amount", "all" if pct >= 100 else f"{pct:g}%",
                        "--slippage", f"{slip:g}", "--maxloss", str(cfg["trade"]["maxLossPct"])]
                if t.get("pool"):
                    args += ["--pool", t["pool"]]
                if body.get("via") in ("auto", "kyber", "pool"):
                    args += ["--via", body["via"]]
                res = run_trade("swap.mjs", args, wallet, 300, pool=t.get("pool"), kind="swap", symbol=t.get("symbol"),
                                title=f"Swap {t.get('symbol') or t['token'][:8]} {pct:g}% → USDC")
                append("closes.jsonl", {"ts": _now_iso(), "source": "web", "rule": "swap", "token": t["token"],
                                        **{k: res.get(k) for k in ("ok", "error", "hash", "received", "practice")}})
                return self._json(res)
            if self.path == "/api/trade/cleanup":
                lst = cleanup_list(wallet)
                args = ["--tokens", json.dumps(lst), "--minusd", str(float(body.get("minusd") or 1)),
                        "--maxloss", str(float(body.get("maxloss") or cfg["trade"]["maxLossPct"]))]
                res = run_trade("cleanup.mjs", args, wallet, 900, kind="cleanup", title="Cleanup: jual sisa token")
                append("closes.jsonl", {"ts": _now_iso(), "source": "web", "rule": "cleanup", **{k: res.get(k) for k in ("ok", "error", "tokens", "practice")}})
                return self._json(res)
        except ClientGone:
            raise
        except (KeyError, ValueError) as exc:
            return self._json({"ok": False, "error": f"{exc}"}, 400)
        except Exception as exc:
            traceback.print_exc()
            return self._json({"ok": False, "error": str(exc)[:300]}, 502)
        return self._send(404, b"not found", "text/plain")


def serve(cfg: dict, host: str = "127.0.0.1", port: int = 8893) -> None:
    Handler.cfg = cfg
    feed.configure(DATA)
    ix = make_index(cfg)
    STATE["ix"], STATE["book"] = ix, pools.Book(ix, cfg)
    print("Index swap: baca chain (pertama kali ±15–30 detik buat 1 jam terakhir)…", flush=True)
    ix.start()
    threading.Thread(target=_auto_loop, args=(cfg,), daemon=True, name="auto").start()
    threading.Thread(target=_pool_loop, args=(cfg,), daemon=True, name="pool-refresh").start()
    srv = ThreadingHTTPServer((host, port), Handler)
    shown = "localhost" if host in ("127.0.0.1", "0.0.0.0") else host
    print(f"Elysium Terminal web → http://{shown}:{port}  (Ctrl+C buat stop)", flush=True)
    if VERSION:
        print(f"  versi {VERSION['commit']} ({VERSION['date']}, branch {VERSION['branch']})", flush=True)
    if host in ("127.0.0.1", "localhost", "::1"):
        print("  ⚠ --host 127.0.0.1: iPhone / MacBook NGGAK bisa buka. Jalanin tanpa --host (atau --host 0.0.0.0).", flush=True)
    else:
        print(f"  iPhone / MacBook: Tailscale nyala, buka http://<nama-mac-di-Tailscale>:{port} atau http://100.x.y.z:{port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        ix.save()
