// Close + swap, and optionally re-open, for one ladder.
//   node reenter.mjs --pool 0x.. --ids 1,2 [--maxloss 5] [--reopen --same | --reopen --slices 5 --top 0 --bottom 60] [--dry-run --owner 0x..]
// --same re-opens the shape that was closed (same widths, same split), quote-only, at the current price.
// --flip ask: the price fell through a quote-only position (it is all token now). Close it and re-open
//   that token, unsold, as a token-only range of the same shape just ABOVE the price (it sells back
//   into quote as the price recovers). --flip bid: the price ran up through a token-only range (it is
//   all quote now). Close it and re-open the quote as a quote-only range just BELOW the price.
//   Before anything is sent the positions are read on chain again: not fully crossed = notReady.
// Dry run stops after the close simulation: the sale depends on what the close returns.
import { args, done, fail, progress, tradeProvider, loadSigner, quoteSide, slot0, planLadder, planSame, openCalldataV4, openCalldataV3,
  approvalTxs, erc20Approval, sendTx, deadline, mintedIds, decimalsOf, ZERO, USDC, WHYPE, GAS_RESERVE, balanceOf } from "./lib.mjs";
import { describePool, positionInfo } from "./lib.mjs";
import { closePositions } from "./close.mjs";
import { sellToken } from "./swap.mjs";

