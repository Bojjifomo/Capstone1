// Variables used by Scriptable.
// These must be at the very top of the file. Do not edit.
// icon-color: deep-green; icon-glyph: briefcase;
// ============================================================================
//  Elysium Portfolio : posisi LP wallet lu di Elysium (chain 99901) : BACA DOANG
//
//  Cuma butuh ALAMAT wallet (0x…), bukan private key. Nggak bisa kirim
//  transaksi: close / claim / re-entry / flip tetap dari Elysium Terminal di Mac.
//
//  Isinya sama dengan tab Portfolio di terminal: satu baris per pembukaan
//  (ladder yang dibuka bareng = satu baris), nilai, fee belum di-claim, PnL,
//  posisi harga di range, in range / di atas / di bawah.
//   - Posisi Uniswap v4 + v3 (ElysiumSwap dan Uniswap), langsung dari RPC.
//   - Deposit = USDC/HYPE yang dibutuhin ladder satu sisi buat likuiditasnya
//     (rumus yang sama dengan terminal). PnL = nilai + fee belum claim − deposit.
//     Posisi yang dibuka dua sisi (full range, dll) PnL-nya kosong.
//   - Kabarin (notifikasi iPhone) kalau posisi keluar range atau balik masuk.
//
//  PASANG:
//   1. Scriptable: + > tempel file ini > kasih nama "Elysium Portfolio".
//   2. Jalanin sekali di app: isi alamat wallet (disimpan di Keychain HP).
//   3. Home Screen > widget Scriptable (small / medium / large) > Script:
//      Elysium Portfolio. Parameter boleh kosong, atau alamat wallet lain.
// ============================================================================

if (config.runsInWidget) {   // fallback kalau script crash sebelum widget asli jadi
  try {
    const _f = new ListWidget();
    _f.backgroundColor = new Color("#11131A");
    const _t = _f.addText("Elysium Portfolio: script crash sebelum widget jadi. Tap buat buka di app.");
    _t.font = Font.systemFont(11); _t.textColor = new Color("#FF453A");
    _f.url = "scriptable:///run/" + encodeURIComponent(Script.name());
    Script.setWidget(_f);
  } catch (e) { }
}

// ============================== SETTINGS ====================================
const VERSION = "1.0 (Des 2026)";
const SETTINGS = {
  NOTIFY_RANGE: true,     // notifikasi kalau posisi keluar / masuk range
  ALERT_PNL_PCT: -10,     // tanda merah kalau PnL ≤ ini (null = mati)
};
const KEYCHAIN_WALLET = "elysium_portfolio_wallet";

/*@@CORE@@*/

const TRANSFER = topicOf("Transfer(address,address,uint256)");
const MANAGERS = [
  { addr: CHAIN.POSITION_MANAGER, dex: "v4", venue: "Uniswap v4" },
  { addr: CHAIN.ES_V3_NPM, dex: "v3", venue: "ElysiumSwap v3", factory: CHAIN.ES_V3_FACTORY },
  { addr: CHAIN.UNI_V3_NPM, dex: "v3", venue: "Uniswap v3", factory: CHAIN.UNI_V3_FACTORY },
];
const LADDER_MAX_TICKS = 200000;
const Q128 = 1n << 128n;
const MAX128 = (1n << 128n) - 1n;

// ----------------------------- math -----------------------------------------
const sqrtAt = t => Math.pow(1.0001, t / 2);
function amounts(L, lo, hi, tick, sqrtX96) {   // raw (currency0, currency1)
  const l = Number(L), sa = sqrtAt(lo), sb = sqrtAt(hi), sp = Number(sqrtX96) / 2 ** 96;
  if (tick < lo) return [l * (1 / sa - 1 / sb), 0];
  if (tick < hi) return [l * (1 / sp - 1 / sb), l * (sp - sa)];
  return [0, l * (sb - sa)];
}
function singleSidedQuote(L, lo, hi, qs) {
  const l = Number(L), sa = sqrtAt(lo), sb = sqrtAt(hi);
  return qs === 0 ? l * (1 / sa - 1 / sb) : l * (sb - sa);
}

// ----------------------------- position ids ---------------------------------
async function heldIds(wallet, st, head) {
  // Transfer logs into AND out of the wallet: an NFT whose last move was out (sold, sent, burned
  // on close) is dropped without asking the chain. ownerOf only confirms what is left.
  const me = "0x" + addrWord(wallet);
  st.ids = st.ids || {};
  const from = (st.scannedTo || 0) + 1;
  for (const m of MANAGERS) {
    const known = st.ids[m.addr] = st.ids[m.addr] || {};
    if (from > head) continue;
    const [ins, outs] = await Promise.all([getLogs(m.addr, [TRANSFER, null, me], from, head), getLogs(m.addr, [TRANSFER, me], from, head)]);
    const moves = ins.map(l => [l, 1]).concat(outs.map(l => [l, -1]))
      .filter(([l]) => l.topics && l.topics.length >= 4)
      .sort((x, y) => parseInt(x[0].blockNumber, 16) - parseInt(y[0].blockNumber, 16) || parseInt(x[0].logIndex, 16) - parseInt(y[0].logIndex, 16));
    for (const [lg, dir] of moves) {
      const id = BigInt(lg.topics[3]).toString();
      if (dir < 0) { delete known[id]; continue; }
      known[id] = BigInt(lg.topics[1]) === 0n ? parseInt(lg.blockNumber, 16) : (known[id] ?? null);
    }
  }
  st.scannedTo = head;
  const calls = [], idx = [];
  for (const m of MANAGERS) for (const id of Object.keys(st.ids[m.addr])) { calls.push([m.addr, sel("ownerOf(uint256)") + word(id)]); idx.push([m, id]); }
  const owners = calls.length ? await multicall(calls) : [];
  const held = [];
  owners.forEach((o, i) => {
    const [m, id] = idx[i];
    if (o && wordAddr(words(o)[0]) === wallet) held.push({ m, id, mintBlock: st.ids[m.addr][id] });
    else delete st.ids[m.addr][id];
  });
  return held;
}

