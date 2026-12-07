#!/usr/bin/env python3
"""Offline RPC & SQLite Query-Plan Benchmark Harness for rh_wallet_finder and elysium_wallet_finder.

Verifies:
  1. Unpriceable pools cost 0 archive RPC calls (pre-filtered to v_state=2).
  2. USD-quoted pools skip gas-token oracle subcalls.
  3. ETH/HYPE-quoted pools cache oracle reads per 600-block bucket in `eth_prices`.
  4. `value_open()` deduplicates `slot0` per unique pool.
  5. Launch/locker positions and unlabelled bots (PRICE_BOTS=0) cost 0 archive RPC calls.
  6. SQLite EXPLAIN QUERY PLAN uses indexes (no full table SCAN on events/positions/wallets).

Run: python3 ci/bench_wallet_finder.py
"""
import importlib
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_pkg(pkg_dir):
    """Import a wallet finder directory cleanly in isolation."""
    mod_names = ("chain", "config", "db", "indexer", "keccak", "metrics", "queries", "rpc", "scorer")
    for name in mod_names:
        sys.modules.pop(name, None)
    p = str(pkg_dir)
    if p in sys.path:
        sys.path.remove(p)
    sys.path.insert(0, p)
    return {name: importlib.import_module(name) for name in ("chain", "config", "db", "queries", "scorer")}


def _agg_calls(data):
    d = data[10:]
    off = int(d[:64], 16) * 2
    n = int(d[off:off + 64], 16)
    out = []
    for i in range(n):
        head = off + 64 + 64 * i
        el = off + 64 + int(d[head:head + 64], 16) * 2
        target = "0x" + d[el + 24:el + 64]
        cd_off = el + int(d[el + 128:el + 192], 16) * 2
        clen = int(d[cd_off:cd_off + 64], 16) * 2
        out.append((target, "0x" + d[cd_off + 64:cd_off + 64 + clen]))
    return out


