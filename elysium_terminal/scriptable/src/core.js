// ============================== CORE (shared) ==============================
// Same block in "Elysium Pool" and "Elysium Portfolio". Edit src/core.js and run
// `node elysium_terminal/scriptable/build.mjs`, never the built files.

const CHAIN = {
  id: 99901,
  rpcs: ["https://rpc.elysium.kinetiq.xyz"],
  POOL_MANAGER: "0xe2e105d3f7209a9da11f83ccf3e7398a753823f1",
  POSITION_MANAGER: "0x1d1c51b9d07fd27d36412a2b66cc23d19eb3e518",
  STATE_VIEW: "0x27ed73ae0652fdcf71d6793412a7525f32be9dfe",
  MULTICALL3: "0xca11bde05977b3631167028862be2a173976ca11",
  ES_V3_FACTORY: "0x7266c0ecff2a687b4ad0ead7b24840929540b697",
  ES_V3_NPM: "0xc6dc519451f58dfd27bb2920eefae57597bd91f5",
  UNI_V3_FACTORY: "0x1707327f626496a7b5b3872e7e4d2879df7d7a9f",
  UNI_V3_NPM: "0xf025e0fe9e331a0ef05c2ad3c4e9c64b625cda6f",
  HYPE_REF_POOL: "0xec2e846b66eee17bc856129aa9e9b1baee4d521d",   // USDC/WHYPE 1% on ElysiumSwap
  ZERO: "0x0000000000000000000000000000000000000000",
  USDC: "0xb47c4c8f73f009cc0c0d3f92b388d13e293f0b65",
  WHYPE: "0xba876237b0f021a6c6d852d6c26e107997cc5e81",
};
CHAIN.VENUE_OF_FACTORY = { [CHAIN.ES_V3_FACTORY]: "ElysiumSwap v3", [CHAIN.UNI_V3_FACTORY]: "Uniswap v3" };
CHAIN.QUOTE_SYMBOL = { [CHAIN.USDC]: "USDC", [CHAIN.ZERO]: "HYPE", [CHAIN.WHYPE]: "WHYPE" };
CHAIN.QUOTE_DECIMALS = { [CHAIN.USDC]: 6, [CHAIN.ZERO]: 18, [CHAIN.WHYPE]: 18 };
const DYNAMIC_FEE = 0x800000;

// ----------------------------- keccak-256 -----------------------------------
const KECCAK_RC = [
  0x0000000000000001n, 0x0000000000008082n, 0x800000000000808An, 0x8000000080008000n,
  0x000000000000808Bn, 0x0000000080000001n, 0x8000000080008081n, 0x8000000000008009n,
  0x000000000000008An, 0x0000000000000088n, 0x0000000080008009n, 0x000000008000000An,
  0x000000008000808Bn, 0x800000000000008Bn, 0x8000000000008089n, 0x8000000000008003n,
  0x8000000000008002n, 0x8000000000000080n, 0x000000000000800An, 0x800000008000000An,
  0x8000000080008081n, 0x8000000000008080n, 0x0000000080000001n, 0x8000000080008008n,
];
const KECCAK_RHO = [1, 3, 6, 10, 15, 21, 28, 36, 45, 55, 2, 14, 27, 41, 56, 8, 25, 43, 62, 18, 39, 61, 20, 44];
const KECCAK_PI = [10, 7, 11, 17, 18, 3, 5, 16, 8, 21, 24, 4, 15, 23, 19, 13, 12, 2, 20, 14, 22, 9, 6, 1];
const M64 = (1n << 64n) - 1n;
const rotl64 = (x, n) => ((x << n) | (x >> (64n - n))) & M64;