// ----------------------------- read positions -------------------------------
async function readPositions(wallet, held) {
  const v4 = held.filter(h => h.m.dex === "v4"), v3 = held.filter(h => h.m.dex === "v3");
  const out = [];
  if (v4.length) {
    const calls = [];
    for (const h of v4) calls.push([CHAIN.POSITION_MANAGER, sel("getPoolAndPositionInfo(uint256)") + word(h.id)], [CHAIN.POSITION_MANAGER, sel("getPositionLiquidity(uint256)") + word(h.id)]);
    const r = await multicall(calls);
    v4.forEach((h, k) => {
      const info = r[2 * k], liq = r[2 * k + 1];
      if (!info || !liq) return;
      const w = words(info), L = uint(words(liq)[0]);
      const key = { currency0: wordAddr(w[0]), currency1: wordAddr(w[1]), fee: num(uint(w[2]) & 0xFFFFFFn), tickSpacing: num(int(w[3], 24)), hooks: wordAddr(w[4]) };
      if (key.currency0 === CHAIN.ZERO && key.currency1 === CHAIN.ZERO) return;
      if (L === 0n) return;
      const packed = uint(w[5]);
      const lo = num(BigInt.asIntN(24, (packed >> 8n) & 0xFFFFFFn)), hi = num(BigInt.asIntN(24, (packed >> 32n) & 0xFFFFFFn));
      out.push({ ...h, dex: "v4", venue: "Uniswap v4", key, pool: poolIdOf(key), lo, hi, L });
    });
  }
  if (v3.length) {
    const r = await multicall(v3.map(h => [h.m.addr, sel("positions(uint256)") + word(h.id)]));
    const pre = [];
    v3.forEach((h, k) => {
      if (!r[k]) return;
      const w = words(r[k]);
      if (w.length < 12) return;
      const L = uint(w[7]);
      if (L === 0n && uint(w[10]) === 0n && uint(w[11]) === 0n) return;
      pre.push({ ...h, dex: "v3", venue: h.m.venue, key: { currency0: wordAddr(w[2]), currency1: wordAddr(w[3]), fee: num(uint(w[4])), hooks: CHAIN.ZERO },
        lo: num(int(w[5], 24)), hi: num(int(w[6], 24)), L });
    });
    const pools = await multicall(pre.map(p => [p.m.factory, sel("getPool(address,address,uint24)") + addrWord(p.key.currency0) + addrWord(p.key.currency1) + word(p.key.fee)]));
    pre.forEach((p, i) => { if (pools[i]) { p.pool = wordAddr(words(pools[i])[0]); out.push(p); } });
  }
  return out;
}

async function poolStates(positions) {
  const ids = [...new Set(positions.map(p => p.pool))];
  const byId = Object.fromEntries(positions.map(p => [p.pool, p]));
  const r = await multicall(ids.map(id => byId[id].dex === "v4" ? [CHAIN.STATE_VIEW, sel("getSlot0(bytes32)") + id.slice(2)] : [id, sel("slot0()")]));
  const o = {};
  ids.forEach((id, i) => {
    if (!r[i]) return;
    const w = words(r[i]);
    o[id] = { sqrt: uint(w[0]), tick: num(int(w[1], 24)), lpFee: byId[id].dex === "v4" ? num(uint(w[3]) & 0xFFFFFFn) : byId[id].key.fee };
  });
  return o;
}

async function unclaimed(wallet, positions) {
  const out = {};
  const v4 = positions.filter(p => p.dex === "v4");
  if (v4.length) {
    const calls = [];
    for (const p of v4) {
      const tl = word(p.lo), tu = word(p.hi);
      calls.push([CHAIN.STATE_VIEW, sel("getFeeGrowthInside(bytes32,int24,int24)") + p.pool.slice(2) + tl + tu]);
      calls.push([CHAIN.STATE_VIEW, sel("getPositionInfo(bytes32,address,int24,int24,bytes32)") + p.pool.slice(2) + addrWord(CHAIN.POSITION_MANAGER) + tl + tu + word(p.id)]);
    }
    const r = await multicall(calls);
    v4.forEach((p, k) => {
      const g = r[2 * k], info = r[2 * k + 1];
      if (!g || !info) return;
      const gw = words(g), iw = words(info), L = uint(iw[0]);
      const mod = x => ((x % TWO256) + TWO256) % TWO256;
      out["v4:" + p.id] = [L * mod(uint(gw[0]) - uint(iw[1])) / Q128, L * mod(uint(gw[1]) - uint(iw[2])) / Q128];
    });
  }
  // v3: static collect() from the owner. eth_call only: nothing is sent.
  await Promise.all(positions.filter(p => p.dex === "v3").map(async p => {
    try {
      const ret = await ethCall(p.m.addr, sel("collect((uint256,address,uint128,uint128))") + word(p.id) + addrWord(wallet) + word(MAX128) + word(MAX128), wallet);
      const w = words(ret);
      if (w.length >= 2) out[p.m.addr + ":" + p.id] = [uint(w[0]), uint(w[1])];
    } catch (e) { }
  }));
  return out;
}

