// Variables used by Scriptable.
// These must be at the very top of the file. Do not edit.
// icon-color: deep-green; icon-glyph: water;
// ============================================================================
//  Elysium Pool : pool LP terbaik di Elysium (chain 99901) : BACA DOANG
//
//  Nggak pakai private key, nggak bisa kirim transaksi. Isinya sama dengan tab
//  Pool di Elysium Terminal: pool Uniswap v4 + v3 (ElysiumSwap dan Uniswap)
//  yang quote-nya USDC, diurutkan dari fee per hari ÷ TVL, plus ENTRY CHECK
//  (OPEN / CAREFUL / WAIT / SKIP).
//
//  Data (gratis, tanpa key):
//   - RPC Elysium: swap terbaru (pool mana yang lagi rame), fee LP (slot0),
//     harga, supply token buat mcap.
//   - DexScreener: TVL, volume, perubahan harga, jumlah buy/sell, umur pool.
//   Fee 24h = volume 24h × fee LP pool (perkiraan; terminal di Mac pakai fee
//   dari chain, jadi angkanya bisa beda sedikit).
//
//  Daftar pool tumbuh tiap kali script jalan: tiap run baca swap beberapa
//  menit terakhir dan nyimpen pool yang ketemu (file "elysium-pool.json").
//  Run pertama di app baca ±25 menit ke belakang.
//
//  PASANG:
//   1. Scriptable: + > tempel file ini > kasih nama "Elysium Pool".
//   2. Home Screen > widget Scriptable (medium / large) > Script: Elysium Pool.
//      Parameter (boleh kosong, bisa digabung pakai spasi):
//        HYPE   pool HYPE / WHYPE juga ikut
//        500K   mcap minimal (contoh 500K, 2M)
//        lolos  cuma yang OPEN / CAREFUL
//   3. Tap widget: tabel lengkap. Tap baris: alasan entry check + DexScreener.
// ============================================================================

if (config.runsInWidget) {   // fallback kalau script crash sebelum widget asli jadi
  try {
    const _f = new ListWidget();
    _f.backgroundColor = new Color("#11131A");
    const _t = _f.addText("Elysium Pool: script crash sebelum widget jadi. Tap buat buka di app.");
    _t.font = Font.systemFont(11); _t.textColor = new Color("#FF453A");
    _f.url = "scriptable:///run/" + encodeURIComponent(Script.name());
    Script.setWidget(_f);
  } catch (e) { }
}

// ============================== SETTINGS ====================================
const VERSION = "1.0 (Des 2026)";
const SETTINGS = {
  QUOTES: "USDC",            // "USDC" atau "USDC+HYPE"
  MIN_MCAP_USD: 0,           // 0 = semua
  SCAN_BLOCKS_WIDGET: 3000,  // ±5 menit swap per refresh widget (blok Elysium ±0,1 detik)
  SCAN_BLOCKS_APP: 15000,    // ±25 menit kalau dibuka di app
  FORGET_HOURS: 48,          // pool yang nggak ada swap selama ini dihapus dari daftar
  MAX_POOLS: 150,
  // Entry check: angka default Elysium Terminal (preset "elysium").
  gates: { minLpFeePct: 0.05, maxLpFeePct: 15, minPoolAgeMinutes: 60, minTvlUsd: 2000, minFeePctDay: 2, maxPriceChg1hPct: 5 },
  flags: { pump1hPct: 25, drop6hPct: -17, minTvlUsd: 10000, youngPoolHours: 6, volMcapBand: [0.1, 3], sellsShare1hPct: 65 },
};

/*@@CORE@@*/

const TOPIC = {
  v4Swap: topicOf("Swap(bytes32,address,int128,int128,uint160,uint128,int24,uint24)"),
  v4Init: topicOf("Initialize(bytes32,address,address,uint24,int24,address,uint160,int24)"),
  v3Swap: topicOf("Swap(address,address,int256,int256,uint160,uint128,int24)"),
};

