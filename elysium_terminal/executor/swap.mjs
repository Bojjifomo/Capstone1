// Sell the non-quote token of a pool back to USDC / HYPE / WHYPE.
//   node swap.mjs --pool 0x.. --amount <raw|all|NN%> [--slippage 1] [--via auto|kyber|pool] [--maxbelow 15]
//                 [--maxloss 5] [--routes id,id,..] [--dry-run --owner 0x..]
// Like a swap on KyberSwap or Uniswap: KyberSwap's aggregator (keyless, chain slug "elysium") quotes the
// sale across every DEX on Elysium, and the order fills at that quote minus --slippage or reverts.
// It is compared with the Uniswap pools below and the better one is used (--via auto). A quote more
// than --maxbelow % under the position pool's price is refused (a rugged or broken route).
// minOut = pool price x (1 - fee) x (1 - maxloss). A worse sale reverts in simulation and is not sent.
// --routes: other v4 pools of the same token. Each is quoted (V4 Quoter, eth_call) and the sale goes
// where it returns the most, through HYPE / USDC and back to the position's quote if that pays more.
import { pathToFileURL } from "node:url";
import { ethers, args, done, fail, progress, tradeProvider, loadSigner, describePool, slot0, quoteSide, quoteSymbol, balanceOf, approvalTxs, erc20Approval,
  receivedFromLogs, nativeDelta,
  swapCalldataV4, swapCalldataV3Router, swapCalldataV3Universal, sendTx, deadline, minOutFor, v3LpFee,
  UNIVERSAL_ROUTER, ZERO, USDC, WHYPE } from "./lib.mjs";

