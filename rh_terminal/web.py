"""RH Terminal, web version: Uniswap V4 pools on Robinhood Chain with the entry check, PING,
watchlist, ladder zap, and your wallet's ladders with exits, close, claim, re-entry and cleanup.

  python3 -m rh_terminal web                  # http://localhost:8892 (RH_WEB_PORT in .env)
  python3 -m rh_terminal web --host 0.0.0.0   # reachable over Tailscale (phone, MacBook)

Trading: the key in .env (RH_PRIVATE_KEY) or in RH Secrets (iCloud Scriptable) stays in the Node
executor; the browser only sees the address. Who may trade:
  * only this Mac and Tailscale devices reach the page at all (plain Wi-Fi: RH_WEB_ALLOW_LAN=true)
  * without RH_WEB_PIN: all of those trade, no PIN
  * with RH_WEB_PIN: this Mac without it, every other device with the PIN
Trade requests also need the X-RH-Trade header, which another website open in your browser
cannot add without a CORS preflight this server never answers.
RH_PRACTICE_MODE=true: every button only simulates (eth_call), nothing is sent.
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

from . import chain, filters, flip, node, pools, portfolio, reentry, settings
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
PF_TTL = 30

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
    out = [f"📡 RH TOP {len(ping)} USDG POOLS · {datetime.now():%H:%M}", f"filter: {data['ping'].get('filter', '')}", ""]
    for n, r in enumerate(ping, 1):
        c1 = (r.get("chg") or {}).get("1h")
        out += [f"{n}. {r['symbol']} · fee {r['lpFeePct']}% · {r['verdict']['level']}",
                f"   🧹 {(r['feePctDay'].get('1h') or 0):.1f}%/hari (1j) · 💰 fee 1j {_fmt_usd(r['fees'].get('1h'))} · 📊 TVL {_fmt_usd(r['tvlUsd'])}",
                f"   📌 mcap {_fmt_usd(r['mcapUsd'])} · ⏳ 1j {c1 if c1 is not None else '?'}% · ⏰ {r['ageHours'] or 0:.0f}j",
                f"   https://dexscreener.com/robinhood/{r['pool']}"]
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
               f"https://dexscreener.com/robinhood/{p}")


# -------------------------------------------------------------- portfolio ----
def portfolio_of(wallet: str, force: bool = False) -> dict:
    key = ("pf", wallet.lower())
    with _lock:
        hit = _cache.get(key)
        if hit and not force and time.time() - hit["t"] < PF_TTL:
            return hit["data"]
    cfg = Handler.cfg
    fl = flip_load()
    pf = portfolio.portfolio(wallet, cfg, DATA, STATE["book"], sides=fl["positions"])
    pf["autoExit"] = auto_load()
    pf["autoReentry"] = reentry_load()["pools"]
    pf["flip"] = fl["pools"]
    pf["tpChoices"] = TP_CHOICES
    pf["autoExitCheckMin"] = cfg["web"]["autoExitCheckMin"]
    with _lock:
        _cache[key] = {"t": time.time(), "data": pf}
    _seen_tokens([r["token"] for r in pf["rows"]], [r["pool"] for r in pf["rows"]])
    return pf


def _seen_tokens(tokens: list[str], pool_ids: list[str]) -> None:
    """Remember every token a ladder held (and its pool), so Cleanup can find leftovers later."""
    d = _jload("tokens_seen.json", {})
    for t, p in zip(tokens, pool_ids):
        d.setdefault(t, p)
    _jsave("tokens_seen.json", d)


# -------------------------------------------------------------- auto exit ----
# data/auto_exit.json: {pool: {"pct", "symbol", "armedAt", "status": armed|firing|done|failed, "msg", "pnlPct"}}
# While the web server runs, a thread checks armed ladders every web.autoExitCheckMin minutes (chain
# reads only). When the ladder's PnL % reaches the target it runs Close+swap (reenter.mjs, no reopen).
TP_CHOICES = (3, 5, 10, 20)
_auto_lock = threading.Lock()


def auto_load() -> dict:
    return _jload("auto_exit.json", {})


def auto_set(pool: str, symbol: str, pct: float | None) -> dict:
    with _auto_lock:
        d = auto_load()
        if not pct:
            d.pop(pool, None)
        else:
            d[pool] = {"pct": float(pct), "symbol": symbol, "armedAt": time.time(), "status": "armed"}
        _jsave("auto_exit.json", d)
        return d


def run_job(title: str, script: str, args: list[str], timeout: int) -> dict:
    """node.run as its own 📡 activity entry (kind auto), unless the caller is already inside a job."""
    if getattr(node._tls, "job", None) is not None:
        return node.run(script, args, timeout=timeout)
    job = node.job_start(title, "auto")
    with node.job_context(job):
        try:
            res = node.run(script, args, timeout=timeout)
        except Exception as exc:
            res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    node.job_finish(job, res)
    return res


SELL_TRIES = 6


def _retry_sells(cfg: dict, wallet: str) -> None:
    """A ladder the auto exit closed but whose token did not sell (pool too thin, price moved, RPC):
    try the sale again on every check, up to SELL_TRIES times, then leave it for Cleanup. (DLMM)"""
    with _auto_lock:
        todo = {k: v for k, v in auto_load().items() if v.get("status") == "selling" and v.get("leftover")}
    for pool, a in todo.items():
        left = a["leftover"]
        args = ["--pool", left.get("pool") or pool, "--amount", str(left["amount"]), "--cap-balance",
                "--maxloss", str(cfg["trade"]["maxLossPct"])]
        if practice_mode():
            args += ["--dry-run", "--owner", wallet]
        res = run_job(f"Auto jual sisa {a.get('symbol') or pool[:8]} ({int(a.get('sellTries') or 0) + 1}/{SELL_TRIES})", "swap.mjs", args, 300)
        tries = int(a.get("sellTries") or 0) + 1
        ok = bool(res.get("ok"))
        with _auto_lock:
            d = auto_load()
            if pool not in d:
                continue
            if ok and res.get("left") and int(res["left"]) > 0 and tries < SELL_TRIES:
                d[pool].update(leftover={**left, "amount": str(res["left"])}, sellTries=tries,
                               msg=f"closed, sebagian token kejual, sisa dicoba lagi ({tries}/{SELL_TRIES})")
            elif ok:
                got = "token dijual" if res.get("hash") else "token udah nggak ada di wallet"
                d[pool].update(status="done", msg=f"closed · {got} (percobaan {tries})", sellTries=tries)
            elif tries >= SELL_TRIES:
                d[pool].update(status="failed", sellTries=tries,
                               msg=f"closed, token gagal dijual {tries}x: {(res.get('error') or '')[:120]}. Pakai Cleanup.")
            else:
                d[pool].update(sellTries=tries, msg=f"closed, token belum kejual (coba {tries}/{SELL_TRIES}): {(res.get('error') or '')[:100]}")
            _jsave("auto_exit.json", d)
            status, msg = d[pool]["status"], d[pool]["msg"]
        if status != "selling":
            append("closes.jsonl", {"ts": _now_iso(), "source": "auto-exit-sell", "pool": pool, "symbol": a.get("symbol"),
                                    "tries": tries, **{k: res.get(k) for k in ("ok", "error", "hash", "practice")}})
            notify(f"{'✅' if status == 'done' else '❌'} AUTO EXIT {a.get('symbol')}: {msg}")


def auto_exit_once(cfg: dict, wallet: str, pf: dict | None = None) -> list[dict]:
    _retry_sells(cfg, wallet)
    with _auto_lock:
        armed = {k: v for k, v in auto_load().items() if v.get("status") == "armed"}
    if not armed:
        return []
    pf = pf or portfolio_of(wallet, force=True)
    lad = {r["pool"]: r for r in pf["rows"]}
    fired = []
    for pool, a in armed.items():
        g = lad.get(pool)
        with _auto_lock:
            d = auto_load()
            if pool not in d:
                continue
            if not g:
                d[pool].update(status="done", msg="posisi sudah nggak ada")
                _jsave("auto_exit.json", d)
                continue
            d[pool].update(pnlPct=g["pnlPct"], checkedAt=time.time())
            hit = g["pnlPct"] is not None and g["pnlPct"] >= a["pct"]
            if hit:
                d[pool]["status"] = "firing"
            _jsave("auto_exit.json", d)
        if not hit:
            continue
        ids = ",".join(str(p["tokenId"]) for p in g["positions"])
        notify(f"🎯 AUTO EXIT {g['symbol']}: PnL {g['pnlPct']:+.2f}% ≥ +{a['pct']:g}% → close + swap {len(g['positions'])} slice")
        args = ["--ids", ids, "--maxloss", str(cfg["trade"]["maxLossPct"])]
        if practice_mode():
            args += ["--dry-run", "--owner", wallet]
        res = run_job(f"Auto exit {g['symbol']} (TP +{a['pct']:g}%)", "reenter.mjs", args, 900)
        ok = bool(res.get("ok"))
        left = res.get("leftover")
        if ok:
            msg = "simulasi (practice mode)" if res.get("dryRun") else exit_summary(res)
        elif left:
            msg = f"closed, token belum kejual ({(res.get('saleError') or 'sebagian sisa')[:120]}): dicoba jual lagi tiap cek"
        else:
            msg = f"{exit_summary(res)} · gagal di {res.get('step') or '?'}: {res.get('error') or 'gagal'}"
        with _auto_lock:
            d = auto_load()
            if pool in d:
                d[pool].update(status="done" if ok else "selling" if left else "failed", msg=msg[:220], firedAt=time.time(),
                               **({"leftover": {k: str(v) for k, v in left.items()}, "sellTries": 0} if left else {}))
                _jsave("auto_exit.json", d)
        append("closes.jsonl", {"ts": _now_iso(), "source": "auto-exit", "pool": pool, "symbol": g["symbol"], "ids": ids,
                                "rule": f"takeProfit {a['pct']:g}%", "pnlPct": g["pnlPct"], "ok": ok, "error": res.get("error")})
        notify(f"{'✅' if ok else '❌'} AUTO EXIT {g['symbol']}: {msg}")
        fired.append({"pool": pool, "ok": ok, "msg": msg})
    return fired


def exit_summary(res: dict) -> str:
    """One line per step of a close+swap for Telegram / the ladder row: what was sold, what stayed."""
    parts = []
    for s in res.get("steps") or []:
        st = s.get("step") or s.get("label") or "tx"
        if s.get("skipped"):
            parts.append(f"{st}: dilewati ({s['skipped']})")
        elif s.get("failed"):
            parts.append(f"{st}: gagal ({s['failed'][:80]})")
        elif s.get("hash"):
            parts.append(f"{st} ✓" + (f" ({s['note']})" if s.get("note") else ""))
    return " · ".join(parts) or "closed"


def _pool_loop(cfg: dict) -> None:
    """Keep the pool table (and with it PING / blast to Telegram) fresh with no browser open."""
    time.sleep(90)                       # let the swap index read its first hour
    while True:
        try:
            pool_rows(force=True)
        except Exception as exc:
            print(f"[pools] {exc}", file=sys.stderr, flush=True)
        time.sleep(max(1, float(cfg["web"].get("refreshMin", 2))) * 60)


def auto_disarm(pool: str, why: str) -> None:
    """A re-entry or flip opened a new ladder in this pool: the old TP target no longer fits it."""
    with _auto_lock:
        d = auto_load()
        if d.get(pool, {}).get("status") == "armed":
            d[pool].update(status="done", msg=f"auto exit dimatiin: {why}", firedAt=time.time())
            _jsave("auto_exit.json", d)


# ------------------------------------------------- auto re-entry (per pool: off / on) ----
# data/auto_reentry.json: {"pools": {pool: {"symbol", "armedAt", "status": armed|firing|failed, "checks", "lastAt",
#                          "msg"}}, "history": [{"pool", "symbol", "at", "ok", "msg"}]}
def reentry_load() -> dict:
    d = _jload("auto_reentry.json", {})
    d.setdefault("pools", {})
    d.setdefault("history", [])
    return d


def reentry_set(pool: str, symbol: str, on: bool) -> dict:
    with _auto_lock:
        d = reentry_load()
        if on:
            d["pools"][pool] = {"symbol": symbol, "armedAt": time.time(), "status": "armed", "checks": 0, "msg": "nyala"}
        else:
            d["pools"].pop(pool, None)
        _jsave("auto_reentry.json", d)
        return d


def reentry_cfg(cfg: dict) -> dict:
    return {**reentry.DEFAULTS, **(cfg.get("autoReentry") or {})}


def entry_check(pool: str) -> list[str]:
    """The pool's failed entry gates right now (the same ENTRY CHECK as the pool table)."""
    rows = {r["pool"]: r for r in pool_rows().get("rows") or []}
    if pool not in rows:
        STATE["book"].add_pools([pool])
        rows = {r["pool"]: r for r in pool_rows(force=True).get("rows") or []}
    r = rows.get(pool)
    return (r["verdict"].get("gatesFailed") or []) if r else ["pool belum kebaca di tabel"]