def _agg_reply(C, items):
    parts = []
    for r in items:
        b = (r or "").removeprefix("0x")
        pad = b + "0" * (-len(b) % 64)
        parts.append(C.word(1 if r is not None else 0) + C.word(0x40) + C.word(len(b) // 2) + pad)
    pos, heads = 0x20 * len(parts), []
    for p in parts:
        heads.append(C.word(pos))
        pos += len(p) // 2
    return "0x" + C.word(0x20) + C.word(len(parts)) + "".join(heads) + "".join(parts)


class BenchRPC:
    def __init__(self, C, config, liq, sqrtp):
        self.C = C
        self.config = config
        self.liq = liq
        self.sqrtp = sqrtp
        self.calls = 0
        self.subcalls = 0
        self.oracle_subcalls = 0
        self.slot0_subcalls = 0

    def call(self, method, params):
        return self.batch([(method, params)])[0]

    def batch(self, calls, size=40):
        C = self.C
        out = []
        oracle_pools = set(self.config.ETH_USD_POOLS)
        for _, (tx, _) in calls:
            self.calls += 1
            subs = _agg_calls(tx["data"])
            self.subcalls += len(subs)
            res = []
            for target, cd in subs:
                sel = cd[2:10]
                if sel == C.SEL_GET_SLOT0:
                    pool = "0x" + cd[10:74]
                    self.slot0_subcalls += 1
                    if pool in oracle_pools:
                        self.oracle_subcalls += 1
                        # return valid price for oracle: 1 ETH/HYPE = $2000 (dec0=18, dec1=6)
                        # price1_per0 = (sqrtp/Q96)^2 * 10^(18-6) = 2000 => sqrtp = sqrt(2000 / 1e12) * Q96
                        import math
                        sp = int(math.sqrt(2000.0 / 1e12) * C.Q96)
                        res.append("0x" + C.word(sp) + C.word(0) + C.word(0) + C.word(500))
                    else:
                        res.append("0x" + C.word(self.sqrtp) + C.word(0) + C.word(0) + C.word(3000))
                elif hasattr(C, "SEL_V3_SLOT0") and sel == C.SEL_V3_SLOT0:
                    self.slot0_subcalls += 1
                    if target.lower() in oracle_pools:
                        self.oracle_subcalls += 1
                        import math
                        # USDC(6)/WHYPE(18): 1/per_usdc = 30 => per_usdc = 1/30
                        # price1_per0 = (sqrtp/Q96)^2 * 10^(6-18) = 1/30 => (sqrtp/Q96)^2 = 1e12/30
                        sp = int(math.sqrt(1e12 / 30.0) * C.Q96)
                        res.append("0x" + C.word(sp) + C.word(0) * 6)
                    else:
                        res.append("0x" + C.word(self.sqrtp) + C.word(0) * 6)
                elif sel == C.SEL_POSITION_INFO:
                    res.append("0x" + C.word(self.liq) + C.word(0) + C.word(0))
                elif sel == C.SEL_FEE_GROWTH_INSIDE:
                    res.append("0x" + C.word(0) + C.word(10 ** 6 * C.Q128 // self.liq + 1))
                else:
                    res.append("0x" + C.word(0))
            out.append(_agg_reply(C, res))
        return out


def bench_one(name, pkg_dir):
    mods = _load_pkg(pkg_dir)
    C, config, db, queries, S = mods["chain"], mods["config"], mods["db"], mods["queries"], mods["scorer"]
    is_elysium = (name == "elysium_wallet_finder")
    liq = 10 ** 12
    now = int(time.time())

    usd_pool = "0x" + "11" * 32
    eth_pool = "0x" + "22" * 32
    bad_pool = "0x" + "33" * 32
    tok_a, tok_b = "0x" + "aa" * 20, "0x" + "bb" * 20
    human = "0x" + "1a" * 20
    bot = "0x" + "2b" * 20
    launcher = getattr(config, "LOCKER", "0x" + "3c" * 20)

    with tempfile.TemporaryDirectory() as d:
        con = db.connect(Path(d) / "bench.db")
        con.execute("DELETE FROM labels")
        con.executemany(
            "INSERT INTO pools(id, c0, c1, fee, spacing, hooks) VALUES(?,?,?,3000,60,?)",
            [
                (usd_pool, tok_a, config.USDG, config.ZERO),
                (eth_pool, config.ZERO, tok_a, config.ZERO),
                (bad_pool, tok_a, tok_b, config.ZERO),
            ],
        )
        con.executemany(
            "INSERT INTO tokens(addr, symbol, decimals, supply) VALUES(?,?,?,?)",
            [
                (config.ZERO, "GAS", 18, None),
                (config.USDG, "USD", 6, 1e9),
                (tok_a, "TOKA", 6, 1e5),
                (tok_b, "TOKB", 6, 1e5),
            ],
        )
        for w in (human, bot, launcher):
            con.execute("INSERT INTO wallets(addr, first_seen, last_seen) VALUES(?,?,?)", (w, now - 86400 * 5, now))

        tid = 0
        # 1) 10 human USD-pool closed positions
        for i in range(10):
            tid += 1
            b0, b1 = 1000 + i * 20, 1010 + i * 20
            t0, t1 = now - 86400 + i * 3600, now - 86400 + i * 3600 + 1800
            con.execute(
                """INSERT INTO positions(token_id, owner, pool, tl, tu, open_block, open_ts, close_block, close_ts, minted)
                   VALUES(?,?,?,-600,600,?,?,?,?,1)""",
                (tid, human, usd_pool, b0, t0, b1, t1),
            )
            for b, sgn in ((b0, 1), (b1, -1)):
                con.execute(
                    """INSERT INTO events(block, log_index, tx, ts, token_id, pool, tl, tu, delta)
                       VALUES(?,?,?,?,?,?,-600,600,?)""",
                    (b, tid, "0x", t0, tid, usd_pool, str(sgn * liq)),
                )

        # 2) 6 human ETH/HYPE-pool closed positions inside the SAME 600-block bucket (blocks 2000..2110)
        for i in range(6):
            tid += 1
            b0, b1 = 2000 + i * 10, 2005 + i * 10
            t0, t1 = now - 43200 + i * 3600, now - 43200 + i * 3600 + 1800
            con.execute(
                """INSERT INTO positions(token_id, owner, pool, tl, tu, open_block, open_ts, close_block, close_ts, minted)
                   VALUES(?,?,?,-600,600,?,?,?,?,1)""",
                (tid, human, eth_pool, b0, t0, b1, t1),
            )
            for b, sgn in ((b0, 1), (b1, -1)):
                con.execute(
                    """INSERT INTO events(block, log_index, tx, ts, token_id, pool, tl, tu, delta)
                       VALUES(?,?,?,?,?,?,-600,600,?)""",
                    (b, tid, "0x", t0, tid, eth_pool, str(sgn * liq)),
                )

        # 3) 5 unpriceable pool positions
        bad_tids = []
        for i in range(5):
            tid += 1
            bad_tids.append(tid)
            con.execute(
                """INSERT INTO positions(token_id, owner, pool, tl, tu, open_block, open_ts, close_block, close_ts, minted)
                   VALUES(?,?,?,-600,600,?,?,?,?,1)""",
                (tid, human, bad_pool, 3000 + i * 10, now - 7200, 3005 + i * 10, now - 3600),
            )
            con.execute(
                """INSERT INTO events(block, log_index, tx, ts, token_id, pool, tl, tu, delta)
                   VALUES(?,?,?,?,?,?,-600,600,?)""",
                (3000 + i * 10, tid, "0x", now - 7200, tid, bad_pool, str(liq)),
            )

        # 4) 10 bot positions (hold = 10s < BOT_HOLD_S) -> should NOT be priced when PRICE_BOTS=0
        for i in range(10):
            tid += 1
            con.execute(
                """INSERT INTO positions(token_id, owner, pool, tl, tu, open_block, open_ts, close_block, close_ts, minted)
                   VALUES(?,?,?,-600,600,?,?,?,?,1)""",
                (tid, bot, usd_pool, 4000 + i * 10, now - 3600 + i * 60, 4001 + i * 10, now - 3590 + i * 60),
            )
            con.execute(
                """INSERT INTO events(block, log_index, tx, ts, token_id, pool, tl, tu, delta)
                   VALUES(?,?,?,?,?,?,-600,600,?)""",
                (4000 + i * 10, tid, "0x", now - 3600, tid, usd_pool, str(liq)),
            )

        # 5) 5 launch positions -> should NOT be priced
        for i in range(5):
            tid += 1
            con.execute(
                """INSERT INTO positions(token_id, owner, pool, tl, tu, open_block, open_ts, close_block, close_ts, minted, launch)
                   VALUES(?,?,?,-600,600,?,?,?,?,1,1)""",
                (tid, launcher, usd_pool, 5000 + i * 10, now - 7200, 5005 + i * 10, now - 3600),
            )
            con.execute(
                """INSERT INTO events(block, log_index, tx, ts, token_id, pool, tl, tu, delta)
                   VALUES(?,?,?,?,?,?,-600,600,?)""",
                (5000 + i * 10, tid, "0x", now - 7200, tid, usd_pool, str(liq)),
            )

        # 6) 10 open positions in the SAME USD pool -> value_open should make only 1 slot0 subcall
        open_tids = []
        for i in range(10):
            tid += 1
            open_tids.append(tid)
            con.execute(
                """INSERT INTO positions(token_id, owner, pool, tl, tu, open_block, open_ts, minted)
                   VALUES(?,?,?,-600,600,?,?,1)""",
                (tid, human, usd_pool, 6000 + i, now - 600),
            )

        con.commit()
        rpc = BenchRPC(C, config, liq, C.Q96)
        cfg = dict(config.DEFAULTS)
        sc = S.Scorer(con, rpc, cfg, log=lambda *a: None)

        # Check 1: unpriceable positions cost 0 RPC calls
        c0 = rpc.calls
        sc.value_events(bad_tids)
        assert rpc.calls == c0, f"{name}: unpriceable pools spent {rpc.calls - c0} RPC calls"

        # Check 2: USD pool events spend 0 oracle subcalls
        o0 = rpc.oracle_subcalls
        sc.value_events(list(range(1, 11)))
        assert rpc.oracle_subcalls == o0, f"{name}: USD pool spent {rpc.oracle_subcalls - o0} oracle subcalls"

        # Check 3: ETH/HYPE pool events in same bucket cache oracle after first call
        sc.value_events(list(range(11, 14)))  # populates bucket 3 (blocks 2000..2025)
        o_before = rpc.oracle_subcalls
        sc.value_events(list(range(14, 17)))  # reuses cached bucket 3 -> 0 oracle subcalls!
        assert rpc.oracle_subcalls == o_before, f"{name}: ETH bucket cache missed ({rpc.oracle_subcalls - o_before} extra)"

        # Check 4: value_open deduplicates slot0 across 10 positions in same pool (1 slot0, 0 oracle)
        s0_before, o_before = rpc.slot0_subcalls, rpc.oracle_subcalls
        sc.value_open(open_tids)
        assert rpc.slot0_subcalls - s0_before == 1, f"{name}: value_open made {rpc.slot0_subcalls - s0_before} slot0 calls for 1 pool"
        assert rpc.oracle_subcalls == o_before, f"{name}: USD value_open made oracle calls"

        # Check 5: Scorer.run() skips unlabelled bots & launch positions
        con.commit()
        sc.run()
        bot_priced = con.execute("SELECT COUNT(*) FROM positions WHERE owner=? AND valued=1", (bot,)).fetchone()[0]
        launch_priced = con.execute("SELECT COUNT(*) FROM positions WHERE owner=? AND valued=1", (launcher,)).fetchone()[0]
        assert bot_priced == 0, f"{name}: bot positions were priced ({bot_priced})"
        assert launch_priced == 0, f"{name}: launch positions were priced ({launch_priced})"

        # Check 6: EXPLAIN QUERY PLAN verifies index usage on hot queries
        pk_col = "pos_key" if is_elysium else "token_id"
        hot_queries = {
            "events_unpriced": (f"SELECT block FROM events WHERE {pk_col} = ? AND v_state = 0", ("v4:1" if is_elysium else 1,)),
            "positions_owner_window": ("SELECT pool FROM positions WHERE owner = ? AND minted = 1 AND close_ts >= ?", (human, now - 86400)),
            "positions_by_pool": ("SELECT owner FROM positions WHERE pool = ?", (usd_pool,)),
            "wallets_scored": ("SELECT addr FROM wallets WHERE score >= ?", (50,)),
            "wallets_active": ("SELECT addr FROM wallets WHERE last_seen >= ?", (now - 86400,)),
        }
        plans = {}
        for qname, (sql, params) in hot_queries.items():
            plan = [r[3] for r in con.execute(f"EXPLAIN QUERY PLAN {sql}", params)]
            plans[qname] = plan
            assert any("USING" in line and "INDEX" in line for line in plan), f"{name}: {qname} did not use index: {plan}"

        st = queries.db_stats(con)
        con.close()
        return {
            "program": name,
            "rpc_calls": rpc.calls,
            "rpc_subcalls": rpc.subcalls,
            "oracle_subcalls": rpc.oracle_subcalls,
            "eth_cache_buckets": st["tables"]["eth_prices_buckets"],
            "indexes": len(st["indexes"]),
            "query_plans_indexed": len(plans),
            "ok": True,
        }


def main():
    t0 = time.time()
    results = [
        bench_one("rh_wallet_finder", ROOT / "rh_wallet_finder"),
        bench_one("elysium_wallet_finder", ROOT / "elysium_wallet_finder"),
    ]
    print(json.dumps({"elapsed_s": round(time.time() - t0, 3), "results": results}, indent=2))


if __name__ == "__main__":
    main()