// ----------------------------- universe -------------------------------------
async function scan(cache, head, span) {
  const from = Math.max((cache.scannedTo || 0) + 1, head - span);
  const now = Date.now();
  const seen4 = {}, seen3 = {};
  for (let a = from; a <= head; a += 3000) {
    const b = Math.min(head, a + 2999);
    for (const lg of await getLogs(CHAIN.POOL_MANAGER, [TOPIC.v4Swap], a, b)) {
      const id = String(lg.topics[1]).toLowerCase();
      seen4[id] = (seen4[id] || 0) + 1;
    }
    for (const lg of await getLogs(null, [TOPIC.v3Swap], a, b)) {
      const ad = String(lg.address).toLowerCase();
      seen3[ad] = (seen3[ad] || 0) + 1;
    }
  }
  cache.scannedTo = head;
  for (const [id, n] of Object.entries(seen4)) cache.pools[id] = { ...(cache.pools[id] || { dex: "v4" }), lastSeen: now, swaps: n };
  for (const [ad, n] of Object.entries(seen3)) cache.pools[ad] = { ...(cache.pools[ad] || { dex: "v3" }), lastSeen: now, swaps: n };
}

async function seedFromDexScreener(cache, quotes) {
  const now = Date.now();
  for (const q of quotes) {
    try {
      const j = await httpJson("https://api.dexscreener.com/token-pairs/v1/elysium/" + q);
      for (const p of j || []) {
        const id = String(p.pairAddress || "").toLowerCase();
        if (id.length !== 66 && id.length !== 42) continue;
        if (!cache.pools[id]) cache.pools[id] = { dex: id.length === 66 ? "v4" : "v3", lastSeen: now, swaps: 0 };
      }
    } catch (e) { }
  }
}

async function resolveKeys(cache, head) {
  const v4 = Object.keys(cache.pools).filter(id => cache.pools[id].dex === "v4" && !cache.pools[id].c0 && !cache.pools[id].ignore);
  for (let i = 0; i < v4.length; i += 40) {
    const part = v4.slice(i, i + 40);
    let logs = [];
    try { logs = await getLogs(CHAIN.POOL_MANAGER, [TOPIC.v4Init, part], 0, head); } catch (e) { continue; }
    for (const lg of logs) {
      const id = String(lg.topics[1]).toLowerCase(), w = words(lg.data);
      Object.assign(cache.pools[id], {
        c0: wordAddr(lg.topics[2].slice(2)), c1: wordAddr(lg.topics[3].slice(2)),
        fee: num(uint(w[0]) & 0xFFFFFFn), tickSpacing: num(int(w[1], 24)), hooks: wordAddr(w[2]),
        venue: "Uniswap v4", createdBlock: parseInt(lg.blockNumber, 16),
      });
    }
    for (const id of part) if (!cache.pools[id].c0) cache.pools[id].tries = (cache.pools[id].tries || 0) + 1;
    for (const id of part) if ((cache.pools[id].tries || 0) >= 3) cache.pools[id].ignore = true;
  }
  const v3 = Object.keys(cache.pools).filter(a => cache.pools[a].dex === "v3" && !cache.pools[a].c0 && !cache.pools[a].ignore);
  for (let i = 0; i < v3.length; i += 50) {
    const part = v3.slice(i, i + 50), calls = [];
    for (const a of part) calls.push([a, sel("factory()")], [a, sel("token0()")], [a, sel("token1()")], [a, sel("fee()")]);
    const r = await multicall(calls);
    part.forEach((a, k) => {
      const f = r[4 * k] ? wordAddr(words(r[4 * k])[0]) : null;
      if (!f || !CHAIN.VENUE_OF_FACTORY[f] || !r[4 * k + 1] || !r[4 * k + 2] || !r[4 * k + 3]) { cache.pools[a].ignore = true; return; }
      Object.assign(cache.pools[a], {
        c0: wordAddr(words(r[4 * k + 1])[0]), c1: wordAddr(words(r[4 * k + 2])[0]),
        fee: num(uint(words(r[4 * k + 3])[0])), hooks: CHAIN.ZERO, venue: CHAIN.VENUE_OF_FACTORY[f],
      });
    });
  }
}

// ----------------------------- rows -----------------------------------------
async function dexPairs(ids) {
  const out = {};
  for (let i = 0; i < ids.length; i += 30) {
    try {
      const j = await httpJson("https://api.dexscreener.com/latest/dex/pairs/elysium/" + ids.slice(i, i + 30).join(","));
      for (const p of (j && j.pairs) || []) out[String(p.pairAddress).toLowerCase()] = p;
    } catch (e) { }
  }
  return out;
}