async function balances(wallet) {
  const r = await multicall([
    [CHAIN.MULTICALL3, sel("getEthBalance(address)") + addrWord(wallet)],
    [CHAIN.USDC, sel("balanceOf(address)") + addrWord(wallet)],
    [CHAIN.WHYPE, sel("balanceOf(address)") + addrWord(wallet)],
  ]);
  const v = (x, d) => x ? Number(uint(words(x)[0])) / 10 ** d : null;
  return { hype: v(r[0], 18), usdc: v(r[1], 6), whype: v(r[2], 18) };
}

// ----------------------------- rows -----------------------------------------
async function load(wallet, inWidget) {
  const st = store("elysium-portfolio-" + wallet.slice(2, 10) + ".json");
  const s = st.read({ v: 1, wallet, scannedTo: 0, ids: {}, meta: {}, states: {} });
  s.meta = s.meta || {};
  const head = await blockNumber();
  const held = await heldIds(wallet, s, head);
  st.write(s);
  const positions = await readPositions(wallet, held);
  const [pools, fees, hype, bal] = await Promise.all([poolStates(positions), unclaimed(wallet, positions), hypeUsd(), balances(wallet)]);
  await tokenMeta(positions.flatMap(p => [p.key.currency0, p.key.currency1]), s.meta);
  const tokens = [...new Set(positions.map(p => { const qs = quoteSideOf(p.key.currency0, p.key.currency1); return qs === 0 ? p.key.currency1 : p.key.currency0; }))].filter(a => a !== CHAIN.ZERO);
  const supplies = tokens.length ? await totalSupplies(tokens) : {};

  // group: the NFTs one transaction minted together (same pool + same mint block) are one ladder
  const groups = {};
  for (const p of positions) {
    const ps = pools[p.pool];
    if (!ps) continue;
    const k = p.pool + ":" + (p.mintBlock ?? "x" + p.id);
    (groups[k] = groups[k] || []).push({ ...p, ps });
  }
  const rows = Object.values(groups).map(list => groupRow(list, fees, hype, supplies, s.meta)).filter(Boolean);
  rows.sort((a, b) => (b.valueUsd || 0) - (a.valueUsd || 0));
  const tot = k => { const v = rows.map(r => r[k]).filter(x => x !== null && x !== undefined); return v.length ? v.reduce((a, b) => a + b, 0) : null; };
  const data = {
    wallet, at: Date.now(), rows, hypeUsd: hype, balances: bal,
    valueUsd: tot("valueUsd"), feesUsd: tot("feesUsd"), depositUsd: tot("depositUsd"), pnlUsd: tot("pnlUsd"),
  };
  data.pnlPct = data.pnlUsd !== null && data.depositUsd ? data.pnlUsd / data.depositUsd * 100 : null;
  data.walletUsd = (bal.usdc || 0) + ((bal.hype || 0) + (bal.whype || 0)) * (hype || 0);
  await addAges(rows, s);
  // Leftover tokens in the wallet (sold-out ladders, flips): every token a position ever held,
  // valued at the last price this script saw for it.
  s.px = s.px || {};
  for (const r of rows) if (r.priceUsd) s.px[r.token] = r.priceUsd;
  const left = Object.keys(s.px).filter(t => t !== CHAIN.ZERO && t !== CHAIN.USDC && t !== CHAIN.WHYPE);
  data.leftoverUsd = 0;
  if (left.length) {
    const r = await multicall(left.map(t => [t, sel("balanceOf(address)") + addrWord(wallet)]));
    left.forEach((t, i) => { if (r[i]) data.leftoverUsd += Number(uint(words(r[i])[0])) / 10 ** ((s.meta[t] || {}).decimals ?? 18) * s.px[t]; });
  }
  data.netWorthUsd = (data.valueUsd || 0) + (data.feesUsd || 0) + data.walletUsd + data.leftoverUsd;
  data.inRange = rows.filter(r => r.state === "in").length;
  data.nfts = rows.reduce((a, r) => a + r.posCount, 0);
  data.changes = rangeChanges(s, rows);
  st.write(s);
  return data;
}

