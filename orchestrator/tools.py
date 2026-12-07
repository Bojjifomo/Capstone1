"""The tools in use, wrapped so one Claude agent can drive them:

  - RH Wallet Finder   (LP wallet data + analysis, rh_wallet_finder/)
  - RH Smart LP Finder (per-pool rankings, read through the Wallet Finder's import)
  - Web showcase       (the Vercel page fed by snapshots, rh_wallet_finder/web/)

Each Tool says how risky it is:
  read   runs straight away (reads the database or a README)
  write  asks first: it spends RPC quota, changes the database or uploads to the web

Tools run the existing CLI (rh_wallet_finder/finder.py) as a subprocess, so the agent
sees what you would see in the terminal and nothing here duplicates its logic.
"""
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
RH_DIR = ROOT / "rh_wallet_finder"
ELY_DIR = ROOT / "elysium_wallet_finder"
MAX_OUTPUT = 30_000
EVM_RE = re.compile(r"0x[0-9a-fA-F]{40}")
SELECT_RE = re.compile(r"^\s*(select|with)\b", re.I)
DOCS = {"overview": ROOT / "TOOLS.md", "rh_wallet_finder": RH_DIR / "README.md",
        "elysium_wallet_finder": ELY_DIR / "README.md"}


class ToolError(Exception):
    """A bad input: goes back to Claude as an is_error tool result."""


@dataclass
class Tool:
    name: str
    description: str
    properties: dict
    run: Callable[[dict], str]
    risk: str = "read"
    required: list = field(default_factory=list)

    def schema(self):
        return {"name": self.name, "description": self.description,
                "input_schema": {"type": "object", "properties": self.properties,
                                 "required": self.required, "additionalProperties": False}}


def _clip(text):
    if len(text) <= MAX_OUTPUT:
        return text
    return text[:MAX_OUTPUT] + f"\n… [cut: {len(text) - MAX_OUTPUT:,} more characters]"


def _finder(directory, *argv, stdin=None, timeout=300):
    env = {**os.environ, "NO_COLOR": "1", "TERM": "dumb", "PYTHONUNBUFFERED": "1"}
    try:
        p = subprocess.run([sys.executable, "finder.py", *argv], cwd=directory, input=stdin, capture_output=True,
                           text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired as e:
        return _clip(f"[stopped after {timeout}s]\n{e.stdout if isinstance(e.stdout, str) else ''}")
    out = p.stdout + (f"\n[stderr]\n{p.stderr}" if p.stderr.strip() else "")
    return _clip((out.strip() or "(no output)") + (f"\n[exit code {p.returncode}]" if p.returncode else ""))


def _rh(*argv, stdin=None, timeout=300):
    return _finder(RH_DIR, *argv, stdin=stdin, timeout=timeout)


def _ely(*argv, stdin=None, timeout=300):
    return _finder(ELY_DIR, *argv, stdin=stdin, timeout=timeout)


def _evm(addr):
    addr = (addr or "").strip()
    if not EVM_RE.fullmatch(addr):
        raise ToolError(f"not an EVM wallet address (0x + 40 hex): {addr!r}")
    return addr.lower()


def _int(v, lo, hi, name):
    try:
        v = int(v)
    except (TypeError, ValueError):
        raise ToolError(f"{name} must be a whole number")
    if not lo <= v <= hi:
        raise ToolError(f"{name} must be between {lo} and {hi}")
    return str(v)


def _select_only(sql):
    sql = (sql or "").strip().rstrip(";").strip()
    if not SELECT_RE.match(sql) or ";" in sql:
        raise ToolError("only one SELECT (or WITH … SELECT) statement is allowed")
    return sql


def _db_path(chain):
    if chain == "elysium":
        return Path(os.environ.get("ELYWF_DB") or ELY_DIR / "data" / "wallets.db")
    return Path(os.environ.get("RHWF_DB") or RH_DIR / "data" / "wallets.db")


def _ro_sql(chain, i):
    sql = _select_only(i.get("sql"))
    limit = int(_int(i.get("limit", 200), 1, 1000, "limit"))
    path = _db_path(chain)
    if not path.exists():
        return f"No {chain} database yet: start the Wallet Finder (finder.py) and let it sync first."
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    try:
        con.execute("PRAGMA query_only=1")
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description or []]
        rows = cur.fetchmany(limit + 1)
    except sqlite3.Error as e:
        raise ToolError(f"SQLite: {e}")
    finally:
        con.close()
    out = json.dumps([dict(zip(cols, r)) for r in rows[:limit]], default=str)
    return _clip(out + ("\n[more rows: raise limit or narrow the query]" if len(rows) > limit else ""))