async function buildRows(cache, opts) {
  const allowed = opts.hype ? [CHAIN.USDC, CHAIN.ZERO, CHAIN.WHYPE] : [CHAIN.USDC];
  const cands = Object.entries(cache.pools)
    .filter(([, p]) => p.c0 && !p.ignore)
    .map(([id, p]) => {
      const qs = quoteSideOf(p.c0, p.c1);
      return qs === null ? null : { id, p, qs, quote: qs ? p.c1 : p.c0, token: qs ? p.c0 : p.c1 };
    })
    .filter(x => x && allowed.includes(x.quote) && !allowed.includes(x.token))
    .sort((a, b) => (b.p.lastSeen || 0) - (a.p.lastSeen || 0) || (b.p.swaps || 0) - (a.p.swaps || 0))
    .slice(0, SETTINGS.MAX_POOLS);
  if (!cands.length) return [];
  await tokenMeta(cands.flatMap(c => [c.token, c.quote]), cache.meta);
  const calls = cands.map(c => c.p.dex === "v4" ? [CHAIN.STATE_VIEW, sel("getSlot0(bytes32)") + c.id.slice(2)] : [c.id, sel("slot0()")]);
  const [slots, supplies, hype, dx] = await Promise.all([
    multicall(calls), totalSupplies([...new Set(cands.map(c => c.token))]), hypeUsd(), dexPairs(cands.map(c => c.id)),
  ]);
  const now = Date.now();
  const rows = [];
  cands.forEach((c, i) => {
    const s = slots[i];
    if (!s) return;
    const w = words(s);
    const sqrt = uint(w[0]);
    if (sqrt === 0n) return;
    const lpFee = c.p.dex === "v4" ? num(uint(w[3]) & 0xFFFFFFn) : c.p.fee;
    const mt = cache.meta[c.token] || { symbol: "?", decimals: 18 }, mq = cache.meta[c.quote] || { decimals: 18 };
    const d0 = c.qs ? mt.decimals : mq.decimals, d1 = c.qs ? mq.decimals : mt.decimals;
    const p10 = priceFromSqrt(sqrt, d0, d1);
    const qusd = quoteUsdOf(c.quote, hype);
    const priceUsd = qusd ? (c.qs ? p10 : 1 / p10) * qusd : null;
    const sup = supplies[c.token];
    const p = dx[c.id] || null;
    const vol = (p && p.volume) || {}, chg = (p && p.priceChange) || {}, tx = (p && p.txns) || {};
    const created = p && p.pairCreatedAt ? p.pairCreatedAt : null;
    rows.push({
      id: c.id, dex: c.p.dex, venue: c.p.venue || c.p.dex, token: c.token, quote: c.quote,
      symbol: mt.symbol, quoteSymbol: CHAIN.QUOTE_SYMBOL[c.quote] || "?",
      lpFeePct: lpFee / 1e4, dynamicFee: c.p.dex === "v4" && (c.p.fee & DYNAMIC_FEE) !== 0,
      hooked: !!c.p.hooks && c.p.hooks !== CHAIN.ZERO,
      priceUsd, mcapUsd: sup !== null && sup !== undefined && priceUsd ? Number(sup) / 10 ** mt.decimals * priceUsd : null,
      tvlUsd: p && p.liquidity ? p.liquidity.usd : null,
      vol: { "1h": vol.h1 ?? null, "24h": vol.h24 ?? null }, chg: { "1h": chg.h1 ?? null, "6h": chg.h6 ?? null, "24h": chg.h24 ?? null },
      txns: { h1: tx.h1 || null, h24: tx.h24 || null },
      ageHours: created ? (now - created) / 3.6e6 : null,
      swapsSeen: c.p.swaps || 0, lastSeen: c.p.lastSeen || null, dex_known: !!p,
    });
  });
  markClones(rows);
  for (const r of rows) r.verdict = evaluate(r);
  return rows;
}

// Same symbol on more than one token: every one but the oldest pool is flagged.
function markClones(rows) {
  const by = {};
  for (const r of rows) (by[r.symbol.toLowerCase()] = by[r.symbol.toLowerCase()] || []).push(r);
  for (const list of Object.values(by)) {
    const tokens = [...new Set(list.map(r => r.token))];
    if (tokens.length < 2) continue;
    const oldest = list.slice().sort((a, b) => (b.ageHours || 0) - (a.ageHours || 0))[0].token;
    for (const r of list) if (r.token !== oldest) r.clone = { others: tokens.length - 1, original: oldest };
  }
}

