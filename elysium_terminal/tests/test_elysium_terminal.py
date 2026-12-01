"""Offline tests: no network. python3 -m unittest elysium_terminal.tests.test_elysium_terminal"""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from elysium_terminal import activity, chain, filters, pools, portfolio, settings, web
from elysium_terminal import cli

CFG = json.loads((Path(__file__).resolve().parents[1] / "config.json").read_text())
LIB = (Path(__file__).resolve().parents[1] / "executor" / "lib.mjs").read_text()


def row(**kw):
    r = {"lpFeePct": 1.0, "ageHours": 30, "tvlUsd": 50_000, "mcapUsd": 2_000_000, "feePctDay": {"1h": 10, "24h": 8},
         "chg": {"1h": 2, "6h": -3}, "txns": {"h1": {"buys": 10, "sells": 10}, "h24": {"buys": 100, "sells": 100}},
         "vol": {"1h": 40_000, "24h": 1_000_000}, "fees": {"1h": 160, "24h": 4000}, "hooks": chain.ZERO,
         "symbol": "BOX", "token": "0x" + "b0" * 20}
    r.update(kw)
    return r


class Selectors(unittest.TestCase):
    def test_known_selectors(self):
        self.assertEqual(chain.SEL["tryAggregate"], "bce38bd7")
        self.assertEqual(chain.SEL["getSlot0"], "c815641c")
        self.assertEqual(chain.SEL["getFeeGrowthInside"], "53e9c1fb")
        self.assertEqual(chain.SEL["getPositionInfo"], "dacf1d2f")
        self.assertEqual(chain.SEL["poolKeys"], "86b6be7d")
        self.assertEqual(chain.SEL["collect"], "fc6f7865")
        self.assertEqual(chain.SEL["positions"], "99fbab88")
        self.assertEqual(chain.SEL["slot0"], "3850c7bd")
        self.assertEqual(chain.SEL["getPool"], "1698ee82")
        self.assertEqual(chain.TOPIC["v4Swap"], "0x40e9cecb9f5f1f1c5b9c97dec2917b7ee92e57ba5563708daca94dd84ad7112f")
        self.assertEqual(chain.TOPIC["v3Swap"], "0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67")
        self.assertEqual(chain.TOPIC["v3PoolCreated"], "0x783cca1c0412dd0d695e784568c96da2e9c22ff989357a2e8b1d9b2b4e6b7118")
        self.assertEqual(chain.TOPIC["v4Init"], "0xdd466e674ea557f56295e2d0218a125ea4b4f0f6f3307b95f85e6110838d6438")

    def test_executor_addresses_match(self):
        low = LIB.lower()
        for addr in (chain.USDC, chain.WHYPE, chain.V4_POOL_MANAGER, chain.V4_POSITION_MANAGER, chain.V4_STATE_VIEW,
                     chain.V4_UNIVERSAL_ROUTER, chain.ES_V3_FACTORY, chain.ES_V3_NPM, chain.ES_V3_ROUTER,
                     chain.UNI_V3_FACTORY, chain.UNI_V3_NPM, chain.PERMIT2):
            self.assertIn(addr[2:], low)


class Fees(unittest.TestCase):
    def test_v4_protocol_cut(self):
        self.assertEqual(activity.lp_fee_v4(125, 25 | (25 << 12), True), 100)
        self.assertAlmostEqual(activity.lp_fee_v4(4698, 700 | (700 << 12), False), 4000, delta=1)
        self.assertEqual(activity.lp_fee_v4(10000, 0, True), 10000)

    def test_v3_protocol_divisor(self):
        self.assertEqual(activity.lp_fee_v3(10000, 0, True), 10000)
        # feeProtocol 4 on token0 means the protocol takes 1/4
        self.assertEqual(activity.lp_fee_v3(10000, 4, True), 7500)
        self.assertEqual(activity.lp_fee_v3(10000, 4 << 4, False), 7500)
        self.assertEqual(activity.lp_fee_v3(10000, 4, False), 10000)