# ── wallet data + analysis ──────────────────────────────────────────────────────────

def rh_status(_):
    return _rh("status")


def rh_db_stats(_):
    return _rh("db-stats")


def _top_argv(i):
    argv = ["top", "--json", "-n", _int(i.get("n", 20), 1, 200, "n")]
    if i.get("kind"):
        argv += ["--kind", i["kind"]]
    if i.get("real"):
        argv.append("--real")
    if i.get("last_24h"):
        argv.append("--1d")
    if i.get("copyable"):
        argv.append("--copyable")
    if i.get("min_size"):
        argv += ["--min-size", _num(i["min_size"], "min_size")]
    if i.get("min_win"):
        argv += ["--min-win", _num(i["min_win"], "min_win")]
    pool = (i.get("pool") or "").strip()
    if pool:
        if not re.fullmatch(r"(0x[0-9a-fA-F]{40,64}|[A-Za-z0-9._-]{1,24})", pool):
            raise ToolError("pool must be a pool address/id or token symbol")
        argv += ["--pool", pool]
    return argv


def rh_top(i):
    return _rh(*_top_argv(i))


def rh_wallet(i):
    argv = ["check", _evm(i.get("wallet")), "--json", "--positions", _int(i.get("positions", 30), 0, 300, "positions")]
    if i.get("real"):
        argv.append("--real")
    return _rh(*argv)


def rh_lpagent(i):
    return _rh("check", _evm(i.get("wallet")), timeout=120)


def rh_twin(i):
    return _rh("twin", _evm(i.get("wallet")), "-n", _int(i.get("n", 15), 1, 100, "n"))


def rh_pool_results(i):
    argv = ["pool-results", "--json", "-n", _int(i.get("n", 15), 1, 100, "n"),
            "--days", _int(i.get("days", 7), 1, 90, "days"),
            "--min-positions", _int(i.get("min_positions", 10), 1, 1000, "min_positions"),
            "--min-wallets", _int(i.get("min_wallets", 3), 1, 100, "min_wallets")]
    if i.get("sort"):
        argv += ["--sort", i["sort"]]
    return _rh(*argv)


def rh_compare(i):
    rows = (i.get("rows") or "").strip()
    if not rows:
        raise ToolError("paste the RH Discovery rows in `rows`")
    return _rh("compare", "-", stdin=rows)


def rh_sql(i):
    return _ro_sql("rh", i)


def elysium_status(_):
    return _ely("status")


def elysium_db_stats(_):
    return _ely("db-stats")


def elysium_top(i):
    return _ely(*_top_argv(i))


def elysium_wallet(i):
    argv = ["check", _evm(i.get("wallet")), "--json", "--positions", _int(i.get("positions", 30), 0, 300, "positions")]
    if i.get("real"):
        argv.append("--real")
    return _ely(*argv)


def elysium_early(i):
    return _ely("early", "--hours", _num(i.get("hours", 24), "hours"), "-n", _int(i.get("n", 30), 1, 200, "n"))


def elysium_alerts(i):
    argv = ["alerts", "--hours", _num(i.get("hours", 6), "hours"), "-n", _int(i.get("n", 10), 1, 50, "n")]
    if i.get("real"):
        argv.append("--real")
    return _ely(*argv)