// Age from the mint block's timestamp (cached; one call per new block). Fee %/day = unclaimed
// fees / deposit per day held, as the RH widget shows it.
async function addAges(rows, s) {
  s.blockTs = s.blockTs || {};
  const need = [...new Set(rows.map(r => r.mintBlock).filter(b => b !== null && b !== undefined && !s.blockTs[b]))];
  await Promise.all(need.slice(0, 40).map(async b => {
    try { const blk = await rpc("eth_getBlockByNumber", ["0x" + Number(b).toString(16), false]); if (blk) s.blockTs[b] = parseInt(blk.timestamp, 16) * 1000; } catch (e) { }
  }));
  const live = new Set(rows.map(r => String(r.mintBlock)));
  for (const b of Object.keys(s.blockTs)) if (!live.has(b)) delete s.blockTs[b];
  const now = Date.now();
  for (const r of rows) {
    const t = r.mintBlock !== null && r.mintBlock !== undefined ? s.blockTs[r.mintBlock] : null;
    r.openedAt = t || null;
    r.ageHours = t ? (now - t) / 3.6e6 : null;
    r.feePctDay = r.ageHours && r.ageHours > 0.05 && r.feesUsd !== null && r.depositUsd ? r.feesUsd / r.depositUsd * 100 / (r.ageHours / 24) : null;
  }
}

function groupRow(list, fees, hype, supplies, meta) {
  const p0 = list[0], k = p0.key, ps = p0.ps;
  const qs = quoteSideOf(k.currency0, k.currency1);
  if (qs === null) return null;   // no USDC / HYPE side: not something the terminal opens
  const quote = qs ? k.currency1 : k.currency0, token = qs ? k.currency0 : k.currency1;
  const flip = qs === 0;
  const md0 = meta[k.currency0] || { decimals: 18 }, md1 = meta[k.currency1] || { decimals: 18 };
  const dq = qs ? md1.decimals : md0.decimals, dt = qs ? md0.decimals : md1.decimals;
  const qusd = quoteUsdOf(quote, hype);
  const p10 = priceFromSqrt(ps.sqrt, md0.decimals, md1.decimals);
  const tokQ = qs ? p10 : 1 / p10;   // token price in quote
  const tusd = qusd ? tokQ * qusd : null;
  let value = 0, feesUsd = 0, deposit = 0, depositOk = true, inCount = 0, feesKnown = false;
  const ticks = [];
  for (const p of list) {
    const [a0, a1] = amounts(p.L, p.lo, p.hi, ps.tick, ps.sqrt);
    const aq = (qs ? a1 : a0) / 10 ** dq, at = (qs ? a0 : a1) / 10 ** dt;
    value += aq * (qusd || 0) + at * (tusd || 0);
    const f = fees[p.dex === "v4" ? "v4:" + p.id : p.m.addr + ":" + p.id];
    if (f) {
      feesKnown = true;
      const fq = Number(qs ? f[1] : f[0]) / 10 ** dq, ft = Number(qs ? f[0] : f[1]) / 10 ** dt;
      feesUsd += fq * (qusd || 0) + ft * (tusd || 0);
    }
    if (p.hi - p.lo > LADDER_MAX_TICKS || !qusd) depositOk = false;
    else deposit += singleSidedQuote(p.L, p.lo, p.hi, qs) / 10 ** dq * qusd;
    if (ps.tick >= p.lo && ps.tick < p.hi) inCount++;
    ticks.push(p.lo, p.hi);
  }
  const lo = Math.min(...ticks), hi = Math.max(...ticks);
  let state = "in";
  if (!inCount) state = ps.tick < lo ? (flip ? "above" : "below") : (flip ? "below" : "above");
  const frac = hi > lo ? (flip ? (hi - ps.tick) : (ps.tick - lo)) / (hi - lo) : null;
  const capAt = t => {
    const sup = supplies[token];
    if (sup === null || sup === undefined || !qusd) return null;
    const p = Math.pow(1.0001, t) * 10 ** (md0.decimals - md1.decimals);
    return Number(sup) / 10 ** dt * (qs ? p : 1 / p) * qusd;
  };
  const caps = [capAt(lo), capAt(hi)].filter(x => x !== null);
  const sup = supplies[token];
  const depositUsd = depositOk ? deposit : null;
  const fUsd = feesKnown ? feesUsd : null;
  const pnl = depositUsd !== null ? value + (fUsd || 0) - depositUsd : null;
  const ids = list.map(p => p.id).sort((a, b) => Number(a) - Number(b));
  return {
    id: (p0.dex === "v4" ? "v4-" : "v3-") + ids[0], ids, pool: p0.pool, dex: p0.dex, venue: p0.venue,
    symbol: (meta[token] || {}).symbol || token.slice(2, 8), token, quote, quoteSymbol: CHAIN.QUOTE_SYMBOL[quote] || "?",
    lpFeePct: ps.lpFee / 1e4, posCount: list.length, inRangeCount: inCount, state,
    tick: ps.tick, tickLower: lo, tickUpper: hi, rangePct: frac !== null ? frac * 100 : null,
    widthPct: (Math.pow(1.0001, hi - lo) - 1) * 100,
    valueUsd: value, feesUsd: fUsd, depositUsd, pnlUsd: pnl, pnlPct: pnl !== null && depositUsd ? pnl / depositUsd * 100 : null,
    priceUsd: tusd, mcapUsd: sup !== null && sup !== undefined && tusd ? Number(sup) / 10 ** dt * tusd : null,
    capLo: caps.length ? Math.min(...caps) : null, capHi: caps.length ? Math.max(...caps) : null,
    mintBlock: p0.mintBlock ?? null,
  };
}