def reentry_once(cfg: dict, wallet: str, pf: dict) -> list[dict]:
    """Re-open the armed ladders the price ran out of, upwards (reentry.py decides)."""
    with _auto_lock:
        armed = {k: v for k, v in reentry_load()["pools"].items() if v.get("status") == "armed"}
    if not armed:
        return []
    rc, now = reentry_cfg(cfg), time.time()
    rows = {r["pool"]: r for r in pf["rows"]}
    done = []
    for pool, a in armed.items():
        row = rows.get(pool)
        with _auto_lock:
            hist = [h for h in reentry_load()["history"] if h.get("pool") == pool and h.get("ok") and now - h.get("at", 0) < 86400]
        dec = reentry.evaluate(now, row, a, rc, len(hist), None)
        if dec.kind == "fire" and rc["respectEntryCheck"]:
            try:
                failed = entry_check(pool)
            except Exception as exc:
                failed = [f"entry check nggak kebaca ({str(exc)[:60]})"]
            dec = reentry.evaluate(now, row, a, rc, len(hist), failed)
        with _auto_lock:
            d = reentry_load()
            if pool not in d["pools"]:
                continue
            d["pools"][pool].update(checks=dec.checks, msg=dec.msg, checkedAt=now, **({"status": "firing"} if dec.kind == "fire" else {}))
            _jsave("auto_reentry.json", d)
        if dec.kind != "fire":
            continue
        pl = reentry.plan(row)
        sym = row["symbol"]
        notify(f"♻️ AUTO RE-ENTRY {sym}: {dec.msg} · {pl['slices']} slice sampai −{pl['bottom']:g}%")
        args = ["--ids", ",".join(str(p["tokenId"]) for p in row["positions"]), "--maxloss", str(cfg["trade"]["maxLossPct"]),
                "--reopen", "--slices", str(pl["slices"]), "--top", "0", "--bottom", str(pl["bottom"])]
        if practice_mode():
            args += ["--dry-run", "--owner", wallet]
        res = run_job(f"Auto re-entry {sym}", "reenter.mjs", args, 900)
        ok = bool(res.get("ok"))
        if ok and res.get("dryRun"):
            msg = f"simulasi (practice mode): {pl['slices']} slice sampai −{pl['bottom']:g}%"
        elif ok:
            msg = f"re-entry ✓ {pl['slices']} slice sampai −{pl['bottom']:g}%" + (f" · posisi #{', #'.join(res.get('positions') or [])}" if res.get("positions") else "")
        else:
            msg = f"{exit_summary(res)} · gagal di {res.get('step') or '?'}: {res.get('error') or 'gagal'}"
        with _auto_lock:
            d = reentry_load()
            if pool in d["pools"]:
                # stays armed after a success (it can follow the price up again); a failure turns it off
                d["pools"][pool].update(status="armed" if ok else "failed", lastAt=now, checks=0, msg=msg[:220])
            d["history"] = d["history"][-199:] + [{"pool": pool, "symbol": sym, "at": now, "ok": ok, "msg": msg[:220],
                                                   "practice": bool(res.get("dryRun"))}]
            _jsave("auto_reentry.json", d)
        if ok and not res.get("dryRun"):
            auto_disarm(pool, "auto re-entry buka ladder baru")
        append("closes.jsonl", {"ts": _now_iso(), "source": "auto-reentry", "pool": pool, "symbol": sym,
                                "ids": [p["tokenId"] for p in row["positions"]], "rule": "reentry above ladder",
                                **{k: res.get(k) for k in ("ok", "error", "step", "positions", "practice")}})
        notify(f"{'✅' if ok else '❌'} AUTO RE-ENTRY {sym}: {msg}")
        done.append({"pool": pool, "ok": ok, "msg": msg})
    return done