// ----------------------------- entry check ----------------------------------
// Port of elysium_terminal/filters.py: gates must pass, flags are warnings.
function evaluate(r) {
  const g = SETTINGS.gates, f = SETTINGS.flags, gates = [], flags = [];
  const fee = r.lpFeePct;
  let hard = false;
  if (fee === null || fee < g.minLpFeePct) { gates.push(`fee LP ${fee}% < ${g.minLpFeePct}%`); hard = true; }
  else if (fee > g.maxLpFeePct) { gates.push(`fee LP ${fee}% > ${g.maxLpFeePct}%`); hard = true; }
  if (g.minPoolAgeMinutes && r.ageHours !== null && r.ageHours * 60 < g.minPoolAgeMinutes) gates.push(`pool baru ${Math.round(r.ageHours * 60)}m < ${g.minPoolAgeMinutes}m`);
  const tvl = r.tvlUsd;
  if (g.minTvlUsd) {
    if (tvl === null || tvl === undefined) gates.push("TVL belum ada di DexScreener");
    else if (tvl < g.minTvlUsd) gates.push(`TVL ${fmtUsd(tvl)} < ${fmtUsd(g.minTvlUsd)}`);
  }
  const fees24 = r.vol["24h"] !== null && fee !== null ? r.vol["24h"] * fee / 100 : null;
  const hours = r.ageHours !== null ? Math.min(24, Math.max(r.ageHours, 1 / 60)) : 24;
  const pace = fees24 !== null && tvl ? fees24 / tvl * 100 * 24 / hours : null;
  r.fees24 = fees24; r.feePace = pace;
  if (g.minFeePctDay && (pace === null || pace < g.minFeePctDay)) gates.push(`fee ${pace === null ? "?" : pace.toFixed(1)}%/hari < ${g.minFeePctDay}%/hari`);
  const c1 = r.chg["1h"];
  const pumped = g.maxPriceChg1hPct !== null && c1 !== null && c1 > g.maxPriceChg1hPct;
  if (pumped) gates.push(`harga 1j ${fmtPct(c1, 0)} > +${g.maxPriceChg1hPct}% (tunggu dip)`);

  if (f.pump1hPct !== null && (c1 || 0) >= f.pump1hPct && !pumped) flags.push(`pump 1j ${fmtPct(c1, 0)}`);
  if (f.drop6hPct !== null && r.chg["6h"] !== null && r.chg["6h"] <= f.drop6hPct) flags.push(`turun 6j ${fmtPct(r.chg["6h"], 0)}`);
  if (f.minTvlUsd && tvl !== null && tvl !== undefined && tvl < f.minTvlUsd) flags.push(`TVL tipis ${fmtUsd(tvl)}`);
  if (f.youngPoolHours !== null && r.ageHours !== null && r.ageHours < f.youngPoolHours) flags.push(`pool muda ${fmtAge(r.ageHours)}`);
  const vm = r.vol["24h"] !== null && r.mcapUsd ? r.vol["24h"] / r.mcapUsd : null;
  r.volMcap = vm;
  if (f.volMcapBand && vm !== null && (vm < f.volMcapBand[0] || vm > f.volMcapBand[1])) flags.push(`vol/mcap 24j ${vm.toFixed(2)}x (di luar ${f.volMcapBand[0]}-${f.volMcapBand[1]}x)`);
  const h1 = r.txns.h1 || {}, n1 = (h1.buys || 0) + (h1.sells || 0);
  if (f.sellsShare1hPct && n1 >= 20 && h1.sells / n1 * 100 >= f.sellsShare1hPct) flags.push(`seller ${Math.round(h1.sells / n1 * 100)}% trade 1j`);
  if (r.clone) flags.push(`kloningan: ${r.clone.others} token lain pakai simbol ${r.symbol}`);
  if (r.hooked) flags.push("pool ber-hook");
  const level = hard ? "SKIP" : gates.length ? "WAIT" : flags.length ? "CAREFUL" : "OPEN";
  return { level, gates, flags };
}

