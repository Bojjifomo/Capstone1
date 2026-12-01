# Review wallet 0xb1e4…8947: keaktifan pool vs hasil (Des 2026)

Data: semua posisi Uniswap V4 wallet ini 40 hari terakhir dibaca dari chain (847 slice dibuka, 872 ditutup,
268 transaksi). Satu **episode** = dari posisi pertama di sebuah pool sampai wallet nggak pegang apa-apa di pool
itu lagi, termasuk re-entry di tengahnya (banyak yang burn + mint dalam satu transaksi). Uang = yang beneran
keluar-masuk wallet; token yang balik dinilai pakai harga pool di block itu. Fee masuk hitungan, gas nggak.
Keaktifan = swap pool itu (event Swap di PoolManager) di sekitar waktu dipegang.

89 episode di 35 pool (5 dilewati: dibuka sebelum jendela 40 hari). Uang yang diputar ±$112k, rata-rata dipegang 30 jam.

| | n | median | menang | total |
|---|---|---|---|---|
| Semua | 89 | +0,43% | 74% | +$166 (tanpa 1 episode terburuk: +$965) |

**Keaktifan pas masuk nggak nentuin hasil.** Jeda terlama tanpa swap 6 jam sebelum masuk:

| jeda | n | median | menang | total |
|---|---|---|---|---|
| 0–10 menit | 8 | +0,33% | 62% | −$44 |
| 10–20 | 12 | +1,24% | 92% | +$49 |
| 20–45 | 33 | +0,26% | 70% | +$581 |
| 45–90 | 25 | +0,30% | 72% | −$569 (1 episode −$798) |
| > 90 | 11 | +0,87% | 82% | +$151 |

**Pool memang melambat setelah lu masuk.** Separuh episode (45/89) pool-nya sempet diem 60 menit selama dipegang,
median 3,5 jam setelah masuk (p25 2 jam, p75 8,3 jam). Swap per jam setelah 2 jam pertama: median 0,77x dari 2 jam
pertama.

**Tapi sepi ≠ rugi.** Yang sempet diem justru menang lebih sering, karena itu yang dipegang lama dan fee-nya ngumpul:

| selama dipegang | n | median | menang | total | rata-rata pegang |
|---|---|---|---|---|---|
| pernah diem ≥ 60 menit | 45 | +0,89% | 82% | +$567 | 43 jam |
| pernah diem ≥ 120 menit | 25 | +1,48% | 84% | +$179 | 59 jam |
| nggak pernah diem ≥ 120 menit | 64 | +0,35% | 70% | −$12 | 19 jam |

Per hari hasilnya mirip (±0,6% vs ±0,45%). Yang beneran bikin rugi: harga jatuh cepat (FOBO −$798 dalam 36 menit,
SEASON −$147, BOOMER −$241 yang 64% jamnya mati selama 115 jam).

**Lama pegang:** < 2 jam: median 0,00%, menang 33%, −$798 · 2–6 jam +0,07% · 6–12 jam +0,31% · 12–24 jam +0,71% ·
> 24 jam **+1,99%**, menang 81%, +$620. Re-entry ≥ 3x dalam satu episode: median +1,71%, menang 78%.

## Yang dipakai di RH Terminal

- ENTRY CHECK: WAIT kalau jeda tanpa swap dalam 6 jam > **60 menit** (batas lu sendiri; datanya netral soal PnL,
  ini buat efisiensi uang, bukan buat ngehindarin rugi). Flag: fee 1 jam < 0,33x rata-rata 6 jam, aktif < 60% jam.
- Ladder kebuka: alert **pool sepi** kalau 120 menit nggak ada swap (Telegram sekali per kejadian), alert
  **melambat** kalau fee jam ini < 0,25x rata-rata 6 jam (cuma di layar). **Nggak pernah nutup otomatis**: data
  di atas bilang pool sepi masih untung, cuma lebih lambat.