// What changed since the last run, for notifications: out of range, back in.
function rangeChanges(s, rows) {
  const prev = s.states || {}, next = {}, ch = [];
  for (const r of rows) {
    next[r.id] = r.state;
    if (prev[r.id] && prev[r.id] !== r.state) ch.push({ row: r, from: prev[r.id], to: r.state });
  }
  s.states = next;
  return ch;
}
const STATE_TEXT = { in: "in range", above: "di atas range", below: "di bawah range" };
const STATE_COLOR = { in: "green", above: "amber", below: "red" };
function stateLong(r) {
  if (r.state === "in") return `in range · ${r.inRangeCount}/${r.posCount} NFT dapet fee`;
  if (r.state === "above") return `harga di ATAS range: 100% ${r.quoteSymbol}, fee berhenti`;
  return `harga di BAWAH range: pegang ${r.symbol}`;
}

async function notifyChanges(data) {
  if (!SETTINGS.NOTIFY_RANGE) return;
  for (const c of data.changes || []) {
    try {
      const n = new Notification();
      n.title = `${c.row.symbol}: ${STATE_TEXT[c.to]}`;
      n.body = `${stateLong(c.row)} · PnL ${fmtUsd(c.row.pnlUsd, true)} (${fmtPct(c.row.pnlPct)})`;
      n.openURL = dexUrl(c.row.pool);
      await n.schedule();
    } catch (e) { }
  }
}

// ----------------------------- wallet ---------------------------------------
const validWallet = s => /^0x[0-9a-fA-F]{40}$/.test(String(s || "").trim());
function savedWallet() {
  try { return Keychain.contains(KEYCHAIN_WALLET) ? Keychain.get(KEYCHAIN_WALLET) : null; } catch (e) { return null; }
}
async function askWallet(current) {
  const a = new Alert();
  a.title = "Alamat wallet Elysium";
  a.message = "Alamat publik aja (0x…, 42 karakter). JANGAN private key: script ini baca doang.";
  a.addTextField("0x…", current || "");
  a.addAction("Simpan");
  a.addCancelAction("Batal");
  if (await a.presentAlert() === -1) return null;
  const v = a.textFieldValue(0).trim();
  if (!validWallet(v)) {
    const e = new Alert(); e.title = "Bukan alamat wallet"; e.message = "Harus 0x + 40 karakter hex."; e.addAction("OK"); await e.presentAlert();
    return null;
  }
  Keychain.set(KEYCHAIN_WALLET, v.toLowerCase());
  return v.toLowerCase();
}

// ----------------------------- widget ---------------------------------------
// Large: the full sheet (net worth, totals, one line per position with a range bar), like the
// RH Portfolio widget. Medium: totals + the top positions. Small: net worth + PnL.
const money = (v, sign = false) => {
  if (v === null || v === undefined || !isFinite(v)) return "--";
  const a = Math.abs(v), s = v < 0 ? "-" : sign && v > 0 ? "+" : "";
  return "$" + s + a.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
};
const ageText = h => h === null || h === undefined ? "--" : h < 1 ? Math.round(h * 60) + "m" : h < 24 ? h.toFixed(1) + "h" : (h / 24).toFixed(1) + "d";
const pnlColor = v => v === null || v === undefined ? "muted" : v >= 0 ? "green" : "red";

function rangeBar(r, w = 54, h = 14) {
  const ctx = new DrawContext();
  ctx.size = new Size(w, h);
  ctx.opaque = false;
  ctx.respectScreenScale = true;
  const c = STATE_COLOR[r.state];
  ctx.setFillColor(new Color(COLORS[c], 0.45));
  ctx.fillRect(new Rect(0, h / 2 - 2, w, 4));
  const pct = r.rangePct === null ? 50 : Math.max(0, Math.min(100, r.rangePct));
  ctx.setFillColor(col(c));
  ctx.fillRect(new Rect(Math.min(w - 3, Math.max(0, pct / 100 * w - 1.5)), 0, 3, h));
  return ctx.getImage();
}

function cell(row, width, text, size, color, align = "right", weight = "medium") {
  const c = row.addStack();
  c.size = new Size(width, 0);
  if (align === "right") c.addSpacer();
  const t = addText(c, text, size, color, weight);
  if (align === "center") { c.addSpacer(); }
  if (align === "left") c.addSpacer();
  return t;
}

function header(w, data, big) {
  const h = w.addStack();
  h.centerAlignContent();
  addText(h, "🦄", big ? 15 : 12);
  h.addSpacer(6);
  addText(h, `${data.wallet.slice(0, 6)}…${data.wallet.slice(-4)}`, big ? 15 : 12, "text", "bold");
  h.addSpacer();
  addText(h, "Updated " + hhmm(data.at), big ? 12 : 10, "green", "medium");
}

