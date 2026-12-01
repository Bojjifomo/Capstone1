"""Offline tests: no network. python3 -m unittest rh_terminal.tests.test_rh_terminal"""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from rh_terminal import activity, chain, filters, portfolio, settings
from rh_terminal.cli import read_secrets

CFG = json.loads((Path(__file__).resolve().parents[1] / "config.json").read_text())


def row(**kw):
    r = {"lpFeePct": 1.0, "ageHours": 30, "tvlUsd": 50_000, "mcapUsd": 2_000_000, "feePctDay": {"1h": 10, "24h": 8},
         "chg": {"1h": 2, "6h": -3}, "txns": {"h1": {"buys": 10, "sells": 10}, "h24": {"buys": 100, "sells": 100}},
         "vol": {"1h": 1000, "24h": 24000}, "hooks": chain.ZERO}
    r.update(kw)
    return r


class LpFee(unittest.TestCase):
    def test_protocol_cut_removed(self):
        # V4: swapFee = pf + lp - pf*lp/1e6. Measured on chain: lp 100 + pf 25 = 125, lp 4000 + pf 700 = 4698.
        self.assertEqual(activity.lp_fee(125, 25 | (25 << 12), True), 100)
        # the event's fee is rounded up on chain, so the LP part comes back within a pip
        self.assertAlmostEqual(activity.lp_fee(4698, 700 | (700 << 12), False), 4000, delta=1)
        self.assertEqual(activity.lp_fee(10000, 0, True), 10000)

    def test_direction_bits(self):
        pf = 100 | (300 << 12)            # 0->1 = 100, 1->0 = 300
        self.assertEqual(activity.lp_fee(1100, pf, True), 1000)
        self.assertEqual(activity.lp_fee(1300, pf, False), 1000)


class Chain(unittest.TestCase):
    def test_quote_side(self):
        tok = "0x" + "ab" * 20
        self.assertEqual(chain.quote_side({"currency0": chain.ZERO, "currency1": tok}), 0)
        self.assertEqual(chain.quote_side({"currency0": tok, "currency1": chain.USDG}), 1)
        self.assertEqual(chain.quote_side({"currency0": chain.ZERO, "currency1": chain.USDG}), 1)   # USDG beats ETH
        self.assertIsNone(chain.quote_side({"currency0": tok, "currency1": "0x" + "cd" * 20}))

    def test_price_orientation(self):
        # ETH/USDG at $2000: sqrtP for 2000 USDG (6 dec) per ETH (18 dec)
        raw = 2000 * 10 ** 6 / 10 ** 18
        sqrt = int(raw ** 0.5 * 2 ** 96)
        self.assertAlmostEqual(chain.price_of(sqrt, 18, 6), 2000, delta=0.01)

    def test_decoders(self):
        w = lambda v: format(v % (1 << 256), "064x")
        key = "0x" + chain.addr_word(chain.ZERO) + chain.addr_word("0x" + "ab" * 20) + w(10000) + w(-200) + chain.addr_word(chain.ZERO)
        k = chain.decode_pool_key(key)
        self.assertEqual((k["fee"], k["tickSpacing"], k["currency1"]), (10000, -200, "0x" + "ab" * 20))
        s0 = chain.decode_slot0("0x" + w(1 << 96) + w(-345405) + w(1000 | (1000 << 12)) + w(50000))
        self.assertEqual((s0["tick"], s0["lpFee"], s0["protocolFee"] & 0xFFF), (-345405, 50000, 1000))
        self.assertIsNone(chain.decode_pool_key("0x" + "0" * 64 * 5))

    def test_pool_id_matches_known(self):
        # pool id of the ETH/token 1% pool used in the live simulation
        pid = chain.pool_id(chain.ZERO, "0x978e82db664577e78e3a8dae8812a876b52daf5a", 10000, 200, chain.ZERO)
        self.assertEqual(pid, "0x3458a47fb6b52e240a7f99b6a6d2df63170c59dfa2f1b0260c8afb7cd86bc58a")