# ------------------------------------------------- flip (per pool: off / alert / auto) ----
# data/flip.json: {"pools": {pool: {"mode", "symbol", "armedAt", "crossedSince", "checks", "notified", "msg"}},
#                  "positions": {tokenId: {"pool", "side": "ask", "depositUsd"}}, "history": [...]}
def flip_load() -> dict:
    return flip.load(DATA / "flip.json")


def flip_set(pool: str, symbol: str, mode: str) -> dict:
    with _auto_lock:
        d = flip_load()
        if mode == "off":
            d["pools"].pop(pool, None)
        else:
            d["pools"][pool] = {"mode": mode, "symbol": symbol, "armedAt": time.time(), "msg": "nyala"}
        _jsave("flip.json", d)
        return d


def flip_cfg(cfg: dict) -> dict:
    return {**flip.DEFAULTS, **(cfg.get("flip") or {})}


def flip_run(cfg: dict, wallet: str, row: dict, to: str, source: str = "auto", force: bool = False) -> dict:
    """bid -> ask: flip.mjs (the token as a token-only ladder above the price).
    ask -> bid: a re-entry (close, sell what token is left, USDG ladder below the price, same depth)."""
    ids = [str(p["tokenId"]) for p in row["positions"]]
    depth = reentry.depth_pct(row["tickLower"], row["tickUpper"])
    if to == "ask":
        args = ["--ids", ",".join(ids), "--slices", str(len(ids)), "--bottom", str(depth)] + (["--force"] if force else [])
        script = "flip.mjs"
    else:
        args = ["--ids", ",".join(ids), "--maxloss", str(cfg["trade"]["maxLossPct"]), "--reopen",
                "--slices", str(len(ids)), "--top", "0", "--bottom", str(depth)]
        script = "reenter.mjs"
    if practice_mode():
        args += ["--dry-run", "--owner", wallet]
    res = run_job(f"Flip {row['symbol']} → {to}", script, args, 900)
    ok, now, sym = bool(res.get("ok")), time.time(), row["symbol"]
    new = res.get("positions") or []
    with _auto_lock:
        d = flip_load()
        if ok and not res.get("dryRun"):
            for i in ids:
                d["positions"].pop(i, None)
            if to == "ask" and new:
                # what went in at the flip, split like the ladder (1:2:...:n), so PnL starts from here
                total = (row.get("valueUsd") or 0) + (row.get("feesUsd") or 0)
                w = sum(range(1, len(new) + 1))
                for n, pid in enumerate(new, 1):
                    d["positions"][str(pid)] = {"pool": row["pool"], "side": "ask", "depositUsd": total * n / w, "at": now}
        if ok and res.get("dryRun"):
            msg = f"simulasi (practice mode): {row['side']} → {to}"
        elif ok:
            msg = f"{row['side']} → {to} ✓" + (f" · posisi #{', #'.join(new)}" if new else "")
        elif res.get("notReady"):
            msg = res.get("error") or "belum ketembus di chain"
        else:
            msg = f"{exit_summary(res)} · gagal di {res.get('step') or '?'}: {res.get('error') or 'gagal'}"
        if row["pool"] in d["pools"]:
            d["pools"][row["pool"]].update(msg=msg[:220], **({"errorAt": now} if not ok and not res.get("notReady") else {}),
                                           **({"done": True} if ok else {}))
        if not res.get("notReady"):
            d["history"] = d["history"][-199:] + [{"pool": row["pool"], "symbol": sym, "at": now, "to": to, "ok": ok,
                                                   "msg": msg[:220], "source": source, "practice": bool(res.get("dryRun"))}]
        _jsave("flip.json", d)
    if not res.get("notReady"):
        append("flips.jsonl", {"ts": _now_iso(), "source": source, "pool": row["pool"], "symbol": sym, "ids": ids, "to": to,
                               **{k: res.get(k) for k in ("ok", "error", "step", "positions", "practice")}})
        notify(f"{'🔁' if ok else '❌'} FLIP {sym}: {msg}")
    if ok and not res.get("dryRun"):
        auto_disarm(row["pool"], f"ladder di-flip ke {to}")
    with _lock:
        _cache.pop(("pf", wallet.lower()), None)
    return {**res, "msg": msg}


