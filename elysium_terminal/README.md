# Elysium Terminal: buka posisi + liat portfolio di Elysium

Sama idenya kayak **RH Terminal**, tapi chain-nya Elysium (bukan Robinhood) dan quote-nya **USDC / HYPE**.
Server di Mac, dibuka dari browser Mac dan HP (Tailscale). `rh_terminal` nggak diubah: ini paket sendiri,
port sendiri, env sendiri.

| Fitur | Isinya |
| --- | --- |
| **Pool dari chain** | Index swap Uniswap **v4** (PoolManager) dan Uniswap **v3** (ElysiumSwap + Uniswap resmi). Fee, volume, jumlah swap per 5m / 1h / 6h / 24h. |
| **ENTRY CHECK** | `OPEN / CAREFUL / WAIT / SKIP` (aturan DLMM Terminal, sama dengan RH Terminal). Fee 0 / honeypot = SKIP. Pool < 1 jam, TVL tipis, **fee 24h ÷ TVL < 2%/hari** (pool < 24 jam dihitung dari umurnya), **harga naik > +5% sejam (tunggu dip)** = WAIT. Pump, dump, seller dominan, pool ber-hook, **pool < 6 jam**, **vol 24h ÷ mcap di luar 0,1–3x**, **🧬 kloningan** = flag. ⚙ → **Preset filter**: `elysium` (default) atau `dlmm` (angka DLMM Solana persis, ketat). |
| **📡 PING, watch, search** | Top N pool yang lolos gate + band TVL, mcap, umur, fee 1 jam, **volume 24h ≥ $10k**. Satu pool per token **dan per simbol**, kloningan dibuang. Urut `fee1hPct` (default) atau **`volMcapFit`** (DLMM). Telegram: `new` = per pool baru, **`blast`** = kartu top N tiap 30 menit. **Jalan terus di Mac walau browser ditutup.** Watchlist di Mac. Search nama / CA / pool id. |
| **Zap ladder** | Slice sama lebar di bawah harga, isi 1:2:…:n, quote-only, cap budget, warning size vs TVL. v4 = satu `modifyLiquidities`. v3 = beberapa NFT, di-batch `multicall`. |
| **Portfolio** | Posisi dibaca dari chain. **Satu baris per pembukaan**: dua posisi di pool yang sama tetap dua baris, masing-masing PnL, tombol, dan rule auto sendiri. v4 dari log Transfer + `ownerOf`. v3 dari `tokenOfOwnerByIndex` (dua NPM). Fee v3 = static-call `collect` (nggak ngirim tx). |
| **Aksi** | **Close** · **Claim** · **Close+swap** (minOut = harga pool − fee − max loss) · **Re-entry** (range yang sama, quote saja, di harga sekarang) · **Cleanup**. Semua di-`eth_call` dulu, revert = batal. |
| **⚙ Auto** | Per posisi: TP, SL, dan aksi kalau harga keluar range (atas / bawah masing-masing: diam, re-entry, atau close + swap). Jalan di proses server, bukan di tab. |
| **Akses, PIN, practice** | Halaman cuma bisa dibuka dari **Mac ini dan device Tailscale** (Wi-Fi biasa ditolak kecuali `ELYSIUM_WEB_ALLOW_LAN=true`). Tanpa `ELYSIUM_WEB_PIN` semuanya langsung bisa trading; isi PIN kalau mau device Tailscale ditanya. `ELYSIUM_PRACTICE_MODE` default **true**. Key cuma dibaca Node. |
| **Versi** | Commit yang lagi jalan tampil di kiri atas (hover: tanggal, branch). Launcher **ambil versi terbaru** (fast-forward) dan **ganti server lama** yang masih jalan. |
| **Index health** | Chip ⛓ nulis jumlah pool v4/v3, jam histori, lag block, dan error kalau ada. Baris di bawah tabel: RPC publik vs Alchemy hari ini. |
| **Data tambahan** | Umur pool, TVL + mcap dari DexScreener (chain `elysium`, udah dicek), APR dari fee 1 jam, jumlah trader 1 jam, nama hook v4 (sekali, disimpan di disk). Portfolio: nilai dalam $ dan HYPE, fee yang udah di-claim (log Collect v3) masuk PnL. |

## 🔁 Swap (kayak KyberSwap / Uniswap, slippage bisa diatur)

Semua penjualan token (close+swap, re-entry, jual sisa, Cleanup, dan tombol **🔁 Swap**) sekarang jalan kayak swap di KyberSwap atau Uniswap:

1. Minta quote ke **KyberSwap** (aggregator, tanpa API key, chain `elysium`). Dia nyari rute terbaik di semua DEX Elysium: Uniswap v4/v3, Ramses, dll.
2. Bandingin sama rute pool Uniswap terminal sendiri (bagian di bawah). Yang hasilnya lebih gede yang dipakai. Kyber cuma kepilih kalau menang lebih dari 0,25%, soalnya butuh approve sekali ke router Kyber.
3. Transaksi dikirim dengan **minimal diterima = quote − slippage**. Kalau harga gerak lebih dari itu, transaksinya revert dan nggak ada yang hilang kecuali gas.
4. Pengaman: quote yang lebih dari **15%** di bawah harga pool ditolak, buat jaga-jaga kalau rutenya rusak atau token-nya rug. Kalau ditolak, terminal coba lewat pool Uniswap.

**Tombol 🔁 Swap** ada di bar Portfolio (di HP: di atas daftar posisi). Pilih token di wallet, berapa (25 / 50 / 75 / MAX), slippage (0,5 / 1 / 3 / 5 / 10 % atau isi sendiri). Quote Kyber langsung muncul: dapet berapa, minimal diterima, berapa persen di bawah harga pool, rutenya lewat DEX apa. Hasilnya muncul di popup 📡.

⚙ → **Swap**: slippage default (1%), jual lewat `auto` / `kyber` / `pool`, batas tolak di bawah harga pool (15%), dan max loss buat jual langsung lewat pool (5%, di luar fee pool).

## Jual token abis close: rute terbaik

Close+swap, re-entry, dan "jual sisa" dulu cuma jual di pool posisi itu sendiri. Masalahnya, pas lu close, likuiditas beli yang tadinya dari ladder lu ikut ketarik, jadi pool itu sering langsung tipis. Akibatnya semua ukuran jatuh lebih dari batas max loss dan token nyangkut di wallet.

Sekarang, sebelum jual, terminal nge-quote semua pool v4 token itu yang kebaca di index (USDC, HYPE, WHYPE) pakai V4 Quoter (eth_call, gratis), terus jual di rute yang hasilnya paling gede:

- pool posisi sendiri,
- pool USDC lain buat token yang sama, atau
- pool HYPE/WHYPE, terus HYPE-nya langsung dituker ke USDC lewat pool HYPE/USDC yang tebal.

Pool posisi tetap dipakai kecuali rute lain bayar minimal 0,5% lebih banyak. Tiap hop tetap dijaga max loss vs harga pool-nya. Rute yang kepilih kelihatan di popup 📡, misalnya `rute terbaik: lewat pool HYPE (fee dinamis) → USDC ≈ 169.34 USDC vs 161.48 USDC di pool posisi`. Kalau tuker HYPE → USDC gagal, HYPE-nya tetap di wallet, nggak ada yang hilang.

## 📡 Aktivitas (pojok kanan bawah)

Semua transaksi, dari klik maupun dari auto (buka ladder, close, claim, close+swap, re-entry, flip, cleanup, jual sisa token), muncul di popup pojok kanan bawah, mirip DLMM Flip Terminal. Tiap langkah kelihatan live: simulasi, terkirim, masuk (berapa detik + fee gas HYPE) dengan link tx-nya. ✓ hijau = masuk, ✗ merah = gagal plus alasannya.

- Transaksi baru bikin popup kebuka sendiri, walaupun tadi dilipat.
- **hapus** buang yang udah selesai. ▾ / ▸ buat lipat.
- Riwayatnya disimpan di `data/activity_log.jsonl`, jadi 40 terakhir tetap ada abis server restart.

## Di iPhone (Scriptable, baca doang)

`scriptable/` isinya dua script Scriptable, **Elysium Pool** dan **Elysium Portfolio**: widget + tabel pool dan posisi, langsung dari chain, tanpa Mac dan tanpa private key. Cara pasang: [scriptable/README.md](scriptable/README.md).

## Kenapa tadi cuma 1 pool

Index swap nyimpen pool yang **gagal** di-resolve (RPC publik ke-limit, atau `eth_getLogs` Initialize kepanjangan di chain 100ms) sebagai “bukan pool USDC/HYPE”. Abis itu head-nya sudah maju, jadi jam itu nggak di-scan ulang. Hasilnya tabel nempel di 1 pool.

Sekarang lookup yang gagal **nggak** di-cache. Scan-nya per chunk, head cuma maju kalau chunk itu berhasil, jadi poll berikutnya nerusin. Cache lama yang isinya null kebanyakan dibuang pas start, terus di-backfill lagi. Hapus `elysium_terminal/data/poolkeys.json` sama `activity.json` cuma kalau lo mau paksa scan dari nol.

## RPC, biar Alchemy nggak boros

Baca selalu **RPC publik dulu**. Alchemy cuma fallback, dan cuma kalau belum kena cap harian.