def elysium_sql(i):
    return _ro_sql("elysium", i)


def copy_backtest(i):
    """0-RPC copy-trade backtest over priced closed positions in wallets.db."""
    chain = (i.get("chain") or "rh").lower()
    if chain not in ("rh", "elysium"):
        raise ToolError("chain must be 'rh' or 'elysium'")
    wallet = _evm(i.get("wallet"))
    capital = float(_num(i.get("capital_usd", 1000), "capital_usd"))
    if capital <= 0:
        raise ToolError("capital_usd must be > 0")
    slip_pct = float(_num(i.get("slippage_pct", 1.0), "slippage_pct"))
    days = int(_int(i.get("days", 30), 1, 365, "days"))
    path = _db_path(chain)
    if not path.exists():
        return f"No {chain} database yet: start the Wallet Finder first."
    import time
    since = time.time() - days * 86400
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    try:
        con.execute("PRAGMA query_only=1")
        rows = con.execute(
            """SELECT pool, open_block, open_ts, close_ts, dep_usd, fee_usd, pnl_usd, cost_usd, tok_out_usd
               FROM positions
               WHERE owner = ? AND valued = 1 AND IFNULL(launch, 0) = 0
                 AND close_ts IS NOT NULL AND close_ts >= ? AND dep_usd > 0
               ORDER BY close_ts ASC""",
            (wallet, since),
        ).fetchall()
    finally:
        con.close()
    if not rows:
        return json.dumps({"chain": chain, "wallet": wallet, "days": days, "trades": 0,
                           "note": "No priced closed positions in this window."})
    # Group legs opened in the same (pool, open_block) as one trade
    trades = {}
    for pool, ob, ots, cts, dep, fee, pnl, cost, tok_out in rows:
        t = trades.setdefault((pool, ob), {"open_ts": ots, "close_ts": cts, "dep": 0.0, "fee": 0.0,
                                           "pnl": 0.0, "cost": 0.0, "tok_out": 0.0, "legs": 0})
        t["close_ts"] = max(t["close_ts"], cts)
        t["dep"] += dep or 0.0
        t["fee"] += fee or 0.0
        t["pnl"] += pnl or 0.0
        t["cost"] += cost or 0.0
        t["tok_out"] += tok_out or 0.0
        t["legs"] += 1
    ordered = sorted(trades.values(), key=lambda x: x["close_ts"])
    cum = peak = max_dd = total_fees = 0.0
    wins = losses = 0
    for t in ordered:
        scale = capital / t["dep"]
        extra_slip = t["tok_out"] * (slip_pct / 100.0)
        sim_pnl = (t["pnl"] - extra_slip) * scale
        total_fees += t["fee"] * scale
        cum += sim_pnl
        if cum > peak:
            peak = cum
        elif peak - cum > max_dd:
            max_dd = peak - cum
        if sim_pnl > 0.0005 * capital:
            wins += 1
        elif sim_pnl < -0.0005 * capital:
            losses += 1
    decided = wins + losses
    return json.dumps({
        "chain": chain,
        "wallet": wallet,
        "days": days,
        "capital_per_trade_usd": capital,
        "slippage_pct": slip_pct,
        "trades": len(ordered),
        "positions": len(rows),
        "sim_net_pnl_usd": round(cum, 2),
        "sim_roi_pct": round(cum / capital * 100.0, 2),
        "sim_fees_usd": round(total_fees, 2),
        "sim_max_dd_pct": round(-max_dd / capital * 100.0, 2),
        "win_rate_pct": round(wins / decided * 100.0, 1) if decided else None,
        "wins": wins,
        "losses": losses,
    }, indent=2)


def rh_sync(i):
    return _rh("sync", "--segments", _int(i.get("segments", 3), 1, 50, "segments"), timeout=1800)


def rh_score(_):
    return _rh("score", timeout=1800)