def flip_once(cfg: dict, wallet: str, pf: dict) -> list[dict]:
    """Update every armed pool's flip state; flip the due ones (auto) or send one alert (alert)."""
    with _auto_lock:
        armed = dict(flip_load()["pools"])
    if not armed:
        return []
    fc, now = flip_cfg(cfg), time.time()
    rows = {r["pool"]: r for r in pf["rows"]}
    due = []
    with _auto_lock:
        d = flip_load()
        for pool, st in d["pools"].items():
            row = rows.get(pool)
            if not row:
                st["msg"] = "nggak ada posisi di pool ini"
                continue
            dec = flip.evaluate(now, row, st, fc, flip.flips_24h(d, pool, now))
            if dec.kind == "wait":
                st.pop("done", None)
                st.pop("errorAt", None)
            stale = flip.check_stale_ask(now, row, st, fc)
            if stale and stale["notify"]:
                notify(f"🧊 {row['symbol']}: {stale['msg']}")
            st["msg"] = dec.msg if not st.get("done") else st.get("msg", dec.msg)
            st["ready"] = dec.kind == "flip"
            st["to"] = dec.to
            if dec.kind != "flip" or st.get("done"):
                continue
            if st["mode"] == "auto":
                if now - float(st.get("errorAt") or 0) >= 600:      # a failed flip waits 10 min
                    due.append((row, dec))
            elif not st.get("notified"):
                st["notified"] = True
                notify(f"🔁 FLIP SIAP {row['symbol']}: {dec.msg}. Tekan Flip di Portfolio RH Terminal.")
        _jsave("flip.json", d)
    out = []
    for row, dec in due:
        res = flip_run(cfg, wallet, row, dec.to, source="auto")
        out.append({"pool": row["pool"], "to": dec.to, "ok": bool(res.get("ok"))})
    return out


