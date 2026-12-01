// Flip bid -> ask (mechanism from dlmm-flip-terminal / flip-bot): a USDG ladder the price fell all the way
// through is all token now. Close it and put that token in a token-only ladder ABOVE the price, same slice
// count and depth, weights 1:2:...:n (heaviest furthest from the price, like DLMM's BidAsk). It sells back
// as the price comes up, earning fees on the way, instead of a market sale.
// (ask -> bid is a re-entry: close, sell what token is left, USDG ladder below the price: reenter.mjs --reopen)
//
//   node flip.mjs --ids 1,2,3 [--slices n] [--bottom 60] [--force] [--dry-run --owner 0x..]
//
// Refuses (notReady) while the slices still hold USDG on chain (the price has not gone through all of them),
// unless --force. One JSON line on stdout: {ok, steps, positions (new ids), depositToken, depositUsd...}.
import { progress } from "./progress.mjs";
import { args, done, fail, pickTradeProvider, loadSigner, quoteSide, slot0, planLadder, openCalldata, approvalTxs, sendTx,
  deadline, mintedIds, positionInfo, positionAmounts, waitForBalance, rawPrice01, POSITION_MANAGER } from "./lib.mjs";
import { closePositions } from "./close.mjs";

const a = args();
const out = { ok: false, steps: [] };
try {
  const dry = !!a["dry-run"];
  const signer = dry ? null : loadSigner((await pickTradeProvider()));
  if (!dry && !signer) throw new Error("no RH_PRIVATE_KEY in .env");
  const owner = (dry ? String(a.owner || "") : signer.address).toLowerCase();
  const ids = String(a.ids || "").split(",").filter(Boolean).map(x => BigInt(x));
  if (!ids.length) throw new Error("--ids required");
  const pr = signer ? signer.provider : await pickTradeProvider();

  out.step = "read";
  const ps = await Promise.all(ids.map(id => positionInfo(pr, id)));
  const pools = [...new Set(ps.map(p => p.poolId))];
  if (pools.length !== 1) throw new Error("flip works on one ladder (one pool) at a time");
  const poolId = pools[0], key = ps[0].key, q = quoteSide(key);
  if (q === null) throw new Error("pool has no USDG / ETH side");
  const quote = q === 0 ? key.currency0 : key.currency1, token = q === 0 ? key.currency1 : key.currency0;
  const tokenIsC0 = q === 1;
  const s0 = await slot0(pr, poolId);
  let qHeld = 0n, tHeld = 0n;
  for (const p of ps) {
    const am = positionAmounts(p, s0.sqrtPriceX96);
    qHeld += q === 0 ? am.amount0 : am.amount1;
    tHeld += q === 0 ? am.amount1 : am.amount0;
  }
  // value both sides in quote to see how much USDG is still in there
  const p01 = rawPrice01(s0.sqrtPriceX96);
  const tInQ = tokenIsC0 ? Number(tHeld) * p01 : Number(tHeld) / p01;
  const qShare = Number(qHeld) / (Number(qHeld) + tInQ || 1);
  if (!a.force && qShare > 0.01) {
    done({ ok: false, notReady: true, step: "read",
      error: `belum ketembus semua di chain: ${(qShare * 100).toFixed(1)}% masih USDG. Nunggu harga turun lewat ladder (atau --force).` });
    process.exit(0);
  }
  if (tHeld <= 0n) throw new Error("ladder nggak pegang token: nggak ada yang di-flip");
  const lo = Math.min(...ps.map(p => p.tickLower)), hi = Math.max(...ps.map(p => p.tickUpper));
  const depth = Number(a.bottom) || Math.min(95, Math.max(5, (1 - Math.pow(1.0001, -(hi - lo))) * 100));
  const shape = { slices: Number(a.slices || ids.length), top: 0, bottom: depth };

  if (dry) {
    out.step = "close";
    const c = await closePositions({ ids, dry: true, owner });
    out.steps.push({ step: "close", simulated: c.tx.simulated });
    const plan = planLadder(key, s0.tick, tHeld, tokenIsC0, shape);
    out.steps.push({ step: "flip", note: `ask ${plan.slices.length} slice di atas harga, sampai +${(100 / (1 - plan.realEnd / 100) - 100).toFixed(0)}%` });
    delete out.step;
    done({ ...out, ok: true, dryRun: true, to: "ask", depositToken: tHeld,
      note: "simulasi close lolos; ask dihitung dari token di ladder sekarang (fee belum masuk hitungan)" });
    process.exit(0);
  }

  out.step = "close";
  const c = await closePositions({ ids, owner, signer });
  out.steps.push({ step: "close", hash: c.tx.hash });
  const tokOut = c.received[token] || 0n;
  out.quoteBack = c.received[quote] || 0n;                     // fees / dust in USDG stay in the wallet
  if (tokOut <= 0n) throw new Error("close nggak balikin token: nggak ada yang di-flip");

  out.step = "flip";
  progress("nunggu token hasil close kebaca di wallet…");
  const bal = await waitForBalance(pr, token, owner, tokOut);   // the close is mined; the node may lag
  const dep = bal < tokOut ? bal : tokOut;
  if (dep <= 0n) throw new Error("RPC belum lihat token dari close (node ketinggalan); coba Flip lagi sebentar");
  const s1 = await slot0(pr, poolId);
  const plan = planLadder(key, s1.tick, dep, tokenIsC0, shape);
  const total = plan.slices.reduce((s, x) => s + x.amount, 0n);
  progress(`pasang token jadi ask ${plan.slices.length} slice DI ATAS harga…`);
  for (const t of await approvalTxs(pr, owner, token, POSITION_MANAGER, total)) out.steps.push({ step: "approve", ...(await sendTx(signer, t)) });
  const tx = openCalldata(key, plan, tokenIsC0, owner, deadline());
  const r = await sendTx(signer, { ...tx, to: POSITION_MANAGER, label: `ask ${plan.slices.length} slices` }, { retries: 3 });
  const minted = mintedIds(r.logs, owner);
  out.steps.push({ step: "flip", hash: r.hash, positions: minted });
  out.positions = minted;
  out.depositToken = total;
  out.to = "ask";
  out.ok = true;
  delete out.step;
  done(out);
} catch (e) { fail(e, { step: out.step, steps: out.steps }); }
