# Tahap 1: Analisis Data & Definisi Variabel (`data-analyst`)

Dokumen ini mendefinisikan struktur data input (endpoint JSON 1xBet & API skor eksternal), aturan filtering pertandingan, pemetaan variabel pasaran (*market group*), metadata kontekstual, serta skema data target (Supabase PostgreSQL) untuk sistem **Football Odds Movement Tracker & Rule-Based Predictor**.

---

## 1. Sumber Data & Parameter Endpoint

### A. Konfigurasi Lingkungan (`.env`)
| Variabel | Tipe | Default / Contoh | Deskripsi |
| :--- | :--- | :--- | :--- |
| `ONEXBET_DOMAIN` | `str` | `https://1xlite-40806.pro` | Domain mirror aktif 1xBet (dapat diganti tanpa ubah kode). |
| `PROXY_URL` | `str` | `http://user:pass@host:port` | Opsional proxy/VPN untuk bypass Cloudflare Error 1009 (geo-blocking ID). |
| `SUPABASE_URL` | `str` | `https://xyz.supabase.co` | Endpoint project Supabase. |
| `SUPABASE_KEY` | `str` | `eyJ...` | Service Role / Anon Key Supabase. |
| `FEED_COUNT` | `int` | `200` | Jumlah pertandingan per fetch `games1x2` (dinaikkan dari default 40 agar liga menengah seperti Algeria Ligue 1 ikut terbaca). |
| `MAX_BALANCED_ODDS_DIFF` | `float` | `0.25` | Ambang batas maksimum `odds_diff` untuk label `balanced`. |
| `MAX_BALANCED_MARGIN_PCT` | `float` | `7.0` | Ambang batas maksimum `margin_pct` (%) untuk label `balanced`. |

### B. Endpoint JSON 1xBet (Arsitektur 2 Tahap via Playwright Session)
1. **Tahap 1a — Pre-match Discovery (`games1x2`):**
   `{ONEXBET_DOMAIN}/service-api/main-line-feed/v3/games1x2?cfView=3&count={FEED_COUNT}&country=169&fcountry=169&gr=1254&grMode=4&lng=en&ref=1&selectedMs=1.1,2.1,10.1`
2. **Tahap 1b — Live Monitoring (`games1x2`):**
   `{ONEXBET_DOMAIN}/service-api/main-live-feed/v3/games1x2?cfView=3&count={FEED_COUNT}&country=169&fcountry=169&gr=1254&grMode=4&lng=en&ref=1&selectedMs=2.1`
3. **Tahap 2a — Pre-match Detail (`gameEvents`):**
   `{ONEXBET_DOMAIN}/service-api/main-line-feed/v3/gameEvents?cfView=3&countEvents=250&fcountry=169&gameId={PREMATCH_GAME_ID}&gr=1254&grMode=4&lng=en&marketType=1&ref=1&supportedSpecialType=1`
4. **Tahap 2b — Live Detail (`gameEvents`):**
   `{ONEXBET_DOMAIN}/service-api/main-live-feed/v3/gameEvents?cfView=3&countEvents=250&fcountry=169&gameId={LIVE_GAME_ID}&gr=1254&grMode=4&lng=en&marketType=1&ref=1&supportedSpecialType=1`

---

## 2. Variabel Identitas & Filter Pertandingan Valid

### A. Kunci Permanen vs ID Fase
- `const_id` (`constId` atau `mainConstId`): **Primary Key permanen** sepanjang siklus hidup pertandingan.
- `prematch_game_id` (`id` saat `kind == 3`): ID untuk memanggil `main-line-feed/v3/gameEvents`.
- `live_game_id` (`id` saat `kind == 1`): ID untuk memanggil `main-live-feed/v3/gameEvents` (berubah saat laga berpindah dari Pre-match ke Live).

### B. 6 Kriteria Filter Pertandingan Valid
Pertandingan **wajib dibuang** jika melanggar salah satu aturan berikut:
1. `sport.id == 1` (wajib cabang olahraga Football).
2. Objek `opponent1` dan `opponent2` wajib ada dan memiliki nama tim valid (`fullName` atau `name` tidak kosong).
3. `gameTypeName == ""` (string kosong; membuang `"Accumulator Outcomes"`, `"Enhanced Specials"`, dll.).
4. `homeAwayFlag` **bukan** `true` (membuang pasaran agregat `"Home vs Away (N Matches)"`).
5. Objek `matchInfo` **tidak memiliki** key `matchFormat` (membuang pertandingan durasi non-90 menit seperti `2x5`, `2x10`, `2x12`, `2x40`).
6. Nama liga (`liga.name`) serta nama kedua tim (`opponent1.fullName`, `opponent2.fullName`) **tidak mengandung** kata kunci (*case-insensitive*):
   - `short football`, `amateur`, `2x2`, `3x3`, `4x4`, `5x5`, `lfl`, `budnesliga`, `mls+`, `esports`, `cyber`
   - Nama tim **tidak berakhiran** `" +"` (contoh: `"Madrid +"`).

---

## 3. Kamus Variabel Pasaran (`eventGroups`) & Aturan Sintesis

| `groupId` | `market_source` | Jenis Pasaran | Kode `type` | Aturan & Jebakan Parsing |
| :--- | :--- | :--- | :--- | :--- |
| `2` | `std_hdp` | Handicap Standar ($0, \pm 1, \pm 1.5, \dots$) | `7` (Home), `8` (Away) | **JEBAKAN WAJIB:** Saat handicap bernilai `0`, key `"parameter"` **tidak ada** di JSON. Parser wajib memberi default `0.0`. |
| `2854` | `asian_hdp` | Asian Handicap Seperempat ($\pm 0.25, \pm 0.75, \dots$) | `3829` (Home), `3830` (Away) | Memuat line pecahan seperempat bola yang paling sering menjadi titik imbang. |
| `1` & `8` | `synthetic_0.5` | Sintesis Handicap $\pm 0.5$ dari `1X2` (`groupId: 1`) & `Double Chance` (`groupId: 8`) | `1` (W1), `3` (W2), `4` (1X), `6` (2X) | **WAJIB DISINTESIS:**<br>• `Home -0.5` / `Away +0.5` = `type 1` (W1) vs `type 6` (2X)<br>• `Home +0.5` / `Away -0.5` = `type 4` (1X) vs `type 3` (W2)<br>Jika line $\pm 0.5$ belum ada di `groupId: 2`, masukkan pasangan sintetis ini ke kandidat handicap. |
| `17` | *(metadata)* | Over / Under (Opsional) | `9` (Over), `10` (Under) | Disimpan sebagai informasi tambahan di metadata kontekstual bila tersedia. |

### Aturan Validitas Baris Pasaran:
1. **Penanganan Status Beku (`"blocked": true`):** Jika salah satu sisi (Home atau Away) pada suatu line memiliki `"blocked": true`, line tersebut **dibuang** dari kandidat snapshot aktif.
2. **Normalisasi Perspektif Home:** Semua line dicatat dari sudut pandang Home (`handicap_line`). Pasangan `(type_home, param_home)` dipasangkan dengan `(type_away, param_away)` di mana `param_away == -param_home` (atau keduanya `0.0`).
3. **Basis Handicap Live:** Di 1xBet, angka handicap live dihitung terhadap **skor kumulatif akhir pertandingan** (termasuk gol yang sudah tercipta), bukan di-reset ke `0-0`.

---

## 4. Variabel Kontekstual, Checkpoint, & Skema Database

### A. Tag Checkpoint & Fase
- **Fase `pre_match`:** `PRE_5H` (-300m), `PRE_1H` (-60m), `PRE_30M` (-30m), `PRE_10M` (-10m).
- **Fase `live` (Baseline):** `LIVE_M1` (1'), `LIVE_M10` (10'), `LIVE_M20` (20'), `LIVE_HT` (Halftime), `LIVE_M50` (50').
- **Fase `live` (Dinamis Goal-Trigger, $T \le 50$):** `GOAL_{N}_INSTANT`, `GOAL_{N}_PLUS_10`, `GOAL_{N}_PLUS_15`.