_dead_sent: dict = {}          # pool -> rules already sent ("dead", "fading"), cleared when the pool trades again
_dead_at = {"t": 0.0}


def dead_pool_alerts(pf: dict) -> list[str]:
    """Telegram once per episode when a pool under an open ladder goes quiet (the "fading" alert stays on the page)."""
    out = []
    live = set()
    for r in pf.get("rows") or []:
        live.add(r["pool"])
        now_rules = {e["rule"]: e["msg"] for e in r.get("events") or [] if e["rule"] == "dead"}   # "fading": page only
        sent = _dead_sent.setdefault(r["pool"], set())
        for rule, msg in now_rules.items():
            if rule not in sent:
                sent.add(rule)
                out.append(f"💤 {r['symbol']}: {msg} · ladder ${r['valueUsd'] or 0:,.0f}, PnL {r['pnlPct'] or 0:+.2f}%. "
                           "Pertimbangin Close+swap / pindah ke pool yang lagi aktif.")
        sent.intersection_update(now_rules)            # cleared rule: alert again next time it happens
    for pool in [p for p in _dead_sent if p not in live]:
        _dead_sent.pop(pool)
    return out


def _auto_loop(cfg: dict) -> None:
    while True:
        try:
            tw = node.trade_wallet()
            watch_dead = (cfg.get("exits") or {}).get("alertDeadPoolTelegram") and time.time() - _dead_at["t"] >= 300
            if tw.get("ok") and watch_dead and not (auto_load() or reentry_load()["pools"] or flip_load()["pools"]):
                _dead_at["t"] = time.time()
                for msg in dead_pool_alerts(portfolio_of(tw["address"], force=True)):
                    notify(msg)
            if tw.get("ok") and (auto_load() or reentry_load()["pools"] or flip_load()["pools"]):
                pf = portfolio_of(tw["address"], force=True)      # one chain read per check for all three
                if watch_dead:
                    _dead_at["t"] = time.time()
                    for msg in dead_pool_alerts(pf):
                        notify(msg)
                acted = {x["pool"] for x in auto_exit_once(cfg, tw["address"], pf)}
                left = lambda: {**pf, "rows": [r for r in pf["rows"] if r["pool"] not in acted]}   # one action per pool per check
                acted |= {x["pool"] for x in reentry_once(cfg, tw["address"], left())}
                flip_once(cfg, tw["address"], left())
        except Exception as exc:
            print(f"[auto] {exc}", file=sys.stderr, flush=True)
        time.sleep(max(1, float(cfg["web"].get("autoExitCheckMin", 2))) * 60)


