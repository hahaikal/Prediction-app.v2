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