```
ELYSIUM_ALCHEMY_DAILY_CAP=1500
```

Itu jumlah request Alchemy per hari UTC, default 1500. Kecapai, sisa hari itu publik aja (atau gagal kalau publik juga mati). Pemakaian tertulis di `data/rpc_budget.json` dan `data/rpc_usage.jsonl`, keliatan di `doctor` dan di baris bawah tabel.

Yang nggak di-fetch ulang: symbol/decimals token (`data/token_meta.json`), nama hook (`data/hooks.json`), pool key, NFT id, fee claimed. Tab browser yang ketutup berhenti nanya pool/portfolio. Kalau nggak ada browser ±90 detik, index swap ngendor jadi 3 menit.

DexScreener `elysium` dipakai buat TVL, mcap, icon. Holder count nggak ada sumber gratis yang murah di chain ini, jadi belum.

Chart di panel kanan digambar dari bucket 5 menit yang sudah ada di index (harga relatif + volume). Nol request RPC, nol Alchemy. Tombol ⚡ di baris pool langsung simulasi/kirim ukuran itu (satu konfirmasi). ✏️ tetap buka plan lengkap. Kolom dan filter dex tersimpan di browser itu saja (`localStorage`), jadi iPhone dan Mac boleh beda. Banner kuning = PRACTICE, merah = LIVE. Jumlah trader 1 jam ikut tersimpan di `activity.json`, nggak hilang pas restart.

Fee v3 yang sudah di-claim (event Collect) masuk PnL. Fee v4 yang sudah di-claim tidak: PositionManager di chain ini tidak emit event Collect, cuma Transfer + perubahan likuiditas, jadi fee dan pokok tidak bisa dipisah tanpa baca tiap receipt.

## Yang udah dicek on-chain (9 Nov 2026)

RPC publik `https://rpc.elysium.kinetiq.xyz` balas **chain id 99901**. Block time yang keukur ±0.10 detik.
Semua alamat di bawah `eth_getCode`-nya ada isinya. Yang ada `factory()` / `WETH9()` / `poolManager()`-nya juga dicek.