function buildWidget(data) {
  const fam = config.widgetFamily || "medium";
  const big = fam === "large" || fam === "extraLarge";
  const w = widgetBase();
  w.url = "scriptable:///run/" + encodeURIComponent(Script.name());
  w.refreshAfterDate = new Date(Date.now() + 10 * 60000);
  const bl = data.balances || {};

  if (fam === "small") {
    const h = w.addStack(); h.centerAlignContent();
    addText(h, "🦄", 11); h.addSpacer(4); addText(h, `${data.wallet.slice(0, 6)}…`, 11, "text", "bold"); h.addSpacer(); addText(h, hhmm(data.at), 9, "green");
    w.addSpacer(6);
    addText(w, "NET WORTH", 9, "pink", "bold");
    addText(w, money(data.netWorthUsd), 20, "text", "bold");
    w.addSpacer(4);
    addText(w, `PnL ${money(data.pnlUsd, true)} ${fmtPct(data.pnlPct)}`, 11, pnlColor(data.pnlUsd), "medium");
    addText(w, `fees ${money(data.feesUsd)}`, 11, "green", "medium");
    w.addSpacer();
    addText(w, `posisi ${money((data.valueUsd || 0) + (data.feesUsd || 0))}`, 10, "text", "medium");
    addText(w, `USDC nganggur ${money(bl.usdc)}`, 10, "blue", "medium");
    addText(w, `in range ${data.inRange}/${data.rows.length}`, 10, data.inRange === data.rows.length ? "green" : "amber", "medium");
    return w;
  }

  header(w, data, big);
  w.addSpacer(big ? 8 : 4);
  const nw = w.addStack();
  nw.topAlignContent();
  const l = nw.addStack(); l.layoutVertically();
  addText(l, "NET WORTH", big ? 12 : 9, "pink", "bold");
  addText(l, money(data.netWorthUsd), big ? 30 : 22, "text", "bold");
  nw.addSpacer();
  const r = nw.addStack(); r.layoutVertically();
  // Net worth = open positions (value + unclaimed fees) + USDC not in a position + HYPE + leftover tokens.
  const hy = (bl.hype || 0) + (bl.whype || 0);
  const lines = [
    [`posisi ${money((data.valueUsd || 0) + (data.feesUsd || 0))}`, "text"],
    [`USDC nganggur ${money(bl.usdc)}`, "blue"],
    [`HYPE ${hy.toFixed(4)} (${money(hy * (data.hypeUsd || 0))})`, "muted"],
  ];
  if (data.leftoverUsd >= 0.005) lines.push([`shitters ${money(data.leftoverUsd)}`, "muted"]);
  for (const [t, c] of lines) addText(r, t, big ? 11 : 9, c, "medium").rightAlignText();
  w.addSpacer(big ? 10 : 6);

  // totals
  const tot = w.addStack();
  const col4 = (label, value, color, width) => {
    const c = tot.addStack(); c.layoutVertically(); if (width) c.size = new Size(width, 0);
    addText(c, label, big ? 10 : 8, "faint", "medium");
    addText(c, value, big ? 16 : 13, color, "bold");
  };
  col4(`LP · ${data.nfts}`, money(data.valueUsd), "text", big ? 92 : 84);
  col4("FEES", money(data.feesUsd), "green", big ? 64 : 62);
  col4("PNL", `${money(data.pnlUsd, true)} ${fmtPct(data.pnlPct)}`, pnlColor(data.pnlUsd));
  tot.addSpacer();
  const ir = tot.addStack(); ir.layoutVertically();
  const a1 = addText(ir, "IN RANGE", big ? 10 : 8, "faint", "medium");
  const a2 = addText(ir, `${data.inRange}/${data.rows.length}`, big ? 17 : 13, data.inRange === data.rows.length ? "green" : "amber", "bold");
  w.addSpacer(big ? 12 : 6);

  if (!data.rows.length) addText(w, "Nggak ada posisi v3 / v4 terbuka.", 11, "muted");
  else if (!big) {
    for (const p of data.rows.slice(0, 2)) {
      const s = w.addStack(); s.centerAlignContent(); s.url = dexUrl(p.pool);
      cell(s, 70, p.symbol, 11, "text", "left", "bold");
      cell(s, 70, money(p.valueUsd), 11, "text");
      cell(s, 62, money(p.pnlUsd, true), 11, pnlColor(p.pnlUsd));
      s.addSpacer(8);
      s.addImage(rangeBar(p, 48, 12)).imageSize = new Size(48, 12);
      cell(s, 32, rangeLabel(p), 10, STATE_COLOR[p.state]);
      w.addSpacer(3);
    }
  } else {
    const W = fam === "extraLarge" ? { sym: 90, val: 78, pnl: 64, fee: 56, fpd: 52, age: 40, bar: 70, pct: 40 } : { sym: 66, val: 56, pnl: 46, fee: 40, fpd: 38, age: 28, bar: 28, pct: 28 };
    const fs = fam === "extraLarge" ? 12 : 10;
    const hr = w.addStack();
    cell(hr, W.sym, "", 8, "faint");
    for (const [k, t] of [["val", "VALUE"], ["pnl", "PNL"], ["fee", "FEES"], ["fpd", "FEE%/D"], ["age", "AGE"]]) cell(hr, W[k], t, 8, "faint", "right", "bold");
    hr.addSpacer(4);
    cell(hr, W.bar + W.pct, "RANGE", 8, "faint", "left", "bold");
    w.addSpacer(4);
    const n = fam === "extraLarge" ? 10 : 9;
    for (const p of data.rows.slice(0, n)) {
      const s = w.addStack(); s.centerAlignContent(); s.url = dexUrl(p.pool);
      cell(s, W.sym, p.symbol + (p.posCount > 1 ? "" : ""), fs + 1, "text", "left", "bold");
      cell(s, W.val, money(p.valueUsd), fs, "text");
      cell(s, W.pnl, money(p.pnlUsd, true), fs, pnlColor(p.pnlUsd));
      cell(s, W.fee, money(p.feesUsd), fs, "green");
      cell(s, W.fpd, p.feePctDay !== null ? p.feePctDay.toFixed(2) + "%" : "--", fs, "red");
      cell(s, W.age, ageText(p.ageHours), fs, "muted");
      s.addSpacer(4);
      s.addImage(rangeBar(p, W.bar, 12)).imageSize = new Size(W.bar, 12);
      cell(s, W.pct, rangeLabel(p), fs - 1, STATE_COLOR[p.state]);
      w.addSpacer(5);
    }
    if (data.rows.length > n) addText(w, `+${data.rows.length - n} posisi lagi: buka di app`, 9, "faint");
  }
  w.addSpacer();
  addText(w, `All values USD · Elysium · ${data.rows.length} posisi / ${data.nfts} NFT · baca doang ${VERSION.split(" ")[0]}`, 9, "faint", "regular");
  return w;
}
const rangeLabel = r => r.state === "in" ? (r.rangePct !== null ? Math.round(r.rangePct) + "%" : "in") : r.state === "above" ? "▲" : "▼";