class Ladder(unittest.TestCase):
    def test_single_sided_round_trip(self):
        # liquidity bought by 300 USDG over a range gives back 300 USDG, in either orientation
        # realistic ticks for each orientation: quote = currency0 sits at high ticks, currency1 at low ones
        for side, (lo, hi) in ((0, (300000, 302000)), (1, (-302000, -300000))):
            sa, sb = 1.0001 ** (lo / 2), 1.0001 ** (hi / 2)
            amt = 300e6
            L = amt / (1 / sa - 1 / sb) if side == 0 else amt / (sb - sa)
            self.assertAlmostEqual(portfolio.single_sided_quote(int(L), lo, hi, side), amt, delta=amt * 1e-6)

    def test_amounts_out_of_range(self):
        a0, a1 = portfolio.amounts(10 ** 18, 100, 200, 50, int(1.0001 ** 25 * 2 ** 96))
        self.assertGreater(a0, 0)
        self.assertEqual(a1, 0)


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
        v = self.ev(row(ageHours=0.5))
        self.assertEqual(v["level"], "WAIT")
        self.assertTrue(any(g.startswith("poolAge") for g in v["gatesFailed"]))

    def test_unknown_tvl_waits(self):
        self.assertEqual(self.ev(row(tvlUsd=None))["level"], "WAIT")

    def test_pump_is_careful(self):
        v = self.ev(row(chg={"1h": 40, "6h": 10}))
        self.assertEqual(v["level"], "CAREFUL")
        self.assertIn("pump1h +40%", v["flags"])

    def test_max_position(self):
        self.assertAlmostEqual(filters.max_position_usd(CFG), 8000 * 0.05 / 0.9)