// Exact-in swap through one pool, either direction. minOut = pool price x (1 - fee) x (1 - maxLossPct).
// Returns what actually arrived (balance difference), not the quote.
export async function swapInPool({ signer, owner, desc, zeroForOne, amount, maxLossPct = 5, dry = false, label = "swap", partial = true }) {
  const pr = signer ? signer.provider : tradeProvider();
  const key = desc.key;
  const tokenIn = (zeroForOne ? key.currency0 : key.currency1).toLowerCase();
  const tokenOut = (zeroForOne ? key.currency1 : key.currency0).toLowerCase();
  amount = BigInt(amount);
  if (amount <= 0n) return { skipped: "nothing to swap", steps: [] };
  const s0 = await slot0(pr, desc.dex === "v4" ? desc.pool : key.pool, desc.dex);
  let feeFrac;
  if (desc.dex === "v4") {
    const pf = zeroForOne ? s0.protocolFee & 0xfff : (s0.protocolFee >> 12) & 0xfff;
    feeFrac = ((s0.lpFee || key.fee || 0) + pf) / 1e6;
  } else {
    feeFrac = v3LpFee(key.fee, s0.protocolFee, zeroForOne) / 1e6;
  }
  const { minOut, expected } = minOutFor(amount, zeroForOne, s0.sqrtPriceX96, feeFrac, maxLossPct);
  if (minOut <= 0n) throw new Error("swap too small to price");
  const steps = [];
  const dl = deadline();
  let tx, to;
  if (desc.dex === "v4") {
    for (const t of await approvalTxs(pr, owner, tokenIn, UNIVERSAL_ROUTER, amount)) steps.push(dry ? { label: t.label, needed: true } : await sendTx(signer, t));
    tx = swapCalldataV4(key, zeroForOne, amount, minOut, dl);
    to = UNIVERSAL_ROUTER;
  } else if (desc.swap === "router") {
    for (const t of await erc20Approval(pr, owner, tokenIn, desc.router, amount, "approve → SwapRouter")) steps.push(dry ? { label: t.label, needed: true } : await sendTx(signer, t));
    tx = swapCalldataV3Router(key, tokenIn, tokenOut, amount, minOut, owner, dl);
    to = desc.router;
  } else {
    for (const t of await approvalTxs(pr, owner, tokenIn, UNIVERSAL_ROUTER, amount)) steps.push(dry ? { label: t.label, needed: true } : await sendTx(signer, t));
    tx = swapCalldataV3Universal(key, tokenIn, tokenOut, amount, minOut, owner, dl);
    to = UNIVERSAL_ROUTER;
  }
  if (dry && steps.length) return { steps, minOut, expected, tokenOut, note: "approvals missing, so the swap itself was not simulated" };
  const build = amt => {
    const m = minOutFor(amt, zeroForOne, s0.sqrtPriceX96, feeFrac, maxLossPct).minOut;
    const t = desc.dex === "v4" ? swapCalldataV4(key, zeroForOne, amt, m, dl)
      : desc.swap === "router" ? swapCalldataV3Router(key, tokenIn, tokenOut, amt, m, owner, dl)
      : swapCalldataV3Universal(key, tokenIn, tokenOut, amt, m, owner, dl);
    return { ...t, to, minOut: m };
  };
  const nativeBefore = tokenOut === ZERO ? await balanceOf(pr, ZERO, owner) : 0n;
  let sell = amount, r;
  try {
    // retries: the token may have landed one block ago (close + sell) and the node can lag
    r = await sendTx(signer, { ...tx, to, label }, { dryRun: dry, from: owner, retries: 3 });
  } catch (e) {
    if (!partial || !/would revert/.test(e.message)) throw e;
    // A revert because the wallet does not hold the amount is not a thin pool: say so.
    const held = await balanceOf(pr, tokenIn, owner);
    if (held < amount) throw new Error(`${label}: saldo ${tokenIn === ZERO ? "HYPE" : "token"} di wallet kurang (punya ${held}, mau jual ${amount})`);
    // The whole amount would land more than maxLoss under the pool price (thin pool, big ladder):
    // sell the biggest part that stays inside it. Binary search on simulations, nothing sent.
    let lo = 0n, hi = amount;
    for (let i = 0; i < 8 && hi - lo > amount / 200n; i++) {
      const mid = (lo + hi) / 2n;
      if (mid <= 0n) break;
      const t = build(mid);
      try { await pr.call({ from: owner, to: t.to, data: t.data, value: t.value || 0n }); lo = mid; } catch { hi = mid; }
    }
    if (lo <= 0n || build(lo).minOut <= 0n) {
      throw new Error(`${label}: semua ukuran jatuh > ${maxLossPct}% di bawah harga pool (pool terlalu tipis), token tetap di wallet`);
    }
    sell = lo;
    progress(`jual sebagian: ${Number(sell * 1000n / amount) / 10}% (sisanya bakal jatuh > ${maxLossPct}% di bawah harga pool)`);
    r = await sendTx(signer, { ...build(sell), label: `${label} (sebagian)` }, { dryRun: dry, from: owner, retries: 2 });
  }
  steps.push(r);
  const got = dry ? null : tokenOut === ZERO ? await nativeDelta(pr, owner, r, nativeBefore)
    : receivedFromLogs(r.logs, owner, [tokenOut])[tokenOut];
  const left = amount - sell;
  return { steps, hash: r.hash, minOut, expected, received: got, tokenOut, feeFrac, sold: sell, left,
    note: left > 0n ? `jual ${Number(sell * 1000n / amount) / 10}% (sisanya bakal jatuh > ${maxLossPct}% di bawah harga pool); sisa token di wallet` : undefined };
}

