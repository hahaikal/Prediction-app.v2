# ⚽ Eksperimen Prediksi Sepakbola Berbasis Pergerakan & Perbandingan Odds Asian Handicap

> **Status Proyek:** **Dihentikan / Riset Selesai (November – Desember 2026)**
>
> **Kesimpulan Utama:** **Hipotesis DITOLAK.** Dalam jangka panjang, baik analisis pergerakan *odds* tunggal (1xBet) maupun perbandingan lintas bandar (Zeus vs 1xBet) tidak mampu mengalahkan bandar. Seluruh strategi yang sempat terlihat unggul di *backtest* (`70%–83%` Win Rate) turun kembali mendekati **~50-50** pada data baru dan menghasilkan **ROI negatif** sebesar potongan komisi (*margin/vig*) bandar.

Repositori ini mendokumentasikan sistem pengumpul data *real-time* (Python + Supabase + Telegram) sekaligus studi kasus empiris tentang mengapa menebak pemenang dari pola naik-turun *odds* hampir selalu berakhir sebagai ilusi statistik.

---

## 1. Premis Awal

Pasar Asian Handicap (*voor*) adalah pasar taruhan 2 arah di mana bandar menyesuaikan garis *voor* dan angka *odds* hingga mendekati kick-off serta sepanjang pertandingan berjalan.

Premis awal proyek ini bertumpu pada dua asumsi populer:
1. **Jejak "uang pintar" di satu bandar:** Jika *odds* suatu tim turun signifikan atau garis *voor* bergeser dalam jendela waktu tertentu (sebelum pertandingan maupun sesudah gol terjadi saat *live*), pergerakan itu dianggap mencerminkan arah tim yang lebih berpeluang menang.
2. **Perbandingan kecepatan antarbandar (*Lead-Lag*):** Jika bandar yang sangat reaktif (**Zeus**) mengubah harga lebih cepat dibanding bandar yang tampak lebih lambat merespons (**1xBet**), selisih waktu atau selisih *odds* di antaranya diharapkan bisa dimanfaatkan sebagai sinyal untuk memasang taruhan di 1xBet.

---

## 2. Hipotesis yang Diuji

Selama proyek berjalan, seluruh alur pengumpulan data dan pengujian dibagi menjadi tiga hipotesis utama:

1. **Hipotesis 1 — Pola Pergerakan Pre-Match (1xBet):**
   Melacak pergerakan *odds* pada 3 titik waktu sebelum kick-off (`5 jam -> 1 jam -> 10 menit` sebelum pertandingan dimulai) untuk mencari kombinasi pergerakan dengan *Effective Win Rate* (`EffWR`) tinggi (`> 65%–75%`).
2. **Hipotesis 2 — Reaksi Pasar Live / In-Play (1xBet):**
   Melacak *odds* tepat setelah momen krusial (*kick-off* menit ke-1, menit ke-20, *Half-Time -> menit ke-50*, serta langsung setelah gol `GOAL_1_INSTANT` dan `GOAL_2_PLUS_10`). Pengujian juga memisahkan dua rezim *voor* — sisi yang memberi *voor* atau menerima *voor* kecil (`<= +0.50`) vs sisi yang diberi *voor* besar (`>= +0.75`) — serta menguji apakah lebih menguntungkan mengambil *voor* sebelum atau sesudah garis bergeser.
3. **Hipotesis 3 — Perbandingan Lintas Bandar (Zeus vs 1xBet):**
   Menyinkronkan pertandingan identik secara otomatis antara Zeus dan 1xBet untuk menguji dua hal: (a) apakah Zeus bergerak lebih cepat/volatil lalu diikuti oleh 1xBet, dan (b) apakah selisih *odds*/garis *voor* Zeus bisa dijadikan sinyal tunggal atau filter konfirmasi (*Double Support*) untuk memasang di 1xBet.

---

## 3. Skala Data & Pengujian

Sistem dijalankan secara *daemon* otomatis untuk merekam *snapshot* harga seimbang (*balanced lines*), menyelesaikannya secara otomatis dengan skor resmi 90 menit (*full-time*) dari banyak sumber independen, dan mencatat hasil sinyal Telegram ke database tanpa *lookahead bias*:

- **Dataset Bersih Pre-Match 1xBet (`v5`):** `2.838` pertandingan selesai.
- **Dataset Bersih Live 1xBet (`v5`):** `2.593` pertandingan selesai.
- **Uji Sinyal Baru (*Out-of-Sample* & Sinyal Telegram Nyata):**
  - `99` sinyal gabungan Pre-Match pada data baru (*Pure New OOS*).
  - `194` evaluasi sinyal Live nyata di database (`189` keputusan non-*push*).