const a = args();
const out = { ok: false, steps: [] };
try {
  const dry = !!a["dry-run"];
  const signer = dry ? null : loadSigner(tradeProvider());
  if (!dry && !signer) throw new Error("no ELYSIUM_PRIVATE_KEY in .env");
  const owner = (dry ? String(a.owner || "") : signer.address).toLowerCase();
  const ids = String(a.ids || "").split(",").filter(Boolean).map(x => BigInt(x));
  if (!ids.length || !a.pool) throw new Error("--pool and --ids required");
  const flipTo = a.flip ? String(a.flip) : null;
  if (flipTo && flipTo !== "ask" && flipTo !== "bid") throw new Error("--flip ask or bid");
  if (flipTo) {
    out.step = "check";
    const pr0 = signer ? signer.provider : tradeProvider();
    const d0 = await describePool(pr0, String(a.pool));
    const q0 = quoteSide(d0.key);
    if (q0 === null) throw new Error("pool has no USDC / HYPE side");
    const s00 = await slot0(pr0, d0.dex === "v4" ? d0.pool : d0.key.pool, d0.dex);
    // all token0 when the tick is under the range, all token1 when at or over its top
    const holds = o => s00.tick < o.tickLower ? 0 : s00.tick >= o.tickUpper ? 1 : null;
    const want = flipTo === "ask" ? (q0 === 0 ? 1 : 0) : q0;          // ask: all token · bid: all quote
    const olds = [];
    for (const id of ids) olds.push(await positionInfo(pr0, id, d0.dex, d0.manager));
    const off = olds.filter(o => holds(o) !== want);
    if (off.length) {
      done({ ok: false, notReady: true, steps: [], error: `belum ketembus semua on-chain (${off.length}/${olds.length} posisi): tidak dikirim, nunggu cek berikutnya` });
      process.exit(0);
    }
    progress(`cek on-chain: ${olds.length} posisi ketembus semua → flip ke ${flipTo}`);
  }
  if (a.reopen && a.same) {
    // Already sitting right next to the price in the same shape? Then closing and re-opening
    // would mint the very same ranges and only burn gas.
    out.step = "check";
    const pr0 = signer ? signer.provider : tradeProvider();
    const d0 = await describePool(pr0, String(a.pool));
    const q0 = quoteSide(d0.key);
    const olds = [];
    for (const id of ids) olds.push(await positionInfo(pr0, id, d0.dex, d0.manager));
    const s00 = await slot0(pr0, d0.dex === "v4" ? d0.pool : d0.key.pool, d0.dex);
    const outside = olds.every(o => s00.tick < o.tickLower || s00.tick >= o.tickUpper);
    if (q0 !== null && outside) {
      const want = planSame(d0.key, s00.tick, 10n ** 30n, q0 === 0, olds).slices.map(x => `${x.tickLower}:${x.tickUpper}`).sort().join();
      const have = olds.map(o => `${o.tickLower}:${o.tickUpper}`).sort().join();
      if (want === have) {
        done({ ok: true, noop: true, dryRun: dry, steps: [], note: "range sudah tepat di samping harga dengan bentuk yang sama, tidak ada yang diubah" });
        process.exit(0);
      }
    }
  }
  out.step = "close";
  progress(`close ${ids.length} NFT (fee ikut)`);
  const c = await closePositions({ pool: String(a.pool), ids, dry, owner });
  out.steps.push({ step: "close", hash: c.tx.hash, simulated: c.tx.simulated });
  const desc = c.desc;
  const key = desc.key;
  const q = quoteSide(key);
  if (q === null) throw new Error("pool has no USDC / HYPE side");
  const quote = (q === 0 ? key.currency0 : key.currency1).toLowerCase();
  const token = (q === 0 ? key.currency1 : key.currency0).toLowerCase();
  if (dry) {
    let ranges;
    if ((a.reopen && a.same) || flipTo) {
      const poolAddr = desc.dex === "v4" ? desc.pool : key.pool;
      const s0 = await slot0(signer ? signer.provider : tradeProvider(), poolAddr, desc.dex);
      const depC0 = flipTo === "ask" ? q !== 0 : q === 0;
      ranges = planSame(key, s0.tick, 10n ** 30n, depC0, c.positions).slices.map(x => [x.tickLower, x.tickUpper]);
    }
    done({ ok: true, dryRun: true, steps: out.steps, dex: desc.dex, ranges, note: "dry run stops after the close simulation" });
    process.exit(0);
  }
  out.step = "swap";
  const tokOut = c.received[token] || 0n;
  let quoteBack = c.received[quote] || 0n;
  progress(`close balikin: ${quoteBack > 0n ? "quote ✓" : "quote 0"}${tokOut > 0n ? " + token" : ""}`);
  if (flipTo) {
    out.steps.push({ step: "swap", skipped: "flip: token nggak dijual" });
  } else if (tokOut > 0n) {
    const toUsdc = !a.reopen && String(a.to || "usdc").toLowerCase() !== "quote";
    progress(toUsdc ? "jual token langsung ke USDC (KyberSwap / rute terbaik)" : "jual token yang keluar ke quote");
    // A sale that fails (pool too thin, price moved) does not stop the re-open, as in RH / DLMM:
    // the token stays in the wallet as a leftover the server retries and Cleanup can sell.
    try {
      const s = await sellToken({ signer, owner, pool: String(a.pool), targetOut: toUsdc ? USDC : null, amount: tokOut, maxLossPct: Number(a.maxloss || 5), slippagePct: Number(a.slippage || 1), via: String(a.via || "auto"), maxBelowPct: Number(a.maxbelow || 15),
        routes: String(a.routes || "").split(",").filter(Boolean) });
      out.steps.push({ step: "swap", hash: s.hash, received: s.received, sold: s.sold, left: s.left, note: s.note, route: s.route });
      if (!toUsdc || quote === USDC) quoteBack += s.received || 0n;
      if (s.left > 0n) out.leftover = { token, pool: String(a.pool).toLowerCase(), amount: s.left };
    } catch (e) {
      const msg = String(e.shortMessage || e.message).slice(0, 200);
      out.steps.push({ step: "swap", failed: msg });
      progress(`jual gagal: ${msg.slice(0, 120)} · token ditinggal, dicoba lagi nanti`);
      out.leftover = { token, pool: String(a.pool).toLowerCase(), amount: tokOut };
      out.saleError = msg;
    }
  } else {
    out.steps.push({ step: "swap", skipped: "nggak ada token keluar (posisi belum pernah kena harga)" });
  }
  out.quoteBack = quoteBack;
  if (flipTo === "ask") {
    // the token that came out (receipt), as token-only ranges of the same shape above the price
    out.step = "reopen";
    progress("buka token-only di atas harga (bentuk sama)");
    const pr = signer.provider;
    if (tokOut <= 0n) throw new Error("close nggak balikin token: nggak ada yang bisa di-flip");
    const poolAddr = desc.dex === "v4" ? desc.pool : key.pool;
    const s0 = await slot0(pr, poolAddr, desc.dex);
    const depC0 = q !== 0;
    const plan = planSame({ ...key, tickSpacing: key.tickSpacing || desc.key.tickSpacing }, s0.tick, tokOut, depC0, c.positions);
    out.ranges = plan.slices.map(x => [x.tickLower, x.tickUpper]);
    const total = plan.slices.reduce((t, x) => t + x.amount, 0n);
    const appr = desc.dex === "v4"
      ? await approvalTxs(pr, owner, token, desc.manager, total)
      : await erc20Approval(pr, owner, token, desc.manager, total, "approve token → NPM");
    for (const t of appr) out.steps.push({ step: "approve", ...(await sendTx(signer, t)) });
    const tx = desc.dex === "v4" ? openCalldataV4(key, plan, depC0, owner, deadline()) : openCalldataV3(key, plan, depC0, owner, deadline(), false);
    const r = await sendTx(signer, { ...tx, to: desc.manager, label: `flip → ask ${plan.slices.length} range` }, { retries: 3 });
    out.positions = mintedIds(r.logs, owner, desc.manager);
    out.steps.push({ step: "reopen", hash: r.hash, positions: out.positions });
    out.reopened = total;
    out.reopenedToken = Number(total) / 10 ** (await decimalsOf(pr, token));
    out.manager = desc.manager.toLowerCase();
    out.venue = desc.venue;
  } else if (a.reopen || flipTo === "bid") {
    out.step = "reopen";
    progress("buka lagi bentuk yang sama di harga sekarang");
    const pr = signer.provider;
    const poolAddr = desc.dex === "v4" ? desc.pool : key.pool;
    const s0 = await slot0(pr, poolAddr, desc.dex);
    const native = (desc.dex === "v4" && quote === ZERO) || (desc.dex === "v3" && quote === WHYPE && (await balanceOf(pr, WHYPE, owner)) < quoteBack);
    const reserve = native ? GAS_RESERVE : 0n;
    const dep = (native ? await balanceOf(pr, ZERO, owner) : quoteBack) - reserve;
    const use = native ? (quoteBack < dep ? quoteBack : dep) : quoteBack;
    if (use <= 0n) throw new Error("nothing came back to re-open with");
    const plan = (a.same || flipTo)
      ? planSame({ ...key, tickSpacing: key.tickSpacing || desc.key.tickSpacing }, s0.tick, use, q === 0, c.positions)
      : planLadder(key, s0.tick, use, q === 0, { slices: Number(a.slices || ids.length), top: Number(a.top || 0), bottom: Math.abs(Number(a.bottom || 60)) });
    out.ranges = plan.slices.map(x => [x.tickLower, x.tickUpper]);
    const total = plan.slices.reduce((s, x) => s + x.amount, 0n);
    const appr = native ? [] : (desc.dex === "v4"
      ? await approvalTxs(pr, owner, quote, desc.manager, total)
      : await erc20Approval(pr, owner, quote, desc.manager, total, "approve quote → NPM"));
    for (const t of appr) out.steps.push({ step: "approve", ...(await sendTx(signer, t)) });
    const tx = desc.dex === "v4" ? openCalldataV4(key, plan, q === 0, owner, deadline()) : openCalldataV3(key, plan, q === 0, owner, deadline(), native && quote === WHYPE);
    const r = await sendTx(signer, { ...tx, to: desc.manager, label: `re-open ${plan.slices.length} slices` }, { retries: 3 });
    out.positions = mintedIds(r.logs, owner, desc.manager);
    out.steps.push({ step: "reopen", hash: r.hash, positions: out.positions });
    out.reopened = total;
    out.reopenedQuote = Number(total) / 10 ** (await decimalsOf(pr, quote));
    out.manager = desc.manager.toLowerCase();
    out.venue = desc.venue;
  }
  // ok = everything asked for happened. A leftover after a close without re-open is not ok (yet):
  // the server retries the sale. A re-open that went through is ok, the leftover is reported.
  out.ok = !out.leftover || !!out.reopened;
  if (!out.ok) out.error = `closed, tapi token belum kejual: ${out.saleError || "sebagian sisa"}`;
  out.sent = out.steps.some(x => x.hash);
  delete out.step;
  done(out);
} catch (e) { fail(e, { step: out.step, steps: out.steps, leftover: out.leftover, quoteBack: out.quoteBack, sent: out.steps.some(x => x.hash) }); }