def rh_import(i):
    text = (i.get("text") or "").strip()
    if not EVM_RE.search(text):
        raise ToolError("no 0x… wallet address in `text`")
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write(text)
    try:
        return _rh("import", f.name)
    finally:
        os.unlink(f.name)


def _num(v, name):
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise ToolError(f"{name} must be a number")
    if v < 0:
        raise ToolError(f"{name} can't be negative")
    return str(v)


def rh_pools(i):
    argv = ["pools", "--json", "-n", _int(i.get("n", 20), 1, 200, "n"),
            "--min-mcap", _num(i.get("min_mcap", 500_000), "min_mcap"),
            "--min-tvl", _num(i.get("min_tvl", 5_000), "min_tvl"),
            "--min-vol-1h", _num(i.get("min_vol_1h", 0), "min_vol_1h")]
    sort = i.get("sort", "blend")
    if sort not in ("blend", "1h", "24h", "pace", "tvl", "vol1h", "vol24h"):
        raise ToolError("sort must be blend, 1h, 24h, pace, tvl, vol1h or vol24h")
    argv += ["--sort", sort]
    quote = (i.get("quote") or "").strip()
    if quote:
        if not re.fullmatch(r"[A-Za-z0-9]{1,12}", quote):
            raise ToolError("quote is a token symbol, e.g. USDG or WETH")
        argv += ["--quote", quote]
    if i.get("fresh"):
        argv.append("--fresh")
    return _rh(*argv, timeout=300)


# ── RH Smart LP Finder ──────────────────────────────────────────────────────────────

def slf_summary(i):
    return _rh("smart-lp", "-n", _int(i.get("n", 30), 1, 200, "n"))


def slf_import(_):
    return _rh("import-smart-lp", timeout=300)


# ── web showcase ────────────────────────────────────────────────────────────────────

def web_check(_):
    return _rh("web-check", timeout=60)


def web_publish(_):
    return _rh("publish", timeout=180)


# ── docs ────────────────────────────────────────────────────────────────────────────

def read_docs(i):
    path = DOCS.get(i.get("topic"))
    if not path:
        raise ToolError(f"topic must be one of {', '.join(DOCS)}")
    return _clip(path.read_text()) if path.exists() else f"{path.name} not found"


# ── registry ────────────────────────────────────────────────────────────────────────

B = {"type": "boolean"}
N = {"type": "integer"}
WALLET = {"type": "string", "description": "EVM wallet, 0x + 40 hex"}