### B. Variabel Output (`odds_snapshots` - 3 Baris per Snapshot)
Setiap snapshot menyimpan **maksimal 3 baris**: `main_balanced_line` (`is_main_balanced = true`) beserta 1 line tepat di atasnya dan 1 line tepat di bawahnya berdasarkan urutan `handicap_line` (`is_main_balanced = false`):
- `handicap_line`: `NUMERIC(5,2)` — Nilai line dari perspektif Home (misal `-0.75`, `-0.50`, `-0.25`).
- `odds_home`, `odds_away`: `NUMERIC(8,4)` — Odds desimal masing-masing sisi.
- `odds_diff`: `NUMERIC(8,4)` — Selisih absolut kedua sisi odds.
- `margin_pct`: `NUMERIC(6,2)` — Persentase margin/overround bandar.
- `prob_home_novig`: `NUMERIC(6,4)` — Probabilitas murni (*no-vig*) untuk Home (`0.0000` s/d `1.0000`).
- `is_main_balanced`: `BOOLEAN` — Penanda line paling imbang.
- `market_balance_label`: `TEXT` — `balanced` atau `skewed`.
- `live_stats`: `JSONB` — Ringkasan `scores.tabloStats` (Attacks, Dangerous Attacks, Possession %, Shots on target, Red cards, Corners) + opsional Over/Under metadata.

---

## 5. Dataset Dummy Realistis untuk Pengujian
Dataset dummy realistis telah dibuat dan disimpan di `pipeline_state/dummy_1xbet_payloads.json`, mencakup:
1. `games1x2_feed_sample`: 3 pertandingan (1 Premier League valid, 1 Algeria Ligue 1 valid, 1 Short Football 4x4 virtual/invalid yang harus terfilter).
2. `game_events_balanced_sample`: Payload `gameEvents` lengkap dengan jebakan handicap `0.0` tanpa key `"parameter"`, line `-2.0` berstatus `"blocked": true`, pasangan `1X2` + `Double Chance` untuk sintesis $\pm 0.5$, dan pecahan seperempat bola di `groupId: 2854`.
3. `game_events_skewed_sample`: Payload `gameEvents` live pada menit ke-20 (skor 1-0) dengan `tabloStats` lengkap dan pasar `skewed` (`1.61 | 2.02`).

---

## 6. Analisis Data Aktual Pergerakan Odds Pre-Match (`PRE_5H` -> `PRE_10M`) & Audit Kualitas Data Supabase

Bagian ini mendokumentasikan hasil ekstraksi dan audit langsung terhadap database produksi Supabase (diambil pada `2026-11-23 UTC`, mencakup rentang kickoff pertandingan `finished` dari `2026-11-21T22:00:00Z` hingga `2026-11-23T01:30:00Z`) untuk fitur **Analisis Pergerakan Odds Pre-Match (`PRE_5H` -> `PRE_10M`)**.

### A. Ringkasan Kelengkapan Data (`matches` & `odds_snapshots`)
| Metrik | Jumlah | Keterangan |
| :--- | ---: | :--- |
| Total pertandingan di tabel `matches` | **1,230** | `scheduled`: 710, `finished`: 451, `live`: 68, `awaiting_ft`: 1 |
| Total pertandingan `status = 'finished'` | **451** | `external_api`: **46** (10.2%), `1xbet_fallback`: **405** (89.8%) |
| `finished` memiliki snapshot `PRE_5H` | **441** | 97.8% dari `finished` |
| `finished` memiliki snapshot `PRE_10M` | **429** | 95.1% dari `finished` |
| `finished` memiliki **KEDUA** snapshot (`PRE_5H` & `PRE_10M`) | **428** | 94.9% dari `finished` (`external_api`: **46**, `1xbet_fallback`: **382**) |
| `finished` hanya `PRE_5H` / hanya `PRE_10M` / tidak keduanya | **13 / 1 / 9** | Dikeluarkan dari perbandingan berpasangan |

#### Audit Kualitas Snapshot Pre-Match & Deduplikasi
1. **Timing Capture (`PRE_5H` vs `PRE_10M`):**
   - `PRE_5H` lead sebelum kickoff: min `286.1` menit, median `298.0` menit, max `359.0` menit.
   - `PRE_10M` lead sebelum kickoff: min `0.0` menit, median `8.9` menit, max `68.3` menit.
   - Jeda waktu (`gap_minutes = PRE_10M - PRE_5H`): min `277.5` menit, median `289.2` menit, max `298.0` menit (**0 laga** dengan jeda `< 200` menit). Timing pengambilan snapshot sangat bersih.
2. **Temuan Duplikasi Insert pada Raw `odds_snapshots`:**
   - Pada raw database ditemukan `155` laga di `PRE_5H` (selisih waktu median `7.5` detik, `155/155` memiliki odds identik) dan `271` laga di `PRE_10M` (selisih waktu median `1.8` detik, `268/271` identik; `3` laga sedikit berubah dalam rentang 8–16 detik) yang memiliki `> 3` baris (umumnya `6` baris akibat double-capture).
   - **Aturan Deduplikasi Deterministik:** Untuk setiap `(const_id, checkpoint_tag)`, kelompokkan berdasarkan batch `captured_at` dan ambil batch dengan `captured_at` paling akhir; di dalam batch tersebut pastikan unik per `handicap_line` dengan memilih `id` tertinggi. Setelah deduplikasi, seluruh `441` snapshot `PRE_5H` dan `429` snapshot `PRE_10M` masing-masing memiliki tepat **1 baris `is_main_balanced = true`** (2–3 baris per snapshot).

#### Audit Perbandingan *Apple-to-Apple* pada `handicap_line` Identik (`N = 428`)
| Kategori Kecocokan Line (`line_match_category`) | Total (`N=428`) | `%` | `external_api` (`n=46`) | `1xbet_fallback` (`n=382`) | Bisa Dibandingkan *Apple-to-Apple*? |
| :--- | ---: | ---: | ---: | ---: | :--- |
| `exact_same_main_line` (`L_5h == L_10m`) | **292** | 68.2% | 25 (54.3%) | 267 (69.9%) | **Ya** (langsung pada `L_5h`) |
| `main_shifted_but_L5h_in_10m_window` (`L_5h != L_10m`, namun `L_5h` ada di 3 baris `PRE_10M`) | **119** | 27.8% | 21 (45.7%) | 98 (25.7%) | **Ya** (langsung pada `L_5h`) |
| `main_shifted_other_overlap_line` (`L_5h` keluar dari window `PRE_10M`, ada irisan baris tetangga) | **11** | 2.6% | 0 (0.0%) | 11 (2.9%) | **Ya** (pada line irisan terdekat ke `L_5h`) |
| `no_overlap_shifted_far` (pergeseran `|shift| >= 0.75`, 0 irisan baris) | **6** | 1.4% | 0 (0.0%) | 6 (1.6%) | **Tidak** (tidak ada `delta_odds` pada line sama; dicatat `main_line_shift`) |
| **Subtotal Apple-to-Apple pada `L_5h` langsung** | **411** | **96.0%** | **46 (100.0%)** | **365 (95.5%)** | Referensi utama paling ketat |
| **Subtotal Apple-to-Apple pada irisan line mana pun** | **422** | **98.6%** | **46 (100.0%)** | **376 (98.4%)** | Referensi lengkap dengan `ref_line_source` eksplisit |