const LEVEL_COLOR = { OPEN: "green", CAREFUL: "amber", WAIT: "blue", SKIP: "red" };
const LEVEL_RANK = { OPEN: 0, CAREFUL: 1, WAIT: 2, SKIP: 3 };
const SORTS = {
  fee: { label: "fee/hari", key: r => r.feePace ?? -1 },
  tvl: { label: "TVL", key: r => r.tvlUsd ?? -1 },
  vol: { label: "vol 24j", key: r => r.vol["24h"] ?? -1 },
  chg: { label: "harga 1j", key: r => r.chg["1h"] ?? -999 },
};
function sortRows(rows, by = "fee") {
  const k = SORTS[by].key;
  return rows.slice().sort((a, b) => LEVEL_RANK[a.verdict.level] - LEVEL_RANK[b.verdict.level] || k(b) - k(a));
}

// ----------------------------- load -----------------------------------------
function parseParam(s) {
  const o = { hype: SETTINGS.QUOTES.toUpperCase().includes("HYPE"), minMcap: SETTINGS.MIN_MCAP_USD, passOnly: false };
  for (const t of String(s || "").trim().split(/[\s,]+/).filter(Boolean)) {
    const m = t.match(/^(\d+(?:\.\d+)?)([kKmMbB]?)$/);
    if (m) o.minMcap = parseFloat(m[1]) * ({ k: 1e3, m: 1e6, b: 1e9 }[m[2].toLowerCase()] || 1);
    else if (/^hype$/i.test(t)) o.hype = true;
    else if (/^usdc$/i.test(t)) o.hype = false;
    else if (/^(lolos|pass|open)$/i.test(t)) o.passOnly = true;
  }
  return o;
}

async function load(opts, inWidget) {
  const st = store("elysium-pool.json");
  const cache = st.read({ v: 1, scannedTo: 0, pools: {}, meta: {} });
  const head = await blockNumber();
  const first = !cache.scannedTo;
  await scan(cache, head, inWidget && !first ? SETTINGS.SCAN_BLOCKS_WIDGET : SETTINGS.SCAN_BLOCKS_APP);
  if (first || !inWidget || Object.keys(cache.pools).length < 30) await seedFromDexScreener(cache, opts.hype ? [CHAIN.USDC, CHAIN.WHYPE] : [CHAIN.USDC]);
  const cutoff = Date.now() - SETTINGS.FORGET_HOURS * 3.6e6;
  for (const [id, p] of Object.entries(cache.pools)) if ((p.lastSeen || 0) < cutoff) delete cache.pools[id];
  await resolveKeys(cache, head);
  st.write(cache);
  let rows = await buildRows(cache, opts);
  st.write(cache);
  rows = rows.filter(r => !opts.minMcap || (r.mcapUsd || 0) >= opts.minMcap);
  return { rows, at: Date.now(), head };
}

