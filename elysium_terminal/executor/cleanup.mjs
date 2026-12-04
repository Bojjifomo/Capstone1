// Sell leftover tokens (from ladders) back to the pool's quote. USDC, HYPE and WHYPE are never sold.
//   node cleanup.mjs --tokens '[{"token":"0x..","pool":"0x..","valueUsd":12}]' [--minusd 1] [--maxloss 5] [--dry-run --owner 0x..]
import { args, done, fail, progress, tradeProvider, loadSigner, balanceOf, USDC, WHYPE, ZERO } from "./lib.mjs";
import { sellToken } from "./swap.mjs";

const a = args();
try {
  const dry = !!a["dry-run"];
  const signer = dry ? null : loadSigner(tradeProvider());
  if (!dry && !signer) throw new Error("no ELYSIUM_PRIVATE_KEY in .env");
  const owner = dry ? String(a.owner || "") : signer.address;
  const list = JSON.parse(a.tokens || "[]");
  const min = Number(a.minusd || 1);
  const res = [];
  for (const t of list) {
    const tok = String(t.token).toLowerCase();
    if ([USDC, WHYPE, ZERO].includes(tok)) continue;
    if ((t.valueUsd || 0) < min) { res.push({ token: tok, symbol: t.symbol, status: `skip: < $${min}` }); continue; }
    try {
      const bal = await balanceOf(signer ? signer.provider : tradeProvider(), tok, owner);
      if (bal === 0n) { res.push({ token: tok, symbol: t.symbol, status: "empty" }); continue; }
      progress(`jual ${t.symbol || tok.slice(0, 8)} → USDC`);
      const s = await sellToken({ signer, owner, pool: t.pool ? String(t.pool) : null, token: tok, targetOut: USDC, amount: bal, maxLossPct: Number(a.maxloss || 5), slippagePct: Number(a.slippage || 1), via: String(a.via || "auto"), maxBelowPct: Number(a.maxbelow || 15), dry });
      res.push({ token: tok, symbol: t.symbol, status: dry ? "would sell" : "sold", hash: s.hash, received: s.received, route: s.route, note: s.note });
    } catch (e) { res.push({ token: tok, symbol: t.symbol, status: "failed: " + String(e.message || e).slice(0, 160) }); }
  }
  done({ ok: true, dryRun: dry, tokens: res });
} catch (e) { fail(e); }