> **Catatan Penting `no_overlap_shifted_far` (6 laga, semua `1xbet_fallback`):** Keenam laga ini mengalami pergeseran line ekstrem antara `0.75` hingga `1.75` bola (misal `-0.5 -> -2.25`, `+1.5 -> +2.5`, `-2.0 -> -3.0`), seluruhnya menguatkan tim Favorit (*steam move* ekstrem). Meskipun tidak dapat dihitung `delta_odds` pada line identik, keenamnya tetap disertakan dalam JSON dengan `is_comparable_apple_to_apple = false` dan `main_line_shift` agar tidak menimbulkan *truncation bias*.

---

### B. Audit Kritis Kualitas Skor Akhir (`score_source`: `external_api` vs `1xbet_fallback`)

> **[TEMUAN KRITIS — WAJIB DIPERHATIKAN PADA TAHAP PEMODELAN & BACKTESTING]**
> Skor akhir pada pertandingan dengan `score_source = '1xbet_fallback'` (**405 dari 451 laga `finished`, atau 89.8%**) **BUKAN merupakan skor akhir Full-Time menit 90**, melainkan skor terakhir yang tercatat di `matches.tracking_state` saat pemantauan live dihentikan pada **`HARD_CUTOFF_MINUTE = 50`**.

#### Bukti Arsitektural (`src/engine/state_machine.py`, `src/workers/checkpoint_tracker.py`, `src/workers/ft_settlement_worker.py`)
1. `CheckpointTrackerWorker` memantau live feed hanya sampai `LIVE_M50` (`HARD_CUTOFF_MINUTE = 50`), kemudian mengubah status pertandingan menjadi `awaiting_ft` dan **langsung melewati** (`continue`) laga berstatus `awaiting_ft` pada polling berikutnya. Akibatnya `tracking_state.last_score_home` dan `last_score_away` **berhenti diperbarui sekitar menit ke-50**.
2. Saat `FTSettlementWorker` berjalan (`kickoff_ts + 130 menit`), worker mencoba mencocokkan skor dari ESPN Public Scoreboard (`external_api`). Karena ESPN hanya mencakup liga-liga utama (`19` liga di sampel ini: La Liga, Premier League, Eredivisie, SuperLiga, dll.), sebanyak `172` liga divisi bawah/regional/youth (Italy Serie D, Mexico Division 4, Spain Youth Championship, Thailand 3rd Division, Hong Kong Division 1, dll.) gagal cocok dan jatuh ke blok fallback:
   `final_h = tracking_state["last_score_home"]`, `final_a = tracking_state["last_score_away"]`, `score_source = "1xbet_fallback"`.

#### Bukti Empiris dari Database Supabase (`N = 451` laga `finished`)
| Indikator Audit | `external_api` (`n = 46`, 10.2%) | `1xbet_fallback` (`n = 405`, 89.8%) | Implikasi Statistik |
| :--- | ---: | ---: | :--- |
| Rata-rata total gol per laga | **2.630 gol** | **1.632 gol** | `1xbet_fallback` kehilangan rata-rata **~1.00 gol/laga** dari menit 51–90+. |
| Persentase skor `0-0` | **4.3%** (2/46) | **21.7%** (88/405) | Lonjakan **5x lipat** skor `0-0` palsu akibat pemotongan babak kedua. |
| `final_score == tracking_state.last_score` | **32.6%** (15/46) | **100.0%** (405/405) | 100% fallback hanya menyalin `last_score` tanpa data FT menit 90. |
| `final_score != tracking_state.last_score` | **67.4%** (31/46) | **0.0%** (0/405) | Pada ground-truth FT, **67.4% laga berubah skor setelah menit ~50** (rata-rata tambah **+1.74 gol**, rentang `+1` s/d `+5` gol). |
| Memiliki snapshot `LIVE_M50` | 80.4% (37/46) | 69.9% (283/405) | — |
| Tidak punya live snapshot sama sekali | 0.0% (0/46) | 7.7% (31/405) | 31 laga fallback tidak sempat tersimpan snapshot live (2 di antaranya tercatat `0-0`). |
| Distribusi `live_max_minute` | min `39`, avg `51.2`, max `65` | `<=45'`: **31** (7.7%), `46–55'`: **291** (71.9%), `56–75'`: **50** (12.3%), `>75'`: **2** (0.5%), `no_live`: **31** (7.7%) | Mayoritas absolut (**79.6%+**) snapshot live fallback berhenti pada `<= 55` menit. |

#### Dampak Bias terhadap Evaluasi Handicap
Jika skor `1xbet_fallback` (terpotong di menit ~50) dicampur secara naif dalam evaluasi Asian Handicap Full-Time:
- **Bias Sistematis Negatif terhadap Favorit (*Giving Handicap*):** Tim yang memberi handicap (misal `-0.75`, `-1.0`, `-1.5`) kehilangan ~40 menit waktu pertandingan (~1.0 gol rata-rata) untuk menembus selisih gol yang dibutuhkan, sehingga win-rate favorit akan tampak **jauh lebih rendah** secara artifisial.
- **Bias Sistematis Positif terhadap Underdog (*Receiving Handicap*):** Sebaliknya, tim yang diberi handicap (misal `+0.75`, `+1.0`, `+1.5`) mendapat keuntungan tidak wajar karena skor membeku di menit ~50 (termasuk `21.7%` skor `0-0` yang otomatis memenangkan handicap positif!).
- **Mandat untuk Tahap 2 (`quant-modeler`) & Tahap 3 (`backtester-qa`):** Evaluasi win-rate & ROI **WAJIB** menjadikan subset `score_source == 'external_api'` (`is_reliable_ft_score == true`, `n = 46`, seluruhnya *apple-to-apple* di `L_5h`) sebagai **Primary Ground-Truth FT**, sementara subset `1xbet_fallback` (`n = 382`) hanya boleh ditampilkan secara terpisah sebagai **Indikatif Skor Menit ~50 (M50 Proxy — BUKAN FT)** disertai peringatan bias eksplisit.

---

### C. Definisi Variabel Analisis Pergerakan Odds Pre-Match

Seluruh perbandingan dilakukan pada **`ref_handicap_line`** yang identik antara `PRE_5H` dan `PRE_10M` (prioritas: `L_5h` main balanced line di `PRE_5H` yang ditemukan di window `PRE_10M`, atau line irisan terdekat jika `L_5h` keluar window). Ingat: `ref_handicap_line` selalu dari **perspektif Home**.

#### 1. Klasifikasi 2 Kelompok Utama & Kelompok Terpisah (`movement_group`)
Misalkan $O^{\text{5h}}_H, O^{\text{10m}}_H$ adalah odds Home dan $O^{\text{5h}}_A, O^{\text{10m}}_A$ adalah odds Away pada `ref_handicap_line` ($L$):