class ChainMath(unittest.TestCase):
    def test_quote_side(self):
        tok = "0x" + "ab" * 20
        self.assertEqual(chain.quote_side({"currency0": chain.ZERO, "currency1": tok}), 0)
        self.assertEqual(chain.quote_side({"currency0": tok, "currency1": chain.USDC}), 1)
        self.assertEqual(chain.quote_side({"currency0": chain.ZERO, "currency1": chain.USDC}), 1)
        self.assertEqual(chain.quote_side({"currency0": chain.WHYPE, "currency1": tok}), 0)
        self.assertIsNone(chain.quote_side({"currency0": tok, "currency1": "0x" + "cd" * 20}))

    def test_price_orientation(self):
        raw = 75 * 10 ** 6 / 10 ** 18
        sqrt = int(raw ** 0.5 * 2 ** 96)
        self.assertAlmostEqual(chain.price_of(sqrt, 18, 6), 75, delta=0.01)

    def test_v3_create2_matches_live_pool(self):
        # USDC/WHYPE 1% on ElysiumSwap. getPool returned this address on 9 Nov 2026.
        pool = chain.v3_pool_address(chain.ES_V3_FACTORY, chain.USDC, chain.WHYPE, 10000)
        self.assertEqual(pool, chain.REFERENCE_HYPE_POOL)

    def test_v4_pool_id(self):
        pid = chain.pool_id(chain.ZERO, "0x" + "ab" * 20, 10000, 200, chain.ZERO)
        self.assertEqual(len(pid), 66)
        self.assertTrue(pid.startswith("0x"))

    def test_decode_slot0(self):
        w = lambda v: format(v % (1 << 256), "064x")
        s0 = chain.decode_slot0_v4("0x" + w(1 << 96) + w(-100) + w(25) + w(3000))
        self.assertEqual((s0["tick"], s0["lpFee"]), (-100, 3000))
        v3 = "0x" + w(1 << 96) + w(200) + w(0) + w(1) + w(1) + w(4) + w(1)
        d = chain.decode_slot0_v3(v3)
        self.assertEqual((d["tick"], d["feeProtocol"]), (200, 4))


class Ladder(unittest.TestCase):
    def test_full_range_deposit_is_unknown(self):
        # A full-range NFT is not a quote-only ladder. The formula would print a nonsense PnL.
        self.assertIsNone(portfolio.ladder_deposit_usd(10 ** 18, -887200, 887200, 1, 6, 1.0))
        narrow = portfolio.ladder_deposit_usd(10 ** 12, -302000, -300000, 1, 6, 1.0)
        self.assertIsNotNone(narrow)
        self.assertGreater(narrow, 0)

    def test_single_sided_round_trip(self):
        for side, (lo, hi) in ((0, (300000, 302000)), (1, (-302000, -300000))):
            sa, sb = 1.0001 ** (lo / 2), 1.0001 ** (hi / 2)
            amt = 300e6
            L = amt / (1 / sa - 1 / sb) if side == 0 else amt / (sb - sa)
            self.assertAlmostEqual(portfolio.single_sided_quote(int(L), lo, hi, side), amt, delta=amt * 1e-6)


class Verdict(unittest.TestCase):
    def ev(self, r):
        return filters.evaluate(r, CFG, time.time())

    def test_open(self):
        self.assertEqual(self.ev(row())["level"], "OPEN")

    def test_zero_fee_skips(self):
        self.assertEqual(self.ev(row(lpFeePct=0))["level"], "SKIP")

    def test_honeypot_skips(self):
        self.assertEqual(self.ev(row(lpFeePct=95))["level"], "SKIP")

    def test_young_pool_waits(self):
        self.assertEqual(self.ev(row(ageHours=0.2))["level"], "WAIT")

    def test_hook_is_careful(self):
        v = self.ev(row(hooks="0x" + "11" * 20))
        self.assertEqual(v["level"], "CAREFUL")
        self.assertTrue(any("hook" in f for f in v["flags"]))


    def test_fee_gate_uses_24h_fees_over_tvl_paced_for_young_pools(self):
        self.assertEqual(self.ev(row(fees={"24h": 500}))["level"], "WAIT")       # 1%/day < 2%
        young = row(ageHours=6, fees={"24h": 300})                                 # 300 in 6 h = 2.4%/day
        self.assertNotIn("feePace", " ".join(self.ev(young)["gatesFailed"]))

    def test_pump_in_the_last_hour_waits_for_a_dip(self):
        v = self.ev(row(chg={"1h": 9, "6h": 0}))
        self.assertEqual(v["level"], "WAIT")
        self.assertTrue(any(g.startswith("pump1h") for g in v["gatesFailed"]))
        self.assertEqual(self.ev(row(chg={"1h": 4, "6h": 0}))["level"], "OPEN")

    def test_young_pool_and_volume_band_flag(self):
        self.assertTrue(any("pool muda" in f for f in self.ev(row(ageHours=3))["flags"]))
        self.assertTrue(any("vol/mcap" in f for f in self.ev(row(vol={"1h": 0, "24h": 10_000}))["flags"]))   # 0.005x
        self.assertTrue(any("vol/mcap" in f for f in self.ev(row(vol={"1h": 0, "24h": 9_000_000}))["flags"]))  # 4.5x

    def test_dlmm_preset_is_stricter(self):
        dlmm = settings.apply(json.loads(json.dumps(CFG)), {"filterPreset": "dlmm"})
        self.assertEqual(dlmm["flags"]["volMcapBand"], [0.3, 3])
        self.assertEqual(dlmm["ping"]["minMcapUsd"], 400000)
        v = filters.evaluate(row(vol={"1h": 0, "24h": 200_000}), dlmm, time.time())   # 0.1x: fine for elysium, not dlmm
        self.assertEqual((self.ev(row(vol={"1h": 0, "24h": 200_000}))["level"], v["level"]), ("OPEN", "CAREFUL"))


