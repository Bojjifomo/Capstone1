"""Offline tests for the features from DLMM Flip Terminal and LP Web: flip, journal/review, LP tape,
the activity feed and the narrative helpers. No RPC, no wallet, no broadcast."""
import tempfile
import unittest
from pathlib import Path

from elysium_terminal import auto, chain, feed, journal, lptape, narrative

POOL = "0x" + "ab" * 32


def row(**kw):
    base = {"id": "v4-7", "pool": POOL, "symbol": "KNTQ", "state": "in", "pnlPct": 0.0, "valueUsd": 100.0,
            "posCount": 3, "kind": "ladder", "hooked": False, "dynamicFee": False}
    base.update(kw)
    return base


class FlipDecide(unittest.TestCase):
    G = auto.clean_global({"holdSec": 120, "cooldownSec": 600, "maxPerDay": 6, "maxNotionalUsd": 500, "staleAskHours": 12})

    def rule(self, **kw):
        r = {**auto.clean_rule(kw), "status": "armed"}
        r.update({k: v for k, v in kw.items() if k not in ("tp", "sl", "above", "below", "flip")})
        return r

    def test_flip_is_part_of_a_rule(self):
        self.assertEqual(auto.clean_rule({"flip": "auto"})["flip"], "auto")
        self.assertEqual(auto.clean_rule({"flip": "maybe"})["flip"], "off")
        self.assertFalse(auto.is_empty(auto.clean_rule({"flip": "alert"})))

    def test_crossed_bid_waits_then_flips_to_ask_instead_of_the_below_action(self):
        r = self.rule(flip="auto", below="close")
        first = auto.decide(r, row(state="below"), self.G, 1000)
        self.assertEqual(first["action"], "none")
        r.update(first["patch"])
        d = auto.decide(r, row(state="below"), self.G, 1121)
        self.assertEqual((d["action"], d["to"]), ("flip", "ask"))

    def test_alert_says_it_once(self):
        r = self.rule(flip="alert", outSince=0, outSide="below")
        d = auto.decide(r, row(state="below"), self.G, 1000)
        self.assertEqual((d["action"], d["to"]), ("notify", "ask"))
        r.update(d["patch"])
        self.assertEqual(auto.decide(r, row(state="below"), self.G, 1060)["action"], "none")

    def test_an_ask_rests_below_the_price_and_flips_back_when_crossed_up(self):
        r = self.rule(flip="auto", below="close")
        self.assertEqual(auto.decide(r, row(kind="ask", state="below"), self.G, 1000)["action"], "none")
        r2 = self.rule(flip="auto", outSince=0, outSide="above")
        d = auto.decide(r2, row(kind="ask", state="above"), self.G, 1000)
        self.assertEqual((d["action"], d["to"]), ("flip", "bid"))
        off = self.rule(above="close", outSince=0, outSide="above")
        self.assertEqual(auto.decide(off, row(kind="ask", state="above"), self.G, 1000)["action"], "none")

    def test_a_stale_ask_is_reported_once(self):
        r = self.rule(flip="auto")
        d = auto.decide(r, row(kind="ask", state="below"), self.G, 0)
        r.update(d["patch"])
        self.assertEqual(auto.decide(r, row(kind="ask", state="below"), self.G, 11 * 3600)["action"], "none")
        d = auto.decide(r, row(kind="ask", state="below"), self.G, 13 * 3600)
        self.assertEqual(d["action"], "notify")
        r.update(d["patch"])
        self.assertEqual(auto.decide(r, row(kind="ask", state="below"), self.G, 14 * 3600)["action"], "none")