# ---------------------------------------------------------------- cleanup ----
def cleanup_list(wallet: str) -> list[dict]:
    """Tokens this wallet's ladders have held, with a balance now, each with its deepest USDG/ETH pool."""
    seen = _jload("tokens_seen.json", {})
    toks = [t for t in seen if t not in (chain.USDG, chain.WETH, chain.ZERO)]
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
        out.append({"token": t, "symbol": (meta.get(t) or {}).get("symbol"), "pool": pool,
                    "valueUsd": raw / 10 ** dec * px if px else 0})
    return out


# ---------------------------------------------------------------- handler ----
_TAILSCALE = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))


def lan_allowed() -> bool:
    return os.environ.get("RH_WEB_ALLOW_LAN", "").strip().lower() in ("1", "true", "yes")


def is_allowed_address(addr: str) -> bool:
    """This Mac or a Tailscale device. Plain Wi-Fi / LAN only with RH_WEB_ALLOW_LAN=true; never public IPs."""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if ip.is_loopback or any(ip.version == n.version and ip in n for n in _TAILSCALE):
        return True
    return lan_allowed() and ip.is_private and not ip.is_global

_REFUSED_PAGE = ("RH Terminal cuma bisa dibuka dari Mac ini atau lewat Tailscale.\n"
                 "Nyalain Tailscale di device ini, lalu buka http://<nama-mac>:8892\n").encode()


def _trade_run(script: str, args: list[str], wallet: str, timeout: int = 600) -> dict:
    if practice_mode():
        args = args + ["--dry-run", "--owner", wallet]
    res = node.run(script, args, timeout=timeout)
    res["practice"] = practice_mode()
    with _lock:
        for k in [k for k in _cache if isinstance(k, tuple)]:
            _cache.pop(k, None)
    return res


TRADE_PATHS = ("/api/trade/open", "/api/trade/close", "/api/trade/claim", "/api/trade/reenter", "/api/trade/cleanup",
               "/api/trade/flip")


def trade_title(path: str, body: dict) -> str:
    sym = body.get("symbol") or (str(body.get("pool") or "")[:8] or "")
    if path == "/api/trade/open":
        return f"Buka ladder {sym} ${float(body.get('usd') or 0):,.0f}"
    if path == "/api/trade/reenter":
        return f"{'Re-entry' if body.get('reopen') else 'Close+swap'} {sym}"
    if path == "/api/trade/flip":
        return f"Flip {sym} → {body.get('to')}"
    return {"/api/trade/close": "Close", "/api/trade/claim": "Claim fee", "/api/trade/cleanup": "Cleanup wallet"}[path] + (f" {sym}" if sym else "")