class QuoteUniverse(unittest.TestCase):
    TOK = "0x" + "cd" * 20

    def test_usdc_only_by_default(self):
        cfg = json.loads(json.dumps(CFG))
        self.assertEqual(pools.quote_mode(cfg), "USDC")
        usdc = {"currency0": chain.USDC, "currency1": self.TOK}
        hype = {"currency0": chain.ZERO, "currency1": self.TOK}
        whype = {"currency0": chain.WHYPE, "currency1": self.TOK}
        usdc_whype = {"currency0": chain.USDC, "currency1": chain.WHYPE}     # USDC outranks WHYPE: a USDC pool
        self.assertEqual([pools.quote_ok(k, cfg) for k in (usdc, hype, whype, usdc_whype)], [True, False, False, True])
        cfg["universe"]["quotes"] = "USDC+HYPE"
        self.assertEqual([pools.quote_ok(k, cfg) for k in (usdc, hype, whype)], [True, True, True])
        self.assertFalse(pools.quote_ok({"currency0": self.TOK, "currency1": "0x" + "ef" * 20}, cfg))

    def test_an_old_list_of_quotes_keeps_every_pool(self):
        self.assertEqual(pools.quote_mode({"universe": {"quotes": ["USDC", "HYPE", "WHYPE"]}}), "USDC+HYPE")

    def test_the_setting_is_in_the_form(self):
        self.assertIn("universe.quotes", settings.KEYS)


class Clones(unittest.TestCase):
    def test_the_oldest_contract_is_the_original(self):
        rows = [row(token="0x" + "a1" * 20, ageHours=200), row(token="0x" + "a2" * 20, ageHours=5),
                row(token="0x" + "a3" * 20, symbol="OTHER")]
        pools.mark_clones(rows)
        self.assertIsNone(rows[0]["clone"])
        self.assertEqual(rows[1]["clone"]["original"], "0x" + "a1" * 20)
        self.assertIsNone(rows[2]["clone"])
        v = filters.evaluate(rows[1], CFG, time.time())
        self.assertEqual(v["level"], "CAREFUL")


class Ping(unittest.TestCase):
    def _row(self, sym, token, fee1h, vol24=1_000_000, clone=None):
        r = row(symbol=sym, token=token, pool="0x" + token[2:6] * 16, feePctDay={"1h": fee1h, "24h": 8},
                vol={"1h": 0, "24h": vol24}, fees={"1h": 50, "24h": 4000}, quoteSymbol="USDC", dex="v4")
        r["clone"] = clone
        r["verdict"] = {"level": "OPEN"}
        return r

    def test_one_pool_per_symbol_no_clones_and_a_volume_floor(self):
        book = pools.Book.__new__(pools.Book)
        book.cfg, book.prev_ping, book.ping_new = json.loads(json.dumps(CFG)), None, []
        rows = [self._row("AAA", "0x" + "11" * 20, 30), self._row("AAA", "0x" + "12" * 20, 20),
                self._row("BBB", "0x" + "13" * 20, 25, clone={"others": 1, "original": None}),
                self._row("CCC", "0x" + "14" * 20, 15, vol24=5_000), self._row("DDD", "0x" + "15" * 20, 10)]
        got = [x["symbol"] for x in book.ping(rows)["rows"]]
        self.assertEqual(got, ["AAA", "DDD"])

    def test_blast_card(self):
        r = self._row("AAA", "0x" + "11" * 20, 30)
        r.update(lpFeePct=1.0, tvlUsd=50_000, mcapUsd=2_000_000, ageHours=30, feePace24h=8.0, volMcap24h=0.5)
        txt = web.blast_text({"rows": [r], "ping": {"rows": [{"pool": r["pool"]}], "filter": "x"}})
        self.assertIn("ELYSIUM TOP 1", txt)
        self.assertIn("dexscreener.com/elysium/" + r["pool"], txt)