| | Alamat | Cek |
| --- | --- | --- |
| USDC | `0xb47c4c8f73f009cc0c0d3f92b388d13e293f0b65` | symbol USDC, 6 desimal |
| WHYPE | `0xbA876237B0F021A6c6D852d6c26E107997cC5E81` | symbol WHYPE, 18 desimal. `WETH9()` di router/NPM nunjuk ke sini |
| ElysiumSwap v3 factory | `0x7266c0EcfF2A687B4Ad0Ead7B24840929540b697` | 6 pool dari `PoolCreated` (semua fee 1%) |
| ElysiumSwap SwapRouter | `0x9fae201fa4c0740b1b92DebEcDDfFE74C1Ecd8b3` | `factory()` = factory ES. Selector-nya SwapRouter klasik (`exactInputSingle` ada deadline), bukan SwapRouter02 |
| ElysiumSwap NPM | `0xC6Dc519451F58dFd27bB2920EeFAe57597bd91f5` | `factory()` + `WETH9()` bener. Ada `mint` / `decreaseLiquidity` / `collect` / `burn` / `multicall` / `tokenOfOwnerByIndex` |
| ElysiumSwap QuoterV2 | `0xc256C98819BB29661Dd66e3DBCE3cA71875D8143` | `factory()` = factory ES |
| USDC/WHYPE 1% (ES) | `0xec2e846b66eee17bc856129aa9e9b1baee4d521d` | `getPool` = CREATE2 pakai init code hash dokumentasi. Harga kebaca (±75 USDC per WHYPE pas dicek) |
| Uniswap v4 PoolManager | `0xE2e105d3F7209A9DA11f83cCf3E7398a753823F1` | sama dengan [deployments Uniswap](https://developers.uniswap.org/docs/protocols/v4/deployments). Swap-nya rame (ribuan per beberapa ribu block) |
| v4 PositionManager | `0x1d1C51b9d07fD27d36412A2b66CC23D19Eb3E518` | `poolManager()` nunjuk PoolManager di atas. Ada `modifyLiquidities` + `poolKeys` |
| v4 StateView | `0x27eD73aE0652fdCf71d6793412A7525f32bE9dfE` | `poolManager()` sama |
| Universal Router 2.2.0 | `0x1B341FDD55d56F8E08409A2C25DDFad93Eb03C1a` | bytecode-nya nyebut PoolManager v4, factory v3 Uniswap resmi, WHYPE, Permit2. **Nggak** nyebut factory ElysiumSwap |
| Uniswap v3 factory (resmi) | `0x1707327f626496a7b5b3872e7e4d2879df7d7a9f` | 148 `PoolCreated`. Bukan yang di docs ElysiumSwap. NPM-nya `0xf025e0fe9e331a0ef05c2ad3c4e9c64b625cda6f` |
| Permit2, Multicall3 | `0x000000000022D473030F116dDEE9F6B43aC78BA3`, `0xcA11bde05977b3631167028862bE2a173976CA11` | ada kodenya |

Posisi NFT beneran juga kebaca: ElysiumSwap `positions(6)` = USDC/WHYPE 1% full-range, likuiditasnya sama dengan `liquidity()` pool itu. Static-call `collect` dari owner-nya balik fee (bukan 0) dan **nggak ada tx yang terkirim**.

v4 dipakai penuh (paling dekat sama RH Terminal): index, zap, portfolio, close, claim, swap lewat Universal Router.
v3 ElysiumSwap juga penuh, lewat NPM + SwapRouter mereka.
v3 Uniswap resmi: index, zap, close, claim di NPM-nya. Jual token-nya lewat Universal Router (`V3_SWAP_EXACT_IN`), karena router v3 khusus buat factory itu nggak ada di halaman deployments Uniswap.

**Belum.** v2 (factory-nya ada, nggak dipakai buat buka posisi). API 0x. Fee yang udah ke-claim nggak masuk PnL. TVL diambil dari DexScreener (`elysium`); kalau belum ke-index, TVL kosong dan gate-nya WAIT.

## Buka di Mac

Panduan Mac mini + iPhone + MacBook: **[PANDUAN_MAC_HP.md](PANDUAN_MAC_HP.md)**. RH Terminal boleh tetap nyala di port **8892**. Ini di **8893**.

1. `brew install node` sekali (tanpa Node tabel tetap jalan, tombol transaksi mati).
2. Double-click **`elysium_terminal/Buka Elysium Terminal.command`** (pertama kali: klik kanan → Open).
3. Dia bikin `elysium_terminal/.env`. Isi `ELYSIUM_PRIVATE_KEY` (wallet LP **Elysium**, jangan tempel key Robinhood) dan kalau ada `ALCHEMY_API_KEY`. Biarin `ELYSIUM_PRACTICE_MODE=true`.
4. `python3 -m elysium_terminal doctor` nggak pernah nampilin key.

Dari HP lewat Tailscale: `http://<nama-mac>:8893`. Server sekarang dengerin device Tailscale secara default (`--host 127.0.0.1` = cuma Mac ini). Device Tailscale bisa langsung trading; isi `ELYSIUM_WEB_PIN` kalau mau dikunci PIN.

**Berubah dari versi sebelumnya:** dulu tanpa PIN cuma Mac ini yang boleh trading. Sekarang sama dengan RH Terminal: Mac ini + Tailscale boleh, Wi-Fi rumah tanpa Tailscale ditolak sama sekali.

## Terminal

```bash
python3 -m elysium_terminal web                    # Mac ini + device Tailscale
python3 -m elysium_terminal web --host 127.0.0.1   # cuma Mac ini
python3 -m elysium_terminal screen
python3 -m elysium_terminal screen --all --top 50
python3 -m elysium_terminal portfolio --wallet 0x…
python3 -m elysium_terminal open <POOL> --usd 400 [--slices 5 --bottom 60] [--dry-run]
python3 -m elysium_terminal doctor
```

`POOL` = pool id v4 (32 byte) atau alamat pool v3 (20 byte).

## Gimana transaksinya jalan

Key cuma dibaca proses Node (`executor/`). Python bahkan ngebuang `RH_PRIVATE_KEY` dari env sebelum manggil Node, biar key Robinhood nggak kepake. Browser cuma lihat address.

Setiap aksi di-`eth_call` dulu. Revert = nggak dikirim, nggak makan gas.

| Aksi | v4 | v3 |
| --- | --- | --- |
| Zap | `modifyLiquidities`: MINT × slice + SETTLE_PAIR (+ SWEEP kalau HYPE native) | `multicall` mint × slice. Quote WHYPE boleh dibayar HYPE native (NPM yang wrap), sisa di-`refundETH` |
| Close | BURN × slice + TAKE_PAIR | `decreaseLiquidity` + `collect` + `burn`, satu multicall |
| Claim | DECREASE 0 + TAKE_PAIR | `collect` aja |
| Close+swap / Re-entry | jual lewat Universal Router, pool key itu sendiri, minOut dijaga | ElysiumSwap: `exactInputSingle` di SwapRouter. Uniswap resmi: Universal Router. minOut sama |
| Cleanup | jual sisa token (≥ $1) lewat pool USDC/HYPE-nya. USDC, HYPE, WHYPE nggak dijual | sama |

Approve: v4 dan swap Uniswap resmi lewat Permit2. v3 ElysiumSwap (mint + SwapRouter) approve ERC-20 biasa ke NPM / router.

**Tes** (offline nggak nyentuh jaringan; live sim cuma `eth_call`):

```bash
python3 -m unittest elysium_terminal.tests.test_elysium_terminal elysium_terminal.tests.test_auto elysium_terminal.tests.test_upgrades
cd elysium_terminal/executor && node tests/test_offline.mjs
cd elysium_terminal/executor && node tests/test_live_sim.mjs
```

`test_live_sim.mjs` nolak `eth_sendRawTransaction`. **Belum pernah ada transaksi dari terminal ini yang dikirim ke mainnet.** Practice mode nyala dulu. Ukurannya kecil kalau nanti dimatiin.

## Yang perlu lu tahu

- Gate & flag ini nilai awal, bukan hasil backtest. Atur di ⚙.
- Harga HYPE diambil dari pool USDC/HYPE atau USDC/WHYPE yang paling rame di index. Kalau index masih kosong, fallback-nya pool ElysiumSwap USDC/WHYPE 1% di atas.
- Pool v4 yang fee LP-nya 0% (hook yang nentuin harga) kena SKIP. Pool ber-hook yang fee-nya normal kena flag, bukan skip. Mint ke hook bisa aja revert: simulasi yang nolak.
- Deposit di Portfolio: yang dicatat terminal saat buka. Posisi dari luar terminal dihitung dari likuiditas (anggap single-sided quote), ditandai `≈`. Fee v3 yang sudah di-claim (event Collect) masuk PnL. Fee v4 yang sudah di-claim tidak: PositionManager tidak emit Collect, cuma perubahan likuiditas dan transfer token, jadi fee dan pokok tidak bisa dipisah tanpa baca tiap receipt.
- Rule ⚙ Auto cuma jalan selama proses web-nya nyala.
- RPC publik rate-limited. `ALCHEMY_API_KEY` disaranin buat kirim tx. Baca tetap coba RPC publik dulu.
- Umur pool v4 yang cuma ketemu lewat `poolKeys` (belum lewat event Initialize) bisa kosong. DexScreener ngisi kalau dia udah index. PING nggak masukin pool yang umurnya nggak ketahuan.

## Data

`elysium_terminal/data/` (gitignore): `activity.json`, `poolkeys.json`, `ids_<wallet>.json`, `settings.json`, `watchlist.json`, `ui_prefs.json`, `decisions.jsonl`, `closes.jsonl`, `rpc_usage.jsonl`, `groups.json` (NFT mana yang satu posisi), `auto.json` (rule + batas auto), `auto_log.jsonl`, `leftovers.json` (token yang belum kejual setelah close), `journal.jsonl` (posisi yang ditutup, buat 📊 Review), `flips.jsonl`, `narratives.jsonl` + `narrative/` (cache riset), `txfrom.json` (wallet per transaksi buat LP tape).

## Pool USDC, dibuka pakai USDC (default)

Tabel pool, PING, dan search sekarang **cuma nampilin pool yang quote-nya USDC**, jadi ladder selalu dibuka pakai USDC (sama kayak RH Terminal yang USDG-only). Pool USDC/WHYPE juga masuk, karena quote-nya USDC. Pool HYPE / WHYPE mau muncul lagi: ⚙ Settings → Gate → **Quote pool = `USDC+HYPE`**. Posisi lu yang udah ada di pool HYPE tetap kelihatan di Portfolio dan semua tombolnya tetap jalan.

Modal zap sekarang nunjukin **saldo quote wallet** (USDC, atau HYPE/WHYPE di pool HYPE) dan berapa yang dibutuhin ladder itu. Kalau kurang, tombol **Buka ladder** dikunci dan zap cepat ⚡ nolak sebelum ngirim apa pun, jadi nggak ada lagi error "wallet holds … ladder needs …" sesudah klik.

## Dari DLMM Flip Terminal dan LP Web (Des 2026)

### 🔁 Flip bid-ask (per posisi, dropdown flip atau tombol)

- **bid → ask**: posisi quote-only lu (ladder / range) yang harganya udah turun **nembus semuanya** (100% token). Flip = close, token-nya **nggak dijual**, dibuka lagi sebagai range **bentuk sama** (jumlah range, lebar tick, pembagian isi) tepat **di atas harga**. Token-nya kejual jadi quote sendiri kalau harga balik naik.
- **ask → bid**: posisi ask yang harganya naik nembus semuanya (100% quote lagi). Flip = close, buka lagi quote-only bentuk sama tepat di bawah harga.
- Ladder satu baris = satu grup, jadi flip selalu nunggu **seluruh ladder** ketembus (sama dengan aturan Flip Terminal 23 Nov).
- Dropdown **flip: off / alert / auto** di baris posisi. Kalau nyala, dia menggantikan aksi "harga turun" buat bid. `alert` = kabarin sekali (Telegram + 📡) dan tombol **🔁 Flip → ask** jadi hijau. `auto` = langsung kirim. Nunggu harga di luar selama "tahan di luar range", plus jeda dan batas per hari yang sama dengan aksi range.
- Sebelum kirim, executor baca posisinya **on-chain** lagi. Belum ketembus semua = nggak dikirim, dicoba di cek berikutnya (nggak dihitung gagal).
- Baris hasil flip ditandai `ask`. Ask yang nunggu di atas harga itu normal: aksi "turun" nggak jalan di situ. Kalau ask nunggu lebih dari **12 jam** (`staleAskHours`) lu dikabarin sekali: di bawah sana nggak ada fee, pertimbangkan Close+swap.
- PnL nyambung: deposit awal dibawa ke posisi baru (sama kayak re-entry), jadi TP/SL tetap ngukur dari modal awal.
- Risiko sama dengan bot flip: token yang terus turun bikin lu pegang token di ask yang nggak pernah kejual. Flip nggak pernah jual rugi; buat keluar pakai Close+swap.

### 📡 Aktivitas live

Panel di kanan bawah (HP: di atas bar bawah). Tiap buka, close, close+swap, re-entry, flip, jual ulang token sisa, cleanup, dan riset narasi muncul di situ **langkah demi langkah** pas jalan (simulasi, terkirim, masuk + berapa detik + link tx), termasuk yang dijalanin auto (ditandai `auto`). Disimpan 40 terakhir sampai server restart.

### 📊 Review + jurnal

- Tiap posisi yang **beneran** ditutup (Close, Close+swap, Re-entry, Flip, auto) dicatat di `data/journal.jsonl`: deposit, nilai, fee, PnL, umur, dan **entry check pas posisi dibuka** dari terminal ini (level, gate, flag, angka-angkanya). Practice nggak dicatat.
- Re-entry dan flip satu rangkaian sama posisi awalnya: tiap baris cuma nyimpen PnL tambahan sejak baris sebelumnya, jadi totalnya nggak kehitung dua kali.
- Tombol **📊 Review** di Portfolio: PnL per koin (dan berapa yang dari fee vs dari harga), plus tiap aturan filter: rata-rata PnL posisi yang kena aturan itu vs sisanya, dan masih sama atau kebalik kalau koin terbaik dikeluarin. **⬇ Jurnal CSV** buat dibuka di spreadsheet.
- Jurnal mulai dari versi ini. Posisi yang dibuka sebelum ini kecatat juga waktu ditutup, tapi tanpa entry check.

### 🔎 Riset narasi (Claude Code)

Di detail pool: **🔎 Riset narasi** → narasi token, momentum, siapa yang ngomongin di X, red flag, dan kesimpulan **KUAT / SEDANG / LEMAH / BAHAYA** dengan link sumber. Jalannya pakai **Claude Code** di Mac mini (`claude -p`, cuma web search + web fetch), pakai **langganan Claude lu**, bukan API key (`ANTHROPIC_API_KEY` sengaja dibuang dari environment-nya). Setup sekali: `curl -fsSL https://claude.ai/install.sh | bash`, lalu `claude` sekali buat login. Satu riset ±1–3 menit, cache 6 jam per token (↻ = riset ulang), log di `data/narratives.jsonl`. Konteks, bukan sinyal: AI bisa salah, jawaban tanpa sumber ditandai ⚠.

### LP tape (dari LP Web)

Di detail pool: **▸ tampilkan** di bagian LP tape → siapa yang **nambah / narik likuiditas** di pool itu 6 jam terakhir: wallet (link explorer, punya lu ditandai "lu"), ukuran $, range-nya relatif ke harga sekarang, umur, tx. Atasnya total masuk vs keluar dan jumlah wallet. Dibaca dari chain pas diminta aja (satu `getLogs` per pool + satu lookup wallet per transaksi baru, wallet di-cache di `data/txfrom.json`), di-cache 60 detik. Ukuran pool v4 = likuiditas itu dihitung di harga sekarang (≈); v3 = jumlah token pas transaksi. Fee collect (likuiditas 0) nggak dihitung.

## Upgrade dari RH Terminal / DLMM Terminal (Nov 2026)

Yang dibawa ke sini dari dua terminal itu:

- **Filter entry** dari review wallet DLMM Nov 2026: WAIT kalau harga sudah naik > +5% sejam (tunggu dip), gate fee pakai fee 24 jam ÷ TVL, flag pool < 6 jam dan vol 24h ÷ mcap di luar band, flag 🧬 kloningan (simbol sama, kontrak beda: yang paling tua dianggap asli).
- **Band vol/mcap di-set dari data Elysium**, bukan disalin dari RH: sampel pool Elysium (TVL ≥ $2k) punya median vol 24h ÷ mcap ±0,7x, 10% di bawah 0,01x, 10% di atas 3,6x. Default `elysium` = 0,1–3x. Preset `dlmm` = 0,3–3x plus band PING DLMM (mcap $400k–$10M, umur ≤ 250 jam, vol ≥ $50k): pas dicek, PING dengan preset ini **kosong** di Elysium.
- **PING**: volume 24h minimum, satu pool per simbol, kloningan dibuang, sort `volMcapFit`, Telegram `blast`, dan refresh di background tiap `web.refreshMin` menit walau nggak ada browser.
- **Jual token setelah close yang tahan banting** (masalah yang pernah bikin token nyangkut di RH): jumlah yang keluar dari close / swap dibaca dari **receipt** (log Transfer, saldo HYPE di block itu), bukan dari saldo node yang bisa ketinggalan satu block. Nonce dicatat per run, jadi dua tx berurutan nggak tabrakan. Simulasi jual dicoba ulang 3x (token baru masuk sedetik lalu). Kalau seluruh jumlah bakal jatuh > max loss di bawah harga pool, **dijual sebagian** (porsi terbesar yang masih di dalam batas).
- **Token yang belum kejual** setelah close (Close+swap, Re-entry, auto): dicatat di `leftovers.json` dan **dicoba jual lagi tiap cek auto, maksimal 6x**, lalu diserahkan ke Cleanup. Kelihatan di Portfolio (💩) dan Telegram. Re-entry tetap buka posisi baru walau jualnya gagal. Rule auto yang posisinya udah ketutup dianggap selesai, nggak nyangkut di ⚠.
- **Server**: gzip (`/api/pools` ±370 KB jadi ±64 KB, kerasa di HP lewat Tailscale), browser yang nutup koneksi nggak bikin traceback, sertifikat RPC yang salah (halaman blokir ISP) bikin RPC itu diistirahatin 5 menit.

## Satu baris per posisi

Dulu Portfolio menggabung semua NFT di satu pool jadi satu baris ("2 slice"), walaupun itu dua posisi yang lo buka terpisah. Sekarang satu baris = satu pembukaan:

- Yang dibuka dari terminal ini dicatat di `data/groups.json` (NFT mana saja, kapan, berapa quote yang masuk). Itu juga yang dipakai buat umur dan deposit.
- Yang dibuka dari tempat lain dikelompokkan dari fakta chain: NFT v4 yang di-mint di block yang sama = satu ladder. NFT v3 dengan id berurutan dan range yang nyambung = satu ladder. Sisanya berdiri sendiri.
- Posisi kedua di pool yang sama dapat label `#2`. Close, Claim, Close+swap, Re-entry, dan ⚙ Auto cuma kena ke baris itu.
- Deposit posisi dari luar terminal dihitung dari likuiditas seolah satu sisi, ditandai `≈`. Buat range yang di-mint dua sisi angka itu bisa kegedean, jadi PnL-nya kekecilan.

## Liquidity depth per posisi

Tombol 📊 Depth di baris posisi membuka grafik likuiditas pool di sekitar posisi itu: batang abu = likuiditas pool per rentang harga, batang hijau = rentang yang kena range lu, garis putus-putus = harga pool sekarang. Di bawahnya ada porsi likuiditas lu dari yang aktif di harga sekarang (itu kira-kira bagian fee swap yang jatuh ke lu selama harga di situ).

Datanya dibaca langsung dari pool (tick bitmap + `liquidityNet` tiap tick, jalan keluar dari tick sekarang), dua multicall, di-cache 20 detik, dan cuma dibaca selama grafiknya dibuka. Pool dengan tick yang sangat rapat dipotong di sekitar harga, dan grafiknya bilang begitu.

## Re-entry

Tombol **Re-entry** ada di tiap baris Portfolio, ladder maupun satu range:

1. close posisi itu (fee ikut),
2. jual token yang keluar ke quote (batal kalau lebih jelek dari max loss di bawah harga pool),
3. buka lagi **bentuk yang sama**: jumlah range sama, lebar tiap range (dalam tick) sama, pembagian isi antar range sama, ditaruh tepat di bawah harga sekarang.

Kalau range-nya sudah tepat di samping harga dengan bentuk yang sama, re-entry tidak melakukan apa-apa (tidak ada transaksi), baik dari tombol maupun dari auto.

Posisi barunya quote saja (USDC / HYPE). Tidak ada token yang dibeli saat masuk: token baru kepegang kalau harga turun masuk ke range, sama seperti zap ladder. Deposit awal dibawa ke posisi baru, jadi PnL-nya menghitung seluruh rangkaian re-entry.

Rebalance dua sisi (tutup, tukar separuh ke token, buka range di tengah harga) sudah dibuang: tiap kali jalan, posisi barunya langsung megang token.

Close, jual, dan buka itu transaksi terpisah. Tiap-tiap disimulasikan dulu. Kalau satu gagal, yang sebelumnya tidak dibatalkan, dan token yang sudah keluar ada di wallet (Cleanup bisa jual balik).

## Auto per posisi (mirip DLMM Flip Terminal)

Tab 🎯 Tight sudah dibuang. Semua auto sekarang ada di **baris posisi di Portfolio**, tiga dropdown, masing-masing bisa nyala sendiri-sendiri:

| Dropdown | Pilihan | Yang terjadi |
| --- | --- | --- |
| **auto TP** | off / TP +3% / +5% / +10% / +20% | PnL posisi itu ≥ target → close semua NFT-nya + jual token ke quote. Langsung, tanpa nunggu. |
| **re-entry** | off / re-entry ≥ +5% di atas range | Harga naik keluar range (posisi jadi 100% quote, fee berhenti) dan sudah ≥ +5% di atas batas atas → close + buka bentuk yang sama lagi di bawah harga sekarang (quote saja). Nunggu entry check pool lolos dulu (harga 1 jam ≤ +5%), biar nggak masuk pas lagi pump. Tetap nyala sesudahnya. |
| **flip** | off / alert (tanya dulu) / auto | Lihat 🔁 Flip bid-ask di atas. |

Posisi `ask` nggak punya re-entry (flip yang balikin dia jadi bid). Tiap dropdown cuma ngubah bagiannya sendiri, jadi pasang TP nggak mematikan flip. Semua off = rule dihapus.

**⋯ lainnya** di baris yang sama buka form lengkap: stop loss dan aksi kalau harga **turun** lewat range (diam / re-entry / close + swap) buat posisi yang nggak pakai flip.

**⚙ Auto** di bar Portfolio: batas yang dipakai semua posisi (`data/auto.json`), rule yang lagi nyala, dan log keputusan terakhir.

- **re-entry kalau harga di atas range ≥** (default 5%) dan **re-entry nunggu entry check lolos** (default nyala).
- **tahan di luar range** (default 120 detik): harga yang cuma nyentuh tepi lalu balik tidak memicu apa-apa.
- **jeda antar aksi** (600 detik) dan **maks re-entry / flip per posisi per hari** (6).
- **maks nilai posisi** ($2000): di atas itu auto tidak nyentuh.
- **kabarin ask yang nunggu lebih dari** (12 jam).
- **⏸ Jeda semua auto**: satu tombol, juga ada di bar Portfolio.
- Jual token saat re-entry / close + swap pakai max loss dari ⚙ Settings.

Yang perlu lo tahu:

- Loop-nya hidup di proses `python3 -m elysium_terminal web`, dicek tiap menit (⚙ Settings → Web). Tab boleh ditutup, prosesnya harus jalan.
- Practice mode: auto cuma mensimulasikan close, mencatatnya, dan tidak mengirim apa-apa.
- Live (`ELYSIUM_PRACTICE_MODE=false`): begitu syarat kena, server mengirim transaksi pakai key di `.env` tanpa nanya lagi. Itu yang lo setujui waktu menyimpan rule.
- Gagal sebelum ada yang terkirim (RPC, simulasi revert): dicoba lagi setelah jeda, maksimal 3 kali, lalu rule berhenti.
- Berhenti di tengah (close masuk, swap atau mint tidak): **tidak** diulang otomatis. Rule jadi ⚠ dan nunggu lo klik "sudah dicek, lanjutkan".
- Portfolio yang kebaca sebagian (RPC gagal di tengah) tidak dianggap "posisi sudah hilang". Auto nunggu baca berikutnya.
- Rule lama yang isinya "rebalance" sekarang dibaca sebagai re-entry.
- Satu wallet, satu antrean: klik manual dan auto tidak pernah menandatangani bersamaan.
- Take profit lama yang dipasang per pool (`data/auto_exit.json`) dipindah sekali jadi rule per posisi di pool itu.
- Re-entry bolak-balik di pasar yang gergaji bisa makan fee swap dan IL lebih besar dari fee yang masuk. Batas di atas membatasi seberapa sering, bukan menjamin untung.