| Kelompok (`movement_group`) | Definisi Formal | Perspektif Tim yang Turun (`dropped_side` & `dropped_side_handicap`) | Jumlah All (`N=428`) | Jumlah `external_api` (`n=46`) |
| :--- | :--- | :--- | ---: | ---: |
| **`giving_drop`** *(Kelompok Utama 1 — Favorit / Memberi Poin)* | Hanya 1 sisi turun odds (`odds_10m < odds_5h`) pada tim yang **memberi poin**:<br>• Home saat $L < 0$ & $O^{\text{10m}}_H < O^{\text{5h}}_H$ (dan $O^{\text{10m}}_A \ge O^{\text{5h}}_A$)<br>• Away saat $L > 0$ & $O^{\text{10m}}_A < O^{\text{5h}}_A$ (dan $O^{\text{10m}}_H \ge O^{\text{5h}}_H$) | `dropped_role = "giving_handicap"`<br>`dropped_side_handicap < 0` (`L` jika Home, `-L` jika Away) | **119** (`71` Home, `48` Away) | **19** |
| **`receiving_drop`** *(Kelompok Utama 2 — Underdog / Diberi Poin)* | Hanya 1 sisi turun odds pada tim yang **diberi poin**:<br>• Home saat $L > 0$ & $O^{\text{10m}}_H < O^{\text{5h}}_H$ (dan $O^{\text{10m}}_A \ge O^{\text{5h}}_A$)<br>• Away saat $L < 0$ & $O^{\text{10m}}_A < O^{\text{5h}}_A$ (dan $O^{\text{10m}}_H \ge O^{\text{5h}}_H$) | `dropped_role = "receiving_handicap"`<br>`dropped_side_handicap > 0` (`L` jika Home, `-L` jika Away) | **117** (`44` Home, `73` Away) | **16** |
| **`both_drop_giving_novig_up`** | Kedua sisi turun odds bersamaan (margin naik), tetapi $\Delta p^{\text{novig}} > 0$ pada tim Favorit ($L \ne 0$). | `dropped_side = "both"`, `novig_strengthened_role = "giving_handicap"` | **2** | **0** |
| **`both_drop_receiving_novig_up`** | Kedua sisi turun odds bersamaan (margin naik), tetapi $\Delta p^{\text{novig}} > 0$ pada tim Underdog ($L \ne 0$). | `dropped_side = "both"`, `novig_strengthened_role = "receiving_handicap"` | **6** | **2** |
| **`both_drop_novig_flat`** | Kedua sisi turun odds bersamaan, namun $\Delta p^{\text{novig}} = 0$. | `dropped_side = "both"`, `novig_strengthened_role = null` | **1** | **0** |
| **`dnb_home_drop`** *(Terpisah: $L = 0.00$)* | Draw No Bet ($L = 0.00$), hanya odds Home turun. | `dropped_role = "dnb"`, `dropped_side_handicap = 0.0` | **19** | **1** |
| **`dnb_away_drop`** *(Terpisah: $L = 0.00$)* | Draw No Bet ($L = 0.00$), hanya odds Away turun. | `dropped_role = "dnb"`, `dropped_side_handicap = 0.0` | **22** | **1** |
| **`dnb_unchanged`** / **`dnb_both_rose`** | Draw No Bet ($L = 0.00$), odds tidak berubah atau kedua sisi naik. | `dropped_side = null` | **27 / 1** | **1 / 1** |
| **`unchanged`** / **`both_rose`** | $L \ne 0.00$, odds tidak berubah sama sekali atau kedua sisi naik (margin turun). | `dropped_side = null` | **89 / 19** | **1 / 4** |
| **`no_overlap_line_shift`** | Pergeseran line ekstrem tanpa irisan line antara window `PRE_5H` dan `PRE_10M`. | Tidak dibandingkan pada line identik (`ref_handicap_line = null`) | **6** | **0** |

> **Verifikasi Konsistensi No-Vig:** Pada seluruh `119` kasus `giving_drop` dan `117` kasus `receiving_drop`, **100% (`0` pengecualian)** juga memiliki `dropped_side_delta_novig_pp > 0`.

#### 2. Definisi Satuan Penurunan Odds (Untuk Sisi $s \in \{\text{home}, \text{away}\}$)
1. **Penurunan Absolut (`delta_odds`):**
   $$\Delta O_s = O^{\text{5h}}_s - O^{\text{10m}}_s$$
   Nilai positif ($\Delta O_s > 0$) menyatakan penurunan odds (tim makin diunggulkan pasar).
2. **Penurunan Persentase (`pct_drop`, dalam `%`):**
   $$\text{pct\_drop}_s = \frac{O^{\text{5h}}_s - O^{\text{10m}}_s}{O^{\text{5h}}_s} \times 100\%$$
3. **Perubahan Probabilitas Murni No-Vig (`delta_novig_pp`, dalam *percentage points*):**
   $$\Delta p^{\text{novig}}_s = \left(p^{\text{novig, 10m}}_s - p^{\text{novig, 5h}}_s\right) \times 100$$
   di mana $p^{\text{novig}}_H = \frac{1/O_H}{1/O_H + 1/O_A}$ dan $p^{\text{novig}}_A = 1 - p^{\text{novig}}_H$. Metrik ini kebal terhadap perubahan margin/vig bandar antara `PRE_5H` dan `PRE_10M`.

#### 3. Segmentasi Label Pasar (`balanced` vs `skewed`)
- Label pasar diambil pada `PRE_5H` main balanced line (`pre_5h_main_balance_label`) dan `PRE_10M` main balanced line (`pre_10m_main_balance_label`), serta kombinasi transisinya (`balance_transition`).
- **Distribusi pada `N = 422` laga comparable:**
  - `balanced -> balanced`: **46** (`external_api`: **23**, `1xbet_fallback`: **23**)
  - `skewed -> balanced`: **36** (`external_api`: **7**, `1xbet_fallback`: **29**)
  - `balanced -> skewed`: **7** (`external_api`: **1**, `1xbet_fallback`: **6**)
  - `skewed -> skewed`: **333** (`external_api`: **15**, `1xbet_fallback`: **318**)
- **Temuan Penting Penyebab `skewed`:** Sebanyak **89.3%** (`335/375`) label `skewed` di `PRE_5H` dan **88.2%** (`305/346`) di `PRE_10M` disebabkan semata-mata oleh **`margin_pct > 7.0%`** (bukan karena `odds_diff > 0.25`), yang sangat dominan pada liga minor (`1xbet_fallback`). Sebaliknya, pada liga top (`external_api`), **65.2%** (`30/46`) berstatus `balanced` pada `PRE_10M`.

#### 4. Statistik Deskriptif Besaran Penurunan Odds (Kelompok Utama)
| Kelompok & Subset | `n` | `delta_odds` (min / med / p75 / max) | `pct_drop` (min / med / p75 / max) | `delta_novig_pp` (min / med / p75 / max) |
| :--- | ---: | :--- | :--- | :--- |
| `giving_drop` — **All Comparable** | 119 | `0.005` / `0.090` / `0.150` / `0.650` | `0.28%` / `4.58%` / `8.24%` / `29.41%` | `+0.22` / `+2.55` / `+4.86` / `+17.04` pp |
| `receiving_drop` — **All Comparable** | 117 | `0.010` / `0.080` / `0.130` / `0.550` | `0.53%` / `4.42%` / `7.30%` / `25.70%` | `+0.18` / `+2.34` / `+3.97` / `+15.17` pp |
| `giving_drop` — **`external_api` (FT Valid)** | 19 | `0.014` / `0.097` / `0.120` / `0.337` | `0.77%` / `4.87%` / `6.63%` / `16.42%` | `+1.02` / `+2.55` / `+4.70` / `+8.25` pp |
| `receiving_drop` — **`external_api` (FT Valid)** | 16 | `0.025` / `0.098` / `0.116` / `0.240` | `1.28%` / `4.79%` / `6.52%` / `11.79%` | `+0.77` / `+2.31` / `+3.43` / `+5.40` pp |

**Distribusi Bucket Penurunan Odds (`giving_drop` vs `receiving_drop`):**
- **Absolut (`delta_odds`) — All (`119` / `117`):** `<0.05`: 28/34 | `0.05–0.099`: 40/34 | `0.10–0.149`: 19/23 | `0.15–0.199`: 11/16 | `>=0.20`: 21/10.
- **Absolut (`delta_odds`) — `external_api` (`19` / `16`):** `<0.05`: 2/4 | `0.05–0.099`: 9/5 | `0.10–0.149`: 4/5 | `0.15–0.199`: 2/1 | `>=0.20`: 2/1.
- **Persentase (`pct_drop`) — All (`119` / `117`):** `<2.5%`: 28/34 | `2.5–4.99%`: 37/32 | `5.0–7.99%`: 23/25 | `8.0–11.99%`: 15/18 | `>=12.0%`: 16/8.
- **Persentase (`pct_drop`) — `external_api` (`19` / `16`):** `<2.5%`: 2/4 | `2.5–4.99%`: 9/5 | `5.0–7.99%`: 4/5 | `8.0–11.99%`: 2/2 | `>=12.0%`: 2/0.