class Access(unittest.TestCase):
    def test_only_this_mac_and_tailscale(self):
        with mock.patch.dict(os.environ, {"ELYSIUM_WEB_ALLOW_LAN": ""}):
            for a in ("127.0.0.1", "::1", "100.101.2.3", "::ffff:100.64.0.9", "fd7a:115c:a1e0::1"):
                self.assertTrue(web.is_allowed_address(a), a)
            for a in ("192.168.1.20", "10.0.0.5", "8.8.8.8", "nonsense"):
                self.assertFalse(web.is_allowed_address(a), a)
        with mock.patch.dict(os.environ, {"ELYSIUM_WEB_ALLOW_LAN": "true"}):
            self.assertTrue(web.is_allowed_address("192.168.1.20"))
            self.assertFalse(web.is_allowed_address("8.8.8.8"))


class Leftovers(unittest.TestCase):
    """A close that went through with the token unsold: queued, retried, then left for Cleanup."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = [mock.patch.object(web, "DATA", Path(self.tmp.name)), mock.patch.object(web, "notify", lambda *_: None),
                  mock.patch.object(web, "append", lambda *_: None)]
        for x in self.p:
            x.start()
        self.cfg = {"trade": {"maxLossPct": 5}}

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.tmp.cleanup()

    def _queue(self):
        res = {"ok": False, "sent": True, "leftover": {"pool": "0xpool", "token": "0xtok", "amount": "1000"}, "saleError": "too thin"}
        return web.queue_leftover(res, {"symbol": "KNTQ"})

    def test_close_without_sale_counts_as_done_and_is_retried(self):
        res = {"ok": False, "sent": True, "leftover": {"pool": "0xpool", "token": "0xtok", "amount": "1000"}}
        with mock.patch.object(web, "run_trade", return_value=res):
            out = web.do_exit({"pool": "0xpool", "positions": [{"tokenId": 7}], "symbol": "KNTQ"}, "0xw", self.cfg)
        self.assertTrue(out["ok"])
        self.assertEqual(web.leftovers()["0xpool|0xtok"]["status"], "selling")

    def test_partial_then_sold(self):
        self.assertTrue(self._queue())
        with mock.patch.object(web, "run_trade", return_value={"ok": True, "hash": "0x1", "left": "400"}):
            web.retry_sells(self.cfg, "0xw")
        e = web.leftovers()["0xpool|0xtok"]
        self.assertEqual((e["status"], e["amount"], e["tries"]), ("selling", "400", 1))
        with mock.patch.object(web, "run_trade", return_value={"ok": True, "hash": "0x2", "left": "0"}) as m:
            web.retry_sells(self.cfg, "0xw")
        self.assertIn("400", m.call_args[0][1])
        self.assertEqual(web.leftovers()["0xpool|0xtok"]["status"], "done")

    def test_gives_up_after_six_tries(self):
        self._queue()
        with mock.patch.object(web, "run_trade", return_value={"ok": False, "error": "would revert"}) as m:
            for _ in range(8):
                web.retry_sells(self.cfg, "0xw")
        self.assertEqual(m.call_count, web.SELL_TRIES)
        self.assertEqual(web.leftovers()["0xpool|0xtok"]["status"], "failed")

    def test_practice_does_not_queue(self):
        self.assertFalse(web.queue_leftover({"dryRun": True, "leftover": {"pool": "p", "token": "t", "amount": "5"}}, {}))


class Practice(unittest.TestCase):
    def test_defaults_on(self):
        saved = os.environ.pop("ELYSIUM_PRACTICE_MODE", None)
        try:
            self.assertTrue(cli.practice_mode())
            os.environ["ELYSIUM_PRACTICE_MODE"] = "false"
            self.assertFalse(cli.practice_mode())
            os.environ["ELYSIUM_PRACTICE_MODE"] = "true"
            self.assertTrue(cli.practice_mode())
        finally:
            if saved is None:
                os.environ.pop("ELYSIUM_PRACTICE_MODE", None)
            else:
                os.environ["ELYSIUM_PRACTICE_MODE"] = saved

    def test_report_never_prints_the_key(self):
        secret = "ab" * 32
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / ".env"
            env.write_text(f"ELYSIUM_PRIVATE_KEY=0x{secret}\nELYSIUM_PRACTICE_MODE=true\n")
            with mock.patch.object(cli, "env_files", return_value=(env,)):
                text = "\n".join(cli.env_report())
        self.assertNotIn(secret, text)
        self.assertIn("format kelihatan benar", text)


class SwapIndex(unittest.TestCase):
    def test_poll_keeps_quote_pools(self):
        w = lambda v: format(v % (1 << 256), "064x")
        tok = "0x" + "11" * 20
        v4 = "0x" + "22" * 32
        other = "0x" + "33" * 32
        v4key = {"dex": "v4", "venue": "uniswap-v4", "currency0": tok, "currency1": chain.USDC,
                 "fee": 10000, "tickSpacing": 200, "hooks": chain.ZERO}
        pool = "0x" + "44" * 20
        created = {"topics": [chain.TOPIC["v3PoolCreated"], "0x" + tok[2:].rjust(64, "0"),
                              "0x" + chain.WHYPE[2:].rjust(64, "0"), "0x" + w(10000)],
                   "data": "0x" + w(200) + "0x" + pool[2:].rjust(64, "0") if False else "0x" + w(200) + pool[2:].rjust(64, "0"),
                   "blockNumber": hex(10)}

        def v4log(pid, a0, a1, fee, blk):
            return {"topics": [chain.TOPIC["v4Swap"], pid, "0x" + "0" * 64], "blockNumber": hex(blk), "address": chain.V4_POOL_MANAGER,
                    "data": "0x" + w(a0) + w(a1) + w(1 << 96) + w(10 ** 12) + w(-100) + w(fee)}

        def v3log(addr, a0, a1, blk):
            return {"topics": [chain.TOPIC["v3Swap"], "0x" + "0" * 64, "0x" + "0" * 64], "address": addr, "blockNumber": hex(blk),
                    "data": "0x" + w(a0) + w(a1) + w(1 << 96) + w(10 ** 12) + w(100)}

        logs_v4 = [v4log(v4, 5 * 10 ** 18, -200 * 10 ** 6, 10000, 990), v4log(other, 1, -1, 3000, 991)]
        logs_v3 = [v3log(pool, -10 ** 18, 2 * 10 ** 18, 992)]

        def get_logs(address, topics, start, end, chunk=2000, pause=0.0):
            top = topics[0]
            if top == chain.TOPIC["v3PoolCreated"]:
                if address == chain.ES_V3_FACTORY:
                    return [created]
                return []
            if top == chain.TOPIC["v4Swap"]:
                return logs_v4
            if top == chain.TOPIC["v3Swap"]:
                return logs_v3
            return []

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(chain, "block_number", return_value=1000), \
                mock.patch.object(chain, "block_time", side_effect=lambda b: int(time.time()) - (1000 - int(b))), \
                mock.patch.object(chain, "hype_usd_from_slot", return_value=75.0), \
                mock.patch.object(chain, "get_logs", side_effect=get_logs), \
                mock.patch.object(chain, "pool_keys", side_effect=lambda ids: {i: v4key if i == v4 else None for i in ids}), \
                mock.patch.object(chain, "v4_keys_from_init", return_value=({}, {other})), \
                mock.patch.object(chain, "slot0s_v4", return_value={v4: {"protocolFee": 0, "lpFee": 10000}}), \
                mock.patch.object(chain, "slot0s_v3", return_value={pool: {"feeProtocol": 0}}):
            ix = activity.Index(Path(d), backfill_hours=0.05)
            n = ix.poll()
            self.assertGreaterEqual(n, 2)
            rows = {r["pool"]: r for r in ix.rows()}
            self.assertIn(v4, rows)
            self.assertIn(pool, rows)
            self.assertNotIn(other, rows)
            self.assertAlmostEqual(rows[v4]["win"]["1h"]["volQuote"], 200, delta=1e-6)
            self.assertAlmostEqual(rows[v4]["win"]["1h"]["feesQuote"], 2, delta=1e-6)   # 1% of 200 USDC
            self.assertEqual(rows[pool]["key"]["venue"], "elysiumswap")
            self.assertAlmostEqual(rows[pool]["win"]["1h"]["volQuote"], 2, delta=1e-6)  # 2 WHYPE in
            ix.save()
            again = activity.Index(Path(d))
            self.assertEqual(again.head, 1000)
            self.assertIn(pool, again.v3pools)


class SeriesAndTraders(unittest.TestCase):
    def test_series_is_local_and_traders_reload(self):
        with tempfile.TemporaryDirectory() as d:
            ix = activity.Index(Path(d))
            b = int(time.time() // 300 * 300)
            pid = "0x" + "ab" * 32
            ix.pools[pid] = {"b": {b: [3, 4.5, 0.2, 1 << 96, 2, 1], b + 300: [1, 1.0, 0.05, 1 << 96, 1, 0]}, "last": {}}
            ix.traders[pid] = {"0x" + "11" * 20: b}
            ix.head, ix.started = 10, time.time()
            ix.save()
            again = activity.Index(Path(d))
            self.assertEqual(again.traders[pid]["0x" + "11" * 20], b)
            pts = again.series(pid)
            self.assertEqual(len(pts), 2)
            self.assertAlmostEqual(pts[0]["px"], 1.0)
            self.assertEqual(pts[0]["vol"], 4.5)


class ResolveDoesNotCacheFailures(unittest.TestCase):
    def test_failed_init_is_retried(self):
        tok = "0x" + "11" * 20
        pid = "0x" + "22" * 32
        key = {"dex": "v4", "venue": "uniswap-v4", "currency0": tok, "currency1": chain.USDC,
               "fee": 3000, "tickSpacing": 60, "hooks": chain.ZERO}
        with tempfile.TemporaryDirectory() as d:
            ix = activity.Index(Path(d))
            with mock.patch.object(chain, "pool_keys", return_value={pid: None}), \
                    mock.patch.object(chain, "v4_keys_from_init", side_effect=chain.RpcError("rate limit")):
                ix._resolve_v4([pid])
            self.assertNotIn(pid, ix.keys)
            with mock.patch.object(chain, "pool_keys", return_value={pid: key}), \
                    mock.patch.object(chain, "slot0s_v4", return_value={pid: {"protocolFee": 0}}):
                ix._resolve_v4([pid])
            self.assertEqual(ix.keys[pid]["fee"], 3000)

    def test_bad_cache_rescans(self):
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            nulls = {"0x" + format(i, "064x"): None for i in range(12)}
            nulls["0x" + "ef" * 32] = {"fee": 1}
            (data / "poolkeys.json").write_text(json.dumps({"v3": {}, "v3Scanned": 0, "keys": nulls}))
            (data / "activity.json").write_text(json.dumps({
                "savedAt": time.time(), "head": 999, "started": time.time(), "ref": [1, 1], "spb": 0.1, "pools": {},
            }))
            ix = activity.Index(data)
            self.assertEqual(ix.head, 0)
            self.assertNotIn("0x" + "ab" * 32, ix.keys)


class AlchemyCap(unittest.TestCase):
    def test_cap_drops_alchemy(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(chain, "_BUDGET_PATH", Path(d) / "b.json"), \
                mock.patch.object(chain, "_USAGE_PATH", Path(d) / "u.jsonl"), \
                mock.patch.object(chain, "_budget_loaded", False):
            chain._budget.update(day=chain._today(), public=0, alchemy=1500, skipped=0, errors=0)
            os.environ["ELYSIUM_ALCHEMY_DAILY_CAP"] = "1500"
            os.environ["ALCHEMY_API_KEY"] = "abc123"
            try:
                urls = chain.rpc_urls()
            finally:
                os.environ.pop("ALCHEMY_API_KEY", None)
                os.environ.pop("ELYSIUM_ALCHEMY_DAILY_CAP", None)
            self.assertTrue(all("alchemy" not in u for u in urls))
            self.assertEqual(urls[0], chain.PUBLIC_RPCS[0])
            chain._budget.update(day=chain._today(), public=0, alchemy=0, skipped=0, errors=0)


class SettingsRoundTrip(unittest.TestCase):
    def test_save(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(settings, "PATH", Path(d) / "s.json"):
            base = json.loads(json.dumps(CFG))
            settings.save(base, {"position.defaultSizeUsd": "250", "exits.takeProfitPct": ""})
            got = settings.apply(json.loads(json.dumps(CFG)))
            self.assertEqual(got["position"]["defaultSizeUsd"], 250)
            with self.assertRaises(ValueError):
                settings.save(base, {"position.ladderSlices": "0"})


if __name__ == "__main__":
    unittest.main()