class FlipRunner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = auto.Store(Path(self.tmp.name))
        self.store.set_global({"holdSec": 0, "cooldownSec": 600, "maxPerDay": 3})
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def run_once(self, rows, result, now=1000.0):
        def execute(action, rule, r, d):
            self.calls.append((action, d.get("to")))
            return result
        return auto.run_once(self.store, rows, False, now, execute)

    def test_flip_moves_the_rule_to_the_ask(self):
        self.store.set_rule("v4-7", {"flip": "auto"}, row(), 1)
        self.run_once([row(state="below")], {"ok": True, "newId": "v4-9"})
        self.assertEqual(self.calls, [("flip", "ask")])
        rules = self.store.view()["rules"]
        self.assertEqual(list(rules), ["v4-9"])
        self.assertEqual(rules["v4-9"]["count"], 1)

    def test_not_crossed_on_chain_is_not_a_failure(self):
        self.store.set_rule("v4-7", {"flip": "auto"}, row(), 1)
        self.run_once([row(state="below")], {"ok": False, "notReady": True, "error": "belum ketembus"})
        r = self.store.view()["rules"]["v4-7"]
        self.assertEqual((r["status"], r.get("fails", 0)), ("armed", 0))

    def test_alert_mode_never_executes(self):
        self.store.set_rule("v4-7", {"flip": "alert"}, row(), 1)
        out = self.run_once([row(state="below")], {"ok": True})
        self.assertEqual(self.calls, [])
        self.assertEqual(out[0]["action"], "notify")
        self.assertEqual(self.store.view()["rules"]["v4-7"]["flipReady"], "ask")


class Journal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_chain_is_counted_once_across_reentries_and_flips(self):
        entry = {"level": "CAREFUL", "flags": ["pool muda 3.0j"], "gatesFailed": []}
        journal.record(self.d, {"id": "v4-1", "symbol": "AAA", "pnlUsd": 10, "feesUsd": 4, "entry": entry}, "reentry", now=1)
        journal.record(self.d, {"id": "v4-2", "origin": "v4-1", "symbol": "AAA", "pnlUsd": 7, "feesUsd": 6, "entry": entry}, "flip", now=2)
        journal.record(self.d, {"id": "v4-3", "origin": "v4-1", "symbol": "AAA", "pnlUsd": 15, "feesUsd": 8, "entry": entry}, "closeswap", now=3)
        journal.record(self.d, {"id": "v4-5", "symbol": "BBB", "pnlUsd": -5, "feesUsd": 1, "entry": {"level": "OPEN", "flags": []}}, "close", now=4)
        steps = [e["stepPnlUsd"] for e in journal.load(self.d)]
        self.assertEqual(steps, [10, -3, 8, -5])
        r = journal.review(journal.load(self.d), now=10)
        self.assertEqual((r["chains"], r["pnlUsd"], r["wins"]), (2, 10, 1))
        coin = {c["symbol"]: c for c in r["coins"]}
        self.assertEqual((coin["AAA"]["pnlUsd"], coin["AAA"]["feesUsd"]), (15, 8))
        young = next(x for x in r["rules"] if x["rule"] == "pool")
        self.assertEqual((young["n"], young["avgPnlUsd"], young["restAvgPnlUsd"]), (1, 15, -5))

    def test_unknown_pnl_is_left_out_and_csv_has_a_header(self):
        journal.record(self.d, {"id": "v4-1", "symbol": "AAA", "pnlUsd": None}, "close", now=1)
        r = journal.review(journal.load(self.d), now=2)
        self.assertEqual((r["chains"], r["unknown"]), (0, 1))
        self.assertTrue(journal.to_csv(journal.load(self.d)).startswith("ts,id,origin"))