---

### D. Struktur Dataset Bersih (`pipeline_state/dataset_prematch_drop.json`)
Dataset bersih hasil deduplikasi dan ekstraksi fitur telah disimpan di `pipeline_state/dataset_prematch_drop.json` (`428` pertandingan `finished` dengan pasangan `PRE_5H` & `PRE_10M` lengkap):
- **`metadata`**: Ringkasan audit populasi DB, breakdown `score_source`, kategori line-matching, aturan deduplikasi, dan `data_quality_warnings`.
- **`matches[]`**: Array `428` objek pertandingan, masing-masing berisi:
  - Identitas & konteks: `const_id`, `league_id`, `league_name`, `country_name`, `home_team`, `away_team`, `kickoff_ts`.
  - Audit skor: `score_source`, `is_reliable_ft_score` (`true` hanya jika `external_api`), `final_score_home`, `final_score_away`, `tracking_last_score_home`, `tracking_last_score_away`, `live_max_minute`, `has_live_m50`.
  - Timing & pergeseran line: `pre_5h_captured_at`, `pre_10m_captured_at`, `lead_5h_minutes`, `lead_10m_minutes`, `gap_minutes`, `pre_5h_main_line`, `pre_10m_main_line`, `main_line_shift`, `pre_5h_main_balance_label`, `pre_10m_main_balance_label`, `balance_transition`, `line_match_category`, `is_comparable_apple_to_apple`, `is_comparable_on_L5h`, `ref_handicap_line`, `ref_line_source`.
  - Variabel odds & pergerakan pada `ref_handicap_line`: `odds_home_5h/10m`, `odds_away_5h/10m`, `margin_pct_5h/10m`, `prob_home_novig_5h/10m`, `prob_away_novig_5h/10m`, `delta_odds_home/away`, `pct_drop_home/away`, `delta_novig_home_pp/away_pp`.
  - Klasifikasi sisi turun: `movement_group`, `dropped_side`, `dropped_role`, `novig_strengthened_side`, `novig_strengthened_role`, `dropped_side_delta_odds`, `dropped_side_pct_drop`, `dropped_side_delta_novig_pp`, `dropped_side_odds_5h`, `dropped_side_odds_10m`, `dropped_side_handicap`.
  - Window lengkap (deduplicated): `pre_5h_window[]` dan `pre_10m_window[]` (masing-masing 2–3 baris handicap).

---

## 7. Analisis Trayektori 3-Titik Pre-Match (`PRE_5H` -> `PRE_1H` -> `PRE_10M`) FT 90' Pasca-Backfill

Bagian ini meluruskan dan memperluas Bagian 6 setelah selesainya backfill skor akhir Full-Time 90 menit (`402` laga `1xbet_fallback` berhasil di-backfill menjadi `score_source = 'external_api'`) serta menambahkan titik tengah **`PRE_1H`** (dan opsional `PRE_30M`) sehingga pergerakan odds dianalisis secara bertahap (**`PRE_5H -> PRE_1H -> PRE_10M`**), bukan melompat langsung `PRE_5H -> PRE_10M`.

Diekstrak langsung dari Supabase produksi pada `2026-11-23T05:09:13Z` (rentang kickoff `2026-11-21T22:00:00Z` s/d `2026-11-23T01:30:00Z`).

### A. Audit Populasi & Kualitas Skor Akhir FT 90' Pasca-Backfill