def all_tools():
    return [
        Tool("read_docs", "Read a README: overview (TOOLS.md, what each tool is and how they connect) or "
             "rh_wallet_finder (every column definition, setting, the RPC budget and the known limits).",
             {"topic": {"type": "string", "enum": list(DOCS)}}, read_docs, required=["topic"]),

        Tool("rh_status", "Wallet Finder state as JSON: wallets discovered/scored, multiday vs degen counts, "
             "synced_at / scored_at (unix), price queue, rpc_today vs rpc_cap, whether RPC, LP Agent key and "
             "the web publish link are set, Smart LP Finder link, last publish.", {}, rh_status),
        Tool("rh_db_stats", "Robinhood wallets.db health: size, table row counts, pricing breakdown (v_state/valued), "
             "cached eth_prices buckets, launch count, and indexes.", {}, rh_db_stats),
        Tool("rh_top", "Top Uniswap V4 LP wallets on Robinhood Chain as JSON rows, ranked by score (0-100) within "
             "their class. Key fields: addr, score, verdict, kind, net (realized PnL 30d USD), roi, win, dd (max "
             "drawdown %), trades, duration (median hold, seconds), copy, style, worth (net worth), roi_nw, "
             "label, starred, slf (best Smart LP Finder placing).",
             {"kind": {"type": "string", "enum": ["multiday", "degen"],
                       "description": "one player class; leave out for both mixed"},
              "n": N, "real": {**B, "description": "Real PnL: minus the cost of selling the returned tokens"},
              "last_24h": {**B, "description": "only positions closed in the last 24 hours"},
              "copyable": {**B, "description": "only human-pace copyable wallets (✓)"},
              "min_size": {"type": "number", "description": "min median trade size, USD"},
              "min_win": {"type": "number", "description": "min win rate %"},
              "pool": {"type": "string", "description": "filter to wallets active in this pool id or token symbol"}}, rh_top),
        Tool("rh_wallet", "One wallet from the database: metrics, label/notes, Smart LP Finder placings, latest "
             "positions (pair, range, deposit/withdraw/fee/now USD, PnL). No external calls.",
             {"wallet": WALLET, "positions": N, "real": B}, rh_wallet, required=["wallet"]),
        Tool("rh_lpagent", "The same wallet checked against LP Agent's own API (needs LPAGENT_API_KEY) to "
             "cross-check our figures.", {"wallet": WALLET}, rh_lpagent, required=["wallet"]),
        Tool("rh_twin", "Wallets whose LP style (hold time, range width, size, ladders, pace) is closest to this "
             "one, with similarity 0-1.", {"wallet": WALLET, "n": N}, rh_twin, required=["wallet"]),
        Tool("rh_pool_results", "What LPs actually earned and kept per pool (our priced positions closed in the "
             "last `days`; rh_pools is the market-wide fee rate right now). Per pool: fee_apr (fees "
             "÷ capital-days × 365, %), net_apr (same with PnL incl. price moves/IL), fee_per_1k ($ fee per $1,000 per "
             "day), fees, pnl, positions, wallets, win %, earning (% of positions that earned any fee), hold_h "
             "(median), range_pct (median range width), top_share (% of fees one wallet took), mcap, fee_tier, and "
             "the top 3 wallets there with our score. High fee_apr with low net_apr = fees eaten by IL.",
             {"days": N, "sort": {"type": "string", "enum": ["fee_apr", "net_apr", "fees", "pnl", "wallets"]},
              "n": N, "min_positions": N, "min_wallets": N}, rh_pool_results),
        Tool("rh_compare", "Compare rows the user copied from RH Discovery with our figures (✓ within tolerance, "
             "✗ off, and why a wallet isn't ranked).", {"rows": {"type": "string", "description": "pasted table"}},
             rh_compare, required=["rows"]),
        Tool("rh_sql", "Read-only SELECT on the Wallet Finder SQLite DB, for questions the other tools don't "
             "answer. Tables: wallets(addr, score, data JSON, eth_bal, usd_bal, first_seen, last_seen), "
             "positions(token_id, owner, pool, tl, tu, open_ts, close_ts, dep_usd, wd_usd, fee_usd, now_usd, "
             "pnl_usd, …), events, transfers, pools(id, c0, c1, fee), tokens(addr, symbol), eth_prices(bucket, price_usd), "
             "labels(addr, label, notes, starred, source, ref), slf_ranks(addr, pool, rank, total, pnl_usd, pnl_pct, "
             "deposited_usd, positions, computed_at), meta(k, v). Times are unix seconds.",
             {"sql": {"type": "string"}, "limit": N}, rh_sql, required=["sql"]),
        Tool("rh_sync", "Load more chain history (eth_getLogs) for a few segments. Spends RPC quota; the app's "
             "background worker normally does this on its own.", {"segments": N}, rh_sync, risk="write"),
        Tool("rh_score", "Price queued positions (archive eth_call) and re-rank. Spends RPC quota, takes minutes.",
             {}, rh_score, risk="write"),
        Tool("rh_import", "Star wallets into the Watchlist: one per line, text after the address becomes the label.",
             {"text": {"type": "string"}}, rh_import, risk="write", required=["text"]),

        Tool("elysium_status", "Elysium Wallet Finder state as JSON: wallets, positions, HYPE price, price queue, RPC usage.",
             {}, elysium_status),
        Tool("elysium_db_stats", "Elysium wallets.db health: size, table row counts, pricing breakdown, cached eth_prices buckets, launch count, and indexes.",
             {}, elysium_db_stats),
        Tool("elysium_top", "Top LP wallets on Elysium Chain (Uniswap v4 + v3) as JSON rows.",
             {"kind": {"type": "string", "enum": ["multiday", "degen"]}, "n": N, "real": B, "last_24h": B,
              "copyable": B, "min_size": {"type": "number"}, "min_win": {"type": "number"},
              "pool": {"type": "string"}}, elysium_top),
        Tool("elysium_wallet", "One wallet from the Elysium wallets.db: metrics, label, latest positions.",
             {"wallet": WALLET, "positions": N, "real": B}, elysium_wallet, required=["wallet"]),
        Tool("elysium_early", "Wallets that LP'd an ElysiumPad launch pool inside the early window, as JSON.",
             {"hours": {"type": "number"}, "n": N}, elysium_early),
        Tool("elysium_alerts", "Elysium JSON brief: HYPE price, recent early LPs, top of each board.",
             {"hours": {"type": "number"}, "n": N, "real": B}, elysium_alerts),
        Tool("elysium_sql", "Read-only SELECT on the Elysium Wallet Finder SQLite DB.",
             {"sql": {"type": "string"}, "limit": N}, elysium_sql, required=["sql"]),

        Tool("copy_backtest", "0-RPC copy-trade backtest over priced closed positions in wallets.db (rh or elysium): "
             "simulates copying a wallet with fixed capital per trade + slippage.",
             {"chain": {"type": "string", "enum": ["rh", "elysium"]}, "wallet": WALLET,
              "capital_usd": {"type": "number"}, "slippage_pct": {"type": "number"}, "days": N},
             copy_backtest, required=["wallet"]),

        Tool("rh_pools", "Pools on Robinhood Chain (every DEX GeckoTerminal lists) that pay LPs the most fee per $ "
             "of liquidity right now, as JSON. Fee tier read on chain (V4 dynamic-fee pools: median fee of the last "
             "hour's swaps). Per row: pair, dex, fee_pct, fee_src, tvl, mcap (token side; FDV if no mcap), vol_1h, "
             "vol_24h, per1k_1h / per1k_24h ($ earned per $1k of liquidity in that window), apr_1h, apr_24h, pace "
             "(1h volume vs its 24h hourly average), blend (geometric mean of the two APRs), chg_1h/chg_24h (price "
             "%, IL risk), traders_24h, flags, gt / dexscreener links. Defaults: mcap ≥ $500k, TVL ≥ $5k. A scan "
             "takes ~1 min (free API rate limit) and is reused for 5 min.",
             {"sort": {"type": "string", "enum": ["blend", "1h", "24h", "pace", "tvl", "vol1h", "vol24h"]},
              "min_mcap": N, "min_tvl": N, "min_vol_1h": N, "n": N,
              "quote": {"type": "string", "description": "only pairs with this token symbol, e.g. USDG or WETH"},
              "fresh": {**B, "description": "scan again even if the last scan is under 5 minutes old"}}, rh_pools),

        Tool("slf_summary", "RH Smart LP Finder as seen from the Wallet Finder: whether its folder/DB is found, its "
             "server link, pools it scanned (pair, wallets ranked, computed_at), saved wallets, and the best "
             "placings (rank/total in a pool, pnl_usd) next to our own score (our_score, null = not ranked by us).",
             {"n": N}, slf_summary),
        Tool("slf_import", "Pull Smart LP Finder's saved wallets and pool rankings in now (normally every sync).",
             {}, slf_import, risk="write"),

        Tool("web_check", "Web showcase health: the snapshot the Vercel site serves now (generated, age_min, "
             "wallets, status) next to the last publish from this machine (or its error).", {}, web_check),
        Tool("web_publish", "Upload the board snapshot to the web showcase now (one Blob write).", {}, web_publish,
             risk="write"),
    ]