- **Dataset Sinkron Lintas Bandar (Zeus vs 1xBet):** `137–141` pertandingan identik (`278` pasangan *checkpoint* Pre-Match & `492–515` pasangan *checkpoint* Live).

---

## 4. Hasil Akhir Pengujian

### A. Ilusi Sampel Kecil pada Data Tunggal 1xBet

Saat aturan disaring pada dataset awal yang ukurannya kecil (`n = 32–48` pertandingan), beberapa aturan tampak sangat menjanjikan dengan *EffWR* `70%–83%`. Namun begitu diuji pada pertandingan baru (*Out-of-Sample*) dan melalui sinyal Telegram nyata, hasilnya langsung runtuh kembali ke kisaran **50-50**:

| Strategi / Portofolio | Fase | Backtest Awal (`n` \| EffWR \| ROI) | Data Baru *OOS* (`n` \| EffWR \| ROI) | Sinyal Live DB (`n` \| EffWR \| ROI) |
| :--- | :--- | :---: | :---: | :---: |
| **`SNIPER_TB02_TB01`** | Pre-Match | `32` \| `82.81%` \| `+44.44%` | `20` \| **`37.50%`** \| **`-21.69%`** | `19` \| **`34.21%`** \| **`-26.41%`** |
| **`V3_OVR_E5`** | Pre-Match | `48` \| `70.83%` \| `+21.17%` | `35` \| **`44.29%`** \| — | `35` \| **`48.57%`** \| **`-12.35%`** |
| **`LIVE_S06`** *(Opsi D)* | Live | `37` \| `78.38%` \| `+47.35%` | `37` \| **`47.30%`** \| **`-6.18%`** | `28` \| **`48.21%`** \| **`-2.26%`** |
| **`PORTFOLIO_PREMATCH_OOS`** | Pre-Match | — | `99` \| **`48.48%`** \| **`-12.31%`** | — |
| **`PORTFOLIO_LIVE_DB`** | Live | — | `98` \| `53.06%` \| `+1.93%` | `189` \| **`51.32%`** \| **`-3.46%`** |

Hal yang sama terlihat pada strategi dengan **sampel besar** (`n = 274` hingga `973` pertandingan):
- Di Pre-Match (`n = 274–550`), seluruh aturan sampel besar berkumpul di **`43.62% – 52.47% EffWR`** (`ROI -4.74%` s/d `+0.94%`).
- Di Live (`n = 186–973`), strategi sampel besar juga mengerucut di **`48.86% – 52.57% EffWR`**.

**Artinya sederhana:** Sama seperti melempar koin — pada `30` lemparan pertama Anda bisa saja kebetulan melihat sisi gambar muncul `75%` kali. Tetapi semakin banyak lemparan dilakukan (menuju ratusan pertandingan), persentasenya selalu kembali mendekati `50%` (*Regression to the Mean*). Angka `75%–85%` di awal ternyata hanyalah ilusi *overfitting* pada sampel kecil.

Selain itu, uji perpindahan garis *voor* (`865` pasangan Pre-Match) juga membuktikan bahwa mengejar garis *voor* yang sudah bergeser (misal dari `-0.75` pindah ke `-1.00`) justru **menurunkan EffWR sebesar `-6.91pp` dan menurunkan ROI (`-1.01pp`)**, bukan menyelamatkan sinyal.

---

### B. Mengapa Perbandingan Zeus vs 1xBet Juga Tidak Cukup untuk Menang

Dari pengamatan sinkronisasi Zeus vs 1xBet (`278` pasangan Pre-Match dan `492` pasangan Live), asumsi bahwa Zeus lebih cepat bergerak memang **terbukti secara statistik** (rasio volatilitas Zeus mencapai `2.007x` di jendela `1H -> 30M` dan korelasi *lead-lag* positif di `PRE_1H->30M` maupun `LIVE_M1->M10`).

Namun demikian, hipotesis **"memakai sinyal Zeus untuk memasang di 1xBet"** tetap gagal mengalahkan bandar karena **tiga fakta struktural**:

1. **Komisi (*Margin / Vig*) 1xBet Jauh Lebih Mahal:**
   - Pre-Match: rata-rata margin Zeus hanya **`3.85%`**, sedangkan **1xBet `8.10%`** (`82.1%` *odds* Home dan `90.6%` *odds* Away di Pre-Match bernilai lebih tinggi di Zeus dibanding 1xBet).
   - Live: rata-rata margin Zeus **`3.99%`**, sedangkan **1xBet `5.37%`**.
   - Walaupun 1xBet kadang terlambat merespons pergerakan, harga 1xBet sejak awal sudah lebih pelit karena potongan marginnya lebih besar. Keuntungan kecil dari keterlambatan 1xBet habis terpotong oleh *vig*.

2. **Zeus Lebih Sering Panik (*Overreact*), Bukan Lebih Akurat:**
   - Uji akurasi probabilitas (*Brier Score*) menunjukkan **1xBet justru sedikit lebih akurat daripada Zeus** secara keseluruhan (`0.24792` vs `0.24850` di Pre-Match; `0.24989` vs `0.25026` di Live), dan saat garis *voor* Pre-Match keduanya berbeda, 1xBet jauh lebih tajam (`0.23576` vs `0.24203`).
   - Saat *odds* Zeus bergerak tajam (`>= 1.5%`), **`30.8%` gerakan Pre-Match (`4/13`) dan hingga `40.0%` gerakan Live (`4/10` pada `M10->M20->M50`) justru memantul balik** karena salah gerak — sekitar 2x lebih sering daripada 1xBet. Artinya, ketika Zeus meloncat duluan dan 1xBet diam, sering kali Zeus-lah yang sedang *overreact*, bukan 1xBet yang ketinggalan informasi.

3. **Keunggulan Teknologi & Proteksi Bandar pada Mode Live:**
   - Celah harga *live* yang benar-benar terlambat biasanya hanya bertahan beberapa detik. Sementara itu, bandar memakai *data feed* langsung dari stadion serta menerapkan **jeda konfirmasi taruhan (*live bet delay*) `4–8 detik`** dan penguncian pasar otomatis (*suspended*), sehingga peluang yang menguntungkan pemain akan otomatis ditolak atau dikunci sebelum taruhan masuk.

---

## 5. Kesimpulan Akhir

1. **Odds bukanlah alat peramal kemenangan.** *Odds* dan garis *voor* Asian Handicap adalah mekanisme penyeimbang risiko agar peluang kedua sisi taruhan selalu kembali ke **50-50**.
2. **Win Rate tinggi dari penyaringan pola odds adalah ilusi sampel kecil.** Semakin banyak aturan filter ditumpuk untuk mengejar Win Rate `>70%`, semakin kecil jumlah sampelnya, dan semakin cepat performanya jatuh kembali ke `~50%` saat diuji pada pertandingan baru.
3. **Dalam permainan 50-50 yang dipotong komisi (`4%–8%`), hasil jangka panjang selalu negatif.** Ini terbukti langsung pada catatan nyata proyek: **`51.32% EffWR` (`ROI -3.46%`)** di sinyal Live dan **`48.48% EffWR` (`ROI -12.31%`)** di sinyal Pre-Match baru.
4. **Menghentikan proyek adalah keputusan yang rasional.** Teknologi *pricing*, akses informasi lapangan, dan struktur margin bandar jauh lebih unggul dibanding upaya menebak pemenang dari histori atau selisih pergerakan *odds*.

---

## 6. Struktur Repositori (Arsip Studi Kasus)

Repositori ini dibiarkan terbuka sebagai arsip teknis dan pembelajaran tentang efisiensi pasar taruhan serta bahaya *small-sample overfitting*:

```text
├── src/
│   ├── analysis/        # Mesin analisis backtest & pembuktian statistik
│   ├── db/              # Skema & repositori Supabase (matches, odds, goal events, rule evaluations)
│   ├── notifications/   # Format & pengirim alert Telegram
│   ├── rules/           # Definisi aturan eksperimental Pre-Match, Live, & Zeus Support
│   ├── scraper/         # Klien HTTP/Playwright untuk 1xBet & GraphQL persisted query untuk Zeus
│   └── workers/         # Daemon scanner, pelacak checkpoint, & penyelesai skor FT 90 menit
├── pipeline_state/      # Log riset berurutan (analisis variabel, model matematika, & audit QA)
├── scripts/             # Utilitas proxy/watchdog lokal
├── tests/               # Unit & integration test suite offline (133 tests)
└── .env.example         # Contoh konfigurasi environment (tanpa kredensial asli)
```