// ----------------------------- table ----------------------------------------
async function showTable(wallet) {
  const t = new UITable();
  t.showSeparators = true;
  let data = null, err = null, loading = true;
  const reload = async () => {
    loading = true; render();
    try { data = await load(wallet, false); err = null; await notifyChanges(data); } catch (e) { err = e; }
    loading = false; render();
  };
  function render() {
    t.removeAllRows();
    const h = new UITableRow();
    h.isHeader = true; h.height = 64;
    const c = h.addText("◆ Elysium Portfolio", loading ? "membaca chain…" : `${wallet.slice(0, 6)}…${wallet.slice(-4)} · ${data ? hhmm(data.at) : ""} · baca doang`);
    c.titleFont = Font.boldSystemFont(18); c.subtitleColor = col("muted");
    t.addRow(h);
    if (data) {
      const s = new UITableRow(); s.height = 64;
      const a = s.addText(fmtUsd(data.valueUsd), "nilai posisi"); a.titleFont = Font.boldSystemFont(20); a.subtitleColor = col("muted"); a.widthWeight = 34;
      const b = s.addText(`${fmtUsd(data.pnlUsd, true)} ${fmtPct(data.pnlPct)}`, `PnL · deposit ${fmtUsd(data.depositUsd)}`);
      b.titleColor = col((data.pnlUsd || 0) >= 0 ? "green" : "red"); b.titleFont = Font.mediumSystemFont(15); b.subtitleColor = col("muted"); b.widthWeight = 36;
      const d = s.addText(fmtUsd(data.feesUsd), "fee belum claim"); d.titleFont = Font.mediumSystemFont(15); d.subtitleColor = col("muted"); d.widthWeight = 30; d.rightAligned();
      t.addRow(s);
      const bl = data.balances || {};
      const nw = new UITableRow(); nw.height = 54;
      const n1 = nw.addText(money(data.netWorthUsd), "total portfolio (net worth)"); n1.titleFont = Font.boldSystemFont(22); n1.subtitleColor = col("pink"); n1.widthWeight = 45;
      const n2 = nw.addText(`posisi ${money((data.valueUsd || 0) + (data.feesUsd || 0))}`, `USDC nganggur ${money(bl.usdc)} · HYPE ${money(((bl.hype || 0) + (bl.whype || 0)) * (data.hypeUsd || 0))}${data.leftoverUsd >= 0.005 ? " · shitters " + money(data.leftoverUsd) : ""}`);
      n2.rightAligned(); n2.widthWeight = 55; n2.titleFont = Font.mediumSystemFont(14); n2.subtitleColor = col("muted"); n2.subtitleFont = Font.systemFont(11);
      t.addRow(nw);
      const wr = new UITableRow(); wr.height = 34;
      const x = wr.addText(`wallet ${bl.usdc !== null ? bl.usdc.toFixed(2) : "--"} USDC · ${bl.hype !== null ? bl.hype.toFixed(4) : "--"} HYPE${bl.whype ? " · " + bl.whype.toFixed(4) + " WHYPE" : ""} · HYPE ${data.hypeUsd ? "$" + data.hypeUsd.toFixed(2) : "--"}`);
      x.titleFont = Font.systemFont(12); x.titleColor = col("muted");
      t.addRow(wr);
    }
    const b = new UITableRow(); b.height = 44;
    const btn = (label, fn, wgt) => { const x = b.addButton(label); x.widthWeight = wgt; x.onTap = fn; };
    btn("⟳ Refresh", () => reload(), 50);
    btn("Ganti wallet", async () => { const v = await askWallet(wallet); if (v) { wallet = v; data = null; reload(); } }, 50);
    t.addRow(b);
    if (err) { const r = new UITableRow(); r.height = 80; const x = r.addText("Gagal baca: " + String(err.message || err)); x.titleColor = col("red"); x.titleFont = Font.systemFont(13); t.addRow(r); }
    if (data) {
      if (!data.rows.length) { const r = new UITableRow(); r.height = 50; const x = r.addText("Nggak ada posisi v3 / v4 terbuka di wallet ini."); x.titleColor = col("muted"); t.addRow(r); }
      for (const r of data.rows) t.addRow(positionRow(r));
      const f = new UITableRow(); f.height = 54;
      const x = f.addText(`Elysium Portfolio ${VERSION} · RPC ${RPC_CALLS} call`, "Satu baris = satu pembukaan. Deposit = quote ladder satu sisi; PnL = nilai + fee belum claim − deposit. Transaksi tetap dari Elysium Terminal.");
      x.titleFont = Font.systemFont(10); x.titleColor = col("faint"); x.subtitleFont = Font.systemFont(10); x.subtitleColor = col("faint");
      t.addRow(f);
    }
    t.reload();
  }
  render();
  const shown = t.present(false);
  await reload();
  await shown;
}