export async function sellViaPools({ signer, owner, pool, amount, maxLossPct = 5, dry = false, routes = [], targetOut = null }) {
  const pr = signer ? signer.provider : tradeProvider();
  const desc = await describePool(pr, pool);
  const key = desc.key;
  const q = quoteSide(key);
  if (q === null) throw new Error("pool has no USDC / HYPE side");
  const token = (q === 0 ? key.currency1 : key.currency0).toLowerCase();
  const poolQuote = (q === 0 ? key.currency0 : key.currency1).toLowerCase();
  const quote = targetOut ? String(targetOut).toLowerCase() : poolQuote;
  if (amount === "all" || amount == null) amount = await balanceOf(pr, token, owner);
  amount = BigInt(amount);
  if (amount <= 0n) return { skipped: "nothing to sell", steps: [] };
  const direct = () => swapInPool({ signer, owner, desc, zeroForOne: token === key.currency0.toLowerCase(), amount, maxLossPct, dry, label: "sell token" });
  let plan = null;
  try { plan = await bestRoute(pr, desc, token, quote, amount, routes); } catch (e) { plan = null; }
  if (!plan || (plan.same && quote === poolQuote)) return { ...(await direct()), quote: poolQuote };
  progress(plan.text);
  const r1 = await swapInPool({ signer, owner, desc: plan.desc, zeroForOne: token === plan.desc.key.currency0.toLowerCase(), amount, maxLossPct, dry, label: `sell token (${plan.via})` });
  if (!plan.hop) return { ...r1, quote, route: plan.text };
  const mid = dry ? plan.midOut : r1.received;
  if (!mid || mid <= 0n) return { ...r1, quote, route: plan.text, received: 0n, note: `kejual ke ${quoteSymbol(plan.midToken)}, tapi jumlahnya nggak kebaca: cek wallet` };
  progress(`tuker ${quoteSymbol(plan.midToken)} → ${quoteSymbol(quote)}`);
  try {
    const r2 = await swapInPool({ signer, owner, desc: plan.hop, zeroForOne: plan.midToken === plan.hop.key.currency0.toLowerCase(), amount: mid, maxLossPct, dry,
      label: `swap ${quoteSymbol(plan.midToken)} → ${quoteSymbol(quote)}`, partial: false });
    return { steps: [...r1.steps, ...r2.steps], hash: r2.hash || r1.hash, received: r2.received, tokenOut: quote, quote, sold: r1.sold, left: r1.left,
      route: plan.text, note: r1.note };
  } catch (e) {
    // The token is sold; only the hop back failed. Nothing is lost: the HYPE / USDC stays in the wallet.
    return { ...r1, quote, route: plan.text, received: 0n,
      note: `token kejual ke ${quoteSymbol(plan.midToken)}, tapi tuker ke ${quoteSymbol(quote)} gagal (${String(e.message).slice(0, 120)}): ${quoteSymbol(plan.midToken)} ada di wallet` };
  }
}

// ----------------------------------------------------------- KyberSwap ----
export const KYBER_API = "https://aggregator-api.kyberswap.com/elysium/api/v1";   // chain slug, not the id
const KYBER_CLIENT = "elysium-terminal";                                          // required header, not a secret
const KYBER_NATIVE = "0xEeeeeEeeeEeEeeEeEeEeeEEEeeeeEeeeeeeeEEeE";
const kyberAddr = a => String(a).toLowerCase() === ZERO ? KYBER_NATIVE : a;

async function kyberCall(path, body) {
  const r = await fetch(KYBER_API + path, {
    method: body ? "POST" : "GET", body: body ? JSON.stringify(body) : undefined, signal: AbortSignal.timeout(25000),
    headers: { "Content-Type": "application/json", Accept: "application/json", "x-client-id": KYBER_CLIENT },
  });
  let j = null;
  try { j = await r.json(); } catch { /* below */ }
  // A 200 with a non-zero code is still a failure ("no route").
  if (!j || j.code !== 0) throw new Error(`KyberSwap: ${(j && j.message) || "HTTP " + r.status}`);
  return j.data;
}

export async function kyberQuote(tokenIn, tokenOut, amountIn) {
  const d = await kyberCall(`/routes?tokenIn=${kyberAddr(tokenIn)}&tokenOut=${kyberAddr(tokenOut)}&amountIn=${amountIn}&gasInclude=true`);
  const rs = d && d.routeSummary;
  if (!rs || !rs.amountOut || !d.routerAddress) throw new Error("KyberSwap: no route");
  const pools = (rs.route || []).flat().map(h => h && h.exchange).filter(Boolean);
  return { routeSummary: rs, router: d.routerAddress, out: BigInt(rs.amountOut), dexes: [...new Set(pools)] };
}

async function kyberBuild(routeSummary, owner, slippagePct) {
  const d = await kyberCall("/route/build", {
    routeSummary, sender: owner, recipient: owner,
    slippageTolerance: Math.max(1, Math.round(slippagePct * 100)),   // basis points
    deadline: Math.floor(Date.now() / 1000) + 1200, source: KYBER_CLIENT,
  });
  if (!d || !d.data || !d.routerAddress) throw new Error("KyberSwap: no calldata");
  return { to: d.routerAddress, data: d.data, value: BigInt(d.transactionValue || 0), minOut: d.amountOut ? BigInt(d.amountOut) * BigInt(Math.round((100 - slippagePct) * 100)) / 10000n : null };
}

