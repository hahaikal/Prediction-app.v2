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


---

## 9. Spesifikasi Dimensi Hari Pertandingan (`day_type` WIB) & Profiling Populasi Bersih Supabase (`N = 1.366`) (`data-analyst`)

Bagian ini mendefinisikan dimensi pemisahan hari pertandingan berbasis Waktu Indonesia Barat (**`day_type`: `weekend` vs `normal_day`**) serta mendokumentasikan hasil ekstraksi **sekali tarik** (*single-pull*) dan audit populasi penuh terhadap seluruh data bersih terbaru di Supabase per **`2026-11-26T12:37:09Z`** (rentang kickoff `2026-11-21T22:00:00Z` s/d `2026-11-26T10:00:00Z`, atau **`2026-11-22 05:00 WIB` s/d `2026-11-26 17:00 WIB`**).

Dataset lokal hasil ekstraksi disimpan di **`pipeline_state/dataset_prematch_daytype.json`** (`13.03 MB`, `1.366` laga `external_api` True FT 90' lengkap 4-titik) agar Tahap 2 (`quant-modeler`), Tahap 3 (`backtester-qa`), dan Tahap 4 (`python-programmer`) dapat bekerja sepenuhnya secara *offline* tanpa menarik ulang dari Supabase.

---

### A. Spesifikasi Variabel `day_type` & Aturan Batas Waktu WIB (`UTC+7`)

Seluruh `kickoff_ts` (disimpan dalam `TIMESTAMPTZ` / UTC di Supabase) dikonversi ke zona waktu **WIB (`Asia/Jakarta`, offset tetap `UTC+07:00`, tanpa *Daylight Saving Time*)** sebelum klasifikasi.

Misalkan `kickoff_wib = kickoff_ts_utc.astimezone(timezone(timedelta(hours=7)))`, dengan `wd = kickoff_wib.weekday()` (`0` = Senin, `1` = Selasa, `2` = Rabu, `3` = Kamis, `4` = Jumat, `5` = Sabtu, `6` = Minggu) dan tupel waktu `t = (hour, minute, second, microsecond)`:

| Nilai `day_type` | Definisi Operasional User | Kondisi Matematis Eksak (WIB, `UTC+7`) | Durasi per Minggu | Proporsi Minggu |
| :--- | :--- | :--- | ---: | ---: |
| **`weekend`** | Jumat `12:00 WIB` s.d. Senin `12:00 WIB` | `(wd == 4 and t >= (12,0,0,0))` $\lor$ `wd in (5, 6)` $\lor$ `(wd == 0 and t <= (12,0,0,0))` | **72,0 jam** | 42,86% |
| **`normal_day`** | Senin `12:01 WIB` s.d. Jumat `11:59 WIB` | `(wd == 0 and t > (12,0,0,0))` $\lor$ `wd in (1, 2, 3)` $\lor$ `(wd == 4 and t < (12,0,0,0))` | **96,0 jam** | 57,14% |

#### Jaminan Nol Celah & Edge-Case Zona Waktu WIB
1. **Partisi Eksaustif Tanpa Celah (`0` detik *gap*):** Meskipun deskripsi operasional menyebut `12:01 WIB` (karena jadwal kickoff sepakbola beresolusi menit), implementasi matematis memakai pertidaksamaan komplemen ketat **`<= (12, 0, 0, 0)`** (`weekend`) vs **`> (12, 0, 0, 0)`** (`normal_day`) pada Senin dan **`>= (12, 0, 0, 0)`** (`weekend`) vs **`< (12, 0, 0, 0)`** (`normal_day`) pada Jumat. Dengan demikian setiap detik termasuk sub-menit `12:00:01–12:00:59` tetap terpetakan deterministik tanpa celah maupun tumpang tindih (`72 + 96 = 168` jam).
2. **Bebas Anomali DST:** `Asia/Jakarta` (`UTC+7`) tidak menerapkan *Daylight Saving Time*, sehingga pergeseran konversi `UTC -> WIB` konstan sepanjang tahun (tidak ada jam hilang/ganda).
3. **Variabel Turunan Baru pada Dataset (`pipeline_state/dataset_prematch_daytype.json`):**
   - `day_type` (`"weekend"` | `"normal_day"`): Dimensi pemisahan hari utama.
   - `kickoff_wib` (`str`, ISO-8601 `+07:00`), `kickoff_date_wib` (`YYYY-MM-DD`), `kickoff_hour_wib` (`0–23`), `kickoff_minute_wib` (`0–59`).
   - `weekday_wib` (`"Monday"`..`"Sunday"`), `weekday_wib_id` (`"Senin"`..`"Minggu"`), `weekday_wib_num` (`0..6`).
   - `is_boundary_window_wib` (`bool`): Penanda kickoff dalam rentang `11:30–12:30 WIB` pada Senin/Jumat.
   - `is_in_1200_1201_gap` (`bool`): Penanda audit sub-menit `12:00:01–12:00:59 WIB` pada Senin/Jumat.
   - `is_oos_new` (`bool`) & `sample_split` (`"in_sample_prev"` | `"out_of_sample_new"`): Apakah `const_id` baru dibandingkan benchmark lama `pipeline_state/dataset_prematch_trajectory.json` (`N = 426`).
   - `is_in_prev_comparable_420` (`bool`): Apakah `const_id` termasuk `420` laga comparable di benchmark lama.
   - `dataset_completeness` (`"full_complete"` | `"prematch_only"`), `events_count` (`int`), serta alias `match_tier_3pt` (identik dengan `line_match_category_3pt`).

---

### B. Audit Populasi Total, Kebersihan Duplikasi, & Split Sampel (`In-Sample` vs `OOS`)

#### 1. Populasi Database Supabase (`status = 'finished'`)
| Metrik Audit | Jumlah | `%` | Keterangan |
| :--- | ---: | ---: | :--- |
| Total `finished` di tabel `matches` | **1.367** | 100,00% | `external_api`: **1.366 (99,93%)**, `1xbet_fallback`: **1 (0,07%)** |
| Populasi `external_api` — **`full_complete`** | **837** | 61,27% | Lengkap 4 pre-match + terminal live (`LIVE_M50` / `GOAL_*`) |
| Populasi `external_api` — **`prematch_only`** | **529** | 38,73% | Lengkap 4 pre-match, 0 snapshot live (sah untuk model Pre-Match) |
| Populasi `external_api` — `partial` / `unlabeled` | **0 / 0** | 0,00% | 100% populasi bersih & terlabel kanonik |
| Lengkap 3-Titik (`PRE_5H`, `PRE_1H`, `PRE_10M`) & 4-Titik (`+PRE_30M`) | **1.366** | **100,00%** | `0` laga gagal 3-titik / 4-titik |
| **Comparable 3-Titik Apple-to-Apple (`is_comparable_3pt = true`)** | **1.337** | **97,88%** | `1.286` (94,14%) langsung di `L_5h`; `51` (3,73%) irisan tetangga; `1.336` juga ada di `PRE_30M` |
| Non-comparable ekstrem (`no_3pt_overlap_shifted_far`) | **29** | 2,12% | `11` di `weekend` (1,26%), `18` di `normal_day` (3,63%); tetap disimpan untuk anti-*truncation bias* |

#### 2. Verifikasi Bebas Duplikasi, Missing Values, & Invarian Matematis
- **Duplikasi `matches`:** `0` duplikasi `const_id` dan `0` duplikasi semantik `(home_team, away_team, kickoff_ts)`.
- **Duplikasi `odds_snapshots`:** Dari **`16.278` raw rows** yang ditarik (`PRE_5H`: `4.069`, `PRE_1H`: `4.072`, `PRE_30M`: `4.067`, `PRE_10M`: `4.070`), terdapat **`0` laga dengan `> 3` baris** dan **`0` laga dengan multiple `captured_at` batches** di keempat checkpoint! Seluruh `1.366/1.366` snapshot di setiap tag memiliki tepat **1 baris `is_main_balanced = true`** (rata-rata `2,98` baris/snapshot; `4` laga minor memiliki 1-baris pada minimal satu checkpoint: `389358880`, `396058902`, `396675675`, `396775034`).
- **Missing Values:** **`0` nilai `null`/kosong** pada seluruh 23 kolom inti (`const_id`, `league_*`, `home/away_team`, `kickoff_ts/wib`, `day_type`, `dataset_completeness`, `events_count`, `score_source`, `ft_provider`, `final_score_*`, `pre_*_main_line`, `line_match_category_3pt`, `match_tier_3pt`, `movement_group`).
- **Invarian Matematis & Timing:**
  - Pelanggaran urutan kronologis ($t_{5h} < t_{1h} < t_{10m}$): **`0`** (`100%` lolos).
  - Pelanggaran aditivitas ($\Delta_{5h\to 1h} + \Delta_{1h\to 10m} = \Delta_{5h\to 10m}$): **`0`** (`100%` lolos).
  - Pelanggaran konsistensi arah no-vig pada `giving_drop` (`396`) & `receiving_drop` (`345`): **`0 / 741`** (`100%` memiliki $\Delta p^{\text{novig}}_{5h\to 10m} > 0$).
  - Median timing: `lead_5h = 298,53` mnt, `lead_1h = 59,06` mnt, `lead_30m = 29,05` mnt, `lead_10m = 9,22` mnt; `gap_5h_1h = 239,88` mnt, `gap_1h_10m = 49,89` mnt, `gap_5h_10m = 289,72` mnt.
  - **Anomali Minor (Terdokumentasi, Tidak Merusak Validitas):**
    1. `3` laga (`395862993`, `396202919`, `396204923`, batch kickoff `2026-11-22T13:30:00Z`) memiliki `lead_10m_minutes` sedikit negatif (`-0,03` s/d `-0,09` menit = 1,9–5,6 detik pasca-kickoff nominal akibat *polling jitter*).
    2. `5` laga memiliki `lead_10m_minutes > 30` menit (maks `99,71` mnt pada `396989126`, indikasi penundaan jadwal kickoff setelah snapshot `PRE_10M` diambil).
    3. `5` laga `normal_day` memiliki `margin_pct` main line `> 13%` (maks `17,36%` pada `PRE_1H` liga minor regional).
- **Integritas Skor FT 90':** Rata-rata total gol **`2,917`** gol/laga (`weekend`: `2,963`; `normal_day`: `2,837`), skor `0-0` sebesar **`5,93%`** (`81/1.366`: `weekend` `6,21%`, `normal_day` `5,44%`). Sumber `ft_provider`: `1xbet_results` (`918`, 67,2%), `flashscore` (`336`, 24,6%), `espn_original` (`46`, 3,4%), `1xbet_search` (`37`, 2,7%), `manual_user` (`16`, 1,2%), `fotmob` (`13`, 1,0%).

#### 3. Komparasi `in_sample_prev` vs `out_of_sample_new` & Audit 16 Laga Benchmark Lama
| Dimensi Split | Total 3-Titik (`N`) | Comparable 3-Titik (`N_comp`) | `weekend` (`N` / `N_comp`) | `normal_day` (`N` / `N_comp`) | `full_complete` / `prematch_only` |
| :--- | ---: | ---: | ---: | ---: | :---: |
| **`in_sample_prev`** *(ada di benchmark lama `N=426`)* | **410** (30,0%) | **404** (30,2%) | **410** / **404** (100%) | **0** / **0** (0%) | `382` / `28` |
| **`out_of_sample_new`** *(laga baru pasca-benchmark)* | **956** (70,0%) | **933** (69,8%) | **460** / **455** (48,1%) | **496** / **478** (51,9%) | `455` / `501` |
| **Total Populasi Bersih Saat Ini** | **1.366** | **1.337** | **870** / **859** (63,7%) | **496** / **478** (36,3%) | `837` / `529` |

> **Catatan Audit 16 Laga Benchmark Lama (`426 -> 410`):** Sebanyak `16` dari `426` `const_id` di `dataset_prematch_trajectory.json` (seluruhnya kickoff Minggu 22 Nov 2026, termasuk `1` laga tanpa `PRE_30M`: `395518710` dan `15` laga berstatus `partial` / dibersihkan saat pembersihan database) tidak lagi hadir di populasi bersih `full_complete + prematch_only`. Seluruh `in_sample_prev` (`410`) berasal dari **`weekend`**, sehingga seluruh **`normal_day` (`496`) adalah 100% `out_of_sample_new`**, dan total populasi `external_api` (`1.366`) kini telah melampaui ambang `MIN_OOS_VALIDATION_SAMPLE = 1.000` (dengan `956` murni OOS baru).

---

### C. Distribusi Jadwal WIB (Hari, Tanggal, Jam) & Verifikasi Batas `12:00–12:01 WIB`

| Tanggal & Hari WIB | `day_type` | `N` (`fc` / `po`) | `ev < 200` (`%`) | Median `events_count` | `balanced` `5H` / `10M` | `unchanged` (`%` comp) |
| :--- | :--- | ---: | ---: | ---: | :---: | ---: |
| `2026-11-22` (Minggu) | `weekend` | **738** (`278`/`460`) | 121 (16,4%) | 346 | `5,6%` / `10,7%` | 37,9% |
| `2026-11-23` (Senin `00:00–12:00`) | `weekend` | **132** (`110`/`22`) | 22 (16,7%) | 549 | `12,9%` / `15,9%` | 29,2% |
| `2026-11-23` (Senin `> 12:00`) | `normal_day` | **88** (`77`/`11`) | 20 (22,7%) | 324 | `4,5%` / `8,0%` | 34,9% |
| `2026-11-24` (Selasa) | `normal_day` | **166** (`162`/`4`) | 18 (10,8%) | 643 | `12,0%` / `11,4%` | 27,2% |
| `2026-11-25` (Rabu) | `normal_day` | **136** (`105`/`31`) | 6 (4,4%) | 971 | `11,0%` / `14,7%` | 18,0% |
| `2026-11-26` (Kamis `s/d 17:00`) | `normal_day` | **106** (`105`/`1`) | **0 (0,0%)** | 392 | `11,3%` / `17,0%` | 19,8% |

- **Verifikasi Celah Batas `12:00–12:01 WIB`:** **`0` laga** jatuh di `12:00:01–12:00:59 WIB`. Hanya terdapat **`1` laga** di sekitar jendela batas ±30 menit, yaitu `const_id = 396059663` (*Japan WE League Women: Nagano Parceiro vs Urawa Red Diamonds*) tepat pada **`2026-11-23T12:00:00+07:00`** (Senin `12:00:00 WIB`), terklasifikasi presisi sebagai **`weekend`**. Laga `normal_day` pertama pada Senin dimulai pukul **`13:00:00 WIB`** (`2026-11-23T13:00:00+07:00`), sehingga jam `12:00–12:59 WIB` pada `normal_day` berjumlah `0` laga.
- **Pola Jam Kickoff WIB (Puncak Aktivitas):**
  - `weekend`: Terkonsentrasi kuat pada **18:00–23:59 WIB** (`582/870` = **66,9%**, puncak di `20:00–20:59 WIB` = `139` laga — jadwal sore Eropa).
  - `normal_day`: Memiliki **dua puncak** — **17:00–23:59 WIB** (`230/496` = **46,4%**, Asia/Eropa sore) dan **00:00–02:59 WIB** (`169/496` = **34,1%**, puncak `02:00–02:59 WIB` = `101` laga — jadwal malam Eropa seperti UEFA Champions League & Championship!).
- **Peringatan Cakupan Kalender (*Calendar Coverage Caveat*):** Dataset saat ini mencakup 5 hari kalender (`Minggu 22 Nov` s/d `Kamis 26 Nov 17:00 WIB`), sehingga **belum memuat sampel hari Jumat (`< 12:00` maupun `>= 12:00 WIB`) dan Sabtu penuh**. Tahap 2 & Tahap 3 wajib mencatat keterbatasan ini saat menggeneralisasi `weekend` (baru mewakili Minggu + Senin pagi WIB).
- **Verifikasi Empiris Kebijakan `MIN_EVENTS_COUNT = 200` (Bagian 8):** Proporsi laga tidak likuid (`events_count < 200`) turun konsisten dari `16,4%–22,7%` (22–23 Nov) -> `10,8%` (24 Nov) -> `4,4%` (25 Nov) -> **`0,0%` (`0/106`) pada Kamis 26 Nov**.

---

### D. Komparasi Kualitas Pasar (`balanced`/`skewed`, `margin_pct`, `events_count`) & Temuan Konfounding Struktural

| Metrik Kualitas Pasar & Likuiditas | All (`N=1.366`) | `weekend` (`N=870`) | `normal_day` (`N=496`) | `in_sample_prev` (`N=410`, wk) | `oos_weekend` (`N=460`) | `weekend` `full_complete` (`n=388`) | `normal_day` `full_complete` (`n=449`) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `balanced` di `PRE_5H` | 109 (**7,98%**) | 58 (**6,67%**) | 51 (**10,28%**) | 53 (12,93%) | 5 (1,09%) | **13,66%** | **9,80%** |
| `balanced` di `PRE_1H` | 111 (**8,13%**) | 56 (**6,44%**) | 55 (**11,09%**) | 51 (12,44%) | 5 (1,09%) | — | — |
| `balanced` di `PRE_10M` | 164 (**12,01%**) | 100 (**11,49%**) | 64 (**12,90%**) | 76 (18,54%) | 24 (5,22%) | **20,10%** | **12,69%** |
| Transisi `balanced->balanced->balanced` | 87 (6,37%) | 47 (5,40%) | 40 (8,06%) | 43 (10,49%) | 4 (0,87%) | — | — |
| Transisi `skewed->skewed->balanced` | 65 (4,76%) | 48 (5,52%) | 17 (3,43%) | 28 (6,83%) | 20 (4,35%) | — | — |
| Transisi `skewed->skewed->skewed` | 1.184 (86,68%) | 762 (87,59%) | 422 (85,08%) | 327 (79,76%) | 435 (94,57%) | — | — |
| `margin_pct` main `PRE_5H` (med / mean) | `10,33` / `9,52%` | `10,33` / `9,60%` | `10,28` / `9,38%` | `9,53` / `9,04%` | `10,42` / `10,11%` | — | — |
| `margin_pct` main `PRE_10M` (med / mean) | `10,35` / `9,38%` | `10,33` / `9,41%` | `10,37` / `9,33%` | `9,50` / `8,79%` | `10,44` / `9,96%` | — | — |
| `events_count` (median / mean) | **`370`** / `566,2` | **`348`** / `518,9` | **`558`** / `649,2` | `677` / `713,1` | `339` / `345,7` | **`921`** | **`535`** |
| `events_count < 200` (`%`) | 187 (13,69%) | 143 (**16,44%**) | 44 (**8,87%**) | 49 (11,95%) | 94 (20,43%) | — | — |

> **[TEMUAN KRITIS — SIMPSON'S PARADOX / COMPOSITION CONFOUNDING PADA `weekend` vs `normal_day`]**
> 1. **Secara agregat (`full_complete + prematch_only`)**, `normal_day` tampak **lebih banyak `balanced`** (`10,28%` vs `6,67%` di `PRE_5H`; `12,90%` vs `11,49%` di `PRE_10M`) dan **lebih likuid** (median `events_count = 558` vs `348`).
> 2. **Penyebab Struktural:** Subset `weekend` memuat **`482` (`55,4%`) laga `prematch_only`** — didominasi `oos_weekend` (`n=460`, Minggu 22 Nov) yang berisi gelombang besar liga regional/divisi 3–4 Eropa & Asia (`Italy Serie D`: 28, `Greece League 3`: 20, `Spain Tercera RFEF`, `France Youth League`) dengan `balanced_5h` hanya **`1,09%`** (`5/460`), median `events_count = 339`, dan `ev < 200 = 20,43%`. Sebaliknya, `normal_day` terdiri dari **90,5% `full_complete`** (`449/496`), dipadati jadwal tengah pekan berprofil tinggi (`UEFA Champions League`, `UEFA Youth League`, `AFC Champions League Elite/2`, `England Championship`, `Italy Serie B`), serta terlindungi kebijakan `MIN_EVENTS_COUNT = 200`.
> 3. **Pembalikan Arah Setelah Kontrol `full_complete`:** Ketika perbandingan dibatasi pada `full_complete` saja (`weekend n=388` vs `normal_day n=449`), **`weekend` berbalik jauh lebih `balanced` (`20,10%` vs `12,69%` di `PRE_10M`) dan jauh lebih likuid (median `events_count = 921` vs `535`)!**
> 4. **Penyebab `skewed` Tetap Dominan Margin:** Sebanyak `89,3%` (`1.123/1.257`) label `skewed` di `PRE_5H` dan `87,2%` (`1.048/1.202`) di `PRE_10M` murni akibat `margin_pct > 7,0%` (`weekend` `5H`: `722/812` = 88,9%; `normal_day` `5H`: `401/445` = 90,1%).
> 5. **Mandat untuk Tahap 2 & Tahap 3:** Setiap uji performa model `weekend` vs `normal_day` **WAJIB** diuji juga sensitivitasnya dengan kontrol stratifikasi (`balanced` vs `skewed`, `full_complete` vs `prematch_only`, `events_count >= 200`, serta `in_sample_prev` vs `oos_weekend` vs `oos_normal_day`) agar efek hari tidak tercampur dengan komposisi tier liga!

---

### E. Komparasi Dinamika Pergerakan (`movement_group` & `trajectory_pattern`): `weekend` vs `normal_day`

#### 1. Distribusi `movement_group` Kumulatif (`PRE_5H -> PRE_10M`, pada `is_comparable_3pt = true`)
| `movement_group` | All (`N=1.337`) | `weekend` (`N=859`) | `normal_day` (`N=478`) | Selisih (`normal_day - weekend`) | `in_sample_prev` (`n=404`) | `oos_weekend` (`n=455`) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **`giving_drop`** *(Favorit)* | **396** (29,62%) | **229** (26,66%) | **167** (34,94%) | **`+8,28 pp`** | 116 (28,71%) | 113 (24,84%) |
| **`receiving_drop`** *(Underdog)* | **345** (25,80%) | **209** (24,33%) | **136** (28,45%) | **`+4,12 pp`** | 114 (28,22%) | 95 (20,88%) |
| `dnb_home_drop` / `dnb_away_drop` | 54 / 47 (7,55%) | 34 / 28 (7,22%) | 20 / 19 (8,16%) | `+0,94 pp` | 18 / 20 (9,41%) | 16 / 8 (5,27%) |
| `both_drop_*` *(terisolasi)* | **17** (1,27%) | 11 (1,28%) | 6 (1,26%) | `-0,02 pp` | 9 (2,23%) | 2 (0,44%) |
| `unchanged` + `dnb_unchanged` | **431** (32,24%) | **314** (36,55%) | **117** (24,48%) | **`-12,07 pp`** | 111 (27,48%) | 203 (44,62%) |
| `both_rose` + `dnb_both_rose` | **47** (3,52%) | 34 (3,96%) | 13 (2,72%) | `-1,24 pp` | 16 (3,96%) | 18 (3,96%) |

- **Sinyal Struktural Kebal Konfounder (`giving_drop` di `normal_day`):** Bahkan setelah mengontrol `full_complete` saja (`normal_day` **35,73%** vs `weekend` **28,80%**) maupun `events_count >= 200` (`normal_day` **35,70%** vs `weekend` **27,54%**), frekuensi `giving_drop` pada hari biasa tetap secara konsisten lebih tinggi **`+7` s/d `+8 pp`** dibandingkan akhir pekan.
- **Magnitudo & Asimetri Home/Away:**
  - `giving_drop`: Median $\Delta_{5h\to 10m}$ di `normal_day` = **`0,110`** (`pct_drop = 5,98%`, $\Delta p^{\text{novig}} = +3,17$ pp; Home `68,3%` / `114` vs Away `31,7%` / `53`), lebih besar dibanding `weekend` = **`0,090`** (`pct_drop = 4,79%`, $\Delta p^{\text{novig}} = +2,66$ pp; Home `61,1%` / `140` vs Away `38,9%` / `89`).
  - `receiving_drop`: Median $\Delta_{5h\to 10m}$ relatif seimbang (`normal_day` `0,075` / `4,02%` / `+2,20 pp` vs `weekend` `0,080` / `4,47%` / `+2,37 pp`), namun dominasi Away Underdog lebih kuat di `normal_day` (`73,5%` Away = `100/136`) dibanding `weekend` (`65,1%` Away = `136/209`).

#### 2. Distribusi 4 Pola Trayektori (`trajectory_pattern`) pada `giving_drop` & `receiving_drop`
| `trajectory_pattern` | All `giv+rec` (`n=741`) | `weekend` `giv` (`n=229`) | `weekend` `rec` (`n=209`) | `weekend` Total (`n=438`) | `normal_day` `giv` (`n=167`) | `normal_day` `rec` (`n=136`) | `normal_day` Total (`n=303`) | Kontrol `full_complete` (`wk` vs `nd`) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| **`monotonic_drop`** | **160** (21,6%) | 41 (17,9%) | 38 (18,2%) | **79 (18,0%)** | **49 (29,3%)** | 32 (23,5%) | **81 (26,7%)** | `21,4%` vs **`26,1%`** |
| **`late_lineup_drop`** | **311** (42,0%) | 101 (44,1%) | 93 (44,5%) | **194 (44,3%)** | 55 (32,9%) | 62 (45,6%) | **117 (38,6%)** | **`43,3%`** vs `39,5%` |
| **`early_drop_hold`** | **210** (28,3%) | 69 (30,1%) | 59 (28,2%) | **128 (29,2%)** | 46 (27,5%) | 36 (26,5%) | **82 (27,1%)** | `21,9%` vs `26,4%` |
| **`early_drop_rebound`** | **60** (8,1%) | 18 (7,9%) | 19 (9,1%) | **37 (8,4%)** | 17 (10,2%) | 6 (4,4%) | **23 (7,6%)** | `13,4%` vs `8,0%` |
| *Ringkasan `active_late` vs `early_only`* | `471` vs `270` (`63,6%`) | `142` vs `87` (`62,0%`) | `131` vs `78` (`62,7%`) | `273` vs `165` (`62,3%`) | `104` vs `63` (`62,3%`) | `94` vs `42` (`69,1%`) | `198` vs `105` (`65,3%`) | `64,7%` vs `65,6%` |

> **Sorotan Trayektori `weekend` vs `normal_day` untuk Tahap 2 (`quant-modeler`):**
> 1. **`monotonic_drop` jauh lebih dominan di `normal_day` (`26,7%` vs `18,0%` di `weekend`; khusus `giving_drop`: `29,3%` vs `17,9%`, `+11,4 pp`)**, dan tetap bertahan setelah kontrol `full_complete` (`26,1%` vs `21,4%`) maupun `events_count >= 200` (`26,6%` vs `18,8%`). Ini mengindikasikan bahwa pasar hari biasa (*midweek*, lebih sedikit laga serentak) cenderung menyerap aliran *steam* Favorit secara bertahap dan berkelanjutan sejak 5 jam sebelum kickoff hingga menjelang kickoff.
> 2. **`late_lineup_drop` lebih dominan di `weekend` (`44,3%` vs `38,6%` di `normal_day`)**, khususnya pada `giving_drop` (`44,1%` vs `32,9%`), selaras dengan padatnya jadwal akhir pekan di mana banyak pergerakan baru terkonsentrasi di 1 jam terakhir pasca-rilis susunan pemain.
> 3. **`early_drop_hold` tetap merupakan fenomena pasar `skewed` di kedua tipe hari:** `127/128` (**99,2%**) di `weekend` dan `76/82` (**92,7%**) di `normal_day` berstatus `skewed` pada `PRE_10M` (total `203/210` = **96,7%**).

---

### F. Verifikasi Kesiapan Dataset Lokal (`pipeline_state/dataset_prematch_daytype.json`)

- **Lokasi & Ukuran:** `pipeline_state/dataset_prematch_daytype.json` (**13,03 MB**, `1.366` objek dalam `matches[]` + `metadata` lengkap berisi audit populasi, deduplikasi, timing, jadwal WIB, batas `12:00`, serta profil lengkap `all`, `weekend`, `normal_day`, `in_sample_prev`, `out_of_sample_new`, `oos_weekend`, dan `oos_normal_day`).
- **Kompatibilitas 100% dengan `src/analysis/prematch_drop.py`:** Telah diuji langsung via terminal (`load_trajectory_dataset_from_json`, `load_dataset_from_json`, `analyze_prematch_trajectories`, dan `analyze_prematch_drops` semuanya memuat `1.366` records dan mengeksekusi analisis tanpa error).
- **Kebijakan Hemat Egress:** Tahap 2 (`quant-modeler`), Tahap 3 (`backtester-qa`), dan pengujian offline Tahap 4 **wajib membaca langsung dari `pipeline_state/dataset_prematch_daytype.json`** dan tidak perlu melakukan query ulang ke Supabase.


---

## 10. Ekspansi Dataset 1 Minggu Penuh (7/7 Hari WIB, `N = 2.059`) & Spesifikasi Variabel Baru Poin 4 (`drop_vs_rise`) (`data-analyst`)

Bagian ini mendokumentasikan hasil ekstraksi **sekali tarik** (*single-pull*, 0 egress lanjutan) atas dataset **1 minggu penuh (7/7 hari kalender WIB: Minggu 22 Nov – Minggu 29 Nov 2026)** dari Supabase produksi per **`2026-11-29T11:36:35Z`** (`2026-11-29 18:36 WIB`), verifikasi pencabutan resmi `CALENDAR_COVERAGE_CAVEAT`, pembaruan profiling lintas `Overall / Weekend / Normal Day / True Prospective OOS (v3)`, distribusi granularitas tipis `delta_drop` per `0,02` & `0,03` poin, serta definisi matematis & audit mikrostruktur **Variabel Baru Poin 4: Pola Simetri vs Asimetri Naik-Turun Odds Kedua Sisi (`drop_vs_rise`)**.

Seluruh dataset terstruktur disimpan secara lokal di **`pipeline_state/dataset_prematch_fullweek.json`** (**22,16 MB**, `2.059` pertandingan `external_api` True FT 90' lengkap 4-titik) dan **wajib menjadi sumber offline tunggal** untuk Tahap 2 (`quant-modeler`), Tahap 3 (`backtester-qa`), dan Tahap 4 (`python-programmer`).

---

### A. Audit Populasi 7 Hari Penuh, Pencabutan `CALENDAR_COVERAGE_CAVEAT`, & Integritas Data

#### 1. Ringkasan Populasi, Split Historis 3 Era, & Kualitas Snapshot
Ekstraksi menggunakan tepat dua query hemat egress: `list_finished_matches(score_source='external_api', dataset_completeness=('full_complete', 'prematch_only'), include_unlabeled=False)` dan `list_odds_snapshots(checkpoint_tags=['PRE_5H', 'PRE_1H', 'PRE_30M', 'PRE_10M'], const_ids=const_ids)`.

| Metrik Audit Populasi (`external_api`, True FT 90') | Jumlah | `%` | Keterangan |
| :--- | ---: | ---: | :--- |
| Total pertandingan `finished` (`full_complete` + `prematch_only`) | **2.059** | 100,00% | **0** missing final score; **0** duplikasi `const_id`; **0** duplikasi semantik |
| &nbsp;&nbsp;↳ **`full_complete`** (4 pre-match + terminal live) | **1.514** | **73,53%** | Melonjak dari `837` (61,3% di v2) menjadi `> 1.500` laga! |
| &nbsp;&nbsp;↳ **`prematch_only`** (4 pre-match, 0 live) | **545** | 26,47% | Hanya bertambah `+16` laga dari v2 (`529 -> 545`) |
| Lengkap 3-Titik (`PRE_5H`, `PRE_1H`, `PRE_10M`) & 4-Titik (`+PRE_30M`) | **2.059** | **100,00%** | `0` laga terbuang karena checkpoint tidak lengkap |
| **Comparable 3-Titik Apple-to-Apple (`is_comparable_3pt = true`)** | **2.020** | **98,11%** | `1.347` (65,42%) `exact_same_main_line_all_3`; `599` (29,09%) `main_shifted_but_L5h_in_all_3`; `74` (3,59%) `main_shifted_other_3pt_overlap_line`; `2.017` juga hadir di `PRE_30M` |
| &nbsp;&nbsp;↳ Subtotal langsung pada `L_5h` (`is_comparable_on_L5h = true`) | **1.946** | **94,51%** | Referensi paling ketat |
| Non-comparable ekstrem (`no_3pt_overlap_shifted_far`) | **39** | 1,89% | `20` di `weekend` (1,38%), `19` di `normal_day` (3,13%); tetap disimpan untuk anti-*truncation bias* |
| Raw baris `odds_snapshots` ditarik (`PRE_5H/1H/30M/10M`) | **24.592** | — | `PRE_5H`: 6.147 \| `PRE_1H`: 6.151 \| `PRE_30M`: 6.145 \| `PRE_10M`: 6.149 (`0` laga `> 3` baris, `0` multi-batch, `0` pelanggaran `is_main_balanced == 1`) |

#### 2. Split Historis 3 Era (`v1` vs `v2` vs `v3 True Prospective OOS`)
Dataset full-week (`N = 2.059`) merupakan **superset utuh 100%** dari benchmark v2 (`dataset_prematch_daytype.json`: seluruh `1.366/1.366` laga hadir, **`0` laga hilang**):

| Penanda Split (`sample_split_era`) | Flag Boolean | Total (`N`) | Comparable (`N_comp`) | `weekend` (`N` / `N_comp`) | `normal_day` (`N` / `N_comp`) | `full_complete` / `prematch_only` |
| :--- | :--- | ---: | ---: | ---: | ---: | :---: |
| **`v1_in_sample`** *(ada di v1 `N=426`)* | `is_oos_vs_v1 = False` | **410** (19,9%) | **404** (20,0%) | `410` / `404` | `0` / `0` | `382` / `28` |
| **`v2_oos_expansion`** *(baru di v2 `N=1.366`)* | `is_oos_vs_v1 = True`, `is_oos_vs_v2 = False` | **956** (46,4%) | **933** (46,2%) | `460` / `455` | `496` / `478` | `455` / `501` |
| **`v3_prospective_oos`** *(baru pasca-v2 — **Kamis malam + Jumat–Sabtu–Minggu**)* | **`is_oos_vs_v2 = True`** *(alias `is_oos_new = True`)* | **693** (33,7%) | **683** (33,8%) | **`582` / `573`** | **`111` / `110`** | **`677` / `16`** (`97,7%` fc!) |
| **Total 1 Minggu Penuh (`fullweek`)** | `is_oos_vs_v1 = 1.649` | **2.059** | **2.020** | **1.452 / 1.432** (70,5%) | **607 / 588** (29,5%) | **1.514 / 545** |

#### 3. Verifikasi Cakupan 7/7 Hari WIB & Pencabutan Resmi `CALENDAR_COVERAGE_CAVEAT`
> **[STATUS GUARDRAIL KALENDER — RESMI TERANGKAT]**
> Hasil eksekusi `evaluate_calendar_coverage_guardrail()` dan `compare_day_types_trajectories()` pada `pipeline_state/dataset_prematch_fullweek.json` mengonfirmasi:
> - **`calendar_coverage_caveat = False`** (`calendar_coverage_caveat_banner = None`)
> - **`observed_wib_weekdays = [0, 1, 2, 3, 4, 5, 6]`** (`missing_wib_weekdays = []`, `missing_friday_or_saturday = False`)
> - **Rentang Kickoff WIB:** `2026-11-22T05:00:00+07:00` (Minggu) s.d. `2026-11-29T16:15:00+07:00` (Minggu) — mencakup **7/7 hari WIB penuh** (Senin: `220`, Selasa: `166`, Rabu: `136`, Kamis: `155`, Jumat: `196`, Sabtu: `194`, Minggu: `992`).
> *(Catatan: Meskipun `CALENDAR_COVERAGE_CAVEAT` telah resmi terangkat, peringatan `OVERFIT_RISK` multi-minggu tetap berlaku secara metodologis hingga akumulasi beberapa siklus akhir pekan tercapai.)*

| Tanggal & Hari WIB | `day_type` | `N` (`fc`/`po`) | `oos_v2` | `ev < 200` (`%`) | Median `events` | `bal` `5H` / `10M` | `unchanged` (`%` comp) |
| :--- | :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| `2026-11-22` (Minggu) | `weekend` | **738** (`278`/`460`) | 0 | 121 (16,4%) | 346,0 | `5,6%` / `10,7%` | 37,9% |
| `2026-11-23` (Senin `<= 12:00`) | `weekend` | **132** (`110`/`22`) | 0 | 22 (16,7%) | 546,5 | `12,9%` / `15,9%` | 29,2% |
| `2026-11-23` (Senin `> 12:00`) | `normal_day` | **88** (`77`/`11`) | 0 | 20 (22,7%) | 323,5 | `4,5%` / `8,0%` | 34,9% |
| `2026-11-24` (Selasa) | `normal_day` | **166** (`162`/`4`) | 0 | 18 (10,8%) | 643,0 | `12,0%` / `11,4%` | 27,2% |
| `2026-11-25` (Rabu) | `normal_day` | **136** (`105`/`31`) | 0 | 6 (4,4%) | 967,0 | `11,0%` / `14,7%` | 18,0% |
| `2026-11-26` (Kamis) | `normal_day` | **155** (`152`/`3`) | 49 | **0 (0,0%)** | 337,0 | `10,3%` / `14,2%` | 20,8% |
| `2026-11-27` (Jumat `< 12:00`) | `normal_day` | **62** (`61`/`1`) | **62** | **0 (0,0%)** | **1.184,0** | **`54,8%` / `58,1%`** | **11,3%** |
| `2026-11-27` (Jumat `>= 12:00`) | `weekend` | **134** (`133`/`1`) | **134** | **0 (0,0%)** | 324,0 | `1,5%` / `3,0%` | 26,9% |
| `2026-11-28` (Sabtu) | `weekend` | **194** (`189`/`5`) | **194** | **0 (0,0%)** | 698,0 | `9,3%` / `7,7%` | 31,2% |
| `2026-11-29` (Minggu `s/d 16:15`) | `weekend` | **254** (`247`/`7`) | **254** | **1 (0,4%)** | 661,5 | `13,4%` / `15,4%` | 30,3% |

- **Verifikasi Batas `12:00–12:01 WIB` pada Senin & Jumat:** **`0` laga** jatuh di sub-menit `12:00:01–12:00:59 WIB`. Ditemukan tepat **`3` laga** di jendela ±30 menit batas (`11:30–12:30 WIB`), semuanya terklasifikasi presisi oleh `classify_day_type_wib`:
  1. `396059663` (`2026-11-23T12:00:00+07:00`, Senin `12:00:00 WIB`, *Japan WE League Women*) -> **`weekend`**
  2. `397370756` (`2026-11-27T11:30:00+07:00`, Jumat `11:30:00 WIB`, *Japan Regional Champions League*) -> **`normal_day`**
  3. `397362941` (`2026-11-27T12:30:00+07:00`, Jumat `12:30:00 WIB`, *India Bangalore Super Division*) -> **`weekend`**
- **Temuan Kontekstual Jadwal Jumat `< 12:00 WIB` (`normal_day`, `n = 62`):** Slot ini didominasi oleh jadwal **Kamis malam Eropa — UEFA Europa League (`18` laga) & UEFA Conference League (`18` laga)** yang berlangsung pada pukul `00:45–03:00 WIB` Jumat dini hari, sehingga menghasilkan median `events_count = 1.184` dan rasio `balanced` tertinggi sepanjang minggu (`54,8%` di `5H`, `58,1%` di `10M`) serta `unchanged` terendah (`11,3%`). Sebaliknya, Jumat `>= 12:00 WIB` (`weekend`, `n = 134`) didominasi liga divisi bawah/regional (`bal_10m = 3,0%`, median `events_count = 324`).
- **Verifikasi Konsistensi `MIN_EVENTS_COUNT = 200`:** Pada seluruh `693` laga True Prospective OOS (`is_oos_vs_v2 = True`), `99,86%` (`692/693`) memiliki `events_count >= 200`; hanya **`1` laga** (`397640970`, *Singapore Championship Div 1*, `ev = 139`) di bawah 200.

#### 4. Audit Integritas Data & Invarian Matematis (Seluruh `N = 2.059`)
| Pemeriksaan Integritas | Hasil | Status |
| :--- | :---: | :---: |
| Duplikasi `const_id` / duplikasi semantik `(home, away, kickoff_ts)` | `0` / `0` | **LOLOS** |
| Duplikasi `odds_snapshots` (`> 3` baris / multi-batch / `is_main_balanced != 1`) | `0` / `0` / `0` | **LOLOS** |
| Nilai `null`/kosong pada seluruh 26 kolom inti (`const_id` s/d `sample_split_era`) | **`0`** | **LOLOS** |
| Pelanggaran urutan kronologis 3-titik ($t_{5h} < t_{1h} < t_{10m}$) & 4-titik ($+t_{30m}$) | `0` / `0` | **LOLOS** |
| Pelanggaran aditivitas $\Delta_{5h\to 1h} + \Delta_{1h\to 10m} = \Delta_{5h\to 10m}$ | `0` | **LOLOS** |
| Pelanggaran invarian probabilitas no-vig ($p_H + p_A = 1$, $0 < p < 1$) | `0` / `0` | **LOLOS** |
| Pelanggaran arah $\Delta p^{\text{novig}} > 0$ pada `giving_drop` (`604`) & `receiving_drop` (`559`) | **`0 / 1.163`** (100% konsisten) | **LOLOS** |
| Pelanggaran aljabar, null tak terduga, & partisi eksaustif `drop_vs_rise` (`cum/seg1/seg2`) | `0` / `0` / `0` | **LOLOS** |
| Median timing capture (`lead_5h` / `lead_1h` / `lead_30m` / `lead_10m`) | `299,33` / `59,47` / `29,50` / `9,53` mnt | **BERSIH** |
| Median jeda segmen (`gap_5h_1h` / `gap_1h_10m` / `gap_5h_10m`) | `239,92` / `49,90` / `289,77` mnt | **BERSIH** |
| Kualitas FT 90' (`avg_goals` / `0-0%`) | **`2,951` gol** / **`5,88%`** (`121/2.059`) | **VALID FT 90'** |

- **Distribusi `ft_provider` (`N = 2.059`):** `1xbet_results` (`1.452`, 70,5%), `flashscore` (`472`, 22,9%), `1xbet_search` (`52`, 2,5%), `espn_original` (`46`, 2,2%), `fotmob` (`21`, 1,0%), `manual_user` (`16`, 0,8%).
- **Anomali Minor Historis (0 Anomali Baru di OOS v2):** Seluruh `3` laga `lead_10m < 0` (`-0,03` s/d `-0,09` mnt), `5` laga `lead_10m > 30` mnt (maks `99,71` mnt), dan `5` laga `main_margin > 13%` (maks `17,36%`) berasal dari batch awal `22–24 Nov 2026`. Pada seluruh `693` laga baru `is_oos_vs_v2`, tercatat **`0` anomali timing maupun margin ekstrem**.

---

### B. Komparasi Profil Populasi 4 Irisan Utama (`Overall` / `Weekend` / `Normal Day` / `OOS v2`) & Pembaruan Konfounding

#### 1. Kualitas Pasar, Likuiditas, & Skor FT 90'
| Metrik Kualitas Pasar | **Overall** (`N=2.059`) | **`weekend`** (`N=1.452`) | **`normal_day`** (`N=607`) | **`oos_vs_v2`** (`N=693`) | `wk_fc` (`n=957`) | `nd_fc` (`n=557`) | `oos_v2_wk` (`n=582`) | `oos_v2_nd` (`n=111`) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `full_complete` (`%`) | 1.514 (73,5%) | 957 (65,9%) | 557 (91,8%) | **677 (97,7%)** | 957 (100%) | 557 (100%) | 569 (97,8%) | 108 (97,3%) |
| `prematch_only` (`%`) | 545 (26,5%) | 495 (34,1%) | 50 (8,2%) | 16 (2,3%) | 0 | 0 | 13 (2,2%) | 3 (2,7%) |
| `events_count` (med / mean) | `407` / `604,2` | `385` / `578,8` | `556` / `665,0` | `543` / `679,3` | **`653`** / `695,8` | `543` / `663,4` | `540,5` / `668,5` | `549` / `735,9` |
| `events_count < 200` (`%`) | 188 (9,13%) | 144 (9,92%) | 44 (7,25%) | **1 (0,14%)** | 47 (4,91%) | 37 (6,64%) | 1 (0,17%) | 0 (0,00%) |
| `balanced` di `PRE_5H` | 201 (9,76%) | 112 (7,71%) | 89 (**14,66%**) | 92 (13,28%) | 107 (11,18%) | 82 (**14,72%**) | 54 (9,28%) | **38 (34,23%)** |
| `balanced` di `PRE_1H` | 205 (9,96%) | 111 (7,64%) | 94 (15,49%) | 94 (13,56%) | — | — | 55 (9,45%) | 39 (35,14%) |
| `balanced` di `PRE_10M` | 262 (12,72%) | 158 (10,88%) | 104 (**17,13%**) | 98 (14,14%) | 136 (14,21%) | 97 (**17,41%**) | 58 (9,97%) | **40 (36,04%)** |
| `margin_pct` main `5H` (med / mean) | `10,33` / `9,39%` | `10,33` / `9,52%` | `9,84` / `9,08%` | `10,19` / `9,12%` | — | — | `10,33` / `9,38%` | `9,30` / `7,75%` |
| `margin_pct` main `10M` (med / mean) | `10,33` / `9,31%` | `10,37` / `9,41%` | `10,33` / `9,06%` | `10,33` / `9,16%` | — | — | `10,37` / `9,41%` | `9,32` / `7,82%` |
| FT `avg_goals` / `0-0%` | `2,951` / `5,88%` | `2,983` / `5,92%` | `2,876` / `5,77%` | `3,019` / `5,77%` | — | — | `3,012` / `5,50%` | `3,054` / `7,21%` |

- **Pembaruan Audit Konfounding (`full_complete` > 1.500):**
  1. Berbeda dari v2 (ketika `weekend_full_complete` hanya `n=388` dari Minggu 22 Nov yang top-heavy sehingga `bal_10m = 20,1%`), setelah masuknya Jumat siang–malam (`bal_10m = 3,0%`), Sabtu (`7,7%`), dan Minggu 29 Nov (`15,4%`), pada kontrol `full_complete` kini **`normal_day` memiliki proporsi `balanced` lebih tinggi (`17,41%` vs `14,21%`)** berkat konsentrasi Liga Europa/Conference League (Jumat dini hari WIB) & Liga Champions (Selasa–Rabu), sementara **`weekend_full_complete` tetap unggul pada median `events_count` (`653` vs `543`)**.
  2. Penyebab `skewed` tetap didominasi murni oleh `margin_pct > 7,0%`: **`89,8%` (`1.669/1.858`)** di `PRE_5H` dan **`87,8%` (`1.577/1.797`)** di `PRE_10M` hanya karena margin (bukan `odds_diff > 0,25`).
  3. Transisi 3-titik (`Overall`, `N = 2.059`): `skewed->skewed->skewed` **1.765** (85,72%), `balanced->balanced->balanced` **163** (7,92%), `skewed->skewed->balanced` **79** (3,84%), `balanced->balanced->skewed` **28** (1,36%), `skewed->balanced->balanced` **14** (0,68%), `balanced->skewed->balanced` **6** (0,29%), `balanced->skewed->skewed` **4** (0,19%).

#### 2. Dinamika Pergerakan (`movement_group`, `main_line_shift_pattern`, & `trajectory_pattern`)
| `movement_group` (Kumulatif `5H->10M`) | **Overall** (`N_c=2.020`) | **`weekend`** (`N_c=1.432`) | **`normal_day`** (`N_c=588`) | **`oos_vs_v2`** (`N_c=683`) | Segmen 1 (`5H->1H`) | Segmen 2 (`1H->10M`) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **`giving_drop`** *(Favorit)* | **604 (29,90%)** | **402 (28,07%)** | **202 (34,35%)** | **208 (30,45%)** | 446 (22,08%) | 424 (20,99%) |
| **`receiving_drop`** *(Underdog)* | **559 (27,67%)** | **381 (26,61%)** | **178 (30,27%)** | **214 (31,33%)** | 404 (20,00%) | 424 (20,99%) |
| `dnb_home_drop` / `dnb_away_drop` | 76 / 79 (7,67%) | 54 / 54 (7,54%) | 22 / 25 (7,99%) | 22 / 32 (7,91%) | 59 / 51 (5,45%) | 60 / 63 (6,09%) |
| `both_drop_*` *(terisolasi)* | **24 (1,19%)** | 16 (1,12%) | 8 (1,36%) | 7 (1,02%) | 10 (0,50%) | 19 (0,94%) |
| `unchanged` + `dnb_unchanged` | **620 (30,69%)** | **485 (33,87%)** | **135 (22,96%)** | **189 (27,67%)** | 1.046 (51,78%) | 966 (47,82%) |
| `both_rose` + `dnb_both_rose` | **58 (2,87%)** | 40 (2,79%) | 18 (3,06%) | 11 (1,61%) | 4 (0,20%) | 64 (3,17%) |

- **Pola Pergeseran `main_balanced_line` (`N = 2.059`):** `no_shift` **1.347** (65,42%), `late_shift_only` **332** (16,12%), `early_shift_only` **274** (13,31%), `shift_rebound_opposite` **71** (3,45%), `two_stage_same_dir` **35** (1,70%).
- **Ketahanan Sinyal Struktural `normal_day` vs `weekend`:**
  1. **`giving_drop` pada `normal_day` konsisten lebih tinggi `+5,5` s/d `+6,3 pp`** di seluruh kontrol: Agregat `34,35%` vs `28,07%` (`+6,28 pp`), kontrol `full_complete` `35,13%` vs `29,62%` (`+5,51 pp`), kontrol `events_count >= 200` `34,92%` vs `28,66%` (`+6,26 pp`). Median penurunan `giving_drop` di `normal_day` juga lebih besar (`0,110` / `5,82%` / `+2,95 pp` no-vig) dibanding `weekend` (`0,090` / `4,66%` / `+2,41 pp`).
  2. **Asimetri Home/Away:** Pada `giving_drop`, Favorit Home mendominasi (`65,9%` Overall: `64,9%` `weekend`, `67,8%` `normal_day`, `69,2%` `oos_vs_v2`). Sebaliknya pada `receiving_drop`, Underdog Away mendominasi (`66,9%` Overall: `65,4%` `weekend`, `70,2%` `normal_day`, `64,5%` `oos_vs_v2`).

| `trajectory_pattern` (`giv + rec`) | **Overall** (`n=1.163`) | `Overall giv` (`604`) | `Overall rec` (`559`) | **`weekend`** (`n=783`) | **`normal_day`** (`n=380`) | **`oos_vs_v2`** (`n=422`) | `% skewed` (`10M`) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **`monotonic_drop`** | **261 (22,4%)** | 138 (22,8%) | 123 (22,0%) | 150 (19,2%) | **111 (29,2%)** | 101 (23,9%) | 74,7% |
| **`late_lineup_drop`** | **488 (42,0%)** | 245 (40,6%) | 243 (43,5%) | **346 (44,2%)** | 142 (37,4%) | 177 (41,9%) | 84,6% |
| **`early_drop_hold`** | **323 (27,8%)** | 167 (27,6%) | 156 (27,9%) | 225 (28,7%) | 98 (25,8%) | 113 (26,8%) | **96,0%** |
| **`early_drop_rebound`** | **91 (7,8%)** | 54 (8,9%) | 37 (6,6%) | 62 (7,9%) | 29 (7,6%) | 31 (7,3%) | 79,1% |

> **Konfirmasi Pola Trayektori 7 Hari:** Dominasi **`monotonic_drop` di `normal_day` (`29,2%` vs `19,2%` di `weekend`, `+10,0 pp`)**, dominasi **`late_lineup_drop` di `weekend` (`44,2%` vs `37,4%`)**, serta karakter **`early_drop_hold` sebagai fenomena pasar `skewed` (`310/323` = `96,0%`)** seluruhnya terkonfirmasi utuh pada dataset 7 hari penuh (termasuk pada kontrol `full_complete`: `monotonic_drop` `28,7%` vs `20,9%`).

---

### C. Distribusi Granularitas Tipis `delta_drop` (Rentang Sempit per `0,02` & `0,03` Poin)

Dengan populasi `giving_drop = 604` dan `receiving_drop = 559` (total `1.163` penurunan satu-sisi non-DNB), seluruh bin sempit kini memiliki kepadatan sampel yang memadai untuk eksplorasi *threshold* dan *optimal narrow range* di Tahap 2 (`quant-modeler`).

#### 1. Kuantil Halus `delta_drop` (`PRE_5H -> PRE_10M`, plus `seg1` & `seg2`)
| Kelompok & Irisan | `n` | `min` | `p10` | `p25` | **`median`** | `mean` | `p75` | `p90` | `max` |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `giving_drop` — **Overall** (`cum`) | 604 | `0,002` | `0,020` | `0,050` | **`0,090`** | `0,122` | `0,170` | `0,269` | `0,650` |
| &nbsp;&nbsp;↳ `weekend` / `normal_day` / `oos_vs_v2` | `402` / `202` / `208` | `0,005`/`0,002`/`0,007` | `0,020`/`0,020`/`0,020` | `0,049`/`0,052`/`0,050` | **`0,090` / `0,110` / `0,080`** | `0,116`/`0,134`/`0,114` | `0,170`/`0,187`/`0,160` | `0,249`/`0,280`/`0,228` | `0,650`/`0,580`/`0,540` |
| `receiving_drop` — **Overall** (`cum`) | 559 | `0,004` | `0,020` | `0,040` | **`0,080`** | `0,107` | `0,150` | `0,220` | `0,640` |
| &nbsp;&nbsp;↳ `weekend` / `normal_day` / `oos_vs_v2` | `381` / `178` / `214` | `0,004`/`0,010`/`0,004` | `0,020`/`0,018`/`0,021` | `0,040`/`0,030`/`0,044` | **`0,080` / `0,085` / `0,094`** | `0,103`/`0,114`/`0,113` | `0,140`/`0,163`/`0,162` | `0,216`/`0,230`/`0,221` | `0,550`/`0,640`/`0,434` |
| Segmen 1 (`5H->1H`): `giving` / `receiving` | `446` / `404` | `0,001` / `0,001` | — | `0,030` / `0,023` | **`0,070` / `0,060`** | — | `0,140` / `0,110` | — | `0,580` / `0,430` |
| Segmen 2 (`1H->10M`): `giving` / `receiving` | `424` / `424` | `0,003` / `0,002` | — | `0,050` / `0,040` | **`0,080` / `0,080`** | — | `0,143` / `0,130` | — | `0,530` / `0,550` |

#### 2. Distribusi Frekuensi Granularitas `0,02` Poin (`cum`: `PRE_5H -> PRE_10M`)
| Rentang `delta_drop` (`0,02`) | `All giv` (`604`) | `All rec` (`559`) | `wk giv` (`402`) | `wk rec` (`381`) | `nd giv` (`202`) | `nd rec` (`178`) | `oos2 giv` (`208`) | `oos2 rec` (`214`) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `[0,00, 0,02)` | 53 (8,8%) | 55 (9,8%) | 34 | 37 | 19 | 18 | 12 | 13 |
| `[0,02, 0,04)` | 63 (10,4%) | **83 (14,8%)** | 43 | 55 | 20 | 28 | 22 | 32 |
| `[0,04, 0,06)` | 62 (10,3%) | 54 (9,7%) | 47 | 40 | 15 | 14 | 29 | 22 |
| **`[0,06, 0,08)`** | **87 (14,4%)** | **71 (12,7%)** | **62** | 48 | **25** | 23 | **35** | 25 |
| `[0,08, 0,10)` | 54 (8,9%) | 44 (7,9%) | 40 | 32 | 14 | 12 | 23 | 16 |
| `[0,10, 0,12)` | 41 (6,8%) | 47 (8,4%) | 24 | 35 | 17 | 12 | 10 | 21 |
| `[0,12, 0,14)` | 33 (5,5%) | 45 (8,1%) | 22 | 31 | 11 | 14 | 12 | 15 |
| `[0,14, 0,16)` | 33 (5,5%) | 32 (5,7%) | 19 | 24 | 14 | 8 | 11 | 14 |
| `[0,16, 0,18)` | 35 (5,8%) | 25 (4,5%) | 24 | 16 | 11 | 9 | 12 | 10 |
| `[0,18, 0,20)` | 24 (4,0%) | 28 (5,0%) | 14 | 17 | 10 | 11 | 6 | 14 |
| `[0,20, 0,22)` | 27 (4,5%) | 16 (2,9%) | 16 | 8 | 11 | 8 | 13 | 8 |
| `[0,22, 0,24)` | 15 (2,5%) | 11 (2,0%) | 12 | 7 | 3 | 4 | 3 | 6 |
| `>= 0,24` | 77 (12,7%) | 48 (8,6%) | 45 | 31 | 32 | 17 | 20 | 18 |

#### 3. Distribusi Frekuensi Granularitas `0,03` Poin (`cum`: `PRE_5H -> PRE_10M`)
| Rentang `delta_drop` (`0,03`) | `All giv` (`604`) | `All rec` (`559`) | `wk giv` (`402`) | `wk rec` (`381`) | `nd giv` (`202`) | `nd rec` (`178`) | `oos2 giv` (`208`) | `oos2 rec` (`214`) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `[0,00, 0,03)` | 90 (14,9%) | **104 (18,6%)** | 56 | 67 | 34 | 37 | 23 | 26 |
| `[0,03, 0,06)` | 88 (14,6%) | 88 (15,7%) | 68 | 65 | 20 | 23 | 40 | 41 |
| **`[0,06, 0,09)`** | **108 (17,9%)** | **96 (17,2%)** | **76** | 66 | 32 | 30 | **47** | 34 |
| `[0,09, 0,12)` | 74 (12,3%) | 66 (11,8%) | 50 | 49 | 24 | 17 | 21 | 28 |
| `[0,12, 0,15)` | 49 (8,1%) | 58 (10,4%) | 32 | 41 | 17 | 17 | 20 | 22 |
| `[0,15, 0,18)` | 52 (8,6%) | 44 (7,9%) | 33 | 30 | 19 | 14 | 15 | 17 |
| `[0,18, 0,21)` | 32 (5,3%) | 37 (6,6%) | 19 | 20 | 13 | 17 | 9 | 18 |
| `[0,21, 0,24)` | 34 (5,6%) | 18 (3,2%) | 23 | 12 | 11 | 6 | 13 | 10 |
| `>= 0,24` | 77 (12,7%) | 48 (8,6%) | 45 | 31 | 32 | 17 | 20 | 18 |

---

### D. Spesifikasi & Profiling Mendalam Variabel Baru Poin 4: Simetri vs Asimetri Naik-Turun Odds (`drop_vs_rise`)

#### 1. Definisi Formal & Dekomposisi Aljabar (Kelengkungan Harmonik $1/O$ vs Perubahan Margin Bandar)
Untuk setiap perspektif waktu $p \in \{\text{cum}\ (5\text{H}\to 10\text{M}),\ \text{seg1}\ (5\text{H}\to 1\text{H}),\ \text{seg2}\ (1\text{H}\to 10\text{M})\}$ pada line *apple-to-apple* identik `ref_handicap_line` ($L_{\text{ref}} \ne 0$), ketika tepat satu sisi mengalami penurunan odds (`movement_group` $\in \{\text{giving\_drop}, \text{receiving\_drop}\}$ sehingga `delta_drop > 0` dan `delta_opp_rise >= 0`):

| Variabel | Rumus Eksak | Deskripsi & Makna Pasar |
| :--- | :--- | :--- |
| `delta_drop` | $O_{\text{start}}(d) - O_{\text{end}}(d) > 0$ | Besaran penurunan poin odds pada sisi yang turun $d$ (contoh `0,05` = 5 poin). |
| `delta_opp_rise` | $O_{\text{end}}(u) - O_{\text{start}}(u) \ge 0$ | Besaran kenaikan poin odds pada sisi lawan $u$. |
| `asymmetry_diff` | $\Delta_{\text{opp\_rise}} - \Delta_{\text{drop}}$ | `> 0`: kenaikan lawan lebih besar; `< 0`: penurunan lebih besar; `≈ 0`: simetris. |
| `asymmetry_ratio` | $\Delta_{\text{opp\_rise}} / \Delta_{\text{drop}}$ | Rasio respons kenaikan lawan per 1 poin penurunan sisi turun (`1,0` = persis simetris). |
| `margin_delta_pp` | $m_{\text{end}}(\%) - m_{\text{start}}(\%)$ | Perubahan overround margin bandar (*percentage points*): `> 0` ekspansi vig, `< 0` kompresi vig. |
| `odds_start_gap_opp_minus_drop` | $O_{\text{start}}(u) - O_{\text{start}}(d)$ | `> 0` bila sisi turun awalnya punya odds lebih pendek (lebih favorit secara odds); `< 0` bila lebih panjang. |
| `expected_opp_rise_iso_margin` | $\left(\frac{1}{O_{d,0}} + \frac{1}{O_{u,0}} - \frac{1}{O_{d,1}}\right)^{-1} - O_{u,0}$ | Kenaikan lawan **teoretis** jika margin bandar tetap konstan ($m_{\text{end}} = m_{\text{start}}$). Secara orde pertama: $\Delta_{\text{opp\_rise}}^{\text{iso}} / \Delta_{\text{drop}} \approx (O_{u,0}/O_{d,0})^2$. |
| `harmonic_asymmetry_diff` | $\Delta_{\text{opp\_rise}}^{\text{iso-margin}} - \Delta_{\text{drop}}$ | Komponen asimetri murni akibat **kelengkungan harmonik $1/O$** ketika $O_{d,0} \ne O_{u,0}$. |
| `margin_driven_asymmetry_diff` | $\Delta_{\text{opp\_rise}} - \Delta_{\text{opp\_rise}}^{\text{iso-margin}}$ | Komponen asimetri murni akibat **perubahan margin bandar** (identitas eksak: `harmonic + margin_driven = asymmetry_diff`). |
| **`drop_rise_pattern`** *(utama `eps = 0,01`; plus sensitivitas `0,005` & `0,02`)* | • **`equal_sym`**: $\|\Delta_{\text{opp\_rise}} - \Delta_{\text{drop}}\| \le \varepsilon$<br>• **`drop_gt_rise`**: $\Delta_{\text{drop}} - \Delta_{\text{opp\_rise}} > \varepsilon$<br>• **`rise_gt_drop`**: $\Delta_{\text{opp\_rise}} - \Delta_{\text{drop}} > \varepsilon$ | Partisi eksaustif 3-kelas (guard floating-point `1e-9` agar batas tepat `0,0100` selalu terklasifikasi deterministik ke `equal_sym`). |

#### 2. Distribusi `drop_rise_pattern` Lintas Perspektif, Peran, Hari, & Sensitivitas `eps`
| Irisan & Perspektif (`eps = 0,01` utama) | `n` | **`equal_sym`** | **`drop_gt_rise`** | **`rise_gt_drop`** | Sensitivitas `eps=0,005` (`eq`/`d>r`/`r>d`) | Sensitivitas `eps=0,02` (`eq`/`d>r`/`r>d`) |
| :--- | ---: | ---: | ---: | ---: | :---: | :---: |
| **Overall — `cum` (`5H->10M`) All** | **1.163** | **591 (50,8%)** | **126 (10,8%)** | **446 (38,3%)** | `25,0%` / `23,3%` / `51,7%` | `63,4%` / `7,4%` / `29,2%` |
| &nbsp;&nbsp;↳ Overall `cum` — `giving_drop` | 604 | 302 (50,0%) | 63 (10,4%) | 239 (39,6%) | `22,8%` / `25,8%` / `51,3%` | `62,4%` / `7,3%` / `30,3%` |
| &nbsp;&nbsp;↳ Overall `cum` — `receiving_drop` | 559 | 289 (51,7%) | 63 (11,3%) | 207 (37,0%) | `27,4%` / `20,6%` / `52,1%` | `64,4%` / `7,5%` / `28,1%` |
| **Overall — `seg1` (`5H->1H`) All** | **850** | **542 (63,8%)** | **65 (7,6%)** | **243 (28,6%)** | `34,2%` / `20,6%` / `45,2%` | `76,2%` / `4,8%` / `18,9%` |
| &nbsp;&nbsp;↳ `seg1` — `giving` / `receiving` | `446`/`404` | `63,7%` / `63,9%` | `7,8%` / `7,4%` | `28,5%` / `28,7%` | — | — |
| **Overall — `seg2` (`1H->10M`) All** | **848** | **385 (45,4%)** | **132 (15,6%)** | **331 (39,0%)** | `19,8%` / `28,3%` / `51,9%` | `59,9%` / `10,8%` / `29,2%` |
| &nbsp;&nbsp;↳ `seg2` — `giving` / `receiving` | `424`/`424` | `43,4%` / `47,4%` | `15,1%` / `16,0%` | `41,5%` / `36,6%` | — | — |
| **`weekend` — `cum` All** (`giv`/`rec`: `402`/`381`) | **783** | **405 (51,7%)** | **77 (9,8%)** | **301 (38,4%)** | `25,8%` / `22,6%` / `51,6%` | `63,9%` / `6,8%` / `29,4%` |
| &nbsp;&nbsp;↳ `weekend` `cum` — `giving` / `receiving` | `402`/`381` | `51,5%` / `52,0%` | `9,5%` / `10,2%` | `39,1%` / `37,8%` | — | — |
| **`normal_day` — `cum` All** (`giv`/`rec`: `202`/`178`) | **380** | **186 (48,9%)** | **49 (12,9%)** | **145 (38,2%)** | `23,4%` / `24,7%` / `51,8%` | `62,4%` / `8,7%` / `28,9%` |
| &nbsp;&nbsp;↳ `normal_day` `cum` — `giving` / `receiving` | `202`/`178` | `47,0%` / `51,1%` | `12,4%` / `13,5%` | `40,6%` / `35,4%` | — | — |
| **`oos_vs_v2` — `cum` All** (`giv`/`rec`: `208`/`214`) | **422** | **212 (50,2%)** | **58 (13,7%)** | **152 (36,0%)** | `22,7%` / `27,3%` / `50,0%` | `64,2%` / `9,0%` / `26,8%` |
| &nbsp;&nbsp;↳ `oos_vs_v2` `cum` — `giving` / `receiving` | `208`/`214` | `53,8%` / `46,7%` | `12,0%` / `15,4%` | `34,1%` / `37,9%` | — | — |

- **Kasus Ekstrem Lawan Dibekukan Total (`delta_opp_rise == 0`):** Sangat langka — hanya **`5` laga (`0,43%`)** di `cum` (`4` `giving_drop`, `1` `receiving_drop`; seluruhnya pasar `skewed`, misalnya *Brunei Super League* `dd=0,10, dr=0,00, dm=+3,72 pp`, *Spain Regional* `dd=0,11, dr=0,00, dm=+3,79 pp`, *Georgia National League 2* `dd=0,14, dr=0,00, dm=+3,69 pp`, *Russia Premier League* `dd=0,089, dr=0,00, dm=+2,72 pp`).

#### 3. Profiling Hubungan Aljabar dengan `margin_delta_pp`, `O_start`, & Paradoks Mikrostruktur `balanced` vs `skewed`
| Kelas (`Overall cum`, `eps = 0,01`) | `n` (`%`) | Med `dd` / `dr` | Med `asym_diff` (`ratio`) | `margin_delta_pp` (med / mean \| `% up` / `% dn`) | Med `O_d0` vs `O_u0` (`% shorter` / `% longer`) | Mean `harmonic_asym` | Mean `margin_driven_asym` |
| :--- | ---: | :---: | :---: | :---: | :---: | ---: | ---: |
| **`equal_sym`** | 591 (50,8%) | `0,050` / `0,050` | `0,000` (`1,000`) | `+0,01` / `+0,02 pp` (`30,8%` / `21,5%`) | `1,850` vs `1,790` (`30,3%` / `62,8%`) | `+0,0012` | `-0,0011` |
| **`drop_gt_rise`** | 126 (10,8%) | `0,140` / `0,086` | `-0,035` (`0,738`) | **`+0,92` / `+1,24 pp` (`77,8%` / `4,0%`)** | `1,965` vs `1,842` (`27,8%` / **`67,5%`**) | `+0,0035` | **`-0,0536`** |
| **`rise_gt_drop`** | 446 (38,3%) | `0,140` / `0,190` | `+0,040` (`1,294`) | `-0,02` / **`-0,42 pp`** (`27,8%` / `43,3%`) | `1,810` vs `1,850` (**`56,3%`** / `36,6%`) | **`+0,0383`** | `+0,0164` |

**Analisis Korelasi (Overall `cum`, `n = 1.163`):**
- `asymmetry_diff` vs `margin_delta_pp`: **Pearson $r = -0,7308$** (Spearman $\rho = -0,4261$) — ekspansi margin kuat mendorong `drop_gt_rise`, kompresi margin mendorong `rise_gt_drop`.
- `asymmetry_diff` vs `margin_driven_asymmetry_diff`: **Pearson $r = +0,7228$**; vs `harmonic_asymmetry_diff`: **Pearson $r = +0,5584$**; vs `odds_start_gap`: **Spearman $\rho = +0,4128$**.
- Korelasi antara komponen harmonik dan komponen margin sangat lemah (**$r = -0,1697$**, hampir ortogonal), membuktikan keduanya merupakan **dua mekanisme independen** yang membentuk `drop_rise_pattern`.

**Cross-Tab Kritis 1 — Paradoks Mikrostruktur `balanced` vs `skewed` (`PRE_10M`, `cum`):**
| Segmen Pasar & Kelas (`PRE_10M`) | `n` | `%` dlm segmen | Med `m_5h -> m_10m` | `margin_delta_pp` (med / mean) | Med `delta_drop` | Mean `harmonic` | Mean `margin_driven` |
| :--- | ---: | ---: | :---: | :---: | ---: | ---: | ---: |
| **`balanced` (`n=173`) — `equal_sym`** | 33 | **19,1%** | `4,73% -> 5,29%` | `+0,01` / `+0,21 pp` | `0,062` | `+0,0097` | `-0,0107` |
| **`balanced` (`n=173`) — `drop_gt_rise`** | **53** | **30,6%** *(5H bal: **39,3%**)* | **`3,11% -> 5,23%`** | **`+1,73` / `+1,47 pp`** | `0,119` | `+0,0183` | **`-0,0641`** |
| **`balanced` (`n=173`) — `rise_gt_drop`** | **87** | **50,3%** | **`6,25% -> 4,73%`** | **`-1,05` / `-1,67 pp`** | `0,102` | `+0,0256` | **`+0,0663`** |
| **`skewed` (`n=990`) — `equal_sym`** | **558** | **56,4%** | `10,50% -> 10,50%` | `+0,01` / `+0,01 pp` | `0,050` | `+0,0007` | `-0,0005` |
| **`skewed` (`n=990`) — `drop_gt_rise`** | 73 | **7,4%** | `9,33% -> 10,45%` | `+0,15` / `+1,07 pp` | `0,155` | `-0,0073` | **`-0,0460`** |
| **`skewed` (`n=990`) — `rise_gt_drop`** | 359 | **36,3%** | `10,50% -> 10,46%` | `-0,01` / `-0,11 pp` | `0,150` | **`+0,0414`** | `+0,0043` |

**Cross-Tab Kritis 2 — Confounding Magnitudo `delta_drop` & `trajectory_pattern` (`Overall cum`, `eps = 0,01`):**
| Strata | `n` | `equal_sym` | `drop_gt_rise` | `rise_gt_drop` |
| :--- | ---: | ---: | ---: | ---: |
| `delta_drop in [0,00, 0,05)` | 312 | **263 (84,3%)** | 10 (3,2%) | 39 (12,5%) |
| `delta_drop in [0,05, 0,08)` | 216 | **148 (68,5%)** | 15 (6,9%) | 53 (24,5%) |
| `delta_drop in [0,08, 0,12)` | 186 | 76 (40,9%) | 29 (15,6%) | **81 (43,5%)** |
| `delta_drop in [0,12, 0,18)` | 203 | 51 (25,1%) | 26 (12,8%) | **126 (62,1%)** |
| `delta_drop >= 0,18` | 246 | 53 (21,5%) | 46 (18,7%) | **147 (59,8%)** |
| `trajectory = monotonic_drop` | 261 | 75 (28,7%) | **46 (17,6%)** | **140 (53,6%)** |
| `trajectory = late_lineup_drop` | 488 | 256 (52,5%) | 54 (11,1%) | 178 (36,5%) |
| `trajectory = early_drop_hold` | 323 | **204 (63,2%)** | 22 (6,8%) | 97 (30,0%) |
| `trajectory = early_drop_rebound` | 91 | **56 (61,5%)** | 4 (4,4%) | 31 (34,1%) |

> **[MANDAT KRITIS BAGI TAHAP 2 (`quant-modeler`) & TAHAP 3 (`backtester-qa`) — ANTI-CONFOUNDING POIN 4]**
> 1. **Jangan evaluasi `drop_rise_pattern` secara naif tanpa kontrol!** Secara empiris `drop_rise_pattern` sangat terkonfounding oleh tiga faktor:
>    - **Tier Pasar (`balanced` vs `skewed`):** `42,1%` (`53/126`) dari seluruh `drop_gt_rise` berasal dari pasar `balanced` (`PRE_10M`), padahal `balanced` hanya `14,9%` dari populasi eligible (**over-representation 2,8x lipat**; proporsi `drop_gt_rise` di `balanced` `30,6%` vs `skewed` `7,4%` = **4,1x**). Ini dipicu kebiasaan 1xBet membuka liga top dengan vig ultra-tipis ~`3,1%` di `PRE_5H` lalu menaikkannya ke ~`5,2%` menjelang kickoff (`dm_med = +1,73 pp`).
>    - **Magnitudo `delta_drop`:** `equal_sym` terkonsentrasi pada penurunan kecil (`dd_med = 0,050`, mencakup `84,3%` pada `< 0,05`), sementara `drop_gt_rise` dan `rise_gt_drop` terkonsentrasi pada penurunan besar (`dd_med = 0,140`).
>    - **Dualisme Mekanisme `rise_gt_drop`:** Pada pasar `balanced`, `rise_gt_drop` didorong **kompresi margin** (`dm_mean = -1,67 pp`, `mdrv_mean = +0,066`), sedangkan pada pasar `skewed`, margin nyaris datar (`dm_med = -0,01 pp`) dan **~90% murni kelengkungan harmonik $1/O$** (`harm_mean = +0,041`).
> 2. **Pengujian Wajib Tahap 2:** Uji performa Poin 4 secara bertingkat: (a) agregat & per peran (`giving_drop` vs `receiving_drop`) pada `cum / seg1 / seg2` dan 3 toleransi (`eps = 0,01 / 0,005 / 0,02`), (b) **terkontrol `balanced` vs `skewed`**, (c) **terkontrol magnitudo `delta_drop`** (misal di dalam `delta_drop >= 0,08` atau `[0,05, 0,12)`), dan (d) **uji dekomposisi murni `margin_delta_pp` (vig naik vs turun vs datar) vs `harmonic_asymmetry_diff` (`O_start` pendek vs panjang)** agar dapat dipastikan apakah *edge* yang muncul (jika ada) berasal dari pola `drop_vs_rise` itu sendiri atau semata-mata proksi margin/tier liga!

---

### E. Skema & Verifikasi Dataset Lokal 1 Minggu Penuh (`pipeline_state/dataset_prematch_fullweek.json`)

- **Lokasi & Ukuran:** `pipeline_state/dataset_prematch_fullweek.json` (**22,16 MB**, `2.059` record dalam `matches[]` + `metadata` lengkap berisi `population_audit`, `benchmark_overlap_audit`, `snapshot_deduplication_audit`, `calendar_coverage`, `timing_and_invariant_audit`, `wib_schedule_and_boundary_audit`, `profiles`, dan `drop_vs_rise_crosstabs`).
- **Field Tambahan Baru dibanding `dataset_prematch_daytype.json` (v2):**
  - Penanda split historis multi-versi: `is_in_v1_426`, `is_in_prev_comparable_420`, `is_in_v2_1366`, `is_in_v2_comparable_1337`, `is_oos_vs_v1`, `is_oos_vs_v1_comparable_420`, `is_oos_vs_v2`, `is_oos_new` (`== is_oos_vs_v2`), `sample_split`, `sample_split_era` (`"v1_in_sample"` | `"v2_oos_expansion"` | `"v3_prospective_oos"`).
  - Objek bersarang `drop_vs_rise: {"cum": {...}, "seg1": {...}, "seg2": {...}}` memuat seluruh variabel Poin 4 (`is_eligible_single_side_drop`, `delta_drop`, `delta_opp_rise`, `asymmetry_diff`, `asymmetry_ratio`, `margin_pct_start/end`, `margin_delta_pp`, `dropped_side_odds_start/end`, `opp_side_odds_start/end`, `odds_start_gap_opp_minus_drop`, `expected_opp_rise_iso_margin`, `harmonic_asymmetry_diff`, `margin_driven_asymmetry_diff`, `drop_rise_pattern`, `drop_rise_pattern_eps005`, `drop_rise_pattern_eps010`, `drop_rise_pattern_eps020`).
  - Field datar (*flat convenience*) di root record untuk akses cepat: `delta_drop`, `delta_opp_rise`, `asymmetry_diff`, `asymmetry_ratio`, `margin_delta_pp` (`margin_delta_{5h_10m,5h_1h,1h_10m,seg1,seg2}_pp`), `expected_opp_rise_iso_margin`, `harmonic_asymmetry_diff`, `margin_driven_asymmetry_diff`, `odds_start_gap_opp_minus_drop`, `drop_rise_pattern` (`_eps005`, `_eps010`, `_eps020`), serta sufiks `_seg1` dan `_seg2` untuk perspektif bertahap.
- **Verifikasi Smoke-Test Kompatibilitas `src.analysis.prematch_drop` (100% Lolos):**
  - `load_trajectory_dataset_from_json` -> **2.059** records OK.
  - `load_dataset_from_json` -> **2.059** records OK.
  - `analyze_prematch_trajectories(..., score_source='external_api')` -> OK (`n_all_3pt=2.059`, `n_comparable_3pt=2.020`, `calendar_coverage_caveat=False`).
  - `compare_day_types_trajectories(..., score_source='external_api')` -> OK (`weekend=1.452`, `normal_day=607`, `calendar_coverage_caveat=False`, `calendar_coverage_caveat_banner=None`).


---

## 11. Spesifikasi Variabel Runtime, Validasi *True Forward OOS* (`v4_forward_oos`), & Kontrak Data Fitur Alert Pre-Match Telegram (`PRE_10M`) (`data-analyst`)

Bagian ini mendokumentasikan ekstraksi inkremental **hemat egress (0 duplikasi)** atas batch **True Forward Out-of-Sample (`v4_forward_oos`, `N = 534` laga baru pasca-pemilihan aturan)** per **`2026-11-30T03:18:11Z`** (`2026-11-30 10:18 WIB`), penggabungan lokal ke **`pipeline_state/dataset_prematch_alert_v4.json`** (**27,60 MB**, total **`2.593` laga `v1+v2+v3+v4`** tanpa menimpa `dataset_prematch_fullweek.json`), verifikasi predikat kanonik eksak dari **4 Aturan Alert Pre-Match Terpilih (`EffWR >= 73%` pada baseline v3)**, audit *zero train-serve skew* pada saat `CheckpointTrackerWorker` menyimpan `PRE_10M`, matriks **overlap (*confluence*) vs konflik arah (`Home` vs `Away`)**, serta spesifikasi skema `public.rule_evaluations`, *silent settlement* `FTSettlementWorker`, dan kontrak payload pesan Telegram.

---

### A. Ekstraksi Inkremental Hemat Egress (`v4_forward_oos`) & Audit Populasi `dataset_prematch_alert_v4.json` (`N = 2.593`)

#### 1. Metodologi Ekstraksi Inkremental (`0` Duplikasi Egress terhadap `2.059` Laga Lama)
1. Membaca `2.059` `const_id` historis (`v1+v2+v3`) dari `pipeline_state/dataset_prematch_fullweek.json` secara lokal (`0` laga hilang di Supabase: `2.059/2.059` tetap hadir).
2. Mengambil proyeksi ringan `SELECT const_id` untuk laga `status = 'finished'` & `score_source = 'external_api'` (`2.607` ID total), sehingga teridentifikasi tepat **`548` kandidat `const_id` baru**.
3. Menarik baris `public.matches` **hanya** untuk `548` `const_id` baru tersebut:
   - `full_complete`: **`515` laga** (`93,98%` dari kandidat baru; `96,44%` dari laga eligible).
   - `prematch_only`: **`19` laga** (`3,47%` dari kandidat baru; `3,56%` dari laga eligible).
   - `partial` (dieksklusi sesuai standar `PREMATCH_ALLOWED_COMPLETENESS`): **`14` laga** (`2,55%`).
   - Total laga baru eligible **`v4_forward_oos`** (`is_oos_vs_v3 = True`): **`534` pertandingan** (`100%` memiliki skor FT 90' non-null).
4. Menarik `public.odds_snapshots` `('PRE_5H', 'PRE_1H', 'PRE_30M', 'PRE_10M')` **hanya** untuk `534` `const_id` baru: tertarik tepat **`6.408` baris** (`PRE_5H = 1.602`, `PRE_1H = 1.602`, `PRE_30M = 1.602`, `PRE_10M = 1.602` -> masing-masing persis `534 × 3` baris; **`0` duplikasi baris, `0` multi-batch, `0` missing checkpoint**).
5. Pemeriksaan kondisi awal tabel `public.rule_evaluations` di Supabase produksi: **`0` baris** (masih bersih/kosong).

#### 2. Ringkasan Populasi 4 Era (`v1` s.d. `v4_forward_oos`)
| Penanda Split (`sample_split_era`) | Flag Boolean Kunci | Total (`N`) | Comparable 3-Pt (`N_comp`) | `weekend` (`N` / `N_comp`) | `normal_day` (`N` / `N_comp`) | `full_complete` / `prematch_only` |
| :--- | :--- | ---: | ---: | ---: | ---: | :---: |
| **`v1_in_sample`** | `is_oos_vs_v1 = False` | **410** (15,8%) | **404** (15,8%) | `410` / `404` | `0` / `0` | `382` / `28` |
| **`v2_oos_expansion`** | `is_oos_vs_v1 = True`, `is_oos_vs_v2 = False` | **956** (36,9%) | **933** (36,6%) | `460` / `455` | `496` / `478` | `455` / `501` |
| **`v3_prospective_oos`** | `is_oos_vs_v2 = True`, `is_oos_vs_v3 = False` | **693** (26,7%) | **683** (26,8%) | `582` / `573` | `111` / `110` | `677` / `16` |
| *Subtotal Fullweek (`v1..v3`)* | `is_in_v3_2059 = True` | *2.059* (79,4%) | *2.020* (79,2%) | *1.452 / 1.432* | *607 / 588* | *1.514 / 545* |
| **`v4_forward_oos` *(BARU — True Forward OOS)*** | **`is_oos_vs_v3 = True`** | **534** (20,6%) | **530** (20,8%) | **`534` / `530`** | `0` / `0` | **`515` / `19`** (`96,4%` fc!) |
| **Total Gabungan (`dataset_prematch_alert_v4.json`)** | `v1 + v2 + v3 + v4` | **2.593** (100%) | **2.550** (98,34%) | **1.986 / 1.962** (76,6%) | **607 / 588** (23,4%) | **2.029 / 564** |

#### 3. Profil Kualitas Data & Jadwal `v4_forward_oos` (`N = 534`)
- **Rentang Kickoff WIB:** `2026-11-29T16:30:00+07:00` (Minggu sore) s.d. `2026-11-30T06:30:00+07:00` (Senin pagi `<= 12:00 WIB`) — **100% berada pada rezim `day_type == 'weekend'`** (`0` laga di jendela batas `11:30–12:30 WIB`):
  - `2026-11-29` (Minggu `>= 16:30 WIB`): **`446` laga** (`428` `full_complete`, `18` `prematch_only`; median `events_count = 388,0`; `PRE_10M balanced = 49` [`11,0%`]).
  - `2026-11-30` (Senin `00:00–06:30 WIB`): **`88` laga** (`87` `full_complete`, `1` `prematch_only`; median `events_count = 942,5`; `PRE_10M balanced = 21` [`23,9%`], didominasi jadwal Minggu malam Eropa & Amerika Latin).
- **Kepatuhan `MIN_EVENTS_COUNT = 200`:** **`100,00%` (`534 / 534` laga)** memiliki `events_count >= 200` (`min = 200`, `median = 481,5`, `mean = 632,1`, **`0` laga `< 200`**).
- **Kualitas Pencocokan 3-Titik & Timing Capture:**
  - `exact_same_main_line_all_3`: `380` (`71,16%`), `main_shifted_but_L5h_in_all_3`: `139` (`26,03%`), `main_shifted_other_3pt_overlap_line`: `11` (`2,06%`), `no_3pt_overlap_shifted_far`: `4` (`0,75%`) -> **`530 / 534` (`99,25%`) comparable 3-titik**.
  - Akurasi waktu tangkap `CheckpointTrackerWorker`: `lead_5h` med `299,30` mnt (`[297,95, 299,91]`), `lead_1h` med `59,29` mnt (`[57,99, 59,91]`), `lead_30m` med `29,48` mnt (`[27,94, 29,93]`), **`lead_10m` med `9,51` mnt (`[8,62, 9,92]`, `0` keterlambatan!)**.
- **Distribusi FT 90' (`external_api`):** `1xbet_results = 375` (`70,2%`), `flashscore = 153` (`28,7%`), `fotmob = 4` (`0,7%`), `1xbet_search = 2` (`0,4%`); rata-rata gol **`2,787` gol/laga**, skor `0-0` = `43/534` (`8,05%`).

---

### B. Definisi Predikat Kanonik Eksak & Performa *True Forward OOS* (`v4_forward_oos`) 4 Aturan Alert Terpilih

Seluruh aturan dievaluasi secara eksklusif pada checkpoint **`PRE_10M`** untuk pertandingan yang memenuhi **`is_comparable_3pt == True`** (`ref_handicap_line is not None` melintasi `PRE_5H`, `PRE_1H`, `PRE_10M`), dengan arah **`FOLLOW`** pada sisi yang mengalami penurunan odds (`predicted_side`), pada line referensi **`line_at_trigger = ref_handicap_line`** (perspektif Home) dan harga eksekusi **`odds_at_trigger = odds_{predicted_side}_10m`**, menggunakan konstanta toleransi floating-point kanonik **`EPSILON = 1e-9`**.

#### 1. Tabel Spesifikasi Formal 4 Aturan Terpilih
| Kode Aturan (`rule_name`) | Label Tier Produk | Cakupan Hari (`day_type`) | Perspektif Segmen | Predikat Boolean Kanonik Eksak (`src/analysis/prematch_drop.py`) | Resolver `predicted_side` |
| :--- | :--- | :---: | :---: | :--- | :--- |
| **`V3_OVR_E5`** *(Rule #1)* | `⭐ UTAMA` | `overall` *(Semua Hari)* | **Segmen 2** (`PRE_1H -> PRE_10M`) | `is_comparable_3pt` **AND** `movement_group_1h_10m == 'receiving_drop'` **AND** `drop_vs_rise['seg2']['drop_rise_pattern'] == 'rise_gt_drop'` *(`asymmetry_diff_seg2 > 0.01 + 1e-9`)* **AND** `delta_1h_10m_{side} > 0.15 + 1e-9` | `dropped_side_1h_10m` *(`'home'` jika `L_ref > 0`, `'away'` jika `L_ref < 0`)* |
| **`V3_WK_E1`** *(Rule #2)* | `⭐ UTAMA` | `weekend` *(Jum 12:00 – Sen 12:00 WIB)* | **Segmen 1** (`PRE_5H -> PRE_1H`) | `is_comparable_3pt` **AND** `day_type == 'weekend'` **AND** `movement_group_5h_1h == 'receiving_drop'` **AND** `0.12 - 1e-9 <= delta_5h_1h_{side} <= 0.18 + 1e-9` | `dropped_side_5h_1h` *(`'home'` jika `L_ref > 0`, `'away'` jika `L_ref < 0`)* |
| **`V3_WK_E2`** *(Rule #3)* | `⭐ UTAMA` | `weekend` *(Jum 12:00 – Sen 12:00 WIB)* | **Segmen 2** (`PRE_1H -> PRE_10M`) | `is_comparable_3pt` **AND** `day_type == 'weekend'` **AND** `movement_group_1h_10m == 'giving_drop'` **AND** **`abs(main_line_shift_1h_10m) > 1e-9`** **AND** `0.12 + 1e-9 < delta_1h_10m_{side} <= 0.18 + 1e-9` | `dropped_side_1h_10m` *(`'home'` jika `L_ref < 0`, `'away'` jika `L_ref > 0`)* |
| **`SNIPER_TB02_TB01`** *(Rule #4 — Klaster A)* | `🔥 SNIPER >=80% [EXPERIMENTAL - LOW SAMPLE]` | `overall` *(Semua Hari)* | **Kumulatif** (`PRE_5H -> PRE_10M`) | `is_comparable_3pt` **AND** `movement_group in ('giving_drop', 'receiving_drop')` **AND** `dropped_side == 'home'` **AND** `drop_vs_rise['cum']['delta_opp_rise'] > 0.18 + 1e-9` **AND** **`(pre_10m_main_balance_label == 'balanced' OR drop_vs_rise['cum']['margin_delta_pp'] < -0.50 - 1e-9)`** | Selalu `'home'` *(baik `giving_drop` maupun `receiving_drop`, non-DNB, non-`both_drop`)* |

#### 2. Dua Penjernihan Definisi Kanonik (Diverifikasi 100% terhadap Kode & Benchmark)
1. **Definisi Eksak `shifted` pada Rule #3 (`V3_WK_E2`):**
   - Sesuai implementasi kanonik `src/analysis/prematch_drop.py` baris `5336–5339` (`V3_WK_E2_follow_seg2_giv_shifted_012_018`) dan baris `5967` (`segment2_1h_10m`), syarat `shifted` untuk aturan Segmen 2 adalah **`abs(main_line_shift_1h_10m) > EPSILON`**, yaitu **`L_main(10M) != L_main(1H)`** (pergeseran `main_balanced_line` yang terjadi tepat pada Segmen 2 pasca-lineup), **bukan** `abs(main_line_shift_5h_10m) > EPSILON` (`L_main(10M) != L_main(5H)`).
   - Verifikasi angka pada `v1..v3`: `abs(main_line_shift_1h_10m) > 1e-9` mereproduksi **persis 100%** angka laporan Tahap 2 & 3 (`N = 36(34)`, `EffWR = 73,53%`, `ROI = +27,90%`), dan pada gabungan `v1..v4` mengungguli versi `shift_5h_10m` secara konsisten (`71,74% / +24,99%` vs `69,05% / +19,24%`).
2. **Definisi Eksak Union Klaster A (`TB#02 OR TB#01`) pada Rule #4 (`SNIPER_TB02_TB01`):**
   - Sub-aturan `TB#02` menggunakan label keseimbangan main line **`pre_10m_main_balance_label == 'balanced'`** (mereproduksi persis `N = 23(23)`, `EffWR = 84,78%`, `ROI = +48,17%` pada `v1..v3`), sedangkan sub-aturan `TB#01` menggunakan kompresi overround kumulatif **`drop_vs_rise['cum']['margin_delta_pp'] < -0.50 - 1e-9`** (mereproduksi persis `N = 21(20)`, `EffWR = 87,50%`, `ROI = +52,53%` pada `v1..v3`).
   - Pada seluruh `v1..v4` (`N = 2.593`), `TB#02` memicu `26` laga dan `TB#01` memicu `23` laga dengan **irisan `16` laga** (`TB#02 only = 10`, `TB#01 only = 7`), sehingga penggabungan menjadi satu aturan **Union Klaster A (`SNIPER_TB02_TB01`)** menghasilkan **`33` sinyal (`32` decided)** tanpa menduplikasi taruhan pada 16 laga irisan. Sub-varian yang aktif wajib dicatat di `analysis_factors.sub_triggers` (`["TB#02"]`, `["TB#01"]`, atau `["TB#02", "TB#01"]`), dan seluruh sinyal Rule #4 **wajib menyertakan label `[EXPERIMENTAL - LOW SAMPLE]`**.

#### 3. Hasil Evaluasi Lintas Era (`v1+v2` vs `v3` vs `v4_forward_oos` True Forward OOS vs `ALL v1..v4`)
| Aturan (`rule_name`) | `v1+v2` (`1.366`) | `v3` OOS (`693`) | Baseline `v1..v3` (`2.059`) | **`v4_forward_oos` (`534`)** | **Total `v1..v4` (`2.593`)** | Median `odds_10m` (`[min, max]`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **#1 `V3_OVR_E5`** | `24(24)` \| `70,83%` \| `+18,45%` | `12(12)` \| `83,33%` \| `+42,07%` | `36(36)` \| **`75,00%`** \| **`+26,32%`** | **`12(12)` \| `58,33%` \| `+5,71%` (`+0,69u`)** | **`48(48)` \| `70,83%` \| `+21,17%` (`+10,16u`)** | `1,630` (`[1,420, 1,805]`) |
| **#2 `V3_WK_E1`** | `16(15)` \| `80,00%` \| `+35,61%` | `17(15)` \| `66,67%` \| `+12,62%` | `33(30)` \| **`73,33%`** \| **`+23,77%`** | `13(12)` \| `33,33%` \| `-28,04%` (`-3,65u`) | **`46(42)` \| `61,90%` \| `+9,13%` (`+4,20u`)** | `1,694` (`[1,490, 1,940]`) |
| **#3 `V3_WK_E2`** | `20(19)` \| `68,42%` \| `+20,24%` | `16(15)` \| `80,00%` \| `+37,46%` | `36(34)` \| **`73,53%`** \| **`+27,90%`** | **`12(12)` \| `66,67%` \| `+16,28%` (`+1,95u`)** | **`48(46)` \| `71,74%` \| `+24,99%` (`+12,00u`)** | `1,663` (`[1,560, 1,952]`) |
| **#4 `SNIPER_TB02_TB01`** *(Union)* | `20(20)` \| `82,50%` \| `+44,01%` | `10(9)` \| `88,89%` \| `+51,96%` | `30(29)` \| **`84,48%`** \| **`+46,66%`** | **`3(3)` \| `66,67%` \| `+22,17%` (`+0,67u`)** | **`33(32)` \| `82,81%` \| `+44,44%` (`+14,66u`)** | `1,697` (`[1,450, 1,910]`) |
| &nbsp;&nbsp;↳ Sub `TB#02` (`pre10m_bal`) | `16(16)` \| `78,12%` \| `+37,52%` | `7(7)` \| `100,0%` \| `+72,51%` | `23(23)` \| `84,78%` \| `+48,17%` | `3(3)` \| `66,67%` \| `+22,17%` (`+0,67u`) | `26(26)` \| **`82,69%`** \| `+45,17%` (`+11,74u`) | — |
| &nbsp;&nbsp;↳ Sub `TB#01` (`vig_dn<-0.50`) | `17(17)` \| `91,18%` \| `+59,75%` | `4(3)` \| `66,67%` \| `+21,85%` | `21(20)` \| `87,50%` \| `+52,53%` | **`2(2)` \| `100,0%` \| `+83,25%` (`+1,67u`)** | `23(22)` \| **`88,64%`** \| `+55,20%` (`+12,70u`) | — |
| **Portofolio Laga Unik Non-Konflik** | — | — | `125(119)` \| **`76,05%`** \| **`+29,97%`** (`+37,46u`) | `38(37)` \| `54,05%` \| `-0,29%` (`-0,11u`) | **`163(156)` \| `70,83%` \| `+22,91%` (`+37,35u`)** | — |

> **Catatan Kejujuran Statistik Forward OOS (`v4_forward_oos`):** Tiga dari empat aturan (**Rule #1 `+5,71%`**, **Rule #3 `+16,28%`**, dan **Rule #4 `+22,17%` [`TB#01` `+83,25%`]**) langsung mencetak ROI positif pada batch *True Forward OOS* `v4`, sedangkan **Rule #2 (`V3_WK_E1`)** mengalami varians negatif jangka pendek pada `N = 13` sampel Minggu malam (`33,33% EffWR`, `-28,04% ROI`; sebagian disumbang oleh laga konflik *whipsaw* `Brito vs Vinhais`). Secara gabungan `v1..v4` (`N = 2.593`), keempat aturan tetap mempertahankan ekspektasi positif (`+9,13%` s.d. `+44,44%` ROI; portofolio non-konflik `163` laga: **`70,83% EffWR`**, **`+22,91% ROI`**, **`+37,35u`**).

---

### C. Arsitektur Evaluasi Runtime Real-Time `PRE_10M` & Jaminan *Zero Train-Serve Skew*

1. **Titik Pemicu Tunggal (*Single Trigger Hook*):**
   - Evaluasi aturan alert dijalankan di dalam `CheckpointTrackerWorker._process_single_prematch` **tepat sesaat setelah `capture_checkpoint_snapshot(..., checkpoint_tag="PRE_10M", phase="pre_match")` mengembalikan `saved == True`** dan `state.mark_checkpoint_completed("PRE_10M")` dipanggil (masih di dalam perlindungan `async with self._get_match_lock(const_id)`).
   - **Tidak ada** pengiriman alert pada `PRE_5H`, `PRE_1H`, `PRE_30M`, fase `live`, maupun saat `FTSettlementWorker` menyelesaikan skor akhir.
2. **Syarat Ketersediaan Snapshot 3-Titik & Penanganan Laga Parsial:**
   - Sebelum mengambil snapshot dari DB, periksa di memori apakah `{"PRE_5H", "PRE_1H", "PRE_10M"}.issubset(set(state.completed_checkpoints))`.
   - Jika salah satu dari `PRE_5H` atau `PRE_1H` berstatus `cancelled`/absen (mis. laga terlambat didaftarkan atau pasar terkunci saat `PRE_1H`), evaluator **wajib melakukan *graceful skip*** (`0` query DB tambahan, `0` sinyal) karena `ref_handicap_line` 3-titik tidak terdefinisi. (`PRE_30M` ditarik bila tersedia untuk informasi diagnostik, tetapi ketiadaan `PRE_30M` **tidak** membatalkan evaluasi 3-titik).
3. **Kewajiban Menggunakan Builder 3-Titik Kanonik (`build_trajectory_match_record`) — Bukti Empiris:**
   - Pengujian pada `2.593` laga membuktikan terdapat **`8` pertandingan** di mana `ref_handicap_line` 2-titik (`PRE_5H, PRE_10M`) **berbeda** dari `ref_handicap_line` 3-titik (`PRE_5H, PRE_1H, PRE_10M`) akibat pergeseran sementara di `PRE_1H`.
   - Oleh karena itu, seluruh 4 aturan (termasuk Rule #4 yang predikatnya kumulatif `5H -> 10M`) **wajib dievaluasi dari satu objek record 3-titik tunggal** hasil pemanggilan `deduplicate_snapshot_rows(...)` -> `build_trajectory_match_record(match, pre_5h_rows, pre_1h_rows, pre_10m_rows, pre_30m_rows)`.
   - **Verifikasi Kausalitas (*Zero Train-Serve Skew*):** Telah diuji pada objek `match` berstatus `'scheduled'` dengan `final_score_home = None`, `final_score_away = None`, dan `score_source = None` — menghasilkan **`0` perbedaan (*zero mismatch*)** pada seluruh 28 atribut fitur pre-match terhadap record offline pasca-FT.
4. **Konteks `ref_handicap_line` vs `pre_10m_main_line` bagi User Telegram:**
   - Pada `75,8%–93,8%` sinyal yang terpicu di keempat aturan, kategori pencocokannya adalah `main_shifted_but_L5h_in_all_3` (artinya pada `PRE_10M`, `main_balanced_line` sudah bergeser `0,25–0,50` bola, namun `ref_handicap_line` **100% masih tersedia aktif dan tidak diblokir** di dalam jendela 3 baris `PRE_10M`).
   - Pesan Telegram **wajib menampilkan keduanya**: (a) **Line & Odds Eksekusi Sinyal** (`ref_handicap_line` dari perspektif tim terpilih + `odds_10m` pada line tersebut), dan (b) **Info Konteks Main Line `PRE_10M`** (`pre_10m_main_line` beserta `main_line_path` `5H -> 1H -> 10M`).
5. **Anggaran Egress Runtime:**
   - Saat `PRE_10M` tercapai: hanya **1 query terindeks** `list_odds_snapshots(checkpoint_tags=['PRE_5H','PRE_1H','PRE_30M','PRE_10M'], const_ids=[const_id])` (maksimal `12` baris ≈ `2 KB` per pertandingan, hanya sekali seumur hidup laga).
   - Penyimpanan ke `public.rule_evaluations` memakai `Prefer: return=minimal` (`0 byte` response egress).

---

### D. Analisis Frekuensi Harian, Matriks Overlap (*Confluence*), & Resolusi Konflik Arah (`Home` vs `Away`)

#### 1. Volume Sinyal Harian Lintas Kalender WIB (`N = 2.593`, `166` Laga Unik Terpicu = `6,40%`)
- **Hari Kerja (`normal_day`, hanya Rule #1 & Rule #4 yang aktif):** `4` hingga `8` pertandingan per hari (`2,4%–4,5%` dari total laga harian; rata-rata **~`5–6` alert/hari**).
- **Akhir Pekan (`weekend`, seluruh 4 aturan aktif):** `13` hingga `18` pertandingan pada Jumat/Sabtu (`6,7%–9,2%`), dan **`50–52` pertandingan** pada puncak hari Minggu penuh (`~700+` laga global, `7,0%–7,1%` dari populasi).

#### 2. Matriks Kompatibilitas Aljabar & Frekuensi Empiris Pasangan Aturan (`N = 2.593`)
| Pasangan Aturan | Hubungan Aljabar pada `ref_handicap_line` ($L_{\text{ref}} \ne 0$) yang Sama | Empiris Searah (*Confluence*) | Empiris Berlawanan (*Conflict*) | Performa Empiris pada `v1..v4` |
| :--- | :--- | :---: | :---: | :--- |
| **#1 `V3_OVR_E5` + #3 `V3_WK_E2`** | **MUSTAHIL OVERLAP (`0%`):** Pada Segmen 2, `movement_group_1h_10m` tidak mungkin bernilai `'receiving_drop'` sekaligus `'giving_drop'`. | `0` | `0` | — |
| **#1 `V3_OVR_E5` + #2 `V3_WK_E1`** | **PASTI SEARAH (`100%`):** Pada $L_{\text{ref}}$ tetap, hanya ada satu sisi `receiving_handicap`; mustahil konflik arah. | `0` | `0` | — *(jarang karena butuh drop `>=0,12` di Seg1 + `>0,15` lagi di Seg2)* |
| **#1 `V3_OVR_E5` + #4 `SNIPER`** | Searah `'home'` bila $L_{\text{ref}} > 0$ (Home Underdog). Secara aljabar teoretis ekstrem bisa konflik bila $L_{\text{ref}} < 0$ (Home drop masif di Seg1 lalu rebound sebagian di Seg2). | **`4` laga** (`'home'`) | `0` | **`4W / 0L` (`100,00% EffWR`, `+2,85u`, ROI `+71,25%`)** |
| **#2 `V3_WK_E1` + #4 `SNIPER`** | Searah `'home'` bila $L_{\text{ref}} > 0$. Secara aljabar teoretis bisa konflik bila $L_{\text{ref}} < 0$ (Away drop di Seg1 lalu dibalikkan drop masif Home di Seg2). | **`2` laga** (`'home'`) | `0` | **`2W / 0L` (`100,00% EffWR`, `+1,39u`, ROI `+69,35%`)** |
| **#3 `V3_WK_E2` + #4 `SNIPER`** | Searah `'home'` bila $L_{\text{ref}} < 0$ (Home Favorit). Secara aljabar teoretis bisa konflik bila $L_{\text{ref}} > 0$. | `0` | `0` | — |
| **#2 `V3_WK_E1` + #3 `V3_WK_E2`** | **PASTI KONFLIK ARAH (`Home` vs `Away` `100%`):** Sisi `receiving_handicap` (Seg1) dan sisi `giving_handicap` (Seg2) pada $L_{\text{ref}} \ne 0$ selalu berlawanan! | `0` | **`3` laga** (`home` vs `away`) | **Whipsaw `shift_rebound_opposite`** (`Katowice 0-1 Lech`, `Dandy Town 1-1 Somerset`, `Brito 2-0 Vinhais`) |

#### 3. Anatomi Mikrostruktur 3 Kasus Konflik `V3_WK_E1` vs `V3_WK_E2` & Aturan Resolusinya
Ketiga kasus konflik (`388675082`, `397354294`, `397376514`) memiliki anatomi identik **`main_line_shift_pattern == 'shift_rebound_opposite'`**: pada `PRE_5H -> PRE_1H` odds Underdog turun `0,12–0,18` poin (menggeser main line `+0,25`), namun setelah *lineup* resmi keluar pada `PRE_1H -> PRE_10M`, pasar **membatalkan 100% pergerakan awal** (odds Favorit turun balik `0,14–0,17` poin dan main line kembali persis ke posisi `PRE_5H`: contoh `Brito vs Vinhais` Home `1,75 -> 1,94 -> 1,77`, Away `1,909 -> 1,73 -> 1,89`, main path `-1,50 -> -1,25 -> -1,50`).

**Kontrak Kebijakan Deduplikasi & Resolusi Konflik per Pertandingan (`1 const_id` pada `PRE_10M`):**
1. **Pencatatan Audit DB (`public.rule_evaluations`):** Setiap aturan yang memenuhi predikat tetap disimpan sebagai **1 baris terpisah per `(const_id, rule_name)`** (sehingga `166` laga menghasilkan `175` baris evaluasi) agar akurasi murni tiap aturan tetap teraudit secara objektif oleh `FTSettlementWorker`.
2. ** Kebijakan Pengiriman Pesan Telegram (`Maksimal 1 Pesan per Pertandingan`):**
   - **Single Trigger (`157/166` laga = `94,58%`):** Kirim **1 pesan Telegram** sesuai tier aturan pemicu.
   - **Same-Side Confluence (`6/166` laga = `3,61%`, semua `predicted_side` identik):** **Gabungkan ke dalam 1 pesan Telegram tunggal** dengan header konfluensi (`✨ DOUBLE CONFLUENCE`) yang mencantumkan seluruh aturan searah yang aktif (mencegah duplikasi notifikasi pada laga yang sama; historis `6/6` menang `100%`).
   - **Opposite-Side Conflict (`3/166` laga = `1,81%`, terdapat `home` sekaligus `away` di antara aturan yang terpicu):** **SUPRESI / JANGAN KIRIM pesan Telegram (`telegram_sent = false`, `conflict_suppressed = true`)**! Secara ekonomi, sinyal whipsaw yang kembali ke titik nol hanya membebankan *overround* ganda bila dieksekusi dan membingungkan pengguna bila dikirim berlawanan arah.

---

### E. Kontrak Skema `public.rule_evaluations`, *Silent Settlement*, Konfigurasi `.env`, & Payload Telegram

#### 1. Pemetaan Kolom Tabel `public.rule_evaluations` (100% Kompatibel `src/db/schema.sql` Tanpa Migrasi DDL)
| Kolom `public.rule_evaluations` | Tipe SQL | Nilai Kontrak saat Trigger `PRE_10M` | Pembaruan saat *Silent Settlement* (`FTSettlementWorker`) |
| :--- | :--- | :--- | :--- |
| `const_id` | `BIGINT NOT NULL` | `match['const_id']` | *(Tetap)* |
| `rule_name` | `TEXT NOT NULL` | Salah satu dari `'V3_OVR_E5'`, `'V3_WK_E1'`, `'V3_WK_E2'`, `'SNIPER_TB02_TB01'` | *(Tetap)* |
| `rule_version` | `TEXT NOT NULL` | `'4.0.0'` | *(Tetap)* |
| `triggered_checkpoint` | `TEXT NOT NULL` | `'PRE_10M'` | *(Tetap)* |
| `predicted_side` | `TEXT NOT NULL` | `'home'` atau `'away'` | *(Tetap)* |
| **`line_at_trigger`** | `NUMERIC(5,2)` | **WAJIB perspektif HOME (`ref_handicap_line`)** agar kompatibel langsung dengan `settle_asian_handicap_outcome(predicted_side, line_at_trigger_home, sh, sa)`! | *(Tetap)* |
| `odds_at_trigger` | `NUMERIC(8,4)` | `odds_{predicted_side}_10m` pada `ref_handicap_line` | *(Tetap)* |
| `outcome` | `TEXT NOT NULL` | `'pending'` | Diperbarui ke `'win'` \| `'half_win'` \| `'push'` \| `'half_lose'` \| `'lose'` **HANYA jika `score_source == 'external_api'`**; tetap `'pending'` jika `'1xbet_fallback'`! |
| `analysis_factors` | `JSONB` | Objek metadata lengkap sinyal & status Telegram (lihat struktur di bawah) | Diperkaya secara *in-place* dengan `settled_at`, `final_score_home`, `final_score_away`, `ft_provider`, `pnl_units` (`0` notifikasi Telegram!) |
| `evaluated_at` | `TIMESTAMPTZ` | Timestamp UTC evaluasi `PRE_10M` | *(Tetap)* |

#### 2. Struktur Kontrak JSONB `analysis_factors`
```json
{
  "tier_code": "MAIN_STAR | SNIPER_80_EXPERIMENTAL",
  "tier_label": "⭐ UTAMA | 🔥 SNIPER >=80% [EXPERIMENTAL - LOW SAMPLE]",
  "experimental_low_sample": false,
  "signal_class": "EXPLORATORY_GRID_RANGE | EXPLORATORY_DATA_MINED",
  "sub_triggers": ["TB#02", "TB#01"],
  "segment_evaluated": "5h_1h | 1h_10m | 5h_10m",
  "movement_role": "receiving_drop | giving_drop",
  "day_type": "weekend | normal_day",
  "kickoff_wib": "2026-11-29T20:00:00+07:00",
  "picked_team_name": "Randers",
  "opponent_team_name": "Horsens",
  "picked_side_handicap": -0.25,
  "ref_handicap_line_home": -0.25,
  "line_match_category_3pt": "exact_same_main_line_all_3",
  "pre_10m_main_line_home": -0.25,
  "pre_10m_main_balance_label": "balanced",
  "main_line_path": "-0.25 -> -0.25 -> -0.25",
  "main_line_shift_1h_10m": 0.0,
  "odds_trajectory_picked": {"5h": 1.89, "1h": 1.83, "30m": 1.83, "10m": 1.835},
  "odds_trajectory_opp": {"5h": 1.76, "1h": 1.82, "30m": 1.98, "10m": 1.99},
  "delta_drop_trigger": 0.055,
  "delta_opp_rise_trigger": 0.23,
  "asymmetry_diff_trigger": 0.175,
  "drop_rise_pattern_trigger": "rise_gt_drop",
  "margin_pct_5h": 9.73,
  "margin_pct_1h": 9.59,
  "margin_pct_10m": 4.75,
  "margin_delta_pp_cum": -4.98,
  "events_count": 1142,
  "is_confluence": false,
  "confluence_rules": ["SNIPER_TB02_TB01"],
  "conflict_suppressed": false,
  "conflict_with_rules": [],
  "telegram_sent": true,
  "telegram_message_id": 1042,
  "telegram_chat_id": "-1001234567890",
  "telegram_sent_at": "2026-11-29T12:50:31Z",
  "telegram_error": null
}
```

#### 3. Kontrak Idempotensi & *Silent Settlement* Hemat Egress
1. **Idempotensi Anti-Duplikasi di `matches.tracking_state`:**
   - Saat `PRE_10M` selesai dievaluasi, simpan ke `matches.tracking_state` (sekaligus ter-cache di RAM `CachedDatabaseRepository`):
     - `"prematch_alert_evaluated": true`
     - `"prematch_alert_rules": ["..."]` (kosong `[]` pada `93,6%` laga yang tidak memicu sinyal!)
     - `"prematch_telegram_sent": true | false`
   - Jika karena alasan apa pun evaluasi terpanggil ulang untuk `const_id` yang sudah memiliki `tracking_state["prematch_alert_evaluated"] == True`, batalkan seketika dari RAM (`0` query DB, `0` kirim ulang Telegram).
2. ***Silent Settlement* pada `FTSettlementWorker.settle_awaiting_matches`:**
   - Hanya untuk pertandingan yang baru diselesaikan dengan **`score_source == 'external_api'`** **DAN** memiliki `tracking_state.get("prematch_alert_rules")` non-kosong (atau fallback query terindeks `const_id IN (...)` khusus batch laga yang baru selesai, sehingga **`0 byte` egress ekstra** untuk laga tanpa sinyal):
     - Ambil baris `public.rule_evaluations` dengan `const_id = cid` dan `outcome = 'pending'`.
     - Hitung `outcome = settle_asian_handicap_outcome(row['predicted_side'], float(row['line_at_trigger']), final_h, final_a)` dan `pnl_units = round(compute_flat_stake_pnl(outcome, float(row['odds_at_trigger'])), 4)`.
     - Update baris `public.rule_evaluations` (`outcome`, `analysis_factors`) menggunakan `PATCH` dengan `Prefer: return=minimal` (`0 byte` response egress, **TANPA mengirim pesan Telegram kedua**).
   - Jika `score_source == '1xbet_fallback'` (skor M50 tidak terverifikasi), **jangan ubah `outcome`** (biarkan `'pending'` dengan `analysis_factors.settlement_deferred = 'awaiting_verified_external_api_ft'`) agar statistik akurasi DB bebas 100% dari *M50 Truncation Bias*.

#### 4. Kontrak Variabel Konfigurasi `.env` (`AppConfig`) & Struktur Payload Pesan Telegram
- **Variabel `.env` Baru (Opsional / Non-Blocking):**
  - `TELEGRAM_BOT_TOKEN`: Token Bot API Telegram (`https://api.telegram.org/bot<TOKEN>/sendMessage`).
  - `TELEGRAM_CHAT_ID`: Target Chat/Channel/Group ID.
  - `TELEGRAM_THREAD_ID`: Opsional `message_thread_id` untuk grup bertopik (`None` jika kosong).
  - `TELEGRAM_ALERTS_ENABLED`: Boolean (`true`/`false`, otomatis nonaktif secara *graceful* bila `TELEGRAM_BOT_TOKEN` atau `TELEGRAM_CHAT_ID` kosong).
  - **Isolasi Kegagalan (*Fault-Tolerance Guardrail*):** Pengiriman HTTP ke Telegram wajib dibungkus timeout ketat (`<= 8` detik, maks `1` retry ringan pada HTTP 429/5xx) dan `try/except` penuh sehingga gangguan jaringan Telegram **tidak pernah menggagalkan penyimpanan `odds_snapshots`, `rule_evaluations`, maupun pembaruan `matches.tracking_state`**.
- **Struktur Data & Format Pesan Telegram (`parse_mode="HTML"`, seluruh teks dinamis tim/liga wajib di-escape dengan `html.escape`):**
  1. **Header Tier & Konfluensi:**
     - Single `#1/#2/#3`: `⭐ <b>PRE-MATCH SIGNAL [UTAMA] — H-10M</b>`
     - Single `#4`: `🔥 <b>PRE-MATCH SIGNAL [SNIPER &gt;=80%] — H-10M</b>` + baris wajib `⚠️ <code>[EXPERIMENTAL - LOW SAMPLE]</code>`
     - Confluence (`>=2` aturan searah): tambahkan `✨ <b>DOUBLE CONFLUENCE ({rule_codes})</b>` (jika melibatkan `#4`, tetap tampilkan tag `[EXPERIMENTAL - LOW SAMPLE]`).
  2. **Identitas Pertandingan:** Liga & Negara, `Home Team vs Away Team`, waktu Kickoff dalam **WIB (`UTC+7`)** beserta label `Weekend` / `Normal Day` dan `const_id`.
  3. **Rekomendasi Arah & Line Eksekusi (`FOLLOW`):**
     - `🎯 <b>Pick:</b> FOLLOW <b>{Picked Team} ({picked_side_handicap:+.2f})</b> @ <b>{odds_at_trigger:.3f}</b>`
     - `📏 <b>Main Line 10M:</b> Home {pre_10m_main_line:+.2f} ({pre_10m_main_balance_label}) | Path: <code>{main_line_path}</code>`
  4. **Ringkasan Pergerakan 3-Titik (`5H -> 1H -> 10M` pada Line Sinyal):**
     - Trayektori odds sisi terpilih (`O_5h -> O_1h -> O_10m`, `Δ_drop`) & sisi lawan (`O_opp_5h -> O_opp_1h -> O_opp_10m`, `Δ_rise`, pola `drop_rise_pattern`), serta perubahan margin vig (`margin_5h% -> margin_10m%`, `Δ_margin pp`).
  5. **Footer Aturan Pemicu:** Kode aturan (`V3_OVR_E5` / `V3_WK_E1` / `V3_WK_E2` / `SNIPER_TB02_TB01` beserta sub-trigger `TB#02`/`TB#01`) dan ringkasan metrik historis referensinya secara jujur.

---

### F. Verifikasi Artefak Dataset Baru & Kebijakan Hemat Egress Lanjutan
- **File Baru:** `pipeline_state/dataset_prematch_alert_v4.json` (**27,60 MB**, `2.593` laga `v1..v4` lengkap 4-titik).
- **Keutuhan Benchmark Lama:** `pipeline_state/dataset_prematch_fullweek.json` (**22,16 MB**, `2.059` laga) **tidak diubah sama sekali** (`git status` bersih pada seluruh file kode `src/` dan benchmark lama).
- **Kompatibilitas Loader:** Terverifikasi `load_trajectory_dataset_from_json('pipeline_state/dataset_prematch_alert_v4.json') -> 2.593 records OK` dan `load_dataset_from_json(...) -> 2.593 records OK`.
- **Mandat ke Tahap 2 (`quant-modeler`) & Tahap 3 (`backtester-qa`):** Wajib menggunakan `pipeline_state/dataset_prematch_alert_v4.json` secara lokal (**`0` query ulang ke Supabase**) untuk memvalidasi rumus skor/prioritas sinyal, kebijakan `CONFLUENCE MERGE` + `CONFLICT SUPPRESS`, serta uji *edge cases* runtime sebelum implementasi kode di Tahap 4 (`python-programmer`).



---

## 12. Milestone 2 — Audit Populasi Live (`N = 2.205`), Bukti Konvensi Settlement Live Asian Handicap 1xBet, Profil `live_stats`, & Spesifikasi 8 Keluarga Faktor Live (`data-analyst`)

Bagian ini mendokumentasikan fondasi data untuk riset **Model Analisis Pertandingan LIVE (Milestone 2)** berbasis ekstraksi **sekali tarik hemat egress** (*single-pull*, `0` query Supabase lanjutan untuk Tahap 2–4) per **`2026-12-01T10:19:35Z`** (`2026-12-01 17:19 WIB`), seluruh hasil verifikasi integritas, **pembuktian matematis-empiris konvensi settlement Live Asian Handicap 1xBet (Formula A vs Formula B)** lintas seluruh `market_source`, audit mendalam `odds_snapshots.live_stats` (`tabloStats` + `overUnder`) dan `goal_events`, spesifikasi **Split Kronologis Discovery (~65%) vs True Chronological Holdout OOS (~35%)**, serta kontrak variabel lengkap **8 Keluarga Faktor Live** yang disimpan secara offline di **`pipeline_state/dataset_live_full.json`**.

---

### A. Audit Populasi Bersih Supabase (`full_complete`, `N = 2.205`) & Integritas Deduplikasi

#### 1. Ringkasan Populasi & Ekstraksi Sekali Tarik
Ekstraksi menargetkan secara ketat pertandingan `status = 'finished'`, `score_source = 'external_api'`, dan `tracking_state->>'dataset_completeness' = 'full_complete'` (menggunakan filter kanonik `filter_matches_for_live_analysis(..., include_unlabeled=False)`):

| Metrik Audit Database Produksi Supabase (per `2026-12-01 17:19 WIB`) | Jumlah | `%` | Status / Keterangan |
| :--- | ---: | ---: | :--- |
| Total pertandingan `status = 'finished'` di Supabase | **2.784** | 100,00% | **`0`** `1xbet_fallback` (`100,00%` `external_api` True FT 90') |
| &nbsp;&nbsp;↳ **`full_complete`** *(4 pre-match + terminal live)* — **TERPILIH LIVE** | **2.205** | **79,20%** | **`0`** `partial`, **`0`** unlabeled |
| &nbsp;&nbsp;↳ `prematch_only` *(4 pre-match, 0 live)* — dieksklusi dari riset Live | 579 | 20,80% | Khusus analisis Pre-Match |
| Total baris `odds_snapshots` ditarik (`pre_match` + `live`, `2.205` laga) | **66.785** | — | Tersebar pada **`22.465`** pasangan `(const_id, checkpoint_tag)` |
| Total baris `goal_events` ditarik (`2.205` laga) | **3.417** | — | Hadir pada **`1.708 / 2.205`** laga (`77,46%`); **`497`** laga (`22,54%`) tanpa gol hingga menit 50 |

#### 2. Audit Integritas Data, Deduplikasi Snapshot, & Kualitas Skor FT 90'
| Pemeriksaan Integritas (`N = 2.205` laga `full_complete`) | Hasil | Status |
| :--- | :---: | :---: |
| Duplikasi `const_id` / duplikasi semantik `(home_team, away_team, kickoff_ts)` | `0` / `0` | **LOLOS** |
| Missing `final_score_home` atau `final_score_away` / `score_source != 'external_api'` | `0` / `0` | **LOLOS** |
| Multi-batch `captured_at` / kelompok `(const_id, tag)` `> 3` baris sebelum & sesudah `deduplicate_snapshot_rows` | `0` / `0` (`0` baris terbuang) | **LOLOS** |
| Kelompok `(const_id, tag)` dengan `count(is_main_balanced) != 1` | `0` | **LOLOS** |
| Pelanggaran `odds <= 1.0`, invarian `prob_home_novig` (`p_H + p_A == 1`, `0 < p < 1`), atau deviasi `> 0.001` | `0` / `0` / `0` | **LOLOS** |
| Inkonsistensi `score_home`/`score_away`, `match_minute`, atau `phase` antar baris dalam 1 checkpoint | `0` / `0` / `0` | **LOLOS** |
| Kualitas FT 90' (`avg_goals` / proporsi `0-0`) | **`2,925` gol/laga** / **`6,49%`** (`143/2.205`) | **VALID FT 90'** |
| Distribusi `ft_provider` | `1xbet_results`: `1.667` (75,6%), `flashscore`: `406` (18,4%), `1xbet_search`: `48` (2,2%), `None` *(batch awal)*: `46` (2,1%), `fotmob`: `22` (1,0%), `manual_user`: `16` (0,7%) | **TERVERIFIKASI** |
| Kepatuhan likuiditas `events_count >= 200` | `2.121 / 2.205` (`96,19%`); `84` laga `< 200` (`83` di Discovery batch awal, hanya `1` di Holdout OOS) | **TERCATAT** |
| **Anomali Transparan #1:** `max_live_score > final_score` *(gol dianulir VAR / koreksi skor 1xBet)* | **`15` laga (`0,68%`)** — diberi flag `has_live_score_reversal_anomaly = True` *(tetap disimpan untuk anti-truncation bias)* | **TERFLAG** |
| **Anomali Transparan #2:** `GOAL_1_INSTANT` terekam dengan skor `0-0` *(gol batal saat retry market blocked / lag sinkronisasi)* | **`40 / 1.666` (`2,40%`)** — diberi flag `is_score_synced_with_goal_tag = False` | **TERFLAG** |

---

### B. VERIFIKASI MATEMATIS WAJIB #1 — Pembuktian Konvensi Settlement Live Asian Handicap 1xBet (Formula A vs Formula B)

Pada pasar Live Asian Handicap global, terdapat dua konvensi yang saling bertolak belakang:
- **Formula A — *Full-Match Total Score AH*:** Handicap live sudah mengakumulasi skor berjalan; settlement menggunakan skor akhir penuh 90 menit:
  $$\text{effective\_diff}_{A,\text{Home}} = (\text{FT}_H - \text{FT}_A) + L_{\text{live, Home}}, \qquad \text{effective\_diff}_{A,\text{Away}} = (\text{FT}_A - \text{FT}_H) - L_{\text{live, Home}}$$
- **Formula B — *Rest-of-Match / `0-0` Reset AH*:** Skor berjalan direset ke `0-0` saat taruhan dipasang; settlement hanya menghitung gol sisa setelah menit pemasangan:
  $$\text{effective\_diff}_{B,\text{Home}} = \big((\text{FT}_H - S_H) - (\text{FT}_A - S_A)\big) + L_{\text{live, Home}}$$

Pengujian empiris dilakukan terhadap **seluruh `6.801` baris main line live** dan **`20.010` baris penuh 3-line live** pada kondisi **`score_home != score_away`** (ditambah **`6.844` baris main line kontrol `score_home == score_away`**).

#### 1. Bukti #1 — Geometri Pergeseran `live_main_line` terhadap `pre_10m_main_line` dan `score_diff = (S_H - S_A)`
Di bawah Formula A, ketika skor berubah sebesar $D = S_H - S_A$, `live_main_line` harus melompat sekitar **$-D$ bola** dibanding `pre_10m_main_line` ($L_{\text{live}} \approx -D + \tau_t \cdot L_{\text{pre10}}$). Di bawah Formula B, $L_{\text{live}}$ tidak melompat sebesar $-D$ melainkan mendekati $\tau_t \cdot L_{\text{pre10}}$.

| `score_diff` ($S_H - S_A$) | `N` Main Live | `med(L_pre10)` | **`med(L_live)`** | **`med(L_live - L_pre10)`** | `mean(L_live - L_pre10)` | `mean(L_live + D - L_pre10)` | Sumber (`std` / `asian` / `syn0.5`) |
| :---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| **`-3`** *(Away +3)* | 124 | `+1,00` | **`+3,50`** | **`+2,75`** | `+2,704` | `-0,296` | `56` / `68` / `0` |
| **`-2`** *(Away +2)* | 551 | `+0,25` | **`+2,25`** | **`+1,75`** | `+1,803` | `-0,197` | `255` / `293` / `3` |
| **`-1`** *(Away +1)* | 2.145 | `+0,00` | **`+1,00`** | **`+1,00`** | `+0,919` | `-0,081` | `803` / `1.076` / `266` |
| **`0`** *(Imbang)* | 6.844 | `-0,25` | `-0,25` | `+0,00` | `+0,036` | `+0,036` | `2.058` / `3.457` / `1.329` |
| **`+1`** *(Home +1)* | 2.883 | `-0,50` | **`-1,25`** | **`-0,75`** | `-0,789` | `+0,211` | `1.261` / `1.461` / `161` |
| **`+2`** *(Home +2)* | 818 | `-0,75` | **`-2,50`** | **`-1,75`** | `-1,632` | `+0,368` | `401` / `417` / `0` |
| **`+3`** *(Home +3)* | 209 | `-1,25` | **`-3,75`** | **`-2,75`** | `-2,504` | `+0,496` | `99` / `110` / `0` |

Pergeseran rata-rata `L_live - L_pre10` mengikuti **tepat kemiringan $-1,0$ per gol selisih skor** (dikoreksi peluruhan waktu $\tau_t$) secara seragam di ketiga `market_source`: pada `sd = +1`, `mean(L_live - L_pre10)` adalah **`-0,763`** (`std_hdp`), **`-0,792`** (`asian_hdp`), dan **`-0,980`** (`synthetic_0.5`); pada `sd = -1`, **`+0,889`** (`std_hdp`), **`+0,919`** (`asian_hdp`), dan **`+1,013`** (`synthetic_0.5`).

#### 2. Bukti #2 — Kalibrasi Empiris `mean(prob_home_novig)` vs `EffWR` Aktual & Brier Score (Formula A vs Formula B)
| Subset Pengujian (`phase == 'live'`) | `N` | `E[p_H]` No-Vig | **Formula A `EffWR`** | **A Cal Err** | **A Brier** | **A ROI** | **Formula B `EffWR`** | **B Cal Err** | **B Brier** | **B ROI** |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **ALL Live MAIN (`score_H != score_A`)** | **6.801** | `49,93%` | **`48,61%`** | **`-1,31 pp`** | **`0,2005`** | `-6,91%` | `43,72%` | `-6,21 pp` | `0,2230` | `-15,68%` |
| **ALL Live 3-LINE (`score_H != score_A`)** | **20.010** | `50,12%` | **`49,13%`** | **`-0,97 pp`** | **`0,1991`** | `-6,89%` | `44,06%` | `-6,06 pp` | `0,2261` | `-14,44%` |
| *Kontrol:* Live MAIN (`score_H == score_A`) | 6.844 | `49,95%` | `51,91%` | `+1,97 pp` | `0,2023` | `-1,60%` | `51,91%` | `+1,97 pp` | `0,2023` | `-1,60%` |
| **MAIN Home Memimpin (`score_H > score_A`)** | **3.966** | `49,92%` | **`46,69%`** | **`-3,20 pp`** | **`0,1994`** | `-9,92%` | **`15,51%`** | **`-34,39 pp`** | `0,2242` | `-65,21%` |
| **MAIN Away Memimpin (`score_H < score_A`)** | **2.835** | `49,95%` | **`51,27%`** | **`+1,30 pp`** | **`0,2020`** | `-2,69%` | **`83,75%`** | **`+33,79 pp`** | `0,2213` | `+53,60%` |
| MAIN Skor `1-0` | 2.581 | `49,93%` | **`47,35%`** | `-2,57 pp` | `0,1981` | `-8,84%` | `20,30%` | `-29,63 pp` | `0,2195` | `-56,00%` |
| MAIN Skor `0-1` | 1.865 | `49,95%` | **`50,91%`** | `+0,94 pp` | `0,2028` | `-3,24%` | `79,64%` | `+29,68 pp` | `0,2151` | `+45,17%` |
| MAIN Skor `2-0` | 724 | `49,87%` | **`46,99%`** | `-2,85 pp` | `0,2027` | `-9,81%` | **`5,78%`** | **`-44,01 pp`** | `0,2350` | `-85,22%` |
| MAIN Skor `0-2` | 495 | `49,82%` | **`51,97%`** | `+2,07 pp` | `0,1987` | `-1,38%` | **`94,28%`** | **`+44,49 pp`** | `0,2379` | `+77,36%` |

#### 3. Bukti #3 — Keseragaman Mutlak Lintas Ketiga `market_source` (`std_hdp`, `asian_hdp`, `synthetic_0.5`) & Monotonisitas
| `market_source` (Live MAIN, `score_H != score_A`) | Kondisi Skor | `N` | `E[p_H]` | **Formula A `EffWR` (Err \| Brier)** | **Formula B `EffWR` (Err \| Brier)** |
| :--- | :--- | ---: | ---: | :---: | :---: |
| **`std_hdp`** *(groupId 2)* | Home Lead / Away Lead | `1.793` / `1.120` | `49,99%` / `49,98%` | **`45,86%`** (`-4,01`) / **`49,40%`** (`-0,63`) \| `0,2051` | `14,33%` (`-35,59`) / `83,03%` (`+33,03`) \| `0,2243` |
| **`asian_hdp`** *(groupId 2854)* | Home Lead / Away Lead | `2.012` / `1.446` | `49,81%` / `49,91%` | **`47,42%`** (`-2,42`) / **`52,92%`** (`+3,02`) \| `0,1908` | `16,28%` (`-33,55`) / `85,38%` (`+35,47`) \| `0,2188` |
| **`synthetic_0.5`** *(groupId 1 & 8)* | Home Lead / Away Lead | `161` / `269` | `50,56%` / `50,04%` | **`46,58%`** (`-3,97`) / **`50,19%`** (`+0,15`) \| `0,2465` | `18,63%` (`-31,92`) / `78,44%` (`+28,40`) \| `0,2475` |

- **Uji Monotonisitas Lintas-Sumber dalam 1 Snapshot:** Pada **`1.813` snapshot live `score_H != score_A`** yang mencampur baris `synthetic_0.5` dengan `std_hdp` dan/atau `asian_hdp` (contoh nyata: `Barcelona vs Villarreal` `cid=386454948` saat `HT=0-2`: `0.00 std_hdp pH=0.436` -> `*+0.25 asian_hdp pH=0.515` -> `+0.50 synthetic_0.5 pH=0.581`; `Austria Wien vs Wolfsberger` `cid=388326522` saat `HT=1-0`: `-0.75 asian_hdp pH=0.439` -> `*-0.50 synthetic_0.5 pH=0.513` -> `-0.25 asian_hdp pH=0.614`), terdapat tepat **`0` (`0,00%`) pelanggaran monotonisitas `prob_home_novig`**!
- **Uji Lintas Checkpoint (`score_H != score_A`):** Formula A unggul telak dan terkalibrasi presisi pada **setiap** checkpoint: `LIVE_HT` (`N=381`: A `47,10%` vs B `40,79%`), `LIVE_M50` (`N=1.019`: A `47,76%` vs B `42,19%`), `GOAL_1_INSTANT` (`N=1.626`: A `48,99%` vs B `45,13%`), `GOAL_1_PLUS_10` (`N=1.052`: A `49,32%` vs B `45,51%`), `GOAL_1_PLUS_15` (`N=823`: A `48,91%` vs B `45,00%`), `GOAL_2_INSTANT` (`N=524`: A `47,55%` vs B `42,53%`).

> **[KESIMPULAN TAK TERBANTAHKAN — KONVENSI SETTLEMENT LIVE 1xBet]**
> 1. Seluruh data `handicap_line` Live 1xBet pada **ketiga sumber (`std_hdp`, `asian_hdp`, dan `synthetic_0.5`) 100% menganut FORMULA A (*Full-Match Total Score Asian Handicap*)**.
> 2. Fungsi settlement kanonik **`src.rules.base.settle_asian_handicap_outcome(predicted_side, live_line_home, ft_h, ft_a)`** berlaku **identik 100%** untuk evaluasi seluruh taruhan Live maupun Pre-Match — **JANGAN pernah menggunakan Formula B (`0-0` Reset)** pada data 1xBet karena menghasilkan bias error `±30` s/d `±44 pp`!
> 3. Untuk menurunkan **Rest-of-Match Implied Handicap** sebagai fitur pemodelan (Keluarga Faktor #3), konversi eksaknya dari Formula A adalah:
>    $$L_{\text{rem, Home}} = L_{\text{live, Home}} + (S_H - S_A)$$
> 4. **Observasi Baseline Sinyal Awal (Formula A):** Pada seluruh pasar Live `score_H != score_A`, tim yang sedang **memimpin** cenderung sedikit *overpriced* (Home memimpin `46,69%` vs ekspektasi `49,92%`, `-3,20 pp`; Away memimpin `48,73%` vs `50,05%`, `-1,32 pp`), sementara pada skor imbang `score_H == score_A` (`N=6.844`) sisi Home unggul ringan (`51,91%`, `+1,97 pp`).

---

### C. Audit Cakupan Checkpoint Live, `live_stats` JSONB, `goal_events`, & Mikrostruktur Margin Live

#### 1. Cakupan Checkpoint Pre-Match & Live (`N = 2.205` laga `full_complete`)
| Checkpoint Tag | `N` Laga | `%` dari 2.205 | Menit Med `[p10, p90]` | `Score != 0` | `H != A` | `Balanced%` | Margin Med | `tabloStats%` | `overUnder%` | Sumber Main (`asian`/`std`/`syn0.5`) |
| :--- | ---: | ---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| `PRE_5H` / `1H` / `30M` / `10M` | **2.205** | **100,0%** | — | 0 | 0 | `12,3–14,6%` | **`10,33%`** | 0,0% | 0,0% | `1.088` / `681` / `436` *(10M)* |
| **`LIVE_M1`** | **2.063** | **93,6%** | `1 [1, 2]` | 6 | 6 | **`76,6%`** | **`5,40%`** | `97,5%` | `100,0%` | `1.036` / `630` / `397` |
| **`LIVE_M10`** | **1.599** | **72,5%** | `10 [10, 11]` | 6 | 6 | **`76,4%`** | **`5,57%`** | `99,2%` | `100,0%` | `813` / `482` / `304` |
| **`LIVE_M20`** | **1.196** | **54,2%** | `20 [20, 21]` | 5 | 5 | **`71,3%`** | **`5,45%`** | `99,2%` | `99,9%` | `599` / `367` / `230` |
| **`LIVE_HT`** *(lihat catatan)* | **676** | **30,7%** | `45 [45, 45]` | 434 | 381 | **`62,1%`** | **`5,30%`** | `97,8%` | `100,0%` | `351` / `250` / `75` |
| **`LIVE_M50`** | **1.734** | **78,6%** | `50 [50, 51]` | 1.222 | 1.019 | **`58,2%`** | **`5,33%`** | `99,3%` | `99,8%` | `904` / `634` / `196` |
| **`GOAL_1_INSTANT`** | **1.666** | **75,6%** | `18 [4, 42]` | 1.626 | 1.626 | **`76,1%`** | **`5,33%`** | `99,1%` | `100,0%` | `851` / `676` / `139` |
| **`GOAL_1_PLUS_10`** | **1.104** | **50,1%** | `25 [14, 43]` | 1.053 | 1.052 | **`75,0%`** | **`5,28%`** | `99,3%` | `100,0%` | `538` / `457` / `109` |
| **`GOAL_1_PLUS_15`** | **864** | **39,2%** | `29 [19, 45]` | 826 | 823 | **`73,5%`** | **`5,28%`** | `99,3%` | `99,9%` | `406` / `374` / `84` |
| **`GOAL_2_INSTANT`** | **936** | **42,4%** | `34 [14, 47]` | 936 | 524 | `69,8%` | `5,34%` | `99,1%` | `99,7%` | `466` / `381` / `89` |
| **`GOAL_2_PLUS_10`** / **`+15`** | `495` / `351` | `22,4%` / `15,9%` | `38` / `39` | `495` / `351` | `282` / `203` | `62,8%` / `64,4%` | `5,36%` / `5,45%` | `99,0–99,1%` | `100,0%` | `262`/`181`/`52` *(+10)* |
| `GOAL_3_INSTANT` / `+10` / `+15` | `377` / `160` / `103` | `17,1%` / `7,3%` / `4,7%` | `41` / `44` / `61` | `377` / `160` / `103` | `374` / `155` / `101` | `60,2–73,7%` | `5,28–5,29%` | `99,2–100%` | `100,0%` | Mayoritas `asian`/`std` |
| `GOAL_4_*` s/d `GOAL_8_*` | `134` -> `1` | `6,1%` -> `0,05%` | `44–65` | 100% | — | `33–77%` | `5,28–7,03%` | `95,5–100%` | `100,0%` | Margin naik ke `~6,9%` di `GOAL_5+` |

- **Catatan Cakupan `LIVE_HT` (`676 / 2.205` = `30,7%`):** Audit `tracking_state` menunjukkan `cancelled_checkpoints` berisi `LIVE_HT` pada `1.530` laga (`0` pending). Hal ini normal secara sistem karena pada sebagian feed VZip 1xBet, timer langsung melompat dari menit 45 ke menit 46 tanpa memancarkan label tekstual `"Half time"`/`"Break"` selama jeda polling 22 detik (sehingga state machine otomatis membatalkan `LIVE_HT` saat `match_minute > 45`), serta gol awal babak 2 (`46–50'`) turut membatalkan `LIVE_HT`. Meski demikian, `N = 676` laga di `LIVE_HT` tetap representatif untuk pemodelan Half-Time.
- **Rezim Margin Live vs Pre-Match (Temuan Mikrostruktur Kritis):** Saat transisi `PRE_10M -> LIVE_M1` (`N = 2.063`), 1xBet **memangkas overround margin hampir separuhnya** dari median **`10,33%`** (mean `9,15%`) menjadi **`5,40%`** (mean `5,96%`; `p10=4,70%`, `p25=5,20%`, `p75=6,97%`, `p90=7,03%`), sehingga **`1.295 / 2.063` (`62,8%`)** berpindah dari `skewed -> balanced` saat kickoff! Akibatnya, di fase Live, `balanced` menjadi **mayoritas (`58%–77%`)** — berbeda 180° dari Pre-Match (`14,6%`).

#### 2. Audit Struktur & Ketersediaan `odds_snapshots.live_stats` JSONB (`13.645` Checkpoint Live)
1. **`live_stats["tabloStats"]`** hadir pada **`13.488 / 13.645` (`98,85%`)** checkpoint live dengan struktur seragam `{"0": [{"id": <int>, "name": <str>, "s1": "<home_str>", "s2": "<away_str>"}, ...]}` dan **`0` nilai non-numerik anomali**:
   - **10 Metrik Inti Universal (`96,0%–98,7%` seluruh checkpoint live):**
     - `id=29` `Possession %` (`98,7%`; non-zero `83,0%–86,7%` sejak M10)
     - `id=58` `Dangerous attacks` (`98,4%`; non-zero `95,4%–96,8%` sejak M10)
     - `id=70` `Corner` (`98,3%`; non-zero `61,9%` di M10 -> `98,2%` di M50)
     - `id=45` `Attacks` (`98,2%`; non-zero `95,4%–96,7%` sejak M10)
     - `id=60` `Shots off target` (`98,1%`; non-zero `70,0%` di M10 -> `94,6%` di M50)
     - `id=59` `Shots on target` (`98,0%`; non-zero `44,2%` di M10 -> `97,0%` di `G1+15`)
     - `id=26` `Yellow cards` (`97,3%`; non-zero `69,1%` di HT -> `76,3%` di M50)
     - `id=92` `Substitutions` (`96,5%`), **`id=71` `Red card` (`96,3%`; non-zero `2,8%` di HT, `6,1%` = `106` laga di `LIVE_M50`!)**, `id=72` `Penalty` (`96,0%`; non-zero `11,4%` di M50).
   - **5 Metrik Lanjutan Liga Tier-Atas (`16,0%–25,3%` checkpoint live):**
     - `id=95` `Passing Accuracy %` (`21,6%`), `id=96` `Crosses` (`20,3%`), **`id=93` `xG` (`20,1%`; `21,0%–25,3%` di M10–G1+15!)**, `id=94` `Key Passes` (`19,3%`), `id=47` `Saves` (`16,0%`).
2. **`live_stats["overUnder"]` (`groupId 17`)** hadir dengan main line valid pada **`13.636 / 13.645` (`99,93%`)** checkpoint live! Median `ou_main_line` (dan `ou_expected_rem_goals = ou_main_line - (S_H + S_A)`): `LIVE_M1 = 2,50 (rem 2,50)`, `LIVE_M10 = 2,50 (2,50)`, `LIVE_M20 = 2,00 (2,00)`, `LIVE_HT = 2,50 (1,50)`, `LIVE_M50 = 2,50 (1,50)`, `GOAL_1_INSTANT = 3,50 (2,50)`, `GOAL_1_PLUS_10 = 3,00 (2,00)`, `GOAL_1_PLUS_15 = 3,00 (2,00)`.

#### 3. Audit `goal_events` (`3.417` Kejadian Gol)
- Distribusi jumlah `goal_events` per laga (`N = 2.205`): `0 gol = 497` (`22,5%`), `1 gol = 718` (`32,6%`), `2 gol = 555` (`25,2%`), `3 gol = 256` (`11,6%`), `4 gol = 102` (`4,6%`), `5+ gol = 77` (`3,5%`).
- `scoring_side`: Home `1.946` (`56,95%`) vs Away `1.471` (`43,05%`).
- Waktu gol (`minute_scored`): `min=1`, `median=30`, `p90=48`, `max=80`. Sebanyak `3.258` (`95,35%`) terjadi pada menit `<= 50`, sedangkan `159` (`4,65%`: `137` menit `51–60`, `21` menit `61–70`, `1` menit `>70`) tercatat saat *active goal schedule* menit `46–50` masih berjalan sebelum *hard cutoff* menutup laga ke `awaiting_ft`.
- Distribusi `first_goal_time_bucket` (`N = 2.205`): `early_1_15 = 749` (`34,0%`), `mid_16_30 = 488` (`22,1%`), `late_1h_31_45 = 375` (`17,0%`), `early_2h_46_50 = 94` (`4,3%`), `post_50 = 2` (`0,1%`), `no_goal_by_m50 = 497` (`22,5%`). Peran pencetak gol pertama: `prematch_fav = 1.001` (`45,4%`), `prematch_dog = 489` (`22,2%`), `dnb = 218` (`9,9%`).

---

### D. Definisi Split Kronologis: Discovery (~65%) vs True Chronological Holdout OOS (~35%)

Untuk menjamin evaluasi **`EffWR > 80%` secara jujur dan bebas *data leakage***, seluruh `2.205` pertandingan diurutkan secara ketat menurut `(kickoff_ts, const_id)` dan dipisahkan pada satu batas waktu bulat WIB yang memiliki **0 tumpang tindih timestamp** (`max(kickoff_ts in discovery) < min(kickoff_ts in holdout_oos)`):

- **Batas Cut Kronologis Eksak:** **`2026-11-29T01:00:00+00:00`** (**`2026-11-29T08:00:00+07:00 WIB`**, Minggu pagi 08:00 WIB)
  - **`live_split == 'discovery'` (`is_live_oos = False`):** `kickoff_ts < 2026-11-29T01:00:00+00:00`
  - **`live_split == 'holdout_oos'` (`is_live_oos = True`):** `kickoff_ts >= 2026-11-29T01:00:00+00:00`

| Irisan Dataset (`dataset_live_full.json`) | `N` (`%`) | Rentang Kickoff WIB (`UTC+7`) | `weekend` / `normal_day` | Hari WIB Tercakup | Median `events` | FT `avg_goals` (`0-0%`) | `LIVE_M1` / `HT` / `M50` / `G1` |
| :--- | ---: | :--- | :---: | :---: | ---: | :---: | :---: |
| **`discovery`** *(In-Sample)* | **1.428 (64,76%)** | `2026-11-22 05:00` s/d `2026-11-29 07:30` | `871` / `557` | **7/7 penuh** (`[0..6]`) | `621,0` | `2,951` (`5,95%`) | `1.323` / `447` / `1.112` / `1.075` |
| **`holdout_oos`** *(True Chrono OOS)* | **777 (35,24%)** | `2026-11-29 08:00` s/d `2026-12-01 14:00` | `628` / `149` | `3` hari (`Min, Sen, Sel`) | `498,0` | `2,876` (`7,46%`) | `740` / `229` / `622` / `591` |
| **Total (`Overall`)** | **2.205 (100%)** | `2026-11-22 05:00` s/d `2026-12-01 14:00` | **1.499 / 706** | **7/7 penuh** (`[0..6]`) | `536,0` | `2,925` (`6,49%`) | `2.063` / `676` / `1.734` / `1.666` |

- **Keunggulan Split ini:** (1) `Discovery` (`64,76%`) mencakup tepat **1 minggu kalender WIB penuh (7/7 hari)** termasuk seluruh siklus `weekend` & `normal_day` untuk pencarian hipotesis; (2) `Holdout OOS` (`35,24%`, `777` laga masa depan) memiliki keterwakilan **kedua rezim hari** (`628` `weekend` Minggu siang–Senin pagi + `149` `normal_day` Senin siang–Selasa siang), `99,87%` mematuhi `events_count >= 200`, serta proporsi checkpoint Live yang sangat simetris dengan Discovery (`M1 95,2%`, `M50 80,1%`, `G1 76,1%`).

---

### E. Spesifikasi Eksplisit 8 Keluarga Faktor Live & Mandat Anti-Confounding (Tahap 2 `quant-modeler`)

Seluruh 8 keluarga faktor telah dihitung secara deterministik, bebas *lookahead*, dan disematkan ke dalam `pipeline_state/dataset_live_full.json`:

#### 1. Keluarga 1 — Pergerakan Odds & Rentang Tipis Antar Segmen Live (`live_segments[seg_key]`)
- **16 Segmen Kanonik:** `pre10m_to_m1`, `m1_to_m10`, `m10_to_m20`, `m1_to_m20`, `m20_to_ht`, `m1_to_ht`, `ht_to_m50`, `m1_to_m50`, `g1_inst_to_p10`, `g1_inst_to_p15`, `g1_p10_to_p15`, `g1_inst_to_ht`, `g1_inst_to_m50`, `g2_inst_to_p10`, `g2_inst_to_p15`, `g2_p10_to_p15`.
- **Pencocokan `ref_handicap_line` *Apple-to-Apple*:** Prioritas `exact_same_main_line` -> `main_shifted_L0_in_T1` -> `main_shifted_L1_in_T0` -> `other_overlap_line` -> `no_overlap_shifted_far`.
- **Variabel Kunci:** `is_comparable`, `score_unchanged`, `ref_handicap_line`, `is_dnb_ref_line`, `main_line_shift`, `movement_group` (peran line live: `giving_drop`, `receiving_drop`, `dnb_*`, `both_drop`, `both_rose`, `unchanged`), `dropped_side`, `prematch_role_dropped` (`prematch_fav` / `prematch_dog` / `dnb`), `score_role_dropped` (`leading_team` / `trailing_team` / `drawing`), `delta_drop`, `pct_drop`, `delta_novig_drop_pp`.
- **Cakupan Empiris Segmen Inti (`score_unchanged == True` & `is_comparable == True`):**

| Segmen Live | `N` Both | `N` Same-Score Comparable | Single-Side Drop | `equal_sym` / `drop_gt_rise` / `rise_gt_drop` | Median `delta_drop` (`p25–p75`) | Median `Δmargin` |
| :--- | ---: | ---: | ---: | :---: | :---: | ---: |
| `pre10m_to_m1` | 2.063 | **2.046** | 834 | `174` / `60` / `600` | `0,045` | **`-2,37 pp`** |
| **`m1_to_m10`** | 1.548 | **1.525** | **1.363** | `726` / `201` / `436` | `0,077` (`0,045–0,133`) | `+0,01 pp` |
| **`m10_to_m20`** | 1.168 | **1.145** | **1.009** | `495` / `144` / `370` | `0,085` (`0,050–0,140`) | `+0,01 pp` |
| **`m1_to_m20`** | 1.147 | **1.099** | **1.021** | `379` / `159` / `483` | `0,136` (`0,075–0,220`) | `+0,02 pp` |
| **`ht_to_m50`** | 568 | **555** | **473** | `209` / `74` / `190` | `0,072` (`0,045–0,125`) | `+0,01 pp` |
| **`g1_inst_to_p10`** | 1.103 | **1.053** | **979** | `375` / `147` / `457` | `0,138` (`0,070–0,210`) | `+0,02 pp` |
| **`g1_inst_to_p15`** | 864 | **801** | **764** | `252` / `109` / `403` | `0,158` (`0,080–0,260`) | `+0,04 pp` |
| **`g1_p10_to_p15`** | 853 | **835** | **681** | `391` / `92` / `198` | `0,060` (`0,038–0,105`) | `+0,02 pp` |
| `g2_inst_to_p10` / `+15` | `494` / `350` | `465` / `320` | `422` / `302` | `160/64/198` (`+10`) | `0,130` / `0,150` | `+0,02 pp` |

- **Binning Tipis (`0,02` / `0,03` / `0,05`):** Di seluruh segmen inti (`m1_to_m10`, `m10_to_m20`, `g1_inst_to_p10`, `g1_p10_to_p15`), kepadatan sampel pada bin tipis `0,03` (`<0,03`, `0,03–0,06`, `0,06–0,09`, `0,09–0,12`, `0,12–0,18`, `>=0,18`) berkisar `70–286` laga per bin, sangat memadai untuk analisis *fine-grid* di Tahap 2.

#### 2. Keluarga 2 — Pola `drop_vs_rise` Live + Dekomposisi Harmonik & `margin_delta_pp` (`live_segments[seg_key].drop_vs_rise`)
- Menggunakan `compute_drop_vs_rise(..., eps=0.01)` identik dengan Pre-Match (`delta_drop`, `delta_opp_rise`, `asymmetry_diff`, `asymmetry_ratio`, `margin_pct_start/end`, `margin_delta_pp`, `expected_opp_rise_iso_margin`, `harmonic_asymmetry_diff`, `margin_driven_asymmetry_diff`, `drop_rise_pattern` untuk `eps = 0,01 / 0,005 / 0,020`).
- **Catatan Khas Live:** Pada segmen intra-live (`M1->M10`, `M10->M20`, `HT->M50`, `G1_INSTANT->+10`), median `margin_delta_pp` sangat datar (`+0,00` s/d `+0,04 pp`), sehingga perbedaan `equal_sym` vs `drop_gt_rise` vs `rise_gt_drop` pada pasar live lebih sensitif menangkap lonjakan vig protektif bandar (*bookmaker defensive shading*) maupun kelengkungan harmonik pada odds pendek/panjang.

#### 3. Keluarga 3 — Dislokasi & *Overreaction/Underreaction* Live vs `PRE_10M` Closing Line (`checkpoints[tag].score_context`)
Berbasis Formula A yang telah terverifikasi:
- $\tau_t = \max\left(0.05,\ \frac{90 - \min(m_t, 85)}{90}\right)$ (`rem_time_fraction`; di `LIVE_HT`, $\tau = 0,50$).
- $L_{\text{rem}, t} = L_{\text{live}, t} + (S_H - S_A)$ (`live_rest_of_match_line_home`).
- $L_{\text{rem, exp}, t} = \tau_t \cdot L_{\text{pre10}}$ (`expected_rem_line_linear_home`).
- **Dislokasi Perspektif Home:** $\Delta L_{\text{disloc}, t} = L_{\text{rem}, t} - L_{\text{rem, exp}, t}$ (`line_dislocation_home`; `< 0` lebih pro-Home, `> 0` lebih pro-Away).
- **Dislokasi Perspektif Favorit Pre-Match (`line_dislocation_fav`):** $-\Delta L_{\text{disloc}, t}$ bila Home Favorit, $+\Delta L_{\text{disloc}, t}$ bila Away Favorit (`> 0` = pasar live *upgrade* Favorit melampaui peluruhan linier; `< 0` = pasar live *downgrade* Favorit).
- **Temuan Empiris *Trailing-Team Attack Boost*:** Saat Favorit tertinggal (`Fav_Trailing`), median `line_dislocation_fav` naik progresif (`+0,044` di `G1_INSTANT` -> **`+0,115`** di `G1+10` -> **`+0,133`** di `G1+15` -> **`+0,125`** di `HT` -> **`+0,139`** di `M50`), sedangkan saat Favorit memimpin (`Fav_Leading`), median `line_dislocation_fav` justru turun ke **`-0,039`** (`G1+10`) dan **`-0,050`** (`G1+15`)! Pasar 1xBet secara sistematis memodelkan efek skor-dependen (tim tertinggal bermain lebih ofensif, tim unggul lebih defensif).

#### 4. Keluarga 4 — Matriks Status Skor × Peran Pre-Match (`checkpoints[tag].score_context` & level match)
- Variabel: `prematch_favorite_side` (`home`/`away`/`dnb`), `prematch_fav_handicap_abs`, `prematch_fav_tier` (`dnb` `285`, `slight_025_050` `993`, `moderate_075_100` `450`, `strong_125_175` `315`, `heavy_ge_200` `162`), `fav_score_diff`, `match_state_role` (`Fav_Leading_+2+`, `Fav_Leading_+1`, `Fav_Drawing_0-0`, `Fav_Drawing_Goals`, `Fav_Trailing_-1`, `Fav_Trailing_-2-`, `DNB_*`), `leading_side`, `leading_role`, `first_goal_minute`, `first_goal_time_bucket`, `first_goal_scorer_role`.
- Kepadatan sel utama pada `LIVE_M50` (`N=1.734`): `Fav_Drawing_0-0` (`441`), `Fav_Leading_+1` (`409`), `Fav_Leading_+2+` (`223`), **`Fav_Trailing_-1` (`215`)**, `Fav_Drawing_Goals` (`179`), `Fav_Trailing_-2-` (`43`), `DNB_*` (`224`). Pada `GOAL_1_INSTANT` (`N=1.666`): **`Fav_Leading_+1` (`952`)**, **`Fav_Trailing_-1` (`469`)**, `DNB_HomeLead` (`108`), `DNB_AwayLead` (`96`).

#### 5. Keluarga 5 — Dinamika Pasca-Gol (`post_goal_dynamics.goal_1` & `goal_2`)
- Variabel: `scoring_side`, `scoring_role`, `minute_scored`, `goal_time_bucket`, `is_score_synced_instant`, `instant_dislocation_scorer`, `drift_dir_{0_10, 0_15, 10_15}` (`with_scorer` / `against_scorer` / `unchanged_or_both`), `delta_prob_scorer_pp_{0_10, 0_15, 10_15}`, `bullish_line_shift_scorer_{0_10, 0_15, 10_15}`, dan pola 3-titik `bounce_pattern_3pt` (`continued_against_scorer`, `continued_with_scorer`, `bounce_with_scorer_after_10m`, `bounce_against_scorer_after_10m`, `early_hold_*`, `delayed_*`, `flat`).
- **Temuan Kunci Pasca-Gol ke-1 (`is_score_synced_instant == True`):** Dalam 10 menit pertama tanpa gol tambahan (`N = 1.025`), **`775` (`75,6%`) bergerak `against_scorer`** (gabungan *time-decay* Formula A + *mean reversion*), hanya **`178` (`17,4%`) bergerak `with_scorer`**, dan `72` (`7,0%`) datar. Pada 3-titik (`INSTANT -> +10 -> +15`, `N = 780`): `continued_against_scorer` (`332`, 42,6%), `bounce_with_scorer_after_10m` (`145`, 18,6%), `early_hold_against_scorer` (`96`, 12,3%), `continued_with_scorer` (`70`, 9,0%), `bounce_against_scorer_after_10m` (`47`, 6,0%).

#### 6. Keluarga 6 — *Pre-Match Momentum Carryover* (`prematch_summary` + `live_segments.pre10m_to_m1`)
- Memuat seluruh fitur 3-titik Pre-Match (`movement_group_{cum,seg1,seg2}`, `dropped_side_*`, `delta_drop_*`, `drop_rise_pattern_*`, `margin_delta_pp_cum`, `trajectory_pattern`, `main_line_shift_pattern`, `pre_10m_main_balance_label`, `pre_10m_main_margin_pct`) **plus** status pemicuan 4 aturan Alert Pre-Match (`V3_OVR_E5 = 43`, `V3_WK_E1 = 39`, `V3_WK_E2 = 38`, `SNIPER_TB02_TB01 = 30`) dan jembatan `PRE_10M -> LIVE_M1` untuk menguji konfirmasi vs pembalikan momentum Pre-Match ke Live.

#### 7. Keluarga 7 — Momentum Statistik Pertandingan (`checkpoints[tag].live_stats_features`)
- Tersedia pada **`98,85%`** checkpoint live (`tabloStats`) dan **`99,93%`** (`overUnder`):
  - Diferensial langsung (perspektif Home): `sot_diff`, `total_shots_diff`, `da_diff`, `da_home_share`, `da_per_min_total`, `attacks_diff`, `corners_diff`, `possession_diff`, `yellow_cards_diff`, `red_cards_diff`, **`man_advantage_home`** (`red_a - red_h`), `has_any_red_card`, `xg_diff` (tersedia `21–25%` laga tier atas).
  - Indeks komposit terstandarisasi bebas-lookahead: **`stats_dominance_index_home`** ($\in [-1, +1]$, bobot: 35% `sot_diff`, 25% `total_shots_diff`, 20% `da_home_share`, 10% `corners_diff`, 10% `possession_diff`) dan klasifikasi **`stats_vs_score_state`** untuk mendeteksi *Unlucky Trailing / Score-Stats Contradiction*: contoh pada `LIVE_M50` (`N=1.734`) terdapat **`114` laga `away_leads_but_home_dominates`** dan **`94` laga `home_leads_but_away_dominates`** (`208` laga kontradiksi statistik vs skor!), serta `106` laga dengan kartu merah aktif!
  - Fitur tempo Over/Under: `ou_main_line`, `ou_prob_over_novig`, `ou_margin_pct`, **`ou_expected_rem_goals`**.

#### 8. Keluarga 8 — Kualitas Pasar Live, Kalender WIB, & Split Kronologis
- `market_balance_label` live (`balanced` vs `skewed`), `margin_pct` live, **`live_margin_tier`** (`ultra_tight_le5` `<=5,0%`, `std_live_5_6` `(5,0, 6,0]%`, `elevated_6_7` `(6,0, 7,0]%`, `skewed_gt7` `>7,0%`), `market_source`, `pre_10m_main_balance_label` (proksi liga tier-atas), `events_count`, `events_count_ge_200`, `day_type` WIB (`weekend` / `normal_day`), `live_split` (`discovery` / `holdout_oos`), dan flag anomali `has_live_score_reversal_anomaly`.

> **[5 MANDAT ANTI-CONFOUNDING WAJIB BAGI TAHAP 2 (`quant-modeler`) & TAHAP 3 (`backtester-qa`)]**
> 1. **Gunakan Mutlak Formula A (`settle_asian_handicap_outcome`)** untuk seluruh evaluasi Live; dilarang keras memakai `0-0` Reset (Formula B).
> 2. **Bedakan *Time-Decay Drift* vs *Active Repricing*:** Pada `ref_handicap_line != 0` di segmen tanpa gol (`M1->M10`, `M10->M20`, `G1_INSTANT->+10`), berjalannya waktu secara mekanis menggerakkan odds ke arah `receiving_drop` / `against_scorer` (`75,6%` pasca gol ke-1). Arah sebaliknya (`giving_drop` / `with_scorer`) adalah sinyal informasi aktif melawan time-decay — wajib dipisahkan dan diuji terpisah!
> 3. **Isolasi `is_score_synced_with_goal_tag == True` pada Strategi `GOAL_*`:** Wajib menyaring `40` kasus `GOAL_1_INSTANT` ber-skor `0-0` (dan cek sensitivitas terhadap `15` laga `has_live_score_reversal_anomaly`) agar sinyal pasca-gol bersih dari gol batal VAR.
> 4. **Pisahkan Kualitas Liga vs Likuiditas Live:** Karena `balanced` di Live berjumlah `58–77%`, gunakan `pre_10m_main_balance_label` (`14,6%`) sebagai proksi tier liga papan atas dan `live_margin_tier` sebagai proksi vig live.
> 5. **Disiplin OOS Ketat (`Discovery-First -> Frozen Holdout OOS`):** Seluruh eksplorasi, optimasi *threshold*, dan seleksi kandidat `EffWR > 80%` **WAJIB dikunci terlebih dahulu pada `live_split == 'discovery'` (`N = 1.428`)**, lalu diuji **sekali jalan tanpa *refitting*** pada **`live_split == 'holdout_oos'` (`N = 777`)** lengkap dengan Wilson 95% CI, uji signifikansi, uji konsentrasi liga (`HHI` & Leave-Top-2-Out), dan uji koreksi *multiple testing* (White's Reality Check / FDR) agar tidak ada artefak *data-mining* lolos sebagai strategi produksi.

---

### F. Verifikasi Artefak Offline Tunggal `pipeline_state/dataset_live_full.json`

- **Lokasi & Ukuran:** `pipeline_state/dataset_live_full.json` (**`76,61 MB`**, `schema_version = "live_full_v1"`).
- **Isi Terverifikasi (`100%` lolos self-check pasca-simpan):**
  - `2.205` objek laga `full_complete` (`external_api`) terurut kronologis (`Discovery = 1.428`, `Holdout OOS = 777`, `0` overlap timestamp).
  - `22.465` checkpoint deduped (`66.785` baris odds; `1–3` baris per checkpoint; tepat `1` `is_main_balanced` per checkpoint; `0` pelanggaran no-vig; `live_stats_features` tersimpan 1x per checkpoint).
  - `3.417` `goal_events`, `prematch_summary` 3-titik + 4 flag alert Pre-Match, `16` segmen transisi `live_segments`, serta `post_goal_dynamics` (`goal_1` & `goal_2`).
- **Mandat Egress:** Tahap 2 (`quant-modeler`), Tahap 3 (`backtester-qa`), dan Tahap 4 (`python-programmer`) **wajib bekerja 100% offline** dari `pipeline_state/dataset_live_full.json` (`0` query ulang ke Supabase).



---

## 13. Spesifikasi Variabel Runtime Real-Time (*Zero-Skew*), Audit Irisan Sinyal, & Kontrak Data Integrasi Sinyal Live Telegram — Opsi B & Opsi D (`data-analyst`)

Bagian ini mendokumentasikan audit **100% offline** (nol query Supabase baru, nol modifikasi daemon aktif, sesuai instruksi eksplisit user untuk menggunakan dataset terakhir yang telah dianalisis: `pipeline_state/dataset_live_full.json` [`N = 2.205` laga `full_complete`] dan `pipeline_state/quant_live_results.json`) guna merancang fondasi variabel, struktur input *real-time zero train-serve skew*, pemetaan irisan/konflik sinyal, serta kontrak persistensi `public.rule_evaluations` & `matches.tracking_state` untuk **Integrasi Sinyal Live Telegram Opsi B & Opsi D**.

---

### A. Profil Empiris Eksak Opsi D (`LIVE_S06`) vs Opsi B (`LIVE_S06 + LIVE_M03 + LIVE_M02`) pada `dataset_live_full.json` (`N = 2.205`)

#### 1. Hubungan Himpunan Hierarkis (`Opsi D ⊂ Opsi B`) & Klasifikasi Kejujuran QA
- **Opsi D (`LIVE_S06` — *Pre-Match Valid Alert Buy-the-Dip*):**
  - Strategi induk tunggal: **`LIVE_S06_g1_inst_pm_alert_trailing_dip`** pada checkpoint **`GOAL_1_INSTANT`** (`39` laga unik, `37` decided; kelas QA `LIVE_STRUCTURAL_OOS_CONFIRMED`, profil eksekusi `LATENCY_SENSITIVE_POST_GOAL`, flag `low_sample_warning = True`, `prematch_alert_dependency = True`).
  - Memuat dua sub-varian *sniper* bersarang (**100% subset dari `LIVE_S06`**, diperlakukan sebagai **badge penguat / sub-trigger di dalam kartu `LIVE_S06`**, bukan alert duplikat terpisah):
    - **`LIVE_M07_g1_inst_pm_alert_trailing_tier57`** (`LIVE_M07`, syarat tambahan `live_margin_tier in ('std_live_5_6', 'elevated_6_7')`): **`24` laga** (`23` decided, `84,78% EffWR` / `86,67% SubbetWR`, `+59,24% ROI`).
    - **`LIVE_M06_g1_inst_pm_alert_trailing_wk`** (`LIVE_M06`, syarat tambahan `day_type == 'weekend'`): **`33` laga** (`31` decided, `82,26% EffWR` / `83,61% SubbetWR`, `+53,49% ROI`).
    - Partisi saling lepas (*mutually exclusive*) di dalam `39` laga `LIVE_S06`:
      1. `M06 ∩ M07` (`weekend` **DAN** `tier_5_7`): **`19` laga** (`18` decided, `17W / 0HW / 1P / 0HL / 1L`, **`94,44% EffWR` / `94,44% SubbetWR`**, **`+75,07% ROI`**; OOS `8/8 = 100,00% EffWR`!).
      2. `M06 only` (`weekend` non-`tier_5_7`): **`14` laga**.
      3. `M07 only` (`normal_day` + `tier_5_7`): **`5` laga**.
      4. `S06 base only` (`normal_day` non-`tier_5_7`): **`1` laga** (`19 + 14 + 5 + 1 = 39` laga).
- **Opsi B (`LIVE_S06 + LIVE_M03 + LIVE_M02` — *Portofolio Multi-Checkpoint Gabungan*):**
  - Mencakup **100% dari Opsi D (`LIVE_S06 = 39` laga -> `Opsi D ⊂ Opsi B` secara mutlak)**, ditambah dua strategi dislokasi pasar live dengan filter `live_margin_tier in ('std_live_5_6', 'elevated_6_7')` (kelas QA `LIVE_EXPLORATORY_DATA_MINED`, wajib membawa flag kejujuran `overfit_risk_warning = True` & `data_snooping_warning = True`):
    - **`LIVE_M03_m20_fade_disloc030_dog_skew_t57`** pada checkpoint **`LIVE_M20`** (`65` laga, `63` decided; profil eksekusi **`HUMAN_STABLE`**, induk struktural `LIVE_S05`).
    - **`LIVE_M02_g1_inst_fade_disloc030_min16_trail_t57`** pada checkpoint **`GOAL_1_INSTANT`** (`57` laga, `56` decided; profil eksekusi `LATENCY_SENSITIVE_POST_GOAL`, induk struktural `LIVE_S02`).
  - Total sinyal mentah = `39 + 65 + 57 = 161` sinyal yang terpetakan ke tepat **`142` laga unik** (`39` laga Opsi D + **`103` laga inkremental murni `M03 ∪ M02`**; `0` dari `142` laga terdampak `has_live_score_reversal_anomaly`).

#### 2. Tabel Ringkasan Metrik Presisi Lintas Split, Konsentrasi Liga, & Ketahanan Slippage (Formula A)
| Strategi / Portofolio | `N (Dec)` Overall | `W/HW/P/HL/L` | `EffWR` (`SubbetWR`) | `ROI` (`Profit`) | Wilson `95% CI` (`MaxDD`) | `Disc` (`1.428`) `N(D) \| EffWR \| ROI` | `Holdout OOS` (`777`) `N(D) \| EffWR \| ROI` | `Pure Post-v3 OOS` (`691`) `N(D) \| EffWR \| ROI` | Slippage `-0.05` / `-0.25 Line` (`BE Slip`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`LIVE_S06` *(OPSI D)*** | **`39 (37)`** | `28/2/2/0/7` | **`78,38%`** (`80,56%`) | **`+47,35%`** (`+18,47u`) | `[62,80%, 88,61%]` (`2,00u`) | `21(21) \| 78,57% \| +50,74%` | **`18(16) \| 78,12% \| +43,40%`** | **`16(14) \| 82,14% \| +49,29%`** | `+43,63%` / `+33,46%` (`0,6368`) |
| &nbsp;&nbsp;↳ Sub `LIVE_M07` *(`tier_5_7`)* | `24 (23)` | `19/1/1/0/3` | **`84,78%`** (`86,67%`) | **`+59,24%`** (`+14,22u`) | `[65,33%, 94,28%]` (`1,00u`) | `13(13) \| 80,77% \| +56,72%` | **`11(10) \| 90,00% \| +62,22%`** | **`10(9) \| 88,89% \| +59,19%`** | `+55,18%` / `+44,17%` (`0,7291`) |
| &nbsp;&nbsp;↳ Sub `LIVE_M06` *(`weekend`)* | `33 (31)` | `25/1/2/0/5` | **`82,26%`** (`83,61%`) | **`+53,49%`** (`+17,65u`) | `[65,53%, 91,88%]` (`2,00u`) | `17(17) \| 82,35% \| +56,41%` | **`16(14) \| 82,14% \| +50,38%`** | **`14(12) \| 87,50% \| +58,12%`** | `+49,63%` / `+38,39%` (`0,6922`) |
| &nbsp;&nbsp;↳ Sub `M06 ∩ M07` *(`wk+t57`)* | `19 (18)` | `17/0/1/0/1` | **`94,44%`** (`94,44%`) | **`+75,07%`** (`+14,26u`) | `[74,24%, 99,01%]` (`1,00u`) | `10(10) \| 90,00% \| +71,69%` | **`9(8) \| 100,00% \| +78,82%`** | **`8(7) \| 100,00% \| +77,11%`** | `+70,59%` / `+58,32%` (`0,8390`) |
| **`LIVE_M03` *(`LIVE_M20`)*** | **`65 (63)`** | `45/2/2/2/14` | **`73,02%`** (`75,41%`) | **`+37,17%`** (`+24,16u`) | `[60,97%, 82,42%]` (`2,00u`) | `38(36) \| 73,61% \| +38,82%` | **`27(27) \| 72,22% \| +34,84%`** | `23(23) \| 67,39% \| +25,89%` | `+33,63%` / `+26,29%` (`0,5252`) |
| **`LIVE_M02` *(`GOAL_1_INSTANT`)*** | **`57 (56)`** | `41/2/1/2/11` | **`75,00%`** (`77,78%`) | **`+42,56%`** (`+24,26u`) | `[62,31%, 84,48%]` (`2,055u`) | `40(39) \| 73,08% \| +37,91%` | **`17(17) \| 79,41% \| +53,48%`** | **`15(15) \| 76,67% \| +48,31%`** | `+38,87%` / `+34,10%` (`0,5775`) |
| *Inkremental `Opsi B \ Opsi D`* | `103 (101)` | `75/3/2/3/20` | `75,74%` (`78,06%`) | `+42,46%` (`+43,74u`) | `[66,54%, 83,06%]` (`2,225u`) | `67(65) \| 73,85% \| +38,92%` | **`36(36) \| 79,17% \| +49,05%`** | `31(31) \| 75,81% \| +42,78%` | `+38,75%` / `+33,58%` (`0,5717`) |
| **`OPSI B` *(Benchmark 1-Bet Prio)*** | **`142 (138)`** | `103/5/4/3/27` | **`76,45%`** (`78,73%`) | **`+43,80%`** (`+62,20u`) | `[68,71%, 82,75%]` (`3,35u`) | `88(86) \| 75,00% \| +41,74%` | **`54(52) \| 78,85% \| +47,17%`** | **`47(45) \| 77,78% \| +44,99%`** | `+40,09%` / `+33,55%` (`0,5896`) |
| **`OPSI B` *(Chrono 1st-Trigger)*** | **`142 (137)`** | `99/5/5/4/29` | **`74,09%`** (`76,60%`) | **`+39,85%`** (`+56,59u`) | `[66,16%, 80,70%]` (`3,35u`) | `88(85) \| 73,53% \| +39,47%` | **`54(52) \| 75,00% \| +40,48%`** | `47(45) \| 73,33% \| +37,26%` | `+36,28%` / `+28,53%` (`0,5576`) |
| **`OPSI B` *(Per-Checkpoint Alert)*** | **`159 (154)`** | `112/6/5/4/32` | **`74,68%`** (`77,18%`) | **`+40,94%`** (`+65,09u`) | `[67,26%, 80,89%]` (`4,35u`) | `97(94) \| 73,94% \| +39,98%` | **`62(60) \| 75,83% \| +42,43%`** | `54(52) \| 74,04% \| +39,05%` | `+37,32%` / `+30,05%` (`0,5660`) |

- **Diversifikasi Liga & Kalender WIB:**
  - **Opsi D (`LIVE_S06`, `N=39`):** tersebar pada **`37` liga unik** (`HHI = 0,0283`), `Leave-Top-2-Out ROI = +43,35%` (`N=36`), `LBDO ROI = +44,66%`, volume harian **`1–2` alert/hari** pada hari biasa (`6` laga total `normal_day`: `58,33% EffWR`, `+13,58% ROI`) dan **`2–19` alert/hari** pada akhir pekan (`33` laga `weekend`: `82,26% EffWR`, `+53,49% ROI`).
  - **Opsi B (`N=142` laga unik):** tersebar pada **`108` liga unik** (`HHI = 0,0110`), `Leave-Top-2-Out ROI = +41,79%` (`N=136`), **`10/10` hari kalender WIB mencetak profit positif (`LBDO ROI = +36,20%`)**, stabil di kedua rezim kalender (`Weekend = 93(89)`, `77,53% EffWR`, `+45,67% ROI`; `Normal Day = 49(49)`, `74,49% EffWR`, `+40,27% ROI`), dengan volume harian rata-rata **`4–14` laga/hari** di hari kerja dan **`10–46` laga/hari** di puncak akhir pekan.

---

### B. Pemetaan Eksak Seluruh Kasus Irisan / Overlap & Urutan Kausalitas Waktu Nyata

#### 1. Diagram Venn Lengkap Opsi B (`S06`, `M03`, `M02` — `142` Laga Unik, `161` Sinyal Mentah)
| Kombinasi Strategi pada `1 const_id` | Checkpoint Terlibat | Jumlah Laga | `%` dari `142` | Hubungan Arah (`predicted_side`) | Keterangan Operasional |
| :--- | :---: | ---: | ---: | :---: | :--- |
| **`M03` saja** | `LIVE_M20` | **48** | `33,80%` | Tunggal | Alert tunggal `OPSI_B` di menit ~20 (`0-0`) |
| **`M02` saja** | `GOAL_1_INSTANT` | **39** | `27,46%` | Tunggal | Alert tunggal `OPSI_B` pasca-gol ke-1 (`min >= 16`) |
| **`S06` saja** *(termasuk sub-flag `M06`/`M07`)* | `GOAL_1_INSTANT` | **36** | `25,35%` | Tunggal | Alert tunggal `["OPSI_D", "OPSI_B"]` pasca-gol ke-1 |
| **`S06 + M02`** *(Checkpoint Sama)* | `GOAL_1_INSTANT` | **2** | `1,41%` | **`2 / 2` SEARAH (`100%`)** | Konfluensi di titik & harga yang sama (`2W/0L`, `+89,50% ROI`) |
| **`M03 + M02`** *(Lintas-Checkpoint)* | `LIVE_M20 -> GOAL_1_INSTANT` | **16** | `11,27%` | **`16 / 16` SEARAH (`100%`)** | `M20` terekam lebih dulu (`0-0`), lalu Favorit cetak gol `1-0` (`min 21–44`) |
| **`M03 + S06`** *(Lintas-Checkpoint)* | `LIVE_M20 -> GOAL_1_INSTANT` | **1** | `0,70%` | **`1 / 1` SEARAH (`100%`)** | `cid=397949747`: `M20` menit `20` (`0-0`), lalu gol ke-1 menit `49` (`0-1`) |
| **`M03 + S06 + M02`** *(Irisan 3 Arah)* | `LIVE_M20 + GOAL_1_INSTANT` | **0** | `0,00%` | — | `0` kejadian pada `N = 2.205` |
| **Total Laga Unik Opsi B** | — | **142** | **100,00%** | **`19` Konfluensi Searah, `0` Konflik Arah** | `123` single + `19` same-side confluence = `142` laga |

#### 2. Audit Kasus (a) — Irisan pada Checkpoint yang Sama (`GOAL_1_INSTANT`: `LIVE_S06 ∩ LIVE_M02`)
- **Frekuensi Empiris:** Tepat **`2` pertandingan** (`0` konflik arah, `2/2` menang penuh = **`100,00% EffWR`**, **`+89,50% ROI`**, `+1,79u`; keduanya juga memenuhi `LIVE_M07` `tier_5_7`):
  1. `const_id = 395676312` (*ML Vitebsk vs Slavia-Mozyr*, Belarus Premier League, `weekend`): `PRE_10M` memicu `V3_WK_E1` sisi `'away'`; pada `GOAL_1_INSTANT` (`min = 51`, skor `1-0`, `live_line = -2,25`, `disloc_home = -0,4917`, `margin = 6,98% [elevated_6_7]`), `S06` (+`M06`+`M07`) dan `M02` sama-sama memilih **FOLLOW `'away'` (`+2.25` perspektif Away / `line_at_trigger = -2.25` Home) @ `2.020`** -> FT `2-1` -> **`win` (`+1,020u`)**.
  2. `const_id = 396877505` (*Madura United vs Persela Lamongan*, Indonesia League Cup, `normal_day`): `PRE_10M` memicu `V3_OVR_E5` sisi `'away'`; pada `GOAL_1_INSTANT` (`min = 27`, skor `1-0`, `live_line = -2,25`, `disloc_home = -0,7250`, `margin = 5,28% [std_live_5_6]`), `S06` (+`M07`) dan `M02` sama-sama memilih **FOLLOW `'away'` (`+2.25` Away / `-2.25` Home) @ `1.770`** -> FT `2-2` -> **`win` (`+0,770u`)**.
- **Bukti Aljabar Ketidakmungkinan Konflik Arah (`0%` Mustahil Konflik di `GOAL_1_INSTANT`):**
  - Pada `GOAL_1_INSTANT` yang tersinkronisasi (`sh != sa`), hanya ada satu tim tertinggal `trail = _opposite_side(leading_side)`.
  - Predikat `LIVE_S06` mewajibkan `alert_side == trail` (`predicted_side = trail`), dan predikat `LIVE_M02` mewajibkan `fade_side == trail` (`predicted_side = trail`), dengan eksekusi keduanya pada `main_line` checkpoint `GOAL_1_INSTANT` yang sama.
  - Dengan demikian, `LIVE_S06 ∩ LIVE_M02` **secara matematis 100% pasti searah (`predicted_side`, `line_at_trigger`, dan `odds_at_trigger` identik mutlak)** — wajib digabungkan menjadi **1 pesan Telegram konfluensi (`✨ LIVE DOUBLE CONFLUENCE: LIVE_S06 + LIVE_M02`)** berlabel `matched_options = ["OPSI_D", "OPSI_B"]`, sementara `public.rule_evaluations` tetap menyimpan `2` baris audit terpisah (`LIVE_S06` dan `LIVE_M02`).

#### 3. Audit Kasus (b) — Irisan Lintas-Checkpoint (`LIVE_M20` [`M03`] vs `GOAL_1_INSTANT` [`S06` / `M02`]) & Kausalitas State Machine
- **Bukti Invarian Urutan Waktu (`LIVE_M20` Selalu Mendahului `GOAL_1_INSTANT`):**
  - Pada seluruh populasi `dataset_live_full.json`, terdapat **`709` pertandingan** yang memiliki kedua checkpoint `LIVE_M20` dan `GOAL_1_INSTANT`. Pada **`709 / 709` (`100,00%`)** pertandingan tersebut, `captured_at(LIVE_M20) < captured_at(GOAL_1_INSTANT)`!
  - Mengapa tidak ada kasus `GOAL_1_INSTANT` terjadi sebelum `LIVE_M20`? Karena menurut aturan State Machine `MatchTrackingState._apply_goal_trigger_rules` (`src/engine/state_machine.py` baris `297–300`), setiap gol ke-1 yang terdeteksi pada Babak 1 sebelum `LIVE_M20` selesai direkam (`minute < 20` atau pada tick menit `20` saat skor sudah berubah) **langsung membatalkan `LIVE_M20` (`_cancel_checkpoint("LIVE_M20")`)**. *(Catatan 1 edge case populasi `cid = 396715177`: `LIVE_M20` terekam `0-0` pukul `10:24:25Z` lalu `GOAL_1_INSTANT` `1-0` baru terekam pukul `10:52:38Z` dengan `cp.match_minute = None` dan `first_goal_minute = 1`; tetap `captured_at(M20) < captured_at(G1)` dan tidak memicu `M03`/`S06`/`M02`).*
- **Anatomi `17` Laga Irisan `M03 ∩ (S06 ∪ M02)` (`16` `M03 + M02` dan `1` `M03 + S06`):**
  - **Urutan Waktu & Menit Gol ke-1:** **`17 / 17` (`100%`)** memiliki `captured_at(LIVE_M20) < captured_at(GOAL_1_INSTANT)` dan **`first_goal_minute >= 21`** (rentang menit gol ke-1: **`21'` s.d. `49'`**, **`0` kasus `< 20'`**).
  - **Arah Sinyal:** **`17 / 17` (`100%`) SEARAH (`SAME_SIDE`, `0` konflik arah)**! Mekanisme mikrostrukturnya: pada menit `20` (`0-0`), `LIVE_M03` mem-fade dislokasi Favorit dengan memilih `pm_dog`; kemudian pada menit `21–49`, Favorit Pre-Match mencetak gol `1-0` sehingga `pm_dog` tertinggal `0-1` (`trail == pm_dog`) pada garis live yang kini bertambah murah `+0,50` s.d. `+1,25` bola bagi `pm_dog`, memicu `LIVE_M02` (`16` laga) atau `LIVE_S06` (`1` laga: `cid = 397949747` *Sportivo San Lorenzo II vs Sportivo Ameliano II*, `M03` Home `+1.75 @ 1.800` di `20'` -> `S06` Home `+1.75 @ 1.750` di `49'`, FT `1-2`, keduanya `win`).
  - **Nasib Lengkap Seluruh `65` Laga `LIVE_M03` Pasca-Menit 20:** `23` laga tetap `0-0` melewati cutoff menit `50` (tanpa `GOAL_1_INSTANT`), `1` laga `GOAL_1_INSTANT` *unsynced* (`0-0`), `13` laga `pm_dog` justru unggul `1-0` lebih dulu (`trail == pm_fav`, **`0` memicu `S06` atau `M02` lawan arah!**), dan `28` laga `pm_fav` mencetak gol `1-0` lebih dulu (`16` memicu `M02` searah, `1` memicu `S06` searah, `11` tidak mencapai ambang `M02`/`S06`).
  - **Implikasi Kritis Kausalitas *Streaming* bagi Desain Tahap 2 (`quant-modeler`):**
    1. Saat `LIVE_M20` tercapai di menit `20`, sistem **tidak dapat mengetahui masa depan** apakah gol ke-1 akan tercipta di menit `21–50`; maka di mode Opsi B, sinyal `LIVE_M03` memang dievaluasi seketika pada `LIVE_M20`.
    2. Ketika gol ke-1 kemudian tercipta (`21–50'`) pada `17` laga tersebut: di titik `LIVE_M20` performanya `59,38% EffWR` (`+17,00% ROI`), sedangkan di titik `GOAL_1_INSTANT` performanya melonjak menjadi **`79,41% EffWR` (`+50,00% ROI`)**! Lebih jauh lagi, pada `cid = 397949747` (`M03 -> S06`), sinyal `LIVE_M20` hanya berlabel `["OPSI_B"]` sedangkan sinyal `GOAL_1_INSTANT` (`LIVE_S06`) wajib berlabel `["OPSI_D", "OPSI_B"]` — sehingga **men-suppress `GOAL_1_INSTANT` akibat adanya sinyal `LIVE_M20` sebelumnya akan menghilangkan sinyal sah Opsi D (`LIVE_S06`)**!
    3. Meskipun secara empiris `0/65` mengalami konflik arah `M20 vs G1`, **secara aljabar teoretis di masa depan** konflik arah lintas-checkpoint *bisa* terjadi apabila: `LIVE_M03` memilih `pm_dog` di `LIVE_M20`, lalu `pm_dog` mencuri gol `1-0` (`trail == pm_fav`), dan kebetulan `pm_fav` memiliki Pre-Match Alert valid (`V3_WK_E2` / `SNIPER_TB02_TB01` -> memicu `LIVE_S06` ke arah `pm_fav`) atau `disloc_home` berbalik ekstrem `>= +0.30` melawan `pm_dog` (memicu `LIVE_M02` ke arah `pm_fav`). Tahap 2 wajib menetapkan kebijakan eksplisit untuk kasus lintas-checkpoint searah (konfirmasi *Buy-the-Dip* dengan penanda `prior_live_alert` di kartu Telegram) vs kasus teoretis lintas-checkpoint berlawanan arah!

#### 4. Audit Kasus (c) — Irisan Sinyal Pre-Match Alert (`PRE_10M`) dengan Sinyal Live (`LIVE_S06`, `LIVE_M03`, `LIVE_M02`)
Pada populasi `2.205` laga `dataset_live_full.json`, distribusi keputusan `PRE_10M` (`P2`) adalah: **`138` laga Valid Alert terkirim** (`132` `SINGLE_SIGNAL` + `6` `SAME_SIDE_CONFLUENCE`), **`3` laga `OPPOSITE_SIDE_CONFLICT`** (disupresi di `PRE_10M`), dan **`2.064` laga `NO_SIGNAL`**.
- **Nasib Seluruh `138` Laga Pre-Match Valid Alert saat Memasuki Fase Live (`GOAL_1_INSTANT`):**
  - `59` laga (`42,75%`): tim pilihan Pre-Match **unggul lebih dulu `1-0`** (`leading_side == alert_side`).
  - **`39` laga (`28,26%`):** tim pilihan Pre-Match **kebobolan lebih dulu `0-1`** (`trailing_side == alert_side`, `is_score_synced == True`) -> **100% ditangkap menjadi sinyal `LIVE_S06` (*Buy the Dip*)!** *(Rincian asal aturan Pre-Match pada ke-39 laga `LIVE_S06`: `V3_OVR_E5 = 15`, `V3_WK_E1 = 14`, `V3_WK_E2 = 7`, `SNIPER_TB02_TB01 = 2`, dan konfluensi `V3_OVR_E5 + SNIPER_TB02_TB01 = 1` [`cid=396462155`]; peran pre-match sisi terpilih: `26 pm_dog`, `9 pm_fav`, `4 pm_dnb`).*
  - `38` laga (`27,54%`): tidak terjadi gol hingga cutoff menit `50` (tanpa `GOAL_1_INSTANT`).
  - `2` laga (`1,45%`): `GOAL_1_INSTANT` terekam `0-0` (*unsynced* VAR/retry), disaring dengan benar oleh `is_score_synced_with_goal_tag`.
- **Matriks Irisan `PRE_10M` terhadap Masing-Masing Strategi Live Opsi B (`142` Laga Unik):**
  - **`LIVE_S06` (`39` laga):** **`39 / 39` (`100%`)** memiliki Pre-Match Valid Alert **SEARAH (`SAME_SIDE`)** karena definisi predikatnya; `0` lawan arah, `0` dari `OPPOSITE_SIDE_CONFLICT`.
  - **`LIVE_M03` (`65` laga):** `63` laga `NO_SIGNAL` di `PRE_10M`, dan **`2` laga memiliki Pre-Match Valid Alert SEARAH (`SAME_SIDE`)** (`0` lawan arah): `cid = 397757529` (*Paysandu U20 vs Pedreira U20*, `V3_OVR_E5` `'away'`) dan `cid = 397949747` (*Sportivo San Lorenzo II vs Sportivo Ameliano II*, `V3_OVR_E5` `'home'`, yang kemudian juga memicu `LIVE_S06` di menit `49`).
  - **`LIVE_M02` (`57` laga):** `54` laga `NO_SIGNAL` di `PRE_10M`, **`2` laga Pre-Match Valid Alert SEARAH** (persis `2` laga irisan `S06 ∩ M02`: `395676312` & `396877505`), dan tepat **`1` laga Pre-Match Valid Alert BERLAWANAN ARAH (`OPP_TO_PM`)**:
    - **Anatomi `cid = 397631038` (*Nantes vs Nueillaubiers*, Coupe de France, FT `3-1`):** Pada `PRE_10M`, `SNIPER_TB02_TB01` memicu **FOLLOW `'home'` (`Nantes -3.25 @ 1.835`)** (`pre_10m_main_line = -3.50 balanced` — kalah di FT `3-1`). Pada menit `42`, Nantes mencetak gol `1-0`, tetapi pasar live `GOAL_1_INSTANT` menetapkan `main_line = -3.25` (`l_rem = -2.25` vs `exp_rem = -1.8666` -> `disloc_home = -0.3834 <= -0.30`, `std_live_5_6`), sehingga `LIVE_M02` mem-fade dislokasi ekstrem tersebut dengan memilih **FOLLOW `'away'` (`Nueillaubiers +3.25 @ 1.805`)** — dan sinyal Live tersebut **MENANG PENUH (`+0,805u`)** pada skor akhir `3-1`!
  - **Total Gabungan Opsi B (`142` Laga) vs `PRE_10M`:** **`41 / 142` (`28,87%`)** pertandingan Opsi B sudah pernah mengirim pesan Telegram Pre-Match Alert pada `PRE_10M` (`40` searah + `1` berlawanan arah), sedangkan **`101 / 142` (`71,13%`)** adalah pertandingan baru yang memiliki `prematch_alert_rules == []` (`0` irisan dengan 3 laga `OPPOSITE_SIDE_CONFLICT` Pre-Match).
- **Verifikasi Tidak Ada Benturan dengan 4 Anti-Sinyal Live (`ANTI_L1`–`ANTI_L4`):** Pada seluruh `S06` (`39`), `M03` (`65`), dan `M02` (`57`), jumlah pemicuan ke sisi yang dilarang `ANTI_L1..L4` pada checkpoint yang sama adalah **`0 / 161` (`0,00%`)** — justru ketiganya secara struktural bertaruh melawan jebakan publik (`27`, `34`, dan `85` kali berlawanan arah dengan sisi `avoid_side`!).

---

### C. Definisi Variabel & Struktur Input *Real-Time Zero-Skew* dari Tabel Mentah Supabase

Telah diverifikasi melalui skrip prototipe offline terhadap seluruh **`2.205` pertandingan** dan **`13.645` checkpoint live** di `dataset_live_full.json` bahwa penurunan langsung dari skema 4 tabel mentah (`matches`, `tracking_state`, `odds_snapshots`, `goal_events`, `rule_evaluations`) menghasilkan **`0` selisih (`0 / 2.205` trigger/line/odds/sub-flag mismatch & `0 / 13.645` feature mismatch)** apabila mematuhi urutan rumus dan pembulatan presisi berikut:

#### 1. Titik Hook Runtime & Anggaran Query Hemat Egress di `CheckpointTrackerWorker._process_single_live_game`
- Evaluasi Live **HANYA** dipanggil di dalam `async with self._get_match_lock(const_id)` sesaat setelah `capture_checkpoint_snapshot(..., checkpoint_tag=tag, phase="live")` mengembalikan `saved == True` dan `state.mark_checkpoint_completed(tag)` dipanggil, khusus untuk **`tag in ("LIVE_M20", "GOAL_1_INSTANT")`** (dan jika mode aktif adalah `OPSI_D` saja, `LIVE_M20` bahkan dapat dilewati langsung di RAM dengan **`0` query DB**!).
- **Kebutuhan Data Input Minimal:**
  1. `match` (`const_id`, `league_name`, `country_name`, `home_team`, `away_team`, `kickoff_ts`, `events_count`) & `existing_raw` (`tracking_state`) — **sudah tersedia di RAM (`fresh`)**.
  2. `odds_snapshots` khusus `checkpoint_tags = ["PRE_10M", tag]` dan `const_ids = [const_id]` — **1 query terindeks ringan** (`<= 6` baris ≈ `1 KB`; atau bahkan baris `tag` yang baru disimpan dapat diteruskan langsung dari memori `capture_checkpoint_snapshot` sehingga hanya butuh `PRE_10M` bila belum di-cache di `tracking_state`!).
  3. `first_goal_minute` — diambil dari `goal_events` (`goal_number == 1`) yang baru saja dideteksi pada tick `on_goal_detected` di memori atau tersimpan di `tracking_state` / `goal_events` untuk `const_id` tersebut.
  4. `rule_evaluations` untuk `const_id` — hanya ditarik sebagai penjaga idempotensi Lapis-2 sebelum kirim Telegram / insert DB (dan fallback status `PRE_10M` bagi laga *in-flight* pra-upgrade).

#### 2. Rumus Eksak Derivasi Fitur *Zero Train-Serve Skew* (`EPSILON = 1e-9`)
1. **Seleksi Baris `main_balanced_line` Deduped per Checkpoint (`PRE_10M` & `tag`):**
   - Dari baris `odds_snapshots` milik `(const_id, checkpoint_tag)`, ambil batch dengan `captured_at` terbaru (`max(captured_at)`), lalu pilih baris dengan `is_main_balanced == True` (fallback deterministik: `min(batch, key=lambda r: (float(r['odds_diff']), abs(float(r['handicap_line']))))`).
   - Jika baris `PRE_10M` tidak tersedia (mis. laga ditemukan terlambat tanpa `PRE_10M`): `pre_10m_main_line = None` -> `LIVE_M03` dan `LIVE_M02` melakukan *graceful skip* (`disloc_home = None`), sedangkan `LIVE_S06` otomatis tidak memenuhi syarat karena `PRE_10M` tidak pernah dievaluasi.
2. **Anchor Pre-Match (`PRE_10M`) & Hari Kalender WIB (`day_type`):**
   - `L_pre10 = float(p10_main["handicap_line"])` (perspektif Home).
   - `pre_10m_main_balance_label = str(p10_main["market_balance_label"])` (`'balanced'` atau `'skewed'`).
   - `prematch_favorite_side`: `'dnb'` jika `abs(L_pre10) <= EPSILON`, `'home'` jika `L_pre10 < 0.0`, `'away'` jika `L_pre10 > 0.0`.
   - `prematch_underdog_side`: `'away'` jika `prematch_favorite_side == 'home'`, `'home'` jika `prematch_favorite_side == 'away'`, selain itu `None`.
   - `day_type = classify_day_type_wib(match["kickoff_ts"])` (`'weekend'` untuk Jumat `>= 12:00 WIB` s.d. Senin `<= 12:00 WIB`, selain itu `'normal_day'`).
3. **Null-Safe `match_minute` (`get_safe_match_minute`) & Fraksi Sisa Waktu ($\tau_t$, `rem_time_fraction`):**
   - Untuk filter predikat menit (`minute >= 16` pada `LIVE_M02`):
     $$\text{safe\_minute} = \text{cp.match\_minute} \;\text{jika tidak None, selain itu}\; \text{first\_goal\_minute} \;\text{(dari }\texttt{goal\_events[goal\_number=1]}\text{)}$$
     *(Menangani kasus nyata seperti `const_id = 396715177` di mana `GOAL_1_INSTANT.match_minute` bernilai `None` di payload `gameEvents` sementara `goal_events` mencatat `minute_scored = 1`).*
   - Untuk perhitungan peluruhan waktu linier $\tau_t$ (**WAJIB dibulatkan `4` desimal sebelum dikalikan `L_pre10` agar 100% identik dengan `dataset_live_full.json`!**):
     - Jika `cp.match_minute is not None`: $m_{\text{eff}} = \text{float}(\text{cp.match\_minute})$.
     - Jika `cp.match_minute is None`: pada `LIVE_M20` gunakan $m_{\text{eff}} = 20.0$; pada `GOAL_1_INSTANT` gunakan `float(first_goal_minute)` bila ada, fallback `1.0`.
     - Rumus eksak:
       $$\tau_t = \text{round}\!\left(\max\!\left(0.05,\; \frac{90.0 - \min(m_{\text{eff}},\, 85.0)}{90.0}\right),\; 4\right)$$
4. **Dislokasi Garis Live Formula A (`line_dislocation_home`):**
   - Dengan $L_{\text{live}} = \text{float}(\text{live\_main}[\text{"handicap\_line"}])$ dan skor berjalan $(S_H, S_A)$ dari baris `live_main`:
     $$L_{\text{rem, Home}} = \text{round}\!\big(L_{\text{live}} + (S_H - S_A),\; 4\big)$$
     $$L_{\text{rem, exp, Home}} = \text{round}\!\big(\tau_t \times L_{\text{pre10}},\; 4\big)$$
     $$\Delta L_{\text{disloc, Home}} = \text{round}\!\big(L_{\text{rem, Home}} - L_{\text{rem, exp, Home}},\; 4\big)$$
   - Interpretasi arah fade: bila $\Delta L_{\text{disloc, Home}} < 0$ (pasar live terlalu pro-Home melampaui ekspektasi linier), `fade_side = 'away'`; bila $\Delta L_{\text{disloc, Home}} > 0$ (terlalu pro-Away), `fade_side = 'home'`. Syarat ambang: `abs(disloc_home) >= 0.30 - EPSILON`.
5. **Klasifikasi Tier Margin Live (`live_margin_tier`):**
   - Dari `m_live = float(live_main["margin_pct"])`:
     - `m_live <= 5.0 + EPSILON` $\rightarrow$ `'ultra_tight_le5'`
     - `5.0 + EPSILON < m_live <= 6.0 + EPSILON` $\rightarrow$ `'std_live_5_6'`
     - `6.0 + EPSILON < m_live <= 7.0 + EPSILON` $\rightarrow$ `'elevated_6_7'`
     - `m_live > 7.0 + EPSILON` $\rightarrow$ `'skewed_gt7'`
   - Filter `tier_5_7` pada `LIVE_M03`, `LIVE_M02`, dan sub-flag `LIVE_M07` adalah: `live_margin_tier in ('std_live_5_6', 'elevated_6_7')`.
6. **Sinkronisasi Skor Gol (`is_score_synced_with_goal_tag`) & `trailing_side` di `GOAL_1_INSTANT`:**
   - Pada `GOAL_{N}_INSTANT`: `is_score_synced_with_goal_tag = ((score_home + score_away) >= N)` -> khusus `GOAL_1_INSTANT`, wajib `(score_home + score_away) >= 1` (menyaring `40` kasus skor `0-0` akibat gol dianulir VAR saat retry pasar terkunci).
   - Selain itu wajib `score_home != score_away`: jika `score_home > score_away` maka `leading_side = 'home'`, `trailing_side = 'away'`; jika `score_away > score_home` maka `leading_side = 'away'`, `trailing_side = 'home'`; jika `score_home == score_away` (`1-1` akibat gol ke-2 cepat saat retry), `trailing_side = None` (*skip*).
7. **Resolusi Status Pre-Match Alert (`PRE_10M`) Tanpa Re-Evaluasi Duplikat:**
   - **Perkaya `PRE_10M` State (`CheckpointTrackerWorker._evaluate_and_dispatch_pre10m_alerts`):** Saat menyimpan hasil `PRE_10M` ke `merged_state`, tambahkan `"prematch_alert_side": portfolio.predicted_side` (`'home'` | `'away'` | `None`), `"prematch_line_at_trigger_home": portfolio.line_at_trigger_home`, dan `"prematch_odds_at_trigger": portfolio.odds_at_trigger` mendampingi `prematch_alert_decision` dan `prematch_alert_rules` yang sudah ada.
   - **Lookup Bertingkat O(1) saat `GOAL_1_INSTANT`:**
     - **Lapis 1 (RAM `tracking_state`, `0` query DB):** Baca `pm_dec = tracking_state.get("prematch_alert_decision")`. Jika `pm_dec not in ("SINGLE_SIGNAL", "SAME_SIDE_CONFLUENCE")` (`~93,7%` populasi laga!), langsung pastikan `LIVE_S06` tidak aktif tanpa query apa pun. Jika `pm_dec in ("SINGLE_SIGNAL", "SAME_SIDE_CONFLUENCE")` dan `tracking_state.get("prematch_alert_side") in ("home", "away")`, gunakan langsung nilai tersebut!
     - **Lapis 2 (Kompatibilitas Laga *In-Flight* Pra-Upgrade):** Hanya jika `pm_dec in ("SINGLE_SIGNAL", "SAME_SIDE_CONFLUENCE")` tetapi `prematch_alert_side` belum tertulis di `tracking_state`, baca `predicted_side` dari baris `public.rule_evaluations` milik `const_id` yang memiliki `triggered_checkpoint == 'PRE_10M'` dan `not conflict_suppressed` (**tanpa** menjalankan ulang `evaluate_prematch_alert_portfolio` dan **tanpa** pernah mengirim/menyimpan ulang sinyal `PRE_10M`!).

---

### D. Kontrak Penyimpanan `public.rule_evaluations`, Koeksistensi Idempotensi `tracking_state`, Label `matched_options`, & Kompatibilitas *Silent FT Settlement*

#### 1. Pemetaan Kolom `public.rule_evaluations` untuk Sinyal Live (100% Kompatibel `src/db/schema.sql` Tanpa Migrasi DDL)
| Kolom `public.rule_evaluations` | Nilai Kontrak Sinyal Live (`LIVE_M20` / `GOAL_1_INSTANT`) | Jaminan Kompatibilitas |
| :--- | :--- | :--- |
| `const_id` | `int(match['const_id'])` | Foreign key ke `public.matches(const_id)` |
| `rule_name` | Kode kanonik pendek atau penuh yang konsisten: `'LIVE_S06'` / `'LIVE_M03'` / `'LIVE_M02'` *(catatan: sub-varian `LIVE_M06` & `LIVE_M07` dicatat di `analysis_factors.sub_triggers` pada baris `LIVE_S06` agar tidak menggandakan eksposur settlement dengan induknya, selaras dengan pola `SNIPER_TB02_TB01` & `SUPER_DD_GT_020` pada Pre-Match!)* | Unik per `(const_id, rule_name, triggered_checkpoint)` |
| `rule_version` | `'1.0.0-live'` *(membedakan generasi aturan Live dari `'4.0.0'` Pre-Match)* | `TEXT NOT NULL` |
| **`triggered_checkpoint`** | **`'LIVE_M20'`** *(untuk `LIVE_M03`)* atau **`'GOAL_1_INSTANT'`** *(untuk `LIVE_S06`, `LIVE_M02`)* | Kunci pemisah utama dari `'PRE_10M'`! |
| `predicted_side` | `'home'` atau `'away'` | `CHECK (predicted_side IN ('home', 'away'))` |
| **`line_at_trigger`** | **WAJIB perspektif HOME (`round(float(live_main["handicap_line"]), 2)`)** — contoh pada `cid=395676312` (`predicted_side='away'`), simpan `-2.25` (perspektif Home), sedangkan `+2.25` (perspektif tim terpilih Away) disimpan di `analysis_factors.picked_side_handicap`! | **100% kompatibel langsung dengan Formula A `settle_asian_handicap_outcome`!** |
| `odds_at_trigger` | `round(float(live_main[f"odds_{predicted_side}"]), 4)` | `NUMERIC(8,4)` |
| `outcome` | `'pending'` saat trigger -> di-update ke `'win' \| 'half_win' \| 'push' \| 'half_lose' \| 'lose'` saat FT `external_api` | `CHECK` constraint aman |
| `analysis_factors` | JSONB terstandarisasi memuat `signal_phase: "live"`, `matched_options`, `sub_triggers`, `qa_signal_class`, `execution_latency_tier`, `dislocation_metrics`, konteks `prematch_alert`, dan status pengiriman Telegram | Diperkaya *in-place* saat *silent FT settlement* |

#### 2. Struktur Kontrak JSONB `analysis_factors` Sinyal Live & Label Keanggotaan Opsi (`matched_options`)
Setiap baris evaluasi Live dan agregator portofolio checkpoint Live wajib menyertakan:
- **`"signal_phase": "live"`** (pembeda eksplisit terhadap baris Pre-Match).
- **`"matched_options"`:**
  - **`["OPSI_D", "OPSI_B"]`** jika `LIVE_S06` terpicu (baik sendiri maupun konfluensi `LIVE_S06 + LIVE_M02` di `GOAL_1_INSTANT`, karena Opsi D adalah 100% subset Opsi B).
  - **`["OPSI_B"]`** jika hanya `LIVE_M03` (`LIVE_M20`) atau hanya `LIVE_M02` (`GOAL_1_INSTANT`) yang terpicu tanpa `LIVE_S06`.
- **`"sub_triggers"` pada `LIVE_S06`:** daftar `["LIVE_M07_TIER_5_7"]`, `["LIVE_M06_WEEKEND"]`, keduanya `["LIVE_M07_TIER_5_7", "LIVE_M06_WEEKEND"]`, atau `[]`.
- **Metadata Kejujuran QA & Eksekusi (Wajib Ditampilkan Jujur di Kartu Telegram):**
  - `qa_signal_class`: `"LIVE_STRUCTURAL_OOS_CONFIRMED"` (`LIVE_S06`) vs `"LIVE_EXPLORATORY_DATA_MINED"` (`LIVE_M03`, `LIVE_M02`).
  - `execution_latency_tier`: `"HUMAN_STABLE"` (`LIVE_M20`) vs `"LATENCY_SENSITIVE_POST_GOAL"` (`GOAL_1_INSTANT`).
  - `overfit_risk_warning`, `data_snooping_warning`, `low_sample_warning`, `prematch_alert_dependency`.
- **Konteks Pasar Live & Pre-Match:**
  - `score_home`, `score_away`, `score_str`, `match_minute`, `first_goal_minute`, `rem_time_fraction`, `live_rest_of_match_line_home`, `expected_rem_line_linear_home`, `line_dislocation_home`, `live_margin_pct`, `live_margin_tier`, `market_source`, `pre_10m_main_line_home`, `pre_10m_main_balance_label`, `prematch_favorite_side`, `prematch_alert_decision`, `prematch_alert_rules`, `prematch_alert_side`, serta `prior_live_alert` (jika `LIVE_M20` sudah memicu sinyal lebih dulu pada `const_id` yang sama).
  - `telegram_sent`, `telegram_message_id`, `telegram_chat_id`, `telegram_sent_at`, `telegram_error`.

#### 3. Tiga Penjaga Kritis Anti-Bug Koeksistensi Pre-Match + Live (WAJIB Dipatuhi Tahap 2, 3, & 4!)

> **[PERINGATAN ARSITEKTUR KRITIS — 3 POTENSI BUG KOEKSISTENSI YANG WAJIB DICEGAH]**
>
> 1. **Isolasi Idempotensi Lapis-1 di `matches.tracking_state` (Jangan Campur Flag Pre-Match & Live!):**
>    - Flag Pre-Match (`prematch_alert_evaluated`, `prematch_alert_decision`, `prematch_alert_rules`, `prematch_alert_side`, `prematch_telegram_sent`) **dilarang disentuh** oleh loop Live.
>    - Gunakan key khusus Live berbasis checkpoint di `tracking_state`:
>      - `"live_alert_evaluated_checkpoints": ["LIVE_M20", "GOAL_1_INSTANT"]` (mencegah evaluasi ganda pada checkpoint live yang sama, tanpa memblokir `GOAL_1_INSTANT` sesudah `LIVE_M20`!).
>      - `"live_alert_rules": ["LIVE_M03", ...]` (akumulasi daftar kode aturan live yang terpicu pada laga tersebut; `[]` bila dievaluasi namun tidak memicu sinyal).
>      - `"live_telegram_sent_checkpoints": ["LIVE_M20", ...]` (audit pengiriman Telegram per checkpoint live).
>
> 2. **Isolasi Idempotensi Lapis-2 saat Cek `telegram_sent` di `public.rule_evaluations` (`41/142` Laga Opsi B & `100%` Laga Opsi D!):**
>    - Pada `CheckpointTrackerWorker._evaluate_and_dispatch_pre10m_alerts` (baris `322–331`), pengecekan `prior_sent_row` saat ini mencari sebarang baris di `existing_evals` dengan `analysis_factors.telegram_sent == True`.
>    - Pada **`39 / 39` (`100%`) laga Opsi D (`LIVE_S06`)** dan **`41 / 142` (`28,87%`) laga Opsi B**, tabel `public.rule_evaluations` untuk `const_id` tersebut **SUDAH memiliki baris `triggered_checkpoint = 'PRE_10M'` dengan `telegram_sent = True`**!
>    - Oleh karena itu, ketika mengevaluasi idempotensi pengiriman Telegram Live pada checkpoint `cp_tag` (`'LIVE_M20'` atau `'GOAL_1_INSTANT'`), filter `prior_sent_row` **WAJIB membatasi `row.get("triggered_checkpoint") == cp_tag`** (dan deduplikasi insert DB tetap memakai pasangan `(rule_name, triggered_checkpoint)` tanpa `ON CONFLICT` agar bebas error PostgreSQL `42P10` karena `idx_rule_evaluations_const_rule` non-unik)!
>
> 3. **Perbaikan Wajib *Zero-Egress Fast-Skip* pada `settle_pending_rule_evaluations_for_match` (`101 / 142` = `71,13%` Laga Opsi B!):**
>    - Di `src/rules/prematch_alert_rules.py` baris `1100–1103`, fungsi `settle_pending_rule_evaluations_for_match` saat ini langsung `return 0` apabila `tracking_state["prematch_alert_rules"] == []`!
>    - Padahal, pada **`101 / 142` (`71,13%`) pertandingan Opsi B** (`63` laga `LIVE_M03` dan `54` laga `LIVE_M02` tanpa sinyal Pre-Match), `tracking_state["prematch_alert_rules"]` memang bernilai **`[]`**, sementara terdapat baris `pending` Live di `public.rule_evaluations`!
>    - **Kontrak Perbaikan Wajib:**
>      - *Zero-Egress Fast-Skip* di `settle_pending_rule_evaluations_for_match` **HANYA** boleh melakukan `return 0` tanpa query DB apabila **KEDUANYA** terbukti kosong di `tracking_state`: `prematch_alert_rules == []` **DAN** `not tracking_state.get("live_alert_rules")` (ketika semua checkpoint yang relevan telah dievaluasi tanpa pemicuan).
>      - Demikian pula di `FTSettlementWorker.settle_awaiting_matches` (`src/workers/ft_settlement_worker.py` baris `1279`), penandaan `updated_state["rule_settlement_deferred"] = "awaiting_verified_external_api_ft"` saat `score_source == "1xbet_fallback"` wajib aktif bila `updated_state.get("prematch_alert_rules") or updated_state.get("live_alert_rules")`.
>      - Ketika `score_source == 'external_api'`, satu panggilan `settle_pending_rule_evaluations_for_match` otomatis men-settle **seluruh** baris `'pending'` milik `const_id` tersebut (baik `'PRE_10M'`, `'LIVE_M20'`, maupun `'GOAL_1_INSTANT'`) menggunakan Formula A `settle_asian_handicap_outcome(predicted_side, line_at_trigger, ft_h, ft_a)` secara *silent* (**`0` notifikasi Telegram saat FT**)!


---

## 14. Kontrak Data & Skema Integrasi Cross-Bookmaker Zeus vs 1xBet (Opsi A — Checkpoint Sinkron) (`data-analyst`)

Berdasarkan observasi operasional dan eksplorasi langsung endpoint API Zeus terhadap daemon produksi 1xBet (`MIN_EVENTS_COUNT = 350`, proxy dedicated `PROXY_URL` khusus 1xBet), tahap pengumpulan data paralel difokuskan pada **Opsi A (Checkpoint Sinkron)** — yaitu merekam snapshot Zeus tepat pada checkpoint yang sama dengan 1xBet tanpa mengubah `odds_snapshots` maupun mesin sinyal 1xBet yang berjalan.

### A. Konfigurasi Lingkungan & Jalur Jaringan (`Direct Wi-Fi` vs `PROXY_URL`)
- **`PROXY_URL` KHUSUS 1xBet:** Seluruh request ke API Zeus **dilarang** memakai `PROXY_URL`; Zeus dipanggil melalui koneksi Wi-Fi langsung (`urllib.request.urlopen`).
- **Variabel `.env` Baru:**
  - `ZEUS_ENABLED` (`bool`, default `true`)
  - `ZEUS_API_URL` (`str`, default `https://queennew-prod.llkkbbzz22.com/api`; token juga kompatibel lintas subdomain seperti `queennew-prod.jjsskktt.com/api`)
  - `ZEUS_TOKEN` (`str`, *single-session token* Zeus)
  - `ZEUS_EVENTS_HASH` (`21a58973cc890d563921d09e95f3c778c13deb6c4b30720b21f1a668848ecec4`)
  - `ZEUS_RESULTS_HASH` (`6c365ca0c96a8ad646bf584502ac39c7c27b7454ea4ddf7e91a0dca4bc25ee02`)
  - `ZEUS_ODDS_HASH` (`a7b8c2d3084b3d374e3e9f869c7986a21f242d4d26cd566cc8b692f84e019731`)
  - `ZEUS_TIMEOUT_SEC` (`12.0`), `ZEUS_CATALOG_TTL_PREMATCH_SEC` (`300.0`), `ZEUS_CATALOG_TTL_LIVE_SEC` (`45.0`), `ZEUS_MATCH_SIMILARITY_THRESHOLD` (`75.0`), `ZEUS_TOKEN_ALERT_COOLDOWN_SEC` (`14400.0`)

### B. Kontrak Endpoint Apollo Persisted Queries Zeus
1. **`EventsQuery` (`sha256Hash = 21a58973cc890d563921d09e95f3c778c13deb6c4b30720b21f1a668848ecec4`):**
   - Parameter: `sport="Soccer"`, `filter={"presetFilter": "Live"|"NonLive", "date": "All"}` *(juga menerima `presetFilter="All", date="Today"`)*, `oddsCategory="All"`, `timeZone="UTC__4"`, `lang="ID_ID"`, `token=ZEUS_TOKEN`.
   - Field identitas & state terverifikasi:
     - `id` (`int`, Zeus event ID), `eventCode` (`str`), `isLive` (`bool`)
     - `homeTeam.teamName`, `awayTeam.teamName` *(catatan: kandang netral memakai akhiran `" (n)"`, mis. `"Shanghai Port (n)"`, wajib dibersihkan saat matching)*
     - `tournament.id`, `tournament.tournamentName`, `tournament.tournamentSize` (`"Big"`, `"Medium"`, `"Small"`), `tournament.sport.sportType` (`"Soccer"`)
     - **`realKickoffTime`:** string ISO tanpa offset namun berskala **`UTC-4`** (`+4 jam = UTC`). Uji langsung terhadap 1xBet menghasilkan selisih `0.0 menit` pada laga Live maupun Pre-Match.
     - **`mainMarketEventResult`:** `liveHomeScore`, `liveAwayScore`, `liveHandicapType` (`"Home"`|`Away`|`"Unknown"`), `nonLiveHandicapType`, `extraInfo` (`period`: `1`=1H, `2`=2H, `5`=HT; `periodStartTime` dalam `UTC-4`; `homeRedCards`; `awayRedCards`; `injuryTime`).
2. **`EventResultsQuery` (`sha256Hash = 6c365ca0c96a8ad646bf584502ac39c7c27b7454ea4ddf7e91a0dca4bc25ee02`):**
   - Mengembalikan ringkasan `id` + `eventResults` (skor per `marketGroup`).
3. **`OddsQuery` (`sha256Hash = a7b8c2d3084b3d374e3e9f869c7986a21f242d4d26cd566cc8b692f84e019731`):**
   - Parameter: `id=<zeus_event_id>`, `filter="Live"|"NonLive"`, `marketFilter="All"`, `oddsCategory="All"`, **`priceStyle="Euro"`** *(langsung mengembalikan odds **Decimal** setara 1xBet!)*, `lang="ID_ID"`, `token=ZEUS_TOKEN`.
   - Filter **Full-Time Asian Handicap** pada `data.eventOdds`:
     - `marketType == "Handicap"`
     - `eventResult.marketGroup.id == 0` *(mengeluarkan Corner `126`, Gol Ke-N `308`, Babak 1 `FH_Handicap`)*
     - `status == "Running"` *(atau tidak suspended/locked)*
     - `prices`: option `"h"` (`odds_home > 1.0`) dan `"a"` (`odds_away > 1.0`), `point` (`float`).
   - Bukti konversi nyata pada sampel terverifikasi:
     - *Pre-Match zero-crossing:* `Everton vs Fulham` (`10874744`, `nonLiveHandicapType="Home"`): `pt=+0.50 -> -0.50 (2.44/1.62)`, `pt=+0.25 -> -0.25 (2.06/1.87)`, `pt=0 -> 0.00 (1.71/2.28)`, **`pt=-0.25 -> +0.25 (1.50/2.75)`**.
     - *Pre-Match voor diff:* `PSS Sleman vs Persita Tangerang` (`ec=1052`): 1xBet MAIN `+0.50 (1.87/1.73)` vs Zeus MAIN `+0.75 (1.86/1.95)` dan `+0.50 (1.96/1.62)`.
     - *Live reset-to-0:0:* `Kashiwa Reysol vs Avispa Fukuoka` (skor `1-0`): Zeus `pt=+0.25` (`-0.25` sisa laga) setara `1xBet -1.25` (`-0.25 - (1 - 0)`); `Persebaya Surabaya vs Persib Bandung` (skor `0-0`): Zeus `pt=-0.25` (`+0.25`) sama dengan `1xBet +0.25`.

### C. Kontrak Match Linking 1xBet ↔ Zeus (`const_id <-> zeus_event_id`)
1. Katalog `EventsQuery` di-cache di RAM dengan TTL (`45 detik` Live, `300 detik` Pre-Match `NonLive+All`) terlindungi `asyncio.Lock` agar `Semaphore(8)` tidak membanjiri API Zeus.
2. Aturan pencocokan 1-ke-1:
   - **Fast-path:** Jika `tracking_state["zeus_event_id"]` sudah tersimpan pada `const_id`, cek event ID tersebut di katalog terlebih dahulu.
   - **Matching heuristik ketat:** selisih `|zeus_kickoff_utc - 1xbet_kickoff_utc| <= 90 menit`, membersihkan suffix netral `"(n)"` sebelum memanggil `compute_team_similarity`, syarat `min(sim_home, sim_away) >= 75.0`, **ditambah guard anti-tertukar** (`sim_home + sim_away > sim_home_vs_away + sim_away_vs_home`).
   - ID Zeus (`zeus_event_id`, `zeus_match_similarity`) disimpan ke `matches.tracking_state` melalui PATCH `update_match_state` yang sudah berjalan (`0` query ekstra).

### D. Lifecycle `ZEUS_TOKEN` & Peringatan Telegram (`UNAUTHENTICATED`)
- Sesi Zeus menggunakan model *single-session* (token mati jika akun login di perangkat lain atau logout).
- Saat response GraphQL memuat `errors[i].message == "UNAUTHENTICATED"` (atau HTTP 401/403 token ditolak), client melempar `ZeusUnauthenticatedError`.
- Worker mengirim **maksimal 1 alert peringatan ke Telegram per jendela cooldown** (`ZEUS_TOKEN_ALERT_COOLDOWN_SEC`, default `14400s` / 4 jam) tanpa membocorkan isi `ZEUS_TOKEN`, dan mereset flag cooldown otomatis begitu fetch berikutnya kembali sukses. **Tidak ada alert sinyal betting baru** pada fase pengumpulan data ini.

### E. Skema Tabel Baru Supabase: `public.zeus_odds_snapshots`
Disimpan di tabel terpisah (`src/db/schema_zeus.sql` & `src/db/schema.sql`) dengan Foreign Key `const_id REFERENCES public.matches(const_id) ON DELETE CASCADE` menggunakan `Prefer: return=minimal`:
- Kolom identitas & sinkronisasi: `id` (`BIGSERIAL PK`), `const_id`, `zeus_event_id`, `captured_at`, `checkpoint_tag`, `phase` (`'pre_match'|'live'`), `capture_delta_ms`, `match_similarity`, `tournament_size`
- Kolom skor & waktu: `zeus_match_minute`, `zeus_score_home`, `zeus_score_away`, `ox_score_home`, `ox_score_away`, `score_synced` (`BOOLEAN`)
- Kolom harga & garis Zeus: `zeus_raw_point`, `handicap_line_remaining`, `handicap_line_full`, `odds_home`, `odds_away`, `odds_diff`, `margin_pct`, `prob_home_novig`, `is_main_balanced`, `market_balance_label`
- Kolom perbandingan langsung terhadap 1xBet: `ox_main_handicap_line`, `ox_main_odds_home`, `ox_main_odds_away`, `voor_diff_main`, `same_line_ox_odds_home`, `same_line_ox_odds_away`, `odds_home_diff`, `odds_away_diff`, `prob_home_novig_diff`, `margin_diff_pct`
- Kolom audit mentah: `zeus_meta` (`JSONB` — `extraInfo`, `nonLiveHandicapType`, `liveHandicapType`, `oddsId`, `period`).


### F. Pembaruan Format Harga Native Indo (`priceStyle="Indo"`) & Kontrak Keep-Alive Heartbeat (`/api/Auth/heartbeat`)
- **Alasan Perubahan `priceStyle` dari `"Euro"` ke `"Indo"`:**
  - Data nyata pada laga Live `10944288` (*Yenisey Krasnoyarsk vs Ural Yekaterinburg*) membuktikan `priceStyle="Euro"` dibulatkan 2 desimal (`pt=-0.5`: `1.89 / 1.97`; `pt=-0.25`: `2.21 / 1.70`), sedangkan `priceStyle="Indo"` menyimpan resolusi penuh kei (`pt=-0.5`: `-1.12 / -1.03`; `pt=-0.25`: `+1.21 / -1.42`).
  - Pembulatan `Euro` 2 desimal menghilangkan sensitivitas kenaikan/penurunan *kei* `0.01` poin (misalnya Indo `-1.33` [$1.7519$] dan `-1.34` [$1.7463$] sama-sama tercetak `1.75` pada `Euro`).
- **Kolom Database Baru pada `public.zeus_odds_snapshots`:**
  - Menambahkan `odds_home_indo NUMERIC(8,4)` dan `odds_away_indo NUMERIC(8,4)` untuk menyimpan nilai asli format Indo secara utuh, sementara `odds_home` & `odds_away` tetap diisi konversi Decimal `4` desimal guna menjaga paritas kalkulasi *no-vig*, *margin*, dan `odds_*_diff` terhadap 1xBet.
  - Skrip migrasi `src/db/schema_zeus.sql` wajib menyertakan `ALTER TABLE ... ADD COLUMN IF NOT EXISTS odds_home_indo / odds_away_indo` agar aman dijalankan baik pada table baru (*Primary*) maupun table yang sudah ada (*Backup*).
- **Kontrak Keep-Alive Heartbeat (`/api/Auth/heartbeat`):**
  - Terdeteksi dari DevTools browser endpoint penjaga sesi: `POST https://sportsbook-auth.llkkbbzz22.com/api/Auth/heartbeat` (`Origin`/`Referer`: `https://sports-sbomaind-play.llkkbbzz22.com/`, `Content-Type: application/json`).
  - Uji langsung menunjukkan request tanpa sesi cookie/authorization header mengembalikan `HTTP 401` (`errorCode=1, "Authentication required"`).
  - Konfigurasi `.env`: `ZEUS_PRICE_STYLE=Indo`, `ZEUS_HEARTBEAT_URL`, `ZEUS_HEARTBEAT_ORIGIN`, `ZEUS_HEARTBEAT_COOKIE`, `ZEUS_HEARTBEAT_AUTH_HEADER`, `ZEUS_HEARTBEAT_INTERVAL_SEC=300`. Loop heartbeat hanya aktif otomatis apabila `ZEUS_HEARTBEAT_COOKIE` atau `ZEUS_HEARTBEAT_AUTH_HEADER` terisi.


---

## 15. Kontrak Variabel Evaluasi v5 Clean: Pembagian 2 Rezim Handicap (`<= +0.50` vs `>= +0.75`) & Counterfactual Pergeseran Garis Pre-Match (`data-analyst`)

*(Tahap 1 selesai pada 2026-12-07 WIB melalui `scratch/build_v5_clean_datasets.py` menggunakan keyset pagination deterministik terhadap database bersih terbaru.)*

### 15.1 Audit Populasi Data Bersih Terbaru (Kedua Site: 1xBet & Zeus)

| Entitas Database / Dataset | Total Bersih | Keterangan & Rincian Terverifikasi |
| :--- | :---: | :--- |
| **`public.matches` (1xBet)** | **`3.095`** | `finished = 2.967`, `scheduled = 116`, `live = 6`, `awaiting_ft = 6` |
| **Laga `finished` (`score_source`)** | **`2.967`** | `external_api = 2.838`, `1xbet_fallback = 129`, `null_ft = 0`, `missing_pre4 = 0` |
| **Kompleteness `finished` (`external_api`)** | **`2.838`** | `full_complete = 2.593`, `prematch_only = 235`, `partial` *(Pre4+partial Live)* `= 10` |
| **`public.odds_snapshots` (1xBet)** | **`86.092`** | `pre_match = 35.904`, `live = 50.188` pada `3.026` laga unik |
| **`public.zeus_odds_snapshots` (Zeus)** | **`1.886`** | `pre_match = 670`, `live = 1.216` pada `174` laga unik (`140` *finished*: `108` Pre+Live, `18` Live-only, `14` Pre-only; **`0` `score_synced = False`**) |
| **`public.goal_events`** | **`4.201`** | Terintegrasi dengan laga Live bersih |
| **`public.rule_evaluations`** | **`194`** | `194 / 194` berstatus `finished` (`external_api = 189`, `1xbet_fallback = 5`), `0` mismatch *settlement*; terpecah **`<= +0.50` = `83`** vs **`>= +0.75` = `111`** |
| **Dataset `dataset_prematch_v5_clean.json`** | **`2.838`** | `comparable_3pt = 2.805`, `non_comparable_3pt = 33`, `strict_prematch_allowed = 2.828`; rentang WIB `2026-11-22 05:00` .. `2026-12-07 19:30`; **`1.351` laga *pure new* pasca `v4`** (`overlap v4 = 1.487`, `0` mismatch); `shifted_comp = 865` |
| **Dataset `dataset_live_v5_clean.json`** | **`2.593`** | `full_complete + external_api`; **`1.211` laga *pure new* pasca `live_v1`** (`overlap live_v1 = 1.382`, `0` mismatch); `0` pelanggaran `prob_home_novig` |

---

### 15.2 Definisi Variabel Observasi #1: Pembagian 2 Rezim Handicap (`<= +0.50` vs `>= +0.75`)

Seluruh model analisis dan aturan sinyal Telegram (*Pre-Match* maupun *Live*) wajib dievaluasi pada tiga irisan *mutually exclusive and collectively exhaustive* (MECE) berdasarkan perspektif tim yang dipilih (`predicted_side` $\in \{\texttt{home}, \texttt{away}\}$):

1. **Garis Handicap dari Perspektif Tim Pilihan ($\text{picked\_line}$):**
   $$\text{picked\_line} = \begin{cases} \operatorname{round}(+L_{\text{home}},\; 2), & \text{predicted\_side} = \texttt{home} \\ \operatorname{round}(-L_{\text{home}},\; 2), & \text{predicted\_side} = \texttt{away} \end{cases}$$
   di mana $L_{\text{home}}$ adalah `ref_handicap_line` (*Pre-Match*) atau `main_line.handicap_line` pada checkpoint pemicu (*Live*).

2. **Partisi 2 Rezim Utama ($\epsilon = 10^{-9}$):**
   - **Rezim A (`<= +0.50`):** $\text{picked\_line} \le +0{,}50 + \epsilon$
     *(Mencakup seluruh posisi memberi voor $< 0{,}00$, DNB $0{,}00$, hingga menerima voor kecil $+0{,}25$ dan $+0{,}50$).*
   - **Rezim B (`>= +0.75`):** $\text{picked\_line} \ge +0{,}75 - \epsilon$
     *(Mencakup seluruh posisi menerima voor $+0{,}75$, $+1{,}00$, $+1{,}25$, dst.; untuk diagnostik mendalam juga diurai sub-bucket `+0.75` vs `>= +1.00`).*

3. **Variabel Diagnostik Mekanisme Pasar & Waktu (Untuk Tahap 2):**
   - **Peluruhan Waktu Live ($\tau_t$):** Pada skor tertinggal $0\text{-}1$ atau $1\text{-}2$, nilai handicap *full-match* dari perspektif tim tertinggal menjadi $\text{picked\_line}_{\text{full}} = \text{picked\_line}_{\text{rem}} + (S_{\text{opp}} - S_{\text{picked}})$. Karena sisa waktu efektif berkurang dengan rasio $\tau_t = \max(0{,}05, (90 - \min(m_t, 85)) / 90)$, posisi yang tersisa mengecil namun garis *balanced* sering turun ke $\ge +1{,}00$ diikuti pemampatan *odds* pada garis sebelumnya (*early time decay & market repricing*).
   - Tahap 2 wajib mengukur `EffWR%`, `ROI%`, `Avg Odds`, `Median/Mean Δodds` (termasuk `PRE_10M -> LIVE_M10/M20` dan `GOAL_1_INSTANT -> +10m/+15m`), serta kurva perbandingan `<= +0.50` vs `+0.75` vs `>= +1.00`.

---

### 15.3 Definisi Variabel Observasi #2: Counterfactual Pergeseran Garis Pre-Match (`L_ref` vs `pre_10m_main_line`)

Untuk seluruh sinyal Pre-Match terkomparasi di mana garis *balanced* utama pada `PRE_10M` bergeser meninggalkan garis referensi $L_{\text{ref}}$:
$$\mathcal{S}_{\text{shift}} = \Big\{ \text{bet} \;\Big|\; |L_{\text{10m,main,home}} - L_{\text{ref,home}}| > \epsilon \;\land\; \text{baris } L_{\text{10m,main,home}} \text{ tersedia lengkap di } \texttt{pre\_10m\_window} \Big\}$$

1. **Dua Jalur Eksekusi Berpasangan (*Paired Zero-Leakage Counterfactual*, seluruh informasi sudah tersedia pada `PRE_10M`):**
   - **Eksekusi `BEFORE_SHIFT (L_ref)`:** pasang `predicted_side` di `L_ref` dengan odds `PRE_10M` pada baris `L_ref`.
   - **Eksekusi `AFTER_SHIFT (L_10m_main)`:** pasang `predicted_side` di `pre_10m_main_line` dengan odds `PRE_10M` pada baris *balanced* `pre_10m_main_line`.
2. **Deklarasi Arah Pergeseran terhadap Tim Pilihan ($\Delta L_{\text{picked}}$):**
   $$\Delta L_{\text{picked}} = \text{picked\_line}_{\text{10m,main}} - \text{picked\_line}_{\text{ref}}$$
   - **`toward_picked` ($\Delta L_{\text{picked}} < -\epsilon$):** Pasar bergerak mendukung tim pilihan sehingga `L_10m_main` **lebih berat/ketat** untuk dimenangkan (contoh: memberi `-0.75` bergeser menjadi `-1.00`, atau `+0.75` bergeser menjadi `+0.50`).
   - **`against_picked` ($\Delta L_{\text{picked}} > +\epsilon$):** Pasar bergerak menjauhi tim pilihan sehingga `L_10m_main` **lebih ringan/menguntungkan** secara handicap (contoh: `-0.75` menjadi `-0.50`, atau `+0.50` menjadi `+0.75`).
3. **Metrik Uji Tahap 2:** Selisih berpasangan $\Delta \text{ROI} = \text{ROI}_{\text{10m,main}} - \text{ROI}_{\text{ref}}$, $\Delta \text{EffWR}$, perubahan `Avg Odds`, matriks migrasi `Win/Half-Win/Push/Half-Lose/Lose`, serta dampak ketika pergeseran garis sekaligus melintasi ambang `+0.50 <-> +0.75`.

---

### 15.4 Mandat Eksekusi Tahap 2 (`quant-modeler`)

Tahap 2 wajib menjalankan skrip simulasi Python di terminal (nol perhitungan manual) terhadap `dataset_prematch_v5_clean.json`, `dataset_live_v5_clean.json`, dan `rule_evaluations_v5_reconciled.json` untuk menghasilkan `pipeline_state/quant_v5_regime_and_shift_results.json` serta ringkasan resmi pada `pipeline_state/02_model_matematika.md` §15:
1. Hitung pembuktian kuantitatif **Observasi #1** (`<= +0.50` vs `>= +0.75`, sub-split `+0.75` vs `>= +1.00`, + mekanisme peluruhan waktu & odds) dan **Observasi #2** (`L_ref` vs `L_10m_main` pada semua sinyal *shifted*, per arah, per rezim, dan per aturan Telegram).
2. Hitung ulang **seluruh model eksisting** pada irisan `ALL`, `<= +0.50`, dan `>= +0.75`:
   - *Pre-Match:* Master v3 (`25`), v2 (`33`), Legacy (`10`), serta 4 aturan Telegram (`V3_OVR_E5` + sub-tier `SUPER_GT020`, `V3_WK_E1`, `V3_WK_E2`, `SNIPER_TB02_TB01`, `CONFLUENCE`) pada `Full Clean v5`, `Pure New Post-v4 OOS`, dan komparasi terhadap benchmark lama.
   - *Live:* Seluruh `22` strategi Master Live v1 (`LIVE_S01..S10`, `E01..E05`, `M01..M07`), `ANTI_L1..L4`, varian Telegram Live (`LIVE_S06` induk & `M07`, `LIVE_M03`, `LIVE_M02`, portofolio Opsi B & D) pada `Full Clean v5` & `Pure New Post-Live-v1 OOS`, ditambah rekonsiliasi realita DB `rule_evaluations` (`N=194`).
3. Susun **3 Papan Peringkat Top-5** (*terpisah untuk Pre-Match & Live*, *deduplicated*, menampilkan metrik `ALL`, `<= +0.50`, `>= +0.75` dan status QA/OOS):
   - Top 5 **EffWR Tertinggi** *(syarat minimal keandalan sampel `n_decided >= 15` pada segmen yang di-ranking, plus catatan bila pemenang terbaik muncul spesifik di rezim `<= +0.50`)*.
   - Top 5 **Potensi Terbaik ke Depannya** *(skor komposit eksplisit mempertimbangkan stabilitas OOS, ROI, LCB 95% Wilson, kecukupan sampel, dan penalti overfitting/desync)*.
   - Top 5 **Sampel Terbanyak** *(berdasarkan `n_decided` terbesar dengan ringkasan performa di kedua rezim)*.


---

## 16. Kontrak Data & Variabel Evaluasi Zeus Standalone + Model Cross-Bookmaker Zeus vs 1xBet (Pre-Match & Live) (`data-analyst`)

*(Tahap 1 selesai pada 2026-12-07 22:54 WIB melalui `scratch/build_zeus_and_crossbook_datasets.py` menggunakan keyset pagination deterministik terhadap `zeus_odds_snapshots` terbaru beserta padanan `matches`, `odds_snapshots`, dan `goal_events`.)*

### 16.1 Audit Populasi Data Zeus Terbaru & Dataset v1

| Artefak / Entitas | Jumlah Terverifikasi | Catatan & Cakupan |
| :--- | :---: | :--- |
| **`public.zeus_odds_snapshots` (DB)** | **`1.937` baris / `175` laga** | `finished = 144` (`external_api = 137`, `1xbet_fallback = 7`), `scheduled = 22`, `live = 4`, `awaiting_ft = 5`; `3` baris `score_synced = False` pada laga non-eligible tersaring bersih (**`0`** pada `137` laga eligible) |
| **`dataset_zeus_standalone_v1.json`** | **`137` laga eligible (`external_api`)** | - **Pre-Match strict 3-pt (`5H->1H->10M`):** `8` laga *(terbatas karena collector Zeus baru berjalan ~30 jam sejak `2026-12-06 16:30 WIB`)*<br>- **Pre-Match late (`1H->10M`):** **`66`** laga (`64` comparable di Zeus, `66` di 1xBet)<br>- **Pre-Match (`30M->10M`):** **`78`** laga<br>- **Live (`live_zeus_matches` & `live_ox_same`):** **`126`** laga tepat identik (`78` memiliki native Zeus `PRE_10M`) |
| **`dataset_crossbook_v1.json`** | **`137` laga eligible** | - **Pasangan Pre-Match:** **`278`** pasangan `(const_id, checkpoint)` pada **`120`** laga unik<br>- **Pasangan Live:** **`492`** pasangan pada **`126`** laga unik<br>- **Segmen Dinamis Same-Line:** **`161`** segmen Pre-Match (`pm_1h_to_30m=60`, `pm_30m_to_10m=77`, `pm_1h_to_10m=64`, `pm_5h_to_10m=9`, `pm_5h_to_1h=11`) & **`321`** segmen Live<br>- **Rantai 3-Titik Lead-Lag (`t0 < t1 < t2`):** **`105`** rantai (`58` `PRE_1H->30M->10M`, `20` `LIVE_M1->M10->M20`, `18` `M10->M20->M50`, `9` `G1->+10->+15`), `0` kebocoran urutan waktu & `0` pelanggaran `prob_home_novig in (0, 1)` |

---

### 16.2 Kontrak Variabel Model Cross-Bookmaker (Dipisah Pre-Match vs Live + 2 Rezim Handicap)

Seluruh sinyal Zeus Standalone maupun Cross-Bookmaker dianalisis pada **2 jendela fase terpisah (`pre_match` vs `live`)**, **2 tempat eksekusi (`exec_1xbet` vs `exec_zeus`)**, dan **2 rezim handicap MECE (`<= +0.50` vs `>= +0.75`)** (`picked_line = +L` untuk Home, `-L` untuk Away):

1. **Divergensi Statis per Checkpoint (`pairs_prematch` / `pairs_live`):**
   - **`voor_diff_main`** $= L_{\text{zeus,main}} - L_{\text{1x,main}}$ ($\ne 0 \implies$ bandar berbeda seperempat bola atau lebih).
     - `FOLLOW_ZEUS` pada `voor_diff < 0` $\implies$ bet **Home**; pada `voor_diff > 0` $\implies$ bet **Away**. (`FADE_ZEUS` = sisi berlawanan).
   - **`prob_home_novig_diff`** $= P_{H,\text{novig}}^{\text{zeus}} - P_{H,\text{novig}}^{\text{1x}}$ pada garis **same-line** ($h$ sama persis di kedua bandar).
     - Diuji pada ambang $|\Delta P_{\text{novig}}| \ge 1{,}0\text{pp},\; 1{,}5\text{pp},\; 2{,}0\text{pp},\; 2{,}5\text{pp}$ baik **Follow Zeus** maupun **Fade Zeus**.
   - **Price Shopping / Cross-Book Arbitrage Margin:** $\text{margin}_{\text{best}} = (\frac{1}{\max(O_{H,Z}, O_{H,1X})} + \frac{1}{\max(O_{A,Z}, O_{A,1X})} - 1) \times 100$.

2. **Divergensi Pergerakan Dinamis Same-Line (`segments_prematch` / `segments_live`, $t_0 \to t_1$):**
   - $\Delta P_{\text{zeus}} = (P_{H,\text{zeus},t_1} - P_{H,\text{zeus},t_0}) \times 100$, $\Delta P_{\text{1x}} = (P_{H,\text{1x},t_1} - P_{H,\text{1x},t_0}) \times 100$, dan **Gap Kecepatan** $\Delta P_{\text{diff}} = \Delta P_{\text{zeus}} - \Delta P_{\text{1x}}$.
   - Taksonomi 4 pola pergerakan lintas-bandar:
     1. **`ZEUS_LEADS_1X_LAGS`** ($|\Delta P_{\text{zeus}}| > |\Delta P_{\text{1x}}|$ dan $|\Delta P_{\text{diff}}| \ge \theta$, mis. $1{,}0\text{pp}$ / $1{,}5\text{pp}$ — diuji `Follow Zeus` [1xBet telat merespon] vs `Fade Zeus` [Zeus over-react]).
     2. **`OPPOSITE_MOVE`** ($\Delta P_{\text{zeus}} \cdot \Delta P_{\text{1x}} < 0$ dengan min move $\ge 0{,}5\text{pp}$ — kedua bandar bergerak berlawanan arah).
     3. **`CONSENSUS_STEAM`** ($\Delta P_{\text{zeus}}$ dan $\Delta P_{\text{1x}}$ searah $\ge 1{,}0\text{pp}$).
     4. **`ZEUS_LINE_SHIFT_FIRST`** ($|\Delta L_{\text{zeus}}| > 0$ sementara $|\Delta L_{\text{1x}}| = 0$).

3. **Metrik Lead-Lag, Volatilitas, & Ketajaman Harga (Tahap 2):**
   - **Rasio Volatilitas:** $\frac{\text{mean}(|\Delta P_{\text{zeus}}|)}{\text{mean}(|\Delta P_{\text{1x}}|)}$ & $\frac{\text{std}(\Delta P_{\text{zeus}})}{\text{std}(\Delta P_{\text{1x}})}$.
   - **Uji Lead-Lag 3-Titik ($t_0 \to t_1 \to t_2$):** $\text{Corr}(\Delta P_{\text{zeus},1}, \Delta P_{\text{1x},2})$ vs $\text{Corr}(\Delta P_{\text{1x},1}, \Delta P_{\text{zeus},2})$, laju *catch-up* 1xBet ke arah Zeus, dan laju *mean-reversion* (*overreaction*) Zeus pada langkah ke-2 saat $|\Delta P_{\text{zeus},1}| \ge 1{,}5\text{pp}$.
   - **Sharpness Brier Score:** $B_{\text{Zeus}}$ vs $B_{\text{1xBet}}$ secara berpasangan (termasuk saat `voor_diff != 0` dan saat $|\Delta P_{\text{novig}}| \ge 1{,}5\text{pp}$).
   - **Guardrail Wajib Sampel Awal:** Seluruh pola baru pada populasi `137` laga berlabel **`CROSS_BOOK_LOW_SAMPLE_EXPLORATORY`** ($N < 500$ laga / $n_{\text{dec}} < 30$ diberi peringatan eksplisit).

---

### 16.3 Mandat Tahap 2 (`quant-modeler`)
Jalankan simulasi terminal di `scratch/sim_zeus_and_crossbook_v1.py` untuk menguji hipotesis pengguna secara objektif, menghasilkan `pipeline_state/quant_zeus_crossbook_v1_results.json`, dan merangkum hasilnya ke `pipeline_state/02_model_matematika.md` §15.


---

## 17. Kontrak Data & Variabel Pola Perbedaan Odds Berpatokan 1xBet (Zeus - 1xBet, Poin/Tick) (`data-analyst`)

*(Tahap 1 selesai pada 2026-12-07 23:47 WIB melalui `scratch/build_odds_diff_pattern_dataset.py` terhadap `public.zeus_odds_snapshots` terbaru beserta padanan `matches` dan `odds_snapshots`.)*

### 17.1 Audit Populasi Terbaru & Dataset (`dataset_crossbook_odds_diff_v1.json`)

| Artefak / Entitas | Jumlah Terverifikasi | Catatan & Integritas |
| :--- | :---: | :--- |
| **`public.zeus_odds_snapshots` (DB)** | **`2.006` baris / `182` laga** | `finished = 149` (`external_api = 141`, `1xbet_fallback = 8`), `scheduled = 27`, `awaiting_ft = 5`, `live = 1`; `unsynced_rows_eligible = 0` (`3` pada laga non-eligible tersaring) |
| **Pre-Match Patokan `1xBet Main`** | **`262` baris / `113` laga unik** | `PRE_5H = 14`, `PRE_1H = 68`, `PRE_30M = 94`, `PRE_10M = 86` *(robustness seluruh same-line Pre-Match: **`540` baris / `124` laga**)* |
| **Live Patokan `1xBet Main`** | **`505` baris / `129` laga unik** | Mencakup `LIVE_M1` (`50`), `LIVE_M10` (`85`), `LIVE_M20` (`56`), `LIVE_HT` (`34`), `LIVE_M50` (`90`), & checkpoint gol *(seluruh same-line Live: **`1.133` baris**)* |
| **Total Gabungan (`Pre-Match + Live`)** | **`767` baris `1x_main` (`141` laga)** | Seluruh baris lolos `odds > 1.0`, `0 < prob_novig < 1`, dan `score_synced == True` (`skipped_unsynced_pairs = 0`) |

### 17.2 Definisi Matematis Variabel Poin Selisih Odds (`1xBet` sebagai Patokan `0`)

Misalkan pada handicap $L$ yang persis sama (*prioritas utama garis balanced 1xBet `is_1x_main == True`*):
1. **Selisih Poin/Tick (`1 poin = 0.01`):**
   $$\Delta O_H = \text{round}\big((O_{H,\text{Zeus}} - O_{H,\text{1xBet}}) \times 100,\; 2\big), \qquad \Delta O_A = \text{round}\big((O_{A,\text{Zeus}} - O_{A,\text{1xBet}}) \times 100,\; 2\big)$$
   $$\text{Spread } S_{HA} = \Delta O_H - \Delta O_A, \qquad |S_{HA}| = |\Delta O_H - \Delta O_A|, \qquad \Sigma_{\text{margin}} = \Delta O_H + \Delta O_A$$
   - *Contoh User 1:* 1xBet `1.87 / 1.80` vs Zeus `1.80 / 1.82` $\implies \Delta O_H = \mathbf{-7{,}0},\; \Delta O_A = \mathbf{+2{,}0},\; S_{HA} = \mathbf{-9{,}0}$ (*sisi selisih lebih rendah*: **Home**).
   - *Contoh User 2:* $\Delta O_H = \mathbf{+5{,}0},\; \Delta O_A = \mathbf{+3{,}0} \implies S_{HA} = \mathbf{+2{,}0}$ (*sisi selisih lebih tinggi*: **Home**, *sisi lebih rendah*: **Away**).

2. **Partisi MECE 6 Kuadran (`e = 1e-6`, `tol = 2.0`):**
   - `Q1_NEG_POS`: $\Delta O_H < 0 \land \Delta O_A > 0$ *(pola contoh 1)*
   - `Q2_POS_NEG`: $\Delta O_H > 0 \land \Delta O_A < 0$ *(simetris lawan `Q1`)*
   - `Q4_BOTH_NEG`: $\Delta O_H \le 0 \land \Delta O_A \le 0$ *(tidak keduanya nol; Zeus memberi odds lebih pelit di kedua sisi)*
   - `Q3A_BOTH_POS_H_LT_A`: sisa ($\Delta O_H \ge 0, \Delta O_A \ge 0$) dengan $S_{HA} \le -2{,}0$ *(keduanya plus, Home jauh lebih kecil dari Away)*
   - `Q3B_BOTH_POS_H_GT_A`: sisa dengan $S_{HA} \ge +2{,}0$ *(pola contoh 2: `+5` vs `+3`, Home lebih besar dari Away)*
   - `Q3C_BOTH_POS_NEAR_EQ`: sisa dengan $|S_{HA}| < 2{,}0$ *(keduanya plus namun nyaris imbang)*

3. **Partisi MECE Rentang Spread (`S_HA`) & Grid 2D ($\Delta O_H \times \Delta O_A$):**
   - **7 Rentang `S_HA`:** `le_m10` ($\le -10$), `m10_to_m5` ($(-10,-5]$), `m5_to_m2` ($(-5,-2]$), `near_zero` ($(-2,+2)$), `p2_to_p5` ($[+2,+5)$), `p5_to_p10` ($[+5,+10)$), `ge_p10` ($\ge +10$).
   - **4 Besaran `|S_HA|`:** `abs_0_to_2` ($<2$), `abs_2_to_5` ($[2,5)$), `abs_5_to_10` ($[5,10)$), `abs_ge_10` ($\ge 10$) — menguji `lower_diff_side` vs `higher_diff_side`, dipecah juga per `Q3_BOTH_POS` vs `OPPOSITE_SIGN (Q1+Q2)` serta rezim handicap `<= +0.50` vs `>= +0.75`.
   - **Grid 2D `6x6`:** `lt_m5` ($<-5$), `m5_to_0` ($[-5,0)$), `p0_to_p5` ($[0,+5)$), `p5_to_p10` ($[+5,+10)$), `p10_to_p15` ($[+10,+15)$), `ge_p15` ($\ge +15$) pada masing-masing sumbu $\Delta O_H$ dan $\Delta O_A$.

### 17.3 Mandat Tahap 2 (`quant-modeler`)
Jalankan simulasi Python di terminal (`scratch/sim_odds_diff_patterns_v1.py`) untuk mengevaluasi Pre-Match (*deduped* & *pooled* + per checkpoint), Live, dan Gabungan Keseluruhan Laga di kedua tempat eksekusi (`exec_1xbet` dan `exec_zeus`), menentukan rentang selisih odds dengan edge tertinggi beserta syarat keandalan sampel (`n_dec >= 15` vs `< 15`), dan menulis hasilnya ke `pipeline_state/02_model_matematika.md` §16.


---

## 18. Kontrak Arsitektur 6 Modul Tunggal (Top-3 Pre-Match + Top-3 Live) + 6 Modul Double Support (`1xBet + Zeus`) & Format Telegram Ringkas (`data-analyst`)

*(Tahap 1 disusun pada 2026-12-08 berdasarkan leaderboard bersih v5 `quant_v5_regime_and_shift_results.json`, hasil cross-bookmaker `quant_zeus_crossbook_v1_results.json`, serta pola selisih poin `quant_odds_diff_patterns_v1_results.json`.)*

### 18.1 Daftar 6 Modul Analisa Tunggal (`1xBet ONLY` — Berjalan Penuh Tanpa Zeus)

1. **Top 3 Pre-Match (`PRE_10M`, syarat wajib `PRE_5H`, `PRE_1H`, `PRE_10M`, `is_comparable_3pt`, non-DNB):**
   - **`V3_OVR_E6`** *(Overall — #1 EffWR `67.42%` & #1 Potential `65.28`, Pure New OOS `63.16%`)*: `movement_group_5h_1h in {'giving_drop', 'receiving_drop'}` AND `dropped_side_5h_1h == 'away'` AND `delta_opp_rise_seg1 in (0.12, 0.18]` $\implies$ FOLLOW `away`.
   - **`V3_WK_E1`** *(Weekend — #2 Potential `63.28`, Pure New OOS `61.43%`, DB `61.43%`)*: `day_type == 'weekend'` AND `movement_group_5h_1h == 'receiving_drop'` AND `delta_5h_1h in [0.12, 0.18]` $\implies$ FOLLOW `dropped_side_5h_1h`.
   - **`V3_WK_E2`** *(Weekend — #3 EffWR `63.10%` & #1 di rezim `<= +0.50`)*: `day_type == 'weekend'` AND `movement_group_1h_10m == 'giving_drop'` AND `abs(main_line_shift_1h_10m) > 0` AND `delta_1h_10m in (0.12, 0.18]` $\implies$ FOLLOW `dropped_side_1h_10m`.
   *(Aturan lama `V3_OVR_E5` [OOS `44.29%`] dan `SNIPER_TB02_TB01` [OOS `37.50%`] dipensiunkan dari portofolio aktif Telegram.)*

2. **Top 3 Live (3 Checkpoint Terpisah — Nol Konflik Intra-Checkpoint):**
   - **`LIVE_E02`** *(`GOAL_2_PLUS_10` — #1 Potential `67.71`, ALL `65.66%` `n=83`, Pure New OOS **`66.18%`**, `HUMAN_STABLE`)*: segmen `GOAL_2_INSTANT -> GOAL_2_PLUS_10` `is_comparable`, `score_unchanged`, `GOAL_2_INSTANT` `score_synced`, dan `classify_segment_rom_movement_group == 'rom_giving_drop'` $\implies$ FOLLOW `dropped_side` di `ref_handicap_line`. *(Tidak memerlukan `PRE_10M`.)*
   - **`LIVE_M02`** *(`GOAL_1_INSTANT` — #2 Potential `62.91`, ALL `64.91%` `n=57`, Pure New OOS **`60.34%`**, DB `61.36%`)*: `GOAL_1_INSTANT` `score_synced`, `minute >= 16`, `live_margin_tier in {'std_live_5_6', 'elevated_6_7'}`, `abs(line_dislocation_home) >= 0.30`, `fade_side == trailing_side` $\implies$ FOLLOW `fade_side`. *(Memerlukan `PRE_10M`.)*
   - **`LIVE_E04`** *(`LIVE_M50` — #3 EffWR `67.14%` `n=35`, ROI `+35.98%`, Pure New OOS **`64.71%`**, `HUMAN_STABLE`)*: segmen `LIVE_HT -> LIVE_M50` `is_comparable`, `score_unchanged`, `classify_segment_rom_movement_group == 'rom_receiving_drop'`, dan `delta_drop in (0.12, 0.15]` $\implies$ FOLLOW `dropped_side` di `ref_handicap_line`. *(Tidak memerlukan `PRE_10M`.)*
   *(Aturan lama `LIVE_S06` [OOS `47.30%`] dan `LIVE_M03` [OOS `50.00%`] dipensiunkan dari portofolio aktif Telegram.)*

### 18.2 Daftar 6 Modul Double Support (`1xBet + Zeus` — Terpisah & Opsional)

Setiap modul tunggal di atas memiliki modul pendamping independen di `src/rules/zeus_support_rules.py`:
- Pre-Match: `V3_OVR_E6_ZEUS`, `V3_WK_E1_ZEUS`, `V3_WK_E2_ZEUS`
- Live: `LIVE_E02_ZEUS`, `LIVE_M02_ZEUS`, `LIVE_E04_ZEUS`

**Kontrak Pemisahan & Isolasi:**
1. **Zero-Coupling Saat Zeus Mati:** Jika `zeus_snapshots` kosong, `ZEUS_TOKEN` putus, atau `score_synced == False`, 6 modul `*_ZEUS` diam secara senyap (`0` error) dan 6 modul tunggal `1xBet` tetap berjalan serta mengirim sinyal berlabel **`TUNGGAL (1xBET)`**.
2. **Kriteria Konfirmasi Zeus (berdasarkan temuan QA §15 & §16):**
   - *Pre-Match (`PRE_10M`, opsional `PRE_1H`/`PRE_30M`):* terkonfirmasi bila minimal satu syarat valid searah `predicted_side`:
     - `CB_PROB_FOLLOW_ZEUS_SAMELINE_GE15PP` (voor sama, `prob_novig_zeus` unggul $\ge 1{,}5\text{pp}$),
     - `CB_LINE_FADE_ZEUS` (voor utama berbeda, garis 1xBet memihak `predicted_side`),
     - `ODDS_DIFF_ABS_2_TO_5_HIGHER` (pada `is_1x_main`, $2{,}0 \le |S_{HA}| < 5{,}0$ dan `higher_diff_side == predicted_side`),
     - `CB_MOVE_ZEUS_LEADS_FOLLOW_GE15PP` (segmen `PRE_1H/30M -> PRE_10M`, Zeus bergerak duluan unggul $\ge 1{,}5\text{pp}$ searah `predicted_side`).
   - *Live (`GOAL_1_INSTANT`, `GOAL_2_PLUS_10`, `LIVE_M50`):* terkonfirmasi bila minimal satu syarat valid searah `predicted_side`:
     - `CB_MOVE_ZEUS_LEADS_FOLLOW_GE10PP` (segmen `from_tag -> to_tag` skor tetap, Zeus bergerak duluan unggul $\ge 1{,}0\text{pp}$ searah `predicted_side`),
     - `ODDS_DIFF_ABS_2_TO_5_HIGHER` (pada `is_1x_main`, $2{,}0 \le |S_{HA}| < 5{,}0$ dan `higher_diff_side == predicted_side`),
     - `CB_PROB_FADE_ZEUS_GE10PP` (selisih statis $|\Delta P| \ge 1{,}0\text{pp}$ di mana sisi `fade_zeus == predicted_side`),
     - `CB_LINE_SHIFT_ZEUS_FIRST_FOLLOW` (`zeus_main_shift != 0` & `ox_main_shift == 0` searah `predicted_side`).
3. **Audit DB Terpisah & Kartu Telegram Tanpa Spam:** Setiap baris tunggal (`V3_OVR_E6`, `LIVE_E02`, dst.) dan setiap baris double support (`V3_OVR_E6_ZEUS`, `LIVE_E02_ZEUS`, dst.) dicatat sebagai baris terpisah di `rule_evaluations` (`analysis_mode = 'SINGLE_1XBET'` vs `'DOUBLE_SUPPORT_1XBET_ZEUS'`), sedangkan pengiriman Telegram diringkas menjadi 1 kartu bersih dengan label **`TUNGGAL (1xBET)`** atau **`DOUBLE SUPPORT (1xBET + ZEUS)`**.

### 18.3 Spesifikasi Format Pesan Telegram Baru
- Border atas & bawah: `++++++++++++++++++++++++++++++++++++++++++++++++++`
- Header: `🔴 LIVE` (Live) atau `⚽ PRE-MATCH` (Pre-Match)
- Baris `Tier:` mencantumkan tier + label mode (`TUNGGAL (1xBET)` / `DOUBLE SUPPORT (1xBET + ZEUS)`).
- Identitas laga ringkas: `Liga`, `Laga`, `Status Live` *(khusus Live)*, `Kickoff` (`YYYY-MM-DD HH:MM WIB`).
- Baris `Pilihan: FOLLOW <Tim> (<±HDP>) @ <odds:.3f> (<CHECKPOINT>)`.
- Blok `🛡️ Pagar Harga Eksekusi / Rule`: pagar harga eksekusi + ringkasan rule aktif (+ rincian konfirmasi Zeus & odds Zeus bila Double Support).
- Blok `📊 Ref Historis (...)` + baris `   ↳ ...`: metrik Clean v5 (`ALL N=2.838` PM / `ALL N=2.593` Live, EffWR, `n`, ROI, 95% CI, Holdout/Pure New OOS, & rezim `<= +0.50` / `>= +0.75`).

### 18.4 Mandat Tahap 2 (`quant-modeler`)
Jalankan simulasi Python di terminal (`scratch/sim_top6_and_zeus_support_v1.py`) untuk menguji performa portofolio 3 modul Pre-Match baru (`N=2.838`), 3 modul Live baru (`N=2.593`), matriks konflik/konfluensi, benchmark tepat untuk footer Telegram, dan kalibrasi empiris lapisan `Zeus Support` pada dataset `141` laga Zeus+1xBet, lalu simpan ke `pipeline_state/02_model_matematika.md` §17.

### 18.5 Revisi Kontrak Zeus Support v2 (`REFINED_PM` & `REFINED_LV`)
- **Pre-Match (`PRE_10M`, 3 Kriteria Terkalibrasi):**
  1. `RENTANG_EMAS_ODDS_DIFF_2_TO_5_HIGHER` (sebelumnya `ODDS_DIFF_ABS_2_TO_5_HIGHER`): pada `is_1x_main`, $|S_{HA}| \in [2, 5)$ poin dan `higher_diff_side == predicted_side`.
  2. `BIG_MED_PROB_FOLLOW_ZEUS_SAMELINE_GE15PP`: hanya pada `tournament_size in {'Big', 'Medium'}`, voor sama, $|\Delta P| \ge 1{,}5\text{pp}$ searah `predicted_side` (*Small leagues dikecualikan*).
  3. `CB_LINE_FADE_ZEUS`: voor utama berbeda, fade Zeus searah `predicted_side`.
  *(Menghapus `CB_MOVE_ZEUS_LEADS_FOLLOW_GE15PP` di ujung `PRE_10M` yang terbukti negatif `-4.45%` ROI.)*
- **Live (`GOAL_2_PLUS_10`, `GOAL_1_INSTANT`, `LIVE_M50`, 5 Kriteria Terkalibrasi):**
  1. `RENTANG_EMAS_ODDS_DIFF_2_TO_5_HIGHER`: pada `is_1x_main`, $|S_{HA}| \in [2, 5)$ poin dan `higher_diff_side == predicted_side`.
  2. `BIG_LEAGUE_PROB_FOLLOW_ZEUS_GE15PP`: hanya pada `tournament_size == 'Big'`, $|\Delta P| \ge 1{,}5\text{pp}$, **FOLLOW** arah probabilitas Zeus searah `predicted_side`.
  3. `CB_LINE_FOLLOW_ZEUS_GE075`: voor utama berbeda dan `picked_side_handicap >= +0.75`, **FOLLOW** kecondongan voor Zeus searah `predicted_side`.
  4. `CB_MOVE_ZEUS_LEADS_FOLLOW_GE10PP` & `CB_LINE_SHIFT_ZEUS_FIRST_FOLLOW` pada segmen skor tetap (`score_unchanged == True`).
  *(Menghapus total `CB_PROB_FADE_ZEUS_GE10PP` yang terbukti tidak selektif `466/515` baris dan ber-ROI negatif `-3.99%`.)*