// bytes: array of numbers 0-255. Returns lowercase hex without 0x.
function keccakBytes(bytes) {
  bytes = bytes.slice();
  const rate = 136, pad = rate - (bytes.length % rate);
  if (pad === 1) bytes.push(0x81);
  else { bytes.push(0x01); for (let i = 1; i < pad - 1; i++) bytes.push(0); bytes.push(0x80); }
  const s = new Array(25).fill(0n);
  for (let off = 0; off < bytes.length; off += rate) {
    for (let i = 0; i < 17; i++) {
      let lane = 0n;
      for (let b = 0; b < 8; b++) lane |= BigInt(bytes[off + i * 8 + b]) << BigInt(b * 8);
      s[i] ^= lane;
    }
    for (let round = 0; round < 24; round++) {
      const C = [0, 1, 2, 3, 4].map(x => s[x] ^ s[x + 5] ^ s[x + 10] ^ s[x + 15] ^ s[x + 20]);
      for (let x = 0; x < 5; x++) {
        const D = C[(x + 4) % 5] ^ rotl64(C[(x + 1) % 5], 1n);
        for (let y = 0; y < 25; y += 5) s[x + y] = (s[x + y] ^ D) & M64;
      }
      let cur = s[1];
      for (let t = 0; t < 24; t++) { const j = KECCAK_PI[t], tmp = s[j]; s[j] = rotl64(cur, BigInt(KECCAK_RHO[t])); cur = tmp; }
      for (let y = 0; y < 25; y += 5) {
        const a = s.slice(y, y + 5);
        for (let x = 0; x < 5; x++) s[y + x] = (a[x] ^ ((~a[(x + 1) % 5] & M64) & a[(x + 2) % 5])) & M64;
      }
      s[0] = (s[0] ^ KECCAK_RC[round]) & M64;
    }
  }
  let out = "";
  for (let i = 0; i < 4; i++) { let lane = s[i]; for (let b = 0; b < 8; b++) { out += Number(lane & 0xFFn).toString(16).padStart(2, "0"); lane >>= 8n; } }
  return out;
}
const hexBytes = h => { const s = h.replace(/^0x/, ""); const o = []; for (let i = 0; i < s.length; i += 2) o.push(parseInt(s.substr(i, 2), 16)); return o; };
const keccakHex = h => keccakBytes(hexBytes(h));
const keccakText = t => keccakBytes(Array.from(unescape(encodeURIComponent(t)), c => c.charCodeAt(0)));
const SEL_CACHE = {};
const sel = sig => SEL_CACHE[sig] || (SEL_CACHE[sig] = keccakText(sig).slice(0, 8));
const topicOf = sig => "0x" + keccakText(sig);

// ----------------------------- ABI helpers ----------------------------------
const TWO256 = 1n << 256n;
const word = v => { let b = BigInt(v); if (b < 0n) b += TWO256; return b.toString(16).padStart(64, "0"); };
const addrWord = a => a.toLowerCase().replace(/^0x/, "").padStart(64, "0");
const words = h => { const s = String(h || "").replace(/^0x/, ""); const o = []; for (let i = 0; i + 64 <= s.length; i += 64) o.push(s.slice(i, i + 64)); return o; };
const uint = w => BigInt("0x" + (w || "0"));
const int = (w, bits = 256) => {   // two's complement of the low `bits` bits
  const m = (1n << BigInt(bits)) - 1n, v = uint(w) & m;
  return v >= (1n << BigInt(bits - 1)) ? v - (1n << BigInt(bits)) : v;
};
const wordAddr = w => "0x" + String(w).slice(24).toLowerCase();
const num = b => Number(b);

function poolIdOf(key) {
  return "0x" + keccakHex(addrWord(key.currency0) + addrWord(key.currency1) + word(key.fee) + word(key.tickSpacing) + addrWord(key.hooks));
}

// ----------------------------- HTTP / RPC -----------------------------------
async function httpJson(url, body, timeout = 25) {
  const req = new Request(url);
  req.timeoutInterval = timeout;
  req.headers = { "Accept": "application/json", "Content-Type": "application/json" };
  if (body !== undefined) { req.method = "POST"; req.body = JSON.stringify(body); }
  return await req.loadJSON();
}

let RPC_CALLS = 0;
async function rpc(method, params, timeout = 30) {
  let last;
  for (let attempt = 0; attempt < 3; attempt++) {
    const url = CHAIN.rpcs[attempt % CHAIN.rpcs.length];
    try {
      RPC_CALLS++;
      const j = await httpJson(url, { jsonrpc: "2.0", id: 1, method, params }, timeout);
      if (j && j.error) { last = new Error(j.error.message || "rpc error"); if (/limit|range|too many/i.test(last.message)) throw last; continue; }
      return j.result;
    } catch (e) { last = e; if (/limit|range|too many/i.test(String(e.message))) throw e; }
  }
  throw last || new Error("rpc gagal");
}
const ethCall = (to, data, from) => rpc("eth_call", [from ? { to, data: "0x" + data, from } : { to, data: "0x" + data }, "latest"]);
const blockNumber = async () => parseInt(await rpc("eth_blockNumber", []), 16);