async function kyberSell({ signer, owner, token, quote, amount, k, slippagePct, dry }) {
  const pr = signer ? signer.provider : tradeProvider();
  const steps = [];
  const tx = await kyberBuild(k.routeSummary, owner, slippagePct);
  for (const t of await erc20Approval(pr, owner, token, tx.to, amount, "approve token → KyberSwap")) steps.push(dry ? { label: t.label, needed: true } : await sendTx(signer, t));
  if (dry && steps.length) return { steps, via: "kyber", expected: k.out, note: "approve ke KyberSwap belum ada, jadi swap-nya belum disimulasikan" };
  const nativeBefore = quote === ZERO ? await balanceOf(pr, ZERO, owner) : 0n;
  const r = await sendTx(signer, { ...tx, label: "swap KyberSwap" }, { dryRun: dry, from: owner, retries: 3 });
  steps.push(r);
  const got = dry ? null : quote === ZERO ? await nativeDelta(pr, owner, r, nativeBefore) : receivedFromLogs(r.logs, owner, [quote])[quote];
  return { steps, hash: r.hash, received: got, expected: k.out, tokenOut: quote, sold: amount, left: 0n, via: "kyber" };
}

const human = (raw, tok) => (Number(raw) / 10 ** (tok === USDC ? 6 : 18)).toPrecision(5) + " " + quoteSymbol(tok);

// The sale used by close+swap, re-entry, leftovers, Cleanup and the Swap button.
// When targetOut is USDC (default for direct shitcoin sales), sells directly into USDC via KyberSwap
// (single tx across all DEXes) or falls back to Uniswap pools / multi-hop.
export async function sellToken({ signer, owner, pool = null, token: tokenArg = null, targetOut = null, amount, maxLossPct = 5, dry = false, routes = [],
  slippagePct = 1, via = "auto", maxBelowPct = 15 }) {
  const pr = signer ? signer.provider : tradeProvider();
  let desc = null, poolQuote = null, token = tokenArg ? String(tokenArg).toLowerCase() : null;
  if (pool) {
    desc = await describePool(pr, pool);
    const q = quoteSide(desc.key);
    if (q === null) throw new Error("pool has no USDC / HYPE side");
    token = token || (q === 0 ? desc.key.currency1 : desc.key.currency0).toLowerCase();
    poolQuote = (q === 0 ? desc.key.currency0 : desc.key.currency1).toLowerCase();
  }
  if (!token) throw new Error("--pool or --token required");
  const quote = targetOut ? String(targetOut).toLowerCase() : (poolQuote || USDC);
  if (amount === "all" || amount == null) amount = await balanceOf(pr, token, owner);
  amount = BigInt(amount);
  if (amount <= 0n) return { skipped: "nothing to sell", steps: [] };
  const pools = () => {
    if (!desc) throw new Error("tidak ada pool Uniswap untuk fallback (pakai KyberSwap)");
    return sellViaPools({ signer, owner, pool, amount, maxLossPct, dry, routes, targetOut: quote });
  };
  if (via === "pool") return pools();

  let k = null, kErr = null;
  try { k = await kyberQuote(token, quote, amount); } catch (e) { kErr = e.message; }
  if (!k) {
    if (via === "kyber" || !desc) throw new Error(kErr || "KyberSwap: no route");
    progress(`KyberSwap nggak ada rute (${String(kErr).slice(0, 80)}), pakai pool Uniswap`);
    return pools();
  }
  // What the same amount fetches in the Uniswap pools (quotes only), to compare.
  let poolOut = null;
  if (desc) {
    try {
      const plan = await bestRoute(pr, desc, token, quote, amount, routes);
      if (plan) poolOut = plan.final ?? null;
      if (poolOut === null && desc.dex === "v4" && quote === poolQuote) poolOut = await quoteV4(pr, desc.key, token === desc.key.currency0.toLowerCase(), amount);
    } catch { /* Kyber alone */ }
  }
  if (via === "auto" && poolOut && k.out * 10000n < poolOut * 10025n && quote === poolQuote) {
    progress(poolOut >= k.out ? `pool Uniswap ≈ ${human(poolOut, quote)} ≥ KyberSwap ≈ ${human(k.out, quote)}: lewat pool`
      : `KyberSwap ≈ ${human(k.out, quote)} cuma < 0,25% di atas pool Uniswap ≈ ${human(poolOut, quote)}: lewat pool (nggak perlu approve baru)`);
    return pools();
  }
  // Sanity against the market: when selling to the pool's own quote, compare vs pool slot0;
  // when selling cross-quote (e.g. HYPE pool token → USDC), compare vs poolOut if quoted.
  let market = 0;
  if (desc && quote === poolQuote) {
    const s0 = await slot0(pr, desc.dex === "v4" ? desc.pool : desc.key.pool, desc.dex);
    market = minOutFor(amount, token === desc.key.currency0.toLowerCase(), s0.sqrtPriceX96, 0, 0).expected;
  } else if (poolOut) {
    market = Number(poolOut);
  }
  const worst = Number(k.out) * (1 - slippagePct / 100);
  const below = market > 0 ? (1 - worst / market) * 100 : 0;
  progress(`KyberSwap ≈ ${human(k.out, quote)} (min ${human(BigInt(Math.floor(worst)), quote)}, slippage ${slippagePct}%)`
    + `${poolOut ? ` vs pool ≈ ${human(poolOut, quote)}` : ""}${market > 0 ? ` · ${below > 0 ? below.toFixed(1) + "% di bawah" : "di atas"} harga pool` : ""}${k.dexes.length ? " · " + k.dexes.slice(0, 3).join(", ") : ""}`);
  if (market > 0 && below > maxBelowPct) {
    const msg = `KyberSwap cuma bayar ${below.toFixed(1)}% di bawah harga pool (batas ${maxBelowPct}%)`;
    if (via === "kyber" || !desc) throw new Error(msg + ": nggak dijual");
    progress(msg + ", coba lewat pool");
    return pools();
  }
  const r = await kyberSell({ signer, owner, token, quote, amount, k, slippagePct, dry });
  return { ...r, quote, route: `KyberSwap (${k.dexes.join(", ") || "aggregator"})` };
}

