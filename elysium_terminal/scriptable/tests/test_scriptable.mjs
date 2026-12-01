// Offline checks for the two Scriptable scripts (no network): built files are current, the
// shared math matches the Python terminal, the entry check and the row grouping behave.
// Run: node elysium_terminal/scriptable/tests/test_scriptable.mjs
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { runScript, widgetHtml } from "./shim.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const root = join(here, "..");
const POOL = join(root, "Elysium Pool.js"), PF = join(root, "Elysium Portfolio.js");
const close = (a, b, rel = 1e-9) => assert.ok(Math.abs(a - b) <= Math.abs(b) * rel + 1e-12, `${a} != ${b}`);
const noNet = () => { throw new Error("network in offline test"); };
let n = 0;
const test = async (name, fn) => { await fn(); n++; console.log("ok", name); };

await test("built files are current", () => { execFileSync("node", [join(root, "build.mjs"), "--check"], { stdio: "inherit" }); });

const core = ["keccakText", "sel", "poolIdOf", "word", "int", "words", "decodeString", "quoteSideOf", "priceFromSqrt", "fmtUsd", "fmtPct", "CHAIN"];
const pf = (await runScript(PF, { fetchImpl: noNet, expose: [...core, "amounts", "singleSidedQuote", "groupRow", "rangeChanges", "validWallet", "buildWidget"] })).exposed;
const pool = (await runScript(POOL, { fetchImpl: noNet, expose: ["evaluate", "parseParam", "markClones", "sortRows", "buildWidget"] })).exposed;

await test("keccak and selectors", () => {
  assert.equal(pf.keccakText(""), "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470");
  assert.equal(pf.sel("transfer(address,uint256)"), "a9059cbb");
  assert.equal(pf.sel("tryAggregate(bool,(address,bytes)[])"), "bce38bd7");
});

await test("v4 pool id matches chain.pool_id", () => {
  const id = pf.poolIdOf({ currency0: pf.CHAIN.ZERO, currency1: pf.CHAIN.USDC, fee: 0x800000, tickSpacing: 200, hooks: pf.CHAIN.ZERO });
  assert.equal(id, "0xb71c07542f4cec227e31b0d59ee24b16441cb9a271e810aafa9015b96115acb1");
});

await test("abi words: negative ticks, int24, strings", () => {
  assert.equal(pf.word(-1), "f".repeat(64));
  assert.equal(pf.int(pf.word(-887220), 24), -887220n);
  const enc = "0".repeat(62) + "20" + "0".repeat(63) + "4" + Buffer.from("KNTQ").toString("hex").padEnd(64, "0");
  assert.equal(pf.decodeString(enc), "KNTQ");
});

await test("liquidity math matches portfolio.py", () => {
  const [a0, a1] = pf.amounts(10n ** 18n, -1200, 1200, 0, 2n ** 96n);
  close(a0, 5.823264130624562e16, 1e-12); close(a1, 5.823264130624573e16, 1e-12);
  const [b0, b1] = pf.amounts(10n ** 18n, 600, 1200, 0, 2n ** 96n);
  close(b0, 2.8679630427111748e16, 1e-12); assert.equal(b1, 0);
  close(pf.singleSidedQuote(10n ** 18n, -1200, 1200, 0), 1.200660025590875e17, 1e-12);
  close(pf.singleSidedQuote(10n ** 18n, -1200, 1200, 1), 1.2006600255908762e17, 1e-12);
});

await test("quote side: USDC beats HYPE, unknown pair is none", () => {
  const C = pf.CHAIN;
  assert.equal(pf.quoteSideOf("0x1111111111111111111111111111111111111111", C.USDC), 1);
  assert.equal(pf.quoteSideOf(C.ZERO, C.USDC), 1);
  assert.equal(pf.quoteSideOf(C.ZERO, "0x9999999999999999999999999999999999999999"), 0);
  assert.equal(pf.quoteSideOf("0x1111111111111111111111111111111111111111", "0x2222222222222222222222222222222222222222"), null);
});