// Multicall3.tryAggregate(false, (address,bytes)[]) → [returndata hex | null]
async function multicall(calls, chunk = 80) {
  const out = [];
  for (let i = 0; i < calls.length; i += chunk) {
    const part = calls.slice(i, i + chunk);
    const n = part.length;
    const bodies = part.map(([to, data]) => {
      const d = data.replace(/^0x/, ""), len = d.length / 2, padded = d.padEnd(Math.ceil(len / 32) * 64, "0");
      return addrWord(to) + word(64) + word(len) + padded;
    });
    let offs = "", pos = 32 * n;
    for (const b of bodies) { offs += word(pos); pos += b.length / 2; }
    const data = sel("tryAggregate(bool,(address,bytes)[])") + word(0) + word(64) + word(n) + offs + bodies.join("");
    let ret;
    try { ret = await ethCall(CHAIN.MULTICALL3, data); }
    catch (e) { if (chunk > 10) { out.push(...await multicall(part, Math.ceil(chunk / 3))); continue; } throw e; }
    const h = ret.replace(/^0x/, "");
    const at = byte => h.slice(byte * 2, byte * 2 + 64);
    const arr = num(uint(at(0)));
    const len = num(uint(at(arr)));
    for (let k = 0; k < len; k++) {
      const t = arr + 32 + num(uint(at(arr + 32 + 32 * k)));
      const ok = uint(at(t)) !== 0n;
      const b = t + num(uint(at(t + 32)));
      const bl = num(uint(at(b)));
      out.push(ok ? h.slice((b + 32) * 2, (b + 32 + bl) * 2) : null);
    }
  }
  return out;
}

async function getLogs(address, topics, from, to) {
  const f = { topics, fromBlock: "0x" + from.toString(16), toBlock: "0x" + to.toString(16) };
  if (address) f.address = address;
  try { return await rpc("eth_getLogs", [f], 60) || []; }
  catch (e) {
    if (to - from < 50) throw e;
    const mid = Math.floor((from + to) / 2);   // node says too many logs: halve and retry
    return (await getLogs(address, topics, from, mid)).concat(await getLogs(address, topics, mid + 1, to));
  }
}

// ----------------------------- tokens / prices -------------------------------
async function tokenMeta(addrs, cache) {
  const need = [...new Set(addrs.map(a => a.toLowerCase()))].filter(a => !cache[a] && a !== CHAIN.ZERO);
  if (cache[CHAIN.ZERO] === undefined) cache[CHAIN.ZERO] = { symbol: "HYPE", decimals: 18 };
  if (need.length) {
    const calls = [];
    for (const a of need) calls.push([a, sel("symbol()")], [a, sel("decimals()")]);
    const r = await multicall(calls);
    need.forEach((a, i) => {
      cache[a] = { symbol: decodeString(r[2 * i]) || a.slice(2, 8), decimals: r[2 * i + 1] ? num(uint(words(r[2 * i + 1])[0])) : 18 };
    });
  }
  return cache;
}
function decodeString(h) {
  if (!h) return null;
  const w = words(h);
  try {
    if (w.length >= 3) {
      const len = num(uint(w[1]));
      const hex = h.replace(/^0x/, "").slice(128, 128 + len * 2);
      return decodeURIComponent(escape(String.fromCharCode(...hexBytes(hex)))).replace(/[\u0000-\u001f]/g, "").trim();
    }
    if (w.length === 1) return String.fromCharCode(...hexBytes(w[0]).filter(c => c > 31)).trim();   // bytes32 symbols
  } catch (e) { }
  return null;
}
async function totalSupplies(addrs) {
  const r = await multicall(addrs.map(a => [a, sel("totalSupply()")]));
  const o = {};
  addrs.forEach((a, i) => { o[a] = r[i] ? uint(words(r[i])[0]) : null; });
  return o;
}

// currency1 per currency0, in whole tokens
const priceFromSqrt = (sqrtX96, d0, d1) => { const s = Number(sqrtX96) / 2 ** 96; return s * s * 10 ** (d0 - d1); };