// Liquid HYPE / USDC pools (v4) for the second hop. Checked on chain Dec 2026 (TVL ≈ $886k, $155k, $120k).
export const HOP_POOLS = [
  "0x7bc032d75b742560db1a08dad3599623e39beae42856b592e132c0b498a62752",   // USDC / WHYPE
  "0xf3ac4f8eedc7d6f26e56d6d41955216fe2a2530891a565e53db50e4b6d186573",   // USDC / HYPE
  "0xb3032695ffb0a66e6342876dd2386835471466cb2bb70f341947d98a69e265cc",   // USDC / HYPE
];
export const V4_QUOTER = "0x379f556c5a748bd7cc9baf0f7a344094ac1814f5";
const quoterIface = new ethers.Interface(["function quoteExactInputSingle(((address,address,uint24,int24,address),bool,uint128,bytes)) returns (uint256,uint256)"]);

export async function quoteV4(pr, key, zeroForOne, amount) {
  try {
    const data = quoterIface.encodeFunctionData("quoteExactInputSingle", [[[key.currency0, key.currency1, key.fee, key.tickSpacing, key.hooks || ZERO], zeroForOne, amount, "0x"]]);
    return quoterIface.decodeFunctionResult("quoteExactInputSingle", await pr.call({ to: V4_QUOTER, data }))[0];
  } catch { return null; }
}