// A USDC ladder slice for token T (T = currency0, USDC = currency1, both 6/18 decimals).
const T = "0x1111111111111111111111111111111111111111";
const meta = { [T]: { symbol: "TKN", decimals: 18 }, [pf.CHAIN.USDC]: { symbol: "USDC", decimals: 6 } };
const sqrtAtTick = t => BigInt(Math.round(Math.pow(1.0001, t / 2) * 2 ** 96));
function slice(id, lo, hi, tick) {
  return { id: String(id), dex: "v4", venue: "Uniswap v4", m: { addr: pf.CHAIN.POSITION_MANAGER }, mintBlock: 5, pool: "0xp",
    key: { currency0: T, currency1: pf.CHAIN.USDC, fee: 10000, hooks: pf.CHAIN.ZERO }, lo, hi, L: 10n ** 15n,
    ps: { sqrt: sqrtAtTick(tick), tick, lpFee: 10000 } };
}

await test("ladder row: quote-only below price is 'above' and PnL ≈ fees", () => {
  const tick = -276000;   // price above both slices: all USDC
  const list = [slice(1, -280000, -279000, tick), slice(2, -279000, -278000, tick)];
  const fees = { "v4:1": [0n, 2000000n], "v4:2": [0n, 0n] };   // 2 USDC unclaimed
  const r = pf.groupRow(list, fees, 30, { [T]: 10n ** 27n }, meta);
  assert.equal(r.state, "above");
  assert.equal(r.posCount, 2);
  close(r.valueUsd, r.depositUsd, 1e-9);   // nothing converted yet: value is the deposit
  close(r.feesUsd, 2, 1e-9);
  close(r.pnlUsd, 2, 1e-6);
  assert.ok(r.rangePct > 100);
  assert.equal(r.id, "v4-1");
});

await test("ladder row: price fell through is 'below', in between is 'in'", () => {
  const below = pf.groupRow([slice(1, -280000, -279000, -281000)], {}, 30, {}, meta);
  assert.equal(below.state, "below");
  assert.ok(below.rangePct < 0);
  const mid = pf.groupRow([slice(1, -280000, -279000, -279500)], {}, 30, {}, meta);
  assert.equal(mid.state, "in");
  close(mid.rangePct, 50, 1e-9);
  assert.equal(mid.feesUsd, null);   // fee read failed: unknown, not zero
});

await test("full-range position has no deposit / PnL", () => {
  const r = pf.groupRow([slice(1, -887200, 887200, 0)], {}, 30, {}, meta);
  assert.equal(r.depositUsd, null);
  assert.equal(r.pnlUsd, null);
});

await test("range change notifications only on a change", () => {
  const s = { states: { "v4-1": "in", "v4-2": "above" } };
  const ch = pf.rangeChanges(s, [{ id: "v4-1", state: "above" }, { id: "v4-2", state: "above" }, { id: "v4-3", state: "in" }]);
  assert.deepEqual(ch.map(c => [c.row.id, c.from, c.to]), [["v4-1", "in", "above"]]);
  assert.deepEqual(s.states, { "v4-1": "above", "v4-2": "above", "v4-3": "in" });
});

await test("wallet must be an address, never a key", () => {
  assert.ok(pf.validWallet("0x915a96035a5bb6ae796b50520e9d20e8b015067d"));
  assert.ok(!pf.validWallet("0x" + "a".repeat(64)));
  assert.ok(!pf.validWallet(""));
});

const poolRow = over => ({ symbol: "TKN", token: T, lpFeePct: 1, ageHours: 30, tvlUsd: 20000, vol: { "1h": 2000, "24h": 60000 },
  chg: { "1h": 1, "6h": 2, "24h": 3 }, txns: { h1: { buys: 10, sells: 10 } }, mcapUsd: 300000, hooked: false, ...over });