function positionRow(r) {
  const row = new UITableRow();
  row.height = 62;
  row.dismissOnSelect = false;
  const a = row.addText(`${r.symbol}${r.quoteSymbol !== "USDC" ? " · " + r.quoteSymbol : ""}${r.posCount > 1 ? "  ×" + r.posCount : ""}`,
    `${STATE_TEXT[r.state]}${r.state === "in" && r.rangePct !== null ? " " + Math.round(r.rangePct) + "%" : ""} · ${r.venue} · fee ${+r.lpFeePct.toFixed(2)}%`);
  a.widthWeight = 44; a.titleFont = Font.boldSystemFont(15); a.subtitleColor = col(STATE_COLOR[r.state]); a.subtitleFont = Font.systemFont(11);
  const b = row.addText(fmtUsd(r.valueUsd), `fee ${fmtUsd(r.feesUsd)}${r.feePctDay !== null && r.feePctDay !== undefined ? " · " + r.feePctDay.toFixed(2) + "%/hari" : ""}`);
  b.widthWeight = 26; b.rightAligned(); b.titleFont = Font.regularMonospacedSystemFont(13); b.subtitleColor = col("green"); b.subtitleFont = Font.systemFont(11);
  const bad = SETTINGS.ALERT_PNL_PCT !== null && r.pnlPct !== null && r.pnlPct <= SETTINGS.ALERT_PNL_PCT;
  const c = row.addText(fmtUsd(r.pnlUsd, true), fmtPct(r.pnlPct));
  c.widthWeight = 30; c.rightAligned(); c.titleFont = Font.regularMonospacedSystemFont(13);
  c.titleColor = col(bad ? "red" : (r.pnlUsd || 0) >= 0 ? "green" : "red"); c.subtitleColor = c.titleColor; c.subtitleFont = Font.systemFont(11);
  row.onSelect = () => positionDetail(r);
  return row;
}

async function positionDetail(r) {
  const lines = [
    stateLong(r),
    r.state === "in" && r.rangePct !== null ? `harga di ${Math.round(r.rangePct)}% range (0% = bawah, 100% = atas)` : "",
    `mcap range ${fmtUsd(r.capLo)} – ${fmtUsd(r.capHi)} · sekarang ${fmtUsd(r.mcapUsd)}`,
    `lebar ${r.widthPct.toFixed(1)}% · tick ${r.tickLower} → ${r.tickUpper} · sekarang ${r.tick}`,
    "",
    `nilai ${fmtUsd(r.valueUsd)} · fee belum claim ${fmtUsd(r.feesUsd)}${r.feePctDay !== null && r.feePctDay !== undefined ? " (" + r.feePctDay.toFixed(2) + "%/hari)" : ""}`,
    `umur ${ageText(r.ageHours)}${r.openedAt ? " · dibuka " + new Date(r.openedAt).toLocaleString() : ""}`,
    `deposit ${fmtUsd(r.depositUsd)} · PnL ${fmtUsd(r.pnlUsd, true)} (${fmtPct(r.pnlPct)})`,
    `${r.venue} · fee LP ${+r.lpFeePct.toFixed(2)}% · NFT #${r.ids.join(", #")}`,
    "",
    "Close / claim / re-entry / flip: dari Elysium Terminal di Mac.",
  ].filter(x => x !== "");
  const al = new Alert();
  al.title = `${r.symbol} / ${r.quoteSymbol}`;
  al.message = lines.join("\n");
  al.addAction("DexScreener");
  al.addAction("Salin pool id");
  al.addCancelAction("Tutup");
  const i = await al.presentSheet();
  if (i === 0) Safari.open(dexUrl(r.pool));
  else if (i === 1) Pasteboard.copy(r.pool);
}

// ----------------------------- main -----------------------------------------
async function main() {
  const param = String(args.widgetParameter || (args.queryParameters || {}).wallet || "").trim();
  let wallet = validWallet(param) ? param.toLowerCase() : savedWallet();
  if (config.runsInWidget) {
    let w;
    if (!wallet) {
      w = widgetBase();
      addText(w, "◆ ELYSIUM LP", 12, "accent", "bold");
      w.addSpacer(6);
      addText(w, "Buka script ini sekali di app Scriptable buat isi alamat wallet.", 11, "muted").lineLimit = 4;
      w.url = "scriptable:///run/" + encodeURIComponent(Script.name());
    } else {
      try { const data = await load(wallet, true); await notifyChanges(data); w = buildWidget(data); }
      catch (e) { w = errorWidget("Elysium Portfolio", e); }
    }
    Script.setWidget(w);
  } else {
    if (!wallet) wallet = await askWallet("");
    if (wallet) await showTable(wallet);
  }
  Script.complete();
}

if (!globalThis.__ELYSIUM_NO_MAIN__) await main();