// Where `amount` of `token` returns the most `quote`: the position's own pool, another pool of the
// same token, or a pool in the other quote (USDC <-> HYPE / WHYPE) followed by a hop. Quotes only.
export async function bestRoute(pr, mainDesc, token, quote, amount, routes = []) {
  const isQuote = a => [USDC, ZERO, WHYPE].includes(a);
  const cands = [];
  const seen = new Set();
  for (const id of [mainDesc.pool, ...routes]) {
    const pid = String(id || "").toLowerCase();
    if (!/^0x[0-9a-f]{64}$/.test(pid) || seen.has(pid)) continue;
    seen.add(pid);
    let d;
    try { d = pid === String(mainDesc.pool).toLowerCase() ? mainDesc : await describePool(pr, pid); } catch { continue; }
    if (d.dex !== "v4") continue;
    const c0 = d.key.currency0.toLowerCase(), c1 = d.key.currency1.toLowerCase();
    if (c0 !== token && c1 !== token) continue;
    const other = c0 === token ? c1 : c0;
    if (!isQuote(other)) continue;
    cands.push({ desc: d, other, main: pid === String(mainDesc.pool).toLowerCase() });
  }
  if (!cands.length) return null;
  const hops = {};
  const hopFor = async (from, amt) => {   // best pool from `from` to `quote` for amt
    let best = null;
    for (const id of HOP_POOLS) {
      const d = hops[id] || (hops[id] = await describePool(pr, id).catch(() => null));
      if (!d) continue;
      const c0 = d.key.currency0.toLowerCase(), c1 = d.key.currency1.toLowerCase();
      if (!((c0 === from && c1 === quote) || (c1 === from && c0 === quote))) continue;
      const out = await quoteV4(pr, d.key, c0 === from, amt);
      if (out && (!best || out > best.out)) best = { desc: d, out };
    }
    return best;
  };
  let best = null, mainOut = null;
  for (const c of cands) {
    const out = await quoteV4(pr, c.desc.key, token === c.desc.key.currency0.toLowerCase(), amount);
    if (!out) continue;
    let final = out, hop = null;
    if (c.other !== quote) {
      const h = await hopFor(c.other, out);
      if (!h) continue;
      final = h.out; hop = h.desc;
    }
    if (c.main) mainOut = final;
    if (!best || final > best.final) best = { ...c, out, final, hop };
  }
  if (!best) return null;
  // Stay in the position's pool unless another route pays at least 0.5% more.
  if (best.main || (mainOut && best.final * 1000n <= mainOut * 1005n)) return { same: true, final: mainOut ?? best.final };
  const f = Number(best.desc.key.fee);
  const fee = f & 0x800000 ? "fee dinamis" : `fee ${f / 1e4}%`;
  const via = best.hop ? `pool ${quoteSymbol(best.other)} (${fee}) → ${quoteSymbol(quote)}` : `pool ${quoteSymbol(quote)} lain (${fee})`;
  const gain = mainOut ? ` vs ${fmt(mainOut, quote)} di pool posisi` : " · pool posisi nggak bisa jual";
  return { same: false, desc: best.desc, hop: best.hop, midToken: best.other, midOut: best.out, final: best.final, mainOut, via,
    text: `rute terbaik: lewat ${via} ≈ ${fmt(best.final, quote)}${gain}` };
}
const fmt = (raw, token) => `${(Number(raw) / 10 ** (token === USDC ? 6 : 18)).toPrecision(5)} ${quoteSymbol(token)}`;

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const a = args();
  try {
    const dry = !!a["dry-run"];
    const signer = dry ? null : loadSigner(tradeProvider());
    if (!dry && !signer) throw new Error("no ELYSIUM_PRIVATE_KEY in .env");
    const owner = dry ? a.owner : signer.address;
    const pool = a.pool ? String(a.pool) : null;
    const tokenArg = a.token ? String(a.token).toLowerCase() : null;
    const targetOut = String(a.to || "usdc").toLowerCase() === "quote" ? null : USDC;
    const resolveToken = async () => {
      if (tokenArg) return tokenArg;
      const pr = signer ? signer.provider : tradeProvider();
      const d = await describePool(pr, pool), q = quoteSide(d.key);
      return (q === 0 ? d.key.currency1 : d.key.currency0).toLowerCase();
    };
    let amount = a.amount || "all";
    if (a["cap-balance"] && amount !== "all") {
      // a leftover recorded earlier: never more than what the wallet holds now (sold by hand meanwhile)
      const pr = signer ? signer.provider : tradeProvider();
      const bal = await balanceOf(pr, await resolveToken(), owner);
      if (BigInt(amount) > bal) amount = bal;
    }
    const routes = String(a.routes || "").split(",").filter(Boolean);
    if (/^\d+(\.\d+)?%$/.test(String(amount))) {   // part of the balance
      const pr = signer ? signer.provider : tradeProvider();
      const bal = await balanceOf(pr, await resolveToken(), owner);
      amount = bal * BigInt(Math.round(parseFloat(amount) * 100)) / 10000n;
    }
    const r = await sellToken({ signer, owner, pool, token: tokenArg, targetOut, amount, maxLossPct: Number(a.maxloss || 5), dry, routes,
      slippagePct: Number(a.slippage || 1), via: String(a.via || "auto"), maxBelowPct: Number(a.maxbelow || 15) });
    done({ ok: true, dryRun: dry, ...r });
  } catch (e) { fail(e); }
}