await test("entry check: OPEN, WAIT, SKIP, CAREFUL", () => {
  const ok = poolRow({});
  assert.equal(pool.evaluate(ok).level, "OPEN");
  close(ok.feePace, 3, 1e-9);                                   // 60000 × 1% / 20000 per day
  assert.equal(pool.evaluate(poolRow({ chg: { "1h": 8, "6h": 0 } })).level, "WAIT");   // pumped: wait for a dip
  assert.equal(pool.evaluate(poolRow({ lpFeePct: 0 })).level, "SKIP");
  assert.equal(pool.evaluate(poolRow({ tvlUsd: null })).level, "WAIT");
  assert.equal(pool.evaluate(poolRow({ vol: { "1h": 0, "24h": 10000 } })).level, "WAIT");   // 0.5%/day
  assert.equal(pool.evaluate(poolRow({ tvlUsd: 9000, vol: { "1h": 0, "24h": 30000 } })).level, "CAREFUL");   // thin TVL flag
  assert.equal(pool.evaluate(poolRow({ hooked: true })).level, "CAREFUL");
  const young = poolRow({ ageHours: 2, vol: { "1h": 0, "24h": 6000 } });   // 2h of fees paced to a day
  pool.evaluate(young);
  close(young.feePace, 3.6, 1e-9);
});

await test("clones: every token but the oldest is flagged", () => {
  const rows = [poolRow({ token: "0xa", ageHours: 100 }), poolRow({ token: "0xb", ageHours: 2 }), poolRow({ symbol: "X", token: "0xc" })];
  pool.markClones(rows);
  assert.equal(rows[0].clone, undefined);
  assert.equal(rows[1].clone.others, 1);
  assert.equal(rows[2].clone, undefined);
});

await test("widget parameter", () => {
  assert.deepEqual(pool.parseParam("HYPE 500K lolos"), { hype: true, minMcap: 500000, passOnly: true });
  assert.deepEqual(pool.parseParam(""), { hype: false, minMcap: 0, passOnly: false });
  assert.equal(pool.parseParam("2m").minMcap, 2e6);
});

await test("widgets build for every size", async () => {
  for (const fam of ["small", "medium", "large"]) {
    const env = await runScript(POOL, { fetchImpl: noNet, runsInWidget: true, widgetFamily: fam, expose: ["buildWidget", "evaluate"] });
    const rows = [poolRow({ id: "0x" + "1".repeat(64), venue: "Uniswap v4", quoteSymbol: "USDC" })];
    for (const r of rows) r.verdict = env.exposed.evaluate(r);
    const w = env.exposed.buildWidget({ rows, at: Date.now() }, { hype: false, passOnly: false });
    assert.match(widgetHtml(w, fam), /TKN/);
    const p = await runScript(PF, { fetchImpl: noNet, runsInWidget: true, widgetFamily: fam, expose: ["buildWidget"] });
    const row = { id: "v4-1", pool: "0xp", symbol: "TKN", quoteSymbol: "USDC", posCount: 3, state: "below", rangePct: -5, valueUsd: 90, pnlPct: -12, pnlUsd: -12,
      feesUsd: 1, feePctDay: 0.5, ageHours: 30 };
    const pw = p.exposed.buildWidget({ wallet: "0x915a96035a5bb6ae796b50520e9d20e8b015067d", at: Date.now(), rows: [row], valueUsd: 90, pnlUsd: -12, pnlPct: -12,
      feesUsd: 1, walletUsd: 5, leftoverUsd: 2, netWorthUsd: 98, inRange: 0, nfts: 3, balances: { usdc: 5, hype: 0.01, whype: 0 } });
    const html = widgetHtml(pw, fam);
    assert.match(html, /NET WORTH/);
    assert.match(html, /\$98\.00/);
    assert.match(html, /0\/1/);
    if (fam === "large") { assert.match(html, /FEE%\/D/); assert.match(html, /1\.3d/); assert.match(html, /<svg/); }
  }
});

console.log(`\n${n} tests OK`);