async function hypeUsd() {
  try {
    const r = await ethCall(CHAIN.HYPE_REF_POOL, sel("slot0()"));
    const p = priceFromSqrt(uint(words(r)[0]), 6, 18);   // token0 USDC, token1 WHYPE: WHYPE per USDC
    return p ? 1 / p : null;
  } catch (e) { return null; }
}

// Quote rank: USDC first, then native HYPE / WHYPE. The other token is the one being LP'd.
function quoteSideOf(c0, c1) {
  const rank = a => a === CHAIN.USDC ? 2 : (a === CHAIN.ZERO || a === CHAIN.WHYPE) ? 1 : 0;
  const r0 = rank(c0), r1 = rank(c1);
  if (!r0 && !r1) return null;
  return r1 >= r0 ? 1 : 0;
}
const quoteUsdOf = (q, hype) => q === CHAIN.USDC ? 1 : hype;

// ----------------------------- files ----------------------------------------
function store(name) {
  const fm = FileManager.local();
  const path = fm.joinPath(fm.documentsDirectory(), name);
  return {
    read(fallback) { try { return fm.fileExists(path) ? JSON.parse(fm.readString(path)) : fallback; } catch (e) { return fallback; } },
    write(v) { try { fm.writeString(path, JSON.stringify(v)); } catch (e) { } },
  };
}

// ----------------------------- formatting -----------------------------------
function fmtUsd(v, sign = false) {
  if (v === null || v === undefined || !isFinite(v)) return "--";
  const s = sign ? (v > 0 ? "+" : v < 0 ? "-" : "") : (v < 0 ? "-" : "");
  const a = Math.abs(v);
  const body = a >= 1e9 ? (a / 1e9).toFixed(2) + "B" : a >= 1e6 ? (a / 1e6).toFixed(2) + "M" : a >= 1e4 ? (a / 1e3).toFixed(1) + "K"
    : a >= 100 ? a.toFixed(0) : a >= 1 ? a.toFixed(2) : a.toFixed(3);
  return s + "$" + body;
}
const fmtPct = (v, d = 1, sign = true) => v === null || v === undefined || !isFinite(v) ? "--" : (sign && v > 0 ? "+" : "") + v.toFixed(d) + "%";
const fmtAge = h => h === null || h === undefined ? "?" : h < 1 ? Math.round(h * 60) + "m" : h < 48 ? h.toFixed(1) + "j" : Math.round(h / 24) + "h";
const hhmm = t => { const d = new Date(t); return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0"); };

const COLORS = {
  bg0: "#11131A", bg1: "#07080C", text: "#E9EDF5", muted: "#8B93A7", faint: "#5B6274",
  green: "#30D158", red: "#FF453A", pink: "#FF375F", amber: "#FFD60A", blue: "#64D2FF", accent: "#C3F53C",
};
const col = k => new Color(COLORS[k] || k);
function widgetBase(title) {
  const w = new ListWidget();
  const g = new LinearGradient();
  g.colors = [col("bg0"), col("bg1")];
  g.locations = [0, 1];
  w.backgroundGradient = g;
  w.setPadding(12, 14, 12, 14);
  return w;
}
function addText(stack, text, size, color = "text", weight = "regular", mono = false) {
  const t = stack.addText(String(text));
  t.font = mono ? (weight === "bold" ? Font.boldMonospacedSystemFont(size) : Font.regularMonospacedSystemFont(size))
    : weight === "bold" ? Font.boldSystemFont(size) : weight === "medium" ? Font.mediumSystemFont(size) : Font.systemFont(size);
  t.textColor = col(color);
  t.lineLimit = 1;
  t.minimumScaleFactor = 0.6;
  return t;
}
function errorWidget(title, e) {
  const w = widgetBase();
  addText(w, title, 13, "text", "bold");
  w.addSpacer(6);
  const t = addText(w, "Gagal: " + String(e && e.message || e).slice(0, 140), 11, "red");
  t.lineLimit = 4;
  w.addSpacer();
  addText(w, "coba lagi " + hhmm(Date.now() + 15 * 60000), 9, "faint");
  w.refreshAfterDate = new Date(Date.now() + 15 * 60000);
  return w;
}
const dexUrl = pool => "https://dexscreener.com/elysium/" + pool;
// ============================ END CORE ======================================