class LpTape(unittest.TestCase):
    def _w(self, v, bits=256):
        return chain.u256(v % (1 << bits) if v >= 0 else (1 << 256) + v)

    def test_v4_modify_liquidity(self):
        lg = {"topics": [lptape.T_MODIFY, POOL, "0x" + "00" * 32],
              "data": "0x" + self._w(-600) + self._w(600) + self._w(-5_000) + "00" * 32,
              "transactionHash": "0xaa", "blockNumber": "0x10", "logIndex": "0x1"}
        e = lptape.decode(lg, "v4")
        self.assertEqual((e["kind"], e["tickLower"], e["tickUpper"], e["liquidity"]), ("remove", -600, 600, 5000))
        lg["data"] = "0x" + self._w(-600) + self._w(600) + self._w(0) + "00" * 32
        self.assertIsNone(lptape.decode(lg, "v4"))             # a fee collect is not a move

    def test_v3_mint_and_burn(self):
        t = lambda v: "0x" + self._w(v)
        mint = {"topics": [lptape.T_MINT, t(0), t(-1200), t(1200)],
                "data": "0x" + chain.addr_word("0x" + "11" * 20) + self._w(777) + self._w(5) + self._w(9),
                "transactionHash": "0xbb", "blockNumber": "0x11"}
        e = lptape.decode(mint, "v3")
        self.assertEqual((e["kind"], e["tickLower"], e["tickUpper"], e["liquidity"], e["amount0"], e["amount1"]),
                         ("add", -1200, 1200, 777, 5, 9))
        burn = {"topics": [lptape.T_BURN, t(0), t(-1200), t(1200)], "data": "0x" + self._w(0) + self._w(3) + self._w(4),
                "transactionHash": "0xcc", "blockNumber": "0x12"}
        self.assertIsNone(lptape.decode(burn, "v3"))           # burn(0) = NPM collect poke

    def test_prices_and_marks_my_wallet(self):
        tape = lptape.Tape.__new__(lptape.Tape)
        tape.txfrom = {"0xaa": "0x" + "99" * 20}
        out = {"t": 0, "hours": 6, "events": [{"kind": "add", "tickLower": -100, "tickUpper": 100, "liquidity": 10 ** 18,
                                                "tx": "0xaa", "block": 5}]}
        r = {"pool": POOL, "tick": 0, "key": {"currency0": chain.USDC, "currency1": "0x" + "cd" * 20}, "quote": chain.USDC,
             "quoteUsd": 1.0, "priceUsd": 1e-12, "decimals": 18}
        got = tape.price(out, r, None, "0x" + "99" * 20)
        x = got["rows"][0]
        self.assertTrue(x["me"] and x["approx"])
        self.assertGreater(x["usd"], 0)
        self.assertLess(x["loPct"], 0)
        self.assertGreater(x["hiPct"], 0)


class Feed(unittest.TestCase):
    def test_an_activity_runs_and_ends(self):
        a = feed.start("close", "Close KNTQ", "KNTQ")
        feed.step(a, "simulasi close")
        feed.step(a, "close: masuk (2.1s)", hash="0xabc")
        feed.finish(a, {"ok": True, "steps": [{"hash": "0xabc"}]})
        got = next(x for x in feed.recent()["items"] if x["id"] == a["id"])
        self.assertEqual((got["status"], len(got["steps"]), got["result"]["hashes"]), ("done", 2, ["0xabc"]))
        b = feed.start("open", "Buka", practice=True)
        feed.finish(b, {"ok": True, "dryRun": True})
        self.assertEqual(next(x for x in feed.recent()["items"] if x["id"] == b["id"])["status"], "simulated")


class Narrative(unittest.TestCase):
    def test_tag_and_prompt(self):
        self.assertEqual(narrative._tag("bla\nTAG: **BAHAYA**"), "BAHAYA")
        self.assertIsNone(narrative._tag("no tag here"))
        p = narrative.prompt("0x" + "ab" * 20, "KNTQ", {"name": "Kinetiq", "socials": {"twitter": "https://x.com/k"}}, {"mcapUsd": 5e6})
        self.assertIn("chain 99901", p)
        self.assertIn("TAG: KUAT", p)


if __name__ == "__main__":
    unittest.main()


