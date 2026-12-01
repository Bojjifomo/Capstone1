# Elysium di iPhone (Scriptable): Pool + Portfolio, baca doang

Dua script [Scriptable](https://scriptable.app) yang mirip **RH Pool** dan **RH Portfolio** di LP Web, tapi buat Elysium (chain 99901). Bedanya:

- **Baca doang.** Nggak ada private key di HP dan nggak ada tombol transaksi. Buka, close, claim, re-entry, flip, dan auto TP tetap dijalankan dari Elysium Terminal di Mac.
- **Jalan sendiri di HP.** Nggak butuh Mac atau Tailscale. Datanya langsung dari RPC Elysium (`rpc.elysium.kinetiq.xyz`) dan DexScreener, dua-duanya gratis tanpa key.

| Script | Isi |
| --- | --- |
| **Elysium Pool** | Pool Uniswap v4 + v3 (ElysiumSwap dan Uniswap) yang quote-nya USDC, diurutkan dari fee per hari ÷ TVL, plus ENTRY CHECK `OPEN / CAREFUL / WAIT / SKIP` dengan aturan yang sama dengan terminal. Tap baris buat lihat alasannya + DexScreener. |
| **Elysium Portfolio** | Total portfolio (net worth = posisi + fee belum claim + USDC nganggur + HYPE + sisa token), lalu posisi LP satu wallet: nilai, fee belum di-claim, PnL, fee %/hari, umur, in range / di atas / di bawah, posisi harga di range, mcap batas range. Ada notifikasi iPhone kalau posisi keluar range atau balik masuk. |

## Pasang

1. Install **Scriptable** dari App Store.
2. Buka file `Elysium Pool.js` di folder ini (di GitHub: tombol **Raw**), select all, copy.
3. Scriptable: **+** → paste → tap judul di atas → kasih nama **Elysium Pool**. Jalanin sekali (▶).
4. Ulangi buat `Elysium Portfolio.js` → nama **Elysium Portfolio**. Waktu pertama dijalanin dia nanya **alamat wallet** (0x…, alamat publik). Alamat itu disimpan di Keychain HP. **Jangan isi private key**: script ini nggak butuh dan nggak minta.
5. Home Screen → tahan → **+** → Scriptable → pilih ukuran → tap widget → **Script**: Elysium Pool / Elysium Portfolio.

Kalau ada versi baru, paste ulang file-nya ke script yang sama. Wallet di Keychain dan daftar pool yang udah ketemu tetap aman.

## Parameter widget

**Elysium Pool** (boleh kosong, bisa digabung pakai spasi):

| Parameter | Artinya |
| --- | --- |
| `HYPE` | pool HYPE / WHYPE juga ikut (default cuma USDC) |
| `500K`, `2M` | mcap minimal |
| `lolos` | cuma yang OPEN / CAREFUL |

**Elysium Portfolio**: kosong = wallet dari Keychain. Isi alamat lain (0x…) kalau mau widget kedua buat wallet lain.

## Angkanya dari mana

- **Pool yang muncul**: tiap kali jalan, script baca swap beberapa menit terakhir dari chain (widget ±5 menit, app ±25 menit), terus pool yang ketemu disimpan di file `elysium-pool.json` di HP. Pool yang 48 jam nggak ada swap dihapus. Pool USDC teratas dari DexScreener juga ikut dimasukin. Jadi daftarnya makin lengkap tiap widget refresh.
- **Fee per hari** = volume 24 jam (DexScreener) × fee LP pool sekarang (dari chain, jadi fee dinamis kebaca) ÷ TVL. Ini perkiraan. Terminal di Mac pakai fee dari chain, jadi angkanya bisa beda sedikit.
- **Mcap** = total supply × harga dari pool itu sendiri (slot0), bukan angka mcap DexScreener.
- **Posisi**: NFT dari log Transfer PositionManager v4 dan dua NPM v3, terus dicek `ownerOf`. NFT yang udah keluar dari wallet (close, dikirim) langsung dibuang. Ladder yang dibuka dalam satu transaksi jadi satu baris.
- **Fee belum claim**: v4 dari fee growth StateView, v3 dari `collect()` statis (eth_call, nggak ngirim apa-apa).
- **Deposit dan PnL**: rumus yang sama dengan terminal, yaitu USDC/HYPE yang dibutuhin ladder satu sisi buat likuiditasnya. PnL = nilai + fee belum claim − deposit. Posisi yang dibuka dua sisi (full range, dll) PnL-nya kosong. Fee yang udah di-claim nggak dihitung.

Widget iPhone di-refresh sama iOS kira-kira tiap 10–15 menit, nggak bisa dipaksa lebih sering. Buka di app buat data paling baru (tombol ⟳).

## Buat yang ngedit

Jangan edit dua file `.js` di atas langsung. Kodenya ada di `src/`: `core.js` (RPC, multicall, keccak, format, dipakai dua-duanya), `pool.js`, dan `portfolio.js`. Abis edit, jalanin:

```bash
node elysium_terminal/scriptable/build.mjs
```

```bash
node elysium_terminal/scriptable/tests/test_scriptable.mjs
```

Tes itu jalan tanpa internet dan juga dijalanin di CI. `tests/shim.mjs` niruin API Scriptable di Node (widget dicatat jadi pohon dan bisa digambar ke HTML), jadi script bisa dites live dari komputer:

```bash
NODE_USE_ENV_PROXY=1 node -e 'import("./elysium_terminal/scriptable/tests/shim.mjs").then(async s => { const r = await s.runScript("elysium_terminal/scriptable/Elysium Pool.js", {}); console.log(s.tableText(r.rec.tables[0])) })'
```

(`NODE_USE_ENV_PROXY=1` cuma perlu kalau internetnya lewat proxy.)