class Settings(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(settings, "PATH", Path(d) / "s.json"):
            base = json.loads(json.dumps(CFG))
            settings.save(base, {"position.defaultSizeUsd": "250", "exits.takeProfitPct": "", "ping.sortBy": "fees1hUsd"})
            got = settings.apply(json.loads(json.dumps(CFG)))
            self.assertEqual(got["position"]["defaultSizeUsd"], 250)
            self.assertEqual(got["ping"]["sortBy"], "fees1hUsd")
            self.assertNotIn("exits.takeProfitPct", settings.load())     # same as config.json: not stored
            with self.assertRaises(ValueError):
                settings.save(base, {"position.ladderSlices": "0"})
            with self.assertRaises(ValueError):
                settings.save(base, {"not.a.key": 1})


class Secrets(unittest.TestCase):
    def test_reads_rh_secrets_without_running_it(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "RH Secrets.js"
            p.write_text('module.exports = {\n  // ALCHEMY_API_KEY: "commented",\n  ALCHEMY_API_KEY: "abc_123",\n'
                         '  PRIVATE_KEY: "",\n  PRACTICE_MODE: true,\n  ZAP_PRESETS: [{ amount: 400 }],\n};\n')
            s = read_secrets(p)
            self.assertEqual(s["ALCHEMY_API_KEY"], "abc_123")
            self.assertEqual(s["PRIVATE_KEY"], "")
            self.assertEqual(s["PRACTICE_MODE"], "true")


class SwapIndex(unittest.TestCase):
    """Index.poll on synthetic Swap logs: quote pools only, LP fee per swap, windows."""

    def test_poll(self):
        w = lambda v, bits=256: format(v % (1 << 256), "064x")
        usdg_pool, eth_pool, other = "0x" + "11" * 32, "0x" + "22" * 32, "0x" + "33" * 32
        tok = "0x" + "ab" * 20
        keys = {usdg_pool: {"currency0": tok, "currency1": chain.USDG, "fee": 50000, "tickSpacing": 1000, "hooks": chain.ZERO},
                eth_pool: {"currency0": chain.ZERO, "currency1": tok, "fee": 0x800000, "tickSpacing": 200, "hooks": chain.ZERO},
                other: None}
        sqrt_eth = int((2000 * 10 ** 6 / 10 ** 18) ** 0.5 * 2 ** 96)
        eth_usdg = "0x" + "44" * 32
        keys[eth_usdg] = {"currency0": chain.ZERO, "currency1": chain.USDG, "fee": 500, "tickSpacing": 10, "hooks": chain.ZERO}

        def log(pid, a0, a1, fee, blk, sqrt=1 << 96):
            return {"topics": [chain.TOPIC["Swap"], pid, "0x" + "0" * 64], "blockNumber": hex(blk),
                    "data": "0x" + w(a0) + w(a1) + w(sqrt) + w(10 ** 18) + w(-100) + w(fee)}
        logs = [log(usdg_pool, -1000, 200 * 10 ** 6, 51000, 990),         # sold token for 200 USDG at a 5% tier
                log(usdg_pool, 5000, -100 * 10 ** 6, 51000, 995),         # bought token with 100 USDG
                log(eth_pool, -10 ** 17, 10 ** 20, 3000, 996),            # dynamic fee pool, 0.1 ETH in, fee 0.3%
                log(eth_usdg, -10 ** 18, 2000 * 10 ** 6, 500, 997, sqrt_eth),
                log(other, 1, -1, 3000, 998)]
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(chain, "block_number", return_value=1000), \
                mock.patch.object(chain, "block_time", side_effect=lambda b: int(time.time()) - (1000 - b)), \
                mock.patch.object(chain, "get_logs", return_value=logs), \
                mock.patch.object(chain, "pool_keys", side_effect=lambda ids: {i: keys[i] for i in ids}), \
                mock.patch.object(chain, "slot0s", side_effect=lambda ids: {i: {"protocolFee": 0} for i in ids}):
            ix = activity.Index(Path(d), backfill_hours=0.01)
            n = ix.poll()
            self.assertEqual(n, 5)
            self.assertAlmostEqual(ix.eth_usd(), 2000, delta=0.1)
            rows = {r["pool"]: r for r in ix.rows()}
            self.assertNotIn(other, rows)                                  # no USDG/ETH side: ignored
            u = rows[usdg_pool]["win"]["1h"]
            self.assertEqual(u["swaps"], 2)
            self.assertAlmostEqual(u["volUsd"], 300)
            self.assertAlmostEqual(u["feesUsd"], 300 * 0.05)               # static tier, not the event's 5.1%
            e = rows[eth_pool]["win"]["1h"]
            self.assertAlmostEqual(e["volUsd"], 0.1 * 2000)
            self.assertAlmostEqual(e["feesUsd"], 0.1 * 2000 * 0.003)       # dynamic: the event's fee
            ix.save()
            again = activity.Index(Path(d))
            self.assertEqual(again.head, 1000)
            self.assertEqual(len(again.rows()), 3)


if __name__ == "__main__":
    unittest.main()


class EnvPrecedence(unittest.TestCase):
    """.env beats RH Secrets, also when the web re-reads both (practice mode must not flip off)."""

    def test_env_beats_secrets_on_reload(self):
        import os
        from rh_terminal import cli
        with tempfile.TemporaryDirectory() as d:
            env, sec = Path(d) / ".env", Path(d) / "RH Secrets.js"
            env.write_text("RH_PRACTICE_MODE=true\n")
            sec.write_text('module.exports = { PRACTICE_MODE: false, ALCHEMY_API_KEY: "k1" };\n')
            keys = ("RH_PRACTICE_MODE", "ALCHEMY_API_KEY", "RH_PRIVATE_KEY")
            saved = {k: os.environ.pop(k, None) for k in keys}
            try:
                with mock.patch.object(cli, "env_files", return_value=(env, Path(d) / "none")), \
                        mock.patch.object(cli, "secrets_file", return_value=sec):
                    cli._FROM_FILE.clear()
                    for reload in (False, True, True):
                        cli.load_env(reload=reload)
                        self.assertEqual(os.environ["RH_PRACTICE_MODE"], "true")
                        self.assertEqual(os.environ["ALCHEMY_API_KEY"], "k1")     # Secrets fills the gap
                    sec.write_text('module.exports = { PRACTICE_MODE: false, ALCHEMY_API_KEY: "k2" };\n')
                    cli.load_env(reload=True)
                    self.assertEqual(os.environ["ALCHEMY_API_KEY"], "k2")         # a changed Secrets is picked up
                    self.assertTrue(cli.practice_mode())
            finally:
                for k, v in saved.items():
                    os.environ.pop(k, None)
                    if v is not None:
                        os.environ[k] = v


class RpcFallback(unittest.TestCase):
    def test_range_limits_from_real_errors(self):
        f = chain._range_limit
        self.assertEqual(f("Under the Free tier plan, you can make eth_getLogs requests with up to a 10 block range."), 10)
        self.assertEqual(f("query exceeds max block range 2000"), 2000)
        self.assertEqual(f("eth_getLogs block range exceeds 100 blocks"), 100)
        self.assertIsNone(f("logs matched by query exceeds limit of 10000"))     # too many logs: halve instead

    def test_logs_never_go_to_alchemy(self):
        with mock.patch.dict("os.environ", {"ALCHEMY_API_KEY": "abc"}):
            eps = dict(chain.endpoints())
        self.assertEqual(eps["https://robinhood-mainnet.g.alchemy.com/v2/abc"], 10)
        self.assertGreaterEqual(chain.max_log_span(), 2000)


class TradeAccess(unittest.TestCase):
    def _h(self, addr):
        from rh_terminal import web
        h = web.Handler.__new__(web.Handler)
        h.client_address = (addr, 0)
        h.headers = {"X-RH-Trade": "1", "Content-Type": "application/json"}
        return h

    def test_only_mac_and_tailscale(self):
        with mock.patch.dict("os.environ", {"RH_WEB_PIN": "", "RH_WEB_ALLOW_LAN": ""}):
            for a in ("127.0.0.1", "::1", "100.101.5.9", "fd7a:115c:a1e0::1234"):
                self.assertTrue(self._h(a)._is_allowed(), a)
                self.assertIsNone(self._h(a)._trade_refused({}), a)
            for a in ("192.168.1.20", "10.0.0.5", "::ffff:192.168.0.3", "8.8.8.8"):
                self.assertFalse(self._h(a)._is_allowed(), a)
                self.assertIsNotNone(self._h(a)._trade_refused({}), a)

    def test_lan_opt_in(self):
        with mock.patch.dict("os.environ", {"RH_WEB_PIN": "", "RH_WEB_ALLOW_LAN": "true"}):
            self.assertTrue(self._h("192.168.1.20")._is_allowed())
            self.assertFalse(self._h("8.8.8.8")._is_allowed())

    def test_pin_set_local_skips_others_need_it(self):
        with mock.patch.dict("os.environ", {"RH_WEB_PIN": "4829"}):
            self.assertIsNone(self._h("127.0.0.1")._trade_refused({}))
            self.assertEqual(self._h("100.101.5.9")._trade_refused({}), "PIN salah")
            self.assertIsNone(self._h("100.101.5.9")._trade_refused({"pin": "4829"}))

    def test_header_required(self):
        h = self._h("127.0.0.1"); h.headers = {}
        self.assertEqual(h._trade_refused({}), "missing trade header")


class Send(unittest.TestCase):
    def _h(self, enc=""):
        import io as _io
        from rh_terminal import web
        h = web.Handler.__new__(web.Handler)
        h.headers = {"Accept-Encoding": enc}
        h.request_version = "HTTP/1.1"; h.requestline = "GET / HTTP/1.1"; h.command = "GET"
        h.client_address = ("127.0.0.1", 0)
        h.wfile = _io.BytesIO()
        return h

    def test_gzip_when_asked(self):
        import gzip as _gz
        h = self._h("gzip, deflate"); body = b'{"rows": []}' * 500
        h._send(200, body, "application/json")
        raw = h.wfile.getvalue()
        self.assertIn(b"Content-Encoding: gzip", raw)
        self.assertEqual(_gz.decompress(raw.split(b"\r\n\r\n", 1)[1]), body)

    def test_closed_client_is_quiet(self):
        from rh_terminal import web
        h = self._h()
        class Dead:
            def write(self, b): raise BrokenPipeError(32, "Broken pipe")
        h.wfile = Dead()
        with self.assertRaises(web.ClientGone):
            h._send(200, b"x", "text/plain")


class UsdgOnly(unittest.TestCase):
    def test_quote_filter(self):
        from rh_terminal import pools
        tok = "0x" + "ab" * 20
        usdg = {"currency0": chain.USDG, "currency1": tok, "fee": 10000, "tickSpacing": 200, "hooks": "0x" + "0" * 40}
        eth = dict(usdg, currency0="0x" + "0" * 40)
        cfg = {"universe": {"quotes": "USDG"}}
        self.assertTrue(pools.quote_ok(usdg, cfg))
        self.assertFalse(pools.quote_ok(eth, cfg))
        self.assertTrue(pools.quote_ok(eth, {"universe": {"quotes": "USDG+ETH"}}))
        self.assertFalse(pools.quote_ok(None, cfg))

    def test_clones(self):
        from rh_terminal import pools
        rows = [{"symbol": "CLAUDIA", "token": "0xa", "ageHours": 30},
                {"symbol": "claudia", "token": "0xb", "ageHours": 2},
                {"symbol": "CLAUDIA", "token": "0xa", "ageHours": 30},
                {"symbol": "GAGE", "token": "0xc", "ageHours": 5}]
        pools.mark_clones(rows)
        self.assertIsNone(rows[0]["clone"])
        self.assertEqual(rows[1]["clone"], {"others": 1, "original": "0xa"})
        self.assertIsNone(rows[3]["clone"])


class AutoSellRetry(unittest.TestCase):
    def setUp(self):
        from rh_terminal import web
        self.web = web
        self.tmp = tempfile.TemporaryDirectory()
        self.p = [mock.patch.object(web, "DATA", Path(self.tmp.name)), mock.patch.object(web, "notify", lambda *a: None),
                  mock.patch.object(web, "practice_mode", lambda: False)]
        for x in self.p:
            x.start()
        self.cfg = {"trade": {"maxLossPct": 5}}
        web._jsave("auto_exit.json", {"0xpool": {"pct": 5, "symbol": "FOBO", "status": "selling", "sellTries": 0,
                                                 "leftover": {"token": "0xt", "pool": "0xpool", "amount": "1000"}}})

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.tmp.cleanup()

    def run_with(self, res):
        with mock.patch.object(self.web.node, "run", lambda *a, **k: res):
            self.web._retry_sells(self.cfg, "0xw")
        return self.web.auto_load()["0xpool"]

    def test_failure_retries_then_gives_up(self):
        for i in range(1, self.web.SELL_TRIES):
            a = self.run_with({"ok": False, "error": "would revert"})
            self.assertEqual((a["status"], a["sellTries"]), ("selling", i))
        a = self.run_with({"ok": False, "error": "would revert"})
        self.assertEqual(a["status"], "failed")

    def test_sale_finishes(self):
        a = self.run_with({"ok": True, "hash": "0xabc"})
        self.assertEqual(a["status"], "done")

    def test_partial_keeps_the_rest(self):
        a = self.run_with({"ok": True, "hash": "0xabc", "left": "300"})
        self.assertEqual((a["status"], a["leftover"]["amount"]), ("selling", "300"))


class PingBlast(unittest.TestCase):
    def test_blast_text(self):
        from rh_terminal import web
        r = dict(row(), fees={"1h": 50}, symbol="GAGE", pool="0xpool", quoteSymbol="USDG", verdict={"level": "OPEN"})
        txt = web.blast_text({"rows": [r], "ping": {"rows": [{"pool": "0xpool", "symbol": "GAGE"}], "filter": "f"}})
        self.assertIn("1. GAGE", txt)
        self.assertIn("dexscreener.com/robinhood/0xpool", txt)


def lad(**kw):
    """A portfolio row (one ladder) as portfolio.portfolio() builds it."""
    r = {"pool": "0xpool", "symbol": "VRAX", "side": "bid", "state": "above", "posCount": 3,
         "positions": [{"tokenId": 1}, {"tokenId": 2}, {"tokenId": 3}], "tickLower": -100000, "tickUpper": -90000,
         "mcapUsd": 2_200_000, "capHi": 2_000_000, "capLo": 800_000, "valueUsd": 300.0, "feesUsd": 3.0}
    r.update(kw)
    return r


class AutoReentry(unittest.TestCase):
    def ev(self, row, st=None, fired=0, failed=None):
        from rh_terminal import reentry
        return reentry.evaluate(1_000_000, row, st or {}, {}, fired, failed)

    def test_waits_inside_or_below(self):
        self.assertEqual(self.ev(lad(state="in")).kind, "wait")
        self.assertEqual(self.ev(lad(state="below")).kind, "wait")

    def test_needs_five_percent_over_and_two_checks(self):
        self.assertEqual(self.ev(lad(mcapUsd=2_060_000)).kind, "wait")       # +3%
        d = self.ev(lad())                                                     # +10%, first check
        self.assertEqual((d.kind, d.checks), ("wait", 1))
        self.assertEqual(self.ev(lad(), {"checks": 1}).kind, "fire")

    def test_cooldown_limit_and_entry_check(self):
        self.assertEqual(self.ev(lad(), {"checks": 1, "lastAt": 1_000_000 - 600}).kind, "wait")
        self.assertEqual(self.ev(lad(), {"checks": 1}, fired=6).kind, "wait")
        d = self.ev(lad(), {"checks": 1}, failed=["tvl: $900 < $2,000"])
        self.assertEqual(d.kind, "wait")
        self.assertIn("entry check", d.msg)

    def test_ask_ladder_is_not_reentered(self):
        self.assertEqual(self.ev(lad(side="ask"), {"checks": 1}).kind, "wait")

    def test_plan_keeps_slices_and_depth(self):
        from rh_terminal import reentry
        pl = reentry.plan(lad())
        self.assertEqual(pl["slices"], 3)
        self.assertAlmostEqual(pl["bottom"], (1 - 1.0001 ** -10000) * 100, places=0)   # ~63%


class Flip(unittest.TestCase):
    def ev(self, row, st, now, n24=0):
        from rh_terminal import flip
        return flip.evaluate(now, row, st, {}, n24)

    def test_bid_flips_to_ask_after_confirm(self):
        st = {}
        self.assertEqual(self.ev(lad(state="in"), st, 0).kind, "wait")
        self.assertEqual(self.ev(lad(state="below"), st, 0).kind, "confirming")
        self.assertEqual(self.ev(lad(state="below"), st, 60).kind, "confirming")     # 2 checks, 1 min
        d = self.ev(lad(state="below"), st, 300)
        self.assertEqual((d.kind, d.to), ("flip", "ask"))

    def test_wick_resets(self):
        st = {}
        self.ev(lad(state="below"), st, 0)
        self.ev(lad(state="in"), st, 100)
        self.assertEqual(self.ev(lad(state="below"), st, 400).kind, "confirming")

    def test_ask_flips_back_when_price_runs_over(self):
        st = {"crossedSince": 0, "checks": 5}
        d = self.ev(lad(side="ask", state="above"), st, 600)
        self.assertEqual((d.kind, d.to), ("flip", "bid"))
        self.assertEqual(self.ev(lad(side="ask", state="below"), {}, 600).kind, "wait")

    def test_daily_limit(self):
        st = {"crossedSince": 0, "checks": 5}
        self.assertEqual(self.ev(lad(state="below"), st, 600, n24=8).kind, "limit")

    def test_stale_ask_alerts_once(self):
        from rh_terminal import flip
        st = {}
        self.assertIsNone(flip.check_stale_ask(0, lad(side="ask", state="below"), st, {}))
        a = flip.check_stale_ask(13 * 3600, lad(side="ask", state="below"), st, {})
        self.assertTrue(a["notify"])
        self.assertFalse(flip.check_stale_ask(14 * 3600, lad(side="ask", state="below"), st, {})["notify"])


class AutoLoopWiring(unittest.TestCase):
    """reentry_once / flip_once with node.run faked: what they send, what they record."""
    def setUp(self):
        from rh_terminal import web
        self.web = web
        self.tmp = tempfile.TemporaryDirectory()
        self.sent = []
        self.p = [mock.patch.object(web, "DATA", Path(self.tmp.name)), mock.patch.object(web, "notify", lambda *a: None),
                  mock.patch.object(web, "practice_mode", lambda: False), mock.patch.object(web, "entry_check", lambda pool: []),
                  mock.patch.object(web.node, "run", self.fake)]
        for x in self.p:
            x.start()
        self.cfg = {"trade": {"maxLossPct": 5}}

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.tmp.cleanup()

    def fake(self, script, args, timeout=0):
        self.sent.append((script, args))
        return {"ok": True, "positions": ["11", "12", "13"], "steps": [{"step": "close", "hash": "0x1"}]}

    def test_reentry_fires_with_same_shape_and_stays_armed(self):
        w = self.web
        w.reentry_set("0xpool", "VRAX", True)
        w.auto_set("0xpool", "VRAX", 5)
        pf = {"rows": [lad()]}
        w.reentry_once(self.cfg, "0xw", pf)                     # first check: confirming
        self.assertEqual(self.sent, [])
        w.reentry_once(self.cfg, "0xw", pf)
        script, args = self.sent[0]
        self.assertEqual(script, "reenter.mjs")
        self.assertIn("--reopen", args)
        self.assertEqual(args[args.index("--ids") + 1], "1,2,3")
        self.assertEqual(args[args.index("--slices") + 1], "3")
        self.assertEqual(w.reentry_load()["pools"]["0xpool"]["status"], "armed")
        self.assertEqual(w.auto_load()["0xpool"]["status"], "done")    # TP target no longer fits the new ladder

    def test_flip_auto_bid_to_ask_records_ask_positions(self):
        w = self.web
        w.flip_set("0xpool", "VRAX", "auto")
        w.flip_once(self.cfg, "0xw", {"rows": [lad(state="below")]})     # first sight: confirming, nothing sent
        self.assertEqual(self.sent, [])
        d = w.flip_load(); d["pools"]["0xpool"].update(crossedSince=1); w._jsave("flip.json", d)   # held long enough
        w.flip_once(self.cfg, "0xw", {"rows": [lad(state="below")]})
        script, args = self.sent[0]
        self.assertEqual(script, "flip.mjs")
        pos = w.flip_load()["positions"]
        self.assertEqual(set(pos), {"11", "12", "13"})
        self.assertTrue(all(v["side"] == "ask" for v in pos.values()))
        self.assertAlmostEqual(sum(v["depositUsd"] for v in pos.values()), 303.0)

    def test_flip_alert_mode_sends_nothing(self):
        w = self.web
        w.flip_set("0xpool", "VRAX", "alert")
        d = w.flip_load(); d["pools"]["0xpool"].update(crossedSince=1, checks=5); w._jsave("flip.json", d)
        w.flip_once(self.cfg, "0xw", {"rows": [lad(state="below")]})
        self.assertEqual(self.sent, [])
        self.assertTrue(w.flip_load()["pools"]["0xpool"]["ready"])


class Jobs(unittest.TestCase):
    def test_executor_steps_land_in_the_job(self):
        import shutil
        from rh_terminal import node
        if not shutil.which("node"):
            self.skipTest("no node")
        with tempfile.TemporaryDirectory() as t:
            nl = chr(10)
            Path(t, "fake.mjs").write_text(nl.join([
                'const nl = String.fromCharCode(10);',
                'process.stderr.write("@@" + JSON.stringify({msg: "simulasi close 3…"}) + nl);',
                'process.stderr.write("some other line" + nl);',
                'process.stderr.write("@@" + JSON.stringify({msg: "✓ close masuk block", ok: true}) + nl);',
                'console.log(JSON.stringify({ok: true, hash: "0xabc"}));']) + nl)
            (Path(t) / "node_modules" / "ethers").mkdir(parents=True)
            with mock.patch.object(node, "EXECUTOR", Path(t)):
                job = node.job_start("Close TEST")
                with node.job_context(job):
                    res = node.run("fake.mjs", [])
                node.job_finish(job, res)
        self.assertEqual(res, {"ok": True, "hash": "0xabc"})
        got = node.job_get(job["id"])
        self.assertEqual([s["msg"] for s in got["steps"]], ["simulasi close 3…", "✓ close masuk block"])
        self.assertTrue(got["done"] and got["ok"])
        self.assertIn(job["id"], [j["id"] for j in node.jobs_view()])


class Activity(unittest.TestCase):
    def test_gap_and_last_swap(self):
        now = 100_000 * 300.0
        b = lambda m: int((now - m * 60) // 300 * 300)          # bucket m minutes ago
        buckets = {b(5): [3, 0, 1.0], b(10): [1, 0, 1.0], b(100): [2, 0, 1.0], b(300): [1, 0, 1.0]}
        a = activity.activity_stats(buckets, now, now - 7 * 3600, now - 4 * 60)
        self.assertEqual(a["lastSwapMin"], 4.0)
        self.assertGreater(a["maxGap6hMin"], 180)                # 300 -> 100 minutes ago, 5-min buckets
        self.assertLess(a["maxGap6hMin"], 200)
        self.assertEqual(a["swapsPerHour1h"], 4)

    def test_only_what_the_index_saw_counts(self):
        now = 100_000 * 300.0
        a = activity.activity_stats({int((now - 120) // 300 * 300): [1, 0, 0.1]}, now, now - 600, now - 120)
        self.assertLessEqual(a["maxGap6hMin"], 10)               # index runs 10 min: no 6 h gap invented
        self.assertIsNone(a["feeTrend"])                          # 6 h not seen yet

    def test_quiet_pool_waits(self):
        v = filters.evaluate(row(activity={"maxGap6hMin": 130, "hoursSeen6h": 6, "lastSwapMin": 3}), CFG, time.time())
        self.assertEqual(v["level"], "WAIT")
        self.assertTrue(any(g.startswith("sepi") for g in v["gatesFailed"]))
        self.assertEqual(filters.evaluate(row(activity={"maxGap6hMin": 12, "hoursSeen6h": 6}), CFG, time.time())["level"], "OPEN")

    def test_pool_with_no_swaps_waits_once_index_ran(self):
        self.assertEqual(filters.evaluate(row(activity=None, indexHours=3), CFG, time.time())["level"], "WAIT")
        self.assertEqual(filters.evaluate(row(activity=None, indexHours=0.2), CFG, time.time())["level"], "OPEN")

    def test_fading_and_part_time_flags(self):
        v = filters.evaluate(row(activity={"maxGap6hMin": 10, "hoursSeen6h": 6, "feeTrend": 0.2,
                                           "activeHours24h": 5, "hoursSeen24h": 24}), CFG, time.time())
        self.assertEqual(v["level"], "CAREFUL")
        self.assertTrue(any(f.startswith("fee turun") for f in v["flags"]))
        self.assertTrue(any(f.startswith("aktif cuma") for f in v["flags"]))


class DeadPoolAlerts(unittest.TestCase):
    def test_ladder_events(self):
        lad = {"pnlPct": 1, "rangePct": 50, "inRangeCount": 1, "indexHours": 6,
               "activity": {"lastSwapMin": 125, "feeTrend": 0.1}}
        rules = [e["rule"] for e in portfolio.exit_events(lad, CFG)]
        self.assertIn("dead", rules)
        self.assertIn("fading", rules)
        lad["activity"] = {"lastSwapMin": 2, "feeTrend": 1.1}
        self.assertEqual([e["rule"] for e in portfolio.exit_events(lad, CFG)], [])

    def test_telegram_once_per_episode(self):
        from rh_terminal import web
        web._dead_sent.clear()
        pf = lambda ev: {"rows": [{"pool": "0xp", "symbol": "VRAX", "valueUsd": 100, "pnlPct": 1, "events": ev}]}
        dead = [{"rule": "dead", "msg": "pool sepi: nggak ada swap 130 menit"}]
        self.assertEqual(len(web.dead_pool_alerts(pf(dead))), 1)
        self.assertEqual(web.dead_pool_alerts(pf(dead)), [])           # still quiet: no repeat
        web.dead_pool_alerts(pf([]))                                     # trades again
        self.assertEqual(len(web.dead_pool_alerts(pf(dead))), 1)        # quiet again: new alert