| Metrik Populasi (`status = 'finished'`) | Sebelum Backfill (Bag. 6) | Sesudah Backfill (Bag. 7) | Keterangan |
| :--- | ---: | ---: | :--- |
| Total pertandingan `finished` | 451 | **452** | +1 laga selesai baru |
| `score_source = 'external_api'` (**Populasi Utama FT 90'**) | 46 (10.2%) | **448 (99.1%)** | Melonjak **9.7x lipat** setelah backfill 402 laga |
| `score_source = '1xbet_fallback'` (M50 terpotong — **dieksklusi**) | 405 (89.8%) | **4 (0.9%)** | Sisa 4 liga minor (Japan FL, Lebanon U20, USA UPSL, Guatemala 2nd Div) |

#### Distribusi `ft_provider` pada Populasi Utama FT 90' (`external_api`, `N = 448`)
| `ft_provider` | Seluruh `external_api` (`N = 448`) | `%` | Subset 3-Titik Lengkap (`N = 426`) | Keterangan |
| :--- | ---: | ---: | ---: | :--- |
| `1xbet_results` | **329** | 73.4% | 312 | Exact live ID / hasil resmi 90' 1xBet |
| `flashscore` | **64** | 14.3% | 59 | Fuzzy team match resmi 90' |
| `espn_original` (`ft_provider = null`) | **46** | 10.3% | 46 | Settlement awal ESPN Scoreboard |
| `1xbet_search` | **7** | 1.6% | 7 | Exact game ID hasil resmi 90' |
| `fotmob` | **2** | 0.4% | 2 | Fuzzy team match resmi 90' |
| **Total `external_api` (True FT 90')** | **448** | **100.0%** | **426** | Termasuk `7` laga `went_to_extra_time_or_pens = true` yang terverifikasi menyimpan **skor reguler 90 menit** (bukan ET/penalti) |

#### Validasi Statistik Skor Akhir FT 90' Pasca-Backfill
| Indikator Audit Skor | `external_api` All (`n = 448`) | `external_api` 3-Titik (`n = 426`) | `1xbet_fallback` Sisa (`n = 4`) | Pembanding Pra-Backfill (`1xbet_fallback`, `n = 405`) |
| :--- | ---: | ---: | ---: | ---: |
| Rata-rata total gol / laga | **2.987 gol** | **2.965 gol** | 2.000 gol | 1.632 gol *(terpotong M50)* |
| Median / Maksimum total gol | `3.0` / `9` | `3.0` / `9` | `2.5` / `3` | — |
| Persentase skor `0-0` | **6.25%** (28/448) | **6.34%** (27/426) | 25.00% (1/4) | 21.7% (88/405) *(bias 0-0 palsu)* |
| `final_score == tracking_state.last_score` (M50) | **28.35%** (127/448) | **27.70%** (118/426) | 100.00% (4/4) | 100.0% (405/405) |
| Skor berubah setelah menit ~50 | **71.65%** (321/448) | **72.30%** (308/426) | 0.00% (0/4) | 0.0% (0/405) |

> **Verifikasi Integritas FT 90':** Rata-rata `2.987` gol/laga dan persentase `0-0` sebesar `6.25%` selaras sepenuhnya dengan distribusi sepakbola Full-Time 90 menit aktual. Dengan `N = 426` (`420` comparable 3-titik), jumlah sampel True FT 90' kini jauh melampaui ambang batas minimum `MIN_EXTERNAL_API_TOTAL_SAMPLE = 150`. Sisa `4` laga `1xbet_fallback` (`3` lengkap 3-titik: `const_id` `396479316`, `396676712`, `396566333`) diisolasi di luar array `matches` utama.

---

### B. Audit Kelengkapan 3-Titik (`PRE_5H`, `PRE_1H`, `PRE_10M`), Deduplikasi, & Timing

1. **Deduplikasi Deterministik (`deduplicate_snapshot_rows`):**
   - Dari `8,069` raw baris `odds_snapshots` (`PRE_5H`: 1,788; `PRE_1H`: 2,106; `PRE_30M`: 2,070; `PRE_10M`: 2,105) untuk 452 laga `finished`, ditemukan double-capture (`> 3` baris) pada `155` laga di `PRE_5H`, `263` di `PRE_1H`, `252` di `PRE_30M`, dan `272` di `PRE_10M`.
   - Setelah deduplikasi, `100%` window 3-titik pada populasi utama (`426` laga `external_api`) memiliki tepat **1 baris `is_main_balanced = true`** (425 laga berisi 3 baris, 1 laga berisi 2 baris).

2. **Kelengkapan Checkpoint pada `external_api` (`N = 448`):**
   | Checkpoint / Kombinasi | Jumlah (`external_api`, `N = 448`) | `%` | Sisa `1xbet_fallback` (`N = 4`) |
   | :--- | ---: | ---: | ---: |
   | Memiliki `PRE_5H` | **439** | 98.0% | 3 |
   | Memiliki `PRE_1H` | **437** | 97.5% | 3 |
   | Memiliki `PRE_30M` *(opsional)* | **436** | 97.3% | 3 |
   | Memiliki `PRE_10M` | **427** | 95.3% | 3 |
   | **Lengkap 3-Titik (`PRE_5H` + `PRE_1H` + `PRE_10M`)** | **426** | **95.1%** | 3 |
   | **Lengkap 4-Titik (`PRE_5H` + `PRE_1H` + `PRE_30M` + `PRE_10M`)** | **425** | **94.9%** | 3 |

3. **Audit Timing Capture (`external_api` 3-Titik, `N = 426`, dalam menit):**
   - **Urutan kronologis:** `0` pelanggaran (`100%` memenuhi $t_{\text{5h}} < t_{\text{1h}} < t_{\text{10m}}$).
   - `lead_5h_minutes`: min `286.1`, median **`298.0`**, max `359.0`.
   - `lead_1h_minutes`: min `46.0`, median **`58.4`**, max `117.8`.
   - `lead_30m_minutes` (`n = 425`): min `14.7`, median **`28.4`**, max `89.0`.
   - `lead_10m_minutes`: min `0.0`, median **`8.9`**, max `68.3`.
   - **Jeda Segmen 1 (`gap_5h_1h_minutes`):** min `230.3`, median **`239.6`**, max `252.0` (~4 jam pra-lineup).
   - **Jeda Segmen 2 (`gap_1h_10m_minutes`):** min `37.1`, median **`49.7`**, max `58.7` (~50 menit jendela rilis lineup resmi).
   - **Jeda Kumulatif (`gap_5h_10m_minutes`):** min `277.5`, median **`289.2`**, max `298.0`.

---

### C. Audit Pencocokan *Apple-to-Apple* 3-Titik pada Line Identik (`L_ref`)

Aturan pemilihan **`ref_handicap_line` (`L_ref`, perspektif Home)** agar perbandingan `PRE_5H -> PRE_1H -> PRE_10M` ketat *apple-to-apple* pada line yang sama di ketiga checkpoint:
1. **Prioritas 1 (`L_5h`):** Gunakan `main_balanced_line` di `PRE_5H` (`L_5h`) bila `L_5h` hadir di seluruh 3 window (`PRE_5H` $\cap$ `PRE_1H` $\cap$ `PRE_10M`).
2. **Prioritas 2 (Fallback Irisan 3-Titik):** Bila `L_5h` keluar dari salah satu window (`PRE_1H` atau `PRE_10M`), ambil irisan `common_3pt = window(5H) ∩ window(1H) ∩ window(10M)` dan pilih line terdekat ke `L_5h` (tie-break: terdekat ke `L_1h`, terdekat ke `L_10m`, lalu `|line|` terkecil).
3. **Prioritas 3 (`no_3pt_overlap_shifted_far`):** Bila `common_3pt` kosong (pergeseran ekstrem $\ge 0.75$ bola), set `is_comparable_3pt = false` dan `ref_handicap_line = null`, tetapi tetap simpan `main_line_shift_5h_1h`, `main_line_shift_1h_10m`, dan `main_line_shift_5h_10m` agar tidak terjadi *truncation bias*.

| Kategori Kecocokan Line 3-Titik (`line_match_category_3pt`) | Jumlah (`N = 426`) | `%` | `ref_line_source` | Apple-to-Apple 3-Titik? |
| :--- | ---: | ---: | :--- | :--- |
| `exact_same_main_line_all_3` ($L_{5h} = L_{1h} = L_{10m}$) | **273** | 64.08% | `L_5h_main_all_3` | **Ya** (langsung di `L_5h`) |
| `main_shifted_but_L5h_in_all_3` (main line bergeser, tetapi `L_5h` ada di ketiga window) | **135** | 31.69% | `L_5h_in_all_3_windows` | **Ya** (langsung di `L_5h`) |
| `main_shifted_other_3pt_overlap_line` (`L_5h` keluar window, ada line irisan 3-titik) | **12** | 2.82% | `common_3pt_neighbor_line` | **Ya** (irisan 3-titik terdekat) |
| `no_3pt_overlap_shifted_far` (pergeseran ekstrem $\ge 0.75$, 0 irisan 3-titik) | **6** | 1.41% | `null` | **Tidak** (dicatat via `main_line_shift_*`) |
| **Subtotal Apple-to-Apple langsung pada `L_5h`** | **408** | **95.77%** | — | Referensi utama paling ketat |
| **Total Apple-to-Apple pada 3-Titik (`is_comparable_3pt = true`)** | **420** | **98.59%** | — | `418/419` (99.8%) juga hadir di `PRE_30M` |

#### Pola Pergeseran `main_balanced_line` (`L_5h -> L_1h -> L_10m`, `N = 426`)
- `no_shift` ($\Delta L_{5h\to 1h} = 0, \Delta L_{1h\to 10m} = 0$): **273** (64.08%)
- `late_shift_only` ($\Delta L_{5h\to 1h} = 0, \Delta L_{1h\to 10m} \ne 0$): **70** (16.43%)
- `early_shift_only` ($\Delta L_{5h\to 1h} \ne 0, \Delta L_{1h\to 10m} = 0$): **58** (13.62%)
- `shift_rebound_opposite` ($\Delta L_{5h\to 1h} \cdot \Delta L_{1h\to 10m} < 0$): **19** (4.46%)
- `two_stage_same_dir` ($\Delta L_{5h\to 1h} \cdot \Delta L_{1h\to 10m} > 0$): **6** (1.41%)

#### Distribusi `market_balance_label` (`balanced` vs `skewed`) di 3 Titik (`N = 426`)
- Per checkpoint (pada `main_balanced_line` masing-masing):
  - `PRE_5H`: `balanced` **53** (12.4%) | `skewed` **373** (87.6%)
  - `PRE_1H`: `balanced` **51** (12.0%) | `skewed` **375** (88.0%)
  - `PRE_10M`: `balanced` **82** (19.2%) | `skewed` **344** (80.8%) *(kompresi margin menjelang kickoff menaikkan proporsi `balanced` dari 12% menjadi 19%)*
- Transisi 3-titik (`balance_transition_3pt`):
  - `skewed->skewed->skewed`: **337** (79.11%)
  - `balanced->balanced->balanced`: **43** (10.09%)
  - `skewed->skewed->balanced`: **34** (7.98%) *(margin turun tepat pada segmen 2 `PRE_1H -> PRE_10M`)*
  - `balanced->balanced->skewed`: **6** (1.41%)
  - `balanced->skewed->balanced`: **3** (0.70%)
  - `skewed->balanced->balanced`: **2** (0.47%)
  - `balanced->skewed->skewed`: **1** (0.23%)

---

### D. Definisi Variabel Pergerakan Bertahap (`PRE_5H -> PRE_1H -> PRE_10M`) & Pola Trayektori

Untuk setiap laga comparable (`is_comparable_3pt = true`, `N = 420`) pada line identik `ref_handicap_line` ($L_{\text{ref}}$), seluruh metrik dihitung untuk **kedua sisi** $s \in \{\text{home}, \text{away}\}$ serta dipetakan ke peran **Tim Memberi Poin (`giving_handicap`)** vs **Tim Diberi Poin (`receiving_handicap`)** vs **DNB (`0.00`)** (dengan isolasi ketat `both_drop_*` dan `dnb_*`).

#### 1. Rumus 3 Segmen Pergerakan (Invarian Aditif Eksak: $\Delta_{5h\to 1h} + \Delta_{1h\to 10m} = \Delta_{5h\to 10m}$)
| Segmen | Perubahan Absolut (`delta_*`) | Penurunan Persentase (`pct_drop_*`, `%`) | Perubahan No-Vig (`delta_novig_*_pp`, `pp`) |
| :--- | :--- | :--- | :--- |
| **Segmen 1 (`PRE_5H -> PRE_1H`)** | $\Delta_{5h\to 1h, s} = O^{\text{5h}}_s - O^{\text{1h}}_s$ | $\frac{O^{\text{5h}}_s - O^{\text{1h}}_s}{O^{\text{5h}}_s} \times 100$ | $(p^{\text{novig, 1h}}_s - p^{\text{novig, 5h}}_s) \times 100$ |
| **Segmen 2 (`PRE_1H -> PRE_10M`)** | $\Delta_{1h\to 10m, s} = O^{\text{1h}}_s - O^{\text{10m}}_s$ | $\frac{O^{\text{1h}}_s - O^{\text{10m}}_s}{O^{\text{1h}}_s} \times 100$ | $(p^{\text{novig, 10m}}_s - p^{\text{novig, 1h}}_s) \times 100$ |
| **Total Kumulatif (`PRE_5H -> PRE_10M`)** | $\Delta_{5h\to 10m, s} = O^{\text{5h}}_s - O^{\text{10m}}_s$ | $\frac{O^{\text{5h}}_s - O^{\text{10m}}_s}{O^{\text{5h}}_s} \times 100$ | $(p^{\text{novig, 10m}}_s - p^{\text{novig, 5h}}_s) \times 100$ |

> **Konvensi Tanda:** Nilai positif ($\Delta > 0$, `pct_drop > 0`, `delta_novig_pp > 0`) berarti odds sisi tersebut **turun** (pasar menguatkan tim tersebut). Variabel rasio porsi waktu juga disediakan untuk sisi yang turun bersih: `early_share_of_total_drop` $= \Delta_{5h\to 1h} / \Delta_{5h\to 10m}$ dan `late_share_of_total_drop` $= \Delta_{1h\to 10m} / \Delta_{5h\to 10m}$.

#### 2. Distribusi Klasifikasi Pergerakan per Segmen (`N = 420` Comparable `external_api` FT 90')
| Kelompok (`movement_group_*`) | Segmen 1 (`PRE_5H -> PRE_1H`) | Segmen 2 (`PRE_1H -> PRE_10M`) | Kumulatif (`PRE_5H -> PRE_10M`) | Catatan |
| :--- | ---: | ---: | ---: | :--- |
| **`giving_drop`** *(Favorit / Memberi Poin)* | 89 | 93 | **119** (`71` H, `48` A) | 100% (`119/119`) $\Delta p^{\text{novig}} > 0$ |
| **`receiving_drop`** *(Underdog / Diberi Poin)* | 82 | 89 | **117** (`44` H, `73` A) | 100% (`117/117`) $\Delta p^{\text{novig}} > 0$ |
| `dnb_home_drop` / `dnb_away_drop` ($L = 0.00$) | 10 / 12 (22) | 15 / 18 (33) | **19 / 22 (41)** | Diisolasi dari giving/receiving |
| `both_drop_*` (kedua sisi turun bersamaan) | 5 | 6 | **9** (`2` giv, `6` rec, `1` flat) | Diisolasi ketat (margin naik) |
| `unchanged` / `dnb_unchanged` | 175 / 46 (221) | 138 / 34 (172) | **87 / 27 (114)** | 4 laga berubah di `1H` lalu kembali tepat ke `5H` |
| `both_rose` / `dnb_both_rose` | 1 / 0 (1) | 25 / 2 (27) | **19 / 1 (20)** | Kompresi margin bandar dominan di Segmen 2 |

#### 3. Definisi 4 Pola Trayektori 3-Titik (`trajectory_pattern`) pada Sisi Penurunan Bersih ($O_{10m} < O_{5h}$)
Keempat pola berikut membentuk **partisi eksaustif dan saling lepas (`100%` terverifikasi)** atas seluruh sisi yang mengalami penurunan bersih ($\Delta_{5h\to 10m} > 10^{-9}$):

| `trajectory_pattern` | Kondisi Matematis | Interpretasi Pasar | `giving_drop` (`n=119`) | `receiving_drop` (`n=117`) | `dnb_*_drop` (`n=41`) |
| :--- | :--- | :--- | ---: | ---: | ---: |
| **`monotonic_drop`** | $O_{5h} > O_{1h} > O_{10m}$ | Penurunan dua tahap berturut-turut (*sustained steam* pra- & pasca-lineup) | **29** (24.4%) | **20** (17.1%) | **7** (17.1%) |
| **`early_drop_hold`** | $O_{5h} > O_{1h} = O_{10m}$ | Turun awal di `5H->1H`, lalu bertahan/beku di `1H->10M` | **25** (21.0%) | **26** (22.2%) | **8** (19.5%) |
| **`late_lineup_drop`** | $O_{1h} \ge O_{5h}$ dan $O_{10m} < O_{5h}$ | Datar/naik di `5H->1H`, lalu turun tajam setelah rilis lineup di `1H->10M` *(subtype: `flat_then_drop` vs `early_rise_then_late_drop`)* | **51** (42.9% — `35` flat, `16` rise) | **55** (47.0% — `38` flat, `17` rise) | **22** (53.7% — `19` flat, `3` rise) |
| **`early_drop_rebound`** | $O_{5h} > O_{10m} > O_{1h}$ | Turun di `5H->1H`, lalu memantul naik sebagian di `1H->10M` (*partial buyback*, masih $< O_{5h}$) | **14** (11.8%) | **16** (13.7%) | **4** (9.8%) |

*(Catatan: Untuk sisi yang tidak turun bersih, field per-sisi `trajectory_pattern_home` dan `trajectory_pattern_away` bernilai `net_rose` atau `net_unchanged`; sedangkan `trajectory_pattern` utama bernilai `null` pada `unchanged` dan `both_rose`.)*

#### 4. Statistik Deskriptif Besaran Penurunan Bertahap per Pola Trayektori (`external_api` FT 90')
| Kelompok & `trajectory_pattern` | `n` | Median $\Delta_{5h\to 1h}$ | Median $\Delta_{1h\to 10m}$ | Median $\Delta_{5h\to 10m}$ | Median `pct_drop_5h_10m` | Median $\Delta p^{\text{novig}}_{5h\to 10m}$ | `PRE_10M` (`bal` / `skw`) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| **`giving_drop` — Total** | **119** | `+0.020` | `+0.050` | `+0.090` | `4.58%` | `+2.55 pp` | `25` / `94` |
| &nbsp;&nbsp;↳ `monotonic_drop` | 29 | `+0.089` | `+0.070` | **`+0.150`** | **`8.24%`** | **`+4.86 pp`** | `8` / `21` |
| &nbsp;&nbsp;↳ `early_drop_hold` | 25 | `+0.080` | `0.000` | `+0.080` | `4.05%` | `+1.99 pp` | `1` / `24` |
| &nbsp;&nbsp;↳ `late_lineup_drop` | 51 | `0.000` | `+0.080` | `+0.070` | `3.76%` | `+2.19 pp` | `13` / `38` |
| &nbsp;&nbsp;↳ `early_drop_rebound` | 14 | `+0.105` | `-0.045` | `+0.056` | `3.01%` | `+1.71 pp` | `3` / `11` |
| **`receiving_drop` — Total** | **117** | `+0.010` | `+0.050` | `+0.080` | `4.42%` | `+2.34 pp` | `26` / `91` |
| &nbsp;&nbsp;↳ `monotonic_drop` | 20 | `+0.064` | `+0.080` | **`+0.140`** | **`7.52%`** | **`+3.96 pp`** | `7` / `13` |
| &nbsp;&nbsp;↳ `early_drop_hold` | 26 | `+0.035` | `0.000` | `+0.035` | `1.97%` | `+1.02 pp` | `0` / `26` |
| &nbsp;&nbsp;↳ `late_lineup_drop` | 55 | `0.000` | `+0.090` | `+0.070` | `3.88%` | `+2.06 pp` | `11` / `44` |
| &nbsp;&nbsp;↳ `early_drop_rebound` | 16 | `+0.150` | `-0.055` | `+0.062` | `3.54%` | `+2.52 pp` | `8` / `8` |

> **Sorotan Analitis untuk Tahap 2 (`quant-modeler`):**
> 1. **`late_lineup_drop` mendominasi (~45% dari seluruh penurunan bersih)** — menunjukkan hampir separuh pergerakan odds sebenarnya terjadi di jendela 50 menit terakhir (`PRE_1H -> PRE_10M`) pasca-rilis susunan pemain.
> 2. **`monotonic_drop` membawa magnitudo pergerakan terbesar (~2x lipat)** (`median pct_drop 7.5%–8.2%`, `delta_novig +4.0` s/d `+4.9 pp`) — kandidat utama untuk diuji hipotesis *persistent sharp money* vs *overreaction*.
> 3. **`early_drop_hold` terkonsentrasi pada pasar `skewed`** (`50/51` laga `giving_drop`+`receiving_drop` berstatus `skewed` di `PRE_10M`), tipikal liga minor dengan likuiditas rendah yang jarang diperbarui pada 1 jam terakhir.
> 4. **`early_drop_rebound` memperlihatkan aksi *buyback*** (turun tajam `+0.105` s/d `+0.150` di `5H->1H`, lalu memantul balik `-0.045` s/d `-0.055` di `1H->10M`) — sangat penting diuji apakah rebound menandakan *head-fake* pasar awal.

---

### E. Struktur Dataset Bersih 3-Titik FT 90' (`pipeline_state/dataset_prematch_trajectory.json`)

Dataset bersih telah disimpan di `pipeline_state/dataset_prematch_trajectory.json` (`4.01 MB`):
- **`metadata`**: Ringkasan audit populasi pasca-backfill (`452` finished, `448` `external_api`, `4` `1xbet_fallback`), distribusi `ft_provider`, statistik gol & `0-0`, audit deduplikasi & timing 3-titik (`0` pelanggaran kronologi), breakdown kecocokan line 3-titik, distribusi `movement_group_*`, `trajectory_pattern`, dan `balance_transition_3pt`.
- **`matches[]`** (`426` pertandingan `external_api` True FT 90' dengan 3-titik lengkap `PRE_5H`, `PRE_1H`, `PRE_10M`; `420` *apple-to-apple* 3-titik, `425` memiliki `PRE_30M`):
  - Identitas & provenans skor: `const_id`, `league_id`, `league_name`, `country_name`, `home_team`, `away_team`, `kickoff_ts`, `score_source`, `is_reliable_ft_score`, `ft_provider`, `ft_match_method`, `ft_similarity`, `went_to_extra_time_or_pens`, `final_score_home`, `final_score_away`, `tracking_last_score_home`, `tracking_last_score_away`, `m50_score_before_backfill`.
  - Timing 3/4-titik: `has_pre_30m`, `pre_{5h,1h,30m,10m}_captured_at`, `lead_{5h,1h,30m,10m}_minutes`, `gap_{5h_1h,1h_10m,5h_10m}_minutes`.
  - Pergerakan `main_balanced_line` & label keseimbangan pasar: `pre_{5h,1h,30m,10m}_main_line`, `main_line_path`, `main_line_shift_{5h_1h,1h_10m,5h_10m}`, `main_line_shift_pattern`, `pre_{5h,1h,30m,10m}_main_balance_label`, `balance_transition_3pt`, `balance_transition`.
  - Pencocokan line 3-titik: `line_match_category_3pt`, `is_comparable_3pt`, `is_comparable_on_L5h`, `is_comparable_4pt_with_30m`, `ref_handicap_line`, `ref_line_source`, `ref_market_source_{5h,1h,10m}`, `ref_balance_label_{5h,1h,10m}`.
  - Nilai titik & pergerakan bertahap pada `L_ref`: `odds_{home,away}_{5h,1h,30m,10m}`, `margin_pct_{5h,1h,10m}`, `prob_{home,away}_novig_{5h,1h,10m}`, serta untuk masing-masing segmen (`5h_1h`, `1h_10m`, `5h_10m`): `delta_{seg}_{home,away}`, `pct_drop_{seg}_{home,away}`, `delta_novig_{seg}_{home,away}_pp`, `movement_group_{seg}`, `dropped_side_{seg}`, `dropped_role_{seg}`.
  - Fitur sisi turun & pola trayektori: `movement_group`, `dropped_side`, `dropped_role`, `novig_strengthened_side`, `novig_strengthened_role`, `dropped_side_handicap`, `dropped_side_odds_{5h,1h,30m,10m}`, `dropped_side_delta_{5h_1h,1h_10m,5h_10m}`, `dropped_side_pct_drop_{5h_1h,1h_10m,5h_10m}`, `dropped_side_delta_novig_{5h_1h,1h_10m,5h_10m}_pp`, `early_share_of_total_drop`, `late_share_of_total_drop`, `trajectory_pattern`, `trajectory_subtype`, `trajectory_pattern_home`, `trajectory_pattern_away`.
  - Window lengkap (deduplicated): `pre_5h_window[]`, `pre_1h_window[]`, `pre_30m_window[]`, `pre_10m_window[]`.
- **`excluded_1xbet_fallback_matches[]`** (`3` laga `1xbet_fallback` yang memiliki 3-titik lengkap, dipisahkan secara eksplisit agar tidak mencemari evaluasi FT 90').


---

## 8. Aturan Likuiditas Pendaftaran Laga Baru: `MIN_EVENTS_COUNT = 200` (`data-analyst`)

Berdasarkan audit terhadap 59 pertandingan Kelompok B1 tanpa skor FT (median `events_count = 116`, di mana 62,7% memiliki `events_count <= 142`) dibandingkan 1.034 pertandingan FT resmi (median `events_count = 348`, rata-rata `526,4`):
1. **Variabel Konfigurasi Baru:** `MIN_EVENTS_COUNT` (`int`, default `200` di `.env` dan `AppConfig.min_events_count`).
2. **Ruang Lingkup Penerapan (Khusus Pendaftaran Laga Baru):**
   - Filter `events_count >= min_events_count` (`200`) **hanya diterapkan saat mendaftarkan pertandingan baru (`existing is None`) di `PrematchScannerWorker`**.
   - **Data Eksisting Dilindungi 100%:** Seluruh `164` pertandingan historis `finished` yang memiliki `events_count < 200` (beserta pertandingan `scheduled`/`live` yang sudah terdaftar sebelumnya) **dibiarkan utuh** karena datanya sudah lengkap dan merepresentasikan populasi pasar `skewed`.
   - **Keamanan Fase Live:** `is_valid_football_match()` pada `CheckpointTrackerWorker` tidak memfilter `events_count` agar penurunan jumlah pasaran terbuka seiring berjalannya menit pertandingan live tidak pernah memutus perekaman.