def trade_exec(path: str, cfg: dict, body: dict, wallet: str) -> dict:
    """One trade from the page. Runs in the request, or in a background job the 📡 panel follows (async)."""
    if path == "/api/trade/flip":
        to = str(body.get("to") or "")
        if to not in ("ask", "bid"):
            return {"ok": False, "error": "to: ask | bid"}
        row = next((x for x in portfolio_of(wallet, force=True)["rows"] if x["pool"] == str(body["pool"])), None)
        if not row:
            return {"ok": False, "error": "ladder di pool ini nggak ketemu di wallet trading"}
        return flip_run(cfg, wallet, row, to, source="manual", force=bool(body.get("force")))
    if path == "/api/trade/open":
        pos = cfg["position"]
        usd = float(body["usd"])
        args = node.ladder_args(str(body["pool"]), usd, int(body.get("slices") or pos["ladderSlices"]),
                                float(body.get("top") if body.get("top") is not None else pos["rangeTopPct"]),
                                float(body.get("bottom") or pos["rangeBottomPct"]), STATE["ix"].eth_usd())
        res = _trade_run("open_ladder.mjs", args, wallet)
        append("decisions.jsonl", {"ts": _now_iso(), "source": "web", "pool": body.get("pool"), "symbol": body.get("symbol"),
                                   "decision": "enter", "sizeUsd": usd, "override": bool(body.get("override")),
                                   "practice": res.get("practice"), "positions": res.get("positions"), "ok": res.get("ok"),
                                   "hash": res.get("hash"), "error": res.get("error")})
        return res
    if path in ("/api/trade/close", "/api/trade/claim"):
        ids = [str(int(x)) for x in body["ids"]]
        claim = path.endswith("claim")
        res = _trade_run("close.mjs", ["--ids", ",".join(ids)] + (["--claim"] if claim else []), wallet, 300)
        append("closes.jsonl", {"ts": _now_iso(), "source": "web", "pool": body.get("pool"), "symbol": body.get("symbol"),
                                "ids": ids, "rule": "claim" if claim else (body.get("rule") or "close"),
                                **{k: res.get(k) for k in ("ok", "error", "hash", "practice")}})
        return res
    if path == "/api/trade/reenter":
        ids = [str(int(x)) for x in body["ids"]]
        pos = cfg["position"]
        args = ["--ids", ",".join(ids), "--maxloss", str(float(body.get("maxloss") or cfg["trade"]["maxLossPct"]))]
        if body.get("reopen"):
            args += ["--reopen", "--slices", str(int(body.get("slices") or len(ids))),
                     "--top", str(float(body.get("top") if body.get("top") is not None else pos["rangeTopPct"])),
                     "--bottom", str(abs(float(body.get("bottom") or pos["rangeBottomPct"])))]
        res = _trade_run("reenter.mjs", args, wallet, 900)
        append("closes.jsonl", {"ts": _now_iso(), "source": "web", "pool": body.get("pool"), "symbol": body.get("symbol"),
                                "ids": ids, "rule": "reenter" if body.get("reopen") else "close-swap",
                                **{k: res.get(k) for k in ("ok", "error", "step", "practice")}})
        return res
    if path == "/api/trade/cleanup":
        lst = cleanup_list(wallet)
        args = ["--tokens", json.dumps(lst), "--minusd", str(float(body.get("minusd") or 1)),
                "--maxloss", str(float(body.get("maxloss") or cfg["trade"]["maxLossPct"]))]
        res = _trade_run("cleanup.mjs", args, wallet, 900)
        append("closes.jsonl", {"ts": _now_iso(), "source": "web", "rule": "cleanup", **{k: res.get(k) for k in ("ok", "error", "tokens", "practice")}})
        return res
    return {"ok": False, "error": f"unknown {path}"}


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
        if self.headers.get("X-RH-Trade") != "1" or "application/json" not in (self.headers.get("Content-Type") or ""):
            return "missing trade header"
        # The Mac running the server never needs the PIN. Without RH_WEB_PIN, Tailscale devices
        # trade without one too; anything else never got past _refuse_outsider.
        if not self._is_allowed():
            return "cuma dari Mac ini atau Tailscale"
        if self._is_local():
            return None
        pin = os.environ.get("RH_WEB_PIN")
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
            if u.path == "/api/pools":
                return self._json(pool_rows(q.get("force") == "1"))
            if u.path == "/api/search":
                return self._json({"rows": STATE["book"].search(q.get("q", ""))})
            if u.path == "/api/portfolio":
                wallet = (q.get("wallet") or "").strip()
                if not (wallet.startswith("0x") and len(wallet) == 42):
                    return self._json({"error": "wallet address 0x… (42 karakter)"}, 400)
                return self._json(portfolio_of(wallet, q.get("force") == "1"))
            if u.path == "/api/prefs":
                return self._json(_jload("ui_prefs.json", {}))
            if u.path == "/api/watchlist":
                return self._json({"rows": watchlist()})
            if u.path == "/api/settings":
                return self._json({"form": settings.form(self.cfg, load_config(overlay=False)), "overlay": settings.load()})
            if u.path == "/api/job":
                j = node.job_get(q.get("id", ""))
                return self._json({"ok": bool(j), "job": j, **({} if j else {"error": "job nggak ketemu (server restart?)"})})
            if u.path == "/api/jobs":
                return self._json({"ok": True, "jobs": node.jobs_view()})
            if u.path == "/api/config":
                load_env(reload=True)                       # a key pasted into .env works without a restart
                tw = node.trade_wallet() if not node.ready() else {"ok": False}
                return self._json({"cfg": self.cfg, "version": VERSION, "executor": node.ready(), "index": STATE["book"].index_status(),
                                   "maxPositionUsd": filters.max_position_usd(self.cfg), "rpc": chain.STATS,
                                   "trade": {"enabled": bool(tw.get("ok")), "wallet": tw.get("address"),
                                             "error": None if tw.get("ok") or not node.key_configured() else tw.get("error"),
                                             "pin": bool(os.environ.get("RH_WEB_PIN")), "local": self._is_local(),
                                             "trusted": self._is_local() or (not os.environ.get("RH_WEB_PIN") and self._is_allowed()),
                                             "practice": practice_mode(),
                                             "envCheck": None if tw.get("ok") or not self._is_local() else env_report()},
                                   "wallet": os.environ.get("RH_WALLET")})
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
            if self.path == "/api/prefs":
                if self.headers.get("X-RH-Trade") != "1":
                    return self._json({"ok": False, "error": "missing header"}, 403)
                return self._json(prefs_set(body))
            if self.path == "/api/ladder/plan":
                pos = cfg["position"]
                args = node.ladder_args(str(body["pool"]), float(body["usd"]), int(body.get("slices") or pos["ladderSlices"]),
                                        float(body.get("top") if body.get("top") is not None else pos["rangeTopPct"]),
                                        float(body.get("bottom") or pos["rangeBottomPct"]), STATE["ix"].eth_usd())
                return self._json(node.run("open_ladder.mjs", args + ["--plan"], timeout=90))
            if self.path == "/api/decide":
                row = {"ts": _now_iso(), "source": "web", **{k: body.get(k) for k in
                       ("pool", "symbol", "decision", "decisionReason", "sizeUsd", "level", "gatesFailed", "flags")}}
                append("decisions.jsonl", row)
                return self._json({"ok": True})
            why = self._trade_refused(body)
            if why:
                return self._json({"ok": False, "error": why}, 403)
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
                return self._json({"ok": False, "error": "belum ada key: isi RH_PRIVATE_KEY di rh_terminal/.env (atau RH Secrets di iCloud)"}, 400)
            wallet = tw["address"]
            if self.path == "/api/autoexit":
                pct = body.get("pct")
                pct = float(pct) if pct not in (None, "", 0, "0", "off") else None
                if pct is not None and not 0.5 <= pct <= 500:
                    return self._json({"ok": False, "error": "target 0.5–500%"}, 400)
                return self._json({"ok": True, "autoExit": auto_set(str(body["pool"]), str(body.get("symbol") or ""), pct)})
            if self.path == "/api/autoreentry":
                return self._json({"ok": True, "autoReentry": reentry_set(str(body["pool"]), str(body.get("symbol") or ""),
                                                                          bool(body.get("on")))["pools"]})
            if self.path == "/api/flip":
                mode = str(body.get("mode") or "off")
                if mode not in flip.MODES:
                    return self._json({"ok": False, "error": f"mode: {flip.MODES}"}, 400)
                return self._json({"ok": True, "flip": flip_set(str(body["pool"]), str(body.get("symbol") or ""), mode)["pools"]})
            if self.path in TRADE_PATHS:
                title = trade_title(self.path, body)
                job = node.job_start(title)
                path = self.path
                if body.get("async"):
                    # a background job: the page follows its steps (/api/job) in the 📡 activity panel

                    def work():
                        with node.job_context(job):
                            try:
                                res = trade_exec(path, cfg, body, wallet)
                            except Exception as exc:
                                res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                            node.job_finish(job, res)
                    threading.Thread(target=work, daemon=True).start()
                    return self._json({"ok": True, "jobId": job["id"], "title": title})
                with node.job_context(job):
                    res = trade_exec(path, cfg, body, wallet)
                node.job_finish(job, res)
                return self._json(res)
        except ClientGone:
            raise
        except (KeyError, ValueError) as exc:
            return self._json({"ok": False, "error": f"{exc}"}, 400)
        except Exception as exc:
            traceback.print_exc()
            return self._json({"ok": False, "error": str(exc)[:300]}, 502)
        return self._send(404, b"not found", "text/plain")


def serve(cfg: dict, host: str = "127.0.0.1", port: int = 8892) -> None:
    Handler.cfg = cfg
    ix = make_index(cfg)
    STATE["ix"], STATE["book"] = ix, pools.Book(ix, cfg)
    print("Index swap: baca chain (pertama kali ±15–30 detik buat 1 jam terakhir)…", flush=True)
    ix.start()
    threading.Thread(target=_auto_loop, args=(cfg,), daemon=True, name="auto-exit").start()
    threading.Thread(target=_pool_loop, args=(cfg,), daemon=True, name="pool-refresh").start()
    srv = ThreadingHTTPServer((host, port), Handler)
    shown = "localhost" if host in ("127.0.0.1", "0.0.0.0") else host
    print(f"RH Terminal web → http://{shown}:{port}  (Ctrl+C buat stop)", flush=True)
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