// ----------------------------- widget ---------------------------------------
function buildWidget(data, opts) {
  const fam = config.widgetFamily || "medium";
  let rows = sortRows(data.rows);
  if (opts.passOnly) rows = rows.filter(r => r.verdict.level === "OPEN" || r.verdict.level === "CAREFUL");
  const w = widgetBase();
  w.url = "scriptable:///run/" + encodeURIComponent(Script.name());
  w.refreshAfterDate = new Date(Date.now() + 10 * 60000);
  const head = w.addStack();
  head.centerAlignContent();
  addText(head, "◆ ELYSIUM POOL", fam === "small" ? 11 : 12, "accent", "bold");
  head.addSpacer();
  const nOpen = data.rows.filter(r => r.verdict.level === "OPEN").length;
  addText(head, `${nOpen} OPEN`, 10, nOpen ? "green" : "muted", "medium");
  w.addSpacer(6);
  const n = fam === "small" ? 4 : fam === "medium" ? 5 : fam === "large" ? 14 : 16;
  if (!rows.length) addText(w, "Belum ada pool yang cocok. Buka di app sekali buat scan lebih jauh.", 11, "muted").lineLimit = 3;
  for (const r of rows.slice(0, n)) {
    const s = w.addStack();
    s.centerAlignContent();
    if (fam !== "small") s.url = dexUrl(r.id);
    const dot = s.addText("●");
    dot.font = Font.systemFont(8); dot.textColor = col(LEVEL_COLOR[r.verdict.level]);
    s.addSpacer(4);
    const sym = addText(s, r.symbol, 12, "text", "bold");
    if (fam === "small") {
      s.addSpacer();
      addText(s, r.feePace !== null ? r.feePace.toFixed(1) + "%" : "--", 11, "text", "regular", true);
    } else {
      s.addSpacer(4); addText(s, fmtFee(r.lpFeePct) + (opts.hype && r.quoteSymbol !== "USDC" ? " " + r.quoteSymbol : ""), 9, "faint");
      s.addSpacer();
      const c = s.addStack(); c.size = new Size(62, 0);
      c.addSpacer(); addText(c, r.feePace !== null ? r.feePace.toFixed(1) + "%" : "--", 11, "text", "regular", true);
      const t = s.addStack(); t.size = new Size(54, 0);
      t.addSpacer(); addText(t, fmtUsd(r.tvlUsd), 11, "muted", "regular", true);
      const h = s.addStack(); h.size = new Size(48, 0);
      h.addSpacer(); addText(h, fmtPct(r.chg["1h"], 0), 11, (r.chg["1h"] || 0) >= 0 ? "green" : "red", "regular", true);
      if (fam !== "medium") { const m = s.addStack(); m.size = new Size(56, 0); m.addSpacer(); addText(m, fmtUsd(r.mcapUsd), 11, "muted", "regular", true); }
    }
    w.addSpacer(fam === "small" ? 3 : 4);
  }
  w.addSpacer();
  const foot = w.addStack();
  addText(foot, fam === "small" ? hhmm(data.at) : `fee LP · fee/hari÷TVL · TVL · 1j${fam !== "medium" ? " · mcap" : ""} · ${hhmm(data.at)}`, 9, "faint");
  return w;
}

// ----------------------------- table ----------------------------------------
async function showTable(opts) {
  const t = new UITable();
  t.showSeparators = true;
  let data = null, sort = "fee", passOnly = opts.passOnly, err = null, loading = true;
  const reload = async () => {
    loading = true; render();
    try { data = await load(opts, false); err = null; } catch (e) { err = e; }
    loading = false; render();
  };
  function render() {
    t.removeAllRows();
    const h = new UITableRow();
    h.isHeader = true; h.height = 60;
    const c = h.addText("◆ Elysium Pool", loading ? "membaca chain…" : data ? `${data.rows.length} pool ${opts.hype ? "USDC + HYPE" : "USDC"} · ${hhmm(data.at)} · baca doang` : "");
    c.titleFont = Font.boldSystemFont(18); c.subtitleColor = col("muted");
    t.addRow(h);
    const b = new UITableRow();
    b.height = 44;
    const addBtn = (label, fn, w) => { const x = b.addButton(label); x.widthWeight = w; x.onTap = fn; return x; };
    addBtn(`urut: ${SORTS[sort].label}`, () => { const k = Object.keys(SORTS); sort = k[(k.indexOf(sort) + 1) % k.length]; render(); }, 36);
    addBtn(passOnly ? "cuma lolos" : "semua", () => { passOnly = !passOnly; render(); }, 28);
    addBtn(opts.hype ? "USDC+HYPE" : "USDC", () => { opts.hype = !opts.hype; reload(); }, 22);
    addBtn("⟳", () => reload(), 14);
    t.addRow(b);
    if (err) { const r = new UITableRow(); r.height = 80; const x = r.addText("Gagal baca: " + String(err.message || err)); x.titleColor = col("red"); x.titleFont = Font.systemFont(13); t.addRow(r); }
    if (data) {
      let rows = sortRows(data.rows, sort);
      if (passOnly) rows = rows.filter(r => r.verdict.level === "OPEN" || r.verdict.level === "CAREFUL");
      for (const r of rows) t.addRow(poolRow(r));
      const f = new UITableRow(); f.height = 40;
      const x = f.addText(`Elysium Pool ${VERSION} · RPC ${RPC_CALLS} call · fee 24j = vol × fee LP (perkiraan)`);
      x.titleFont = Font.systemFont(10); x.titleColor = col("faint");
      t.addRow(f);
    }
    t.reload();
  }
  render();
  const shown = t.present(false);
  await reload();
  await shown;
}