class ActivityLog(unittest.TestCase):
    def setUp(self):
        from elysium_terminal import feed
        self.feed = feed
        self.dir = tempfile.TemporaryDirectory()
        feed.configure(Path(self.dir.name))

    def tearDown(self):
        self.feed._log = None
        self.feed._items.clear()
        self.dir.cleanup()

    def test_finished_activity_survives_a_restart(self):
        f = self.feed
        a = f.start("closeswap", "Close+swap KNTQ", "KNTQ")
        f.step(a, "close 3 NFT (fee ikut)")
        f.step(a, "close: masuk 2.1s · fee 0.00002 HYPE", hash="0xabc", ok=True)
        f.finish(a, {"ok": True, "hash": "0xabc"})
        running = f.start("open", "Buka ladder X")
        f.configure(Path(self.dir.name))              # restart: only the finished one comes back
        got = f.recent()["items"]
        self.assertEqual([x["title"] for x in got], ["Close+swap KNTQ"])
        self.assertEqual(got[0]["status"], "done")
        self.assertTrue(got[0]["steps"][-1]["ok"])
        nxt = f.start("open", "Buka ladder Y")
        self.assertGreater(nxt["id"], max(a["id"], running["id"]) - 1)
        self.assertNotEqual(nxt["id"], a["id"])

    def test_clear_keeps_running_ones(self):
        f = self.feed
        done = f.start("claim", "Claim A")
        f.finish(done, {"ok": False, "error": "revert"})
        live = f.start("open", "Buka B")
        self.assertEqual(f.clear(), 1)
        self.assertEqual([x["id"] for x in f.recent()["items"]], [live["id"]])
        f.configure(Path(self.dir.name))
        self.assertEqual(f.recent()["items"], [])


class SellRoutes(unittest.TestCase):
    def test_other_pools_of_the_same_token_busiest_first(self):
        from elysium_terminal import web
        tok, usdc, z = "0x" + "b" * 40, chain.USDC, chain.ZERO
        main, p_hype, p_usdc, other = "0x" + "1" * 64, "0x" + "2" * 64, "0x" + "3" * 64, "0x" + "4" * 64
        key = lambda c0, c1: {"currency0": c0, "currency1": c1, "fee": 10000, "tickSpacing": 200, "hooks": z}
        win = lambda v: {"24h": {"volQuote": v}}

        class Ix:
            keys = {main: key(tok, usdc)}
            def rows(self):
                return [{"pool": main, "key": key(tok, usdc), "win": win(9e9), "quoteUsd": 1},
                        {"pool": p_usdc, "key": key(tok, usdc), "win": win(1000), "quoteUsd": 1},
                        {"pool": p_hype, "key": key(z, tok), "win": win(100), "quoteUsd": 70},          # $7000 > $1000
                        {"pool": other, "key": key("0x" + "c" * 40, usdc), "win": win(1e9), "quoteUsd": 1},
                        {"pool": "0x" + "5" * 40, "key": key(tok, usdc), "win": win(1e9), "quoteUsd": 1}]   # v3: skipped
        old = web.STATE.get("ix")
        web.STATE["ix"] = Ix()
        try:
            self.assertEqual(web.sell_routes(main), [p_hype, p_usdc])
            self.assertEqual(web.sell_routes("0x" + "9" * 64), [])
        finally:
            web.STATE["ix"] = old


class SwapQuote(unittest.TestCase):
    def test_kyber_quote_minus_slippage_vs_pool_price(self):
        from elysium_terminal import kyber, web
        tok = "0x" + "b" * 40
        row = {"token": tok, "symbol": "TKN", "pool": "0x" + "1" * 64, "raw": str(10 ** 21), "decimals": 18,
               "balance": 1000.0, "priceUsd": 0.1, "valueUsd": 100.0}
        old = kyber.quote
        kyber.quote = lambda a, b, amt: {"amountOut": 49_000_000 * amt // (5 * 10 ** 20), "amountInUsd": None, "dexes": ["uniswap-v4"], "gasUsd": 0.02}
        try:
            r = web.swap_quote([row], tok, 50, 2)              # half: 500 TKN = $50 at the pool price
            self.assertTrue(r["ok"])
            self.assertAlmostEqual(r["kyber"]["out"], 49.0)
            self.assertAlmostEqual(r["kyber"]["min"], 48.02)
            self.assertAlmostEqual(r["belowPct"], (1 - 48.02 / 50) * 100)
            self.assertEqual(r["quote"], "USDC")
            self.assertFalse(web.swap_quote([row], "0x" + "c" * 40, 100, 1)["ok"])
            kyber.quote = lambda *a: (_ for _ in ()).throw(RuntimeError("KyberSwap: no route"))
            r = web.swap_quote([row], tok, 100, 1)
            self.assertIsNone(r["kyber"])
            self.assertIn("no route", r["error"])
        finally:
            kyber.quote = old