function poolRow(r) {
  const row = new UITableRow();
  row.height = 58;
  row.dismissOnSelect = false;
  const lv = r.verdict.level;
  const a = row.addText(`${r.symbol}${opts_hypeTag(r)}`, `${lv} · ${r.venue} · fee ${fmtFee(r.lpFeePct)}${r.dynamicFee ? " dinamis" : ""} · umur ${fmtAge(r.ageHours)}`);
  a.widthWeight = 40; a.titleFont = Font.boldSystemFont(15); a.subtitleColor = col(LEVEL_COLOR[lv]); a.subtitleFont = Font.systemFont(11);
  const b = row.addText(r.feePace !== null ? r.feePace.toFixed(1) + "%/hari" : "--", `TVL ${fmtUsd(r.tvlUsd)}`);
  b.widthWeight = 24; b.rightAligned(); b.titleFont = Font.regularMonospacedSystemFont(13); b.subtitleColor = col("muted"); b.subtitleFont = Font.systemFont(11);
  const c = row.addText(fmtPct(r.chg["1h"], 1), `mcap ${fmtUsd(r.mcapUsd)}`);
  c.widthWeight = 26; c.rightAligned(); c.titleFont = Font.regularMonospacedSystemFont(13); c.titleColor = col((r.chg["1h"] || 0) >= 0 ? "green" : "red");
  c.subtitleColor = col("muted"); c.subtitleFont = Font.systemFont(11);
  row.onSelect = () => poolDetail(r);
  return row;
}
const fmtFee = f => f === null || f === undefined ? "?" : +f.toFixed(2) + "%";
const opts_hypeTag = r => r.quoteSymbol === "USDC" ? "" : " · " + r.quoteSymbol;

async function poolDetail(r) {
  const v = r.verdict;
  const lines = [
    `${v.level}${v.gates.length ? "" : " · gates lolos"}`,
    ...v.gates.map(x => "✗ " + x),
    ...v.flags.map(x => "⚠ " + x),
    "",
    `fee LP ${fmtFee(r.lpFeePct)} · fee 24j ≈ ${fmtUsd(r.fees24)} · ${r.feePace !== null ? r.feePace.toFixed(2) + "%/hari (APR " + Math.round(r.feePace * 365) + "%)" : "--"}`,
    `TVL ${fmtUsd(r.tvlUsd)} · vol 1j ${fmtUsd(r.vol["1h"])} · 24j ${fmtUsd(r.vol["24h"])}`,
    `harga ${r.priceUsd ? "$" + r.priceUsd.toPrecision(4) : "--"} · 1j ${fmtPct(r.chg["1h"])} · 6j ${fmtPct(r.chg["6h"])} · 24j ${fmtPct(r.chg["24h"])}`,
    `mcap ${fmtUsd(r.mcapUsd)}${r.volMcap !== null && r.volMcap !== undefined ? " · vol/mcap " + r.volMcap.toFixed(2) + "x" : ""} · umur ${fmtAge(r.ageHours)}`,
    `${r.venue}${r.hooked ? " · ber-hook" : ""} · ${r.id.slice(0, 10)}…`,
    "",
    "Buka posisi dari Elysium Terminal di Mac (script ini baca doang).",
  ];
  const al = new Alert();
  al.title = `${r.symbol} / ${r.quoteSymbol}`;
  al.message = lines.join("\n");
  al.addAction("DexScreener");
  al.addAction("Salin pool id");
  al.addAction("Salin alamat token");
  al.addCancelAction("Tutup");
  const i = await al.presentSheet();
  if (i === 0) Safari.open(dexUrl(r.id));
  else if (i === 1) Pasteboard.copy(r.id);
  else if (i === 2) Pasteboard.copy(r.token);
}

// ----------------------------- main -----------------------------------------
async function main() {
  const opts = parseParam(args.widgetParameter || (args.queryParameters || {}).p);
  if (config.runsInWidget) {
    let w;
    try { w = buildWidget(await load(opts, true), opts); }
    catch (e) { w = errorWidget("Elysium Pool", e); }
    Script.setWidget(w);
  } else {
    await showTable(opts);
  }
  Script.complete();
}

if (!globalThis.__ELYSIUM_NO_MAIN__) await main();
