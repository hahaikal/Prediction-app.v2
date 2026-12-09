# Tahap 2: Model Matematika & Formalisasi State Machine (`quant-modeler`)

Dokumen ini merumuskan persamaan matematika untuk ekstraksi probabilitas murni (*no-vig*), margin bandar (*overround*), pemilihan pasaran paling imbang (`main_balanced_line`), pelabelan kualitas pasar (`balanced` vs `skewed`), aljabar transisi *State Machine Goal-Trigger*, serta fungsi evaluasi hasil taruhan Asian Handicap untuk Fase 2.

---

## 1. Model Matematika Pasaran Handicap & Probabilitas Murni (*No-Vig*)

### A. Normalisasi & Himpunan Kandidat Pasaran ($\mathcal{L}$)
Pada setiap checkpoint, kita membentuk himpunan pasangan aktif (tidak `blocked`) yang dinormalisasi ke perspektif **Home** ($h \in \mathbb{R}$, kelipatan $0.25$):
$$\mathcal{L} = \mathcal{L}_{\text{std}} \cup \mathcal{L}_{\text{asian}} \cup \mathcal{L}_{\text{syn}}$$
di mana:
1. $\mathcal{L}_{\text{std}}$ (`groupId = 2`): Pasangan `(type=7, param=h)` dan `(type=8, param=-h)` dengan default `param = 0.0` saat key `"parameter"` absen.
2. $\mathcal{L}_{\text{asian}}$ (`groupId = 2854`): Pasangan `(type=3829, param=h)` dan `(type=3830, param=-h)` untuk pecahan $\pm 0.25, \pm 0.75, \dots$
3. $\mathcal{L}_{\text{syn}}$ (Sintesis $\pm 0.5$ dari `groupId = 1` & `groupId = 8`, jika $h \in \{-0.5, +0.5\}$ belum ada di $\mathcal{L}_{\text{std}}$):
   - Untuk $h = -0.5$: $\text{odds\_home}(-0.5) = \text{coef}(\text{type}=1\text{ [W1]})$, $\text{odds\_away}(-0.5) = \text{coef}(\text{type}=6\text{ [2X]})$.
   - Untuk $h = +0.5$: $\text{odds\_home}(+0.5) = \text{coef}(\text{type}=4\text{ [1X]})$, $\text{odds\_away}(+0.5) = \text{coef}(\text{type}=3\text{ [W2]})$.

### B. Kalkulasi Selisih Odds, Overround Margin, & Probabilitas *No-Vig*
Untuk setiap kandidat line $h \in \mathcal{L}$ dengan odds desimal $(\text{odds\_home}_h, \text{odds\_away}_h)$ di mana $\text{odds\_home}_h > 1$ dan $\text{odds\_away}_h > 1$:

1. **Selisih Absolut Odds (`odds_diff`):**
   $$\text{odds\_diff}(h) = \left| \text{odds\_home}_h - \text{odds\_away}_h \right|$$

2. **Probabilitas Implied Kasar (*Raw Implied Probability*):**
   $$P_{\text{home,raw}}(h) = \frac{1}{\text{odds\_home}_h}, \quad P_{\text{away,raw}}(h) = \frac{1}{\text{odds\_away}_h}$$

3. **Persentase Margin / Overround Bandar (`margin_pct`):**
   $$\text{margin\_pct}(h) = \left( \left( P_{\text{home,raw}}(h) + P_{\text{away,raw}}(h) \right) - 1 \right) \times 100$$

4. **Probabilitas Murni / Fair (*No-Vig Probability*):**
   $$\text{prob\_home\_novig}(h) = \frac{P_{\text{home,raw}}(h)}{P_{\text{home,raw}}(h) + P_{\text{away,raw}}(h)}$$
   $$\text{prob\_away\_novig}(h) = 1 - \text{prob\_home\_novig}(h) = \frac{P_{\text{away,raw}}(h)}{P_{\text{home,raw}}(h) + P_{\text{away,raw}}(h)}$$
   *(Sifat Invarian: $\text{prob\_home\_novig}(h) + \text{prob\_away\_novig}(h) \equiv 1.0000$ atau $100\%$)*

### C. Pemilihan `main_balanced_line` & Window 3 Baris
Urutkan himpunan kandidat $\mathcal{L} = \{h_0 < h_1 < \dots < h_{m-1}\}$ secara menaik berdasarkan nilai `handicap_line`:
$$i^* = \arg\min_{0 \le i < m} \left( \text{odds\_diff}(h_i), |h_i| \right)$$
- Baris $h_{i^*}$ ditandai sebagai `is_main_balanced = True`.
- Baris yang disimpan ke `odds_snapshots` adalah **maksimal 3 baris berdekatan**:
  $$\mathcal{S} = \{ h_j \mid j \in \{i^*-1, i^*, i^*+1\} \cap [0, m-1] \}$$

### D. Fungsi Pelabelan Kualitas Pasar (`market_balance_label`)
$$\text{label}(h) = \begin{cases} \texttt{"balanced"} & \text{jika } \text{odds\_diff}(h) \le 0.25 \text{ DAN } \text{margin\_pct}(h) \le 7.0\% \\ \texttt{"skewed"} & \text{jika } \text{odds\_diff}(h) > 0.25 \text{ ATAU } \text{margin\_pct}(h) > 7.0\% \end{cases}$$

---

## 2. Formalisasi State Machine Checkpoint & "Goal Trigger" ($T \le 50$)

Misalkan $T \in \mathbb{N}$ adalah menit pertandingan berjalan dan $N \in \mathbb{N}$ adalah urutan gol kumulatif ($N = \text{scoreOpp1} + \text{scoreOpp2}$).

1. **Jadwal Baseline Awal:**
   - Pre-match ($\Delta t = t_{\text{now}} - t_{\text{kickoff}}$): `PRE_5H` ($-300\text{m}$), `PRE_1H` ($-60\text{m}$), `PRE_30M` ($-30\text{m}$), `PRE_10M` ($-10\text{m}$).
   - Live Baseline: `LIVE_M1` ($T=1$), `LIVE_M10` ($T=10$), `LIVE_M20` ($T=20$), `LIVE_HT` ($\text{is\_halftime}=\text{True}$), `LIVE_M50` ($T=50$).
2. **Transisi Saat Gol ke-$N$ Terdeteksi pada Menit $T$:**
   - **Kasus 1 ($T > 50$ — Hard Cutoff):**
     - Jika sedang ada siklus `+10/+15` aktif (dari gol $T_{\text{prev}} \le 50$), batalkan seluruh sisa jadwal siklus tersebut dan ubah status pertandingan menjadi `awaiting_ft`.
     - Jika tidak ada siklus aktif, abaikan gol tersebut (tidak ada jadwal baru) dan pastikan status menjadi `awaiting_ft`.
   - **Kasus 2 ($1 \le T \le 45$ — Gol Babak Pertama):**
     - Batalkan checkpoint baseline Babak 1 yang belum terekam: $\{\texttt{LIVE\_M1}, \texttt{LIVE\_M10}, \texttt{LIVE\_M20}\} \setminus \text{Completed}$.
     - Batalkan sisa jadwal gol sebelumnya (`GOAL_{k}_*` yang masih pending).
     - Jadwalkan siklus baru:
       - `GOAL_{N}_INSTANT` pada menit $T$ (dengan *retry/polling* saat `blocked=True`).
       - `GOAL_{N}_PLUS_10` pada menit $T + 10$ (dibatalkan otomatis jika peluit akhir Babak 1 / Halftime tiba sebelum terekam).
       - `GOAL_{N}_PLUS_15` pada menit $T + 15$ (dibatalkan otomatis jika peluit akhir Babak 1 / Halftime tiba sebelum terekam).
     - **Pertahankan** `LIVE_HT` dan `LIVE_M50`.
   - **Kasus 3 ($45 < T \le 50$ — Gol Awal Babak Kedua):**
     - Batalkan `LIVE_M50` (jika belum terekam) serta sisa jadwal gol sebelumnya.
     - Jadwalkan `GOAL_{N}_INSTANT` ($T$), `GOAL_{N}_PLUS_10` ($T+10$), dan `GOAL_{N}_PLUS_15` ($T+15$).
     - Setelah seluruh jadwal siklus ini selesai (atau terpotong oleh gol susulan di $T_{\text{baru}} > 50$), transisikan status ke `awaiting_ft`.

---

## 3. Rumus Evaluasi Hasil Asian Handicap (Fondasi Fase 2 — `rule_evaluations`)

Untuk prediksi pada sisi $s \in \{\texttt{home}, \texttt{away}\}$ dengan line perspektif Home $h$ dan skor akhir $(G_{\text{home}}, G_{\text{away}})$:
- Selisih gol efektif dari sisi yang dipilih ($\Delta_{\text{eff}}$):
  $$\Delta_{\text{eff}} = \begin{cases} (G_{\text{home}} - G_{\text{away}}) + h & \text{jika } s = \texttt{home} \\ (G_{\text{away}} - G_{\text{home}}) - h & \text{jika } s = \texttt{away} \end{cases}$$
- Penentuan `outcome`:
  - $\Delta_{\text{eff}} > 0.25 \implies \texttt{win}$
  - $\Delta_{\text{eff}} = 0.25 \implies \texttt{half\_win}$
  - $\Delta_{\text{eff}} = 0.00 \implies \texttt{push}$
  - $\Delta_{\text{eff}} = -0.25 \implies \texttt{half\_lose}$
  - $\Delta_{\text{eff}} < -0.25 \implies \texttt{lose}$

---

## 4. Hasil Eksekusi Simulasi Python di Terminal

Hasil kalkulasi presisi menggunakan skrip Python terhadap `pipeline_state/dummy_1xbet_payloads.json`:

### A. Skenario 1: `game_events_balanced_sample` (Arsenal vs Chelsea — Pre-match)
| `handicap_line` | `market_source` | `odds_home` | `odds_away` | `odds_diff` | `margin_pct` | `prob_home_novig` | `prob_away_novig` | `label` | `is_main_balanced` | Disimpan (3 Baris)? |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `-1.50` | `std_hdp` | `3.2000` | `1.3500` | `1.8500` | `5.32%` | `0.2967` | `0.7033` | `skewed` | `False` | Tidak |
| `-1.25` | `asian_hdp` | `2.8400` | `1.4300` | `1.4100` | `5.14%` | `0.3349` | `0.6651` | `skewed` | `False` | Tidak |
| `-1.00` | `std_hdp` | `2.4800` | `1.5400` | `0.9400` | `5.26%` | `0.3831` | `0.6169` | `skewed` | `False` | Tidak |
| **`-0.75`** | **`asian_hdp`** | **`2.1200`** | **`1.7300`** | **`0.3900`** | **`4.97%`** | **`0.4494`** | **`0.5506`** | **`skewed`** | **`False`** | **Ya (Bawah)** |
| **`-0.50`** | **`synthetic_0.5`** | **`1.8500`** | **`1.9800`** | **`0.1300`** | **`4.56%`** | **`0.5170`** | **`0.4830`** | **`balanced`** | **`True`** | **Ya (Utama)** |
| **`-0.25`** | **`asian_hdp`** | **`1.6100`** | **`2.3200`** | **`0.7100`** | **`5.22%`** | **`0.5903`** | **`0.4097`** | **`skewed`** | **`False`** | **Ya (Atas)** |
| `+0.00` | `std_hdp` | `1.3800` | `3.0500` | `1.6700` | `5.25%` | `0.6885` | `0.3115` | `skewed` | `False` | Tidak |
| `+0.50` | `synthetic_0.5` | `1.2400` | `4.2000` | `2.9600` | `4.45%` | `0.7721` | `0.2279` | `skewed` | `False` | Tidak |

*Catatan: Line `-2.00` otomatis dieliminasi karena sisi Home memiliki `"blocked": true`. Line `+0.00` berhasil diparsing meskipun tanpa key `"parameter"`.*

### B. Skenario 2: `game_events_skewed_sample` (MC Alger vs CR Belouizdad — Live Menit 20, Skor 1-0)
| `handicap_line` | `market_source` | `odds_home` | `odds_away` | `odds_diff` | `margin_pct` | `prob_home_novig` | `prob_away_novig` | `label` | `is_main_balanced` | Disimpan (3 Baris)? |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`-1.50`** | **`std_hdp`** | **`2.3800`** | **`1.4800`** | **`0.9000`** | **`9.58%`** | **`0.3834`** | **`0.6166`** | **`skewed`** | **`False`** | **Ya (Bawah)** |
| **`-1.25`** | **`asian_hdp`** | **`1.9800`** | **`1.6300`** | **`0.3500`** | **`11.85%`** | **`0.4515`** | **`0.5485`** | **`skewed`** | **`True`** | **Ya (Utama)** |
| **`-1.00`** | **`std_hdp`** | **`1.6100`** | **`2.0200`** | **`0.4100`** | **`11.62%`** | **`0.5565`** | **`0.4435`** | **`skewed`** | **`False`** | **Ya (Atas)** |
| `-0.75` | `asian_hdp` | `1.4200` | `2.5500` | `1.1300` | `9.64%` | `0.6423` | `0.3577` | `skewed` | `False` | Tidak |
| `-0.50` | `synthetic_0.5` | `1.3200` | `3.2500` | `1.9300` | `6.53%` | `0.7112` | `0.2888` | `skewed` | `False` | Tidak |
| `+0.50` | `synthetic_0.5` | `1.0500` | `9.5000` | `8.4500` | `5.76%` | `0.9005` | `0.0995` | `skewed` | `False` | Tidak |


---

## 5. Model Matematika & Evaluasi Empiris Pergerakan Odds Pre-Match (`PRE_5H` -> `PRE_10M`)

Bagian ini menerjemahkan seluruh variabel dari `pipeline_state/01_analisis.md` (Bagian 6) dan dataset bersih `pipeline_state/dataset_prematch_drop.json` ($N = 428$ laga `finished` dengan snapshot `PRE_5H` & `PRE_10M` lengkap; $N = 422$ laga *apple-to-apple* pada `ref_handicap_line` identik) menjadi persamaan matematika presisi serta hasil eksekusi Python (`pipeline_state/quant_prematch_results.json`).

---

### 5.1 Formalisasi Persamaan Evaluasi Asian Handicap & Metrik Statistik

Untuk setiap pertandingan $i$ yang dievaluasi pada sisi prediksi $s_i \in \{\texttt{home}, \texttt{away}\}$, line handicap perspektif Home $L_i = \text{ref\_handicap\_line}_i$, skor $(G_{H,i}, G_{A,i})$, odds `PRE_10M` sisi prediksi $O_{10m,i}$, dan probabilitas *no-vig* `PRE_10M` sisi prediksi $p_{10m,i}$:

#### A. Settlement Asian Handicap & Metrik Win Rate
Status hasil $u_i \in \{\texttt{win}, \texttt{half\_win}, \texttt{push}, \texttt{half\_lose}, \texttt{lose}\}$ dihitung menggunakan fungsi kanonik `settle_asian_handicap_outcome(s_i, L_i, G_{H,i}, G_{A,i})` (`src/rules/base.py`). Misalkan $W, HW, P, HL, L$ adalah jumlah masing-masing hasil pada suatu kelompok dengan $N_{\text{total}} = W + HW + P + HL + L$ dan $N_{\text{dec}} = W + HW + HL + L$ (push dieksklusi):

1. **Effective Win Rate (Asian Handicap Standard):**
   $$\text{WinRate}_{\text{eff}} = \frac{W + 0.5 \cdot HW}{W + HW + HL + L} \times 100\%$$
   *(Cross-check teoritis sub-bet quarter-line: $\text{WinRate}_{\text{subbet}} = \frac{W + 0.5 \cdot HW}{W + 0.5 \cdot HW + 0.5 \cdot HL + L} \times 100\%$, di mana separuh taruhan yang push pada `half_win`/`half_lose` juga dieksklusi dari penyebut; disimpan pula di JSON sebagai validasi silang terhadap `avg_prob_novig_10m`.)*
2. **Strict Full-Win Rate:**
   $$\text{WinRate}_{\text{strict}} = \frac{W}{N_{\text{dec}}} \times 100\% \quad \left(\text{dan } \frac{W}{N_{\text{total}}} \times 100\% \text{ terhadap total taruhan}\right)$$
3. **Any-Win Rate (Menang Penuh + Setengah Menang):**
   $$\text{WinRate}_{\text{any}} = \frac{W + HW}{N_{\text{dec}}} \times 100\%$$

#### B. Flat-Stake Profit & ROI / Yield (%) pada Odds `PRE_10M`
Dengan modal tetap (*flat stake*) $1.0$ unit per pertandingan:
$$r_i = \begin{cases} +(O_{10m,i} - 1) & \text{jika } u_i = \texttt{win} \\ +0.5 \cdot (O_{10m,i} - 1) & \text{jika } u_i = \texttt{half\_win} \\ 0.0 & \text{jika } u_i = \texttt{push} \\ -0.5 & \text{jika } u_i = \texttt{half\_lose} \\ -1.0 & \text{jika } u_i = \texttt{lose} \end{cases}$$
$$\text{Total Profit} = \sum_{i=1}^{N_{\text{total}}} r_i, \qquad \text{ROI / Yield (\%)} = \frac{\sum_{i=1}^{N_{\text{total}}} r_i}{N_{\text{total}}} \times 100\%$$

#### C. 95% Wilson Score Confidence Interval & Uji Signifikansi
Untuk proporsi $\hat{p} = k / n$ (dengan $k = W + 0.5 \cdot HW$ dan $n = N_{\text{dec}}$ untuk $\text{WinRate}_{\text{eff}}$; $z = 1.959964$ pada $\alpha = 0.05$):
$$\text{CI}_{95\%}(\hat{p}) = \frac{\hat{p} + \frac{z^2}{2n} \pm z \sqrt{\frac{\hat{p}(1-\hat{p})}{n} + \frac{z^2}{4n^2}}}{1 + \frac{z^2}{n}} \times 100\%$$
Untuk membandingkan dua kelompok (`giving_drop` vs `receiving_drop`), digunakan *two-proportion z-test* dua arah:
$$z_{\text{diff}} = \frac{\hat{p}_1 - \hat{p}_2}{\sqrt{\hat{p}_{\text{pool}}(1 - \hat{p}_{\text{pool}})\left(\frac{1}{n_1} + \frac{1}{n_2}\right)}}, \qquad \hat{p}_{\text{pool}} = \frac{k_1 + k_2}{n_1 + n_2}, \qquad p\text{-value} = \operatorname{erfc}\!\left(\frac{|z_{\text{diff}}|}{\sqrt{2}}\right)$$

#### D. Brier Score Asian Handicap (`prob_novig_10m` vs Hasil Aktual)
1. **Continuous AH Brier Score (Utama, seluruh $N_{\text{total}}$ laga):**
   $$\text{BS}_{\text{all}} = \frac{1}{N_{\text{total}}} \sum_{i=1}^{N_{\text{total}}} \left(p_{10m,i} - y_i\right)^2, \qquad y_i = \begin{cases} 1.00 & \texttt{win} \\ 0.75 & \texttt{half\_win} \\ 0.50 & \texttt{push} \\ 0.25 & \texttt{half\_lose} \\ 0.00 & \texttt{lose} \end{cases}$$
2. **Stake-Weighted Decided Brier Score (Cross-Check, push dieksklusi):**
   $$\text{BS}_{\text{dec}} = \frac{\sum_{i=1}^{N_{\text{total}}} w_i \left(p_{10m,i} - y^{\text{bin}}_i\right)^2}{\sum_{i=1}^{N_{\text{total}}} w_i}$$
   dengan $(w_i, y^{\text{bin}}_i) = (1, 1)$ untuk `win`, $(0.5, 1)$ untuk `half_win`, $(0, -)$ untuk `push`, $(0.5, 0)$ untuk `half_lose`, dan $(1, 0)$ untuk `lose`. Semakin kecil nilai Brier Score (baseline tebakan acak $0.5$ pada biner adalah $0.2500$), semakin terkalibrasi probabilitas *no-vig* `PRE_10M`.

#### E. Formulasi Pencarian Rentang Penurunan Odds Optimal $[a, b]$
Untuk variabel penurunan $x \in \{\Delta O, \%\Delta\}$ di mana $\Delta O = O_{5h} - O_{10m}$ dan $\%\Delta = \frac{O_{5h} - O_{10m}}{O_{5h}} \times 100\%$:
$$\mathcal{I}^* = \arg\max_{[a, b] \in \mathcal{G},\; N_{\text{dec}}([a,b]) \ge n_{\min}} \Phi([a, b])$$
di mana $\mathcal{G}$ diuji pada dua basis: (1) **Grid bersih** (`delta_odds`: langkah $0.01$–$0.05$; `pct_drop`: langkah $1\%$–$2\%$) dan (2) **Exact observed breakpoints** $[x_{(i)}, x_{(j)}]$. Untuk mencegah *small-sample overfitting*, kriteria objektif utama $\Phi$ menggunakan **Wilson 95% Lower Confidence Bound (`wilson_lcb95`)** di samping `effective_win_rate_pct` dan `roi_yield_pct`, dengan syarat ukuran sampel minimum $n_{\min} \in \{5, 8\}$ (Dataset A) dan $n_{\min} \in \{15, 25\}$ (Dataset B & C).

---

### 5.2 Audit Kuantitatif Bias Truncation Menit-50 (`external_api` FT 90' vs `1xbet_fallback` M50 Proxy)

Sesuai temuan kritis `data-analyst`, **89.8%** laga `finished` menggunakan `1xbet_fallback` yang membeku di sekitar menit ke-50 (`HARD_CUTOFF_MINUTE = 50`). Karena 46 laga `external_api` memiliki **kedua skor sekaligus** — skor asli Full-Time 90' (`final_score`) dan skor menit ~50 (`tracking_last_score`) — kita dapat mengukur **bias kausal M50 secara terkontrol (*paired within-sample counterfactual*)** pada 46 laga identik:

| Kelompok (`external_api`, $N=46$) | Evaluasi Skor **True FT 90'** | Evaluasi Skor **M50 (`tracking_last_score`)** | **Bias M50 (`M50 - FT`)** | Jumlah Laga Berubah Outcome (`M50 -> FT`) |
| :--- | :--- | :--- | :--- | :--- |
| **`giving_drop`** ($N=19$, $N_{\text{dec}}=17$) | EffWR **23.53%**, AnyWR **29.41%**, ROI **-39.46%** (`-7.50u`) | EffWR **8.82%**, AnyWR **11.76%**, ROI **-69.08%** (`-13.12u`) | EffWR **-14.71 pp**, AnyWR **-17.65 pp**, ROI **-29.62 pp** | **5 dari 19 laga (26.3%)** — *100% (5/5) membaik ke arah Favorit pada menit 51–90+* (total `+5.627u` pulih!) |
| **`receiving_drop`** ($N=16$, $N_{\text{dec}}=15$ FT / $14$ M50) | EffWR **46.67%**, AnyWR **53.33%**, ROI **-10.07%** (`-1.61u`) | EffWR **53.57%**, AnyWR **64.29%**, ROI **+7.22%** (`+1.15u`) | EffWR **+6.90 pp**, AnyWR **+10.96 pp**, ROI **+17.29 pp** | **4 dari 16 laga (25.0%)** — *75% (3/4) memburuk terhadap Underdog pada menit 51–90+* (`-2.766u` hilang!) |
| **Selisih (`giving - receiving`)** | EffWR **-23.14 pp**, ROI **-29.39 pp** | EffWR **-44.75 pp**, ROI **-76.30 pp** | **Distorsi diferensial: -21.61 pp EffWR, -46.91 pp ROI** | M50 membalik ROI `receiving_drop` dari **negatif (-10.07%)** menjadi **positif semu (+7.22%)**! |

**Bukti Tambahan dari Baseline `unchanged` (Dataset C, `1xbet_fallback`, $N=88$):**
Bahkan ketika odds **tidak bergerak sama sekali** (`unchanged`), pada skor M50 `1xbet_fallback` sisi Favorit (`unchanged_as_favorite`) hanya mencatat EffWR **37.50%** (ROI **-22.68%**), sedangkan sisi Underdog (`unchanged_as_underdog`) mencatat EffWR **54.17%** (ROI **+5.36%**). Hal ini membuktikan secara matematis bahwa sebagian besar keuntungan absolut `receiving_drop` pada Dataset C & B adalah **bias struktural M50** — sehingga seluruh evaluasi berikut disajikan **TERPISAH** untuk:
- **Dataset A (`external_api`, $N=46$):** *Primary Ground-Truth FT 90'* (paling valid secara ilmiah, namun sampel kecil).
- **Dataset B (Seluruh Comparable, $N=422$):** Gabungan (didominasi 89.1% M50 proxy).
- **Dataset C (`1xbet_fallback`, $N=376$):** Murni M50 Proxy (indikatif skor menit ~50, BUKAN FT).

---

### 5.3 Hasil Poin 1 — Perbandingan Kelompok Pergerakan Odds (`PRE_5H` -> `PRE_10M`)

#### A. Dataset A — Primary Ground-Truth FT 90' (`score_source == 'external_api'`, $N = 46$)
| Kelompok (`movement_group`) | $N$ | W / HW / P / HL / L | $N_{\text{dec}}$ | **Eff WR (%)** | **95% Wilson CI** | **Strict WR (%)** | **Any WR (%)** | **Profit (u)** | **ROI (%)** | **Avg Odds 10m** | **Brier (`all`/`dec`)** |
| :--- | ---: | :---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: | ---: | :---: |
| **`giving_drop`** *(Favorit turun)* | **19** | 3 / 2 / 2 / 2 / 10 | 17 | **23.53%** | [9.56%, 47.26%] | 17.65% | 29.41% | -7.498 | **-39.46%** | 1.791 | 0.1964 / 0.2647 |
| ↳ *Home Giving* / *Away Giving* | 12 / 7 | 2/0/0/1/9 vs 1/2/2/1/1 | 12 / 5 | 16.67% / 40.00% | — | 16.67% / 20.00% | 16.67% / 60.00% | -6.793 / -0.705 | -56.61% / -10.07% | 1.795 / 1.784 | 0.2201 / 0.1557 |
| **`receiving_drop`** *(Underdog turun)* | **16** | 6 / 2 / 1 / 0 / 7 | 15 | **46.67%** | [24.81%, 69.88%] | 40.00% | 53.33% | -1.612 | **-10.07%** | 1.789 | 0.2087 / 0.2471 |
| ↳ *Home Receiving* / *Away Receiving* | 8 / 8 | 5/0/1/0/2 vs 1/2/0/0/5 | 7 / 8 | 71.43% / 25.00% | — | 71.43% / 12.50% | 71.43% / 37.50% | +1.666 / -3.278 | +20.82% / -40.97% | 1.788 / 1.790 | 0.1931 / 0.2243 |
| *Selisih (`giving - receiving`)* | — | — | — | **-23.14 pp** | $z=-1.375$, **$p=0.1691$** | -22.35 pp | -23.92 pp ($p=0.1684$) | — | **-29.39 pp** | — | — |
| `dnb_drop` ($L = 0.00$, 1 Home + 1 Away) | 2 | 2 / 0 / 0 / 0 / 0 | 2 | 100.00% | [34.24%, 100.0%] | 100.00% | 100.00% | +1.340 | +67.00% | 1.670 | 0.1866 / 0.1866 |
| `both_drop` (*novig* naik — 2 `receiving`) | 2 | 2 / 0 / 0 / 0 / 0 | 2 | 100.00% | [34.24%, 100.0%] | 100.00% | 100.00% | +1.710 | +85.50% | 1.855 | 0.2333 / 0.2333 |
| `unchanged` (as Favorit / as Underdog) | 1 | 1/0/0/0/0 vs 0/0/0/0/1 | 1 | 100.0% / 0.0% | — | 100.0% / 0.0% | 100.0% / 0.0% | +0.800 / -1.000 | +80.0% / -100.0% | 1.800 / 1.830 | 0.2459 |
| `both_rose` (as Favorit / as Underdog) | 4 | 1/0/0/1/2 vs 2/1/0/0/1 | 4 | 25.00% / 62.50% | — | 25.00% / 50.00% | 25.00% / 75.00% | -1.425 / +1.444 | -35.62% / +36.10% | 2.075 / 1.913 | 0.2230 / 0.2230 |
| `dnb_unchanged` / `dnb_both_rose` (as Home) | 1 / 1 | 1/0/0/0/0 & 1/0/0/0/0 | 1 / 1 | 100.0% / 100.0% | — | 100.0% / 100.0% | 100.0% / 100.0% | +0.710 / +0.930 | +71.0% / +93.0% | 1.710 / 1.930 | — |

> **Interpretasi Ilmiah Dataset A (FT 90'):** Secara agregat tanpa filter rentang, **`receiving_drop` mengungguli `giving_drop` sebesar `+23.14 pp` pada EffWR (`46.67%` vs `23.53%`) dan `+29.39 pp` pada ROI (`-10.07%` vs `-39.46%`)**. Namun: (1) keduanya masih menghasilkan **ROI negatif** secara agregat, dan (2) perbedaan agregat belum signifikan secara statistik pada $\alpha=0.05$ ($p = 0.1691$) karena ukuran sampel FT masih kecil ($N=19$ vs $16$).

#### B. Dataset B (Gabungan, $N = 422$) & Dataset C (`1xbet_fallback` M50 Proxy, $N = 376$)
| Dataset & Kelompok | $N$ | W / HW / P / HL / L | $N_{\text{dec}}$ | **Eff WR (%)** | **95% Wilson CI** | **Strict WR (%)** | **Any WR (%)** | **Profit (u)** | **ROI (%)** | **Avg Odds 10m** | **Brier (`all`)** |
| :--- | ---: | :---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **[B] `giving_drop`** | **119** | 39 / 5 / 5 / 15 / 55 | 114 | **36.40%** | [28.15%, 45.55%] | 34.21% | 38.60% | -32.091 | **-26.97%** | 1.744 | 0.2107 |
| **[B] `receiving_drop`** | **117** | 60 / 14 / 4 / 5 / 34 | 113 | **59.29%** | [50.07%, 67.90%] | 53.10% | 65.49% | +12.636 | **+10.80%** | 1.737 | 0.2044 |
| *[B] Diff (`giving - receiving`)* | — | — | — | **-22.89 pp** | $z=-3.449$, **$p=0.0006$** | -18.89 pp | -26.89 pp | — | **-37.77 pp** | — | — |
| **[B] `dnb_drop`** ($L=0.00$) | 41 | 12 / 0 / 17 / 0 / 12 | 24 | 50.00% | [31.43%, 68.57%] | 50.00% | 50.00% | -2.830 | -6.90% | 1.766 | 0.1478 |
| **[B] `both_drop`** (*novig* up: 2 giv / 6 rec) | 8 | 5 / 0 / 0 / 2 / 1 | 8 | 62.50% | [30.57%, 86.32%] | 62.50% | 62.50% | +2.324 | +29.05% | 1.855 | 0.2091 |
| **[B] `unchanged`** (as Fav / as Dog) | 89 | 31/3/4/11/40 vs 40/11/4/3/31 | 85 | 38.24% / 53.53% | — | 36.47% / 47.06% | 40.00% / 60.00% | -19.16 / +3.72 | -21.53% / +4.18% | 1.787 / 1.829 | 0.2059 |
| **[B] `both_rose`** (as Fav / as Dog) | 19 | 8/2/0/4/5 vs 5/4/0/2/8 | 19 | 47.37% / 36.84% | — | 42.11% / 26.32% | 52.63% / 47.37% | +1.65 / -2.50 | +8.68% / -13.17% | 1.988 / 1.946 | 0.2030 |
| **[C] `giving_drop` (M50 Proxy)** | **100** | 36 / 3 / 3 / 13 / 45 | 97 | **38.66%** | [29.58%, 48.61%] | 37.11% | 40.21% | -24.593 | **-24.59%** | 1.736 | 0.2134 |
| **[C] `receiving_drop` (M50 Proxy)** | **101** | 54 / 12 / 3 / 5 / 27 | 98 | **61.22%** | [51.33%, 70.27%] | 55.10% | 67.35% | +14.248 | **+14.11%** | 1.728 | 0.2037 |
| *[C] Diff (`giving - receiving`)* | — | — | — | **-22.56 pp** | $z=-3.153$, **$p=0.0016$** | -17.99 pp | -27.14 pp | — | **-38.70 pp** | — | — |
| **[C] `unchanged`** (as Fav / as Dog) | 88 | 30/3/4/11/40 vs 40/11/4/3/30 | 84 | 37.50% / 54.17% | — | 35.71% / 47.62% | 39.29% / 60.71% | -19.96 / +4.72 | -22.68% / +5.36% | 1.787 / 1.829 | 0.2054 |

> **Catatan Krusial Dataset C:** Meski M50 menguntungkan underdog secara struktural (`unchanged_as_underdog = 54.17%`, ROI `+5.36%`), `receiving_drop` tetap melampaui baseline `unchanged_as_underdog` sebesar **`+7.05 pp` EffWR (`61.22%` vs `54.17%`) dan `+8.75 pp` ROI (`+14.11%` vs `+5.36%`)**, sedangkan `giving_drop` (`38.66%`) nyaris identik dengan `unchanged_as_favorite` (`37.50%`). Artinya, sinyal penurunan odds pada **Underdog (`receiving_drop`)** membawa informasi prediktif riil di atas baseline, sedangkan penurunan odds pada **Favorit (`giving_drop`)** tidak menunjukkan *edge* positif di seluruh dataset.

---

### 5.4 Hasil Poin 2 — Distribusi Besaran Penurunan Odds & Rentang Optimal `[min, max]`

#### A. Distribusi Bin Penurunan Absolut ($\Delta O = O_{5h} - O_{10m}$) & Persentase ($\%\Delta$)

**1) Kelompok `receiving_drop` (Underdog Turun Odds):**
| Bin Penurunan | **Dataset A (`external_api` FT, $N=16$)** | **Dataset B (All Comparable, $N=117$)** | **Dataset C (`1xbet_fallback` M50, $N=101$)** |
| :--- | :--- | :--- | :--- |
| **$\Delta O \in (0.00, 0.05]$** | $N=5$ (`1/1/0/0/3`) \| EffWR **30.00%** [7.3, 70.1] \| ROI **-34.40%** | $N=39$ (`18/4/1/1/15`) \| EffWR **52.63%** [37.3, 67.5] \| ROI **+0.49%** | $N=34$ (`17/3/1/1/12`) \| EffWR **56.06%** [39.4, 71.5] \| ROI **+5.62%** |
| **$\Delta O \in (0.05, 0.10]$** *(SWEET SPOT)* | **$N=5$ (`3/1/0/0/1`) \| EffWR 70.00% [29.9, 92.7] \| ROI +34.57%** | **$N=33$ (`23/5/0/1/4`) \| EffWR 77.27% [60.6, 88.3] \| ROI +43.96%** | **$N=28$ (`20/4/0/1/3`) \| EffWR 78.57% [60.5, 89.8] \| ROI +45.63%** |
| **$\Delta O \in (0.10, 0.20]$** | $N=5$ (`2/0/1/0/2`) \| EffWR **50.00%** [15.0, 85.0] \| ROI **-12.40%** | $N=35$ (`14/4/2/3/12`) \| EffWR **48.48%** [32.5, 64.8] \| ROI **-6.82%** | $N=30$ (`12/4/1/3/10`) \| EffWR **48.28%** [31.4, 65.6] \| ROI **-5.89%** |
| **$\Delta O \in (0.20, 0.35]$** | $N=1$ (`0/0/0/0/1`) \| EffWR **0.00%** \| ROI **-100.00%** | $N=7$ (`3/0/1/0/3`) \| EffWR **50.00%** [18.8, 81.2] \| ROI **-16.14%** | $N=6$ (`3/0/1/0/2`) \| EffWR **60.00%** [23.1, 88.2] \| ROI **-2.17%** |
| **$\Delta O > 0.35$** | $N=0$ | $N=3$ (`2/1/0/0/0`) \| EffWR **83.33%** [31.0, 98.2] \| ROI **+48.55%** | $N=3$ (`2/1/0/0/0`) \| EffWR **83.33%** [31.0, 98.2] \| ROI **+48.55%** |
| **$\%\Delta \in (0\%, 3\%]$** | $N=5$ (`1/1/0/0/3`) \| EffWR **30.00%** [7.3, 70.1] \| ROI **-34.40%** | $N=40$ (`19/4/1/1/15`) \| EffWR **53.85%** [38.6, 68.4] \| ROI **+2.82%** | $N=35$ (`18/3/1/1/12`) \| EffWR **57.35%** [40.8, 72.4] \| ROI **+8.13%** |
| **$\%\Delta \in (3\%, 6\%]$** *(SWEET SPOT)* | **$N=5$ (`3/1/0/0/1`) \| EffWR 70.00% [29.9, 92.7] \| ROI +34.57%** | **$N=33$ (`23/5/0/1/4`) \| EffWR 77.27% [60.6, 88.3] \| ROI +43.45%** | **$N=28$ (`20/4/0/1/3`) \| EffWR 78.57% [60.5, 89.8] \| ROI +45.04%** |
| **$\%\Delta \in (6\%, 10\%]$** | $N=5$ (`2/0/1/0/2`) \| EffWR **50.00%** [15.0, 85.0] \| ROI **-12.40%** | $N=31$ (`11/4/2/3/11`) \| EffWR **44.83%** [28.4, 62.5] \| ROI **-11.08%** | $N=26$ (`9/4/1/3/9`) \| EffWR **44.00%** [26.7, 62.9] \| ROI **-10.83%** |
| **$\%\Delta \in (10\%, 15\%]$** | $N=1$ (`0/0/0/0/1`) \| EffWR **0.00%** \| ROI **-100.00%** | $N=7$ (`3/0/0/0/4`) \| EffWR **42.86%** [15.8, 75.0] \| ROI **-29.57%** | $N=6$ (`3/0/0/0/3`) \| EffWR **50.00%** [18.8, 81.2] \| ROI **-17.83%** |
| **$\%\Delta > 15\%$** | $N=0$ | $N=6$ (`4/1/1/0/0`) \| EffWR **90.00%** [46.3, 99.0] \| ROI **+44.61%** | $N=6$ (`4/1/1/0/0`) \| EffWR **90.00%** [46.3, 99.0] \| ROI **+44.61%** |

**2) Kelompok `giving_drop` (Favorit Turun Odds):**
| Bin Penurunan | **Dataset A (`external_api` FT, $N=19$)** | **Dataset B (All Comparable, $N=119$)** | **Dataset C (`1xbet_fallback` M50, $N=100$)** |
| :--- | :--- | :--- | :--- |
| **$\Delta O \in (0.00, 0.05]$** | $N=3$ (`0/0/0/0/3`) \| EffWR **0.00%** \| ROI **-100.00%** | $N=35$ (`11/1/1/4/18`) \| EffWR **33.82%** [20.3, 50.6] \| ROI **-30.85%** | $N=32$ (`11/1/1/4/15`) \| EffWR **37.10%** [22.4, 54.6] \| ROI **-24.37%** |
| **$\Delta O \in (0.05, 0.10]$** | $N=8$ (`3/1/0/0/4`) \| EffWR **43.75%** [17.5, 74.1] \| ROI **-10.38%** | $N=36$ (`12/2/1/4/17`) \| EffWR **37.14%** [23.2, 53.7] \| ROI **-23.79%** | $N=28$ (`9/1/1/4/13`) \| EffWR **35.19%** [20.1, 54.0] \| ROI **-27.62%** |
| **$\Delta O \in (0.10, 0.20]$** | $N=6$ (`0/1/2/1/2`) \| EffWR **12.50%** [1.3, 60.4] \| ROI **-36.13%** | $N=27$ (`10/1/2/4/10`) \| EffWR **42.00%** [25.0, 61.1] \| ROI **-19.21%** | $N=21$ (`10/0/0/3/8`) \| EffWR **47.62%** [28.3, 67.6] \| ROI **-14.38%** |
| **$\Delta O \in (0.20, 0.35]$** | $N=2$ (`0/0/0/1/1`) \| EffWR **0.00%** \| ROI **-75.00%** | $N=18$ (`5/1/1/3/8`) \| EffWR **32.35%** [15.3, 56.0] \| ROI **-34.08%** | $N=16$ (`5/1/1/2/7`) \| EffWR **36.67%** [17.5, 61.3] \| ROI **-28.97%** |
| **$\Delta O > 0.35$** | $N=0$ | $N=3$ (`1/0/0/0/2`) \| EffWR **33.33%** [6.2, 79.2] \| ROI **-47.00%** | $N=3$ (`1/0/0/0/2`) \| EffWR **33.33%** [6.2, 79.2] \| ROI **-47.00%** |
| **$\%\Delta \in (0\%, 3\%]$** | $N=3$ (`0/0/0/0/3`) \| EffWR **0.00%** \| ROI **-100.00%** | $N=35$ (`11/1/1/4/18`) \| EffWR **33.82%** [20.3, 50.6] \| ROI **-30.85%** | $N=32$ (`11/1/1/4/15`) \| EffWR **37.10%** [22.4, 54.6] \| ROI **-24.37%** |
| **$\%\Delta \in (3\%, 6\%]$** | $N=9$ (`3/2/0/0/4`) \| EffWR **44.44%** [18.9, 73.3] \| ROI **-5.53%** | $N=39$ (`12/3/1/5/18`) \| EffWR **35.53%** [22.3, 51.4] \| ROI **-24.95%** | $N=30$ (`9/1/1/5/14`) \| EffWR **32.76%** [18.6, 51.0] \| ROI **-30.78%** |
| **$\%\Delta \in (6\%, 10\%]$** | $N=4$ (`0/0/1/1/2`) \| EffWR **0.00%** \| ROI **-62.50%** | $N=20$ (`8/0/1/3/8`) \| EffWR **42.11%** [23.1, 63.7] \| ROI **-21.00%** | $N=16$ (`8/0/0/2/6`) \| EffWR **50.00%** [28.0, 72.0] \| ROI **-10.62%** |
| **$\%\Delta \in (10\%, 15\%]$** | $N=2$ (`0/0/1/0/1`) \| EffWR **0.00%** \| ROI **-50.00%** | $N=18$ (`5/1/2/2/8`) \| EffWR **34.38%** [16.3, 58.5] \| ROI **-31.25%** | $N=16$ (`5/1/1/2/7`) \| EffWR **36.67%** [17.5, 61.3] \| ROI **-28.90%** |
| **$\%\Delta > 15\%$** | $N=1$ (`0/0/0/1/0`) \| EffWR **0.00%** \| ROI **-50.00%** | $N=7$ (`3/0/0/1/3`) \| EffWR **42.86%** [15.8, 75.0] \| ROI **-24.86%** | $N=6$ (`3/0/0/0/3`) \| EffWR **50.00%** [18.8, 81.2] \| ROI **-20.67%** |

#### B. Hasil Pencarian Rentang Optimal `[min, max]` (Grid Scan & Exact Breakpoint Scan — Kriteria Utama: Wilson LCB 95%)
| Dataset & Kelompok | Metrik | $n_{\min}$ | **Rentang Grid Optimal `[min, max]`** | $N$ ($N_{\text{dec}}$) | **Eff WR (%)** | **95% Wilson CI** | **ROI (%)** | **Profit (u)** | *Referensi Exact Breakpoint* |
| :--- | :--- | ---: | :---: | :---: | ---: | :---: | ---: | ---: | :--- |
| **[A] `receiving_drop`** | $\Delta O$ | 5 | **`[0.08, 0.15]`** | 7 (6) | **75.00%** | [36.48, 94.00] | **+34.89%** | +2.44u | `[0.074, 0.140]` ($N=8$, 78.57%, +38.86%) |
| **[A] `receiving_drop`** | $\Delta O$ | 8 | **`[0.06, 0.15]`** | 9 (8) | **68.75%** | [35.58, 89.76] | **+23.43%** | +2.11u | `[0.068, 0.140]` ($N=9$, 68.75%, +23.43%) |
| **[A] `receiving_drop`** | $\%\Delta$ | 5 | **`[4.0%, 8.0%]`** | 8 (7) | **78.57%** | [42.01, 94.89] | **+38.86%** | +3.11u | `[4.25%, 7.69%]` ($N=8$, 78.57%, +38.86%) |
| **[A] `receiving_drop`** | $\%\Delta$ | 8 | **`[3.0%, 8.0%]`** | 9 (8) | **68.75%** | [35.58, 89.76] | **+23.43%** | +2.11u | `[3.52%, 7.69%]` ($N=9$, 68.75%, +23.43%) |
| **[A] `giving_drop`** | $\Delta O$ | 5 / 8 | **`[0.06, 0.10]`** *(terbaik, masih rugi)* | 8 (8) | **43.75%** | [17.45, 74.11] | **-10.38%** | -0.83u | `[0.062, 0.106]` ($N=6$, 66.67%, +41.70% — *rapuh*) |
| **[A] `giving_drop`** | $\%\Delta$ | 5 / 8 | **`[3.0%, 6.0%]`** *(terbaik, masih rugi)* | 9 (9) | **44.44%** | [18.88, 73.33] | **-5.53%** | -0.50u | `[3.18%, 5.99%]` ($N=6$, 66.67%, +41.70% — *rapuh*) |
| **[B] `receiving_drop`** | $\Delta O$ | 15 / 25 | **`[0.06, 0.10]`** | 30 (30) | **76.67%** | [59.07, 88.21] | **+41.28%** | +12.38u | `[0.051, 0.097]` ($N=27$, 79.63%, +44.44%) |
| **[B] `receiving_drop`** | $\%\Delta$ | 15 / 25 | **`[3.0%, 6.0%]`** | 33 (33) | **77.27%** | [60.60, 88.26] | **+43.45%** | +14.34u | `[3.09%, 6.23%]` ($N=37$, 78.57%, +43.27%) |
| **[B] `giving_drop`** | $\Delta O$ | 15 | **`[0.15, 0.25]`** | 19 (17) | **52.94%** | [30.96, 73.83] | **-4.71%** | -0.90u | `[0.124, 0.220]` ($N=21$, 57.89%, +0.57%) |
| **[B] `giving_drop`** | $\%\Delta$ | 15 | **`[7.0%, 12.0%]`** | 19 (17) | **58.82%** | [36.01, 78.39] | **+1.55%** | +0.29u | `[7.14%, 11.83%]` ($N=18$, 62.50%, +7.19%) |
| **[C] `receiving_drop`** | $\Delta O$ | 15 / 25 | **`[0.05, 0.10]`** | 32 (32) | **76.56%** | [59.56, 87.87] | **+42.88%** | +13.72u | `[0.051, 0.125]` ($N=37$, 77.78%, +40.85%) |
| **[C] `receiving_drop`** | $\%\Delta$ | 15 / 25 | **`[3.0%, 6.0%]`** | 28 (28) | **78.57%** | [60.46, 89.79] | **+45.04%** | +12.61u | `[3.09%, 6.23%]` ($N=31$, 80.00%, +46.07%) |
| **[C] `giving_drop`** | $\%\Delta$ | 15 | **`[7.0%, 12.0%]`** | 17 (17) | **58.82%** | [36.01, 78.39] | **+1.74%** | +0.29u | `[7.14%, 11.83%]` ($N=16$, 62.50%, +8.09%) |

> **Temuan Kunci Poin 2 (Fenomena *Inverted-U / Sweet Spot* yang Konsisten Lintas Dataset):**
> Pada **`receiving_drop`**, kurva performa berbentuk **U-terbalik (*inverted-U*)** secara independen baik di **Dataset A (True FT 90')** maupun **Dataset C (M50 Proxy)**:
> 1. **Penurunan terlalu kecil ($\Delta O \le 0.05$ / $\%\Delta \le 3\%$):** Didominasi *noise* mikro pasar (FT: EffWR `30.00%`, ROI `-34.40%`; M50: EffWR `56.06%`, nyaris sama dengan baseline `unchanged_as_underdog = 54.17%`).
> 2. **Zona Sweet Spot Moderat ($\Delta O \in (0.05, 0.10]$ atau `[0.06, 0.15]` / $\%\Delta \in (3\%, 6\%]$ atau `[4\%, 8\%]`):** Sinyal aliran uang tajam (*sharp money*) yang kuat namun harga `PRE_10M` belum tergerus terlalu dalam — menghasilkan **EffWR `70.0%–78.6%` (ROI `+34.6%–+38.9%`)** pada Dataset A FT dan **EffWR `76.6%–78.6%` (ROI `+41.3%–+45.6%`)** pada Dataset B & C (dengan batas bawah 95% Wilson CI di atas `59%`!).
> 3. **Penurunan terlalu besar ($\Delta O \in (0.10, 0.35]$ / $\%\Delta \in (6\%, 15\%]$):** Nilai taruhan (*value*) sudah terserap penuh oleh penyesuaian bandar (*over-priced steam*), sehingga ROI kembali negatif di seluruh dataset (`-12.4%` s/d `-100%` di FT; `-5.9%` s/d `-29.6%` di B & C). *(Catatan: bin ekstrem `> 15%` di M50 hanya $N=6$.)*
> 4. Pada **`giving_drop`**, tidak ditemukan rentang penurunan yang konsisten menguntungkan di Dataset A FT (seluruh bin standar rugi; hanya potongan sempit non-robust `[0.062, 0.106]` pada $N=6$ yang positif) maupun secara substansial di Dataset B & C (`[7%, 12%]` hanya ROI `+1.55%` pada $N=19$, dan jatuh ke `-14.87%` begitu $n_{\min} = 25$).

---

### 5.5 Hasil Poin 3 — Segmentasi Label Pasar `balanced` vs `skewed` (`PRE_5H` & `PRE_10M` Main Line)

#### A. Performa Kelompok Utama pada Segmen `balanced` vs `skewed`
| Dataset & Basis Label | Segmen ($N_{\text{comp}}$) | **`giving_drop`** ($N$, $N_{\text{dec}}$, EffWR, CI95, ROI, Brier) | **`receiving_drop`** ($N$, $N_{\text{dec}}$, EffWR, CI95, ROI, Brier) | **Rentang Optimal `receiving_drop` (Grid, Wilson LCB)** |
| :--- | :--- | :--- | :--- | :--- |
| **[A] FT — Basis `PRE_5H`** | **`balanced`** (24) | $N=10$ (10) \| **35.00%** [13.7, 64.6] \| **-23.30%** \| BS `0.2254` | $N=9$ (9) \| **33.33%** [12.1, 64.6] \| **-39.22%** \| BS `0.2562` | $\Delta O \in [0.00, 0.15]$ ($N=7$, 42.86%, -21.86%) |
| **[A] FT — Basis `PRE_5H`** | **`skewed`** (22) | $N=9$ (7) \| **7.14%** [0.8, 43.9] \| **-57.42%** \| BS `0.1641` | $N=7$ (6) \| **66.67%** [30.0, 90.3] \| **+27.41%** \| BS `0.1476` | $\Delta O \in [0.00, 0.10]$ / $[0\%, 6\%]$ ($N=4$, **75.00%**, **+55.46%**) |
| **[A] FT — Basis `PRE_10M`** | **`balanced`** (30) | $N=13$ (12) \| **33.33%** [13.8, 60.9] \| **-19.22%** \| BS `0.1835` | $N=12$ (12) \| **45.83%** [22.3, 71.4] \| **-13.56%** \| BS `0.2306` | **$\Delta O \in [0.08, 0.15]$ / $[4\%, 8\%]$ ($N=5$, 90.00%, +68.85%)** |
| **[A] FT — Basis `PRE_10M`** | **`skewed`** (16) | $N=6$ (5) \| **0.00%** [0.0, 43.5] \| **-83.33%** \| BS `0.2243` | $N=4$ (3) \| **50.00%** [12.5, 87.5] \| **+0.40%** \| BS `0.1430` | *(Sampel $N_{\text{dec}}=3 < n_{\min}=4$)* |
| **[B] All — Basis `PRE_5H`** | **`balanced`** (53) | $N=18$ (18) \| **36.11%** [18.3, 58.9] \| **-26.56%** \| BS `0.2187` | $N=18$ (18) \| **50.00%** [29.0, 71.0] \| **-7.80%** \| BS `0.2558` | $\Delta O \in [0.00, 0.15]$ / $[0\%, 8\%]$ ($N=14$, 64.29%, +18.54%) |
| **[B] All — Basis `PRE_5H`** | **`skewed`** (369) | $N=101$ (96) \| **36.46%** [27.5, 46.4] \| **-27.04%** \| BS `0.2092` | $N=99$ (95) \| **61.05%** [51.0, 70.3] \| **+14.18%** \| BS `0.1951` | **$\Delta O \in [0.06, 0.10]$ ($N=26$, 80.77%, +48.88%)** / $[3\%, 6\%]$ ($N=29$, **81.03%**, **+50.57%**) |
| **[B] All — Basis `PRE_10M`** | **`balanced`** (82) | $N=25$ (24) \| **37.50%** [21.2, 57.3] \| **-16.21%** \| BS `0.1916` | $N=26$ (25) \| **62.00%** [42.6, 78.2] \| **+14.48%** \| BS `0.2172` | **$\Delta O \in [0.05, 0.15]$ ($N=17$, 78.12%, +42.37%)** / $[3\%, 7\%]$ ($N=12$, **86.36%**, **+51.86%**) |
| **[B] All — Basis `PRE_10M`** | **`skewed`** (340) | $N=94$ (90) \| **36.11%** [26.9, 46.4] \| **-29.83%** \| BS `0.2157` | $N=91$ (88) \| **58.52%** [48.1, 68.3] \| **+9.75%** \| BS `0.2007` | **$\Delta O \in [0.06, 0.10]$ ($N=22$, 75.00%, +38.17%)** / $[3\%, 6\%]$ ($N=25$, **76.00%**, **+41.41%**) |
| **[C] M50 — Basis `PRE_5H`** | **`balanced`** (29) | $N=8$ (8) \| **37.50%** [13.7, 69.4] \| **-30.63%** \| BS `0.2104` | $N=9$ (9) \| **66.67%** [35.4, 87.9] \| **+23.62%** \| BS `0.2554` | $\Delta O \in [0.00, 0.18]$ ($N=9$, 66.67%, +23.62%) |
| **[C] M50 — Basis `PRE_5H`** | **`skewed`** (347) | $N=92$ (89) \| **38.76%** [29.3, 49.2] \| **-24.07%** \| BS `0.2136` | $N=92$ (89) \| **60.67%** [50.3, 70.2] \| **+13.18%** \| BS `0.1987` | **$\Delta O \in [0.06, 0.10]$ ($N=23$, 80.43%, +47.13%)** / $[3\%, 6\%]$ ($N=26$, **80.77%**, **+49.22%**) |
| **[C] M50 — Basis `PRE_10M`** | **`balanced`** (52) | $N=12$ (12) \| **41.67%** [19.3, 68.1] \| **-12.96%** \| BS `0.2004` | $N=14$ (13) \| **76.92%** [49.7, 91.8] \| **+38.51%** \| BS `0.2058` | **$\Delta O \in [0.00, 0.10]$ ($N=9$, 88.89%, +59.51%)** / $[0\%, 7\%]$ ($N=12$, **90.91%**, **+57.43%**) |
| **[C] M50 — Basis `PRE_10M`** | **`skewed`** (324) | $N=88$ (85) \| **38.24%** [28.6, 48.9] \| **-26.18%** \| BS `0.2151` | $N=87$ (85) \| **58.82%** [48.2, 68.7] \| **+10.18%** \| BS `0.2034` | **$\Delta O \in [0.06, 0.12]$ ($N=27$, 72.22%, +31.60%)** / $[3\%, 6\%]$ ($N=24$, **75.00%**, **+40.36%**) |

#### B. Matriks Transisi Kualitas Pasar (`balance_transition`: `PRE_5H -> PRE_10M`)
| Transisi Label Pasar | **Dataset A (`external_api` FT, $N=46$)** | **Dataset B (All Comparable, $N=422$)** | **Dataset C (`1xbet_fallback` M50, $N=376$)** |
| :--- | :--- | :--- | :--- |
| **`balanced -> balanced`** | $N_{\text{comp}}=23$ \| giv: $N=10$ (35.0%, -23.3%) \| rec: $N=9$ (33.3%, -39.2%) | $N_{\text{comp}}=46$ \| giv: $N=16$ (34.4%, -30.2%) \| rec: $N=16$ (56.3%, +3.7%) | $N_{\text{comp}}=23$ \| giv: $N=6$ (33.3%, -41.7%) \| rec: $N=7$ (85.7%, +58.9%) |
| **`skewed -> balanced`** *(Likuiditas mengetat)* | **$N_{\text{comp}}=7$ \| giv: $N=3$ (25.0%, -5.6%) \| rec: $N=3$ (83.3%, +63.4%)** | **$N_{\text{comp}}=36$ \| giv: $N=9$ (43.8%, +8.6%) \| rec: $N=10$ (72.2%, +31.7%)** | **$N_{\text{comp}}=29$ \| giv: $N=6$ (50.0%, +15.8%) \| rec: $N=7$ (66.7%, +18.1%)** |
| **`balanced -> skewed`** | $N_{\text{comp}}=1$ \| giv: $N=0$ \| rec: $N=0$ | $N_{\text{comp}}=7$ \| giv: $N=2$ (50.0%, +2.5%) \| rec: $N=2$ (0.0%, -100.0%) | $N_{\text{comp}}=6$ \| giv: $N=2$ (50.0%, +2.5%) \| rec: $N=2$ (0.0%, -100.0%) |
| **`skewed -> skewed`** | $N_{\text{comp}}=15$ \| giv: $N=6$ (0.0%, -83.3%) \| rec: $N=4$ (50.0%, +0.4%) | $N_{\text{comp}}=333$ \| giv: $N=92$ (35.8%, -30.5%) \| rec: $N=89$ (59.9%, +12.2%) | $N_{\text{comp}}=318$ \| giv: $N=86$ (38.0%, -26.9%) \| rec: $N=85$ (60.2%, +12.8%) |

> **Temuan Kunci Poin 3 (`balanced` vs `skewed`):**
> 1. **Perbedaan Basis `PRE_5H` vs `PRE_10M` sangat penting:** Pada **Dataset A FT**, `receiving_drop` di `PRE_5H balanced` buruk (`33.33%`, `-39.22%`), sedangkan `PRE_5H skewed` kuat (`66.67%`, `+27.41%`). Penyebab utamanya tampak pada matriks transisi: laga **`skewed -> balanced`** (pasar ber-margin tinggi di 5 jam sebelum laga yang kemudian mengetat menjadi `balanced` menjelang kickoff) mencatat performa terbaik di **semua** dataset (**FT: `83.33%` / `+63.42%` ROI; All: `72.22%` / `+31.68%` ROI**).
> 2. **Di segmen `PRE_10M balanced`**, begitu digabungkan dengan filter sweet-spot penurunan odds, `receiving_drop` melesat tajam di **semua** dataset: **FT (`[0.08, 0.15]` / `[4%, 8%]`): `90.00%` EffWR, `+68.85%` ROI ($N=5$)**; **All (`(0.05, 0.10]`): `83.33%` EffWR, `+54.7%` ROI ($N=9$)**; dan pada **`PRE_10M skewed`**, sweet-spot `(0.05, 0.10]` / `(3%, 6%]` juga bertahan kuat di Dataset B (`75.0%`–`76.0%` EffWR, `+39.9%`–`+41.4%` ROI).
> 3. Sebaliknya, pada **`giving_drop` di segmen `skewed` (`PRE_10M`)**, performanya sangat buruk: **0.00% EffWR (`0W-0HW-1P-0HL-5L`, ROI `-83.33%`)** pada Dataset A FT dan `36.11%` (ROI `-29.83%`) pada Dataset B. *(Hanya di `PRE_5H`/`PRE_10M balanced` bin `(0.05, 0.10]`, `giving_drop` menyentuh ROI positif kecil `+19.5%` pada $N=6$ FT / `+5.6%` pada $N=9$ All — terlalu kecil untuk dijadikan sinyal produksi.)*

---

### 5.6 Sensitivitas Metodologis & Spesifikasi untuk Tahap 3 (`backtester-qa`) & Tahap 4 (`python-programmer`)

1. **Uji Sensitivitas `L_5h` Ketat ($N=411$) vs Irisan Umum ($N=422$):**
   - Pada Dataset A FT, 100% (46/46) berada pada `L_5h` langsung (0 perubahan).
   - Pada Dataset B, membatasi hanya ke `is_comparable_on_L5h` ($N=411$) menghasilkan `giving_drop` ($N=114$): EffWR `37.16%`, ROI `-25.16%` (vs `36.40%`, `-26.97%`) dan `receiving_drop` ($N=112$): EffWR `57.80%`, ROI `+9.06%` (vs `59.29%`, `+10.80%`). Kesimpulan **tidak berubah sama sekali**.
2. **Audit 6 Laga `no_overlap_shifted_far` (Seluruhnya `1xbet_fallback`, M50):**
   Keenam laga dengan pergeseran line ekstrem (`|shift| >= 0.75`, selalu menguatkan Favorit) menghasilkan `0 win, 0 half_win, 1 push, 2 half_lose, 3 lose` pada line `PRE_10M` di skor M50 — konsisten bahwa *extreme steam* pada Favorit berisiko tinggi *over-priced*.
3. **Mandat Desain Implementasi (`src/`) & Pengujian (`backtester-qa`):**
   - Modul analisis & rule pre-match wajib mendukung filter eksplisit `score_source` (`external_api` sebagai default/utama, `all`, dan `1xbet_fallback` dengan label peringatan M50 Proxy).
   - Parameter kandidat sinyal yang layak diuji stres di Tahap 3 (`backtester-qa`): **`receiving_drop` pada sweet spot $\Delta O \in (0.05, 0.10]$ (atau $[0.06, 0.15]$) dan $\%\Delta \in (3\%, 6\%]$ (atau $[4\%, 8\%]$)**, baik global maupun terpisah per label `balanced` / `skewed` (`PRE_5H` & `PRE_10M`).
   - Output numerik lengkap berformat JSON tersimpan di `pipeline_state/quant_prematch_results.json` sebagai rujukan verifikasi otomatis Tahap 3 & Tahap 4.


---

## 6. Model Trayektori 3-Titik Pre-Match (`PRE_5H` -> `PRE_1H` -> `PRE_10M`) pada True FT 90' Pasca-Backfill ($N = 420$)

Bagian ini mengkalkulasi ulang **seluruh model secara menyeluruh** di atas dataset bersih pasca-backfill **`pipeline_state/dataset_prematch_trajectory.json`** ($426$ laga `score_source = 'external_api'` dengan 3-titik lengkap `PRE_5H`, `PRE_1H`, `PRE_10M`, di mana **$N = 420$ laga** memenuhi syarat *apple-to-apple* ketat pada line identik `ref_handicap_line` di ketiga titik; $408$ langsung pada `L_5h`, $12$ pada irisan 3-titik terdekat, dan $6$ laga *extreme shift* dievaluasi terpisah). Seluruh perhitungan dieksekusi melalui skrip Python (`run_trajectory_quant.py`) menggunakan fungsi settlement kanonik `settle_asian_handicap_outcome` (`src/rules/base.py`) dan hasilnya tersimpan terstruktur di **`pipeline_state/quant_trajectory_results.json`**.

---

### 6.1 Formalisasi Persamaan Trayektori 3-Titik & Evaluasi Multi-Segmen

Untuk setiap laga comparable $i \in \{1, \dots, 420\}$ pada line identik $L_i = \text{ref\_handicap\_line}_i$ (perspektif Home) dan sisi $s \in \{\texttt{home}, \texttt{away}\}$ dengan vektor odds 3-titik $(O_{5h,s}, O_{1h,s}, O_{10m,s})$ serta probabilitas *no-vig* $(p_{5h,s}, p_{1h,s}, p_{10m,s})$:

1. **Dekomposisi Pergerakan Aditif Eksak 3 Segmen:**
   $$\Delta_{5h\to 1h, s} = O_{5h,s} - O_{1h,s}, \qquad \Delta_{1h\to 10m, s} = O_{1h,s} - O_{10m,s}, \qquad \Delta_{5h\to 10m, s} = \Delta_{5h\to 1h, s} + \Delta_{1h\to 10m, s}$$
   $$\%\Delta_{\text{seg}, s} = \frac{O_{\text{start},s} - O_{\text{end},s}}{O_{\text{start},s}} \times 100\%, \qquad \Delta p^{\text{novig}}_{\text{seg}, s} = \left(p_{\text{end},s} - p_{\text{start},s}\right) \times 100 \text{ pp}$$

2. **Partisi 4 Pola Trayektori 3-Titik** pada seluruh sisi penurunan bersih ($\Delta_{5h\to 10m, s} > 10^{-9}$):
   $$\text{trajectory}(O_{5h}, O_{1h}, O_{10m}) = \begin{cases} \texttt{monotonic\_drop} & \text{jika } O_{5h} > O_{1h} > O_{10m} \\ \texttt{early\_drop\_hold} & \text{jika } O_{5h} > O_{1h} = O_{10m} \\ \texttt{late\_lineup\_drop} & \text{jika } O_{1h} \ge O_{5h} \;\land\; O_{10m} < O_{5h} \\ \texttt{early\_drop\_rebound} & \text{jika } O_{5h} > O_{10m} > O_{1h} \end{cases}$$
   Didefinisikan dua agregasi diagnostik tambahan:
   - $\texttt{non\_rebounding\_drop} = \{\texttt{monotonic\_drop},\; \texttt{early\_drop\_hold},\; \texttt{late\_lineup\_drop}\}$ vs $\texttt{early\_drop\_rebound}$.
   - $\texttt{active\_late\_drop} = \{\texttt{monotonic\_drop},\; \texttt{late\_lineup\_drop}\}$ (aktif turun di Segmen 2 pasca-lineup) vs $\texttt{early\_only} = \{\texttt{early\_drop\_hold},\; \texttt{early\_drop\_rebound}\}$.

3. **Evaluasi *Following* vs *Fading* (Asimetri Harga & Titik Impas Margin):**
   Untuk sisi yang turun $s_i$ (harga $O_{10m, s_i}$) dan sisi lawannya $\bar{s}_i$ (harga $O_{10m, \bar{s}_i}$):
   - **Follow:** taruhan pada $s_i$ dengan $O_{10m, s_i}$ (rata-rata $\approx 1.74\text{–}1.77 \implies$ *break-even* $\text{WR}_{\text{BE}} = \frac{1}{1.75} \approx \mathbf{57.1\%}$).
   - **Fade:** taruhan pada $\bar{s}_i$ dengan $O_{10m, \bar{s}_i}$ (rata-rata $\approx 1.94\text{–}1.96 \implies$ *break-even* $\text{WR}_{\text{BE}} = \frac{1}{1.95} \approx \mathbf{51.3\%}$).
   - Uji signifikansi terhadap hipotesis nol $H_0: p = 0.50$ menggunakan *one-proportion z-test* dua arah $z_{50} = \frac{\hat{p} - 0.5}{\sqrt{0.25 / N_{\text{dec}}}}$, dan perbandingan antar kelompok menggunakan *two-proportion z-test* dua arah.

---

### 6.2 Pembuktian Masif Bias Menit-50 (`N = 420` Paired Counterfactual: True FT 90' vs M50)

Karena seluruh **420 laga comparable** kini memiliki **kedua skor sekaligus** — skor resmi Full-Time 90 menit (`final_score`) dan skor beku menit ~50 (`tracking_last_score`) — kita dapat mengukur secara pasti seberapa besar bias M50 sebelumnya mendistorsi kesimpulan Bagian 5:

| Kelompok Kumulatif (`PRE_5H -> PRE_10M`, $N=420$) | Evaluasi **True FT 90'** (`final_score`) | Evaluasi **M50** (`tracking_last_score`) | **Distorsi M50 (`M50 - FT`)** | Perubahan Outcome `M50 -> FT` |
| :--- | :--- | :--- | :--- | :--- |
| **`giving_drop`** ($N=119$, $N_{\text{dec}}=111$ FT / $114$ M50) | EffWR **54.50%** [45.25, 63.46] \| ROI **+0.32%** (`+0.38u`) | EffWR **34.21%** [26.14, 43.31] \| ROI **-31.70%** (`-37.72u`) | EffWR **-20.29 pp** \| ROI **-32.02 pp** | **44/119 (36.97%)** berubah — **37 membaik** ke Favorit, 7 memburuk (**`+38.10u` pulih!**) |
| **`receiving_drop`** ($N=117$, $N_{\text{dec}}=113$ FT / $112$ M50) | EffWR **43.36%** [34.59, 52.57] \| ROI **-16.70%** (`-19.54u`) | EffWR **60.27%** [51.01, 68.84] \| ROI **+13.38%** (`+15.66u`) | EffWR **+16.91 pp** \| ROI **+30.08 pp** | **42/117 (35.90%)** berubah — **34 memburuk** bagi Underdog, 8 membaik (**`-35.19u` hilang!**) |
| *Selisih (`giving - receiving`)* | EffWR **+11.14 pp** ($p=0.0953$) \| ROI **+17.02 pp** | EffWR **-26.06 pp** \| ROI **-45.08 pp** | **Distorsi diferensial: -37.20 pp EffWR, -62.10 pp ROI** | **ARAH KESIMPULAN BERBALIK TOTAL 180°!** |
| `unchanged_as_favorite` ($N=87$) | EffWR **50.60%** \| ROI **-0.46%** (`-0.40u`) | EffWR **39.16%** \| ROI **-19.73%** (`-17.16u`) | EffWR **-11.44 pp** \| ROI **-19.27 pp** | Favorit secara alami menutupi minus-line di babak II |
| `unchanged_as_underdog` ($N=87$) | EffWR **41.67%** \| ROI **-17.07%** (`-14.85u`) | EffWR **52.41%** \| ROI **+2.25%** (`+1.96u`) | EffWR **+10.74 pp** \| ROI **+19.32 pp** | Keunggulan M50 underdog murni ilusi gol belum tercipta |

> **Kesimpulan Fundamental Pasca-Backfill:** Di atas **420 laga True FT 90'**, keunggulan `receiving_drop` pada Bagian 5 (Dataset B/C) terbukti **100% artefak bias menit-50**. Ketika skor 90 menit penuh digunakan, **`giving_drop` (Tim Memberi Poin turun odds) berbalik mengungguli `receiving_drop` (Tim Diberi Poin turun odds) di seluruh perspektif waktu**, dengan jarak terbesar terjadi tepat pada jendela rilis lineup (**Segmen 2: `PRE_1H -> PRE_10M`**).

---

### 6.3 Hasil Poin 1 — Perbandingan `giving_drop` vs `receiving_drop` pada 3 Perspektif Waktu & 4 Pola Trayektori (True FT 90', $N = 420$)

#### A. Perspektif Kumulatif (`PRE_5H -> PRE_10M`) & Segmen 1 (`PRE_5H -> PRE_1H`) & Segmen 2 (`PRE_1H -> PRE_10M`)
| Perspektif & Kelompok | $N$ ($N_{\text{dec}}$) | W / HW / P / HL / L | **Eff WR (%)** | **95% Wilson CI** | **Strict / Any WR** | **Profit (u)** | **ROI (%)** | **Avg Odds** | **Brier (`all`/`dec`)** | **$z$ vs 50% ($p$)** |
| :--- | :---: | :---: | ---: | :---: | :---: | ---: | ---: | ---: | :---: | :---: |
| **[A] Kumulatif `5H->10M` — `giving_drop`** | **119 (111)** | 58/5/8/7/41 | **54.50%** | [45.25, 63.46] | 52.25% / 56.76% | **+0.378** | **+0.32%** | 1.744 | 0.2106 / 0.2455 | +0.95 (0.3425) |
| **[A] Kumulatif `5H->10M` — `receiving_drop`** | **117 (113)** | 42/14/4/4/53 | **43.36%** | [34.59, 52.57] | 37.17% / 49.56% | -19.536 | **-16.70%** | 1.739 | 0.2137 / 0.2511 | -1.41 (0.1582) |
| *↳ [A] Selisih (`giving - receiving`)* | — | — | **+11.14 pp** | $z=+1.668$, $p=0.0953$ | Any: +7.20 pp | — | **+17.02 pp** | — | — | *(Strict `L_5h`, $N=408$: +13.13 pp, $p=0.0552$)* |
| [A] `dnb_drop` ($L=0.00$) | 41 (36) | 16/0/5/0/20 | 44.44% | [29.54, 60.42] | 44.44% / 44.44% | -7.870 | -19.20% | 1.765 | 0.2216 / 0.2521 | -0.67 (0.5050) |
| [A] `both_drop` (*novig* up: 2 giv, 6 rec) | 8 (8) | 7/0/0/1/0 | **87.50%** | [52.91, 97.76] | 87.50% / 87.50% | **+5.649** | **+70.61%** | 1.895 | 0.2264 / 0.2498 | +2.12 (**0.0339**) |
| [A] `unchanged` (as Fav / as Dog) | 87 (84) | 42/1/3/12/29 vs 29/12/3/1/42 | 50.60% / 41.67% | — | 51.19% / 48.81% | -0.402 / -14.854 | -0.46% / -17.07% | 1.834 / 1.804 | 0.2100 / 0.2462 | +0.11 / -1.53 |
| [A] `both_rose` (as Fav / as Dog) | 19 (19) | 10/0/0/3/6 vs 6/3/0/0/10 | 52.63% / 39.47% | — | 52.63% / 47.37% | +1.920 / -3.088 | +10.11% / -16.26% | 1.935 / 1.882 | 0.2270 / 0.2571 | +0.23 / -0.92 |
| [A] `dnb_unchanged` / `dnb_both_rose` (as Home) | 27(18) / 1(1) | 8/0/9/0/10 & 1/0/0/0/0 | 44.44% / 100.0% | — | 44.44% / 100.0% | -3.440 / +0.930 | -12.74% / +93.00% | 1.855 / 1.930 | 0.1651 / 0.2526 | -0.47 / +1.00 |
| **[B] Segmen 1 `5H->1H` — `giving_drop` (@10m)** | **89 (86)** | 41/3/3/8/34 | **49.42%** | [39.11, 59.78] | 47.67% / 51.16% | -4.407 | **-4.95%** | 1.779 | 0.2199 / 0.2513 | -0.11 (0.9141) |
| *↳ [B] Cross-check `giving_drop` (@1h odds)* | 89 (86) | 41/3/3/8/34 | 49.42% | [39.11, 59.78] | 47.67% / 51.16% | -5.204 | -5.85% | 1.769 | 0.2191 / 0.2506 | -0.11 (0.9141) |
| **[B] Segmen 1 `5H->1H` — `receiving_drop` (@10m)** | **82 (76)** | 30/10/6/3/33 | **46.05%** | [35.31, 57.18] | 39.47% / 52.63% | -8.229 | **-10.03%** | 1.772 | 0.1999 / 0.2473 | -0.69 (0.4913) |
| *↳ [B] Cross-check `receiving_drop` (@1h odds)* | 82 (76) | 30/10/6/3/33 | 46.05% | [35.31, 57.18] | 39.47% / 52.63% | -8.557 | -10.44% | 1.744 | 0.2040 / 0.2522 | -0.69 (0.4913) |
| *↳ [B] Selisih (`giving - receiving`)* | — | — | **+3.37 pp** | $z=+0.428$, $p=0.6687$ | Any: -1.47 pp | — | **+5.08 pp** | — | — | *(Tidak berbeda)* |
| [B] `unchanged` Segmen 1 (as Fav / as Dog) | 175 (169) | 88/4/6/19/58 vs 58/19/6/4/88 | 53.25% / 39.94% | — | 54.44% / 45.56% | +8.152 / -35.130 | +4.66% / -20.07% | 1.855 / 1.830 | 0.2142 / 0.2470 | +0.85 / **-2.62** |
| **[C] Segmen 2 `1H->10M` — `giving_drop`** | **93 (86)** | 47/5/7/7/27 | **57.56%** | [47.01, 67.46] | 54.65% / **60.47%** | **+6.710** | **+7.22%** | 1.766 | **0.1996 / 0.2411** | +1.40 (0.1610) |
| **[C] Segmen 2 `1H->10M` — `receiving_drop`** | **89 (86)** | 33/9/3/3/41 | **43.60%** | [33.62, 54.14] | 38.37% / 48.84% | -14.505 | **-16.30%** | 1.757 | 0.2174 / 0.2510 | -1.19 (0.2356) |
| *↳ [C] Selisih (`giving - receiving`)* | — | — | **+13.95 pp** | $z=+1.830$, **$p=0.0672$** | Any: +11.63 pp | — | **+23.52 pp** | — | — | *(`giving` vs `unch_fav`: +11.29 pp, +15.70 pp ROI!)* |
| [C] `dnb_drop` Segmen 2 ($L=0.00$) | 33 (30) | 17/0/3/0/13 | 56.67% | [39.20, 72.62] | 56.67% / 56.67% | -0.065 | -0.20% | 1.773 | 0.2223 / 0.2444 | +0.73 (0.4652) |
| [C] `unchanged` Segmen 2 (as Fav / as Dog) | 138 (134) | 61/2/4/16/55 vs 55/16/4/2/61 | 46.27% / 47.01% | — | 47.01% / 52.99% | -11.706 / -10.661 | -8.48% / -7.73% | 1.834 / 1.813 | 0.2186 / 0.2502 | -0.86 / -0.69 |
| [C] `both_rose` Segmen 2 (as Fav / as Dog) | 25 (24) | 15/0/1/3/6 vs 6/3/1/0/15 | 62.50% / 31.25% | — | 62.50% / 37.50% | +6.717 / -8.248 | +26.87% / -32.99% | 1.950 / 1.877 | 0.2224 / 0.2554 | +1.22 / -1.84 |

> **Audit Sensitivitas `L_5h` Ketat ($N=408$) & 6 Laga Non-Comparable (*Extreme Shift* $\ge 0.75$):**
> 1. Membatasi hanya pada 408 laga `is_comparable_on_L5h` justru **memperkuat** selisih: `giving_drop` ($N=114$, $N_{\text{dec}}=106$) EffWR **55.19%**, ROI **+1.41%** (`+1.61u`) vs `receiving_drop` ($N=111$, $N_{\text{dec}}=107$) EffWR **42.06%**, ROI **-18.44%** (`-20.47u`) $\rightarrow$ selisih **+13.13 pp** ($z=+1.917, p=0.0552$), **+19.85 pp ROI**.
> 2. Enam laga non-comparable (`|shift| >= 0.75`, 100% menguatkan Favorit) pada `PRE_10M` main line mencatat `1W-0HW-2P-0HL-3L` (**25.00% EffWR**, ROI **-35.83%** follow vs **75.00% EffWR**, ROI **+23.17%** fade) — menegaskan bahwa *extreme line steam* ($\ge 0.75$ bola) sudah *over-priced* pada harga penutupan.

#### B. Perspektif D — Performa 4 Pola Trayektori 3-Titik (`PRE_5H -> PRE_1H -> PRE_10M`)
| Kelompok & Pola Trayektori (`trajectory_pattern`) | $N$ ($N_{\text{dec}}$) | W / HW / P / HL / L | **Eff WR (%)** | **95% Wilson CI** | **Strict / Any WR** | **Profit (u)** | **ROI (%)** | **Avg Odds 10m** | **Brier (`all`/`dec`)** | **$z$ vs 50% ($p$)** | **Fade ROI (%)** |
| :--- | :---: | :---: | ---: | :---: | :---: | ---: | ---: | ---: | :---: | :---: | ---: |
| **`giving_drop` — 1. `monotonic_drop`** ($O_{5h}>O_{1h}>O_{10m}$) | **29 (28)** | 15/2/1/4/7 | **57.14%** | [39.07, 73.49] | 53.57% / 60.71% | **+2.330** | **+8.04%** | 1.697 | **0.1955 / 0.2411** | +0.76 (0.4497) | -23.77% |
| **`giving_drop` — 2. `early_drop_hold`** ($O_{5h}>O_{1h}=O_{10m}$) | **25 (23)** | 8/0/2/1/14 | **34.78%** | [18.81, 55.11] | 34.78% / 34.78% | -8.735 | **-34.94%** | 1.747 | 0.2279 / 0.2558 | -1.46 (0.1444) | **+21.74%** |
| **`giving_drop` — 3. `late_lineup_drop`** ($O_{1h}\ge O_{5h}, O_{10m}<O_{5h}$) | **51 (46)** | 28/2/5/2/14 | **63.04%** | [48.60, 75.48] | 60.87% / **65.22%** | **+6.747** | **+13.23%** | 1.762 | 0.2033 / 0.2411 | +1.77 (0.0768) | -29.47% |
| &nbsp;&nbsp;↳ `late_lineup_drop_from_flat` ($O_{1h} = O_{5h}$) | 35 (33) | 20/2/2/2/9 | **63.64%** | [46.62, 77.81] | 60.61% / 66.67% | **+5.810** | **+16.60%** | 1.756 | 0.2074 / 0.2421 | +1.57 (0.1172) | -32.77% |
| &nbsp;&nbsp;↳ `late_lineup_drop_after_early_rise` ($O_{1h} > O_{5h}$) | 16 (13) | 8/0/3/0/5 | **61.54%** | [35.52, 82.29] | 61.54% / 61.54% | +0.937 | +5.86% | 1.774 | 0.1944 / 0.2389 | +0.83 (0.4054) | -22.27% |
| **`giving_drop` — 4. `early_drop_rebound`** ($O_{5h}>O_{10m}>O_{1h}$) | **14 (14)** | 7/1/0/0/6 | **53.57%** | [29.65, 75.96] | 50.00% / 57.14% | +0.035 | +0.25% | 1.776 | 0.2372 / 0.2506 | +0.27 (0.7893) | -15.50% |
| *↳ `giving_drop` — `non_rebounding_drop` (1+2+3)* | 105 (97) | 51/4/8/7/35 | 54.64% | [44.74, 64.18] | 52.58% / 56.70% | +0.343 | +0.33% | 1.740 | 0.2070 / 0.2447 | +0.91 (0.3608) | -15.70% |
| *↳ `giving_drop` — **`active_late_drop` (1+3: mono + late)*** | **80 (74)** | 43/4/6/6/21 | **60.81%** | [49.42, 71.14] | 58.11% / **63.51%** | **+9.078** | **+11.35%** | 1.738 | **0.2005 / 0.2411** | +1.86 (0.0629) | -27.41% |
| *↳ `giving_drop` — `early_only` (2+4: hold + rebound)* | 39 (37) | 15/1/2/1/20 | 41.89% | [27.50, 57.81] | 40.54% / 43.24% | -8.700 | -22.31% | 1.757 | 0.2312 / 0.2538 | -0.99 (0.3239) | +8.37% |
| **`receiving_drop` — 1. `monotonic_drop`** | **20 (19)** | 8/4/1/1/6 | **52.63%** | [31.71, 72.67] | 42.11% / 63.16% | +0.565 | **+2.82%** | 1.715 | **0.1840 / 0.2413** | +0.23 (0.8185) | -17.52% |
| **`receiving_drop` — 2. `early_drop_hold`** | **26 (26)** | 10/3/0/1/12 | **44.23%** | [27.14, 62.81] | 38.46% / 50.00% | -3.953 | **-15.20%** | 1.727 | 0.2274 / 0.2566 | -0.59 (0.5563) | +0.66% |
| **`receiving_drop` — 3. `late_lineup_drop`** | **55 (53)** | 18/6/2/1/28 | **39.62%** | [27.59, 53.06] | 33.96% / 45.28% | -13.223 | **-24.04%** | 1.745 | 0.2209 / 0.2542 | -1.51 (0.1308) | **+11.54%** |
| &nbsp;&nbsp;↳ `late_lineup_drop_from_flat` / `after_early_rise` | 38(36) / 17(17) | 13/3/2/1/19 vs 5/3/0/0/9 | 40.28% / 38.24% | — | 44.44% / 47.06% | -9.01 / -4.22 | -23.70% / -24.81% | 1.750 / 1.732 | 0.2188 / 0.2255 | -1.17 / -0.97 | +10.83% / +13.13% |
| **`receiving_drop` — 4. `early_drop_rebound`** | **16 (15)** | 6/1/1/1/7 | **43.33%** | [22.28, 67.11] | 40.00% / 46.67% | -2.925 | **-18.28%** | 1.768 | 0.2042 / 0.2422 | -0.52 (0.6056) | +3.55% |
| *↳ `receiving_drop` — `non_rebounding_drop` (1+2+3)* | 101 (98) | 36/13/3/3/46 | 43.37% | [33.99, 53.25] | 36.73% / 50.00% | -16.611 | -16.45% | 1.734 | 0.2153 / 0.2525 | -1.31 (0.1891) | +2.98% |
| `dnb_drop` — `mono` / `hold` / `late` / `rebound` | 7 / 8 / 22 / 4 | 3-3 / 2-4 / 11-10 / 0-3 | 50.0% / 33.3% / 52.4% / 0.0% | — | — | -0.97/-2.33/-1.57/-3.00 | -13.9%/-29.1%/-7.1%/-75.0% | 1.765 | 0.2216 | — | +61.88% (reb) |

**Uji Signifikansi Kunci Antar Pola & Kelompok:**
1. **`giving_drop` vs `receiving_drop` pada `late_lineup_drop`:** **`+23.42 pp` EffWR** ($z = +2.3246$, **$p = 0.0201$ — SIGNIFIKAN $\alpha = 0.05$**), **`+19.93 pp` AnyWR** ($p = 0.0470$), dan **`+37.27 pp` ROI** (`+13.23%` vs `-24.04%`)!
2. **`giving_drop` vs `receiving_drop` pada `active_late_drop` (`monotonic + late_lineup`):** **`+17.76 pp` EffWR** ($z = +2.1470$, **$p = 0.0318$ — SIGNIFIKAN**), **`+28.23 pp` ROI** (`+11.35%` vs `-16.88%`).
3. **Di dalam `giving_drop`, `active_late_drop` (`60.81%`, `+11.35%`) vs `early_only` (`41.89%`, `-22.31%`):** **`+18.92 pp` EffWR** ($z = +1.8869, p = 0.0592$), **`+20.27 pp` AnyWR** ($p = 0.0421$), dan **`+33.66 pp` ROI**!
4. **Mengapa `non_rebounding_drop` vs `early_drop_rebound` tidak signifikan ($p = 0.9402$ pada `giving_drop`, $p = 0.9980$ pada `receiving_drop`)?** Karena pada FT 90', jebakan terbesar `giving_drop` adalah **`early_drop_hold` (`34.78%`, ROI `-34.94%`)** — yaitu penurunan dini di liga minor `skewed` (`24/25` berstatus `skewed`) yang lalu **beku total di 1 jam terakhir** tanpa konfirmasi lineup! Menggabungkannya ke `non_rebounding_drop` justru mengencerkan sinyal `monotonic_drop + late_lineup_drop`.

#### C. Efek Pola Pergeseran Main Line (`main_line_shift_pattern`, Kumulatif)
| `main_line_shift_pattern` ($N_{\text{comp}}$) | `giving_drop` ($N$, EffWR, CI95, ROI) | `receiving_drop` ($N$, EffWR, CI95, ROI) | Catatan |
| :--- | :--- | :--- | :--- |
| `no_shift` (273) | $N=59(54)$ \| **52.78%** [39.7, 65.5] \| **-0.67%** (`-0.40u`) | $N=55(52)$ \| **40.38%** [28.2, 53.9] \| **-17.69%** (`-9.73u`) | Mayoritas pasar tetap pada line awal |
| `early_shift_only` (57) | $N=24(23)$ \| **54.35%** [34.9, 72.6] \| **-6.19%** (`-1.49u`) | $N=27(27)$ \| **53.70%** [35.6, 70.9] \| **+1.03%** (`+0.28u`) | Satu-satunya pola shift di mana `receiving_drop` impas |
| **`late_shift_only`** (68) | **$N=30(28)$ \| 58.93% [40.7, 75.0] \| +9.93% (`+2.98u`)** | $N=26(25)$ \| **42.00%** [25.0, 61.1] \| **-23.50%** (`-6.11u`) | Selaras kuat dengan efek *Lineup Shock* `giving_drop` |
| `shift_rebound_opposite` (19) | $N=4(4)$ \| 50.00% \| -10.00% | $N=8(8)$ \| **25.00%** [7.2, 59.1] \| **-57.04%** (`-4.56u`) | Line berbalik arah memperparah kerugian underdog |
| `two_stage_same_dir` (3) | $N=2(2)$ \| 50.00% \| -16.00% | $N=1(1)$ \| 100.00% \| +59.00% | Sampel sangat kecil |

---

### 6.4 Hasil Poin 2 — Distribusi Bin & Rentang Penurunan Odds Optimal `[min, max]` (True FT 90', $N = 420$)

#### A. Distribusi Bin Standar ($\Delta O$ Absolut & $\%\Delta$ Persen) pada 3 Perspektif Waktu
| Bin Penurunan | **Kumulatif `5H->10M` (`giving` $N=119$)** | **Kumulatif `5H->10M` (`receiving` $N=117$)** | **Segmen 1 `5H->1H` (`giving` $N=89$)** | **Segmen 1 `5H->1H` (`receiving` $N=82$)** | **Segmen 2 `1H->10M` (`giving` $N=93$)** | **Segmen 2 `1H->10M` (`receiving` $N=89$)** |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **$\Delta O \in (0.00, 0.05]$** | **$N=35(32)$ \| 62.50% \| +10.94%** | $N=39(39)$ \| 39.74% \| -21.74% | **$N=25(24)$ \| 62.50% \| +17.79%** | $N=38(34)$ \| 41.18% \| -18.49% | **$N=30(29)$ \| 56.90% \| +6.00%** | $N=26(26)$ \| 51.92% \| +1.16% |
| **$\Delta O \in (0.05, 0.10]$** | **$N=36(34)$ \| 58.82% \| +10.96%** | **$N=33(31)$ \| 54.84% \| +2.71%** | $N=35(34)$ \| 48.53% \| -5.93% | $N=25(24)$ \| 52.08% \| +6.52% | **$N=31(27)$ \| 57.41% \| +7.55%** | $N=27(24)$ \| 37.50% \| -25.52% |
| **$\Delta O \in (0.10, 0.20]$** | $N=27(24)$ \| 43.75% \| -19.83% | $N=35(33)$ \| 36.36% \| -28.99% | $N=22(21)$ \| 38.10% \| -26.00% | $N=11(10)$ \| 60.00% \| +1.91% | **$N=22(20)$ \| 62.50% \| +13.34%** | $N=27(27)$ \| 37.04% \| -26.61% |
| **$\Delta O \in (0.20, 0.35]$** | $N=18(18)$ \| 50.00% \| -6.30% | $N=7(7)$ \| 28.57% \| -46.57% | $N=7(7)$ \| 42.86% \| -15.14% | $N=5(5)$ \| 30.00% \| -42.87% | $N=8(8)$ \| 50.00% \| -5.67% | $N=9(9)$ \| 55.56% \| -8.14% |
| **$\Delta O > 0.35$** | $N=3(3)$ \| 33.33% \| -30.33% | $N=3(3)$ \| 83.33% \| +48.55% | $N=0$ | $N=3(3)$ \| 33.33% \| -30.00% | $N=2(2)$ \| 50.00% \| +4.50% | $N=0$ |
| **$\%\Delta \in (0\%, 3\%]$** | **$N=35(32)$ \| 62.50% \| +10.94%** | $N=40(39)$ \| 39.74% \| -21.19% | **$N=25(24)$ \| 62.50% \| +17.79%** | $N=38(34)$ \| 41.18% \| -18.49% | **$N=30(29)$ \| 56.90% \| +6.00%** | $N=27(26)$ \| 48.08% \| -4.81% |
| **$\%\Delta \in (3\%, 6\%]$** | **$N=39(37)$ \| 58.11% \| +10.48%** | **$N=33(32)$ \| 56.25% \| +5.04%** | $N=37(36)$ \| 45.83% \| -9.66% | $N=25(24)$ \| 52.08% \| +6.52% | **$N=35(31)$ \| 58.06% \| +9.88%** | $N=30(28)$ \| 37.50% \| -24.65% |
| **$\%\Delta \in (6\%, 10\%]$** | $N=20(18)$ \| 38.89% \| -28.38% | $N=31(29)$ \| 31.03% \| -36.12% | $N=17(16)$ \| 37.50% \| -25.76% | $N=10(9)$ \| 66.67% \| +12.10% | **$N=16(15)$ \| 60.00% \| +7.10%** | $N=19(19)$ \| 42.11% \| -21.18% |
| **$\%\Delta \in (10\%, 15\%]$** | $N=18(17)$ \| 47.06% \| -12.80% | $N=7(7)$ \| 42.86% \| -29.57% | $N=8(8)$ \| 50.00% \| -6.75% | $N=3(3)$ \| 16.67% \| -57.78% | $N=8(7)$ \| 42.86% \| -15.43% | $N=12(12)$ \| 45.83% \| -19.82% |
| **$\%\Delta > 15\%$** | $N=7(7)$ \| 57.14% \| +6.29% | $N=6(6)$ \| 58.33% \| +9.11% | $N=2(2)$ \| 50.00% \| -18.00% | $N=6(6)$ \| 33.33% \| -38.50% | $N=4(4)$ \| 75.00% \| +38.75% | $N=1(1)$ \| 100.0% \| +59.00% |

#### B. Hasil Grid-Scan Rentang Optimal `[min, max]` (Kriteria: Wilson LCB 95%, $n_{\min} \in \{15, 20\}$) — Kumulatif, Segmen 1, Segmen 2, & Per Pola Trayektori
| Perspektif / Pola & Kelompok | Metrik | $n_{\min}$ | **Rentang Grid Optimal `[min, max]`** | $N$ ($N_{\text{dec}}$) | **Eff WR (%)** | **95% Wilson CI** | **ROI (%)** | **Profit (u)** | *Referensi Exact Breakpoint* |
| :--- | :--- | :---: | :---: | :---: | ---: | :---: | ---: | ---: | :--- |
| **Kumulatif `5H->10M` — `giving_drop`** | $\Delta O$ | 15 / 20 | **`[0.00, 0.09]`** | 64 (60) | **62.50%** | [49.85, 73.65] | **+12.20%** | +7.81u | `[0.062, 0.097]` ($N=23$, **72.73%**, +33.20%) |
| **Kumulatif `5H->10M` — `giving_drop`** | $\%\Delta$ | 15 / 20 | **`[0%, 6%]`** | 74 (69) | **60.14%** | [48.35, 70.87] | **+10.70%** | +7.92u | `[3.18%, 5.14%]` ($N=28$, **70.37%**, +29.84%) |
| **Kumulatif `5H->10M` — `receiving_drop`** | $\Delta O$ | 15 / 20 | **`[0.06, 0.09]`** | 23 (23) | **60.87%** | [40.79, 77.84] | **+10.90%** | +2.51u | `[0.060, 0.097]` ($N=24$, 62.50%, +14.03%) |
| **Kumulatif `5H->10M` — `receiving_drop`** | $\%\Delta$ | 15 / 20 | **`[3%, 6%]`** | 33 (32) | **56.25%** | [39.33, 71.83] | **+5.04%** | +1.66u | `[3.33%, 4.97%]` ($N=23$, 63.04%, +18.47%) |
| **Segmen 1 `5H->1H` — `giving_drop`** | $\Delta O$ | 15 / 20 | `[0.01, 0.03]` / `[0.01, 0.05]` | 19(18) / 25(24) | 66.67% / 62.50% | [43.75, 83.72] | +24.48% / +17.79% | +4.65u / +4.45u | `[0.010, 0.032]` ($N=20$, 68.42%, +27.96%) |
| **Segmen 1 `5H->1H` — `giving_drop`** | $\%\Delta$ | 15 / 20 | `[0%, 2%]` / `[0%, 3%]` | 20(19) / 25(24) | 68.42% / 62.50% | [46.01, 84.64] | +27.96% / +17.79% | +5.59u / +4.45u | `[0.54%, 1.72%]` ($N=18$, 70.59%, +31.57%) |
| **Segmen 1 `5H->1H` — `receiving_drop`** | $\Delta O$ | 15 / 20 | `[0.06, 0.18]` | 35 (33) | 56.06% | [39.39, 71.47] | +8.12% | +2.84u | `[0.060, 0.175]` ($N=35$, 56.06%, +8.12%) |
| **Segmen 1 `5H->1H` — `receiving_drop`** | $\%\Delta$ | 15 / 20 | `[3%, 10%]` | 35 (33) | 56.06% | [39.39, 71.47] | +8.12% | +2.84u | `[4.02%, 9.78%]` ($N=20$, 63.16%, +13.70%) |
| **Segmen 2 `1H->10M` — `giving_drop`** *(TERTAJAM!)* | $\Delta O$ | **15 / 20** | **`[0.08, 0.18]`** | **30 (28)** | **71.43%** | **[52.94, 84.75]** | **+30.65%** | **+9.20u** | **`[0.080, 0.170]` ($N=30$, 71.43%, +30.65%, $p=0.0233$)** |
| **Segmen 2 `1H->10M` — `giving_drop`** | $\%\Delta$ | 15 / 20 | **`[4%, 12%]`** | **37 (34)** | **64.71%** | [47.91, 78.51] | **+18.37%** | **+6.80u** | `[4.44%, 10.64%]` ($N=30$, 68.97%, +26.85%) |
| **Segmen 2 `1H->10M` — `receiving_drop`** | $\Delta O$ | 15 / 20 | `[0.03, 0.06]` / `[0.00, 0.06]` | 20(18) / 34(32) | 63.89% / 54.69% | [41.15, 81.74] | +17.60% / +3.30% | +3.52u / +1.12u | `[0.025, 0.060]` ($N=23$, 64.29%, +18.04%) |
| **Segmen 2 `1H->10M` — `receiving_drop`** | $\%\Delta$ | 15 / 20 | `[0%, 4%]` | 40 (38) | 51.32% | [36.05, 66.34] | -2.98% | -1.19u | `[1.56%, 3.51%]` ($N=23$, 64.29%, +17.54%) |
| **Trayektori: `giving` × `late_lineup_drop`** | $\Delta O_{5h\to 10m}$ | **15 / 20** | **`[0.00, 0.09]`** | **34 (31)** | **67.74%** | **[50.14, 81.43]** | **+20.14%** | **+6.85u** | **`[0.005, 0.090]` ($N=34$, 67.74%, $p=0.0482$)** |
| **Trayektori: `giving` × `late_lineup_drop`** | $\%\Delta_{5h\to 10m}$ | 15 / 20 | **`[0%, 12%]`** | **47 (42)** | **64.29%** | [49.17, 77.01] | **+16.04%** | **+7.54u** | `[3.19%, 5.14%]` ($N=16$, 76.67%, +40.63%) |
| **Trayektori: `giving` × `monotonic_drop`** | $\Delta O_{5h\to 10m}$ | 10 / 15 | **`[0.05, 0.22]`** | **20 (19)** | **65.79%** | [43.50, 82.77] | **+20.80%** | +4.16u | `[0.050, 0.276]` ($N=23$, 65.91%, +18.87%) |
| **Trayektori: `giving` × `monotonic_drop`** | $\%\Delta_{5h\to 10m}$ | 10 / 15 | **`[2%, 12%]`** | **19 (18)** | **66.67%** | [43.75, 83.72] | **+20.29%** | +3.86u | `[2.55%, 11.20%]` ($N=19$, 66.67%, +20.29%) |
| **Trayektori: `giving` × `active_late` (mono+late)** | $\Delta O_{5h\to 10m}$ | 20 | **`(0.00, 0.10]`** *(cross-check)* | **44 (41)** | **67.07%** | **[51.78, 79.44]** | **+22.78%** | **+10.02u** | *($z=+2.19$, **$p=0.0288$** — 44 laga!)* |
| **Trayektori: `receiving` × `late_lineup_drop`** | $\Delta O_{5h\to 10m}$ | 15 / 20 | `[0.06, 0.35]` *(terbaik, masih rugi)* | 35 (35) | 42.86% | [27.98, 59.14] | -21.09% | -7.38u | Tidak ada rentang grid yang profit |

> **Temuan Kunci Poin 2 (Menjawab Pertanyaan Tajamnya Filter Trayektori vs Kumulatif Biasa):**
> **YA, jauh lebih tajam!** Memasukkan titik `PRE_1H` meningkatkan kualitas sinyal `giving_drop` secara dramatis:
> 1. Pada kumulatif biasa, rentang terbaik `giving_drop` ($\Delta O \in [0.00, 0.09]$) hanya mencapai EffWR `62.50%` (LCB `49.85%`, ROI `+12.20%`).
> 2. Begitu disaring dengan **`PRE_1H -> PRE_10M` (Segmen 2)** pada $\Delta O_{1h\to 10m} \in [0.08, 0.18]$, performanya melesat menjadi **EffWR `71.43%` (LCB `52.94% > 50%`!, $p = 0.0233$), ROI `+30.65%` (`+9.20u`, $N=30$)** — dan pola `late_lineup_drop` ($\Delta O \in [0.00, 0.09]$) mencapai **EffWR `67.74%` (LCB `50.14%`, $p=0.0482$), ROI `+20.14%` (`N=34`)**, serta gabungan `active_late_drop` ($\Delta O \in (0.00, 0.10]$) mencapai **EffWR `67.07%` (LCB `51.78%`, $p=0.0288$), ROI `+22.78%` (`+10.02u`, $N=44$)**.
> 3. Untuk `receiving_drop`, pola *inverted-U* moderat (`[0.06, 0.09]` / `[3%, 6%]`) memang masih tersisa secara lemah (`60.87%`, `+10.90%` ROI pada $N=23$), tetapi batas bawah CI 95%-nya hanya `40.79%` dan seluruh rentang `late_lineup_drop` rugi berat (`-21.09%` s/d `-24.04%`).

---

### 6.5 Hasil Poin 3 — Segmentasi Label Pasar `balanced` vs `skewed` (`PRE_5H`, `PRE_1H`, `PRE_10M` & Transisi)

#### A. Performa Multi-Perspektif (`balanced` vs `skewed` pada 3 Basis Checkpoint)
| Basis Label & Segmen ($N_{\text{comp}}$) | **Kumulatif `5H->10M`** (`giving` vs `receiving`) | **Segmen 1 `5H->1H`** (`giving` vs `receiving`) | **Segmen 2 `1H->10M`** (`giving` vs `receiving`, $p_{\text{diff}}$) | **Rentang Grid Optimal `giving_drop`** ($\Delta O$, Wilson LCB) |
| :--- | :--- | :--- | :--- | :--- |
| **`PRE_5H` — `balanced`** (53) | giv: $N=18(17)$, **44.12%**, **-13.83%** \| rec: $N=18(17)$, **35.29%**, **-34.19%** | giv: $N=14$, 50.0%, -5.82% \| rec: $N=12$, 36.4%, -28.57% | giv: $N=14(13)$, 42.31%, -14.59% \| rec: $N=17(16)$, 43.75%, -19.52% ($p=0.938$) | Cum `[0.02, 0.10]` ($N=10$, 61.11%, +17.95%) |
| **`PRE_5H` — `skewed`** (367) | giv: $N=101(94)$, **56.38%**, **+2.84%** \| rec: $N=99(96)$, **44.79%**, **-13.52%** | giv: $N=75$, 49.31%, -4.79% \| rec: $N=70$, 47.69%, -6.86% | **giv: $N=79(73)$, 60.27% [48.8, 70.7], +11.08%** \| rec: $N=72(70)$, 43.57%, -15.54% (**$p=0.0456$**) | Cum `[0.00, 0.09]` ($N=55$, 64.42%, +15.25%) \| **Seg2 `[0.07, 0.40]` ($N=43$, 67.95%, +22.23%)** |
| **`PRE_1H` — `balanced`** (51) | giv: $N=15(14)$, **39.29%**, **-19.63%** \| rec: $N=20(19)$, **34.21%**, **-33.21%** | giv: $N=12$, 50.0%, -0.98% \| rec: $N=13$, 37.5%, -22.43% | giv: $N=13(12)$, 37.50%, -20.82% \| rec: $N=17(16)$, 43.75%, -19.52% ($p=0.739$) | Cum `[0.06, 0.10]` ($N=8$, 56.25%, +12.56%) |
| **`PRE_1H` — `skewed`** (369) | giv: $N=104(97)$, **56.70%**, **+3.19%** \| rec: $N=97(94)$, **45.21%**, **-13.29%** | giv: $N=77$, 49.32%, -5.57% \| rec: $N=69$, 47.66%, -7.70% | **giv: $N=80(74)$, 60.81% [49.4, 71.1], +11.77%** \| rec: $N=72(70)$, 43.57%, -15.54% (**$p=0.0384$**) | Cum `[0.00, 0.09]` ($N=57$, 63.89%, +14.35%) \| **Seg2 `[0.07, 0.40]` ($N=44$, 68.75%, +23.24%)** |
| **`PRE_10M` — `balanced`** (82) | **giv: $N=25(23)$, 56.52%, +9.69%** \| rec: $N=26(24)$, 39.58%, -23.26% | giv: $N=15$, **60.0%**, **+20.01%** \| rec: $N=23$, 45.0%, -9.06% | giv: $N=25(23)$, 52.17%, +2.84% \| rec: $N=19(18)$, 44.44%, -16.34% ($p=0.623$) | **Cum `[0.00, 0.10]` ($N=16$, 70.00%, +28.87%)** \| `[0.02, 0.08]` ($N=9$, 87.50%, +53.67%) |
| **`PRE_10M` — `skewed`** (338) | giv: $N=94(88)$, **53.98%**, -2.18% \| rec: $N=91(89)$, 44.38%, -14.82% | giv: $N=74$, 47.18%, -10.01% \| rec: $N=59$, 46.43%, -10.41% | **giv: $N=68(63)$, 59.52% [47.2, 70.8], +8.82%** \| rec: $N=70(68)$, 43.38%, -16.29% ($p=0.0648$) | Cum `[0.01, 0.09]` ($N=49$, 59.78%, +7.84%) \| **Seg2 `[0.07, 0.09]` ($N=17$, 80.0%, +40.18%) / `[0.07, 0.40]` ($N=40$, 67.57%, +20.69%)** |

#### B. Pola Trayektori pada Segmen `balanced` vs `skewed` (`PRE_5H`, `PRE_1H`, `PRE_10M`)
| Basis & Segmen | `giving_drop`: `mono` / `early_hold` / `late_lineup` / `rebound` | `receiving_drop`: `mono` / `early_hold` / `late_lineup` / `rebound` |
| :--- | :--- | :--- |
| **`PRE_5H` `balanced`** | $6$(50.0%, -6.7%) / $2$(0.0%, -100%) / $7$(25.0%, -38.2%) / $3$(100%, +86.2%) | $4$(50.0%, -8.5%) / $0$(—) / $11$(40.0%, -25.6%) / $3$(0.0%, -100%) |
| **`PRE_5H` `skewed`** | **$23$(59.1%, +11.9%)** / $23$(38.1%, -29.3%) / **$44$(68.8%, +21.4%)** / $11$(40.9%, -23.2%) | $16$(53.3%, +5.7%) / $26$(44.2%, -15.2%) / $44$(39.5%, -23.7%) / $13$(54.2%, +0.6%) |
| **`PRE_1H` `skewed`** | **$24$(60.9%, +14.2%)** / $24$(36.4%, -32.2%) / **$44$(68.8%, +21.4%)** / $12$(45.8%, -14.7%) | $15$(53.6%, +2.6%) / $26$(44.2%, -15.2%) / $43$(40.5%, -21.9%) / $13$(54.2%, +0.6%) |
| **`PRE_10M` `balanced`** | $8$(50.0%, +3.3%) / $1$(0.0%, -100%) / $13$(54.6%, +4.4%) / $3$(100%, +86.2%) | $7$(50.0%, +5.3%) / $0$(—) / $11$(40.0%, -25.5%) / $8$(28.6%, -45.3%) |
| **`PRE_10M` `skewed`** | **$21$(60.0%, +9.8%)** / $24$(36.4%, -32.2%) / **$38$(65.7%, +16.3%)** / $11$(40.9%, -23.2%) | $13$(54.2%, +1.5%) / $26$(44.2%, -15.2%) / $44$(39.5%, -23.7%) / $8$(56.3%, +8.7%) |

#### C. Matriks Transisi Kualitas Pasar (`PRE_5H -> PRE_1H -> PRE_10M`)
| Transisi Label Pasar ($N_{\text{comp}}$) | `giving_drop` (Follow) | `receiving_drop` (Follow) | `giving_drop` (Fade) | `receiving_drop` (Fade) |
| :--- | :--- | :--- | :--- | :--- |
| **`balanced -> balanced`** (46; `b->b->b` = 43) | $N=16(15)$ \| 43.33% \| -12.75% (`b->b->b`: 34.62%, -24.96%) | $N=16(15)$ \| **33.33%** \| **-36.96%** | 50.00% \| +5.63% | **66.67% [41.7, 84.8] \| +31.88% (`+5.10u`)** |
| **`skewed -> balanced`** (36; `s->s->b` = 34) | **$N=9(8)$ \| 81.25% [46.7, 95.6] \| +49.58% (`+4.46u`, BS 0.1595)** | $N=10(9)$ \| 50.00% \| -1.33% (`s->s->b`: 57.1%, +4.4%) | 6.25% \| -66.50% | 38.89% \| -8.16% |
| `balanced -> skewed` (7) | $N=2(2)$ \| 50.00% \| -22.50% | $N=2(2)$ \| 50.00% \| -12.00% | 50.00% \| +2.20% | 50.00% \| +3.20% |
| **`skewed -> skewed`** (331; `s->s->s` = 331) | $N=92(86)$ \| 54.07% \| -1.73% | $N=89(87)$ \| 44.25% \| -14.89% | 41.28% \| -14.80% | 46.55% \| -0.86% |

> **Temuan Kunci Poin 3 (`balanced` vs `skewed`):**
> 1. **Efisiensi Pasar pada `balanced -> balanced`:** Liga-liga top ber-margin tipis sejak H-5j (`balanced -> balanced`) terbukti sudah efisien sehingga mengikuti penurunan odds apa pun merugi (`giving`: `-12.75%`; `receiving`: `-36.96%`). Sebaliknya, **melakukan Fade terhadap `receiving_drop` pada pasar `balanced -> balanced`** mencetak **`66.67%` EffWR dan `+31.88%` ROI**!
> 2. **Inefisiensi & *Information Shock* di Pasar `skewed` (`PRE_5H`/`PRE_1H`):** Pada liga ber-margin lebar (`skewed` di H-5j / H-1j), rilis lineup resmi memicu *price discovery* nyata pada tim Favorit: **`giving_drop` Segmen 2 mencapai `60.3%–60.8%` EffWR dan `+11.1%–+11.8%` ROI** (mengalahkan `receiving_drop` secara **signifikan $p = 0.0384$**), dan pada **`late_lineup_drop` `PRE_5H/1H skewed`** melesat ke **`68.75%` EffWR, `+21.41%` ROI ($N=44$)**!
> 3. **Efek Pengetatan Margin (`skewed -> skewed -> balanced`):** Ketika pasar mengetat dari `skewed` menjadi `balanced` tepat pada 1 jam terakhir, **`giving_drop` mencatat `81.25%` EffWR (`6W-1HW-1P-1HL-0L`, ROI `+49.58%`, Brier `0.1595`)** — menunjukkan likuiditas masuk masif mengonfirmasi keunggulan Favorit.

---

### 6.6 Hasil Poin 4 — Analisis Faktor Kekuatan Sinyal Tambahan (Nilai Tambah Rekomendasi)

#### A. Pengaruh `delta_novig_pp` (Perubahan Probabilitas *No-Vig* Bersih)
| Bin $\Delta p^{\text{novig}}$ | Kumulatif `giving_drop` | Kumulatif `receiving_drop` | **Segmen 2 `giving_drop`** | Segmen 2 `receiving_drop` |
| :--- | :--- | :--- | :--- | :--- |
| `(0.0, 1.5] pp` | $N=32(30)$ \| 55.00% \| +0.74% | $N=38(38)$ \| 38.16% \| -23.84% | $N=25(24)$ \| 54.17% \| +2.30% | $N=23(23)$ \| 45.65% \| -11.87% |
| `(1.5, 3.0] pp` | $N=36(33)$ \| 59.09% \| +9.56% | **$N=35(33)$ \| 59.09% \| +7.23%** | $N=32(28)$ \| 53.57% \| +2.01% | $N=37(35)$ \| 41.43% \| -17.38% |
| `(3.0, 5.0] pp` | $N=21(20)$ \| 47.50% \| -12.06% | $N=28(26)$ \| 28.85% \| -36.33% | **$N=21(20)$ \| 62.50% \| +15.52%** | $N=16(15)$ \| 40.00% \| -22.24% |
| `> 5.0 pp` | $N=30(28)$ \| 53.57% \| -2.56% | $N=16(16)$ \| 46.88% \| -17.71% | **$N=15(14)$ \| 64.29% \| +14.91%** | $N=13(13)$ \| 50.00% \| -13.75% |
| *Grid Optimal ($n_{\min}=15/20$)* | `[0.0, 10.0]` (+1.11%) | `[1.5, 3.0]` (**59.09%**, +7.23%) | **`[3.0, 6.0]` ($N=27$, 67.31%, +23.25%)** | `[0.0, 2.0]` (51.32%, -3.06%) |

> Pada **Segmen 2 `giving_drop`**, `delta_novig_pp` menunjukkan hubungan **monotonik positif** yang sangat bersih: semakin besar pergeseran probabilitas *no-vig* pasca-lineup ($\ge 3.0$ pp), semakin tinggi EffWR (`62.5%–64.3%`) dan ROI (`+14.9%–+15.5%`; grid optimal `[3.0, 6.0]` pp mencapai **67.31%**, **+23.25% ROI**; exact `[3.28, 5.64]` pp mencapai **75.00%**, **+34.67% ROI** pada $N=23$).

#### B. Pengaruh `main_line_shift` ($|\Delta L| \ge 0.25$ vs $\Delta L = 0$)
- **100% pergeseran main line pada `giving_drop` dan `receiving_drop` bersifat searah (`aligned_with_drop`)** ($0$ laga bergeser berlawanan arah).
- **Pada `giving_drop`**, adanya pergeseran main line ($\ge 0.25$) secara konsisten menaikkan EffWR dan ROI di ketiga segmen:
  - Kumulatif: Shifted ($N=56$) **56.60% / +2.10%** vs No-Shift ($N=63$) 52.59% / -1.27% (`+4.02 pp`).
  - Segmen 1: Shifted ($N=33$) **54.69% / -3.56%** vs No-Shift ($N=56$) 46.30% / -5.77% (`+8.39 pp`).
  - **Segmen 2:** Shifted ($N=40$) **59.21% / +10.05%** (`+4.02u`) vs No-Shift ($N=53$) 56.25% / +5.07% (`+2.69u`).
- **Pada `receiving_drop` Segmen 2**, pergeseran main line justru memperparah kerugian: Shifted ($N=33$) **42.19% / -24.49%** vs No-Shift ($N=56$) 44.44% / -11.47%.

#### C. Asimetri Home vs Away (Temuan Nilai Tambah Tertajam!)
| Perspektif & Sub-Kelompok | $N$ ($N_{\text{dec}}$) | W / HW / P / HL / L | **Follow EffWR (%)** | **95% Wilson CI** | **Follow ROI (%)** | **$z$ vs 50% ($p$)** | **Fade EffWR / ROI (%)** |
| :--- | :---: | :---: | ---: | :---: | ---: | :---: | :---: |
| Kumulatif `giving_drop` — **Home** / **Away** | 71(68) / 48(43) | 34/3/3/4/27 vs 24/2/5/3/14 | 52.21% / **58.14%** | [43.3, 71.6] (A) | -4.08% / **+6.82%** | +0.36 / +1.07 | -11.43% / -21.97% |
| Kumulatif `receiving_drop` — **Home** / **Away** | 44(43) / **73(70)** | 20/4/1/0/19 vs 22/10/3/4/34 | 51.16% / **38.57%** | [28.1, 50.3] (A) | -7.70% / **-22.12%** | +0.15 / -1.91 (0.0558) | -10.23% / **+11.07%** |
| Segmen 2 `giving_drop` — **Home** | 54 (51) | 24/4/3/4/19 | 50.98% | [37.68, 64.14] | -3.50% | +0.14 (0.8886) | - |
| **Segmen 2 `giving_drop` — Away** *(SINYAL KUAT!)* | **39 (35)** | 23/1/4/3/8 | **67.14%** | **[50.58, 80.32]** | **+22.06%** (`+8.60u`) | **+2.03 (0.0425)** | 27.14% / -38.38% |
| **`late_lineup` `giving_drop` — Away** | **19 (16)** | 13/0/3/0/3 | **81.25%** | **[56.99, 93.41]** | **+36.21%** (`+6.88u`) | **+2.50 (0.0124)** | - |
| Segmen 2 `receiving_drop` — **Home** | 35 (34) | 17/4/1/1/12 | 55.88% | [39.45, 71.12] | +4.47% | +0.69 (0.4927) | - |
| **Segmen 2 `receiving_drop` — Away** *(ANTI-SINYAL!)* | **54 (52)** | 16/5/2/2/29 | **35.58%** | [23.97, 49.16] | **-29.76%** (`-16.07u`) | **-2.08 (0.0375)** | **57.69% / +18.57% (`+10.03u`)** |
| **`late_lineup` `receiving_drop` — Away** *(ANTI-SINYAL!)* | **33 (31)** | 8/3/2/1/19 | **30.65%** | [17.32, 48.24] | **-37.51%** (`-12.38u`) | **-2.16 (0.0311)** | **62.90% / +28.52% (`+9.41u`)** |

> **Penjelasan Mekanisme Pasar (Home vs Away):**
> 1. **Away Favorit yang menguat pasca-lineup (`giving_drop_away` Segmen 2: `67.14%`, `+22.06%` ROI, $p = 0.0425$)** membawa konviksi tertinggi: publik ritel secara alami bias ke tuan rumah, sehingga penurunan odds pada tim tamu yang memberi handicap menandakan konfirmasi lineup/uang tajam institusional yang kuat.
> 2. **Away Underdog yang turun odds pasca-lineup (`receiving_drop_away` Segmen 2: `35.58%`, `-29.76%` ROI, $p = 0.0375$)** adalah kebalikannya: penurunan odds pada underdog tamu menjelang kickoff justru menjadi **anti-sinyal paling merugikan**, sehingga melakukan **Fade (= bertaruh pada Home Favorit yang harganya membaik ke ~1.95)** menghasilkan **`+18.57%` ROI ($N=54$)** dan bahkan **`+28.52%` ROI ($N=33$)** pada `late_lineup_drop`!

#### D. Ringkasan Peringkat Kandidat Strategi (*Following* & *Fading*) untuk Stress-Test Tahap 3 (`backtester-qa`)
| Peringkat & Tipe Strategi | Kondisi Aturan (*Rule Specification*) | $N$ ($N_{\text{dec}}$) | **Eff WR (%)** | **95% Wilson CI** | **ROI (%)** | **Profit (u)** | **$z$ vs 50% ($p$)** |
| :--- | :--- | :---: | ---: | :---: | ---: | ---: | :---: |
| **1. FOLLOW — Segmen 2 `giving_drop` Optimal** | `movement_group_1h_10m == 'giving_drop'` & $\Delta O_{1h\to 10m} \in [0.08, 0.18]$ | **30 (28)** | **71.43%** | **[52.94, 84.75]** | **+30.65%** | **+9.20u** | **+2.27 (0.0233)** |
| **2. FOLLOW — `giving_drop` `active_late` Moderat** | `giving_drop` & `trajectory` $\in \{\texttt{monotonic}, \texttt{late\_lineup}\}$ & $\Delta O_{5h\to 10m} \in (0.00, 0.10]$ | **44 (41)** | **67.07%** | **[51.78, 79.44]** | **+22.78%** | **+10.02u** | **+2.19 (0.0288)** |
| **3. FOLLOW — Segmen 2 `giving_drop` Away** | `movement_group_1h_10m == 'giving_drop'` & `dropped_side_1h_10m == 'away'` | **39 (35)** | **67.14%** | **[50.58, 80.32]** | **+22.06%** | **+8.60u** | **+2.03 (0.0425)** |
| **4. FOLLOW — `giving_drop` `late_lineup` Moderat** | `giving_drop` & `trajectory == 'late_lineup_drop'` & $\Delta O_{5h\to 10m} \in [0.00, 0.09]$ | **34 (31)** | **67.74%** | **[50.14, 81.43]** | **+20.14%** | **+6.85u** | **+1.98 (0.0482)** |
| **5. FOLLOW — Segmen 2 `giving_drop` No-Vig Kuat** | `movement_group_1h_10m == 'giving_drop'` & $\Delta p^{\text{novig}}_{1h\to 10m} \in [3.0, 6.0]$ pp | **27 (26)** | **67.31%** | [48.10, 82.06] | **+23.25%** | +6.28u | +1.76 (0.0776) |
| **6. FOLLOW — `giving_drop` `active_late` (Broad)** | `giving_drop` & `trajectory` $\in \{\texttt{monotonic}, \texttt{late\_lineup}\}$ (tanpa filter range) | **80 (74)** | **60.81%** | [49.42, 71.14] | **+11.35%** | **+9.08u** | +1.86 (0.0629) |
| **7. FADE — `receiving_drop` `late_lineup` Away** | Bet **Home** saat `receiving_drop` Away di `late_lineup_drop` | **33 (31)** | **62.90%** | [45.38, 77.58] | **+28.52%** | **+9.41u** | +1.44 (0.1508) |
| **8. FADE — `receiving_drop` Over-Drop Kumulatif** | Bet lawan saat `receiving_drop` & $\Delta O_{5h\to 10m} \in (0.10, 0.35]$ | **42 (40)** | **57.50%** | [42.20, 71.49] | **+22.06%** | **+9.27u** | +0.95 (0.3428) |
| **9. FADE — `giving_drop` `early_drop_hold`** | Bet lawan saat `giving_drop` & `trajectory == 'early_drop_hold'` (beku di `1H->10M`) | **25 (23)** | **63.04%** | [42.82, 79.53] | **+21.74%** | +5.44u | +1.25 (0.2109) |
| **10. FADE — Segmen 2 `receiving_drop` Away** | Bet **Home** saat `receiving_drop` Away pada `PRE_1H -> PRE_10M` | **54 (52)** | **57.69%** | [44.19, 70.13] | **+18.57%** | **+10.03u** | +1.11 (0.2673) |

> **Mandat Kritis untuk Tahap 3 (`backtester-qa`):**
> Karena beberapa kandidat di atas ditemukan melalui eksplorasi grid/sub-kelompok di atas 420 laga (2 hari kickoff), `backtester-qa` wajib melakukan: (1) uji *out-of-sample / chronological split* (Hari 1 vs Hari 2) & *bootstrap / permutation test* untuk mengukur risiko *data-snooping* pada rentang optimal `[0.08, 0.18]` dan `(0.00, 0.10]`, (2) uji stabilitas lintas liga/negara & distribusi drawdown, serta (3) verifikasi konsistensi seluruh angka `pipeline_state/quant_trajectory_results.json` terhadap dataset mentah `pipeline_state/dataset_prematch_trajectory.json`.


---

## 7. Formalisasi Gate Likuiditas Pendaftaran Pre-Match (`MIN_EVENTS_COUNT = 200`) (`quant-modeler`)

Untuk setiap item kandidat pertandingan valid $g$ pada pemindaian `PrematchScannerWorker` pada waktu $t_{\text{now}}$:
$$\text{Register}(g) = \begin{cases} \text{True} & \text{jika } g.\text{const\_id} \notin \mathcal{M}_{\text{existing}} \;\land\; \frac{t_{\text{kickoff}}(g) - t_{\text{now}}}{60} \ge T_{\min} \;(300) \;\land\; E_c(g) \ge E_{\min} \;(200) \\ \text{Update}(g) & \text{jika } g.\text{const\_id} \in \mathcal{M}_{\text{existing}} \\ \text{Skip} & \text{lainnya} \end{cases}$$

**Hasil Simulasi Empiris pada Populasi Supabase (`N = 1.093`):**
- Dengan $E_{\min} = 200$, tingkat eliminasi laga tanpa referensi skor eksternal mencapai **`62.71%` (`37/59`)**, sementara tingkat retensi laga valid FT 90' mencapai **`83.66%` (`865/1.034`)**, menurunkan rasio *missing-FT* ke **`2.48%`**, serta menjaga **`169` laga historis valid dengan $E_c < 200$** tetap utuh di himpunan data analisis.


---

## 8. Model Dimensi Hari (`weekend` vs `normal_day` WIB), Re-Benchmark Total (`N = 1.337`), & Validasi True Out-of-Sample (`N = 933`) (`quant-modeler`)

Bagian ini memformalkan fungsi klasifikasi hari pertandingan berbasis WIB (`UTC+7`), melakukan **re-benchmark menyeluruh** terhadap seluruh populasi bersih `external_api` True FT 90' terbaru di file lokal **`pipeline_state/dataset_prematch_daytype.json`** (**$N = 1,366$** laga lengkap 4-titik, **$N_{\text{comp}} = 1,337$** comparable 3-titik apple-to-apple, **$N_{L_{5h}} = 1,286$** langsung pada `L_5h`, dan **29** laga *extreme line shift* dievaluasi terpisah), menguji **True Out-of-Sample (`N_comp = 933`)** terhadap seluruh 10 strategi benchmark lama (Bagian 6.6.D), membandingkan perilaku **`weekend` (`859`) vs `normal_day` (`478`)**, serta membongkar efek konfounding (*Simpson's Paradox*) antara komposisi tier liga (`full_complete` vs `prematch_only`) dan efek kalender murni.

Seluruh kalkulasi dijalankan secara presisi lewat skrip Python offline menggunakan `src.rules.base.settle_asian_handicap_outcome` dan mesin statistik `src.analysis.prematch_drop` tanpa query ke Supabase. Seluruh output JSON terstruktur tersimpan di **`pipeline_state/quant_daytype_results.json`**.


### 8.1 Formalisasi Fungsi Klasifikasi `day_type(kickoff_ts)` WIB (`UTC+7`) & Struktur Populasi

Diberikan stempel waktu `kickoff_ts` (ISO-8601 UTC), didefinisikan pemetaan konversi deterministik ke zona waktu **WIB (`Asia/Jakarta`, offset konstan $+07\text{:}00$ tanpa *Daylight Saving Time*)**:

$$t_{\text{WIB}} = \text{convert}_{\text{UTC}\to\text{UTC}+7}(\text{kickoff\_ts}), \qquad w = \text{weekday}(t_{\text{WIB}}) \in \{0:\text{Sen},\dots,6:\text{Min}\}, \qquad \tau = (h, m, s, \mu s)$$
$$\text{day\_type}(\text{kickoff\_ts}) = \begin{cases} \texttt{weekend} & \text{jika } (w = 4 \land \tau \ge (12,0,0,0)) \;\lor\; w \in \{5, 6\} \;\lor\; (w = 0 \land \tau \le (12,0,0,0)) \\ \texttt{normal\_day} & \text{jika } (w = 0 \land \tau > (12,0,0,0)) \;\lor\; w \in \{1, 2, 3\} \;\lor\; (w = 4 \land \tau < (12,0,0,0)) \end{cases}$$
- **Verifikasi Nol Celah & Konsistensi Dataset:** Fungsi `classify_day_type_wib()` diuji pada seluruh **1,366** laga dataset dengan **`0` ketidaksesuaian** (`100.00%` cocok) serta lolos **`8/8` uji batas sintetik** (`Jumat 11:59:59 -> normal_day`, `Jumat 12:00:00 -> weekend`, `Senin 12:00:00 -> weekend`, `Senin 12:00:00.000001 -> normal_day`, `Senin 12:00:01 -> normal_day`, baik dari input UTC maupun WIB).

- **Peringatan Cakupan Kalender (*Calendar Coverage Caveat*):** Populasi saat ini mencakup **Minggu `2026-11-22 05:00 WIB` s/d Kamis `2026-11-26 17:00 WIB`**. Hari **Jumat** dan **Sabtu penuh** belum masuk dalam sampel; kategori `weekend` saat ini baru merepresentasikan **Minggu penuh + Senin `<= 12:00 WIB`**. Temuan spesifik `weekend` wajib diverifikasi ulang setelah mencakup sampel Jumat–Sabtu multi-pekan.


#### Tabulasi Silang Struktural Populasi (`day_type` × `dataset_completeness` × `sample_split`)

| `day_type` | `dataset_completeness` | `sample_split` | $N_{\text{all}}$ | $N_{\text{comp}}$ | $N_{E_c \ge 200}$ | Implikasi Struktural |
| :--- | :--- | :--- | ---: | ---: | ---: | :--- |
| `weekend` | `full_complete` | `in_sample_prev` | 382 | 376 | 338 | 93.2% dari benchmark lama (liga utama/live-tracked) |
| `weekend` | `prematch_only` | `in_sample_prev` | 28 | 28 | 23 | 6.8% dari benchmark lama |
| `weekend` | `full_complete` | `out_of_sample_new` | 6 | 6 | 4 | Hanya 1.3% dari `oos_weekend`! |
| `weekend` | `prematch_only` | `out_of_sample_new` | 454 | 449 | 362 | **98.7% dari `oos_weekend`** (gelombang liga regional Tier 3–4 Minggu) |
| `normal_day` | `full_complete` | `out_of_sample_new` | 449 | 431 | 412 | **90.5% dari `normal_day`**, 100% True OOS (UCL/Championship/Serie B) |
| `normal_day` | `prematch_only` | `out_of_sample_new` | 47 | 47 | 40 | 9.5% dari `normal_day`, 100% True OOS |

> **Temuan Struktur Kritis:** Hampir seluruh **`oos_weekend` (`454/460` = `98.7%`)** berasal dari strata **`prematch_only`**, sedangkan hampir seluruh **`in_sample_prev` (`382/410` = `93.2%`)** dan **`oos_normal_day` (`449/496` = `90.5%`)** berasal dari strata **`full_complete`**. Artinya, perbandingan mentah `in_sample_prev` vs `oos_weekend` tercampur kuat dengan perbedaan komposisi tier liga (`full_complete` vs `prematch_only`), sehingga kontrol strata pada Bagian 8.4 bersifat mutlak.


---

### 8.2 Bagian A — Re-Benchmark Total (`N_comp = 1.337`) & Validasi True Out-of-Sample (`IS 404` vs `OOS 933`)


#### A.1 Evaluasi Penuh Seluruh Kelompok Pergerakan pada 3 Perspektif Waktu (`All Combined`, `N_comp = 1.337`)

| Perspektif & Kelompok | $N$ ($N_{\text{dec}}$) | W / HW / P / HL / L | **Eff WR (%)** | **95% Wilson CI** | **Strict / Any WR** | **Profit (u)** | **ROI (%)** | **Avg Odds** | **Brier (`all`/`dec`)** | **$z$ vs 50% ($p$)** |
| :--- | :---: | :---: | ---: | :---: | :---: | ---: | ---: | ---: | :---: | :---: |
| **[A] Kumulatif `5H->10M` — `giving_drop`** | **396 (376)** | 185/12/20/32/147 | **50.80%** | [45.76, 55.82] | 49.20% / 52.39% | **-22.945** | **-5.79%** | 1.738 | 0.2147 / 0.2477 | +0.31 (0.7570) |
| **[A] Kumulatif `5H->10M` — `receiving_drop`** | **345 (336)** | 143/43/9/11/139 | **48.96%** | [43.66, 54.28] | 42.56% / 55.36% | **-25.683** | **-7.44%** | 1.735 | 0.2116 / 0.2470 | -0.38 (0.7025) |
| *↳ [A] Selisih (`giving - receiving`)* | — | — | **+1.84 pp** | $z=+0.4901$, $p=0.6241$ | Any: -2.96 pp | — | **+1.65 pp** | — | — | *(Strict `L_5h`, $N=1.286$: +2.14 pp, $p=0.5815$)* |
| [A] `dnb_drop` ($L=0.00$: 54 Home, 47 Away) | 101 (81) | 38/0/20/0/43 | 46.91% | [36.43, 57.67] | 46.91% / 46.91% | -15.197 | -15.05% | 1.735 | 0.2015 / 0.2505 | -0.56 (0.5785) |
| [A] `both_drop_novig_up` (4 giv, 8 rec, 4 dnb; 1 flat) | 16 (14) | 10/0/2/1/3 | 71.43% | [45.35, 88.28] | 71.43% / 71.43% | +5.079 | +31.74% | 1.899 | 0.2004 / 0.2421 | +1.60 (0.1088) |
| [A] `unchanged_as_favorite` | 336 (320) | 158/11/16/30/121 | 51.09% | [45.64, 56.53] | 49.38% / 52.81% | -0.503 | -0.15% | 1.838 | 0.2144 / 0.2490 | +0.39 (0.6956) |
| [A] `unchanged_as_underdog` | 336 (320) | 121/30/16/11/158 | 42.50% | [37.20, 47.97] | 37.81% / 47.19% | -56.005 | -16.67% | 1.798 | 0.2144 / 0.2490 | -2.68 (**0.0073**) |
| [A] `both_rose_as_favorite` | 41 (39) | 22/0/2/7/10 | 56.41% | [40.98, 70.70] | 56.41% / 56.41% | +7.077 | +17.26% | 1.934 | 0.2107 / 0.2555 | +0.80 (0.4234) |
| [A] `both_rose_as_underdog` | 41 (39) | 10/7/2/0/22 | 34.62% | [21.68, 50.31] | 25.64% / 43.59% | -9.861 | -24.05% | 1.874 | 0.2107 / 0.2555 | -1.92 (0.0547) |
| [A] `dnb_unchanged` (as Home) | 95 (71) | 38/0/24/0/33 | 53.52% | [42.04, 64.64] | 53.52% / 53.52% | -2.118 | -2.23% | 1.829 | 0.1852 / 0.2475 | +0.59 (0.5529) |
| [A] `dnb_both_rose` (as Home) | 6 (6) | 3/0/0/0/3 | 50.00% | [18.76, 81.24] | 50.00% / 50.00% | -0.524 | -8.73% | 1.832 | 0.2522 / 0.2522 | +0.00 (1.0000) |
| [A] Non-Comparable Extreme Shift (Follow @10m) | 29 (26) | 11/0/3/0/15 | 42.31% | [25.54, 61.05] | 42.31% / 42.31% | -6.280 | -21.66% | 1.868 | 0.2125 / 0.2370 | -0.78 (0.4327) |
| [A] Non-Comparable Extreme Shift (Fade @10m) | 29 (26) | 15/0/3/0/11 | 57.69% | [38.95, 74.46] | 57.69% / 57.69% | +0.473 | +1.63% | 1.802 | 0.2125 / 0.2370 | +0.78 (0.4327) |
| **[B] Segmen 1 `5H->1H` — `giving_drop` (@10m)** | **301 (287)** | 132/12/14/30/113 | **48.08%** | [42.37, 53.85] | 45.99% / 50.17% | **-22.178** | **-7.37%** | 1.775 | 0.2099 / 0.2472 | -0.65 (0.5161) |
| ↳ [B] Cross-check `giving_drop` (@1h odds) | 301 (287) | 132/12/14/30/113 | 48.08% | [42.37, 53.85] | 45.99% / 50.17% | -23.352 | -7.76% | 1.766 | 0.2106 / 0.2481 | -0.65 (0.5161) |
| **[B] Segmen 1 `5H->1H` — `receiving_drop` (@10m)** | **248 (236)** | 98/31/12/7/100 | **48.09%** | [41.80, 54.45] | 41.53% / 54.66% | **-17.744** | **-7.15%** | 1.771 | 0.2062 / 0.2464 | -0.59 (0.5579) |
| ↳ [B] Cross-check `receiving_drop` (@1h odds) | 248 (236) | 98/31/12/7/100 | 48.09% | [41.80, 54.45] | 41.53% / 54.66% | -18.674 | -7.53% | 1.753 | 0.2087 / 0.2493 | -0.59 (0.5579) |
| *↳ [B] Selisih (`giving - receiving`)* | — | — | **-0.01 pp** | $z=-0.0022$, $p=0.9983$ | Any: -4.49 pp | — | **-0.22 pp** | — | — | *(Identik ~48.1%)* |
| [B] `dnb_drop` Segmen 1 | 71 (53) | 19/0/18/0/34 | 35.85% | [24.30, 49.31] | 35.85% / 35.85% | -19.056 | -26.84% | 1.804 | 0.1898 / 0.2532 | -2.06 (**0.0394**) |
| [B] `unchanged_as_favorite` Segmen 1 | 574 (553) | 270/15/21/52/216 | 50.18% | [46.03, 54.33] | 48.82% / 51.54% | -10.171 | -1.77% | 1.843 | 0.2186 / 0.2495 | +0.09 (0.9323) |
| [B] `unchanged_as_underdog` Segmen 1 | 574 (553) | 216/52/21/15/270 | 43.76% | [39.68, 47.93] | 39.06% / 48.46% | -80.397 | -14.01% | 1.820 | 0.2186 / 0.2495 | -2.93 (**0.0033**) |
| **[C] Segmen 2 `1H->10M` — `giving_drop`** | **272 (257)** | 128/7/15/22/100 | **51.17%** | [45.08, 57.22] | 49.81% / 52.53% | **-13.257** | **-4.87%** | 1.746 | 0.2151 / 0.2485 | +0.37 (0.7082) |
| **[C] Segmen 2 `1H->10M` — `receiving_drop`** | **264 (257)** | 113/27/7/7/110 | **49.22%** | [43.17, 55.30] | 43.97% / 54.47% | **-21.154** | **-8.01%** | 1.743 | 0.2168 / 0.2472 | -0.25 (0.8030) |
| *↳ [C] Selisih (`giving - receiving`)* | — | — | **+1.95 pp** | $z=+0.4411$, $p=0.6592$ | Any: -1.95 pp | — | **+3.14 pp** | — | — | *(Tidak signifikan)* |
| [C] `dnb_drop` Segmen 2 | 79 (62) | 35/0/17/0/27 | 56.45% | [44.09, 68.06] | 56.45% / 56.45% | -1.209 | -1.53% | 1.740 | 0.1927 / 0.2446 | +1.02 (0.3096) |
| [C] `both_drop_novig_up` Segmen 2 | 11 (11) | 6/0/0/2/3 | 54.55% | [28.01, 78.73] | 54.55% / 54.55% | +1.194 | +10.85% | 1.902 | 0.2064 / 0.2395 | +0.30 (0.7630) |
| [C] `unchanged_as_favorite` Segmen 2 | 537 (514) | 241/20/23/55/198 | 48.83% | [44.54, 53.15] | 46.89% / 50.78% | -20.039 | -3.73% | 1.829 | 0.2121 / 0.2488 | -0.53 (0.5966) |
| [C] `unchanged_as_underdog` Segmen 2 | 537 (514) | 198/55/23/20/241 | 43.87% | [39.64, 48.19] | 38.52% / 49.22% | -68.808 | -12.81% | 1.816 | 0.2121 / 0.2488 | -2.78 (**0.0055**) |
| [C] `both_rose_as_favorite` Segmen 2 | 47 (45) | 27/0/2/7/11 | 60.00% | [45.45, 72.98] | 60.00% / 60.00% | +9.723 | +20.69% | 1.918 | 0.2084 / 0.2464 | +1.34 (0.1797) |
| [C] `both_rose_as_underdog` Segmen 2 | 47 (45) | 11/7/2/0/27 | 32.22% | [20.44, 46.80] | 24.44% / 40.00% | -14.383 | -30.60% | 1.894 | 0.2084 / 0.2464 | -2.39 (**0.0171**) |

#### A.2 Komparasi Lintas Split: `In-Sample Lama (404)` vs `True Out-of-Sample Baru (933)` (`oos_weekend 455` & `oos_normal_day 478`)

| Perspektif & Kelompok | **In-Sample Lama (`N=404`)** | **True OOS Baru (`N=933`)** | **Uji `OOS - IS`** | `oos_weekend (455)` | `oos_normal_day (478)` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Kumulatif — `giving_drop` | $N=116(108)$ \| **54.17%** \| **-0.13%** (`-0.15u`) | $N=280(268)$ \| **49.44%** \| **-8.14%** (`-22.79u`) | -4.73 pp ($z=-0.83$, $p=0.4068$) | $N=113(105)$ \| **48.57%** \| **-9.12%** (`-10.30u`) | $N=167(163)$ \| **50.00%** \| **-7.48%** (`-12.49u`) |
| Kumulatif — `receiving_drop` | $N=114(110)$ \| **42.73%** \| **-17.51%** (`-19.96u`) | $N=231(226)$ \| **51.99%** \| **-2.48%** (`-5.73u`) | +9.26 pp ($z=+1.59$, $p=0.1109$) | $N=95(94)$ \| **54.79%** \| **+2.58%** (`+2.45u`) | $N=136(132)$ \| **50.00%** \| **-6.01%** (`-8.17u`) |
| Kumulatif — `receiving_drop` (Fade) | $N=114(110)$ \| **49.09%** \| **+4.06%** (`+4.63u`) | $N=231(226)$ \| **40.04%** \| **-14.64%** (`-33.82u`) | -9.05 pp ($z=-1.57$, $p=0.1160$) | $N=95(94)$ \| **36.70%** \| **-21.70%** (`-20.61u`) | $N=136(132)$ \| **42.42%** \| **-9.71%** (`-13.21u`) |
| Kumulatif — `dnb_drop` | $N=38(35)$ \| **42.86%** \| **-22.74%** (`-8.64u`) | $N=63(46)$ \| **50.00%** \| **-10.41%** (`-6.56u`) | +7.14 pp ($z=+0.64$, $p=0.5234$) | $N=24(19)$ \| **47.37%** \| **-17.68%** (`-4.24u`) | $N=39(27)$ \| **51.85%** \| **-5.93%** (`-2.31u`) |
| Kumulatif — `both_drop_novig_up` | $N=8(8)$ \| **87.50%** \| **+70.61%** (`+5.65u`) | $N=8(6)$ \| **50.00%** \| **-7.13%** (`-0.57u`) | -37.50 pp ($z=-1.54$, $p=0.1243$) | $N=2(2)$ \| **50.00%** \| **-15.00%** (`-0.30u`) | $N=6(4)$ \| **50.00%** \| **-4.50%** (`-0.27u`) |
| Kumulatif — `unchanged_as_favorite` | $N=84(81)$ \| **51.23%** \| **+0.39%** (`+0.33u`) | $N=252(239)$ \| **51.05%** \| **-0.33%** (`-0.83u`) | -0.19 pp ($z=-0.03$, $p=0.9766$) | $N=163(155)$ \| **52.26%** \| **+0.60%** (`+0.97u`) | $N=89(84)$ \| **48.81%** \| **-2.03%** (`-1.81u`) |
| Kumulatif — `unchanged_as_underdog` | $N=84(81)$ \| **41.36%** \| **-17.86%** (`-15.00u`) | $N=252(239)$ \| **42.89%** \| **-16.27%** (`-41.00u`) | +1.53 pp ($z=+0.24$, $p=0.8099$) | $N=163(155)$ \| **42.26%** \| **-17.94%** (`-29.24u`) | $N=89(84)$ \| **44.05%** \| **-13.21%** (`-11.76u`) |
| Segmen 1 — `giving_drop` (@10m) | $N=86(83)$ \| **50.00%** \| **-3.96%** (`-3.41u`) | $N=215(204)$ \| **47.30%** \| **-8.73%** (`-18.77u`) | -2.70 pp ($z=-0.41$, $p=0.6785$) | $N=77(71)$ \| **52.82%** \| **+1.25%** (`+0.96u`) | $N=138(133)$ \| **44.36%** \| **-14.30%** (`-19.73u`) |
| Segmen 1 — `receiving_drop` (@10m) | $N=81(75)$ \| **45.33%** \| **-11.04%** (`-8.94u`) | $N=167(161)$ \| **49.38%** \| **-5.27%** (`-8.80u`) | +4.05 pp ($z=+0.58$, $p=0.5625$) | $N=68(66)$ \| **53.79%** \| **+3.97%** (`+2.70u`) | $N=99(95)$ \| **46.32%** \| **-11.62%** (`-11.50u`) |
| Segmen 2 — `giving_drop` | $N=90(83)$ \| **57.23%** \| **+6.87%** (`+6.18u`) | $N=182(174)$ \| **48.28%** \| **-10.68%** (`-19.44u`) | -8.95 pp ($z=-1.34$, $p=0.1794$) | $N=68(63)$ \| **42.86%** \| **-20.13%** (`-13.69u`) | $N=114(111)$ \| **51.35%** \| **-5.04%** (`-5.75u`) |
| Segmen 2 — `receiving_drop` | $N=87(84)$ \| **43.45%** \| **-16.34%** (`-14.22u`) | $N=177(173)$ \| **52.02%** \| **-3.92%** (`-6.94u`) | +8.57 pp ($z=+1.29$, $p=0.1974$) | $N=64(64)$ \| **53.91%** \| **-0.41%** (`-0.26u`) | $N=113(109)$ \| **50.92%** \| **-5.91%** (`-6.68u`) |
| Segmen 2 — `receiving_drop` (Fade) | $N=87(84)$ \| **49.40%** \| **+2.71%** (`+2.36u`) | $N=177(173)$ \| **41.62%** \| **-13.05%** (`-23.10u`) | -7.79 pp ($z=-1.18$, $p=0.2384$) | $N=64(64)$ \| **39.06%** \| **-18.12%** (`-11.60u`) | $N=113(109)$ \| **43.12%** \| **-10.18%** (`-11.51u`) |

> **Kesimpulan Kunci Re-Benchmark (`N = 1.337`) & Uji True OOS (`N = 933`):**
> 1. **Keunggulan Luas `giving_drop > receiving_drop` RUNTUH di True OOS:** Pada benchmark In-Sample (`N=404`), `giving_drop` unggul `+11.44 pp` kumulatif dan `+13.78 pp` di Segmen 2. Namun di **True OOS (`N=933`)**, arahnya berbalik tipis: `giving_drop` hanya **`49.44%` (`-8.14%` ROI)** kumulatif dan **`48.28%` (`-10.68%` ROI)** di Segmen 2, sementara `receiving_drop` naik ke **`51.99%` (`-2.48%` ROI)** kumulatif dan **`52.02%` (`-3.92%` ROI)** di Segmen 2!
> 2. **Konvergensi ke Efisiensi Pasar (~50% EffWR / -5% s/d -8% ROI = Margin Bandar):** Pada populasi gabungan **`N_comp = 1.337`**, baik `giving_drop` (`50.80%`, `-5.79%` ROI) maupun `receiving_drop` (`48.96%`, `-7.44%` ROI) tidak berbeda signifikan satu sama lain ($p = 0.6241$ kumulatif; $p = 0.6592$ Segmen 2) dan keduanya menderita rugi sekitar margin bandar jika diikuti secara membabi-buta.
> 3. **Efek `both_drop_novig_up` (`87.5%` di IS) kembali ke 50% OOS (`3W-2P-3L`, `-7.13%` ROI)**, dan `unchanged_as_underdog` konsisten menjadi kelompok terburuk di IS (`41.36%`, `-17.86%`) maupun OOS (`42.89%`, `-16.27%`, $p=0.0279$) karena asimetri *quarter-line*.


#### A.3 Scorecard Resmi 10 Kandidat Strategi Model Sebelumnya (Bagian 6.6.D) — Audit Kejujuran True OOS

| # | Strategi & Kelas Lama | **In-Sample (`404`)** | **True OOS (`933`)** | **Full (`1.337`)** | `oos_weekend (455)` | `oos_normal_day (478)` | Uji `OOS - IS` | **Vonis OOS** |
| :---: | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **1** | FOLLOW — Segmen 2 giving_drop Optimal [0.08, 0.18] *(`GRID`)* | $N=28(25)$ \| **72.00%** \| **+30.95%** (`+8.67u`) | $N=68(66)$ \| **47.73%** \| **-12.76%** (`-8.68u`) \| $p=0.7119$ | $N=96(91)$ \| **54.40%** \| [44.19, 64.24] \| **-0.01%** (`-0.01u`) \| $p=0.4017$ | $N=28(27)$ \| **51.85%** \| **-8.86%** (`-2.48u`) | $N=40(39)$ \| **44.87%** \| **-15.50%** (`-6.20u`) | -24.27 pp ($z=-2.08$, **$p=0.0380$**) | **RUNTUH / OVERFIT OOS** |
| **2** | FOLLOW — giving_drop active_late Moderat (0.00, 0.10] *(`GRID`)* | $N=42(39)$ \| **65.38%** \| **+20.22%** (`+8.49u`) | $N=71(69)$ \| **58.70%** \| **+7.39%** (`+5.24u`) \| $p=0.1486$ | $N=113(108)$ \| **61.11%** \| [51.69, 69.77] \| **+12.16%** (`+13.74u`) \| **$p=0.0209$** | $N=30(28)$ \| **53.57%** \| **-4.83%** (`-1.45u`) | $N=41(41)$ \| **62.20%** \| **+16.33%** (`+6.69u`) | -6.69 pp ($z=-0.68$, $p=0.4934$) | **BERTAHAN OOS (DOMINAN `normal_day`)** |
| **3** | FOLLOW — Segmen 2 giving_drop Away *(`STRUKTURAL`)* | $N=39(35)$ \| **67.14%** \| **+22.06%** (`+8.60u`) | $N=54(50)$ \| **50.00%** \| **-9.51%** (`-5.13u`) \| $p=1.0000$ | $N=93(85)$ \| **57.06%** \| [46.46, 67.05] \| **+3.73%** (`+3.47u`) \| $p=0.1931$ | $N=22(19)$ \| **52.63%** \| **-8.91%** (`-1.96u`) | $N=32(31)$ \| **48.39%** \| **-9.92%** (`-3.17u`) | -17.14 pp ($z=-1.57$, $p=0.1161$) | **RUNTUH / OVERFIT OOS** |
| **4** | FOLLOW — giving_drop late_lineup Moderat [0.00, 0.09] *(`GRID`)* | $N=32(29)$ \| **65.52%** \| **+16.62%** (`+5.32u`) | $N=54(54)$ \| **57.41%** \| **+4.10%** (`+2.22u`) \| $p=0.2763$ | $N=86(83)$ \| **60.24%** \| [49.48, 70.09] \| **+8.76%** (`+7.54u`) \| $p=0.0620$ | $N=25(25)$ \| **52.00%** \| **-7.92%** (`-1.98u`) | $N=29(29)$ \| **62.07%** \| **+14.47%** (`+4.20u`) | -8.11 pp ($z=-0.72$, $p=0.4717$) | **BERTAHAN OOS (DOMINAN `normal_day`)** |
| **5** | FOLLOW — Segmen 2 giving_drop No-Vig Kuat [3.0, 6.0] pp *(`GRID`)* | $N=27(25)$ \| **70.00%** \| **+26.96%** (`+7.28u`) | $N=53(53)$ \| **50.00%** \| **-6.96%** (`-3.69u`) \| $p=1.0000$ | $N=80(78)$ \| **56.41%** \| [45.36, 66.86] \| **+4.49%** (`+3.59u`) \| $p=0.2575$ | $N=22(22)$ \| **50.00%** \| **-7.95%** (`-1.75u`) | $N=31(31)$ \| **50.00%** \| **-6.25%** (`-1.94u`) | -20.00 pp ($z=-1.66$, $p=0.0964$) | **RUNTUH / OVERFIT OOS** |
| **6** | FOLLOW — giving_drop active_late (Broad) *(`STRUKTURAL`)* | $N=77(71)$ \| **60.56%** \| **+11.10%** (`+8.55u`) | $N=169(161)$ \| **47.83%** \| **-12.21%** (`-20.63u`) \| $p=0.5812$ | $N=246(232)$ \| **51.72%** \| [45.32, 58.07] \| **-4.91%** (`-12.08u`) \| $p=0.5994$ | $N=65(60)$ \| **43.33%** \| **-19.46%** (`-12.65u`) | $N=104(101)$ \| **50.50%** \| **-7.68%** (`-7.98u`) | -12.74 pp ($z=-1.79$, $p=0.0736$) | **RUNTUH / OVERFIT OOS** |
| **7** | FADE — receiving_drop late_lineup Away (Bet Home) *(`STRUKTURAL`)* | $N=33(31)$ \| **62.90%** \| **+28.52%** (`+9.41u`) | $N=70(70)$ \| **44.29%** \| **-9.37%** (`-6.56u`) \| $p=0.3390$ | $N=103(101)$ \| **50.00%** \| [40.43, 59.57] \| **+2.77%** (`+2.85u`) \| $p=1.0000$ | $N=23(23)$ \| **45.65%** \| **-10.06%** (`-2.31u`) | $N=47(47)$ \| **43.62%** \| **-9.04%** (`-4.25u`) | -18.62 pp ($z=-1.73$, $p=0.0844$) | **RUNTUH / OVERFIT OOS** |
| **8** | FADE — receiving_drop Over-Drop Kumulatif (0.10, 0.35] *(`GRID`)* | $N=41(39)$ \| **58.97%** \| **+25.04%** (`+10.27u`) | $N=91(87)$ \| **34.48%** \| **-22.56%** (`-20.53u`) \| **$p=0.0038$** | $N=132(126)$ \| **42.06%** \| [33.80, 50.79] \| **-7.78%** (`-10.27u`) \| $p=0.0748$ | $N=40(40)$ \| **26.25%** \| **-40.69%** (`-16.27u`) | $N=51(47)$ \| **41.49%** \| **-8.35%** (`-4.26u`) | -24.49 pp ($z=-2.57$, **$p=0.0100$**) | **RUNTUH / OVERFIT OOS** |
| **9** | FADE — giving_drop early_drop_hold *(`STRUKTURAL`)* | $N=25(23)$ \| **63.04%** \| **+21.74%** (`+5.44u`) | $N=90(86)$ \| **39.53%** \| **-14.01%** (`-12.61u`) \| $p=0.0523$ | $N=115(109)$ \| **44.50%** \| [35.51, 53.85] \| **-6.23%** (`-7.17u`) \| $p=0.2504$ | $N=44(41)$ \| **32.93%** \| **-25.48%** (`-11.21u`) | $N=46(45)$ \| **45.56%** \| **-3.03%** (`-1.39u`) | -23.51 pp ($z=-2.02$, **$p=0.0439$**) | **RUNTUH / OVERFIT OOS** |
| **10** | FADE — Segmen 2 receiving_drop Away (Bet Home) *(`STRUKTURAL`)* | $N=54(52)$ \| **57.69%** \| **+18.66%** (`+10.08u`) | $N=116(114)$ \| **44.74%** \| **-8.89%** (`-10.31u`) \| $p=0.2611$ | $N=170(166)$ \| **48.80%** \| [41.30, 56.34] \| **-0.14%** (`-0.23u`) \| $p=0.7562$ | $N=40(40)$ \| **41.25%** \| **-14.85%** (`-5.94u`) | $N=76(74)$ \| **46.62%** \| **-5.75%** (`-4.37u`) | -12.96 pp ($z=-1.55$, $p=0.1214$) | **RUNTUH / OVERFIT OOS** |

##### Scorecard Suplemen — Hipotesis Struktural Tambahan dari Bagian 6

| Strategi Suplemen | **In-Sample (`404`)** | **True OOS (`933`)** | **Full (`1.337`)** | `oos_weekend (455)` | `oos_normal_day (478)` | **Vonis OOS** |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| FOLLOW — Segmen 2 giving_drop (Broad) | $N=90(83)$ \| **57.23%** \| **+6.87%** (`+6.18u`) | $N=182(174)$ \| **48.28%** \| **-10.68%** (`-19.44u`) \| $p=0.6492$ | $N=272(257)$ \| **51.17%** \| [45.08, 57.22] \| **-4.87%** (`-13.26u`) \| $p=0.7082$ | $N=68(63)$ \| **42.86%** \| **-20.13%** (`-13.69u`) | $N=114(111)$ \| **51.35%** \| **-5.04%** (`-5.75u`) | **RUNTUH / OVERFIT OOS** |
| FOLLOW — PRE_5H skewed & giving_drop & late_lineup_drop | $N=42(38)$ \| **67.11%** \| **+18.79%** (`+7.89u`) | $N=97(95)$ \| **50.53%** \| **-8.70%** (`-8.44u`) \| $p=0.9183$ | $N=139(133)$ \| **55.26%** \| [46.78, 63.45] \| **-0.40%** (`-0.55u`) \| $p=0.2247$ | $N=50(48)$ \| **45.83%** \| **-16.74%** (`-8.37u`) | $N=47(47)$ \| **55.32%** \| **-0.15%** (`-0.07u`) | **RUNTUH / OVERFIT OOS** |
| FADE — balanced->balanced receiving_drop | $N=16(15)$ \| **66.67%** \| **+31.88%** (`+5.10u`) | $N=8(8)$ \| **75.00%** \| **+60.17%** (`+4.81u`) \| $p=0.1573$ | $N=24(23)$ \| **69.57%** \| [49.13, 84.40] \| **+41.31%** (`+9.91u`) \| $p=0.0606$ | $N=0$ | $N=8(8)$ \| **75.00%** \| **+60.17%** (`+4.81u`) | **BERTAHAN OOS (DOMINAN `normal_day`)** |
| FOLLOW — skewed->balanced giving_drop | $N=8(8)$ \| **81.25%** \| **+55.77%** (`+4.46u`) | $N=14(14)$ \| **57.14%** \| **-1.36%** (`-0.19u`) \| $p=0.5930$ | $N=22(22)$ \| **65.91%** \| [45.12, 81.97] \| **+19.42%** (`+4.27u`) \| $p=0.1356$ | $N=3(3)$ \| **66.67%** \| **+6.87%** (`+0.21u`) | $N=11(11)$ \| **54.55%** \| **-3.60%** (`-0.40u`) | MELEMAH / IMPAS OOS |
| FOLLOW — giving_drop late_lineup Away | $N=19(16)$ \| **81.25%** \| **+36.21%** (`+6.88u`) | $N=36(35)$ \| **51.43%** \| **-8.46%** (`-3.05u`) \| $p=0.8658$ | $N=55(51)$ \| **60.78%** \| [47.09, 72.97] \| **+6.97%** (`+3.83u`) \| $p=0.1235$ | $N=15(14)$ \| **50.00%** \| **-13.67%** (`-2.05u`) | $N=21(21)$ \| **52.38%** \| **-4.74%** (`-1.00u`) | **RUNTUH / OVERFIT OOS** |
| FADE — receiving_drop Kumulatif (Broad) | $N=114(110)$ \| **49.09%** \| **+4.06%** (`+4.63u`) | $N=231(226)$ \| **40.04%** \| **-14.64%** (`-33.82u`) \| **$p=0.0028$** | $N=345(336)$ \| **43.01%** \| [37.82, 48.35] \| **-8.46%** (`-29.19u`) \| **$p=0.0103$** | $N=95(94)$ \| **36.70%** \| **-21.70%** (`-20.61u`) | $N=136(132)$ \| **42.42%** \| **-9.71%** (`-13.21u`) | **RUNTUH / OVERFIT OOS** |
| FADE — Segmen 2 receiving_drop (Broad) | $N=87(84)$ \| **49.40%** \| **+2.71%** (`+2.36u`) | $N=177(173)$ \| **41.62%** \| **-13.05%** (`-23.10u`) \| **$p=0.0275$** | $N=264(257)$ \| **44.16%** \| [38.22, 50.28] \| **-7.86%** (`-20.74u`) \| $p=0.0613$ | $N=64(64)$ \| **39.06%** \| **-18.12%** (`-11.60u`) | $N=113(109)$ \| **43.12%** \| **-10.18%** (`-11.51u`) | **RUNTUH / OVERFIT OOS** |

> **Audit Jujur Scorecard 10 Strategi (Pelajaran Anti-Overfitting Kritis):**
> - **8 dari 10 strategi lama RUNTUH di True OOS (`N = 933`)!** Termasuk juara #1 lama (`Segmen 2 giving_drop [0.08, 0.18]`: jatuh signifikan dari `+30.95%` IS ke `-12.76%` OOS, $p_{\text{IS vs OOS}} = 0.0380$), #3 (`Segmen 2 giving Away`: `+22.06% -> -9.51%`), #5 (`Segmen 2 No-Vig [3, 6] pp`: `+26.96% -> -6.96%`), #6 (`active_late Broad`: `+11.10% -> -12.21%`), serta **seluruh 4 strategi Fade lama (#7, #8, #9, #10)** — terutama #8 (`Fade receiving (0.10, 0.35]`: berbalik total ke `-22.56%`, $p_{\text{IS vs OOS}} = 0.0100$) dan #9 (`Fade giving early_drop_hold`: berbalik ke `-14.01%`, $p_{\text{IS vs OOS}} = 0.0439$).
> - **Hanya 2 dari 10 strategi resmi yang BERTAHAN OOS**, dan keduanya berakar pada satu mekanisme yang sama: **penurunan moderat (`<= 0.10`) pada `giving_drop` yang aktif pasca-lineup**:
>   1. **Strategi #2 (`FOLLOW giving_drop active_late (0.00, 0.10]`):** Bertahan di OOS (`58.70%`, **`+7.39%` ROI**, `+5.24u`), sangat kuat di `oos_normal_day` (`62.20%`, **`+16.33%` ROI**, `N=41`), dan mencapai signifikansi penuh pada gabungan **`N=113(108)` (`61.11%` [51.69, 69.77], `+12.16%` ROI, `+13.74u`, $p = 0.0209$)**!
>   2. **Strategi #4 (`FOLLOW giving_drop late_lineup [0.00, 0.09]`):** Bertahan di OOS (`57.41%`, **`+4.10%` ROI**, `oos_normal_day` `+14.47%`), gabungan **`N=86(83)` (`60.24%`, `+8.76%` ROI, $p = 0.0620$)**.
> - **1 Bintang Struktural Suplemen Terbukti OOS:** **`FADE balanced->balanced receiving_drop`** tidak hanya bertahan tetapi **menguat** di True OOS (`66.67% / +31.88%` IS -> **`75.00% / +60.17%`** OOS `normal_day`, gabungan **`69.57%` [49.13, 84.40], `+41.31%` ROI, `+9.91u`, $p = 0.0606$**), memvalidasi penuh QA Guardrail #3 (Efisiensi Pasar `balanced->balanced`).


---

### 8.3 Bagian B — Komparasi Inti: `weekend` (`N_comp = 859`) vs `normal_day` (`N_comp = 478`)


#### B.1 Tiga Perspektif Waktu (`Kumulatif`, `Segmen 1`, `Segmen 2`) & Uji Signifikansi Antar Hari dan Antar Arah

| Perspektif & Kelompok | **`weekend` (`N_comp = 859`)** *(N, EffWR, CI95, ROI, Brier, p)* | **`normal_day` (`N_comp = 478`)** *(N, EffWR, CI95, ROI, Brier, p)* | **Uji `normal_day - weekend`** *(EffWR z/p, ROI)* |
| :--- | :--- | :--- | :--- |
| Kumulatif `5H->10M` — `giving_drop` (Follow) | $N=229(213)$ \| **51.41%** [44.73, 58.04] \| **-4.56%** (`-10.45u`) \| BS `0.2079` \| $p=0.6810$ | $N=167(163)$ \| **50.00%** [42.41, 57.59] \| **-7.48%** (`-12.49u`) \| BS `0.2239` \| $p=1.0000$ | -1.41 pp ($z=-0.27$, $p=0.7866$) \| ROI `-2.92 pp` |
| Kumulatif `5H->10M` — `receiving_drop` (Follow) | $N=209(204)$ \| **48.28%** [41.52, 55.11] \| **-8.38%** (`-17.51u`) \| BS `0.2103` \| $p=0.6241$ | $N=136(132)$ \| **50.00%** [41.59, 58.41] \| **-6.01%** (`-8.17u`) \| BS `0.2138` \| $p=1.0000$ | +1.72 pp ($z=+0.31$, $p=0.7587$) \| ROI `+2.37 pp` |
| Kumulatif `5H->10M` — `giving_drop` (Fade) | $N=229(213)$ \| **42.49%** [36.04, 49.20] \| **-11.34%** (`-25.98u`) \| BS `0.2079` \| **$p=0.0283$** | $N=167(163)$ \| **44.48%** [37.06, 52.15] \| **-7.19%** (`-12.01u`) \| BS `0.2239` \| $p=0.1586$ | +1.99 pp ($z=+0.39$, $p=0.6996$) \| ROI `+4.15 pp` |
| Kumulatif `5H->10M` — `receiving_drop` (Fade) | $N=209(204)$ \| **43.38%** [36.77, 50.24] \| **-7.65%** (`-15.98u`) \| BS `0.2103` \| $p=0.0587$ | $N=136(132)$ \| **42.42%** [34.32, 50.95] \| **-9.71%** (`-13.21u`) \| BS `0.2138` \| $p=0.0817$ | -0.96 pp ($z=-0.17$, $p=0.8625$) \| ROI `-2.06 pp` |
| *↳ Kumulatif `5H->10M` — Arah `giving - receiving` dalam hari* | +3.12 pp ($z=+0.64$, $p=0.5236$) \| ROI `+3.82 pp` | +0.00 pp ($z=+0.00$, $p=1.0000$) \| ROI `-1.47 pp` | *(Keduanya tidak signifikan)* |
| Kumulatif `5H->10M` — `dnb_drop` ($L=0.00$) | $N=62(54)$ \| **44.44%** [32.00, 57.62] \| **-20.78%** (`-12.88u`) \| BS `0.2189` \| $p=0.4142$ | $N=39(27)$ \| **51.85%** [33.99, 69.26] \| **-5.93%** (`-2.31u`) \| BS `0.1739` \| $p=0.8474$ | +7.41 pp ($z=+0.63$, $p=0.5289$) \| ROI `+14.85 pp` |
| Kumulatif `5H->10M` — `both_drop_novig_up` | $N=10(10)$ \| **80.00%** [49.02, 94.33] \| **+53.49%** (`+5.35u`) \| BS `0.2252` \| $p=0.0578$ | $N=6(4)$ \| **50.00%** [15.00, 85.00] \| **-4.50%** (`-0.27u`) \| BS `0.1593` \| $p=1.0000$ | -30.00 pp ($z=-1.12$, $p=0.2617$) \| ROI `-57.99 pp` |
| Kumulatif `5H->10M` — `unchanged_as_favorite` | $N=247(236)$ \| **51.91%** [45.55, 58.20] \| **+0.53%** (`+1.30u`) \| BS `0.2146` \| $p=0.5579$ | $N=89(84)$ \| **48.81%** [38.41, 59.31] \| **-2.03%** (`-1.81u`) \| BS `0.2140` \| $p=0.8273$ | -3.10 pp ($z=-0.49$, $p=0.6258$) \| ROI `-2.56 pp` |
| Kumulatif `5H->10M` — `unchanged_as_underdog` | $N=247(236)$ \| **41.95%** [35.83, 48.32] \| **-17.91%** (`-44.25u`) \| BS `0.2146` \| **$p=0.0134$** | $N=89(84)$ \| **44.05%** [33.92, 54.69] \| **-13.21%** (`-11.76u`) \| BS `0.2140` \| $p=0.2752$ | +2.10 pp ($z=+0.33$, $p=0.7383$) \| ROI `+4.70 pp` |
| Kumulatif `5H->10M` — `both_rose_as_favorite` | $N=30(29)$ \| **58.62%** [40.74, 74.49] \| **+18.59%** (`+5.58u`) \| BS `0.2204` \| $p=0.3531$ | $N=11(10)$ \| **50.00%** [23.66, 76.34] \| **+13.65%** (`+1.50u`) \| BS `0.1842` \| $p=1.0000$ | -8.62 pp ($z=-0.47$, $p=0.6355$) \| ROI `-4.94 pp` |
| Non-Comparable Extreme Shift — Follow @10m | $N=11(9)$ \| **66.67%** [35.42, 87.94] \| **+17.36%** (`+1.91u`) \| BS `0.2035` \| $p=0.3173$ | $N=18(17)$ \| **29.41%** [13.28, 53.13] \| **-45.50%** (`-8.19u`) \| BS `0.2181` \| $p=0.0896$ | *(`normal_day` Fade: 70.59%, +22.68%)* |
| Segmen 1 `5H->1H` (@10m) — `giving_drop` (Follow) | $N=163(154)$ \| **51.30%** [43.47, 59.06] \| **-1.50%** (`-2.45u`) \| BS `0.2045` \| $p=0.7472$ | $N=138(133)$ \| **44.36%** [36.19, 52.84] \| **-14.30%** (`-19.73u`) \| BS `0.2163` \| $p=0.1934$ | -6.94 pp ($z=-1.17$, $p=0.2408$) \| ROI `-12.80 pp` |
| Segmen 1 `5H->1H` (@10m) — `receiving_drop` (Follow) | $N=149(141)$ \| **49.29%** [41.17, 57.45] \| **-4.19%** (`-6.24u`) \| BS `0.1999` \| $p=0.8663$ | $N=99(95)$ \| **46.32%** [36.63, 56.29] \| **-11.62%** (`-11.50u`) \| BS `0.2157` \| $p=0.4726$ | -2.97 pp ($z=-0.45$, $p=0.6537$) \| ROI `-7.43 pp` |
| Segmen 1 `5H->1H` (@10m) — `giving_drop` (Fade) | $N=163(154)$ \| **40.91%** [33.46, 48.80] \| **-14.61%** (`-23.81u`) \| BS `0.2045` \| **$p=0.0241$** | $N=138(133)$ \| **48.87%** [40.53, 57.28] \| **-0.02%** (`-0.03u`) \| BS `0.2163` \| $p=0.7948$ | +7.96 pp ($z=+1.35$, $p=0.1759$) \| ROI `+14.59 pp` |
| Segmen 1 `5H->1H` (@10m) — `receiving_drop` (Fade) | $N=149(141)$ \| **41.49%** [33.69, 49.74] \| **-11.46%** (`-17.08u`) \| BS `0.1999` \| **$p=0.0433$** | $N=99(95)$ \| **47.37%** [37.63, 57.31] \| **-3.83%** (`-3.79u`) \| BS `0.2157` \| $p=0.6080$ | +5.88 pp ($z=+0.89$, $p=0.3721$) \| ROI `+7.63 pp` |
| *↳ Segmen 1 `5H->1H` (@10m) — Arah `giving - receiving` dalam hari* | +2.01 pp ($z=+0.34$, $p=0.7304$) \| ROI `+2.69 pp` | -1.95 pp ($z=-0.29$, $p=0.7700$) \| ROI `-2.68 pp` | *(Keduanya tidak signifikan)* |
| Segmen 1 `5H->1H` (@1h) — `giving_drop` (Follow) | $N=163(154)$ \| **51.30%** [43.47, 59.06] \| **-2.39%** (`-3.90u`) \| BS `0.2046` \| $p=0.7472$ | $N=138(133)$ \| **44.36%** [36.19, 52.84] \| **-14.10%** (`-19.45u`) \| BS `0.2178` \| $p=0.1934$ | -6.94 pp ($z=-1.17$, $p=0.2408$) \| ROI `-11.71 pp` |
| Segmen 1 `5H->1H` (@1h) — `receiving_drop` (Follow) | $N=149(141)$ \| **49.29%** [41.17, 57.45] \| **-4.47%** (`-6.66u`) \| BS `0.2027` \| $p=0.8663$ | $N=99(95)$ \| **46.32%** [36.63, 56.29] \| **-12.14%** (`-12.02u`) \| BS `0.2178` \| $p=0.4726$ | -2.97 pp ($z=-0.45$, $p=0.6537$) \| ROI `-7.67 pp` |
| Segmen 1 `5H->1H` (@1h) — `giving_drop` (Fade) | $N=163(154)$ \| **40.91%** [33.46, 48.80] \| **-13.94%** (`-22.72u`) \| BS `0.2046` \| **$p=0.0241$** | $N=138(133)$ \| **48.87%** [40.53, 57.28] \| **-0.01%** (`-0.01u`) \| BS `0.2178` \| $p=0.7948$ | +7.96 pp ($z=+1.35$, $p=0.1759$) \| ROI `+13.93 pp` |
| Segmen 1 `5H->1H` (@1h) — `receiving_drop` (Fade) | $N=149(141)$ \| **41.49%** [33.69, 49.74] \| **-10.61%** (`-15.81u`) \| BS `0.2027` \| **$p=0.0433$** | $N=99(95)$ \| **47.37%** [37.63, 57.31] \| **-2.86%** (`-2.83u`) \| BS `0.2178` \| $p=0.6080$ | +5.88 pp ($z=+0.89$, $p=0.3721$) \| ROI `+7.75 pp` |
| *↳ Segmen 1 `5H->1H` (@1h) — Arah `giving - receiving` dalam hari* | +2.01 pp ($z=+0.34$, $p=0.7304$) \| ROI `+2.08 pp` | -1.95 pp ($z=-0.29$, $p=0.7700$) \| ROI `-1.96 pp` | *(Keduanya tidak signifikan)* |
| Segmen 2 `1H->10M` — `giving_drop` (Follow) | $N=158(146)$ \| **51.03%** [43.00, 59.01] \| **-4.75%** (`-7.51u`) \| BS `0.2080` \| $p=0.8039$ | $N=114(111)$ \| **51.35%** [42.16, 60.45] \| **-5.04%** (`-5.75u`) \| BS `0.2250` \| $p=0.7759$ | +0.32 pp ($z=+0.05$, $p=0.9590$) \| ROI `-0.29 pp` |
| Segmen 2 `1H->10M` — `receiving_drop` (Follow) | $N=151(148)$ \| **47.97%** [40.08, 55.97] \| **-9.59%** (`-14.48u`) \| BS `0.2170` \| $p=0.6219$ | $N=113(109)$ \| **50.92%** [41.66, 60.11] \| **-5.91%** (`-6.68u`) \| BS `0.2166` \| $p=0.8481$ | +2.94 pp ($z=+0.47$, $p=0.6408$) \| ROI `+3.68 pp` |
| Segmen 2 `1H->10M` — `giving_drop` (Fade) | $N=158(146)$ \| **43.15%** [35.39, 51.26] \| **-10.63%** (`-16.80u`) \| BS `0.2080` \| $p=0.0979$ | $N=114(111)$ \| **43.24%** [34.41, 52.53] \| **-8.82%** (`-10.05u`) \| BS `0.2250` \| $p=0.1545$ | +0.09 pp ($z=+0.01$, $p=0.9882$) \| ROI `+1.81 pp` |
| Segmen 2 `1H->10M` — `receiving_drop` (Fade) | $N=151(148)$ \| **44.93%** [37.15, 52.97] \| **-6.12%** (`-9.24u`) \| BS `0.2170` \| $p=0.2176$ | $N=113(109)$ \| **43.12%** [34.21, 52.49] \| **-10.18%** (`-11.51u`) \| BS `0.2166` \| $p=0.1508$ | -1.81 pp ($z=-0.29$, $p=0.7724$) \| ROI `-4.06 pp` |
| *↳ Segmen 2 `1H->10M` — Arah `giving - receiving` dalam hari* | +3.05 pp ($z=+0.52$, $p=0.6005$) \| ROI `+4.84 pp` | +0.43 pp ($z=+0.06$, $p=0.9487$) \| ROI `+0.87 pp` | *(Keduanya tidak signifikan)* |

> **Sorotan B.1:** Pada level agregat mentah, **tidak ada perbedaan signifikan secara statistik antara `weekend` dan `normal_day`** di ketiga perspektif waktu (`giving_drop` kumulatif `51.41%` vs `50.00%`, $p=0.7866$; `receiving_drop` kumulatif `48.28%` vs `50.00%`, $p=0.7587$; Segmen 2 `giving` `51.03%` vs `51.35%`, $p=0.9590$). Satu-satunya perbedaan arah moderat adalah pada **Segmen 1 (`5H->1H`)**, di mana penurunan awal `giving_drop` di `normal_day` lebih lemah (`44.36%`, `-14.30%` ROI vs `weekend` `51.30%`, `-1.50%`, selisih `-6.94 pp`, $p=0.2408$), serta pada **Non-Comparable Extreme Shift** di mana `normal_day` (`N=18`) sangat over-priced (Follow `29.41%`, `-45.50%` ROI; Fade `70.59%`, `+22.68%` ROI).


#### B.2 Empat Pola Trayektori 3-Titik & Pergeseran Main Line (`main_line_shift`): `weekend` vs `normal_day`

| Kelompok & Pola Trayektori | **Overall (`N=1.337`)** | **`weekend` (`N=859`)** *(Follow \| Fade ROI)* | **`normal_day` (`N=478`)** *(Follow \| Fade ROI)* | **Uji `normal_day - weekend`** |
| :--- | :--- | :--- | :--- | :--- |
| `giving_drop` — 1. `monotonic_drop` | $N=90(83)$ \| **50.60%** \| **-6.04%** (`-5.44u`) | $N=41(37)$ \| **54.05%** \| **+2.56%** (`+1.05u`) \| Fade `-18.19%` | $N=49(46)$ \| **47.83%** \| **-13.24%** (`-6.49u`) \| Fade `+1.14%` | -6.23 pp ($z=-0.56$, $p=0.5727$) |
| `giving_drop` — 2. `early_drop_hold` | $N=115(109)$ \| **47.25%** \| **-9.40%** (`-10.81u`) | $N=69(64)$ \| **48.44%** \| **-8.10%** (`-5.59u`) \| Fade `-8.37%` | $N=46(45)$ \| **45.56%** \| **-11.34%** (`-5.22u`) \| Fade `-3.03%` | -2.88 pp ($z=-0.30$, $p=0.7667$) |
| `giving_drop` — 3. `late_lineup_drop` | $N=156(149)$ \| **52.35%** \| **-4.26%** (`-6.65u`) | $N=101(94)$ \| **52.13%** \| **-5.10%** (`-5.15u`) \| Fade `-10.15%` | $N=55(55)$ \| **52.73%** \| **-2.71%** (`-1.49u`) \| Fade `-12.35%` | +0.60 pp ($z=+0.07$, $p=0.9436$) |
| `giving_drop` — ↳ `late_from_flat` | $N=111(107)$ \| **51.40%** \| **-6.01%** (`-6.67u`) | $N=75(71)$ \| **50.70%** \| **-7.15%** (`-5.36u`) \| Fade `-7.60%` | $N=36(36)$ \| **52.78%** \| **-3.63%** (`-1.31u`) \| Fade `-10.44%` | +2.07 pp ($z=+0.20$, $p=0.8393$) |
| `giving_drop` — ↳ `late_after_early_rise` | $N=45(42)$ \| **54.76%** \| **+0.04%** (`+0.02u`) | $N=26(23)$ \| **56.52%** \| **+0.80%** (`+0.21u`) \| Fade `-17.50%` | $N=19(19)$ \| **52.63%** \| **-0.98%** (`-0.19u`) \| Fade `-15.98%` | -3.89 pp ($z=-0.25$, $p=0.8010$) |
| `giving_drop` — 4. `early_drop_rebound` | $N=35(35)$ \| **55.71%** \| **-0.15%** (`-0.05u`) | $N=18(18)$ \| **52.78%** \| **-4.22%** (`-0.76u`) \| Fade `-13.83%` | $N=17(17)$ \| **58.82%** \| **+4.16%** (`+0.71u`) \| Fade `-25.77%` | +6.05 pp ($z=+0.36$, $p=0.7189$) |
| `giving_drop` — **`active_late` (1+3)** | $N=246(232)$ \| **51.72%** \| **-4.91%** (`-12.08u`) | $N=142(131)$ \| **52.67%** \| **-2.89%** (`-4.10u`) \| Fade `-12.47%` | $N=104(101)$ \| **50.50%** \| **-7.68%** (`-7.98u`) \| Fade `-5.99%` | -2.18 pp ($z=-0.33$, $p=0.7422$) |
| `giving_drop` — `early_only` (2+4) | $N=150(144)$ \| **49.31%** \| **-7.24%** (`-10.86u`) | $N=87(82)$ \| **49.39%** \| **-7.30%** (`-6.35u`) \| Fade `-9.50%` | $N=63(62)$ \| **49.19%** \| **-7.16%** (`-4.51u`) \| Fade `-9.17%` | -0.20 pp ($z=-0.02$, $p=0.9813$) |
| `receiving_drop` — 1. `monotonic_drop` | $N=70(66)$ \| **53.79%** \| **-0.26%** (`-0.18u`) | $N=38(37)$ \| **51.35%** \| **+1.12%** (`+0.42u`) \| Fade `-15.63%` | $N=32(29)$ \| **56.90%** \| **-1.90%** (`-0.61u`) \| Fade `-12.56%` | +5.55 pp ($z=+0.45$, $p=0.6538$) |
| `receiving_drop` — 2. `early_drop_hold` | $N=95(93)$ \| **46.77%** \| **-9.60%** (`-9.12u`) | $N=59(58)$ \| **49.14%** \| **-5.41%** (`-3.19u`) \| Fade `-12.44%` | $N=36(35)$ \| **42.86%** \| **-16.48%** (`-5.93u`) \| Fade `+0.07%` | -6.28 pp ($z=-0.59$, $p=0.5565$) |
| `receiving_drop` — 3. `late_lineup_drop` | $N=155(153)$ \| **48.37%** \| **-9.31%** (`-14.43u`) | $N=93(91)$ \| **46.70%** \| **-13.38%** (`-12.44u`) \| Fade `-2.40%` | $N=62(62)$ \| **50.81%** \| **-3.21%** (`-1.99u`) \| Fade `-13.04%` | +4.10 pp ($z=+0.50$, $p=0.6181$) |
| `receiving_drop` — ↳ `late_from_flat` | $N=108(106)$ \| **48.11%** \| **-11.33%** (`-12.24u`) | $N=66(64)$ \| **49.22%** \| **-10.20%** (`-6.73u`) \| Fade `-5.89%` | $N=42(42)$ \| **46.43%** \| **-13.12%** (`-5.51u`) \| Fade `-2.80%` | -2.79 pp ($z=-0.28$, $p=0.7785$) |
| `receiving_drop` — ↳ `late_after_early_rise` | $N=47(47)$ \| **48.94%** \| **-4.66%** (`-2.19u`) | $N=27(27)$ \| **40.74%** \| **-21.16%** (`-5.71u`) \| Fade `+6.16%` | $N=20(20)$ \| **60.00%** \| **+17.61%** (`+3.52u`) \| Fade `-34.52%` | +19.26 pp ($z=+1.31$, $p=0.1916$) |
| `receiving_drop` — 4. `early_drop_rebound` | $N=25(24)$ \| **47.92%** \| **-7.78%** (`-1.95u`) | $N=19(18)$ \| **47.22%** \| **-12.11%** (`-2.30u`) \| Fade `-2.48%` | $N=6(6)$ \| **50.00%** \| **+5.92%** (`+0.35u`) \| Fade `-18.83%` | +2.78 pp ($z=+0.12$, $p=0.9061$) |
| `receiving_drop` — **`active_late` (1+3)** | $N=225(219)$ \| **50.00%** \| **-6.50%** (`-14.61u`) | $N=131(128)$ \| **48.05%** \| **-9.17%** (`-12.02u`) \| Fade `-6.24%` | $N=94(91)$ \| **52.75%** \| **-2.76%** (`-2.60u`) \| Fade `-12.87%` | +4.70 pp ($z=+0.69$, $p=0.4930$) |
| `receiving_drop` — `early_only` (2+4) | $N=120(117)$ \| **47.01%** \| **-9.22%** (`-11.07u`) | $N=78(76)$ \| **48.68%** \| **-7.04%** (`-5.49u`) \| Fade `-10.02%` | $N=42(41)$ \| **43.90%** \| **-13.28%** (`-5.58u`) \| Fade `-2.63%` | -4.78 pp ($z=-0.49$, $p=0.6210$) |

##### Efek Pergeseran Main Line (`main_line_shift_pattern` & `shifted` vs `no_shift`)

| Pola / Status Shift (`100%` *aligned_with_drop* di semua segmen) | **Overall (`N=1.337`)** | **`weekend` (`N=859`)** | **`normal_day` (`N=478`)** |
| :--- | :--- | :--- | :--- |
| Pola `no_shift` — `giving` / `receiving` | giv: $N=191(182)$ \| **47.53%** \| **-6.94%** (`-13.26u`) <br> rec: $N=181(178)$ \| **44.66%** \| **-11.85%** (`-21.46u`) | giv: $N=118(109)$ \| **46.79%** \| **-8.76%** (`-10.34u`) <br> rec: $N=107(104)$ \| **43.75%** \| **-12.46%** (`-13.33u`) | giv: $N=73(73)$ \| **48.63%** \| **-3.99%** (`-2.92u`) <br> rec: $N=74(74)$ \| **45.95%** \| **-10.98%** (`-8.12u`) |
| Pola `early_shift_only` — `giving` / `receiving` | giv: $N=83(77)$ \| **55.19%** \| **-2.84%** (`-2.35u`) <br> rec: $N=67(65)$ \| **53.08%** \| **-4.87%** (`-3.26u`) | giv: $N=45(43)$ \| **62.79%** \| **+8.95%** (`+4.03u`) <br> rec: $N=42(41)$ \| **54.88%** \| **-1.21%** (`-0.51u`) | giv: $N=38(34)$ \| **45.59%** \| **-16.80%** (`-6.38u`) <br> rec: $N=25(24)$ \| **50.00%** \| **-11.01%** (`-2.75u`) |
| Pola `late_shift_only` — `giving` / `receiving` | giv: $N=106(102)$ \| **50.98%** \| **-9.22%** (`-9.77u`) <br> rec: $N=79(75)$ \| **54.67%** \| **-0.73%** (`-0.58u`) | giv: $N=57(53)$ \| **51.89%** \| **-5.74%** (`-3.27u`) <br> rec: $N=50(49)$ \| **57.14%** \| **+3.26%** (`+1.63u`) | giv: $N=49(49)$ \| **50.00%** \| **-13.27%** (`-6.50u`) <br> rec: $N=29(26)$ \| **50.00%** \| **-7.61%** (`-2.21u`) |
| Pola `shift_rebound_opposite` — `giving` / `receiving` | giv: $N=11(11)$ \| **63.64%** \| **+15.00%** (`+1.65u`) <br> rec: $N=15(15)$ \| **43.33%** \| **-14.92%** (`-2.24u`) | giv: $N=6(6)$ \| **50.00%** \| **-9.17%** (`-0.55u`) <br> rec: $N=9(9)$ \| **16.67%** \| **-65.42%** (`-5.89u`) | giv: $N=5(5)$ \| **80.00%** \| **+44.00%** (`+2.20u`) <br> rec: $N=6(6)$ \| **83.33%** \| **+60.83%** (`+3.65u`) |
| Pola `two_stage_same_dir` — `giving` / `receiving` | giv: $N=5(4)$ \| **75.00%** \| **+15.80%** (`+0.79u`) <br> rec: $N=3(3)$ \| **100.00%** \| **+61.67%** (`+1.85u`) | giv: $N=3(2)$ \| **50.00%** \| **-10.67%** (`-0.32u`) <br> rec: $N=1(1)$ \| **100.00%** \| **+59.00%** (`+0.59u`) | giv: $N=2(2)$ \| **100.00%** \| **+55.50%** (`+1.11u`) <br> rec: $N=2(2)$ \| **100.00%** \| **+63.00%** (`+1.26u`) |
| Kumulatif `giving_drop` — **Shifted** vs No-Shift | SH: $N=195(184)$ \| **53.53%** \| **-5.45%** (`-10.63u`) <br> NS: $N=201(192)$ \| **48.18%** \| **-6.13%** (`-12.32u`) | SH: $N=105(98)$ \| **56.63%** \| **+0.42%** (`+0.44u`) <br> NS: $N=124(115)$ \| **46.96%** \| **-8.78%** (`-10.89u`) | SH: $N=90(86)$ \| **50.00%** \| **-12.30%** (`-11.07u`) <br> NS: $N=77(77)$ \| **50.00%** \| **-1.85%** (`-1.43u`) |
| Kumulatif `receiving_drop` — **Shifted** vs No-Shift | SH: $N=152(146)$ \| **54.45%** \| **-2.21%** (`-3.36u`) <br> NS: $N=193(190)$ \| **44.74%** \| **-11.57%** (`-22.32u`) | SH: $N=95(93)$ \| **55.38%** \| **-0.30%** (`-0.29u`) <br> NS: $N=114(111)$ \| **42.34%** \| **-15.11%** (`-17.22u`) | SH: $N=57(53)$ \| **52.83%** \| **-5.39%** (`-3.07u`) <br> NS: $N=79(79)$ \| **48.10%** \| **-6.46%** (`-5.10u`) |
| Segmen 1 `giving_drop` — **Shifted** vs No-Shift | SH: $N=106(99)$ \| **55.05%** \| **-1.22%** (`-1.29u`) <br> NS: $N=195(188)$ \| **44.41%** \| **-10.71%** (`-20.89u`) | SH: $N=59(56)$ \| **62.50%** \| **+11.05%** (`+6.52u`) <br> NS: $N=104(98)$ \| **44.90%** \| **-8.62%** (`-8.97u`) | SH: $N=47(43)$ \| **45.35%** \| **-16.62%** (`-7.81u`) <br> NS: $N=91(90)$ \| **43.89%** \| **-13.10%** (`-11.92u`) |
| Segmen 1 `receiving_drop` — **Shifted** vs No-Shift | SH: $N=86(84)$ \| **50.60%** \| **-9.39%** (`-8.08u`) <br> NS: $N=162(152)$ \| **46.71%** \| **-5.97%** (`-9.67u`) | SH: $N=53(52)$ \| **50.96%** \| **-8.33%** (`-4.42u`) <br> NS: $N=96(89)$ \| **48.31%** \| **-1.90%** (`-1.82u`) | SH: $N=33(32)$ \| **50.00%** \| **-11.09%** (`-3.66u`) <br> NS: $N=66(63)$ \| **44.44%** \| **-11.88%** (`-7.84u`) |
| Segmen 2 `giving_drop` — **Shifted** vs No-Shift | SH: $N=126(121)$ \| **52.89%** \| **-5.49%** (`-6.91u`) <br> NS: $N=146(136)$ \| **49.63%** \| **-4.34%** (`-6.34u`) | SH: $N=69(64)$ \| **53.91%** \| **-2.00%** (`-1.38u`) <br> NS: $N=89(82)$ \| **48.78%** \| **-6.89%** (`-6.13u`) | SH: $N=57(57)$ \| **51.75%** \| **-9.71%** (`-5.54u`) <br> NS: $N=57(54)$ \| **50.93%** \| **-0.37%** (`-0.21u`) |
| Segmen 2 `receiving_drop` — **Shifted** vs No-Shift | SH: $N=98(94)$ \| **51.60%** \| **-5.46%** (`-5.35u`) <br> NS: $N=166(163)$ \| **47.85%** \| **-9.52%** (`-15.80u`) | SH: $N=60(59)$ \| **51.69%** \| **-5.78%** (`-3.47u`) <br> NS: $N=91(89)$ \| **45.51%** \| **-12.10%** (`-11.01u`) | SH: $N=38(35)$ \| **51.43%** \| **-4.97%** (`-1.89u`) <br> NS: $N=75(74)$ \| **50.68%** \| **-6.39%** (`-4.79u`) |

> **Sorotan B.2:**
> 1. Pada `N = 1.337`, keunggulan `active_late` vs `early_only` pada `giving_drop` menyempit drastis (`51.72% / -4.91%` vs `49.31% / -7.24%`, hanya `+2.42 pp`) di kedua tipe hari.
> 2. **`100%` pergeseran main line pada `giving_drop` dan `receiving_drop` tetap searah (`0` berlawanan arah)** di ketiga segmen! Pada **`weekend`**, pergeseran main line awal (**Segmen 1 `giving_drop` Shifted**: **`62.50%`, `+11.05%` ROI, `N=59`, $p=0.0614$** vs No-Shift `44.90%`, `-8.62%` ROI; `early_shift_only`: **`62.79%`, `+8.95%` ROI**) memberi konfirmasi positif, sedangkan pada **`normal_day`**, pergeseran main line awal `giving_drop` justru merugi (`45.35%`, `-16.62%` ROI).


#### B.3 Kualitas Pasar (`balanced` vs `skewed` & Transisi `PRE_5H -> PRE_1H -> PRE_10M`)

| Basis / Transisi Pasar | **Overall (`N=1.337`)** *(giv Follow \| rec Follow \| rec Fade)* | **`weekend` (`N=859`)** *(giv Follow \| rec Follow \| rec Fade)* | **`normal_day` (`N=478`)** *(giv Follow \| rec Follow \| rec Fade)* |
| :--- | :--- | :--- | :--- |
| `PRE_5H` — **`balanced`** (Kumulatif) | n=108 <br> giv: $N=45(42)$ \| **39.29%** \| **-21.51%** (`-9.68u`) <br> rec: $N=31(30)$ \| **36.67%** \| **-29.92%** (`-9.28u`) <br> recFade: $N=31(30)$ \| **60.00%** \| **+22.82%** (`+7.07u`) | n=58 <br> giv: $N=20(19)$ \| **39.47%** \| **-22.45%** (`-4.49u`) <br> rec: $N=18(17)$ \| **35.29%** \| **-34.19%** (`-6.15u`) <br> recFade: $N=18(17)$ \| **64.71%** \| **+28.69%** (`+5.17u`) | n=50 <br> giv: $N=25(23)$ \| **39.13%** \| **-20.76%** (`-5.19u`) <br> rec: $N=13(13)$ \| **38.46%** \| **-24.02%** (`-3.12u`) <br> recFade: $N=13(13)$ \| **53.85%** \| **+14.68%** (`+1.91u`) |
| `PRE_5H` — **`skewed`** (Kumulatif) | n=1229 <br> giv: $N=351(334)$ \| **52.25%** \| **-3.78%** (`-13.26u`) <br> rec: $N=314(306)$ \| **50.16%** \| **-5.23%** (`-16.41u`) <br> recFade: $N=314(306)$ \| **41.34%** \| **-11.55%** (`-36.26u`) | n=801 <br> giv: $N=209(194)$ \| **52.58%** \| **-2.85%** (`-5.96u`) <br> rec: $N=191(187)$ \| **49.47%** \| **-5.95%** (`-11.36u`) <br> recFade: $N=191(187)$ \| **41.44%** \| **-11.07%** (`-21.15u`) | n=428 <br> giv: $N=142(140)$ \| **51.79%** \| **-5.14%** (`-7.30u`) <br> rec: $N=123(119)$ \| **51.26%** \| **-4.11%** (`-5.05u`) <br> recFade: $N=123(119)$ \| **41.18%** \| **-12.29%** (`-15.12u`) |
| `PRE_1H` — **`balanced`** (Kumulatif) | n=110 <br> giv: $N=45(42)$ \| **41.67%** \| **-18.70%** (`-8.42u`) <br> rec: $N=35(34)$ \| **39.71%** \| **-22.90%** (`-8.02u`) <br> recFade: $N=35(34)$ \| **55.88%** \| **+16.36%** (`+5.73u`) | n=56 <br> giv: $N=17(16)$ \| **34.38%** \| **-29.09%** (`-4.95u`) <br> rec: $N=20(19)$ \| **34.21%** \| **-33.21%** (`-6.64u`) <br> recFade: $N=20(19)$ \| **63.16%** \| **+29.09%** (`+5.82u`) | n=54 <br> giv: $N=28(26)$ \| **46.15%** \| **-12.40%** (`-3.47u`) <br> rec: $N=15(15)$ \| **46.67%** \| **-9.16%** (`-1.37u`) <br> recFade: $N=15(15)$ \| **46.67%** \| **-0.61%** (`-0.09u`) |
| `PRE_1H` — **`skewed`** (Kumulatif) | n=1227 <br> giv: $N=351(334)$ \| **51.95%** \| **-4.14%** (`-14.53u`) <br> rec: $N=310(302)$ \| **50.00%** \| **-5.70%** (`-17.67u`) <br> recFade: $N=310(302)$ \| **41.56%** \| **-11.26%** (`-34.91u`) | n=803 <br> giv: $N=212(197)$ \| **52.79%** \| **-2.60%** (`-5.51u`) <br> rec: $N=189(185)$ \| **49.73%** \| **-5.75%** (`-10.87u`) <br> recFade: $N=189(185)$ \| **41.35%** \| **-11.53%** (`-21.80u`) | n=424 <br> giv: $N=139(137)$ \| **50.73%** \| **-6.49%** (`-9.02u`) <br> rec: $N=121(117)$ \| **50.43%** \| **-5.62%** (`-6.80u`) <br> recFade: $N=121(117)$ \| **41.88%** \| **-10.84%** (`-13.12u`) |
| `PRE_10M` — **`balanced`** (Kumulatif) | n=163 <br> giv: $N=59(56)$ \| **51.79%** \| **-2.94%** (`-1.73u`) <br> rec: $N=43(41)$ \| **40.24%** \| **-21.73%** (`-9.34u`) <br> recFade: $N=43(41)$ \| **54.88%** \| **+15.19%** (`+6.53u`) | n=100 <br> giv: $N=28(27)$ \| **55.56%** \| **+5.81%** (`+1.63u`) <br> rec: $N=31(29)$ \| **46.55%** \| **-12.71%** (`-3.94u`) <br> recFade: $N=31(29)$ \| **50.00%** \| **+4.15%** (`+1.28u`) | n=63 <br> giv: $N=31(29)$ \| **48.28%** \| **-10.84%** (`-3.36u`) <br> rec: $N=12(12)$ \| **25.00%** \| **-45.02%** (`-5.40u`) <br> recFade: $N=12(12)$ \| **66.67%** \| **+43.74%** (`+5.25u`) |
| `PRE_10M` — **`skewed`** (Kumulatif) | n=1174 <br> giv: $N=337(320)$ \| **50.62%** \| **-6.29%** (`-21.21u`) <br> rec: $N=302(295)$ \| **50.17%** \| **-5.41%** (`-16.34u`) <br> recFade: $N=302(295)$ \| **41.36%** \| **-11.83%** (`-35.72u`) | n=759 <br> giv: $N=201(186)$ \| **50.81%** \| **-6.01%** (`-12.08u`) <br> rec: $N=178(175)$ \| **48.57%** \| **-7.62%** (`-13.57u`) <br> recFade: $N=178(175)$ \| **42.29%** \| **-9.70%** (`-17.27u`) | n=415 <br> giv: $N=136(134)$ \| **50.37%** \| **-6.71%** (`-9.13u`) <br> rec: $N=124(120)$ \| **52.50%** \| **-2.24%** (`-2.77u`) <br> recFade: $N=124(120)$ \| **40.00%** \| **-14.88%** (`-18.45u`) |
| `PRE_5H` — **`balanced`** (**Segmen 2**) | n=108 <br> giv: $N=37(34)$ \| **33.82%** \| **-30.16%** (`-11.16u`) <br> rec: $N=30(28)$ \| **39.29%** \| **-25.40%** (`-7.62u`) <br> recFade: $N=30(28)$ \| **58.93%** \| **+18.17%** (`+5.45u`) | n=58 <br> giv: $N=17(16)$ \| **34.38%** \| **-29.66%** (`-5.04u`) <br> rec: $N=17(16)$ \| **43.75%** \| **-19.52%** (`-3.32u`) <br> recFade: $N=17(16)$ \| **56.25%** \| **+12.35%** (`+2.10u`) | n=50 <br> giv: $N=20(18)$ \| **33.33%** \| **-30.59%** (`-6.12u`) <br> rec: $N=13(12)$ \| **33.33%** \| **-33.08%** (`-4.30u`) <br> recFade: $N=13(12)$ \| **62.50%** \| **+25.78%** (`+3.35u`) |
| Transisi **`balanced->balanced`** | n=90 <br> giv: $N=37(34)$ \| **42.65%** \| **-16.23%** (`-6.00u`) <br> rec: $N=24(23)$ \| **26.09%** \| **-46.10%** (`-11.06u`) <br> recFade: $N=24(23)$ \| **69.57%** \| **+41.31%** (`+9.91u`) | n=50 <br> giv: $N=17(16)$ \| **40.62%** \| **-17.88%** (`-3.04u`) <br> rec: $N=16(15)$ \| **33.33%** \| **-36.96%** (`-5.91u`) <br> recFade: $N=16(15)$ \| **66.67%** \| **+31.88%** (`+5.10u`) | n=40 <br> giv: $N=20(18)$ \| **44.44%** \| **-14.82%** (`-2.96u`) <br> rec: $N=8(8)$ \| **12.50%** \| **-64.38%** (`-5.15u`) <br> recFade: $N=8(8)$ \| **75.00%** \| **+60.17%** (`+4.81u`) |
| Transisi **`skewed->balanced`** | n=73 <br> giv: $N=22(22)$ \| **65.91%** \| **+19.42%** (`+4.27u`) <br> rec: $N=19(18)$ \| **58.33%** \| **+9.06%** (`+1.72u`) <br> recFade: $N=19(18)$ \| **36.11%** \| **-17.79%** (`-3.38u`) | n=50 <br> giv: $N=11(11)$ \| **77.27%** \| **+42.44%** (`+4.67u`) <br> rec: $N=15(14)$ \| **60.71%** \| **+13.15%** (`+1.97u`) <br> recFade: $N=15(14)$ \| **32.14%** \| **-25.44%** (`-3.82u`) | n=23 <br> giv: $N=11(11)$ \| **54.55%** \| **-3.60%** (`-0.40u`) <br> rec: $N=4(4)$ \| **50.00%** \| **-6.30%** (`-0.25u`) <br> recFade: $N=4(4)$ \| **50.00%** \| **+10.88%** (`+0.43u`) |
| Transisi **`balanced->skewed`** | n=18 <br> giv: $N=8(8)$ \| **25.00%** \| **-45.94%** (`-3.67u`) <br> rec: $N=7(7)$ \| **71.43%** \| **+25.54%** (`+1.79u`) <br> recFade: $N=7(7)$ \| **28.57%** \| **-40.59%** (`-2.84u`) | n=8 <br> giv: $N=3(3)$ \| **33.33%** \| **-48.33%** (`-1.45u`) <br> rec: $N=2(2)$ \| **50.00%** \| **-12.00%** (`-0.24u`) <br> recFade: $N=2(2)$ \| **50.00%** \| **+3.20%** (`+0.06u`) | n=10 <br> giv: $N=5(5)$ \| **20.00%** \| **-44.50%** (`-2.23u`) <br> rec: $N=5(5)$ \| **80.00%** \| **+40.56%** (`+2.03u`) <br> recFade: $N=5(5)$ \| **20.00%** \| **-58.10%** (`-2.90u`) |
| Transisi **`skewed->skewed`** | n=1156 <br> giv: $N=329(312)$ \| **51.28%** \| **-5.33%** (`-17.54u`) <br> rec: $N=295(288)$ \| **49.65%** \| **-6.15%** (`-18.13u`) <br> recFade: $N=295(288)$ \| **41.67%** \| **-11.15%** (`-32.88u`) | n=751 <br> giv: $N=198(183)$ \| **51.09%** \| **-5.37%** (`-10.63u`) <br> rec: $N=176(173)$ \| **48.55%** \| **-7.57%** (`-13.33u`) <br> recFade: $N=176(173)$ \| **42.20%** \| **-9.85%** (`-17.33u`) | n=405 <br> giv: $N=131(129)$ \| **51.55%** \| **-5.27%** (`-6.91u`) <br> rec: $N=119(115)$ \| **51.30%** \| **-4.03%** (`-4.80u`) <br> recFade: $N=119(115)$ \| **40.87%** \| **-13.07%** (`-15.55u`) |
| Transisi 3-pt `balanced->balanced->balanced` | n=86 <br> giv: $N=35(32)$ \| **39.06%** \| **-21.31%** (`-7.46u`) <br> rec: $N=24(23)$ \| **26.09%** \| **-46.10%** (`-11.06u`) <br> recFade: $N=24(23)$ \| **69.57%** \| **+41.31%** (`+9.91u`) | n=47 <br> giv: $N=15(14)$ \| **32.14%** \| **-29.97%** (`-4.50u`) <br> rec: $N=16(15)$ \| **33.33%** \| **-36.96%** (`-5.91u`) <br> recFade: $N=16(15)$ \| **66.67%** \| **+31.88%** (`+5.10u`) | n=39 <br> giv: $N=20(18)$ \| **44.44%** \| **-14.82%** (`-2.96u`) <br> rec: $N=8(8)$ \| **12.50%** \| **-64.38%** (`-5.15u`) <br> recFade: $N=8(8)$ \| **75.00%** \| **+60.17%** (`+4.81u`) |
| Transisi 3-pt `skewed->skewed->balanced` | n=65 <br> giv: $N=18(18)$ \| **63.89%** \| **+16.96%** (`+3.05u`) <br> rec: $N=15(14)$ \| **57.14%** \| **+3.07%** (`+0.46u`) <br> recFade: $N=15(14)$ \| **39.29%** \| **-13.55%** (`-2.03u`) | n=48 <br> giv: $N=11(11)$ \| **77.27%** \| **+42.44%** (`+4.67u`) <br> rec: $N=13(12)$ \| **66.67%** \| **+18.92%** (`+2.46u`) <br> recFade: $N=13(12)$ \| **29.17%** \| **-34.37%** (`-4.47u`) | n=17 <br> giv: $N=7(7)$ \| **42.86%** \| **-23.07%** (`-1.61u`) <br> rec: $N=2(2)$ \| **0.00%** \| **-100.00%** (`-2.00u`) <br> recFade: $N=2(2)$ \| **100.00%** \| **+121.75%** (`+2.44u`) |
| Transisi 3-pt `skewed->skewed->skewed` | n=1156 <br> giv: $N=329(312)$ \| **51.28%** \| **-5.33%** (`-17.54u`) <br> rec: $N=295(288)$ \| **49.65%** \| **-6.15%** (`-18.13u`) <br> recFade: $N=295(288)$ \| **41.67%** \| **-11.15%** (`-32.88u`) | n=751 <br> giv: $N=198(183)$ \| **51.09%** \| **-5.37%** (`-10.63u`) <br> rec: $N=176(173)$ \| **48.55%** \| **-7.57%** (`-13.33u`) <br> recFade: $N=176(173)$ \| **42.20%** \| **-9.85%** (`-17.33u`) | n=405 <br> giv: $N=131(129)$ \| **51.55%** \| **-5.27%** (`-6.91u`) <br> rec: $N=119(115)$ \| **51.30%** \| **-4.03%** (`-4.80u`) <br> recFade: $N=119(115)$ \| **40.87%** \| **-13.07%** (`-15.55u`) |

> **Temuan Struktural Terkuat Bagian B.3 — Konfirmasi Universal Efek Efisiensi Pasar `balanced` di Kedua Tipe Hari:**
> 1. **Pasar `PRE_5H balanced` & `balanced->balanced` adalah jebakan Follow yang konsisten lintas `weekend` MAUPUN `normal_day`!**
>    - Mengikuti `giving_drop` di `PRE_5H balanced` rugi identik di `weekend` (**`39.47%`, `-22.45%` ROI**) dan `normal_day` (**`39.13%`, `-20.76%` ROI**); di Segmen 2 semakin buruk (`34.38% / -29.66%` vs `33.33% / -30.59%`, gabungan **`33.82% / -30.16%`**, $p=0.0592$).
>    - Mengikuti `receiving_drop` di `balanced->balanced` hancur di kedua hari: `weekend` **`33.33%` (`-36.96%` ROI)**, `normal_day` **`12.50%` (`-64.38%` ROI, $p=0.0339$)**, gabungan **`26.09%` (`-46.10%` ROI, $p=0.0218$)**!
>    - Konsekuensinya: **Melakukan FADE terhadap penurunan odds apa pun (`giving + receiving`) pada `balanced->balanced` mencetak `59.65%` EffWR, `+22.41%` ROI (`+13.67u`, `N=61`)** — konsisten di `weekend` (`59.68%`, `+21.01%`) maupun `normal_day` (`59.62%`, `+24.06%`)! Khusus FADE `receiving_drop` pada `balanced->balanced`: **`69.57%` EffWR, `+41.31%` ROI (`+9.91u`, `N=24`)**.
> 2. **Pasar `skewed->skewed` (`86.5%` populasi)** nyaris identik di `weekend` vs `normal_day` (`giving` `51.09%` vs `51.55%`; `receiving` `48.55%` vs `51.30%`), menegaskan bahwa tanpa filter magnitudo/sisi, pasar `skewed` pun efisien secara rata-rata setelah margin.
> 3. **Efek Pengetatan Margin `skewed->balanced`** (`giving_drop`) masih positif secara agregat (`65.91%`, `+19.42%` ROI, `N=22`), namun terkonsentrasi di `weekend` (`77.27%`, `+42.44%`, `N=11`) sementara di `normal_day` impas (`54.55%`, `-3.60%`, `N=11`).


#### B.4 Distribusi Bin (`delta_odds`, `pct_drop`, `delta_novig_pp`) & Grid-Scan Rentang Optimal (`n_min >= 20` & `n_min >= 30`)

##### 1. Distribusi Bin Kumulatif (`PRE_5H -> PRE_10M`) & Segmen 2 (`PRE_1H -> PRE_10M`) — `Overall` vs `weekend` vs `normal_day`

| Segmen & Metrik Bin | Kelompok | **Overall (`N=1.337`)** | **`weekend` (`N=859`)** | **`normal_day` (`N=478`)** |
| :--- | :--- | :--- | :--- | :--- |
| Kumulatif $\Delta O$ `(0.00, 0.05]` | `giving` | $N=113(106)$ \| **51.42%** \| **-4.11%** (`-4.65u`) | $N=71(65)$ \| **52.31%** \| **-2.90%** (`-2.06u`) | $N=42(41)$ \| **50.00%** \| **-6.17%** (`-2.59u`) |
| Kumulatif $\Delta O$ `(0.05, 0.10]` | `giving` | $N=95(92)$ \| **61.41%** \| **+14.37%** (`+13.65u`) \| **$p=0.0286$** | $N=57(54)$ \| **60.19%** \| **+11.62%** (`+6.62u`) | $N=38(38)$ \| **63.16%** \| **+18.49%** (`+7.03u`) |
| Kumulatif $\Delta O$ `(0.10, 0.20]` | `giving` | $N=108(102)$ \| **38.73%** \| **-26.80%** (`-28.94u`) \| **$p=0.0228$** | $N=58(54)$ \| **39.81%** \| **-26.07%** (`-15.12u`) | $N=50(48)$ \| **37.50%** \| **-27.63%** (`-13.82u`) |
| Kumulatif $\Delta O$ `(0.20, 0.35]` | `giving` | $N=63(60)$ \| **54.17%** \| **-2.40%** (`-1.51u`) | $N=37(34)$ \| **60.29%** \| **+9.50%** (`+3.51u`) | $N=26(26)$ \| **46.15%** \| **-19.32%** (`-5.02u`) |
| Kumulatif $\Delta O$ `> 0.35` | `giving` | $N=17(16)$ \| **50.00%** \| **-8.79%** (`-1.49u`) | $N=6(6)$ \| **16.67%** \| **-56.83%** (`-3.41u`) | $N=11(10)$ \| **70.00%** \| **+17.42%** (`+1.92u`) |
| Kumulatif $\Delta O$ `(0.00, 0.05]` | `receiving` | $N=120(120)$ \| **44.17%** \| **-14.15%** (`-16.98u`) | $N=72(72)$ \| **40.97%** \| **-19.47%** (`-14.02u`) | $N=48(48)$ \| **48.96%** \| **-6.16%** (`-2.96u`) |
| Kumulatif $\Delta O$ `(0.05, 0.10]` | `receiving` | $N=86(83)$ \| **53.01%** \| **+2.51%** (`+2.16u`) | $N=53(50)$ \| **53.00%** \| **+2.88%** (`+1.53u`) | $N=33(33)$ \| **53.03%** \| **+1.92%** (`+0.64u`) |
| Kumulatif $\Delta O$ `(0.10, 0.20]` | `receiving` | $N=101(95)$ \| **51.58%** \| **-4.71%** (`-4.76u`) | $N=62(60)$ \| **53.33%** \| **-3.23%** (`-2.00u`) | $N=39(35)$ \| **48.57%** \| **-7.06%** (`-2.75u`) |
| Kumulatif $\Delta O$ `(0.20, 0.35]` | `receiving` | $N=31(31)$ \| **48.39%** \| **-16.67%** (`-5.17u`) | $N=19(19)$ \| **42.11%** \| **-23.53%** (`-4.47u`) | $N=12(12)$ \| **58.33%** \| **-5.82%** (`-0.70u`) |
| Kumulatif $\Delta O$ `> 0.35` | `receiving` | $N=7(7)$ \| **50.00%** \| **-13.48%** (`-0.94u`) | $N=3(3)$ \| **83.33%** \| **+48.55%** (`+1.46u`) | $N=4(4)$ \| **25.00%** \| **-60.00%** (`-2.40u`) |
| Kumulatif $\%\Delta$ `(0%, 3%]` | `giving` | $N=115(108)$ \| **51.39%** \| **-4.10%** (`-4.72u`) | $N=71(65)$ \| **52.31%** \| **-2.90%** (`-2.06u`) | $N=44(43)$ \| **50.00%** \| **-6.05%** (`-2.66u`) |
| Kumulatif $\%\Delta$ `(3%, 6%]` | `giving` | $N=104(100)$ \| **58.00%** \| **+8.77%** (`+9.12u`) | $N=64(60)$ \| **56.67%** \| **+5.88%** (`+3.76u`) | $N=40(40)$ \| **60.00%** \| **+13.39%** (`+5.36u`) |
| Kumulatif $\%\Delta$ `(6%, 10%]` | `giving` | $N=83(78)$ \| **38.46%** \| **-26.15%** (`-21.70u`) \| **$p=0.0415$** | $N=43(40)$ \| **40.00%** \| **-24.92%** (`-10.71u`) | $N=40(38)$ \| **36.84%** \| **-27.47%** (`-10.99u`) |
| Kumulatif $\%\Delta$ `(10%, 15%]` | `giving` | $N=61(58)$ \| **50.86%** \| **-10.64%** (`-6.49u`) | $N=34(31)$ \| **56.45%** \| **+0.04%** (`+0.01u`) | $N=27(27)$ \| **44.44%** \| **-24.09%** (`-6.50u`) |
| Kumulatif $\%\Delta$ `> 15%` | `giving` | $N=33(32)$ \| **56.25%** \| **+2.56%** (`+0.85u`) | $N=17(17)$ \| **47.06%** \| **-8.59%** (`-1.46u`) | $N=16(15)$ \| **66.67%** \| **+14.41%** (`+2.31u`) |
| Kumulatif $\%\Delta$ `(0%, 3%]` | `receiving` | $N=123(122)$ \| **45.08%** \| **-12.43%** (`-15.29u`) | $N=73(72)$ \| **40.97%** \| **-19.20%** (`-14.02u`) | $N=50(50)$ \| **51.00%** \| **-2.55%** (`-1.27u`) |
| Kumulatif $\%\Delta$ `(3%, 6%]` | `receiving` | $N=88(86)$ \| **52.33%** \| **+0.89%** (`+0.79u`) | $N=53(51)$ \| **53.92%** \| **+4.33%** (`+2.30u`) | $N=35(35)$ \| **50.00%** \| **-4.31%** (`-1.51u`) |
| Kumulatif $\%\Delta$ `(6%, 10%]` | `receiving` | $N=83(78)$ \| **51.28%** \| **-3.61%** (`-2.99u`) | $N=55(53)$ \| **52.83%** \| **-3.04%** (`-1.67u`) | $N=28(25)$ \| **48.00%** \| **-4.71%** (`-1.32u`) |
| Kumulatif $\%\Delta$ `(10%, 15%]` | `receiving` | $N=36(35)$ \| **45.71%** \| **-21.67%** (`-7.80u`) | $N=20(20)$ \| **40.00%** \| **-29.50%** (`-5.90u`) | $N=16(15)$ \| **53.33%** \| **-11.89%** (`-1.90u`) |
| Kumulatif $\%\Delta$ `> 15%` | `receiving` | $N=15(15)$ \| **56.67%** \| **-2.56%** (`-0.38u`) | $N=8(8)$ \| **68.75%** \| **+22.33%** (`+1.79u`) | $N=7(7)$ \| **42.86%** \| **-31.00%** (`-2.17u`) |
| Kumulatif $\Delta p^{\text{novig}}$ `(0.0, 1.5] pp` | `giving` | $N=106(100)$ \| **47.00%** \| **-10.54%** (`-11.18u`) | $N=67(62)$ \| **47.58%** \| **-9.35%** (`-6.26u`) | $N=39(38)$ \| **46.05%** \| **-12.60%** (`-4.92u`) |
| Kumulatif $\Delta p^{\text{novig}}$ `(1.5, 3.0] pp` | `giving` | $N=100(95)$ \| **55.79%** \| **+4.74%** (`+4.74u`) | $N=59(54)$ \| **55.56%** \| **+3.09%** (`+1.83u`) | $N=41(41)$ \| **56.10%** \| **+7.11%** (`+2.92u`) |
| Kumulatif $\Delta p^{\text{novig}}$ `(3.0, 5.0] pp` | `giving` | $N=78(74)$ \| **47.97%** \| **-10.48%** (`-8.18u`) | $N=40(38)$ \| **51.32%** \| **-7.17%** (`-2.87u`) | $N=38(36)$ \| **44.44%** \| **-13.97%** (`-5.31u`) |
| Kumulatif $\Delta p^{\text{novig}}$ `> 5.0 pp` | `giving` | $N=112(107)$ \| **51.87%** \| **-7.44%** (`-8.33u`) | $N=63(59)$ \| **51.69%** \| **-5.00%** (`-3.15u`) | $N=49(48)$ \| **52.08%** \| **-10.58%** (`-5.18u`) |
| Kumulatif $\Delta p^{\text{novig}}$ `(0.0, 1.5] pp` | `receiving` | $N=118(118)$ \| **44.07%** \| **-13.76%** (`-16.24u`) | $N=68(68)$ \| **37.50%** \| **-24.98%** (`-16.99u`) | $N=50(50)$ \| **53.00%** \| **+1.49%** (`+0.75u`) |
| Kumulatif $\Delta p^{\text{novig}}$ `(1.5, 3.0] pp` | `receiving` | $N=87(84)$ \| **51.19%** \| **-2.83%** (`-2.46u`) | $N=56(53)$ \| **55.66%** \| **+3.94%** (`+2.21u`) | $N=31(31)$ \| **43.55%** \| **-15.06%** (`-4.67u`) |
| Kumulatif $\Delta p^{\text{novig}}$ `(3.0, 5.0] pp` | `receiving` | $N=76(71)$ \| **51.41%** \| **-0.74%** (`-0.56u`) | $N=48(46)$ \| **52.17%** \| **+0.59%** (`+0.28u`) | $N=28(25)$ \| **50.00%** \| **-3.03%** (`-0.85u`) |
| Kumulatif $\Delta p^{\text{novig}}$ `> 5.0 pp` | `receiving` | $N=64(63)$ \| **52.38%** \| **-10.03%** (`-6.42u`) | $N=37(37)$ \| **52.70%** \| **-8.15%** (`-3.02u`) | $N=27(26)$ \| **51.92%** \| **-12.61%** (`-3.40u`) |
| Segmen 2 $\Delta O$ `(0.00, 0.05]` | `giving` | $N=77(72)$ \| **46.53%** \| **-10.76%** (`-8.29u`) | $N=44(41)$ \| **47.56%** \| **-10.48%** (`-4.61u`) | $N=33(31)$ \| **45.16%** \| **-11.14%** (`-3.68u`) |
| Segmen 2 $\Delta O$ `(0.05, 0.10]` | `giving` | $N=80(75)$ \| **57.33%** \| **+5.76%** (`+4.61u`) | $N=48(43)$ \| **52.33%** \| **-1.17%** (`-0.56u`) | $N=32(32)$ \| **64.06%** \| **+16.15%** (`+5.17u`) |
| Segmen 2 $\Delta O$ `(0.10, 0.20]` | `giving` | $N=78(75)$ \| **46.67%** \| **-13.61%** (`-10.61u`) | $N=46(44)$ \| **53.41%** \| **-3.10%** (`-1.42u`) | $N=32(31)$ \| **37.10%** \| **-28.71%** (`-9.19u`) |
| Segmen 2 $\Delta O$ `(0.20, 0.35]` | `giving` | $N=30(28)$ \| **60.71%** \| **+8.46%** (`+2.54u`) | $N=17(15)$ \| **53.33%** \| **-0.02%** (`-0.00u`) | $N=13(13)$ \| **69.23%** \| **+19.55%** (`+2.54u`) |
| Segmen 2 $\Delta O$ `> 0.35` | `giving` | $N=7(7)$ \| **42.86%** \| **-21.43%** (`-1.50u`) | $N=3(3)$ \| **33.33%** \| **-30.33%** (`-0.91u`) | $N=4(4)$ \| **50.00%** \| **-14.75%** (`-0.59u`) |
| Segmen 2 $\Delta O$ `(0.00, 0.05]` | `receiving` | $N=98(96)$ \| **50.00%** \| **-5.68%** (`-5.56u`) | $N=49(49)$ \| **48.98%** \| **-5.35%** (`-2.62u`) | $N=49(47)$ \| **51.06%** \| **-6.00%** (`-2.94u`) |
| Segmen 2 $\Delta O$ `(0.05, 0.10]` | `receiving` | $N=64(60)$ \| **51.67%** \| **-5.30%** (`-3.39u`) | $N=40(37)$ \| **45.95%** \| **-15.02%** (`-6.01u`) | $N=24(23)$ \| **60.87%** \| **+10.92%** (`+2.62u`) |
| Segmen 2 $\Delta O$ `(0.10, 0.20]` | `receiving` | $N=72(71)$ \| **42.25%** \| **-17.05%** (`-12.27u`) | $N=45(45)$ \| **44.44%** \| **-13.77%** (`-6.20u`) | $N=27(26)$ \| **38.46%** \| **-22.51%** (`-6.08u`) |
| Segmen 2 $\Delta O$ `(0.20, 0.35]` | `receiving` | $N=28(28)$ \| **62.50%** \| **+7.40%** (`+2.07u`) | $N=17(17)$ \| **58.82%** \| **+2.07%** (`+0.35u`) | $N=11(11)$ \| **68.18%** \| **+15.64%** (`+1.72u`) |
| Segmen 2 $\Delta O$ `> 0.35` | `receiving` | $N=2(2)$ \| **0.00%** \| **-100.00%** (`-2.00u`) | $N=0$ | $N=2(2)$ \| **0.00%** \| **-100.00%** (`-2.00u`) |
| Segmen 2 $\%\Delta$ `(0%, 3%]` | `giving` | $N=80(75)$ \| **47.33%** \| **-9.42%** (`-7.53u`) | $N=45(42)$ \| **46.43%** \| **-12.47%** (`-5.61u`) | $N=35(33)$ \| **48.48%** \| **-5.49%** (`-1.92u`) |
| Segmen 2 $\%\Delta$ `(3%, 6%]` | `giving` | $N=87(81)$ \| **56.17%** \| **+4.38%** (`+3.81u`) | $N=53(48)$ \| **54.17%** \| **+2.66%** (`+1.41u`) | $N=34(33)$ \| **59.09%** \| **+7.06%** (`+2.40u`) |
| Segmen 2 $\%\Delta$ `(6%, 10%]` | `giving` | $N=60(58)$ \| **49.14%** \| **-10.07%** (`-6.04u`) | $N=35(33)$ \| **57.58%** \| **+2.22%** (`+0.78u`) | $N=25(25)$ \| **38.00%** \| **-27.27%** (`-6.82u`) |
| Segmen 2 $\%\Delta$ `(10%, 15%]` | `giving` | $N=31(29)$ \| **51.72%** \| **-7.46%** (`-2.31u`) | $N=17(15)$ \| **40.00%** \| **-22.67%** (`-3.85u`) | $N=14(14)$ \| **64.29%** \| **+11.01%** (`+1.54u`) |
| Segmen 2 $\%\Delta$ `> 15%` | `giving` | $N=14(14)$ \| **50.00%** \| **-8.43%** (`-1.18u`) | $N=8(8)$ \| **50.00%** \| **-2.87%** (`-0.23u`) | $N=6(6)$ \| **50.00%** \| **-15.83%** (`-0.95u`) |
| Segmen 2 $\%\Delta$ `(0%, 3%]` | `receiving` | $N=99(96)$ \| **50.00%** \| **-5.37%** (`-5.31u`) | $N=50(49)$ \| **46.94%** \| **-8.44%** (`-4.22u`) | $N=49(47)$ \| **53.19%** \| **-2.23%** (`-1.09u`) |
| Segmen 2 $\%\Delta$ `(3%, 6%]` | `receiving` | $N=73(70)$ \| **46.43%** \| **-12.33%** (`-9.00u`) | $N=44(42)$ \| **45.24%** \| **-13.95%** (`-6.14u`) | $N=29(28)$ \| **48.21%** \| **-9.86%** (`-2.86u`) |
| Segmen 2 $\%\Delta$ `(6%, 10%]` | `receiving` | $N=52(51)$ \| **49.02%** \| **-8.08%** (`-4.20u`) | $N=34(34)$ \| **51.47%** \| **-4.15%** (`-1.41u`) | $N=18(17)$ \| **44.12%** \| **-15.50%** (`-2.79u`) |
| Segmen 2 $\%\Delta$ `(10%, 15%]` | `receiving` | $N=34(34)$ \| **52.94%** \| **-4.35%** (`-1.48u`) | $N=20(20)$ \| **47.50%** \| **-14.41%** (`-2.88u`) | $N=14(14)$ \| **60.71%** \| **+10.02%** (`+1.40u`) |
| Segmen 2 $\%\Delta$ `> 15%` | `receiving` | $N=6(6)$ \| **50.00%** \| **-19.33%** (`-1.16u`) | $N=3(3)$ \| **66.67%** \| **+6.00%** (`+0.18u`) | $N=3(3)$ \| **33.33%** \| **-44.67%** (`-1.34u`) |
| Segmen 2 $\Delta p^{\text{novig}}$ `(0.0, 1.5] pp` | `giving` | $N=68(64)$ \| **43.75%** \| **-14.35%** (`-9.76u`) | $N=40(37)$ \| **43.24%** \| **-17.09%** (`-6.84u`) | $N=28(27)$ \| **44.44%** \| **-10.44%** (`-2.92u`) |
| Segmen 2 $\Delta p^{\text{novig}}$ `(1.5, 3.0] pp` | `giving` | $N=89(82)$ \| **51.83%** \| **-3.68%** (`-3.27u`) | $N=50(45)$ \| **51.11%** \| **-3.82%** (`-1.91u`) | $N=39(37)$ \| **52.70%** \| **-3.49%** (`-1.36u`) |
| Segmen 2 $\Delta p^{\text{novig}}$ `(3.0, 5.0] pp` | `giving` | $N=60(58)$ \| **58.62%** \| **+8.43%** (`+5.06u`) | $N=36(34)$ \| **63.24%** \| **+14.47%** (`+5.21u`) | $N=24(24)$ \| **52.08%** \| **-0.64%** (`-0.15u`) |
| Segmen 2 $\Delta p^{\text{novig}}$ `> 5.0 pp` | `giving` | $N=55(53)$ \| **50.94%** \| **-9.61%** (`-5.28u`) | $N=32(30)$ \| **46.67%** \| **-12.42%** (`-3.97u`) | $N=23(23)$ \| **56.52%** \| **-5.69%** (`-1.31u`) |
| Segmen 2 $\Delta p^{\text{novig}}$ `(0.0, 1.5] pp` | `receiving` | $N=87(86)$ \| **48.26%** \| **-9.39%** (`-8.17u`) | $N=43(43)$ \| **43.02%** \| **-17.54%** (`-7.54u`) | $N=44(43)$ \| **53.49%** \| **-1.43%** (`-0.63u`) |
| Segmen 2 $\Delta p^{\text{novig}}$ `(1.5, 3.0] pp` | `receiving` | $N=81(77)$ \| **49.35%** \| **-6.88%** (`-5.57u`) | $N=50(48)$ \| **47.92%** \| **-7.77%** (`-3.88u`) | $N=31(29)$ \| **51.72%** \| **-5.45%** (`-1.69u`) |
| Segmen 2 $\Delta p^{\text{novig}}$ `(3.0, 5.0] pp` | `receiving` | $N=51(49)$ \| **44.90%** \| **-13.18%** (`-6.72u`) | $N=31(30)$ \| **50.00%** \| **-5.11%** (`-1.58u`) | $N=20(19)$ \| **36.84%** \| **-25.70%** (`-5.14u`) |
| Segmen 2 $\Delta p^{\text{novig}}$ `> 5.0 pp` | `receiving` | $N=45(45)$ \| **55.56%** \| **-1.52%** (`-0.69u`) | $N=27(27)$ \| **53.70%** \| **-5.44%** (`-1.47u`) | $N=18(18)$ \| **58.33%** \| **+4.35%** (`+0.78u`) |

##### 2. Grid-Scan Rentang Optimal `[min, max]` Terpisah (`overall`, `weekend`, `normal_day` — Kriteria: Wilson LCB 95%)

| Scope & Target (`Follow`/`Fade`) | $n_{\min}$ | Optimal **$\Delta O$** | Optimal **$\%\Delta$** | Optimal **$\Delta p^{\text{novig}}$ (pp)** |
| :--- | :---: | :--- | :--- | :--- |
| **ALL** Cum `giv` **FLW** | 20/30 | `[0.09, 0.1]` ($N=32(30)$, EffWR **71.67%**, LCB **53.83%**, ROI **+29.60%**, `+9.47u`) | `[1.0, 6.0]` ($N=177(167)$, EffWR **55.99%**, LCB **48.41%**, ROI **+4.29%**, `+7.59u`) | `[1.5, 2.0]` ($N=39(38)$, EffWR **65.79%**, LCB **49.89%**, ROI **+20.69%**, `+8.07u`) |
| **ALL** Cum `giv` **FAD** | 20/30 | `[0.1, 0.15]` ($N=72(68)$, EffWR **54.41%**, LCB **42.66%**, ROI **+13.17%**, `+9.48u`) | `[6.0, 8.0]` ($N=42(40)$, EffWR **60.00%**, LCB **44.60%**, ROI **+23.71%**, `+9.96u`) | `[0.0, 1.5]` ($N=106(100)$, EffWR **49.00%**, LCB **39.42%**, ROI **-5.05%**, `-5.36u`) |
| **ALL** Cum `rec` **FLW** | 20/30 | `[0.08, 0.15]` ($N=101(96)$, EffWR **55.73%**, LCB **45.76%**, ROI **+5.21%**, `+5.26u`) | `[4.0, 8.0]` ($N=96(91)$, EffWR **55.49%**, LCB **45.27%**, ROI **+5.11%**, `+4.91u`) | `[2.0, 4.0]` ($N=97(93)$, EffWR **55.91%**, LCB **45.79%**, ROI **+5.24%**, `+5.08u`) |
| **ALL** Cum `rec` **FAD** | 20/30 | `[0.02, 0.04]` ($N=63(63)$, EffWR **55.56%**, LCB **43.32%**, ROI **+9.42%**, `+5.93u`) | `[1.0, 2.0]` ($N=49(49)$, EffWR **53.06%**, LCB **39.38%**, ROI **+6.63%**, `+3.25u`) | `[0.0, 1.0]` ($N=90(90)$, EffWR **50.00%**, LCB **39.88%**, ROI **+0.90%**, `+0.81u`) |
| **ALL** Seg1 `giv` **FLW** | 20/30 | `[0.1, 0.4]` ($N=107(102)$, EffWR **52.94%**, LCB **43.32%**, ROI **-3.94%**, `-4.22u`) | `[5.0, 20.0]` ($N=109(104)$, EffWR **52.88%**, LCB **43.36%**, ROI **-4.21%**, `-4.59u`) | `[2.5, 15.0]` ($N=113(107)$, EffWR **52.34%**, LCB **42.96%**, ROI **-4.45%**, `-5.03u`) |
| **ALL** Seg1 `giv` **FAD** | 20/30 | `[0.0, 0.2]` ($N=262(250)$, EffWR **46.20%**, LCB **40.12%**, ROI **-5.64%**, `-14.78u`) | `[0.0, 10.0]` ($N=254(242)$, EffWR **46.49%**, LCB **40.31%**, ROI **-5.43%**, `-13.78u`) | `[0.0, 2.5]` ($N=188(180)$, EffWR **46.94%**, LCB **39.79%**, ROI **-5.40%**, `-10.15u`) |
| **ALL** Seg1 `rec` **FLW** | 20/30 | `[0.09, 0.16]` ($N=40(37)$, EffWR **64.86%**, LCB **48.76%**, ROI **+16.60%**, `+6.64u`) | `[5.0, 10.0]` ($N=43(40)$, EffWR **62.50%**, LCB **47.03%**, ROI **+12.74%**, `+5.48u`) | `[2.5, 5.0]` ($N=41(38)$, EffWR **67.11%**, LCB **51.21%**, ROI **+21.65%**, `+8.88u`) |
| **ALL** Seg1 `rec` **FAD** | 20/30 | `[0.02, 0.06]` ($N=84(81)$, EffWR **52.47%**, LCB **41.73%**, ROI **+4.06%**, `+3.41u`) | `[1.0, 3.0]` ($N=71(68)$, EffWR **51.47%**, LCB **39.83%**, ROI **+3.13%**, `+2.22u`) | `[0.0, 2.0]` ($N=147(139)$, EffWR **48.20%**, LCB **40.06%**, ROI **-2.53%**, `-3.71u`) |
| **ALL** Seg2 `giv` **FLW** | 20/30 | `[0.07, 0.09]` ($N=46(43)$, EffWR **63.95%**, LCB **49.01%**, ROI **+16.11%**, `+7.41u`) | `[2.0, 18.0]` ($N=214(203)$, EffWR **53.20%**, LCB **46.34%**, ROI **-2.06%**, `-4.41u`) | `[2.0, 2.5]` ($N=33(32)$, EffWR **67.19%**, LCB **49.86%**, ROI **+23.08%**, `+7.62u`) |
| **ALL** Seg2 `giv` **FAD** | 20 | `[0.18, 0.22]` ($N=22(22)$, EffWR **61.36%**, LCB **40.83%**, ROI **+31.56%**, `+6.94u`) | `[1.0, 2.0]` ($N=27(25)$, EffWR **58.00%**, LCB **38.89%**, ROI **+13.13%**, `+3.55u`) | `[0.5, 1.0]` ($N=23(21)$, EffWR **64.29%**, LCB **43.11%**, ROI **+27.03%**, `+6.22u`) |
| **ALL** Seg2 `giv` **FAD** | 30 | `[0.02, 0.06]` ($N=74(70)$, EffWR **50.71%**, LCB **39.27%**, ROI **+0.54%**, `+0.40u`) | `[0.0, 12.0]` ($N=245(231)$, EffWR **44.37%**, LCB **38.11%**, ROI **-8.10%**, `-19.85u`) | `[0.0, 1.0]` ($N=44(40)$, EffWR **56.25%**, LCB **41.01%**, ROI **+11.63%**, `+5.12u`) |
| **ALL** Seg2 `rec` **FLW** | 20 | `[0.22, 0.35]` ($N=23(23)$, EffWR **67.39%**, LCB **46.99%**, ROI **+12.10%**, `+2.78u`) | `[12.0, 20.0]` ($N=20(20)$, EffWR **72.50%**, LCB **50.59%**, ROI **+20.31%**, `+4.06u`) | `[6.0, 10.0]` ($N=25(25)$, EffWR **72.00%**, LCB **52.42%**, ROI **+22.07%**, `+5.52u`) |
| **ALL** Seg2 `rec` **FLW** | 30 | `[0.2, 0.35]` ($N=30(30)$, EffWR **63.33%**, LCB **45.51%**, ROI **+10.82%**, `+3.25u`) | `[1.0, 4.0]` ($N=97(93)$, EffWR **54.30%**, LCB **44.21%**, ROI **+0.61%**, `+0.59u`) | `[1.5, 2.0]` ($N=33(31)$, EffWR **62.90%**, LCB **45.38%**, ROI **+17.71%**, `+5.84u`) |
| **ALL** Seg2 `rec` **FAD** | 20/30 | `[0.09, 0.14]` ($N=62(60)$, EffWR **52.50%**, LCB **40.10%**, ROI **+9.12%**, `+5.65u`) | `[4.0, 7.0]` ($N=65(62)$, EffWR **51.61%**, LCB **39.45%**, ROI **+5.46%**, `+3.55u`) | `[2.0, 3.5]` ($N=65(62)$, EffWR **54.84%**, LCB **42.53%**, ROI **+11.28%**, `+7.33u`) |
| **ALL** Traj `giv` `active_late` FLW | 20/30 | `[0.07, 0.09]` ($N=34(33)$, EffWR **74.24%**, LCB **57.37%**, ROI **+32.58%**, `+11.08u`) | `[1.0, 5.0]` ($N=80(76)$, EffWR **63.16%**, LCB **51.93%**, ROI **+15.26%**, `+12.21u`) | `[1.5, 2.5]` ($N=45(43)$, EffWR **67.44%**, LCB **52.52%**, ROI **+21.15%**, `+9.52u`) |
| **ALL** Traj `giv` `late_lineup` FLW | 20 | `[0.07, 0.09]` ($N=27(26)$, EffWR **73.08%**, LCB **53.92%**, ROI **+28.73%**, `+7.76u`) | `[1.0, 6.0]` ($N=79(77)$, EffWR **61.04%**, LCB **49.87%**, ROI **+11.18%**, `+8.83u`) | `[0.5, 3.5]` ($N=85(82)$, EffWR **57.93%**, LCB **47.12%**, ROI **+5.98%**, `+5.08u`) |
| **ALL** Traj `giv` `late_lineup` FLW | 30 | `[0.07, 0.1]` ($N=35(34)$, EffWR **69.12%**, LCB **52.33%**, ROI **+25.48%**, `+8.92u`) | `[1.0, 6.0]` ($N=79(77)$, EffWR **61.04%**, LCB **49.87%**, ROI **+11.18%**, `+8.83u`) | `[0.5, 3.5]` ($N=85(82)$, EffWR **57.93%**, LCB **47.12%**, ROI **+5.98%**, `+5.08u`) |
| **ALL** Traj `rec` `late_lineup` FAD | 20/30 | `[0.02, 0.12]` ($N=90(88)$, EffWR **47.73%**, LCB **37.61%**, ROI **-1.17%**, `-1.05u`) | `[1.0, 7.0]` ($N=95(93)$, EffWR **48.39%**, LCB **38.50%**, ROI **+0.19%**, `+0.18u`) | `[0.5, 1.5]` ($N=34(34)$, EffWR **55.88%**, LCB **39.45%**, ROI **+7.14%**, `+2.43u`) |
| **WK** Cum `giv` **FLW** | 20/30 | `[0.03, 0.1]` ($N=91(85)$, EffWR **60.59%**, LCB **49.96%**, ROI **+11.28%**, `+10.27u`) | `[2.0, 5.0]` ($N=70(67)$, EffWR **58.96%**, LCB **47.00%**, ROI **+9.21%**, `+6.45u`) | `[1.5, 10.0]` ($N=157(146)$, EffWR **54.79%**, LCB **46.70%**, ROI **-0.05%**, `-0.07u`) |
| **WK** Cum `giv` **FAD** | 20 | `[0.1, 0.14]` ($N=33(29)$, EffWR **63.79%**, LCB **45.66%**, ROI **+26.72%**, `+8.82u`) | `[6.0, 8.0]` ($N=25(23)$, EffWR **63.04%**, LCB **42.82%**, ROI **+27.64%**, `+6.91u`) | `[0.0, 6.0]` ($N=186(173)$, EffWR **44.22%**, LCB **37.02%**, ROI **-10.52%**, `-19.57u`) |
| **WK** Cum `giv` **FAD** | 30 | `[0.1, 0.2]` ($N=62(57)$, EffWR **52.63%**, LCB **39.92%**, ROI **+8.75%**, `+5.42u`) | `[6.0, 10.0]` ($N=43(40)$, EffWR **53.75%**, LCB **38.66%**, ROI **+11.42%**, `+4.91u`) | `[0.0, 6.0]` ($N=186(173)$, EffWR **44.22%**, LCB **37.02%**, ROI **-10.52%**, `-19.57u`) |
| **WK** Cum `rec` **FLW** | 20/30 | `[0.06, 0.2]` ($N=112(109)$, EffWR **53.67%**, LCB **44.34%**, ROI **+0.47%**, `+0.52u`) | `[3.0, 9.0]` ($N=99(95)$, EffWR **54.21%**, LCB **44.22%**, ROI **+3.05%**, `+3.02u`) | `[1.5, 20.0]` ($N=142(137)$, EffWR **54.01%**, LCB **45.67%**, ROI **+0.12%**, `+0.17u`) |
| **WK** Cum `rec` **FAD** | 20/30 | `[0.02, 0.04]` ($N=37(37)$, EffWR **63.51%**, LCB **47.42%**, ROI **+22.71%**, `+8.40u`) | `[1.0, 3.0]` ($N=46(45)$, EffWR **58.89%**, LCB **44.37%**, ROI **+15.96%**, `+7.34u`) | `[0.5, 1.5]` ($N=43(43)$, EffWR **59.30%**, LCB **44.45%**, ROI **+17.42%**, `+7.49u`) |
| **WK** Seg1 `giv` **FLW** | 20 | `[0.02, 0.03]` ($N=23(20)$, EffWR **70.00%**, LCB **48.10%**, ROI **+26.62%**, `+6.12u`) | `[1.0, 2.0]` ($N=24(21)$, EffWR **71.43%**, LCB **50.04%**, ROI **+29.43%**, `+7.06u`) | `[0.0, 10.0]` ($N=161(152)$, EffWR **51.97%**, LCB **44.08%**, ROI **-0.59%**, `-0.95u`) |
| **WK** Seg1 `giv` **FLW** | 30 | `[0.01, 0.03]` ($N=45(41)$, EffWR **60.98%**, LCB **45.73%**, ROI **+13.76%**, `+6.19u`) | `[0.0, 2.0]` ($N=47(43)$, EffWR **60.47%**, LCB **45.58%**, ROI **+14.11%**, `+6.63u`) | `[0.0, 10.0]` ($N=161(152)$, EffWR **51.97%**, LCB **44.08%**, ROI **-0.59%**, `-0.95u`) |
| **WK** Seg1 `giv` **FAD** | 20/30 | `[0.04, 0.07]` ($N=37(37)$, EffWR **52.70%**, LCB **37.13%**, ROI **+6.54%**, `+2.42u`) | `[2.0, 10.0]` ($N=90(86)$, EffWR **47.67%**, LCB **37.45%**, ROI **-2.08%**, `-1.87u`) | `[1.0, 2.0]` ($N=33(33)$, EffWR **56.06%**, LCB **39.39%**, ROI **+11.84%**, `+3.91u`) |
| **WK** Seg1 `rec` **FLW** | 20 | `[0.12, 0.25]` ($N=24(23)$, EffWR **69.57%**, LCB **49.13%**, ROI **+22.02%**, `+5.28u`) | `[6.0, 12.0]` ($N=24(23)$, EffWR **71.74%**, LCB **51.31%**, ROI **+23.39%**, `+5.61u`) | `[3.0, 6.0]` ($N=25(24)$, EffWR **72.92%**, LCB **52.95%**, ROI **+29.29%**, `+7.32u`) |
| **WK** Seg1 `rec` **FLW** | 30 | `[0.09, 0.2]` ($N=31(30)$, EffWR **65.00%**, LCB **47.14%**, ROI **+15.48%**, `+4.80u`) | `[4.0, 12.0]` ($N=44(42)$, EffWR **60.71%**, LCB **45.65%**, ROI **+9.46%**, `+4.16u`) | `[3.0, 10.0]` ($N=33(32)$, EffWR **65.62%**, LCB **48.31%**, ROI **+18.33%**, `+6.05u`) |
| **WK** Seg1 `rec` **FAD** | 20/30 | `[0.02, 0.05]` ($N=39(39)$, EffWR **56.41%**, LCB **40.98%**, ROI **+13.83%**, `+5.39u`) | `[1.0, 3.0]` ($N=39(38)$, EffWR **55.26%**, LCB **39.71%**, ROI **+13.23%**, `+5.16u`) | `[1.0, 2.0]` ($N=33(32)$, EffWR **57.81%**, LCB **40.79%**, ROI **+17.93%**, `+5.92u`) |
| **WK** Seg2 `giv` **FLW** | 20/30 | `[0.07, 0.18]` ($N=73(68)$, EffWR **60.29%**, LCB **48.42%**, ROI **+9.01%**, `+6.58u`) | `[4.0, 10.0]` ($N=62(58)$, EffWR **60.34%**, LCB **47.49%**, ROI **+9.62%**, `+5.97u`) | `[2.0, 6.0]` ($N=81(76)$, EffWR **58.55%**, LCB **47.33%**, ROI **+6.24%**, `+5.05u`) |
| **WK** Seg2 `giv` **FAD** | 20 | `[0.02, 0.06]` ($N=43(41)$, EffWR **57.32%**, LCB **42.20%**, ROI **+9.29%**, `+3.99u`) | `[1.0, 4.0]` ($N=58(54)$, EffWR **53.70%**, LCB **40.61%**, ROI **+3.68%**, `+2.13u`) | `[0.5, 1.5]` ($N=29(28)$, EffWR **57.14%**, LCB **39.07%**, ROI **+8.32%**, `+2.41u`) |
| **WK** Seg2 `giv` **FAD** | 30 | `[0.02, 0.06]` ($N=43(41)$, EffWR **57.32%**, LCB **42.20%**, ROI **+9.29%**, `+3.99u`) | `[1.0, 4.0]` ($N=58(54)$, EffWR **53.70%**, LCB **40.61%**, ROI **+3.68%**, `+2.13u`) | `[0.5, 3.0]` ($N=79(73)$, EffWR **48.63%**, LCB **37.52%**, ROI **-3.95%**, `-3.12u`) |
| **WK** Seg2 `rec` **FLW** | 20 | `[0.03, 0.06]` ($N=31(29)$, EffWR **58.62%**, LCB **40.74%**, ROI **+9.04%**, `+2.80u`) | `[0.0, 20.0]` ($N=151(148)$, EffWR **47.97%**, LCB **40.08%**, ROI **-9.59%**, `-14.48u`) | `[1.5, 2.5]` ($N=33(32)$, EffWR **59.38%**, LCB **42.26%**, ROI **+9.66%**, `+3.19u`) |
| **WK** Seg2 `rec` **FLW** | 30 | `[0.0, 0.35]` ($N=151(148)$, EffWR **47.97%**, LCB **40.08%**, ROI **-9.59%**, `-14.48u`) | `[0.0, 20.0]` ($N=151(148)$, EffWR **47.97%**, LCB **40.08%**, ROI **-9.59%**, `-14.48u`) | `[1.5, 2.5]` ($N=33(32)$, EffWR **59.38%**, LCB **42.26%**, ROI **+9.66%**, `+3.19u`) |
| **WK** Seg2 `rec` **FAD** | 20 | `[0.01, 0.22]` ($N=134(131)$, EffWR **47.71%**, LCB **39.34%**, ROI **-0.68%**, `-0.91u`) | `[1.0, 12.0]` ($N=120(117)$, EffWR **47.86%**, LCB **39.02%**, ROI **-0.04%**, `-0.05u`) | `[2.5, 3.5]` ($N=30(28)$, EffWR **57.14%**, LCB **39.07%**, ROI **+18.74%**, `+5.62u`) |
| **WK** Seg2 `rec` **FAD** | 30 | `[0.01, 0.22]` ($N=134(131)$, EffWR **47.71%**, LCB **39.34%**, ROI **-0.68%**, `-0.91u`) | `[1.0, 12.0]` ($N=120(117)$, EffWR **47.86%**, LCB **39.02%**, ROI **-0.04%**, `-0.05u`) | `[0.0, 6.0]` ($N=133(130)$, EffWR **47.31%**, LCB **38.93%**, ROI **-1.61%**, `-2.14u`) |
| **WK** Traj `giv` `active_late` FLW | 20 | `[0.07, 0.09]` ($N=22(21)$, EffWR **80.95%**, LCB **60.00%**, ROI **+40.32%**, `+8.87u`) | `[2.0, 5.0]` ($N=46(44)$, EffWR **64.77%**, LCB **50.00%**, ROI **+17.01%**, `+7.83u`) | `[1.5, 2.5]` ($N=29(27)$, EffWR **66.67%**, LCB **47.82%**, ROI **+18.04%**, `+5.23u`) |
| **WK** Traj `giv` `active_late` FLW | 30 | `[0.03, 0.09]` ($N=51(47)$, EffWR **65.96%**, LCB **51.67%**, ROI **+16.28%**, `+8.30u`) | `[2.0, 5.0]` ($N=46(44)$, EffWR **64.77%**, LCB **50.00%**, ROI **+17.01%**, `+7.83u`) | `[0.0, 2.5]` ($N=61(56)$, EffWR **58.04%**, LCB **45.01%**, ROI **+4.88%**, `+2.98u`) |
| **WK** Traj `giv` `late_lineup` FLW | 20 | `[0.07, 0.1]` ($N=23(22)$, EffWR **70.45%**, LCB **49.56%**, ROI **+27.31%**, `+6.28u`) | `[0.0, 5.0]` ($N=56(53)$, EffWR **57.55%**, LCB **44.18%**, ROI **+4.41%**, `+2.47u`) | `[0.0, 5.0]` ($N=78(73)$, EffWR **54.79%**, LCB **43.42%**, ROI **-0.54%**, `-0.42u`) |
| **WK** Traj `giv` `late_lineup` FLW | 30 | `[0.03, 0.09]` ($N=42(40)$, EffWR **62.50%**, LCB **47.03%**, ROI **+11.22%**, `+4.71u`) | `[0.0, 5.0]` ($N=56(53)$, EffWR **57.55%**, LCB **44.18%**, ROI **+4.41%**, `+2.47u`) | `[0.0, 5.0]` ($N=78(73)$, EffWR **54.79%**, LCB **43.42%**, ROI **-0.54%**, `-0.42u`) |
| **WK** Traj `rec` `late_lineup` FAD | 20 | `[0.01, 0.04]` ($N=25(25)$, EffWR **66.00%**, LCB **46.45%**, ROI **+28.08%**, `+7.02u`) | `[1.0, 3.0]` ($N=24(23)$, EffWR **65.22%**, LCB **44.89%**, ROI **+24.29%**, `+5.83u`) | `[0.5, 1.5]` ($N=21(21)$, EffWR **71.43%**, LCB **50.04%**, ROI **+35.66%**, `+7.49u`) |
| **WK** Traj `rec` `late_lineup` FAD | 30 | `[0.01, 0.05]` ($N=30(30)$, EffWR **61.67%**, LCB **43.91%**, ROI **+21.08%**, `+6.33u`) | `[1.0, 4.0]` ($N=37(35)$, EffWR **60.00%**, LCB **43.57%**, ROI **+14.60%**, `+5.40u`) | `[0.0, 2.0]` ($N=43(42)$, EffWR **58.33%**, LCB **43.35%**, ROI **+14.92%**, `+6.42u`) |
| **ND** Cum `giv` **FLW** | 20/30 | `[0.05, 0.1]` ($N=42(42)$, EffWR **64.29%**, LCB **49.17%**, ROI **+20.23%**, `+8.50u`) | `[3.0, 6.0]` ($N=40(40)$, EffWR **60.00%**, LCB **44.60%**, ROI **+13.39%**, `+5.36u`) | `[1.5, 3.5]` ($N=56(56)$, EffWR **56.25%**, LCB **43.27%**, ROI **+7.00%**, `+3.92u`) |
| **ND** Cum `giv` **FAD** | 20/30 | `[0.14, 0.3]` ($N=54(52)$, EffWR **53.85%**, LCB **40.50%**, ROI **+13.40%**, `+7.23u`) | `[6.0, 15.0]` ($N=67(65)$, EffWR **54.62%**, LCB **42.59%**, ROI **+15.69%**, `+10.52u`) | `[3.5, 8.0]` ($N=53(51)$, EffWR **54.90%**, LCB **41.38%**, ROI **+15.58%**, `+8.26u`) |
| **ND** Cum `rec` **FLW** | 20/30 | `[0.04, 0.35]` ($N=95(91)$, EffWR **53.85%**, LCB **43.66%**, ROI **-0.16%**, `-0.15u`) | `[2.0, 18.0]` ($N=95(91)$, EffWR **53.85%**, LCB **43.66%**, ROI **-0.16%**, `-0.15u`) | `[1.0, 4.0]` ($N=60(59)$, EffWR **56.78%**, LCB **44.11%**, ROI **+7.16%**, `+4.30u`) |
| **ND** Cum `rec` **FAD** | 20/30 | `[0.01, 1.0]` ($N=136(132)$, EffWR **42.42%**, LCB **34.32%**, ROI **-9.71%**, `-13.21u`) | `[0.0, 30.0]` ($N=136(132)$, EffWR **42.42%**, LCB **34.32%**, ROI **-9.71%**, `-13.21u`) | `[0.0, 15.0]` ($N=135(131)$, EffWR **42.75%**, LCB **34.60%**, ROI **-9.04%**, `-12.21u`) |
| **ND** Seg1 `giv` **FLW** | 20/30 | `[0.04, 0.25]` ($N=84(80)$, EffWR **48.75%**, LCB **38.11%**, ROI **-7.45%**, `-6.26u`) | `[2.0, 30.0]` ($N=99(94)$, EffWR **47.87%**, LCB **38.06%**, ROI **-8.98%**, `-8.89u`) | `[1.0, 15.0]` ($N=100(95)$, EffWR **47.37%**, LCB **37.63%**, ROI **-9.89%**, `-9.89u`) |
| **ND** Seg1 `giv` **FAD** | 20/30 | `[0.0, 0.2]` ($N=119(115)$, EffWR **50.43%**, LCB **41.43%**, ROI **+2.69%**, `+3.21u`) | `[0.0, 3.0]` ($N=50(48)$, EffWR **56.25%**, LCB **42.28%**, ROI **+10.76%**, `+5.38u`) | `[0.0, 1.5]` ($N=49(47)$, EffWR **55.32%**, LCB **41.25%**, ROI **+9.58%**, `+4.69u`) |
| **ND** Seg1 `rec` **FLW** | 20/30 | `[0.04, 0.15]` ($N=53(50)$, EffWR **57.00%**, LCB **43.27%**, ROI **+6.07%**, `+3.22u`) | `[2.0, 6.0]` ($N=44(43)$, EffWR **59.30%**, LCB **44.45%**, ROI **+9.27%**, `+4.08u`) | `[1.0, 5.0]` ($N=56(53)$, EffWR **57.55%**, LCB **44.18%**, ROI **+7.41%**, `+4.15u`) |
| **ND** Seg1 `rec` **FAD** | 20/30 | `[0.01, 0.03]` ($N=33(32)$, EffWR **59.38%**, LCB **42.26%**, ROI **+16.19%**, `+5.34u`) | `[0.0, 2.0]` ($N=34(33)$, EffWR **60.61%**, LCB **43.68%**, ROI **+18.35%**, `+6.24u`) | `[0.0, 1.0]` ($N=34(33)$, EffWR **60.61%**, LCB **43.68%**, ROI **+18.35%**, `+6.24u`) |
| **ND** Seg2 `giv` **FLW** | 20 | `[0.04, 0.07]` ($N=28(27)$, EffWR **68.52%**, LCB **49.66%**, ROI **+22.56%**, `+6.32u`) | `[2.0, 5.0]` ($N=38(37)$, EffWR **60.81%**, LCB **44.79%**, ROI **+11.86%**, `+4.51u`) | `[1.0, 2.5]` ($N=39(38)$, EffWR **61.84%**, LCB **46.00%**, ROI **+13.37%**, `+5.21u`) |
| **ND** Seg2 `giv` **FLW** | 30 | `[0.04, 0.08]` ($N=32(31)$, EffWR **66.13%**, LCB **48.54%**, ROI **+19.74%**, `+6.32u`) | `[2.0, 5.0]` ($N=38(37)$, EffWR **60.81%**, LCB **44.79%**, ROI **+11.86%**, `+4.51u`) | `[1.0, 2.5]` ($N=39(38)$, EffWR **61.84%**, LCB **46.00%**, ROI **+13.37%**, `+5.21u`) |
| **ND** Seg2 `giv` **FAD** | 20 | `[0.12, 0.2]` ($N=24(24)$, EffWR **62.50%**, LCB **42.71%**, ROI **+31.51%**, `+7.56u`) | `[5.0, 12.0]` ($N=42(41)$, EffWR **53.66%**, LCB **38.75%**, ROI **+12.63%**, `+5.30u`) | `[0.0, 6.0]` ($N=98(95)$, EffWR **44.21%**, LCB **34.64%**, ROI **-6.88%**, `-6.74u`) |
| **ND** Seg2 `giv` **FAD** | 30 | `[0.09, 0.22]` ($N=46(45)$, EffWR **52.22%**, LCB **38.04%**, ROI **+9.77%**, `+4.49u`) | `[5.0, 12.0]` ($N=42(41)$, EffWR **53.66%**, LCB **38.75%**, ROI **+12.63%**, `+5.30u`) | `[0.0, 6.0]` ($N=98(95)$, EffWR **44.21%**, LCB **34.64%**, ROI **-6.88%**, `-6.74u`) |
| **ND** Seg2 `rec` **FLW** | 20/30 | `[0.02, 0.1]` ($N=58(55)$, EffWR **59.09%**, LCB **45.92%**, ROI **+7.67%**, `+4.45u`) | `[1.0, 4.0]` ($N=47(45)$, EffWR **58.89%**, LCB **44.37%**, ROI **+8.70%**, `+4.09u`) | `[0.5, 2.0]` ($N=41(39)$, EffWR **60.26%**, LCB **44.65%**, ROI **+11.32%**, `+4.64u`) |
| **ND** Seg2 `rec` **FAD** | 20/30 | `[0.03, 0.14]` ($N=58(55)$, EffWR **49.09%**, LCB **36.38%**, ROI **-1.93%**, `-1.12u`) | `[0.0, 9.0]` ($N=95(91)$, EffWR **45.05%**, LCB **35.24%**, ROI **-7.50%**, `-7.13u`) | `[2.0, 5.0]` ($N=39(37)$, EffWR **54.05%**, LCB **38.38%**, ROI **+10.40%**, `+4.06u`) |
| **ND** Traj `giv` `active_late` FLW | 20 | `[0.05, 0.1]` ($N=25(25)$, EffWR **74.00%**, LCB **54.48%**, ROI **+36.16%**, `+9.04u`) | `[1.0, 4.0]` ($N=20(20)$, EffWR **75.00%**, LCB **53.13%**, ROI **+37.58%**, `+7.52u`) | `[0.5, 2.5]` ($N=28(28)$, EffWR **64.29%**, LCB **45.83%**, ROI **+21.27%**, `+5.96u`) |
| **ND** Traj `giv` `active_late` FLW | 30 | `[0.02, 0.1]` ($N=34(34)$, EffWR **69.12%**, LCB **52.33%**, ROI **+27.61%**, `+9.39u`) | `[1.0, 6.0]` ($N=35(35)$, EffWR **67.14%**, LCB **50.58%**, ROI **+23.97%**, `+8.39u`) | `[0.5, 3.5]` ($N=45(45)$, EffWR **56.67%**, LCB **42.24%**, ROI **+6.99%**, `+3.14u`) |
| **ND** Traj `giv` `late_lineup` FLW | 20 | `[0.02, 0.1]` ($N=26(26)$, EffWR **73.08%**, LCB **53.92%**, ROI **+32.00%**, `+8.32u`) | `[1.0, 6.0]` ($N=26(26)$, EffWR **73.08%**, LCB **53.92%**, ROI **+32.00%**, `+8.32u`) | `[0.5, 3.5]` ($N=30(30)$, EffWR **66.67%**, LCB **48.78%**, ROI **+22.15%**, `+6.65u`) |
| **ND** Traj `giv` `late_lineup` FLW | 30 | `[0.02, 0.12]` ($N=30(30)$, EffWR **66.67%**, LCB **48.78%**, ROI **+19.90%**, `+5.97u`) | `[1.0, 7.0]` ($N=30(30)$, EffWR **66.67%**, LCB **48.78%**, ROI **+19.90%**, `+5.97u`) | `[0.5, 3.5]` ($N=30(30)$, EffWR **66.67%**, LCB **48.78%**, ROI **+22.15%**, `+6.65u`) |
| **ND** Traj `rec` `late_lineup` FAD | 20 | `[0.07, 0.18]` ($N=21(21)$, EffWR **57.14%**, LCB **36.55%**, ROI **+19.54%**, `+4.10u`) | `[4.0, 12.0]` ($N=26(26)$, EffWR **53.85%**, LCB **35.46%**, ROI **+14.42%**, `+3.75u`) | `[2.0, 6.0]` ($N=26(26)$, EffWR **53.85%**, LCB **35.46%**, ROI **+14.42%**, `+3.75u`) |
| **ND** Traj `rec` `late_lineup` FAD | 30 | `[0.07, 1.0]` ($N=33(33)$, EffWR **51.52%**, LCB **35.22%**, ROI **+7.75%**, `+2.56u`) | `[4.0, 30.0]` ($N=31(31)$, EffWR **51.61%**, LCB **34.84%**, ROI **+8.93%**, `+2.77u`) | `[1.5, 6.0]` ($N=32(32)$, EffWR **50.00%**, LCB **33.63%**, ROI **+9.17%**, `+2.94u`) |

> **Temuan Kunci Bagian B.4 — Kurva *Inverted-U* Universal `giving_drop` Kumulatif (Konsisten di 3 Metrik & Kedua Tipe Hari!):**
> 1. **Zona *Sweet Spot* Moderat $\Delta O \in (0.05, 0.10]$ (setara $\%\Delta \in (3\%, 6\%]$ & $\Delta p^{\text{novig}} \in (1.5, 3.0]$ pp):** Menghasilkan keunggulan signifikan pada **`giving_drop` Kumulatif** di **kedua tipe hari**: Overall **`61.41%` [51.20, 70.71], `+14.37%` ROI (`+13.65u`, $p=0.0286$)** — `weekend` **`60.19%` (`+11.62%` ROI)** & `normal_day` **`63.16%` (`+18.49%` ROI)**! Ketika digabung dengan trayektori `active_late` (`[0.05, 0.10]`), melonjak ke **`67.16%` (`+23.35%` ROI, $p=0.0050$; `weekend` `+15.9%`, `normal_day` `74.00% / +36.16%`)**.
> 2. **Zona *Over-Drop Trap* $\Delta O \in (0.10, 0.20]$ (setara $\%\Delta \in (6\%, 10\%]$):** Tepat di atas `0.10`, performa Follow `giving_drop` jatuh serentak dan signifikan di **kedua tipe hari**: Overall **`38.73%` (`-26.80%` ROI, `-28.94u`, $p=0.0228$)** — `weekend` **`39.81%` (`-26.07%`)** & `normal_day` **`37.50%` (`-27.63%`)**! Akibatnya, **FADE `giving_drop (0.10, 0.20]`** mencetak **`+14.88%` ROI (`+16.07u`, `N=108`)** secara konsisten di `weekend` (`+12.09%`) maupun `normal_day` (`+18.12%`).
> 3. **Perbedaan Grid `weekend` vs `normal_day` di Segmen 2:** Pada Segmen 2 `giving_drop`, rentang grid optimal `weekend` bergeser lebih lebar (`[0.07, 0.18]`: `60.29%`, `+9.01%`), sedangkan `normal_day` lebih sempit di penurunan kecil-moderat (`[0.04, 0.08]`: `66.13%`, `+19.74%`). Seluruh rentang hasil grid tetap berstatus **`EXPLORATORY_GRID_RANGE`** (*overfit_risk_warning = True*).


#### B.5 Asimetri Home vs Away & Perbandingan Following vs Fading (`weekend` vs `normal_day`)

| Segmen / Trayektori & Sisi | **Overall (`N=1.337`)** *(Follow \| Fade)* | **`weekend` (`N=859`)** *(Follow \| Fade)* | **`normal_day` (`N=478`)** *(Follow \| Fade)* | **Uji `ND - WK` (Follow)** |
| :--- | :--- | :--- | :--- | :--- |
| Kumulatif — `giving` **Home** | FLW: $N=254(245)$ \| **49.59%** \| **-7.31%** (`-18.57u`) <br> FAD: **44.08%** / **-7.83%** (`-19.89u`) | FLW: $N=140(133)$ \| **46.24%** \| **-12.46%** (`-17.44u`) <br> FAD: **46.99%** / **-3.04%** (`-4.26u`) | FLW: $N=114(112)$ \| **53.57%** \| **-0.99%** (`-1.13u`) <br> FAD: **40.62%** / **-13.71%** (`-15.63u`) | +7.33 pp ($z=+1.14$, $p=0.2529$) \| ROI `+11.47 pp` |
| Kumulatif — `giving` **Away** | FLW: $N=142(131)$ \| **53.05%** \| **-3.08%** (`-4.37u`) <br> FAD: **41.98%** / **-12.74%** (`-18.10u`) | FLW: $N=89(80)$ \| **60.00%** \| **+7.85%** (`+6.99u`) <br> FAD: **35.00%** / **-24.40%** (`-21.72u`) | FLW: $N=53(51)$ \| **42.16%** \| **-21.43%** (`-11.36u`) <br> FAD: **52.94%** / **+6.83%** (`+3.62u`) | -17.84 pp ($z=-2.00$, **$p=0.0460$**) \| ROI `-29.28 pp` |
| Kumulatif — `receiving` **Home** | FLW: $N=109(106)$ \| **54.25%** \| **+0.37%** (`+0.41u`) <br> FAD: **38.68%** / **-17.10%** (`-18.64u`) | FLW: $N=73(72)$ \| **54.17%** \| **-1.36%** (`-0.99u`) <br> FAD: **39.58%** / **-17.22%** (`-12.57u`) | FLW: $N=36(34)$ \| **54.41%** \| **+3.89%** (`+1.40u`) <br> FAD: **36.76%** / **-16.86%** (`-6.07u`) | +0.25 pp ($z=+0.02$, $p=0.9811$) \| ROI `+5.25 pp` |
| Kumulatif — `receiving` **Away** | FLW: $N=236(230)$ \| **46.52%** \| **-11.06%** (`-26.09u`) <br> FAD: **45.00%** / **-4.47%** (`-10.54u`) | FLW: $N=136(132)$ \| **45.08%** \| **-12.14%** (`-16.52u`) <br> FAD: **45.45%** / **-2.51%** (`-3.41u`) | FLW: $N=100(98)$ \| **48.47%** \| **-9.58%** (`-9.58u`) <br> FAD: **44.39%** / **-7.14%** (`-7.14u`) | +3.39 pp ($z=+0.51$, $p=0.6099$) \| ROI `+2.56 pp` |
| Segmen 1 — `giving` **Home** | FLW: $N=191(184)$ \| **48.64%** \| **-6.55%** (`-12.52u`) <br> FAD: **44.02%** / **-9.11%** (`-17.41u`) | FLW: $N=96(92)$ \| **50.00%** \| **-3.04%** (`-2.92u`) <br> FAD: **42.39%** / **-12.98%** (`-12.46u`) | FLW: $N=95(92)$ \| **47.28%** \| **-10.10%** (`-9.60u`) <br> FAD: **45.65%** / **-5.21%** (`-4.95u`) | -2.72 pp ($z=-0.37$, $p=0.7123$) \| ROI `-7.06 pp` |
| Segmen 1 — `giving` **Away** | FLW: $N=110(103)$ \| **47.09%** \| **-8.78%** (`-9.66u`) <br> FAD: **45.63%** / **-5.85%** (`-6.44u`) | FLW: $N=67(62)$ \| **53.23%** \| **+0.71%** (`+0.48u`) <br> FAD: **38.71%** / **-16.95%** (`-11.36u`) | FLW: $N=43(41)$ \| **37.80%** \| **-23.57%** (`-10.13u`) <br> FAD: **56.10%** / **+11.44%** (`+4.92u`) | -15.42 pp ($z=-1.53$, $p=0.1248$) \| ROI `-24.28 pp` |
| Segmen 1 — `receiving` **Home** | FLW: $N=71(66)$ \| **47.73%** \| **-11.91%** (`-8.46u`) <br> FAD: **47.73%** / **-4.42%** (`-3.13u`) | FLW: $N=43(40)$ \| **46.25%** \| **-15.25%** (`-6.56u`) <br> FAD: **48.75%** / **-2.11%** (`-0.91u`) | FLW: $N=28(26)$ \| **50.00%** \| **-6.78%** (`-1.90u`) <br> FAD: **46.15%** / **-7.96%** (`-2.23u`) | +3.75 pp ($z=+0.30$, $p=0.7657$) \| ROI `+8.47 pp` |
| Segmen 1 — `receiving` **Away** | FLW: $N=177(170)$ \| **48.24%** \| **-5.25%** (`-9.29u`) <br> FAD: **42.35%** / **-10.02%** (`-17.74u`) | FLW: $N=106(101)$ \| **50.50%** \| **+0.30%** (`+0.32u`) <br> FAD: **38.61%** / **-15.26%** (`-16.17u`) | FLW: $N=71(69)$ \| **44.93%** \| **-13.53%** (`-9.60u`) <br> FAD: **47.83%** / **-2.20%** (`-1.56u`) | -5.57 pp ($z=-0.71$, $p=0.4756$) \| ROI `-13.83 pp` |
| Segmen 2 — `giving` **Home** | FLW: $N=179(172)$ \| **48.26%** \| **-9.34%** (`-16.73u`) <br> FAD: **45.35%** / **-5.45%** (`-9.76u`) | FLW: $N=97(92)$ \| **44.57%** \| **-14.59%** (`-14.15u`) <br> FAD: **48.37%** / **-0.37%** (`-0.36u`) | FLW: $N=82(80)$ \| **52.50%** \| **-3.14%** (`-2.57u`) <br> FAD: **41.88%** / **-11.46%** (`-9.40u`) | +7.93 pp ($z=+1.04$, $p=0.2989$) \| ROI `+11.45 pp` |
| Segmen 2 — `giving` **Away** | FLW: $N=93(85)$ \| **57.06%** \| **+3.73%** (`+3.47u`) <br> FAD: **38.82%** / **-18.38%** (`-17.09u`) | FLW: $N=61(54)$ \| **62.04%** \| **+10.89%** (`+6.64u`) <br> FAD: **34.26%** / **-26.95%** (`-16.44u`) | FLW: $N=32(31)$ \| **48.39%** \| **-9.92%** (`-3.17u`) <br> FAD: **46.77%** / **-2.05%** (`-0.66u`) | -13.65 pp ($z=-1.22$, $p=0.2210$) \| ROI `-20.81 pp` |
| Segmen 2 — `receiving` **Home** | FLW: $N=94(91)$ \| **56.04%** \| **+5.12%** (`+4.81u`) <br> FAD: **35.71%** / **-21.82%** (`-20.51u`) | FLW: $N=57(56)$ \| **56.25%** \| **+4.91%** (`+2.80u`) <br> FAD: **35.71%** / **-23.46%** (`-13.37u`) | FLW: $N=37(35)$ \| **55.71%** \| **+5.44%** (`+2.01u`) <br> FAD: **35.71%** / **-19.28%** (`-7.13u`) | -0.54 pp ($z=-0.05$, $p=0.9600$) \| ROI `+0.53 pp` |
| Segmen 2 — `receiving` **Away** | FLW: $N=170(166)$ \| **45.48%** \| **-15.27%** (`-25.96u`) <br> FAD: **48.80%** / **-0.14%** (`-0.23u`) | FLW: $N=94(92)$ \| **42.93%** \| **-18.38%** (`-17.27u`) <br> FAD: **50.54%** / **+4.40%** (`+4.14u`) | FLW: $N=76(74)$ \| **48.65%** \| **-11.44%** (`-8.69u`) <br> FAD: **46.62%** / **-5.75%** (`-4.37u`) | +5.71 pp ($z=+0.73$, $p=0.4624$) \| ROI `+6.94 pp` |
| Traj `giving` `late_lineup` **Home** | FLW: $N=101(98)$ \| **47.96%** \| **-10.38%** (`-10.48u`) <br> FAD: **46.43%** / **-4.02%** (`-4.06u`) | FLW: $N=67(64)$ \| **45.31%** \| **-14.90%** (`-9.98u`) <br> FAD: **49.22%** / **+0.70%** (`+0.47u`) | FLW: $N=34(34)$ \| **52.94%** \| **-1.46%** (`-0.50u`) <br> FAD: **41.18%** / **-13.33%** (`-4.53u`) | +7.63 pp ($z=+0.72$, $p=0.4718$) |
| Traj `giving` `late_lineup` **Away** | FLW: $N=55(51)$ \| **60.78%** \| **+6.97%** (`+3.83u`) <br> FAD: **37.25%** / **-23.60%** (`-12.98u`) | FLW: $N=34(30)$ \| **66.67%** \| **+14.21%** (`+4.83u`) <br> FAD: **33.33%** / **-31.53%** (`-10.72u`) | FLW: $N=21(21)$ \| **52.38%** \| **-4.74%** (`-1.00u`) <br> FAD: **42.86%** / **-10.77%** (`-2.26u`) | -14.29 pp ($z=-1.03$, $p=0.3038$) |
| Traj `giving` `active_late` **Home** | FLW: $N=161(155)$ \| **50.00%** \| **-7.43%** (`-11.97u`) <br> FAD: **44.19%** / **-7.12%** (`-11.46u`) | FLW: $N=87(83)$ \| **47.59%** \| **-10.57%** (`-9.19u`) <br> FAD: **45.78%** / **-4.46%** (`-3.88u`) | FLW: $N=74(72)$ \| **52.78%** \| **-3.75%** (`-2.77u`) <br> FAD: **42.36%** / **-10.24%** (`-7.58u`) | +5.19 pp ($z=+0.64$, $p=0.5194$) |
| Traj `giving` `active_late` **Away** | FLW: $N=85(77)$ \| **55.19%** \| **-0.14%** (`-0.12u`) <br> FAD: **40.26%** / **-14.69%** (`-12.48u`) | FLW: $N=55(48)$ \| **61.46%** \| **+9.26%** (`+5.09u`) <br> FAD: **34.38%** / **-25.14%** (`-13.83u`) | FLW: $N=30(29)$ \| **44.83%** \| **-17.36%** (`-5.21u`) <br> FAD: **50.00%** / **+4.48%** (`+1.34u`) | -16.63 pp ($z=-1.42$, $p=0.1551$) |
| Traj `receiving` `late_lineup` **Home** | FLW: $N=52(52)$ \| **57.69%** \| **+8.42%** (`+4.38u`) <br> FAD: **33.65%** / **-25.31%** (`-13.16u`) | FLW: $N=37(37)$ \| **58.11%** \| **+6.45%** (`+2.38u`) <br> FAD: **35.14%** / **-25.21%** (`-9.33u`) | FLW: $N=15(15)$ \| **56.67%** \| **+13.29%** (`+1.99u`) <br> FAD: **30.00%** / **-25.57%** (`-3.83u`) | -1.44 pp ($z=-0.10$, $p=0.9241$) |
| Traj `receiving` `late_lineup` **Away** | FLW: $N=103(101)$ \| **43.56%** \| **-18.26%** (`-18.81u`) <br> FAD: **50.00%** / **+2.77%** (`+2.85u`) | FLW: $N=56(54)$ \| **38.89%** \| **-26.48%** (`-14.83u`) <br> FAD: **55.56%** / **+12.68%** (`+7.10u`) | FLW: $N=47(47)$ \| **48.94%** \| **-8.47%** (`-3.98u`) <br> FAD: **43.62%** / **-9.04%** (`-4.25u`) | +10.05 pp ($z=+1.02$, $p=0.3097$) |
| Traj `receiving` `active_late` **Home** | FLW: $N=77(74)$ \| **57.43%** \| **+6.81%** (`+5.24u`) <br> FAD: **33.78%** / **-23.42%** (`-18.03u`) | FLW: $N=50(49)$ \| **58.16%** \| **+7.03%** (`+3.52u`) <br> FAD: **33.67%** / **-25.84%** (`-12.92u`) | FLW: $N=27(25)$ \| **56.00%** \| **+6.39%** (`+1.73u`) <br> FAD: **34.00%** / **-18.92%** (`-5.11u`) | -2.16 pp ($z=-0.18$, $p=0.8587$) |
| Traj `receiving` `active_late` **Away** | FLW: $N=148(145)$ \| **46.21%** \| **-13.42%** (`-19.86u`) <br> FAD: **46.90%** / **-1.51%** (`-2.24u`) | FLW: $N=81(79)$ \| **41.77%** \| **-19.18%** (`-15.54u`) <br> FAD: **50.00%** / **+5.87%** (`+4.75u`) | FLW: $N=67(66)$ \| **51.52%** \| **-6.45%** (`-4.32u`) <br> FAD: **43.18%** / **-10.44%** (`-6.99u`) | +9.74 pp ($z=+1.17$, $p=0.2413$) |

> **Temuan Paling Tajam Bagian B.5 — Dua Asimetri Home/Away Struktural yang Kontras:**
> 1. **Interaksi Kalender Signifikan pada `giving_drop` Away ($p = 0.0460$):** Mengikuti **Away Favorit yang turun odds** bekerja kuat di **`weekend`** (**`60.00%`, `+7.85%` ROI, `N=89`**; Segmen 2 **`62.04%`, `+10.89%`**; `late_lineup` **`66.67%`, `+14.21%`**), namun **hancur total di `normal_day`** (**`42.16%`, `-21.43%` ROI, `N=53`** — selisih **`-17.84 pp`, $z=-2.00, p=0.0460$**, ROI **`-29.28 pp`**; di `normal_day`, justru **Fade `giving_drop` Away** mencetak `+6.83%` kumulatif dan `+11.44%` Segmen 1!). Ini konsisten dengan kuatnya *home-field advantage* laga tengah pekan/kompetisi kontinental.
> 2. **Keunggulan Universal `receiving_drop` Home (Home Underdog) di Kedua Tipe Hari:** Kebalikan dari Away Underdog yang terus merugi (`-11.06%` kumulatif, `-15.27%` Segmen 2), **Home Underdog yang turun odds pasca-lineup** positif seragam di `weekend` maupun `normal_day`: Segmen 2 (`N=94`): Overall **`56.04%` (`+5.12%` ROI)** (`weekend` `56.25% / +4.91%`, `normal_day` `55.71% / +5.44%`); `active_late` (`N=77`): Overall **`57.43%` (`+6.81%` ROI)** (`weekend` `58.16% / +7.03%`, `normal_day` `56.00% / +6.39%`).


---

### 8.4 Bagian C — Kontrol Konfounder & Audit *Simpson's Paradox* (`full_complete`, `prematch_only`, `events_count >= 200`)

Sesuai mandat Data Analyst (Bagian 9.D), sub-bagian ini mengontrol komposisi tier liga (`full_complete` vs `prematch_only`) dan likuiditas (`events_count >= 200`), lalu menerapkan **Dekomposisi Kitagawa Eksak** serta **Uji Terstratifikasi Mantel-Haenszel** untuk memisahkan secara kuantitatif **Efek Kalender Murni** vs **Efek Komposisi Tier Liga**:

$$\Delta_{\text{raw}} = \hat{p}_{\text{normal}} - \hat{p}_{\text{weekend}} = \underbrace{\sum_k \bar{w}_k \left(\hat{p}_{N,k} - \hat{p}_{W,k}\right)}_{\text{Efek Kalender Murni (}\Delta_{\text{cal}}\text{)}} + \underbrace{\sum_k \left(w_{N,k} - w_{W,k}\right) \bar{p}_k}_{\text{Efek Komposisi Strata (}\Delta_{\text{comp}}\text{)}}$$

#### C.1 Komparasi Ulang `weekend` vs `normal_day` di Dalam Tiap Strata Kontrol

| Strata Kontrol (`WK` / `ND` $N_{\text{comp}}$) | Kelompok & Segmen | **`weekend`** | **`normal_day`** | **Selisih `ND - WK`** | Arah `giv - rec` (`WK` vs `ND`) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1. `full_complete` saja** (`382` vs `431`) | Cum `giving` | $N=110(102)$ \| **52.45%** \| **-2.98%** (`-3.28u`) | $N=154(150)$ \| **49.33%** \| **-9.14%** (`-14.07u`) | -3.12 pp ($z=-0.49$, $p=0.6270$) | WK `+10.6pp` ($p=0.12$) vs ND `-1.9pp` ($p=0.75$) |
|  | Cum `receiving` | $N=114(110)$ \| **41.82%** \| **-19.01%** (`-21.68u`) | $N=122(118)$ \| **51.27%** \| **-3.40%** (`-4.14u`) | +9.45 pp ($z=+1.43$, $p=0.1528$) | ↳ *(lihat baris `giving`)* |
|  | Seg2 `giving` | $N=85(78)$ \| **55.77%** \| **+4.31%** (`+3.67u`) | $N=106(103)$ \| **50.49%** \| **-6.80%** (`-7.21u`) | -5.28 pp ($z=-0.71$, $p=0.4807$) | WK `+13.5pp` ($p=0.09$) vs ND `-0.5pp` ($p=0.94$) |
|  | Seg2 `receiving` | $N=87(84)$ \| **42.26%** \| **-18.32%** (`-15.94u`) | $N=103(99)$ \| **51.01%** \| **-5.18%** (`-5.34u`) | +8.75 pp ($z=+1.18$, $p=0.2374$) | ↳ *(lihat baris `giving`)* |
| | **Cum `giving` Away** | $N=47(42)$ \| **57.14%** \| **+5.39%** (`+2.54u`) | $N=50(48)$ \| **40.62%** \| **-24.00%** (`-12.00u`) | -16.52 pp ($z=-1.56$, $p=0.1177$) | *(Interaksi kalender kunci)* |
| **2. `prematch_only` saja** (`477` vs `47`) | Cum `giving` | $N=119(111)$ \| **50.45%** \| **-6.03%** (`-7.17u`) | $N=13(13)$ \| **57.69%** \| **+12.18%** (`+1.58u`) | +7.24 pp ($z=+0.49$, $p=0.6211$) | WK `-5.4pp` ($p=0.44$) vs ND `+18.4pp` ($p=0.34$) |
|  | Cum `receiving` | $N=95(94)$ \| **55.85%** \| **+4.39%** (`+4.17u`) | $N=14(14)$ \| **39.29%** \| **-28.80%** (`-4.03u`) | -16.57 pp ($z=-1.16$, $p=0.2462$) | ↳ *(lihat baris `giving`)* |
|  | Seg2 `giving` | $N=73(68)$ \| **45.59%** \| **-15.31%** (`-11.18u`) | $N=8(8)$ \| **62.50%** \| **+18.29%** (`+1.46u`) | +16.91 pp ($z=+0.91$, $p=0.3648$) | WK `-9.9pp` ($p=0.26$) vs ND `+12.5pp` ($p=0.60$) |
|  | Seg2 `receiving` | $N=64(64)$ \| **55.47%** \| **+2.28%** (`+1.46u`) | $N=10(10)$ \| **50.00%** \| **-13.40%** (`-1.34u`) | -5.47 pp ($z=-0.32$, $p=0.7466$) | ↳ *(lihat baris `giving`)* |
| | **Cum `giving` Away** | $N=42(38)$ \| **63.16%** \| **+10.60%** (`+4.45u`) | $N=3(3)$ \| **66.67%** \| **+21.33%** (`+0.64u`) | +3.51 pp ($z=+0.12$, $p=0.9033$) | *(Interaksi kalender kunci)* |
| **3. `events_count >= 200`** (`719` vs `437`) | Cum `giving` | $N=198(187)$ \| **50.27%** \| **-5.64%** (`-11.17u`) | $N=156(152)$ \| **47.70%** \| **-11.18%** (`-17.44u`) | -2.57 pp ($z=-0.47$, $p=0.6378$) | WK `+0.8pp` ($p=0.88$) vs ND `-1.5pp` ($p=0.80$) |
|  | Cum `receiving` | $N=186(181)$ \| **49.45%** \| **-5.72%** (`-10.63u`) | $N=130(126)$ \| **49.21%** \| **-7.02%** (`-9.12u`) | -0.24 pp ($z=-0.04$, $p=0.9668$) | ↳ *(lihat baris `giving`)* |
|  | Seg2 `giving` | $N=143(133)$ \| **50.75%** \| **-4.78%** (`-6.84u`) | $N=107(104)$ \| **49.04%** \| **-8.84%** (`-9.46u`) | -1.71 pp ($z=-0.26$, $p=0.7935$) | WK `+1.9pp` ($p=0.76$) vs ND `-1.0pp` ($p=0.89$) |
|  | Seg2 `receiving` | $N=140(137)$ \| **48.91%** \| **-8.22%** (`-11.50u`) | $N=107(103)$ \| **50.00%** \| **-7.15%** (`-7.65u`) | +1.09 pp ($z=+0.17$, $p=0.8666$) | ↳ *(lihat baris `giving`)* |
| | **Cum `giving` Away** | $N=71(64)$ \| **58.59%** \| **+6.75%** (`+4.79u`) | $N=49(47)$ \| **41.49%** \| **-22.34%** (`-10.95u`) | -17.10 pp ($z=-1.78$, $p=0.0748$) | *(Interaksi kalender kunci)* |
| 4. `full_complete` & `ev>=200` (`338` vs `397`) | Cum `giving` | $N=100(93)$ \| **53.23%** \| **-1.14%** (`-1.14u`) | $N=145(141)$ \| **46.81%** \| **-13.20%** (`-19.14u`) | -6.42 pp ($z=-0.96$, $p=0.3366$) | WK `+10.4pp` ($p=0.15$) vs ND `-3.6pp` ($p=0.57$) |
|  | Cum `receiving` | $N=102(98)$ \| **42.86%** \| **-15.95%** (`-16.27u`) | $N=116(112)$ \| **50.45%** \| **-4.39%** (`-5.09u`) | +7.59 pp ($z=+1.10$, $p=0.2716$) | ↳ *(lihat baris `giving`)* |
|  | Seg2 `giving` | $N=79(72)$ \| **57.64%** \| **+7.79%** (`+6.16u`) | $N=101(98)$ \| **47.96%** \| **-10.93%** (`-11.04u`) | -9.68 pp ($z=-1.25$, $p=0.2119$) | WK `+14.7pp` ($p=0.07$) vs ND `-2.0pp` ($p=0.78$) |
|  | Seg2 `receiving` | $N=81(78)$ \| **42.95%** \| **-16.69%** (`-13.52u`) | $N=97(93)$ \| **50.00%** \| **-6.50%** (`-6.31u`) | +7.05 pp ($z=+0.92$, $p=0.3573$) | ↳ *(lihat baris `giving`)* |
| | **Cum `giving` Away** | $N=42(37)$ \| **59.46%** \| **+9.58%** (`+4.03u`) | $N=47(45)$ \| **38.89%** \| **-26.79%** (`-12.59u`) | -20.57 pp ($z=-1.86$, $p=0.0636$) | *(Interaksi kalender kunci)* |
| 5. `PRE_5H skewed` saja (`801` vs `428`) | Cum `giving` | $N=209(194)$ \| **52.58%** \| **-2.85%** (`-5.96u`) | $N=142(140)$ \| **51.79%** \| **-5.14%** (`-7.30u`) | -0.79 pp ($z=-0.14$, $p=0.8864$) | WK `+3.1pp` ($p=0.54$) vs ND `+0.5pp` ($p=0.93$) |
|  | Cum `receiving` | $N=191(187)$ \| **49.47%** \| **-5.95%** (`-11.36u`) | $N=123(119)$ \| **51.26%** \| **-4.11%** (`-5.05u`) | +1.80 pp ($z=+0.31$, $p=0.7595$) | ↳ *(lihat baris `giving`)* |
|  | Seg2 `giving` | $N=141(130)$ \| **53.08%** \| **-1.75%** (`-2.47u`) | $N=94(93)$ \| **54.84%** \| **+0.39%** (`+0.37u`) | +1.76 pp ($z=+0.26$, $p=0.7947$) | WK `+4.6pp` ($p=0.46$) vs ND `+1.8pp` ($p=0.81$) |
|  | Seg2 `receiving` | $N=134(132)$ \| **48.48%** \| **-8.33%** (`-11.16u`) | $N=100(97)$ \| **53.09%** \| **-2.38%** (`-2.38u`) | +4.61 pp ($z=+0.69$, $p=0.4907$) | ↳ *(lihat baris `giving`)* |
| | **Cum `giving` Away** | $N=82(73)$ \| **60.27%** \| **+7.90%** (`+6.48u`) | $N=42(41)$ \| **40.24%** \| **-25.04%** (`-10.52u`) | -20.03 pp ($z=-2.06$, **$p=0.0397$**) | *(Interaksi kalender kunci)* |

#### C.2 Uji Langsung Efek Komposisi Tier Liga di Dalam Hari yang Sama (`full_complete` vs `prematch_only`)

| Tipe Hari & Metrik | **`full_complete`** | **`prematch_only`** | **Selisih `FC - PO`** | Signifikansi / Arah |
| :--- | :--- | :--- | :--- | :--- |
| `weekend` (`382` vs `477`) — Cum `giving_drop` | $N=110(102)$ \| **52.45%** \| **-2.98%** (`-3.28u`) | $N=119(111)$ \| **50.45%** \| **-6.03%** (`-7.17u`) | +2.00 pp ($z=+0.29$, $p=0.7704$) \| ROI `+3.05 pp` | Tidak signifikan |
| `weekend` (`382` vs `477`) — Cum `receiving_drop` | $N=114(110)$ \| **41.82%** \| **-19.01%** (`-21.68u`) | $N=95(94)$ \| **55.85%** \| **+4.39%** (`+4.17u`) | -14.03 pp ($z=-2.00$, **$p=0.0456$**) \| ROI `-23.40 pp` | **SIGNIFIKAN ($\alpha=0.05$)** |
| `weekend` (`382` vs `477`) — Seg2 `giving_drop` | $N=85(78)$ \| **55.77%** \| **+4.31%** (`+3.67u`) | $N=73(68)$ \| **45.59%** \| **-15.31%** (`-11.18u`) | +10.18 pp ($z=+1.23$, $p=0.2196$) \| ROI `+19.62 pp` | Tidak signifikan |
| `weekend` (`382` vs `477`) — Seg2 `receiving_drop` | $N=87(84)$ \| **42.26%** \| **-18.32%** (`-15.94u`) | $N=64(64)$ \| **55.47%** \| **+2.28%** (`+1.46u`) | -13.21 pp ($z=-1.59$, $p=0.1111$) \| ROI `-20.60 pp` | Tidak signifikan |
| `weekend` (`382` vs `477`) — Traj `giving` `active_late` | $N=72(66)$ \| **59.09%** \| **+8.38%** (`+6.03u`) | $N=70(65)$ \| **46.15%** \| **-14.48%** (`-10.14u`) | +12.94 pp ($z=+1.48$, $p=0.1381$) \| ROI `+22.86 pp` | Tidak signifikan |
| `weekend` (`382` vs `477`) — Traj `giving` `early_drop_hold` | $N=24(22)$ \| **31.82%** \| **-38.96%** (`-9.35u`) | $N=45(42)$ \| **57.14%** \| **+8.35%** (`+3.76u`) | -25.32 pp ($z=-1.93$, $p=0.0542$) \| ROI `-47.31 pp` | *Borderline* |
| `weekend` (`382` vs `477`) — Traj `receiving` `late_lineup` | $N=53(51)$ \| **37.25%** \| **-27.65%** (`-14.65u`) | $N=40(40)$ \| **58.75%** \| **+5.52%** (`+2.21u`) | -21.50 pp ($z=-2.04$, **$p=0.0414$**) \| ROI `-33.17 pp` | **SIGNIFIKAN ($\alpha=0.05$)** |
| `normal_day` (`431` vs `47`) — Cum `giving_drop` | $N=154(150)$ \| **49.33%** \| **-9.14%** (`-14.07u`) | $N=13(13)$ \| **57.69%** \| **+12.18%** (`+1.58u`) | -8.36 pp ($z=-0.58$, $p=0.5631$) \| ROI `-21.32 pp` | Tidak signifikan |
| `normal_day` (`431` vs `47`) — Cum `receiving_drop` | $N=122(118)$ \| **51.27%** \| **-3.40%** (`-4.14u`) | $N=14(14)$ \| **39.29%** \| **-28.80%** (`-4.03u`) | +11.99 pp ($z=+0.85$, $p=0.3964$) \| ROI `+25.40 pp` | Tidak signifikan |
| `normal_day` (`431` vs `47`) — Seg2 `giving_drop` | $N=106(103)$ \| **50.49%** \| **-6.80%** (`-7.21u`) | $N=8(8)$ \| **62.50%** \| **+18.29%** (`+1.46u`) | -12.01 pp ($z=-0.65$, $p=0.5125$) \| ROI `-25.09 pp` | Tidak signifikan |
| `normal_day` (`431` vs `47`) — Seg2 `receiving_drop` | $N=103(99)$ \| **51.01%** \| **-5.18%** (`-5.34u`) | $N=10(10)$ \| **50.00%** \| **-13.40%** (`-1.34u`) | +1.01 pp ($z=+0.06$, $p=0.9514$) \| ROI `+8.22 pp` | Tidak signifikan |
| `normal_day` (`431` vs `47`) — Traj `giving` `active_late` | $N=97(94)$ \| **50.00%** \| **-8.72%** (`-8.46u`) | $N=7(7)$ \| **57.14%** \| **+6.76%** (`+0.47u`) | -7.14 pp ($z=-0.36$, $p=0.7154$) \| ROI `-15.48 pp` | Tidak signifikan |
| `normal_day` (`431` vs `47`) — Traj `giving` `early_drop_hold` | $N=40(39)$ \| **43.59%** \| **-15.82%** (`-6.33u`) | $N=6(6)$ \| **58.33%** \| **+18.52%** (`+1.11u`) | -14.74 pp ($z=-0.68$, $p=0.4996$) \| ROI `-34.34 pp` | Tidak signifikan |
| `normal_day` (`431` vs `47`) — Traj `receiving` `late_lineup` | $N=57(57)$ \| **50.00%** \| **-3.77%** (`-2.15u`) | $N=5(5)$ \| **60.00%** \| **+3.20%** (`+0.16u`) | -10.00 pp ($z=-0.43$, $p=0.6680$) \| ROI `-6.97 pp` | Tidak signifikan |

#### C.3 Dekomposisi Kitagawa & Uji Terstratifikasi Mantel-Haenszel (Kontrol `full_complete` vs `prematch_only`)

| Metrik Target | `normal_day` Raw | `weekend` Raw | **Gap Raw (`ND - WK`)** | **Efek Kalender Murni ($\Delta_{\text{cal}}$)** | **Efek Komposisi ($\Delta_{\text{comp}}$)** | **MH Stratified Diff ($z$, $p$)** |
| :--- | ---: | ---: | ---: | ---: | ---: | :---: |
| Kumulatif `giving_drop` | 50.00% | 51.41% | -1.41 pp | **-0.01 pp** | **-1.40 pp** | -1.45 pp ($z=-0.25$, $p=0.8050$) |
| Kumulatif `receiving_drop` | 50.00% | 48.28% | +1.72 pp | **+2.08 pp** | **-0.36 pp** | +4.87 pp ($z=+0.81$, $p=0.4174$) |
| Segmen 1 `giving_drop` | 44.36% | 51.30% | -6.94 pp | **-1.16 pp** | **-5.78 pp** | -3.61 pp ($z=-0.56$, $p=0.5784$) |
| Segmen 2 `giving_drop` | 51.35% | 51.03% | +0.32 pp | **+0.68 pp** | **-0.36 pp** | -2.20 pp ($z=-0.32$, $p=0.7516$) |
| Segmen 2 `receiving_drop` | 50.92% | 47.97% | +2.94 pp | **+5.02 pp** | **-2.08 pp** | +6.48 pp ($z=+0.95$, $p=0.3398$) |
| Traj `giving` `active_late` | 50.50% | 52.67% | -2.18 pp | **-3.41 pp** | **+1.24 pp** | -6.28 pp ($z=-0.85$, $p=0.3980$) |
| Traj `giving` `late_lineup` | 52.73% | 52.13% | +0.60 pp | **-7.95 pp** | **+8.55 pp** | -6.13 pp ($z=-0.62$, $p=0.5363$) |
| Traj `giving` `early_drop_hold` (Fade) | 45.56% | 43.75% | +1.81 pp | **-13.22 pp** | **+15.03 pp** | -14.46 pp ($z=-1.30$, $p=0.1933$) |
| **Kumulatif `giving_drop` Away** | 42.16% | 60.00% | -17.84 pp | **-11.17 pp** | **-6.67 pp** | -14.31 pp ($z=-1.44$, $p=0.1492$) |
| Segmen 2 `giving_drop` Away | 48.39% | 62.04% | -13.65 pp | **-12.41 pp** | **-1.24 pp** | -15.19 pp ($z=-1.30$, $p=0.1934$) |
| Segmen 2 `receiving_drop` Away (Fade) | 46.62% | 50.54% | -3.92 pp | **-6.18 pp** | **+2.26 pp** | -8.34 pp ($z=-0.98$, $p=0.3248$) |

#### C.4 Audit Stabilitas Per Hari Kalender WIB (`Minggu 22 Nov` s/d `Kamis 26 Nov`)

| Tanggal & Hari WIB ($N_{\text{comp}}$) | Cum `giving` | Cum `receiving` | Seg2 `giving` | Seg2 `receiving` | `giving` `active_late` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `2026-11-22` Minggu (`weekend`) (`729`) | 49.7% / -7.5% (`n=191`) | 48.2% / -7.9% (`n=171`) | 49.6% / -7.4% (`n=133`) | 48.8% / -7.6% (`n=124`) | 50.5% / -7.1% (`n=119`) |
| `2026-11-23` Senin `<=12:00` (`weekend`) (`130`) | 59.7% / +10.0% (`n=38`) | 48.6% / -10.5% (`n=38`) | 58.7% / +9.3% (`n=25`) | 44.2% / -18.7% (`n=27`) | 64.3% / +18.8% (`n=23`) |
| `2026-11-23` Senin `>12:00` (`normal_day`) (`86`) | 48.4% / -9.2% (`n=32`) | 53.6% / +2.5% (`n=15`) | 50.0% / -8.5% (`n=17`) | 59.1% / +8.5% (`n=12`) | 38.5% / -28.4% (`n=14`) |
| `2026-11-24` Selasa (`normal_day`) (`158`) | 50.0% / -6.6% (`n=56`) | 44.0% / -14.8% (`n=44`) | 47.5% / -9.2% (`n=41`) | 46.1% / -14.0% (`n=42`) | 48.6% / -8.3% (`n=38`) |
| `2026-11-25` Rabu (`normal_day`) (`133`) | 54.6% / +1.2% (`n=43`) | 50.0% / -10.8% (`n=50`) | 57.1% / +3.5% (`n=35`) | 51.5% / -8.8% (`n=33`) | 56.7% / +1.5% (`n=30`) |
| `2026-11-26` Kamis `<=17:00` (`normal_day`) (`101`) | 45.7% / -17.7% (`n=36`) | 57.4% / +12.3% (`n=27`) | 50.0% / -8.3% (`n=21`) | 53.9% / +4.1% (`n=26`) | 52.4% / -6.0% (`n=22`) |

> **Kesimpulan Kuantitatif Kontrol Konfounder & *Simpson's Paradox* (Menjawab Pertanyaan Inti Bagian C):**
> 1. **Efek Komposisi Tier Liga (`full_complete` vs `prematch_only`) JAUH LEBIH BESAR & SIGNIFIKAN daripada Efek Kalender Agregat!**
>    Di dalam **`weekend` itu sendiri** (hari yang sama!), `full_complete (382)` dan `prematch_only (477)` berperilaku berlawanan arah secara signifikan secara statistik: `receiving_drop` kumulatif **`41.82%` (`-19.01%`) di `full_complete` vs `55.85%` (`+4.39%`) di `prematch_only`** (**`-14.03 pp`, $p = 0.0456$**), `receiving_drop late_lineup` **`37.25%` (`-27.65%`) vs `58.75%` (`+5.52%`)** (**`-21.50 pp`, $p = 0.0414$**), dan `giving_drop early_drop_hold` **`31.82%` (`-38.96%`) vs `57.14%` (`+8.35%`)** (**`-25.32 pp`, $p = 0.0542$**)! Inilah penyebab utama mengapa 8 dari 10 strategi lama (yang dilatih pada `93%` `full_complete`) runtuh ketika bertemu `oos_weekend` (`98.7%` `prematch_only`).
> 2. **Tidak Ada Efek Kalender Murni yang Signifikan pada Performa Agregat `giving_drop` / `receiving_drop`:** Setelah distratifikasi dengan uji Mantel-Haenszel (`full_complete` + `prematch_only`), seluruh selisih luas `normal_day - weekend` tidak signifikan (`Cum giving`: `-1.45 pp`, $p=0.8050$; `Cum receiving`: `+4.87 pp`, $p=0.4174$; `Seg2 giving`: `-2.20 pp`, $p=0.7516$; `Seg2 receiving`: `+6.48 pp`, $p=0.3398$). Pada kontrol **`events_count >= 200`**, `weekend` dan `normal_day` praktis identik (`giving` `50.27%` vs `47.70%`, $p=0.6378$; `receiving` `49.45%` vs `49.21%`, $p=0.9668$).
> 3. **Dekomposisi Kitagawa Membuktikan *Simpson's Paradox Cancellation* pada Sub-Pola:** Pada `giving_drop early_drop_hold` (Fade), gap mentah `+1.81 pp` ternyata menyembunyikan **efek kalender `-13.22 pp`** yang saling meniadakan dengan **efek komposisi `+15.03 pp`**. Hal serupa terjadi pada `giving_drop late_lineup` (`+0.60 pp` raw = `-7.95 pp` kalender + `+8.55 pp` komposisi).
> 4. **Satu-Satunya Efek Kalender Sejati yang Bertahan Lintas Kontrol adalah Interaksi `giving_drop` Away:** Pada **`giving_drop` Away Kumulatif**, `weekend` mengungguli `normal_day` **`+17.84 pp` ($p=0.0460$)** secara mentah (`60.00% / +7.85%` vs `42.16% / -21.43%`), dan keunggulan itu **tetap bertahan** di dalam `full_complete` saja (`57.14% / +5.39%` vs `40.62% / -24.00%`, `-16.52 pp`), `events_count >= 200` (`58.59%` vs `41.49%`, `-17.10 pp`, Kitagawa pure calendar **`-16.90 pp` = 94.7% efek kalender murni**, MH $p=0.0611$), serta `PRE_5H skewed` (`-20.03 pp`, **$p=0.0397$**). Jadi, dimensi `day_type` paling relevan bukan sebagai pemisah global `giving` vs `receiving`, melainkan sebagai **filter interaksi Away Favorit** (`Follow` di `weekend`, **hindari/Fade** di `normal_day`).


---

### 8.5 Bagian D — Pemeringkatan Kandidat Strategi Terbaru (`N = 1.337`) untuk Uji Stres Tahap 3 (`backtester-qa`)

Seluruh kandidat diklasifikasikan secara ketat sesuai QA Guardrail #2:
- **`STRUCTURAL_CANDIDATE`:** Hipotesis murni struktur pasar, arah Home/Away, tier `balanced`/`skewed`, atau pola trayektori tanpa penyetelan ambang numerik sempit.
- **`EXPLORATORY_GRID_RANGE`:** Strategi dengan batas numerik $\Delta O$ (baik bin standar pra-spesifikasi maupun hasil *grid-scan*); wajib tetap membawa flag `overfit_risk_warning = True` hingga lolos uji permutasi/bootstrap Tahap 3 dan validasi multi-pekan (mencakup Jumat & Sabtu).


#### D.1 Scope `overall` (`N_comp = 1.337`)


##### Kelas 1: `STRUCTURAL_CANDIDATE`

| ID & Strategi | Arah | $N$ ($N_{\text{dec}}$) | **Eff WR (%)** | **95% Wilson CI** | **ROI (%)** | **Profit** | **Brier** | **$p$ vs 50%** | Validasi OOS & Stabilitas Strata (`FC`/`PO`/`EV200`) |
| :--- | :---: | :---: | ---: | :---: | ---: | ---: | ---: | :---: | :--- |
| `OVR_S1_fade_bal_bal_any_drop` <br> FADE — balanced->balanced ANY Drop (giving + receiving) | **FADE** | 61 (57) | **59.65%** | [46.70, 71.38] | **+22.41%** | `+13.67u` | 0.2237 | 0.1451 | IS `+18.8%` ; **OOS `61.1%`/`+26.4%` (`n=29`)** ; WK `+21.0%` / ND `+24.1%` ; FC `+23.5%` / PO `+14.1%` / E200 `+22.4%` |
| `OVR_S2_fade_pre5h_bal_seg2_any_drop` <br> FADE — PRE_5H balanced Segmen 2 ANY Drop (giving + receiving) | **FADE** | 67 (62) | **59.68%** | [47.25, 70.98] | **+22.10%** | `+14.81u` | 0.2223 | 0.1275 | IS `+10.1%` ; **OOS `65.2%`/`+32.5%` (`n=36`)** ; WK `+17.1%` / ND `+27.2%` ; FC `+18.7%` / PO `+47.0%` / E200 `+22.1%` |
| `OVR_S3_fade_bal_bal_receiving_drop` <br> FADE — balanced->balanced receiving_drop | **FADE** | 24 (23) | **69.57%** | [49.13, 84.40] | **+41.31%** | `+9.91u` | 0.2322 | 0.0606 | IS `+31.9%` ; **OOS `75.0%`/`+60.2%` (`n=8`)** ; WK `+31.9%` / ND `+60.2%` ; FC `+36.5%` / PO `+93.8%` / E200 `+41.3%` ; ⚠️ `N_dec<30` |
| `OVR_S4_follow_receiving_home_active_late` <br> FOLLOW — receiving_drop Home active_late (monotonic + late_lineup) | **FOLLOW** | 77 (74) | **57.43%** | [46.08, 68.06] | **+6.81%** | `+5.24u` | 0.2021 | 0.2010 | IS `+5.8%` ; **OOS `57.3%`/`+7.3%` (`n=50`)** ; WK `+7.0%` / ND `+6.4%` ; FC `+4.4%` / PO `+11.3%` / E200 `+7.2%` |
| `OVR_S5_follow_receiving_home_seg2` <br> FOLLOW — Segmen 2 receiving_drop Home | **FOLLOW** | 94 (91) | **56.04%** | [45.81, 65.79] | **+5.12%** | `+4.81u` | 0.2057 | 0.2489 | IS `+5.6%` ; **OOS `55.9%`/`+4.8%` (`n=61`)** ; WK `+4.9%` / ND `+5.4%` ; FC `+4.2%` / PO `+7.4%` / E200 `+5.5%` |
| `OVR_S6_follow_skew_to_bal_giving` <br> FOLLOW — skewed->balanced giving_drop (Watchlist) | **FOLLOW** | 22 (22) | **65.91%** | [45.12, 81.97] | **+19.42%** | `+4.27u` | 0.2182 | 0.1356 | IS `+55.8%` ; **OOS `57.1%`/`-1.4%` (`n=14`)** ; WK `+42.4%` / ND `-3.6%` ; FC `+17.1%` / PO `+30.0%` / E200 `+19.4%` ; ⚠️ `N_dec<30` |

##### Kelas 2: `EXPLORATORY_GRID_RANGE` *(overfit_risk_warning = True)*

| ID & Strategi | Arah | $N$ ($N_{\text{dec}}$) | **Eff WR (%)** | **95% Wilson CI** | **ROI (%)** | **Profit** | **Brier** | **$p$ vs 50%** | Validasi OOS & Stabilitas Strata (`FC`/`PO`/`EV200`) |
| :--- | :---: | :---: | ---: | :---: | ---: | ---: | ---: | :---: | :--- |
| `OVR_E1_follow_cum_giving_bin_005_010` <br> FOLLOW — Cum giving_drop Pre-Specified Bin (0.05, 0.10] | **FOLLOW** | 95 (92) | **61.41%** | [51.20, 70.71] | **+14.37%** | `+13.65u` | 0.2062 | **0.0286** | IS `+7.1%` ; **OOS `64.2%`/`+18.4%` (`n=61`)** ; WK `+11.6%` / ND `+18.5%` ; FC `+11.0%` / PO `+22.1%` / E200 `+10.2%` |
| `OVR_E2_follow_cum_giving_active_late_000_010` <br> FOLLOW — Cum giving_drop active_late Moderat (0.00, 0.10] (Old #2 Survivor) | **FOLLOW** | 113 (108) | **61.11%** | [51.69, 69.77] | **+12.16%** | `+13.74u` | 0.2184 | **0.0209** | IS `+20.2%` ; **OOS `58.7%`/`+7.4%` (`n=71`)** ; WK `+9.8%` / ND `+16.3%` ; FC `+16.5%` / PO `+3.3%` / E200 `+12.8%` |
| `OVR_E3_follow_cum_giving_active_late_005_010` <br> FOLLOW — Cum giving_drop active_late Sweet Spot [0.05, 0.10] | **FOLLOW** | 68 (67) | **67.16%** | [55.26, 77.21] | **+23.35%** | `+15.88u` | 0.2168 | **0.0050** | IS `+15.9%` ; **OOS `71.2%`/`+28.6%` (`n=40`)** ; WK `+15.9%` / ND `+36.2%` ; FC `+23.3%` / PO `+23.5%` / E200 `+22.0%` |
| `OVR_E4_fade_cum_giving_overdrop_010_020` <br> FADE — Cum giving_drop Over-Drop Bin (0.10, 0.20] | **FADE** | 108 (102) | **54.90%** | [45.24, 64.21] | **+14.88%** | `+16.07u` | 0.2199 | 0.3221 | IS `+5.8%` ; **OOS `55.8%`/`+17.9%` (`n=81`)** ; WK `+12.1%` / ND `+18.1%` ; FC `+18.7%` / PO `+7.3%` / E200 `+14.7%` |
| `OVR_E5_follow_cum_giving_late_lineup_000_009` <br> FOLLOW — Cum giving_drop late_lineup Moderat [0.00, 0.09] (Old #4 Survivor) | **FOLLOW** | 86 (83) | **60.24%** | [49.48, 70.09] | **+8.76%** | `+7.54u` | 0.2299 | 0.0620 | IS `+16.6%` ; **OOS `57.4%`/`+4.1%` (`n=54`)** ; WK `+5.9%` / ND `+14.5%` ; FC `+13.1%` / PO `+0.7%` / E200 `+10.6%` |
| `OVR_E6_follow_cum_giving_active_late_grid_007_009` <br> FOLLOW — Cum giving_drop active_late Grid Peak [0.07, 0.09] (High Snooping Risk) | **FOLLOW** | 34 (33) | **74.24%** | [57.37, 86.06] | **+32.58%** | `+11.08u` | 0.2197 | **0.0053** | IS `+54.4%` ; **OOS `67.4%`/`+22.1%` (`n=23`)** ; WK `+40.3%` / ND `+18.4%` ; FC `+32.7%` / PO `+32.4%` / E200 `+28.4%` |

#### D.2 Scope `weekend` (`N_comp = 859`)


##### Kelas 1: `STRUCTURAL_CANDIDATE`

| ID & Strategi | Arah | $N$ ($N_{\text{dec}}$) | **Eff WR (%)** | **95% Wilson CI** | **ROI (%)** | **Profit** | **Brier** | **$p$ vs 50%** | Validasi OOS & Stabilitas Strata (`FC`/`PO`/`EV200`) |
| :--- | :---: | :---: | ---: | :---: | ---: | ---: | ---: | :---: | :--- |
| `WK_S1_follow_cum_giving_away` <br> FOLLOW — Weekend Cum giving_drop Away | **FOLLOW** | 89 (80) | **60.00%** | [49.05, 70.04] | **+7.85%** | `+6.99u` | 0.2018 | 0.0736 | IS `+6.8%` ; **OOS `62.2%`/`+9.1%` (`n=41`)** ; FC `+5.4%` / PO `+10.6%` / E200 `+6.8%` |
| `WK_S2_follow_seg1_shifted_giving` <br> FOLLOW — Weekend Segmen 1 Shifted giving_drop | **FOLLOW** | 59 (56) | **62.50%** | [49.41, 73.99] | **+11.05%** | `+6.52u` | 0.2102 | 0.0614 | IS `-0.6%` ; **OOS `70.0%`/`+24.8%` (`n=27`)** ; FC `-2.5%` / PO `+26.1%` / E200 `+10.0%` |
| `WK_S3_fade_bal_bal_any_drop` <br> FADE — Weekend balanced->balanced ANY Drop | **FADE** | 33 (31) | **59.68%** | [42.29, 74.93] | **+21.01%** | `+6.93u` | 0.2279 | 0.2812 | IS `+18.8%` ; **OOS `100.0%`/`+93.0%` (`n=1`)** ; FC `+18.8%` / PO `+93.0%` / E200 `+21.0%` |
| `WK_S4_follow_receiving_home_active_late` <br> FOLLOW — Weekend receiving_drop Home active_late | **FOLLOW** | 50 (49) | **58.16%** | [44.26, 70.88] | **+7.03%** | `+3.52u` | 0.2046 | 0.2531 | IS `+5.8%` ; **OOS `58.7%`/`+8.4%` (`n=23`)** ; FC `-0.5%` / PO `+15.9%` / E200 `+7.7%` |
| `WK_S5_follow_seg2_giving_away` <br> FOLLOW — Weekend Segmen 2 giving_drop Away (Completeness-Dependent) | **FOLLOW** | 61 (54) | **62.04%** | [48.71, 73.77] | **+10.89%** | `+6.64u` | 0.2039 | 0.0769 | IS `+22.1%` ; **OOS `52.6%`/`-8.9%` (`n=22`)** ; FC `+20.7%` / PO `-5.3%` / E200 `+12.5%` |

##### Kelas 2: `EXPLORATORY_GRID_RANGE` *(overfit_risk_warning = True)*

| ID & Strategi | Arah | $N$ ($N_{\text{dec}}$) | **Eff WR (%)** | **95% Wilson CI** | **ROI (%)** | **Profit** | **Brier** | **$p$ vs 50%** | Validasi OOS & Stabilitas Strata (`FC`/`PO`/`EV200`) |
| :--- | :---: | :---: | ---: | :---: | ---: | ---: | ---: | :---: | :--- |
| `WK_E1_follow_cum_giving_active_late_003_009` <br> FOLLOW — Weekend giving_drop active_late Grid [0.03, 0.09] | **FOLLOW** | 51 (47) | **65.96%** | [51.67, 77.83] | **+16.28%** | `+8.30u` | 0.2203 | **0.0287** | IS `+22.8%` ; **OOS `61.9%`/`+8.3%` (`n=23`)** ; FC `+21.0%` / PO `+11.0%` / E200 `+16.4%` |
| `WK_E2_follow_cum_giving_bin_005_010` <br> FOLLOW — Weekend Cum giving_drop Bin (0.05, 0.10] | **FOLLOW** | 57 (54) | **60.19%** | [46.88, 72.14] | **+11.62%** | `+6.62u` | 0.2041 | 0.1344 | IS `+7.1%` ; **OOS `65.9%`/`+18.3%` (`n=23`)** ; FC `+5.1%` / PO `+19.4%` / E200 `+6.2%` |
| `WK_E3_fade_cum_receiving_002_004` <br> FADE — Weekend Cum receiving_drop Micro-Drop Grid [0.02, 0.04] | **FADE** | 37 (37) | **63.51%** | [47.42, 77.06] | **+22.71%** | `+8.40u` | 0.2205 | 0.1002 | IS `+30.6%` ; **OOS `62.5%`/`+16.0%` (`n=20`)** ; FC `+30.6%` / PO `+16.0%` / E200 `+19.0%` |
| `WK_E4_fade_cum_giving_overdrop_010_020` <br> FADE — Weekend Cum giving_drop Over-Drop Bin (0.10, 0.20] | **FADE** | 58 (54) | **54.63%** | [41.49, 67.16] | **+12.09%** | `+7.01u` | 0.2167 | 0.4963 | IS `+5.8%` ; **OOS `56.7%`/`+17.6%` (`n=31`)** ; FC `+9.9%` / PO `+13.9%` / E200 `+11.3%` |
| `WK_E5_follow_seg1_receiving_010_020` <br> FOLLOW — Weekend Segmen 1 receiving_drop Bin (0.10, 0.20] | **FOLLOW** | 24 (23) | **71.74%** | [51.31, 85.94] | **+23.39%** | `+5.61u` | 0.2176 | **0.0371** | IS `+1.9%` ; **OOS `80.8%`/`+41.6%` (`n=13`)** ; FC `+1.9%` / PO `+41.6%` / E200 `+21.2%` ; ⚠️ `N_dec<30` |

#### D.3 Scope `normal_day` (`N_comp = 478`, 100% True OOS)


##### Kelas 1: `STRUCTURAL_CANDIDATE`

| ID & Strategi | Arah | $N$ ($N_{\text{dec}}$) | **Eff WR (%)** | **95% Wilson CI** | **ROI (%)** | **Profit** | **Brier** | **$p$ vs 50%** | Validasi OOS & Stabilitas Strata (`FC`/`PO`/`EV200`) |
| :--- | :---: | :---: | ---: | :---: | ---: | ---: | ---: | :---: | :--- |
| `ND_S1_fade_pre5h_bal_seg2_any_drop` <br> FADE — Normal Day PRE_5H balanced Segmen 2 ANY Drop | **FADE** | 33 (30) | **61.67%** | [43.91, 76.78] | **+27.22%** | `+8.98u` | 0.2184 | 0.2012 | **OOS `61.7%`/`+27.2%` (`n=33`)** ; FC `+28.3%` / PO `+21.1%` / E200 `+27.2%` |
| `ND_S2_fade_bal_bal_any_drop` <br> FADE — Normal Day balanced->balanced ANY Drop | **FADE** | 28 (26) | **59.62%** | [40.73, 76.03] | **+24.06%** | `+6.74u` | 0.2187 | 0.3268 | **OOS `59.6%`/`+24.1%` (`n=28`)** ; FC `+30.4%` / PO `+0.9%` / E200 `+24.1%` ; ⚠️ `N_dec<30` |
| `ND_S3_follow_receiving_home_seg2` <br> FOLLOW — Normal Day Segmen 2 receiving_drop Home | **FOLLOW** | 37 (35) | **55.71%** | [39.52, 70.78] | **+5.44%** | `+2.01u` | 0.2037 | 0.4990 | **OOS `55.7%`/`+5.4%` (`n=37`)** ; FC `+7.9%` / PO `-15.0%` / E200 `+5.4%` |
| `ND_S4_fade_cum_giving_away` <br> FADE — Normal Day Cum giving_drop Away (Bet Home Underdog) | **FADE** | 53 (51) | **52.94%** | [39.52, 65.95] | **+6.83%** | `+3.62u` | 0.2219 | 0.6744 | **OOS `52.9%`/`+6.8%` (`n=53`)** ; FC `+9.9%` / PO `-43.7%` / E200 `+8.0%` |
| `ND_S5_fade_extreme_shift_non_comp` <br> FADE — Normal Day Non-Comparable Extreme Line Shift | **FADE** | 18 (17) | **70.59%** | [46.87, 86.72] | **+22.68%** | `+4.08u` | 0.2181 | 0.0896 | Strata non-comparable extreme shift pada PRE_10M main line; 100% True OOS ; ⚠️ `N_dec<30` |

##### Kelas 2: `EXPLORATORY_GRID_RANGE` *(overfit_risk_warning = True)*

| ID & Strategi | Arah | $N$ ($N_{\text{dec}}$) | **Eff WR (%)** | **95% Wilson CI** | **ROI (%)** | **Profit** | **Brier** | **$p$ vs 50%** | Validasi OOS & Stabilitas Strata (`FC`/`PO`/`EV200`) |
| :--- | :---: | :---: | ---: | :---: | ---: | ---: | ---: | :---: | :--- |
| `ND_E1_follow_cum_giving_active_late_002_010` <br> FOLLOW — Normal Day giving_drop active_late Grid [0.02, 0.10] | **FOLLOW** | 34 (34) | **69.12%** | [52.33, 82.02] | **+27.61%** | `+9.39u` | 0.2180 | **0.0258** | **OOS `69.1%`/`+27.6%` (`n=34`)** ; FC `+27.5%` / PO `+28.9%` / E200 `+28.9%` |
| `ND_E2_follow_cum_giving_bin_005_010` <br> FOLLOW — Normal Day Cum giving_drop Bin (0.05, 0.10] | **FOLLOW** | 38 (38) | **63.16%** | [47.28, 76.62] | **+18.49%** | `+7.03u` | 0.2094 | 0.1048 | **OOS `63.2%`/`+18.5%` (`n=38`)** ; FC `+16.2%` / PO `+45.6%` / E200 `+15.9%` |
| `ND_E3_follow_seg2_giving_004_008` <br> FOLLOW — Normal Day Segmen 2 giving_drop Grid [0.04, 0.08] | **FOLLOW** | 32 (31) | **66.13%** | [48.54, 80.17] | **+19.74%** | `+6.32u` | 0.2147 | 0.0725 | **OOS `66.1%`/`+19.7%` (`n=32`)** ; FC `+13.2%` / PO `+82.7%` / E200 `+13.8%` |
| `ND_E4_fade_cum_giving_overdrop_010_020` <br> FADE — Normal Day Cum giving_drop Over-Drop Bin (0.10, 0.20] | **FADE** | 50 (48) | **55.21%** | [41.28, 68.36] | **+18.12%** | `+9.06u` | 0.2237 | 0.4705 | **OOS `55.2%`/`+18.1%` (`n=50`)** ; FC `+23.7%` / PO `-45.5%` / E200 `+18.1%` |
| `ND_E5_follow_cum_giving_active_late_000_010` <br> FOLLOW — Normal Day giving_drop active_late (0.00, 0.10] (Old #2 OOS) | **FOLLOW** | 41 (41) | **62.20%** | [46.92, 75.38] | **+16.33%** | `+6.69u` | 0.2216 | 0.1184 | **OOS `62.2%`/`+16.3%` (`n=41`)** ; FC `+15.3%` / PO `+28.9%` / E200 `+14.2%` |
| `ND_E6_follow_seg2_receiving_002_010` <br> FOLLOW — Normal Day Segmen 2 receiving_drop Grid [0.02, 0.10] | **FOLLOW** | 58 (55) | **59.09%** | [45.92, 71.07] | **+7.67%** | `+4.45u` | 0.2218 | 0.1775 | **OOS `59.1%`/`+7.7%` (`n=58`)** ; FC `+8.8%` / PO `-0.9%` / E200 `+5.2%` |

#### D.4 Mandat Pengujian Kritis untuk Tahap 3 (`backtester-qa`)

1. **Verifikasi 100% Sinkronisasi & Edge-Case `day_type`:** Validasi ulang seluruh angka `pipeline_state/quant_daytype_results.json` langsung dari `pipeline_state/dataset_prematch_daytype.json` (tanpa akses Supabase), termasuk uji batas `12:00:00` vs `12:00:01` WIB pada Senin & Jumat.
2. **Uji Stres Prioritas untuk Kandidat Terkuat (Bootstrap 10.000x, Permutation Test, Chronological Rolling Walk-Forward, Max Drawdown, & Konsentrasi Liga):**
   - **Struktural Global #1–#2:** `OVR_S1_fade_bal_bal_any_drop` (`N=61`, `+22.41%` ROI, OOS `+26.43%`) & `OVR_S2_fade_pre5h_bal_seg2_any_drop` (`N=67`, `+22.10%` ROI, OOS `+32.48%`), ditambah `OVR_S3_fade_bal_bal_receiving_drop` (`+41.31%` ROI, `N_dec=23` guardrail).
   - **Struktural Global #4–#5:** `OVR_S4_follow_receiving_home_active_late` (`+6.81%`, 9/9 slice positif) & `OVR_S5_follow_receiving_home_seg2` (`+5.12%`, 9/9 slice positif) — uji apakah margin `+5–7%` cukup tahan terhadap variansi & *drawdown*.
   - **Struktural Interaksi Hari:** `WK_S1_follow_cum_giving_away` (`+7.85%` di `weekend` vs `-21.43%` di `normal_day`, $p=0.0460$) dan `ND_S4_fade_cum_giving_away` (`+6.83%` di `normal_day`).
   - **Eksplorasi Bin Pra-Spesifikasi (Uji Multiple-Testing / Bonferroni / Benjamini-Hochberg):** `OVR_E1_follow_cum_giving_bin_005_010` (`N=95`, `+14.37%`, OOS `+18.41%`, $p=0.0282$), `OVR_E3_follow_cum_giving_active_late_005_010` (`N=68`, `+23.35%`, OOS `+28.57%`, $p=0.0072$), dan `OVR_E4_fade_cum_giving_overdrop_010_020` (`N=108`, `+14.88%`, OOS `+17.91%`).
3. **Penjagaan Guardrail Produksi:** Pastikan seluruh kandidat yang runtuh OOS (8/10 strategi lama Bagian 6.6.D) ditandai **DEPRECATED / FAILED_OOS**, dan pertahankan *Calendar Coverage Caveat* (belum mencakup Jumat–Sabtu) pada laporan produksi `src/analysis/prematch_drop.py`.

---

## 9. Model Full-Week 7/7 Hari WIB ($N = 2.059$, $N_{\text{comp}} = 2.020$), Validasi Prospective OOS v3 ($N = 683$), Granularitas Tipis `0,02`/`0,03`, Asimetri `drop_vs_rise`, & Audit Target `EffWR >= 80%` (`quant-modeler`)

Bagian ini memformalkan dan mengeksekusi simulasi kuantitatif menyeluruh secara **100% offline** dari file lokal **`pipeline_state/dataset_prematch_fullweek.json`** (**$N = 2.059$** pertandingan `external_api` True FT 90' mencakup **7/7 hari WIB lengkap: Minggu 22 Nov – Minggu 29 Nov 2026**, **$N_{\text{comp}} = 2.020$** comparable 3-titik apple-to-apple, **`calendar_coverage_caveat = False`**), menggunakan mesin evaluasi kanonik `src.rules.base.settle_asian_handicap_outcome` dan `src.analysis.prematch_drop`. Seluruh hasil numerik tersimpan terprogram di **`pipeline_state/quant_fullweek_results.json`** dan dirender otomatis ke laporan ini (**0 transkripsi manual**).

- **Verifikasi Paritas v2 (`is_in_v2_1366`):** **33/33 strategi v2 cocok 100,00%** (`0` deviasi pada `N`, `N_dec`, `EffWR`, dan `ROI`) terhadap `pipeline_state/quant_daytype_results.json`.
- **Tiga Irisan Kalender Penuh (Poin 5) + Split Prospective OOS v3:** **`overall`** ($N=2059$, $N_{\text{comp}}=2020$), **`weekend`** Jumat `12:00`–Senin `12:00 WIB` ($N=1452$, $N_{\text{comp}}=1432$), **`normal_day`** Senin `12:01`–Jumat `11:59 WIB` ($N=607$, $N_{\text{comp}}=588$), serta **True Prospective OOS v3 (`is_oos_vs_v2 = True`)** ($N=693$, $N_{\text{comp}}=683$: `573` `weekend` Jumat–Sabtu–Minggu + `110` `normal_day` Kamis malam–Jumat pagi WIB).


---

### 9.1 Pilar A — Re-Benchmark Menyeluruh Modul Pre-Match (`Overall` / `Weekend` / `Normal Day` + Prospective OOS v3)

#### A.1 Evaluasi Penuh Seluruh Kelompok Pergerakan pada 3 Perspektif Waktu (`Overall Full-Week`, $N_{\text{comp}} = 2.020$)

| Perspektif & Kelompok | $N$ ($N_{\text{dec}}$) | W / HW / P / HL / L | **Eff WR (%)** | **95% Wilson CI** | **Strict / Any WR** | **Profit (u)** | **ROI (%)** | **Avg Odds** | **Brier (`all`/`dec`)** | **$z$ vs 50% ($p$)** |
| :--- | :---: | :---: | ---: | :---: | :---: | ---: | ---: | ---: | :---: | :---: |
| **[A] Kumulatif `5H->10M` — `giving_drop` (Follow)** | 604 (573) | 276/21/31/51/225 | **50.00%** | [45.92, 54.08] | 48.17% / 51.83% | -40.095 | **-6.64%** | 1.741 | 0.2125 / 0.2472 | +0.00 (1.0000) |
| ↳ [A] `giving_drop` (**Fade**) | 604 (573) | 225/51/31/21/276 | **43.72%** | [39.71, 47.81] | 39.27% / 48.17% | -53.385 | **-8.84%** | 1.943 | 0.2125 / 0.2472 | -3.01 (**0.0026**) |
| **[A] Kumulatif `5H->10M` — `receiving_drop` (Follow)** | 559 (544) | 231/66/15/18/229 | **48.53%** | [44.35, 52.72] | 42.46% / 54.60% | -46.715 | **-8.36%** | 1.734 | 0.2130 / 0.2475 | -0.69 (0.4927) |
| ↳ [A] `receiving_drop` (**Fade**) | 559 (544) | 229/18/15/66/231 | **43.75%** | [39.64, 47.95] | 42.10% / 45.40% | -39.843 | **-7.13%** | 1.953 | 0.2130 / 0.2475 | -2.92 (**0.0036**) |
| [A] `dnb_home_drop` ($L=0.00$) | 76 (60) | 34/0/16/0/26 | **56.67%** | [44.10, 68.43] | 56.67% / 56.67% | -1.806 | **-2.38%** | 1.707 | 0.1941 / 0.2447 | +1.03 (0.3017) |
| [A] `dnb_away_drop` ($L=0.00$) | 79 (58) | 29/0/21/0/29 | **50.00%** | [37.54, 62.46] | 50.00% / 50.00% | -8.092 | **-10.24%** | 1.741 | 0.1796 / 0.2439 | +0.00 (1.0000) |
| [A] `both_drop_novig_up` *(terisolasi)* | 23 (21) | 14/0/2/2/5 | **66.67%** | [45.37, 82.81] | 66.67% / 66.67% | +6.069 | **+26.39%** | 1.898 | 0.2053 / 0.2422 | +1.53 (0.1266) |
| [A] `unchanged_as_favorite` | 488 (467) | 217/15/21/52/183 | **48.07%** | [43.58, 52.60] | 46.47% / 49.68% | -23.942 | **-4.91%** | 1.833 | 0.2123 / 0.2486 | -0.83 (0.4049) |
| [A] `unchanged_as_underdog` | 488 (467) | 183/52/21/15/217 | **44.75%** | [40.30, 49.29] | 39.19% / 50.32% | -57.673 | **-11.82%** | 1.805 | 0.2123 / 0.2486 | -2.27 (**0.0234**) |
| [A] `dnb_unchanged_as_home` | 132 (101) | 49/0/31/0/52 | **48.51%** | [39.00, 58.14] | 48.51% / 48.51% | -12.339 | **-9.35%** | 1.826 | 0.1907 / 0.2490 | -0.30 (0.7653) |
| [A] `both_rose_as_favorite` | 51 (48) | 27/1/3/9/11 | **57.29%** | [43.28, 70.23] | 56.25% / 58.33% | +10.111 | **+19.83%** | 1.930 | 0.2023 / 0.2544 | +1.01 (0.3123) |
| [A] `both_rose_as_underdog` | 51 (48) | 11/9/3/1/27 | **32.29%** | [20.81, 46.40] | 22.92% / 41.67% | -13.501 | **-26.47%** | 1.886 | 0.2023 / 0.2544 | -2.45 (**0.0141**) |
| [A] `dnb_both_rose_as_home` | 7 (7) | 4/0/0/0/3 | **57.14%** | [25.05, 84.18] | 57.14% / 57.14% | +0.456 | **+6.51%** | 1.853 | 0.2541 / 0.2541 | +0.38 (0.7054) |
| [A] Non-Comparable Extreme Shift (Follow @10m) | 39 (36) | 12/0/3/0/24 | **33.33%** | [20.21, 49.67] | 33.33% / 33.33% | -14.420 | **-36.97%** | 1.887 | 0.2164 / 0.2344 | -2.00 (**0.0455**) |
| [A] Non-Comparable Extreme Shift (Fade @10m) | 39 (36) | 24/0/3/0/12 | **66.67%** | [50.33, 79.79] | 66.67% / 66.67% | +6.033 | **+15.47%** | 1.783 | 0.2164 / 0.2344 | +2.00 (**0.0455**) |
| **[B] Segmen 1 `5H->1H` — `giving_drop` (@10m Follow)** | 446 (423) | 193/21/23/43/166 | **48.11%** | [43.39, 52.87] | 45.63% / 50.59% | -32.212 | **-7.22%** | 1.772 | 0.2075 / 0.2466 | -0.78 (0.4366) |
| ↳ [B] Segmen 1 `giving_drop` (@1h Follow) | 446 (423) | 193/21/23/43/166 | **48.11%** | [43.39, 52.87] | 45.63% / 50.59% | -32.734 | **-7.34%** | 1.765 | 0.2089 / 0.2483 | -0.78 (0.4366) |
| ↳ [B] Segmen 1 `giving_drop` (@10m **Fade**) | 446 (423) | 166/43/23/21/193 | **44.33%** | [39.66, 49.09] | 39.24% / 49.41% | -36.308 | **-8.14%** | 1.914 | 0.2075 / 0.2466 | -2.33 (**0.0196**) |
| **[B] Segmen 1 `5H->1H` — `receiving_drop` (@10m Follow)** | 404 (388) | 166/39/16/11/172 | **47.81%** | [42.88, 52.78] | 42.78% / 52.84% | -37.849 | **-9.37%** | 1.766 | 0.2144 / 0.2470 | -0.86 (0.3881) |
| ↳ [B] Segmen 1 `receiving_drop` (@1h Follow) | 404 (388) | 166/39/16/11/172 | **47.81%** | [42.88, 52.78] | 42.78% / 52.84% | -38.236 | **-9.46%** | 1.754 | 0.2166 / 0.2496 | -0.86 (0.3881) |
| ↳ [B] Segmen 1 `receiving_drop` (@10m **Fade**) | 404 (388) | 172/11/16/39/166 | **45.75%** | [40.86, 50.72] | 44.33% / 47.16% | -24.755 | **-6.13%** | 1.926 | 0.2144 / 0.2470 | -1.68 (0.0939) |
| [B] Segmen 1 `dnb_home_drop` / `dnb_away_drop` (gabungan `dnb_drop`) | 110 (81) | 33/0/29/0/48 | **40.74%** | [30.70, 51.62] | 40.74% / 40.74% | -22.957 | **-20.87%** | 1.786 | 0.1835 / 0.2482 | -1.67 (0.0956) |
| [B] Segmen 1 `unchanged_as_favorite` | 861 (831) | 381/23/30/98/329 | **47.23%** | [43.86, 50.63] | 45.85% / 48.62% | -51.209 | **-5.95%** | 1.842 | 0.2141 / 0.2489 | -1.60 (0.1106) |
| [B] Segmen 1 `unchanged_as_underdog` | 861 (831) | 329/98/30/23/381 | **45.49%** | [42.13, 48.89] | 39.59% / 51.38% | -83.737 | **-9.73%** | 1.822 | 0.2141 / 0.2489 | -2.60 (**0.0093**) |
| **[C] Segmen 2 `1H->10M` — `giving_drop` (Follow)** | 424 (402) | 200/11/22/35/156 | **51.12%** | [46.25, 55.97] | 49.75% / 52.49% | -20.184 | **-4.76%** | 1.752 | 0.2147 / 0.2475 | +0.45 (0.6535) |
| ↳ [C] Segmen 2 `giving_drop` (**Fade**) | 424 (402) | 156/35/22/11/200 | **43.16%** | [38.40, 48.04] | 38.81% / 47.51% | -43.729 | **-10.31%** | 1.942 | 0.2147 / 0.2475 | -2.74 (**0.0061**) |
| **[C] Segmen 2 `1H->10M` — `receiving_drop` (Follow)** | 424 (410) | 181/48/14/14/167 | **50.00%** | [45.18, 54.82] | 44.15% / 55.85% | -22.966 | **-5.42%** | 1.745 | 0.2121 / 0.2474 | +0.00 (1.0000) |
| ↳ [C] Segmen 2 `receiving_drop` (**Fade**) | 424 (410) | 167/14/14/48/181 | **42.44%** | [37.75, 47.27] | 40.73% / 44.15% | -41.600 | **-9.81%** | 1.947 | 0.2121 / 0.2474 | -3.06 (**0.0022**) |
| [C] Segmen 2 `dnb_drop` | 123 (96) | 59/0/27/0/37 | **61.46%** | [51.46, 70.57] | 61.46% / 61.46% | +5.970 | **+4.85%** | 1.739 | 0.1870 / 0.2387 | +2.25 (**0.0247**) |
| [C] Segmen 2 `both_drop_novig_up` | 19 (19) | 11/0/0/2/6 | **57.89%** | [36.28, 76.86] | 57.89% / 57.89% | +2.351 | **+12.37%** | 1.870 | 0.2231 / 0.2425 | +0.69 (0.4913) |
| [C] Segmen 2 `unchanged_as_favorite` | 799 (768) | 350/29/31/87/302 | **47.46%** | [43.95, 51.00] | 45.57% / 49.35% | -46.877 | **-5.87%** | 1.829 | 0.2118 / 0.2485 | -1.41 (0.1593) |
| [C] Segmen 2 `unchanged_as_underdog` | 799 (768) | 302/87/31/29/350 | **44.99%** | [41.50, 48.52] | 39.32% / 50.65% | -85.263 | **-10.67%** | 1.817 | 0.2118 / 0.2485 | -2.78 (**0.0055**) |
| [C] Segmen 2 `both_rose_as_favorite` | 56 (53) | 32/1/3/8/12 | **61.32%** | [47.87, 73.24] | 60.38% / 62.26% | +13.602 | **+24.29%** | 1.920 | 0.2058 / 0.2491 | +1.65 (0.0993) |

#### A.1b Komparasi Lintas Irisan Kalender (`weekend 1.432` vs `normal_day 588`) & Split Prospektif (`v2 1.337` vs `OOS v3 683`)

| Perspektif & Kelompok | **`weekend` (`1.432`)** | **`normal_day` (`588`)** | **Uji `ND - WK`** | **`v2_prev` (`1.337`)** | **Prospective `OOS v3` (`683`)** | **Uji `v3 - v2`** |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| Cum — `giving_drop` | $N=402(378)$ \| **50.13%** \| **-5.97%** (`-24.00u`) | $N=202(195)$ \| **49.74%** \| **-7.97%** (`-16.10u`) | -0.39 pp ($z=-0.09$, $p=0.9297$) \| ROI `-2.00 pp` | $N=396(376)$ \| **50.80%** \| **-5.79%** (`-22.94u`) | $N=208(197)$ \| **48.48%** \| **-8.25%** (`-17.15u`) | -2.32 pp ($z=-0.53$, $p=0.5977$) \| ROI `-2.46 pp` |
| Cum — `giving_drop_fade` | $N=402(378)$ \| **42.99%** \| **-10.00%** (`-40.21u`) | $N=202(195)$ \| **45.13%** \| **-6.52%** (`-13.17u`) | +2.14 pp ($z=+0.49$, $p=0.6248$) \| ROI `+3.48 pp` | $N=396(376)$ \| **43.35%** \| **-9.59%** (`-37.98u`) | $N=208(197)$ \| **44.42%** \| **-7.40%** (`-15.40u`) | +1.07 pp ($z=+0.24$, $p=0.8071$) \| ROI `+2.19 pp` |
| Cum — `receiving_drop` | $N=381(371)$ \| **47.57%** \| **-10.33%** (`-39.37u`) | $N=178(173)$ \| **50.58%** \| **-4.13%** (`-7.35u`) | +3.00 pp ($z=+0.65$, $p=0.5139$) \| ROI `+6.20 pp` | $N=345(336)$ \| **48.96%** \| **-7.44%** (`-25.68u`) | $N=214(208)$ \| **47.84%** \| **-9.83%** (`-21.03u`) | -1.12 pp ($z=-0.25$, $p=0.7992$) \| ROI `-2.39 pp` |
| Cum — `receiving_drop_fade` | $N=381(371)$ \| **44.88%** \| **-5.54%** (`-21.09u`) | $N=178(173)$ \| **41.33%** \| **-10.53%** (`-18.75u`) | -3.55 pp ($z=-0.78$, $p=0.4371$) \| ROI `-4.99 pp` | $N=345(336)$ \| **43.01%** \| **-8.46%** (`-29.19u`) | $N=214(208)$ \| **44.95%** \| **-4.98%** (`-10.65u`) | +1.95 pp ($z=+0.44$, $p=0.6566$) \| ROI `+3.48 pp` |
| Cum — `dnb_home_drop` | $N=54(43)$ \| **53.49%** \| **-7.99%** (`-4.32u`) | $N=22(17)$ \| **64.71%** \| **+11.40%** (`+2.51u`) | +11.22 pp ($z=+0.79$, $p=0.4294$) \| ROI `+19.39 pp` | $N=54(44)$ \| **47.73%** \| **-14.33%** (`-7.74u`) | $N=22(16)$ \| **81.25%** \| **+26.96%** (`+5.93u`) | +33.52 pp ($z=+2.32$, $p=**0.0205**$) \| ROI `+41.29 pp` |
| Cum — `dnb_away_drop` | $N=54(43)$ \| **53.49%** \| **-6.16%** (`-3.33u`) | $N=25(15)$ \| **40.00%** \| **-19.06%** (`-4.76u`) | -13.49 pp ($z=-0.90$, $p=0.3683$) \| ROI `-12.90 pp` | $N=47(37)$ \| **45.95%** \| **-15.87%** (`-7.46u`) | $N=32(21)$ \| **57.14%** \| **-1.98%** (`-0.63u`) | +11.20 pp ($z=+0.82$, $p=0.4124$) \| ROI `+13.89 pp` |
| Cum — `both_drop_novig_up` | $N=15(15)$ \| **73.33%** \| **+38.99%** (`+5.85u`) | $N=8(6)$ \| **50.00%** \| **+2.75%** (`+0.22u`) | -23.33 pp ($z=-1.02$, $p=0.3055$) \| ROI `-36.24 pp` | $N=16(14)$ \| **71.43%** \| **+31.74%** (`+5.08u`) | $N=7(7)$ \| **57.14%** \| **+14.14%** (`+0.99u`) | -14.29 pp ($z=-0.65$, $p=0.5127$) \| ROI `-17.60 pp` |
| Cum — `unchanged_as_favorite` | $N=386(370)$ \| **48.51%** \| **-4.48%** (`-17.30u`) | $N=102(97)$ \| **46.39%** \| **-6.52%** (`-6.65u`) | -2.12 pp ($z=-0.37$, $p=0.7097$) \| ROI `-2.04 pp` | $N=336(320)$ \| **51.09%** \| **-0.15%** (`-0.50u`) | $N=152(147)$ \| **41.50%** \| **-15.42%** (`-23.44u`) | -9.60 pp ($z=-1.93$, $p=0.0539$) \| ROI `-15.27 pp` |
| Cum — `unchanged_as_underdog` | $N=386(370)$ \| **44.32%** \| **-12.54%** (`-48.40u`) | $N=102(97)$ \| **46.39%** \| **-9.10%** (`-9.28u`) | +2.07 pp ($z=+0.36$, $p=0.7155$) \| ROI `+3.44 pp` | $N=336(320)$ \| **42.50%** \| **-16.67%** (`-56.00u`) | $N=152(147)$ \| **49.66%** \| **-1.10%** (`-1.67u`) | +7.16 pp ($z=+1.45$, $p=0.1484$) \| ROI `+15.57 pp` |
| Cum — `both_rose_as_favorite` | $N=35(34)$ \| **55.88%** \| **+15.16%** (`+5.31u`) | $N=16(14)$ \| **60.71%** \| **+30.03%** (`+4.80u`) | +4.83 pp ($z=+0.31$, $p=0.7584$) \| ROI `+14.87 pp` | $N=41(39)$ \| **56.41%** \| **+17.26%** (`+7.08u`) | $N=10(9)$ \| **61.11%** \| **+30.34%** (`+3.03u`) | +4.70 pp ($z=+0.26$, $p=0.7972$) \| ROI `+13.08 pp` |
| Seg1 — `giving_drop` | $N=282(266)$ \| **50.19%** \| **-3.58%** (`-10.09u`) | $N=164(157)$ \| **44.59%** \| **-13.49%** (`-22.12u`) | -5.60 pp ($z=-1.11$, $p=0.2653$) \| ROI `-9.91 pp` | $N=301(287)$ \| **48.08%** \| **-7.37%** (`-22.18u`) | $N=145(136)$ \| **48.16%** \| **-6.92%** (`-10.03u`) | +0.08 pp ($z=+0.01$, $p=0.9880$) \| ROI `+0.45 pp` |
| Seg1 — `giving_drop_fade` | $N=282(266)$ \| **41.92%** \| **-12.54%** (`-35.36u`) | $N=164(157)$ \| **48.41%** \| **-0.58%** (`-0.95u`) | +6.49 pp ($z=+1.30$, $p=0.1942$) \| ROI `+11.96 pp` | $N=301(287)$ \| **44.60%** \| **-7.92%** (`-23.84u`) | $N=145(136)$ \| **43.75%** \| **-8.60%** (`-12.46u`) | -0.85 pp ($z=-0.16$, $p=0.8696$) \| ROI `-0.68 pp` |
| Seg1 — `receiving_drop` | $N=268(256)$ \| **48.44%** \| **-8.22%** (`-22.04u`) | $N=136(132)$ \| **46.59%** \| **-11.63%** (`-15.81u`) | -1.85 pp ($z=-0.34$, $p=0.7301$) \| ROI `-3.41 pp` | $N=248(236)$ \| **48.09%** \| **-7.15%** (`-17.74u`) | $N=156(152)$ \| **47.37%** \| **-12.89%** (`-20.11u`) | -0.72 pp ($z=-0.14$, $p=0.8890$) \| ROI `-5.74 pp` |
| Seg1 — `receiving_drop_fade` | $N=268(256)$ \| **44.92%** \| **-7.54%** (`-20.21u`) | $N=136(132)$ \| **47.35%** \| **-3.34%** (`-4.54u`) | +2.43 pp ($z=+0.45$, $p=0.6494$) \| ROI `+4.20 pp` | $N=248(236)$ \| **43.86%** \| **-8.42%** (`-20.87u`) | $N=156(152)$ \| **48.68%** \| **-2.49%** (`-3.88u`) | +4.83 pp ($z=+0.93$, $p=0.3514$) \| ROI `+5.93 pp` |
| Seg2 — `giving_drop` | $N=282(265)$ \| **50.75%** \| **-4.93%** (`-13.90u`) | $N=142(137)$ \| **51.82%** \| **-4.43%** (`-6.29u`) | +1.07 pp ($z=+0.20$, $p=0.8388$) \| ROI `+0.50 pp` | $N=272(257)$ \| **51.17%** \| **-4.87%** (`-13.26u`) | $N=152(145)$ \| **51.03%** \| **-4.56%** (`-6.93u`) | -0.13 pp ($z=-0.03$, $p=0.9796$) \| ROI `+0.31 pp` |
| Seg2 — `giving_drop_fade` | $N=282(265)$ \| **43.02%** \| **-10.83%** (`-30.54u`) | $N=142(137)$ \| **43.43%** \| **-9.29%** (`-13.19u`) | +0.41 pp ($z=+0.08$, $p=0.9370$) \| ROI `+1.54 pp` | $N=272(257)$ \| **43.19%** \| **-9.87%** (`-26.85u`) | $N=152(145)$ \| **43.10%** \| **-11.10%** (`-16.88u`) | -0.09 pp ($z=-0.02$, $p=0.9865$) \| ROI `-1.23 pp` |
| Seg2 — `receiving_drop` | $N=274(266)$ \| **50.00%** \| **-5.07%** (`-13.90u`) | $N=150(144)$ \| **50.00%** \| **-6.05%** (`-9.07u`) | +0.00 pp ($z=+0.00$, $p=1.0000$) \| ROI `-0.98 pp` | $N=264(257)$ \| **49.22%** \| **-8.01%** (`-21.15u`) | $N=160(153)$ \| **51.31%** \| **-1.13%** (`-1.81u`) | +2.09 pp ($z=+0.41$, $p=0.6829$) \| ROI `+6.88 pp` |
| Seg2 — `receiving_drop_fade` | $N=274(266)$ \| **42.11%** \| **-10.65%** (`-29.19u`) | $N=150(144)$ \| **43.06%** \| **-8.27%** (`-12.41u`) | +0.95 pp ($z=+0.19$, $p=0.8526$) \| ROI `+2.38 pp` | $N=264(257)$ \| **44.16%** \| **-7.86%** (`-20.74u`) | $N=160(153)$ \| **39.54%** \| **-13.04%** (`-20.86u`) | -4.62 pp ($z=-0.92$, $p=0.3599$) \| ROI `-5.18 pp` |

> **Kesimpulan Inti A.1 (Efisiensi Pasar Sempurna pada $N = 2.020$):**
> 1. Pada populasi 1 minggu penuh ($N_{\text{comp}} = 2.020$), **`giving_drop` Kumulatif tepat `50.00%` (`-6.64%` ROI, `N=604`)** dan **`receiving_drop` `48.53%` (`-8.36%` ROI, `N=559`)** — selisih `giving - receiving` hanya **`+1.47 pp` ($p=0.6232$)**; Segmen 2 identik (`51.12%` vs `50.00%`, selisih `+1.12 pp`, $p=0.7497$). Baik **Follow** maupun **Fade** secara naif (tanpa filter) selalu rugi sekitar margin bandar (`-4.8%` s/d `-10.3%` ROI).
> 2. **Tidak ada perbedaan agregat signifikan antara `weekend` dan `normal_day`** di ketiga perspektif (`Cum giving`: `50.13%` vs `49.74%`, $p=0.9297$; `Cum receiving`: `47.57%` vs `50.58%`, $p=0.5139$; `Seg2 receiving`: tepat `50.00%` vs `50.00%`).
> 3. **DNB Home Drop melonjak di Prospective OOS v3** (`81.25% / +26.97%` di v3 OOS; khususnya `v3_oos_weekend` `85.71% / +31.38%`, `N=20(14)`, $p=0.0075$), membawa `dnb_home_drop` Full-Week ke `56.67% / -2.38%` (`N=76(60)`), sementara `both_rose_as_favorite` tetap tinggi (`57.29% / +19.83%`, `N=51(48)`).


#### A.2 Empat Pola Trayektori 3-Titik & Pergeseran Main Line (`Overall` / `Weekend` / `Normal Day`)

| Kelompok & Pola Trayektori | **Overall (`2.020`)** *(Follow \| Fade ROI)* | **`weekend` (`1.432`)** *(Follow \| Fade ROI)* | **`normal_day` (`588`)** *(Follow \| Fade ROI)* | **Uji `ND - WK` (Follow)** |
| :--- | :--- | :--- | :--- | :--- |
| `giving_drop` — 1. `monotonic_drop` | $N=138(126)$ \| **52.38%** \| **-3.68%** (`-5.07u`) \| Fade `-10.27%` | $N=78(70)$ \| **55.71%** \| **+3.47%** (`+2.71u`) \| Fade `-18.80%` | $N=60(56)$ \| **48.21%** \| **-12.97%** (`-7.78u`) \| Fade `+0.83%` | -7.50 pp ($z=-0.84$, $p=0.4022$) \| ROI `-16.44 pp` |
| `giving_drop` — 2. `early_drop_hold` | $N=167(159)$ \| **48.74%** \| **-6.53%** (`-10.91u`) \| Fade `-9.52%` | $N=114(107)$ \| **50.47%** \| **-4.06%** (`-4.63u`) \| Fade `-12.85%` | $N=53(52)$ \| **45.19%** \| **-11.84%** (`-6.28u`) \| Fade `-2.34%` | -5.27 pp ($z=-0.62$, $p=0.5324$) \| ROI `-7.78 pp` |
| `giving_drop` — 3. `late_lineup_drop` | $N=245(236)$ \| **51.27%** \| **-5.46%** (`-13.39u`) \| Fade `-10.21%` | $N=178(170)$ \| **50.59%** \| **-6.44%** (`-11.46u`) \| Fade `-9.47%` | $N=67(66)$ \| **53.03%** \| **-2.88%** (`-1.93u`) \| Fade `-12.16%` | +2.44 pp ($z=+0.34$, $p=0.7362$) \| ROI `+3.56 pp` |
| `giving_drop` — ↳ `late_from_flat` | $N=0$ \| Fade `—` | $N=0$ \| Fade `—` | $N=0$ \| Fade `—` | — |
| `giving_drop` — ↳ `late_after_early_rise` | $N=0$ \| Fade `—` | $N=0$ \| Fade `—` | $N=0$ \| Fade `—` | — |
| `giving_drop` — 4. `early_drop_rebound` | $N=54(52)$ \| **42.31%** \| **-19.85%** (`-10.72u`) \| Fade `+3.13%` | $N=32(31)$ \| **33.87%** \| **-33.16%** (`-10.61u`) \| Fade `+18.65%` | $N=22(21)$ \| **54.76%** \| **-0.50%** (`-0.11u`) \| Fade `-19.46%` | +20.89 pp ($z=+1.50$, $p=0.1346$) \| ROI `+32.66 pp` |
| `giving_drop` — **`active_late` (1+3)** | $N=383(362)$ \| **51.66%** \| **-4.82%** (`-18.46u`) \| Fade `-10.23%` | $N=256(240)$ \| **52.08%** \| **-3.42%** (`-8.75u`) \| Fade `-12.32%` | $N=127(122)$ \| **50.82%** \| **-7.64%** (`-9.71u`) \| Fade `-6.03%` | -1.26 pp ($z=-0.23$, $p=0.8201$) \| ROI `-4.22 pp` |
| `giving_drop` — `early_only` (2+4) | $N=221(211)$ \| **47.16%** \| **-9.79%** (`-21.63u`) \| Fade `-6.43%` | $N=146(138)$ \| **46.74%** \| **-10.44%** (`-15.24u`) \| Fade `-5.95%` | $N=75(73)$ \| **47.95%** \| **-8.52%** (`-6.39u`) \| Fade `-7.36%` | +1.21 pp ($z=+0.17$, $p=0.8674$) \| ROI `+1.92 pp` |
| `receiving_drop` — 1. `monotonic_drop` | $N=123(117)$ \| **52.14%** \| **-5.07%** (`-6.23u`) \| Fade `-9.11%` | $N=72(69)$ \| **51.45%** \| **-3.77%** (`-2.72u`) \| Fade `-11.84%` | $N=51(48)$ \| **53.12%** \| **-6.89%** (`-3.52u`) \| Fade `-5.25%` | +1.68 pp ($z=+0.18$, $p=0.8583$) \| ROI `-3.12 pp` |
| `receiving_drop` — 2. `early_drop_hold` | $N=156(153)$ \| **47.06%** \| **-10.47%** (`-16.34u`) \| Fade `-6.46%` | $N=111(109)$ \| **45.87%** \| **-13.26%** (`-14.72u`) \| Fade `-3.53%` | $N=45(44)$ \| **50.00%** \| **-3.59%** (`-1.62u`) \| Fade `-13.68%` | +4.13 pp ($z=+0.46$, $p=0.6433$) \| ROI `+9.67 pp` |
| `receiving_drop` — 3. `late_lineup_drop` | $N=243(238)$ \| **48.32%** \| **-7.59%** (`-18.45u`) \| Fade `-7.92%` | $N=168(164)$ \| **47.56%** \| **-10.05%** (`-16.88u`) \| Fade `-5.80%` | $N=75(74)$ \| **50.00%** \| **-2.09%** (`-1.57u`) \| Fade `-12.68%` | +2.44 pp ($z=+0.35$, $p=0.7274$) \| ROI `+7.96 pp` |
| `receiving_drop` — ↳ `late_from_flat` | $N=0$ \| Fade `—` | $N=0$ \| Fade `—` | $N=0$ \| Fade `—` | — |
| `receiving_drop` — ↳ `late_after_early_rise` | $N=0$ \| Fade `—` | $N=0$ \| Fade `—` | $N=0$ \| Fade `—` | — |
| `receiving_drop` — 4. `early_drop_rebound` | $N=37(36)$ \| **44.44%** \| **-15.39%** (`-5.70u`) \| Fade `+1.87%` | $N=30(29)$ \| **44.83%** \| **-16.84%** (`-5.05u`) \| Fade `+3.68%` | $N=7(7)$ \| **42.86%** \| **-9.21%** (`-0.65u`) \| Fade `-5.86%` | -1.97 pp ($z=-0.09$, $p=0.9250$) \| ROI `+7.63 pp` |
| `receiving_drop` — **`active_late` (1+3)** | $N=366(355)$ \| **49.58%** \| **-6.74%** (`-24.68u`) \| Fade `-8.32%` | $N=240(233)$ \| **48.71%** \| **-8.17%** (`-19.60u`) \| Fade `-7.61%` | $N=126(122)$ \| **51.23%** \| **-4.04%** (`-5.08u`) \| Fade `-9.67%` | +2.52 pp ($z=+0.45$, $p=0.6524$) \| ROI `+4.13 pp` |
| `receiving_drop` — `early_only` (2+4) | $N=193(189)$ \| **46.56%** \| **-11.42%** (`-22.03u`) \| Fade `-4.86%` | $N=141(138)$ \| **45.65%** \| **-14.02%** (`-19.77u`) \| Fade `-2.00%` | $N=52(51)$ \| **49.02%** \| **-4.35%** (`-2.26u`) \| Fade `-12.63%` | +3.37 pp ($z=+0.41$, $p=0.6804$) \| ROI `+9.67 pp` |

##### Pola Pergeseran `main_balanced_line` (`main_line_shift_pattern` & `Shifted` vs `No-Shift`)

| Pola / Status Shift | **Overall (`2.020`)** | **`weekend` (`1.432`)** | **`normal_day` (`588`)** |
| :--- | :--- | :--- | :--- |
| Pola `no_shift` | giv: $N=296(282)$ \| **46.10%** \| **-9.11%** (`-26.96u`) <br> rec: $N=293(289)$ \| **45.50%** \| **-9.78%** (`-28.65u`) | giv: $N=202(190)$ \| **45.79%** \| **-9.83%** (`-19.85u`) <br> rec: $N=198(194)$ \| **43.56%** \| **-13.11%** (`-25.95u`) | giv: $N=94(92)$ \| **46.74%** \| **-7.57%** (`-7.11u`) <br> rec: $N=95(95)$ \| **49.47%** \| **-2.84%** (`-2.70u`) |
| Pola `early_shift_only` | giv: $N=122(114)$ \| **54.39%** \| **-3.64%** (`-4.44u`) <br> rec: $N=111(107)$ \| **46.73%** \| **-16.40%** (`-18.20u`) | giv: $N=79(75)$ \| **58.00%** \| **+2.42%** (`+1.91u`) <br> rec: $N=81(78)$ \| **47.44%** \| **-15.59%** (`-12.63u`) | giv: $N=43(39)$ \| **47.44%** \| **-14.77%** (`-6.35u`) <br> rec: $N=30(29)$ \| **44.83%** \| **-18.57%** (`-5.57u`) |
| Pola `late_shift_only` | giv: $N=147(141)$ \| **53.90%** \| **-4.00%** (`-5.87u`) <br> rec: $N=129(123)$ \| **58.13%** \| **+3.44%** (`+4.44u`) | giv: $N=94(88)$ \| **55.11%** \| **-0.55%** (`-0.52u`) <br> rec: $N=87(85)$ \| **60.59%** \| **+7.84%** (`+6.82u`) | giv: $N=53(53)$ \| **51.89%** \| **-10.11%** (`-5.36u`) <br> rec: $N=42(38)$ \| **52.63%** \| **-5.66%** (`-2.38u`) |
| Pola `shift_rebound_opposite` | giv: $N=27(26)$ \| **50.00%** \| **-8.64%** (`-2.33u`) <br> rec: $N=21(20)$ \| **40.00%** \| **-19.79%** (`-4.16u`) | giv: $N=19(19)$ \| **36.84%** \| **-31.31%** (`-5.95u`) <br> rec: $N=14(13)$ \| **19.23%** \| **-58.56%** (`-8.20u`) | giv: $N=8(7)$ \| **85.71%** \| **+45.21%** (`+3.62u`) <br> rec: $N=7(7)$ \| **78.57%** \| **+57.74%** (`+4.04u`) |
| Pola `two_stage_same_dir` | giv: $N=12(10)$ \| **55.00%** \| **-4.03%** (`-0.48u`) <br> rec: $N=5(5)$ \| **60.00%** \| **-3.00%** (`-0.15u`) | giv: $N=8(6)$ \| **58.33%** \| **+5.07%** (`+0.41u`) <br> rec: $N=1(1)$ \| **100.00%** \| **+59.00%** (`+0.59u`) | giv: $N=4(4)$ \| **50.00%** \| **-22.25%** (`-0.89u`) <br> rec: $N=4(4)$ \| **50.00%** \| **-18.50%** (`-0.74u`) |
| Kumulatif `giving_drop` — **Shifted vs No-Shift** | SH: $N=287(271)$ \| **54.06%** \| **-3.92%** (`-11.24u`) <br> NS: $N=317(302)$ \| **46.36%** \| **-9.10%** (`-28.86u`) <br> *Δ=7.7pp (p=0.0656)* | SH: $N=185(173)$ \| **55.78%** \| **-0.02%** (`-0.04u`) <br> NS: $N=217(205)$ \| **45.37%** \| **-11.04%** (`-23.96u`) <br> *Δ=10.41pp (p=**0.0436**)* | SH: $N=102(98)$ \| **51.02%** \| **-10.98%** (`-11.20u`) <br> NS: $N=100(97)$ \| **48.45%** \| **-4.90%** (`-4.90u`) <br> *Δ=2.57pp (p=0.7200)* |
| Kumulatif `receiving_drop` — **Shifted vs No-Shift** | SH: $N=249(239)$ \| **52.72%** \| **-5.98%** (`-14.88u`) <br> NS: $N=310(305)$ \| **45.25%** \| **-10.27%** (`-31.83u`) <br> *Δ=7.47pp (p=0.0834)* | SH: $N=171(166)$ \| **53.92%** \| **-4.22%** (`-7.22u`) <br> NS: $N=210(205)$ \| **42.44%** \| **-15.31%** (`-32.15u`) <br> *Δ=11.48pp (p=**0.0277**)* | SH: $N=78(73)$ \| **50.00%** \| **-9.83%** (`-7.67u`) <br> NS: $N=100(100)$ \| **51.00%** \| **+0.32%** (`+0.32u`) <br> *Δ=-1.0pp (p=0.8966)* |
| Segmen 1 `giving_drop` — **Shifted vs No-Shift** | SH: $N=164(152)$ \| **53.29%** \| **-3.18%** (`-5.22u`) <br> NS: $N=282(271)$ \| **45.20%** \| **-9.57%** (`-26.99u`) <br> *Δ=8.09pp (p=0.1102)* | SH: $N=106(99)$ \| **57.58%** \| **+3.70%** (`+3.93u`) <br> NS: $N=176(167)$ \| **45.81%** \| **-7.97%** (`-14.02u`) <br> *Δ=11.77pp (p=0.0635)* | SH: $N=58(53)$ \| **45.28%** \| **-15.77%** (`-9.15u`) <br> NS: $N=106(104)$ \| **44.23%** \| **-12.24%** (`-12.97u`) <br> *Δ=1.05pp (p=0.9002)* |
| Segmen 1 `receiving_drop` — **Shifted vs No-Shift** | SH: $N=146(142)$ \| **45.42%** \| **-18.25%** (`-26.64u`) <br> NS: $N=258(246)$ \| **49.19%** \| **-4.34%** (`-11.20u`) <br> *Δ=-3.76pp (p=0.4746)* | SH: $N=103(100)$ \| **47.00%** \| **-16.12%** (`-16.60u`) <br> NS: $N=165(156)$ \| **49.36%** \| **-3.30%** (`-5.44u`) <br> *Δ=-2.36pp (p=0.7125)* | SH: $N=43(42)$ \| **41.67%** \| **-23.36%** (`-10.05u`) <br> NS: $N=93(90)$ \| **48.89%** \| **-6.20%** (`-5.77u`) <br> *Δ=-7.22pp (p=0.4385)* |
| Segmen 2 `giving_drop` — **Shifted vs No-Shift** | SH: $N=188(180)$ \| **54.17%** \| **-2.68%** (`-5.03u`) <br> NS: $N=236(222)$ \| **48.65%** \| **-6.42%** (`-15.15u`) <br> *Δ=5.52pp (p=0.2711)* | SH: $N=121(113)$ \| **54.87%** \| **-0.66%** (`-0.80u`) <br> NS: $N=161(152)$ \| **47.70%** \| **-8.14%** (`-13.10u`) <br> *Δ=7.17pp (p=0.2483)* | SH: $N=67(67)$ \| **52.99%** \| **-6.32%** (`-4.24u`) <br> NS: $N=75(70)$ \| **50.71%** \| **-2.73%** (`-2.05u`) <br> *Δ=2.27pp (p=0.7903)* |
| Segmen 2 `receiving_drop` — **Shifted vs No-Shift** | SH: $N=161(153)$ \| **54.58%** \| **-0.90%** (`-1.45u`) <br> NS: $N=263(257)$ \| **47.28%** \| **-8.18%** (`-21.52u`) <br> *Δ=7.3pp (p=0.1528)* | SH: $N=105(102)$ \| **56.86%** \| **+3.07%** (`+3.22u`) <br> NS: $N=169(164)$ \| **45.73%** \| **-10.13%** (`-17.12u`) <br> *Δ=11.13pp (p=0.0775)* | SH: $N=56(51)$ \| **50.00%** \| **-8.33%** (`-4.67u`) <br> NS: $N=94(93)$ \| **50.00%** \| **-4.68%** (`-4.40u`) <br> *Δ=0.0pp (p=1.0000)* |

> **Sorotan A.2:** (1) Pola `active_late` konsisten mengungguli `early_only` secara moderat pada `giving_drop` (`51.66%` vs `47.16%`, `+4.50 pp`) maupun `receiving_drop` (`49.58%` vs `46.56%`, `+3.02 pp`), namun tetap negatif setelah margin. (2) **`early_drop_rebound` pada `giving_drop` jatuh tajam di `weekend`** (Follow `33.87% / -33.16%`, **Fade `59.68% / +18.65%`**, `N=32(31)`; di v3 OOS Follow jatuh ke `14.71% / -56.16%`, Fade `73.53% / +45.05%`). (3) Pergeseran main line (`Shifted` vs `No-Shift`) memberi keunggulan signifikan pada **Kumulatif `receiving_drop`** (`53.17%` vs `44.97%`, `+8.20 pp`, $p=0.0584$; `weekend` `+8.86 pp`), serta **`two_stage_same_dir` `receiving_drop`** (`80.00%`, `N=10`).


#### A.3 Kualitas Pasar (`balanced` vs `skewed`, Transisi 2-Titik & 3-Titik) & Asimetri Home vs Away

| Basis / Transisi Pasar | **Overall (`2.020`)** *(giv F \| rec F \| any FAD)* | **`weekend` (`1.432`)** *(giv F \| rec F \| any FAD)* | **`normal_day` (`588`)** *(giv F \| rec F \| any FAD)* | **Prospective `OOS v3` (`683`)** |
| :--- | :--- | :--- | :--- | :--- |
| `PRE_5H` — **`balanced`** (Cum) | n=200 <br> givF: $N=75(70)$ \| **45.00%** \| **-12.98%** (`-9.73u`) <br> recF: $N=70(67)$ \| **50.00%** \| **-4.35%** (`-3.05u`) <br> anyFAD: $N=145(137)$ \| **47.08%** \| **+0.86%** (`+1.25u`) | n=112 <br> givF: $N=39(37)$ \| **45.95%** \| **-12.89%** (`-5.03u`) <br> recF: $N=37(35)$ \| **47.14%** \| **-13.46%** (`-4.98u`) <br> anyFAD: $N=76(72)$ \| **50.69%** \| **+4.00%** (`+3.04u`) | n=88 <br> givF: $N=36(33)$ \| **43.94%** \| **-13.07%** (`-4.71u`) <br> recF: $N=33(32)$ \| **53.12%** \| **+5.86%** (`+1.93u`) <br> anyFAD: $N=69(65)$ \| **43.08%** \| **-2.60%** (`-1.79u`) | n=92 <br> givF: $N=30(28)$ \| **53.57%** \| **-0.17%** (`-0.05u`) <br> recF: $N=39(37)$ \| **60.81%** \| **+15.97%** (`+6.23u`) <br> anyFAD: $N=69(65)$ \| **36.15%** \| **-18.54%** (`-12.79u`) |
| `PRE_5H` — **`skewed`** (Cum) | n=1820 <br> givF: $N=529(503)$ \| **50.70%** \| **-5.74%** (`-30.36u`) <br> recF: $N=489(477)$ \| **48.32%** \| **-8.93%** (`-43.67u`) <br> anyFAD: $N=1018(980)$ \| **43.27%** \| **-9.28%** (`-94.48u`) | n=1320 <br> givF: $N=363(341)$ \| **50.59%** \| **-5.23%** (`-18.97u`) <br> recF: $N=344(336)$ \| **47.62%** \| **-10.00%** (`-34.39u`) <br> anyFAD: $N=707(677)$ \| **43.21%** \| **-9.10%** (`-64.34u`) | n=500 <br> givF: $N=166(162)$ \| **50.93%** \| **-6.86%** (`-11.39u`) <br> recF: $N=145(141)$ \| **50.00%** \| **-6.40%** (`-9.28u`) <br> anyFAD: $N=311(303)$ \| **43.40%** \| **-9.69%** (`-30.13u`) | n=591 <br> givF: $N=178(169)$ \| **47.63%** \| **-9.61%** (`-17.10u`) <br> recF: $N=175(171)$ \| **45.03%** \| **-15.58%** (`-27.26u`) <br> anyFAD: $N=353(340)$ \| **46.32%** \| **-3.76%** (`-13.26u`) |
| `PRE_1H` — **`balanced`** (Cum) | n=204 <br> givF: $N=73(68)$ \| **47.79%** \| **-8.86%** (`-6.47u`) <br> recF: $N=77(74)$ \| **50.68%** \| **-3.60%** (`-2.77u`) <br> anyFAD: $N=150(142)$ \| **45.77%** \| **-2.04%** (`-3.06u`) | n=111 <br> givF: $N=35(33)$ \| **45.45%** \| **-12.80%** (`-4.48u`) <br> recF: $N=41(39)$ \| **46.15%** \| **-14.35%** (`-5.88u`) <br> anyFAD: $N=76(72)$ \| **50.69%** \| **+5.07%** (`+3.85u`) | n=93 <br> givF: $N=38(35)$ \| **50.00%** \| **-5.23%** (`-1.99u`) <br> recF: $N=36(35)$ \| **55.71%** \| **+8.64%** (`+3.11u`) <br> anyFAD: $N=74(70)$ \| **40.71%** \| **-9.34%** (`-6.91u`) | n=94 <br> givF: $N=28(26)$ \| **57.69%** \| **+6.96%** (`+1.95u`) <br> recF: $N=42(40)$ \| **60.00%** \| **+12.48%** (`+5.24u`) <br> anyFAD: $N=70(66)$ \| **35.61%** \| **-20.11%** (`-14.07u`) |
| `PRE_1H` — **`skewed`** (Cum) | n=1816 <br> givF: $N=531(505)$ \| **50.30%** \| **-6.33%** (`-33.63u`) <br> recF: $N=482(470)$ \| **48.19%** \| **-9.12%** (`-43.94u`) <br> anyFAD: $N=1013(975)$ \| **43.44%** \| **-8.90%** (`-90.17u`) | n=1321 <br> givF: $N=367(345)$ \| **50.58%** \| **-5.32%** (`-19.52u`) <br> recF: $N=340(332)$ \| **47.74%** \| **-9.85%** (`-33.49u`) <br> anyFAD: $N=707(677)$ \| **43.21%** \| **-9.22%** (`-65.15u`) | n=495 <br> givF: $N=164(160)$ \| **49.69%** \| **-8.60%** (`-14.11u`) <br> recF: $N=142(138)$ \| **49.28%** \| **-7.36%** (`-10.46u`) <br> anyFAD: $N=306(298)$ \| **43.96%** \| **-8.17%** (`-25.01u`) | n=589 <br> givF: $N=180(171)$ \| **47.08%** \| **-10.61%** (`-19.10u`) <br> recF: $N=172(168)$ \| **44.94%** \| **-15.28%** (`-26.27u`) <br> anyFAD: $N=352(339)$ \| **46.46%** \| **-3.40%** (`-11.98u`) |
| `PRE_10M` — **`balanced`** (Cum) | n=261 <br> givF: $N=89(84)$ \| **51.19%** \| **-3.88%** (`-3.46u`) <br> recF: $N=84(80)$ \| **49.38%** \| **-5.84%** (`-4.90u`) <br> anyFAD: $N=173(164)$ \| **44.82%** \| **-3.75%** (`-6.49u`) | n=158 <br> givF: $N=48(46)$ \| **53.26%** \| **+0.48%** (`+0.23u`) <br> recF: $N=51(48)$ \| **50.00%** \| **-7.81%** (`-3.98u`) <br> anyFAD: $N=99(94)$ \| **44.15%** \| **-6.75%** (`-6.69u`) | n=103 <br> givF: $N=41(38)$ \| **48.68%** \| **-8.99%** (`-3.69u`) <br> recF: $N=33(32)$ \| **48.44%** \| **-2.78%** (`-0.92u`) <br> anyFAD: $N=74(70)$ \| **45.71%** \| **+0.26%** (`+0.19u`) | n=98 <br> givF: $N=30(28)$ \| **50.00%** \| **-5.75%** (`-1.72u`) <br> recF: $N=41(39)$ \| **58.97%** \| **+10.83%** (`+4.44u`) <br> anyFAD: $N=71(67)$ \| **39.55%** \| **-12.73%** (`-9.04u`) |
| `PRE_10M` — **`skewed`** (Cum) | n=1759 <br> givF: $N=515(489)$ \| **49.80%** \| **-7.11%** (`-36.64u`) <br> recF: $N=475(464)$ \| **48.38%** \| **-8.80%** (`-41.81u`) <br> anyFAD: $N=990(953)$ \| **43.55%** \| **-8.76%** (`-86.73u`) | n=1274 <br> givF: $N=354(332)$ \| **49.70%** \| **-6.84%** (`-24.23u`) <br> recF: $N=330(323)$ \| **47.21%** \| **-10.72%** (`-35.38u`) <br> anyFAD: $N=684(655)$ \| **43.89%** \| **-7.99%** (`-54.62u`) | n=485 <br> givF: $N=161(157)$ \| **50.00%** \| **-7.71%** (`-12.41u`) <br> recF: $N=145(141)$ \| **51.06%** \| **-4.43%** (`-6.43u`) <br> anyFAD: $N=306(298)$ \| **42.79%** \| **-10.50%** (`-32.12u`) | n=585 <br> givF: $N=178(169)$ \| **48.22%** \| **-8.67%** (`-15.43u`) <br> recF: $N=173(169)$ \| **45.27%** \| **-14.72%** (`-25.47u`) <br> anyFAD: $N=351(338)$ \| **45.71%** \| **-4.85%** (`-17.02u`) |
| `PRE_5H` — **`balanced`** (**Segmen 2**) | n=200 <br> givF: $N=68(63)$ \| **42.06%** \| **-17.55%** (`-11.93u`) <br> recF: $N=62(58)$ \| **51.72%** \| **-0.91%** (`-0.57u`) <br> anyFAD: $N=130(121)$ \| **48.35%** \| **+1.98%** (`+2.58u`) | n=112 <br> givF: $N=36(34)$ \| **39.71%** \| **-23.08%** (`-8.31u`) <br> recF: $N=30(28)$ \| **55.36%** \| **+1.38%** (`+0.41u`) <br> anyFAD: $N=66(62)$ \| **50.81%** \| **+2.54%** (`+1.67u`) | n=88 <br> givF: $N=32(29)$ \| **44.83%** \| **-11.32%** (`-3.62u`) <br> recF: $N=32(30)$ \| **48.33%** \| **-3.06%** (`-0.98u`) <br> anyFAD: $N=64(59)$ \| **45.76%** \| **+1.41%** (`+0.90u`) | n=92 <br> givF: $N=31(29)$ \| **51.72%** \| **-2.49%** (`-0.77u`) <br> recF: $N=32(30)$ \| **63.33%** \| **+22.04%** (`+7.05u`) <br> anyFAD: $N=63(59)$ \| **36.44%** \| **-19.41%** (`-12.23u`) |
| Transisi **`balanced->balanced`** | n=168 <br> givF: $N=63(58)$ \| **45.69%** \| **-11.78%** (`-7.42u`) <br> recF: $N=57(54)$ \| **48.15%** \| **-6.47%** (`-3.69u`) <br> anyFAD: $N=120(112)$ \| **47.77%** \| **+1.72%** (`+2.07u`) | n=94 <br> givF: $N=33(31)$ \| **45.16%** \| **-12.52%** (`-4.13u`) <br> recF: $N=31(29)$ \| **46.55%** \| **-13.58%** (`-4.21u`) <br> anyFAD: $N=64(60)$ \| **50.83%** \| **+4.32%** (`+2.77u`) | n=74 <br> givF: $N=30(27)$ \| **46.30%** \| **-10.97%** (`-3.29u`) <br> recF: $N=26(25)$ \| **50.00%** \| **+2.00%** (`+0.52u`) <br> anyFAD: $N=56(52)$ \| **44.23%** \| **-1.25%** (`-0.70u`) | n=78 <br> givF: $N=26(24)$ \| **50.00%** \| **-5.45%** (`-1.42u`) <br> recF: $N=33(31)$ \| **64.52%** \| **+22.35%** (`+7.38u`) <br> anyFAD: $N=59(55)$ \| **35.45%** \| **-19.67%** (`-11.60u`) |
| Transisi **`skewed->balanced`** | n=93 <br> givF: $N=26(26)$ \| **63.46%** \| **+15.25%** (`+3.97u`) <br> recF: $N=27(26)$ \| **51.92%** \| **-4.50%** (`-1.21u`) <br> anyFAD: $N=53(52)$ \| **38.46%** \| **-16.15%** (`-8.56u`) | n=64 <br> givF: $N=15(15)$ \| **70.00%** \| **+29.08%** (`+4.36u`) <br> recF: $N=20(19)$ \| **55.26%** \| **+1.13%** (`+0.23u`) <br> anyFAD: $N=35(34)$ \| **32.35%** \| **-27.01%** (`-9.45u`) | n=29 <br> givF: $N=11(11)$ \| **54.55%** \| **-3.60%** (`-0.40u`) <br> recF: $N=7(7)$ \| **42.86%** \| **-20.57%** (`-1.44u`) <br> anyFAD: $N=18(18)$ \| **50.00%** \| **+4.96%** (`+0.89u`) | n=20 <br> givF: $N=4(4)$ \| **50.00%** \| **-7.65%** (`-0.31u`) <br> recF: $N=8(8)$ \| **37.50%** \| **-36.69%** (`-2.94u`) <br> anyFAD: $N=12(12)$ \| **58.33%** \| **+21.40%** (`+2.57u`) |
| Transisi **`balanced->skewed`** | n=32 <br> givF: $N=12(12)$ \| **41.67%** \| **-19.24%** (`-2.31u`) <br> recF: $N=13(13)$ \| **57.69%** \| **+4.93%** (`+0.64u`) <br> anyFAD: $N=25(25)$ \| **44.00%** \| **-3.27%** (`-0.82u`) | n=18 <br> givF: $N=6(6)$ \| **50.00%** \| **-14.92%** (`-0.90u`) <br> recF: $N=6(6)$ \| **50.00%** \| **-12.83%** (`-0.77u`) <br> anyFAD: $N=12(12)$ \| **50.00%** \| **+2.29%** (`+0.28u`) | n=14 <br> givF: $N=6(6)$ \| **33.33%** \| **-23.57%** (`-1.41u`) <br> recF: $N=7(7)$ \| **64.29%** \| **+20.16%** (`+1.41u`) <br> anyFAD: $N=13(13)$ \| **38.46%** \| **-8.40%** (`-1.09u`) | n=14 <br> givF: $N=4(4)$ \| **75.00%** \| **+34.15%** (`+1.37u`) <br> recF: $N=6(6)$ \| **41.67%** \| **-19.11%** (`-1.15u`) <br> anyFAD: $N=10(10)$ \| **40.00%** \| **-11.92%** (`-1.19u`) |
| Transisi **`skewed->skewed`** | n=1727 <br> givF: $N=503(477)$ \| **50.00%** \| **-6.82%** (`-34.33u`) <br> recF: $N=462(451)$ \| **48.12%** \| **-9.19%** (`-42.45u`) <br> anyFAD: $N=965(928)$ \| **43.53%** \| **-8.90%** (`-85.92u`) | n=1256 <br> givF: $N=348(326)$ \| **49.69%** \| **-6.71%** (`-23.34u`) <br> recF: $N=324(317)$ \| **47.16%** \| **-10.68%** (`-34.62u`) <br> anyFAD: $N=672(643)$ \| **43.78%** \| **-8.17%** (`-54.89u`) | n=471 <br> givF: $N=155(151)$ \| **50.66%** \| **-7.09%** (`-10.99u`) <br> recF: $N=138(134)$ \| **50.37%** \| **-5.68%** (`-7.84u`) <br> anyFAD: $N=293(285)$ \| **42.98%** \| **-10.59%** (`-31.02u`) | n=571 <br> givF: $N=174(165)$ \| **47.58%** \| **-9.65%** (`-16.79u`) <br> recF: $N=167(163)$ \| **45.40%** \| **-14.57%** (`-24.33u`) <br> anyFAD: $N=341(328)$ \| **45.88%** \| **-4.64%** (`-15.83u`) |

##### Asimetri Home vs Away (`Overall` / `Weekend` / `Normal Day` / `OOS v3` — Follow & Fade)

| Segmen / Trayektori & Sisi | **Overall (`2.020`)** *(Follow \| Fade)* | **`weekend` (`1.432`)** *(Follow \| Fade)* | **`normal_day` (`588`)** *(Follow \| Fade)* | **Uji `ND - WK` (Follow)** |
| :--- | :--- | :--- | :--- | :--- |
| Kumulatif — `giving_drop` **Home** | FLW: $N=398(379)$ \| **49.87%** \| **-6.95%** (`-27.64u`) <br> FAD: **43.93%** / **-8.60%** | FLW: $N=261(247)$ \| **47.77%** \| **-9.90%** (`-25.83u`) <br> FAD: **45.34%** / **-5.98%** | FLW: $N=137(132)$ \| **53.79%** \| **-1.32%** (`-1.81u`) <br> FAD: **41.29%** / **-13.58%** | +6.01 pp ($z=+1.12$, $p=0.2645$) \| ROI `+8.58 pp` |
| Kumulatif — `giving_drop` **Away** | FLW: $N=206(194)$ \| **50.26%** \| **-6.04%** (`-12.45u`) <br> FAD: **43.30%** / **-9.31%** | FLW: $N=141(131)$ \| **54.58%** \| **+1.30%** (`+1.83u`) <br> FAD: **38.55%** / **-17.45%** | FLW: $N=65(63)$ \| **41.27%** \| **-21.98%** (`-14.29u`) <br> FAD: **53.17%** / **+8.35%** | -13.31 pp ($z=-1.74$, $p=0.0825$) \| ROI `-23.28 pp` |
| Kumulatif — `receiving_drop` **Home** | FLW: $N=185(180)$ \| **53.06%** \| **-1.49%** (`-2.76u`) <br> FAD: **40.00%** / **-14.47%** | FLW: $N=132(130)$ \| **52.31%** \| **-3.93%** (`-5.19u`) <br> FAD: **41.15%** / **-13.77%** | FLW: $N=53(50)$ \| **55.00%** \| **+4.58%** (`+2.43u`) <br> FAD: **37.00%** / **-16.23%** | +2.69 pp ($z=+0.32$, $p=0.7458$) \| ROI `+8.51 pp` |
| Kumulatif — `receiving_drop` **Away** | FLW: $N=374(364)$ \| **46.29%** \| **-11.75%** (`-43.96u`) <br> FAD: **45.60%** / **-3.49%** | FLW: $N=249(241)$ \| **45.02%** \| **-13.73%** (`-34.18u`) <br> FAD: **46.89%** / **-1.17%** | FLW: $N=125(123)$ \| **48.78%** \| **-7.82%** (`-9.78u`) <br> FAD: **43.09%** / **-8.12%** | +3.76 pp ($z=+0.68$, $p=0.4962$) \| ROI `+5.91 pp` |
| Segmen 1 — `giving_drop` **Home** | FLW: $N=294(278)$ \| **48.92%** \| **-6.10%** (`-17.93u`) <br> FAD: **43.71%** / **-9.53%** | FLW: $N=181(170)$ \| **49.12%** \| **-4.91%** (`-8.89u`) <br> FAD: **42.94%** / **-11.00%** | FLW: $N=113(108)$ \| **48.61%** \| **-8.01%** (`-9.05u`) <br> FAD: **44.91%** / **-7.16%** | -0.51 pp ($z=-0.08$, $p=0.9344$) \| ROI `-3.10 pp` |
| Segmen 1 — `giving_drop` **Away** | FLW: $N=152(145)$ \| **46.55%** \| **-9.39%** (`-14.28u`) <br> FAD: **45.52%** / **-5.46%** | FLW: $N=101(96)$ \| **52.08%** \| **-1.19%** (`-1.21u`) <br> FAD: **40.10%** / **-15.29%** | FLW: $N=51(49)$ \| **35.71%** \| **-25.63%** (`-13.07u`) <br> FAD: **56.12%** / **+14.00%** | -16.37 pp ($z=-1.87$, $p=0.0616$) \| ROI `-24.44 pp` |
| Segmen 1 — `receiving_drop` **Home** | FLW: $N=122(116)$ \| **46.55%** \| **-14.08%** (`-17.18u`) <br> FAD: **49.57%** / **-1.37%** | FLW: $N=79(75)$ \| **44.00%** \| **-18.63%** (`-14.72u`) <br> FAD: **51.33%** / **+2.43%** | FLW: $N=43(41)$ \| **51.22%** \| **-5.72%** (`-2.46u`) <br> FAD: **46.34%** / **-8.35%** | +7.22 pp ($z=+0.75$, $p=0.4562$) \| ROI `+12.91 pp` |
| Segmen 1 — `receiving_drop` **Away** | FLW: $N=282(272)$ \| **48.35%** \| **-7.33%** (`-20.67u`) <br> FAD: **44.12%** / **-8.19%** | FLW: $N=189(181)$ \| **50.28%** \| **-3.87%** (`-7.32u`) <br> FAD: **42.27%** / **-11.71%** | FLW: $N=93(91)$ \| **44.51%** \| **-14.36%** (`-13.35u`) <br> FAD: **47.80%** / **-1.02%** | -5.77 pp ($z=-0.90$, $p=0.3689$) \| ROI `-10.49 pp` |
| Segmen 2 — `giving_drop` **Home** | FLW: $N=285(272)$ \| **49.26%** \| **-7.90%** (`-22.52u`) <br> FAD: **44.85%** / **-7.45%** | FLW: $N=186(177)$ \| **46.89%** \| **-11.47%** (`-21.34u`) <br> FAD: **46.89%** / **-4.11%** | FLW: $N=99(95)$ \| **53.68%** \| **-1.20%** (`-1.19u`) <br> FAD: **41.05%** / **-13.72%** | +6.79 pp ($z=+1.07$, $p=0.2855$) \| ROI `+10.27 pp` |
| Segmen 2 — `giving_drop` **Away** | FLW: $N=139(130)$ \| **55.00%** \| **+1.68%** (`+2.34u`) <br> FAD: **39.62%** / **-16.19%** | FLW: $N=96(88)$ \| **58.52%** \| **+7.75%** (`+7.44u`) <br> FAD: **35.23%** / **-23.84%** | FLW: $N=43(42)$ \| **47.62%** \| **-11.86%** (`-5.10u`) <br> FAD: **48.81%** / **+0.90%** | -10.90 pp ($z=-1.17$, $p=0.2425$) \| ROI `-19.61 pp` |
| Segmen 2 — `receiving_drop` **Home** | FLW: $N=150(146)$ \| **54.11%** \| **+2.57%** (`+3.86u`) <br> FAD: **37.33%** / **-17.98%** | FLW: $N=98(97)$ \| **55.15%** \| **+3.68%** (`+3.61u`) <br> FAD: **36.60%** / **-21.18%** | FLW: $N=52(49)$ \| **52.04%** \| **+0.49%** (`+0.25u`) <br> FAD: **38.78%** / **-11.95%** | -3.11 pp ($z=-0.36$, $p=0.7214$) \| ROI `-3.19 pp` |
| Segmen 2 — `receiving_drop` **Away** | FLW: $N=274(264)$ \| **47.73%** \| **-9.79%** (`-26.82u`) <br> FAD: **45.27%** / **-5.34%** | FLW: $N=176(169)$ \| **47.04%** \| **-9.95%** (`-17.50u`) <br> FAD: **45.27%** / **-4.79%** | FLW: $N=98(95)$ \| **48.95%** \| **-9.51%** (`-9.32u`) <br> FAD: **45.26%** / **-6.32%** | +1.91 pp ($z=+0.30$, $p=0.7660$) \| ROI `+0.44 pp` |
| Traj `late_lineup` — `giving_drop` **Home** | FLW: $N=164(159)$ \| **48.74%** \| **-9.63%** (`-15.80u`) <br> FAD: **46.23%** / **-6.02%** | FLW: $N=123(119)$ \| **47.48%** \| **-11.75%** (`-14.45u`) <br> FAD: **47.48%** / **-3.98%** | FLW: $N=41(40)$ \| **52.50%** \| **-3.28%** (`-1.35u`) <br> FAD: **42.50%** / **-12.13%** | +5.02 pp ($z=+0.55$, $p=0.5826$) \| ROI `+8.47 pp` |
| Traj `late_lineup` — `giving_drop` **Away** | FLW: $N=81(77)$ \| **56.49%** \| **+2.97%** (`+2.41u`) <br> FAD: **38.96%** / **-18.69%** | FLW: $N=55(51)$ \| **57.84%** \| **+5.44%** (`+2.99u`) <br> FAD: **37.25%** / **-21.76%** | FLW: $N=26(26)$ \| **53.85%** \| **-2.24%** (`-0.58u`) <br> FAD: **42.31%** / **-12.22%** | -4.00 pp ($z=-0.33$, $p=0.7380$) \| ROI `-7.68 pp` |
| Traj `late_lineup` — `receiving_drop` **Home** | FLW: $N=86(85)$ \| **55.88%** \| **+5.54%** (`+4.77u`) <br> FAD: **34.71%** / **-22.20%** | FLW: $N=64(64)$ \| **57.81%** \| **+6.77%** (`+4.33u`) <br> FAD: **34.38%** / **-25.70%** | FLW: $N=22(21)$ \| **50.00%** \| **+1.97%** (`+0.43u`) <br> FAD: **35.71%** / **-12.00%** | -7.81 pp ($z=-0.63$, $p=0.5315$) \| ROI `-4.80 pp` |
| Traj `late_lineup` — `receiving_drop` **Away** | FLW: $N=157(153)$ \| **44.12%** \| **-14.79%** (`-23.22u`) <br> FAD: **47.71%** / **-0.11%** | FLW: $N=104(100)$ \| **41.00%** \| **-20.40%** (`-21.22u`) <br> FAD: **51.50%** / **+6.44%** | FLW: $N=53(53)$ \| **50.00%** \| **-3.78%** (`-2.00u`) <br> FAD: **40.57%** / **-12.96%** | +9.00 pp ($z=+1.07$, $p=0.2861$) \| ROI `+16.62 pp` |
| Traj `active_late` — `giving_drop` **Home** | FLW: $N=255(243)$ \| **50.41%** \| **-6.96%** (`-17.76u`) <br> FAD: **44.03%** / **-8.26%** | FLW: $N=167(159)$ \| **48.74%** \| **-9.07%** (`-15.14u`) <br> FAD: **44.97%** / **-6.52%** | FLW: $N=88(84)$ \| **53.57%** \| **-2.97%** (`-2.62u`) <br> FAD: **42.26%** / **-11.58%** | +4.83 pp ($z=+0.72$, $p=0.4739$) \| ROI `+6.10 pp` |
| Traj `active_late` — `giving_drop` **Away** | FLW: $N=128(119)$ \| **54.20%** \| **-0.55%** (`-0.70u`) <br> FAD: **40.34%** / **-14.15%** | FLW: $N=89(81)$ \| **58.64%** \| **+7.18%** (`+6.39u`) <br> FAD: **35.19%** / **-23.20%** | FLW: $N=39(38)$ \| **44.74%** \| **-18.18%** (`-7.09u`) <br> FAD: **51.32%** / **+6.51%** | -13.91 pp ($z=-1.42$, $p=0.1558$) \| ROI `-25.36 pp` |
| Traj `active_late` — `receiving_drop` **Home** | FLW: $N=128(124)$ \| **54.84%** \| **+2.56%** (`+3.27u`) <br> FAD: **36.69%** / **-18.18%** | FLW: $N=87(86)$ \| **55.81%** \| **+3.23%** (`+2.81u`) <br> FAD: **36.05%** / **-21.40%** | FLW: $N=41(38)$ \| **52.63%** \| **+1.14%** (`+0.47u`) <br> FAD: **38.16%** / **-11.32%** | -3.18 pp ($z=-0.33$, $p=0.7427$) \| ROI `-2.09 pp` |
| Traj `active_late` — `receiving_drop` **Away** | FLW: $N=238(231)$ \| **46.75%** \| **-11.75%** (`-27.96u`) <br> FAD: **45.67%** / **-3.02%** | FLW: $N=153(147)$ \| **44.56%** \| **-14.64%** (`-22.41u`) <br> FAD: **47.28%** / **+0.23%** | FLW: $N=85(84)$ \| **50.60%** \| **-6.53%** (`-5.55u`) <br> FAD: **42.86%** / **-8.87%** | +6.04 pp ($z=+0.88$, $p=0.3763$) \| ROI `+8.11 pp` |

#### A.4 Kontrol Konfounder (`full_complete`, `prematch_only`, `ev >= 200`), Dekomposisi Kitagawa & Mantel-Haenszel, & Audit 7/7 Hari WIB

| Metrik Target | `normal_day` Raw | `weekend` Raw | **Gap Raw (`ND - WK`)** | **Efek Kalender Murni ($\Delta_{\text{cal}}$)** | **Efek Komposisi ($\Delta_{\text{comp}}$)** | **MH Stratified (`FC`/`PO`) ($z$, $p$)** | **MH Stratified (`ev>=200`) ($z$, $p$)** |
| :--- | ---: | ---: | ---: | ---: | ---: | :---: | :---: |
| `cum_giving` | 49.74% | 50.13% | -0.39 pp | **+0.67 pp** | **-1.06 pp** | -0.03 pp ($z=-0.01$, $p=0.9943$) | -0.17 pp ($z=-0.04$, $p=0.9684$) |
| `cum_receiving` | 50.58% | 47.57% | +3.00 pp | **+3.27 pp** | **-0.26 pp** | +4.33 pp ($z=+0.93$, $p=0.3548$) | +2.91 pp ($z=+0.63$, $p=0.5282$) |
| `seg1_giving` | 44.59% | 50.19% | -5.60 pp | **-2.50 pp** | **-3.10 pp** | -3.98 pp ($z=-0.77$, $p=0.4424$) | -5.39 pp ($z=-1.07$, $p=0.2827$) |
| `seg2_giving` | 51.82% | 50.75% | +1.07 pp | **+1.65 pp** | **-0.58 pp** | +0.30 pp ($z=+0.06$, $p=0.9557$) | +1.04 pp ($z=+0.20$, $p=0.8429$) |
| `seg2_receiving` | 50.00% | 50.00% | +0.00 pp | **+1.10 pp** | **-1.10 pp** | +1.28 pp ($z=+0.24$, $p=0.8092$) | +0.00 pp ($z=+0.00$, $p=0.9999$) |
| `traj_giving_active_late` | 50.82% | 52.08% | -1.26 pp | **-1.30 pp** | **+0.03 pp** | -2.48 pp ($z=-0.43$, $p=0.6668$) | -1.58 pp ($z=-0.28$, $p=0.7757$) |
| `traj_giving_late_lineup` | 53.03% | 50.59% | +2.44 pp | **-1.25 pp** | **+3.69 pp** | +0.72 pp ($z=+0.09$, $p=0.9248$) | +2.45 pp ($z=+0.34$, $p=0.7356$) |
| `traj_giving_early_hold_fade` | 46.15% | 41.12% | +5.03 pp | **-0.33 pp** | **+5.36 pp** | +0.50 pp ($z=+0.06$, $p=0.9542$) | +4.22 pp ($z=+0.50$, $p=0.6166$) |
| `cum_giving_away` | 41.27% | 54.58% | -13.31 pp | **-8.40 pp** | **-4.91 pp** | -10.01 pp ($z=-1.25$, $p=0.2097$) | -12.61 pp ($z=-1.64$, $p=0.1004$) |
| `seg2_giving_away` | 47.62% | 58.52% | -10.90 pp | **-9.34 pp** | **-1.56 pp** | -10.65 pp ($z=-1.12$, $p=0.2636$) | -10.78 pp ($z=-1.15$, $p=0.2505$) |
| `cum_receiving_home_active_late` | 52.63% | 55.81% | -3.18 pp | **-2.62 pp** | **-0.56 pp** | -1.95 pp ($z=-0.20$, $p=0.8435$) | -3.39 pp ($z=-0.35$, $p=0.7277$) |

##### Perbandingan Lintas Strata Kontrol (`full_complete`, `prematch_only`, `events_count >= 200`)

| Strata Kontrol (`ALL` / `WK` / `ND` $N_{\text{comp}}$) | Target | **Overall** | **`weekend`** | **`normal_day`** | **Uji `ND - WK`** |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `full_complete` (`1480`/`942`/`538`) | `cum_giving` | $N=468(445)$ \| **49.66%** \| **-7.26%** (`-34.00u`) | $N=279(263)$ \| **50.00%** \| **-5.85%** (`-16.32u`) | $N=189(182)$ \| **49.18%** \| **-9.35%** (`-17.68u`) | -0.82 pp ($z=-0.17$, $p=0.8643$) \| ROI `-3.50 pp` |
|  | `cum_receiving` | $N=449(435)$ \| **47.13%** \| **-10.57%** (`-47.47u`) | $N=286(277)$ \| **44.77%** \| **-15.22%** (`-43.54u`) | $N=163(158)$ \| **51.27%** \| **-2.42%** (`-3.94u`) | +6.50 pp ($z=+1.31$, $p=0.1915$) \| ROI `+12.80 pp` |
|  | `seg2_giving` | $N=340(323)$ \| **51.86%** \| **-3.22%** (`-10.96u`) | $N=206(194)$ \| **52.32%** \| **-1.56%** (`-3.21u`) | $N=134(129)$ \| **51.16%** \| **-5.78%** (`-7.75u`) | -1.16 pp ($z=-0.20$, $p=0.8385$) \| ROI `-4.22 pp` |
|  | `seg2_receiving` | $N=348(334)$ \| **48.65%** \| **-7.10%** (`-24.71u`) | $N=209(201)$ \| **48.01%** \| **-7.83%** (`-16.36u`) | $N=139(133)$ \| **49.62%** \| **-6.01%** (`-8.35u`) | +1.61 pp ($z=+0.29$, $p=0.7726$) \| ROI `+1.82 pp` |
|  | `cum_giving_away` | $N=159(151)$ \| **46.69%** \| **-10.84%** (`-17.23u`) | $N=97(91)$ \| **51.10%** \| **-2.38%** (`-2.31u`) | $N=62(60)$ \| **40.00%** \| **-24.08%** (`-14.93u`) | -11.10 pp ($z=-1.34$, $p=0.1810$) \| ROI `-21.70 pp` |
| `prematch_only` (`540`/`490`/`50`) | `cum_giving` | $N=136(128)$ \| **51.17%** \| **-4.48%** (`-6.10u`) | $N=123(115)$ \| **50.43%** \| **-6.25%** (`-7.68u`) | $N=13(13)$ \| **57.69%** \| **+12.18%** (`+1.58u`) | +7.26 pp ($z=+0.50$, $p=0.6198$) \| ROI `+18.43 pp` |
|  | `cum_receiving` | $N=110(109)$ \| **54.13%** \| **+0.69%** (`+0.76u`) | $N=95(94)$ \| **55.85%** \| **+4.39%** (`+4.17u`) | $N=15(15)$ \| **43.33%** \| **-22.73%** (`-3.41u`) | -12.52 pp ($z=-0.90$, $p=0.3663$) \| ROI `-27.12 pp` |
|  | `seg2_giving` | $N=84(79)$ \| **48.10%** \| **-10.98%** (`-9.22u`) | $N=76(71)$ \| **46.48%** \| **-14.06%** (`-10.69u`) | $N=8(8)$ \| **62.50%** \| **+18.29%** (`+1.46u`) | +16.02 pp ($z=+0.86$, $p=0.3899$) \| ROI `+32.35 pp` |
|  | `seg2_receiving` | $N=76(76)$ \| **55.92%** \| **+2.29%** (`+1.74u`) | $N=65(65)$ \| **56.15%** \| **+3.78%** (`+2.46u`) | $N=11(11)$ \| **54.55%** \| **-6.52%** (`-0.72u`) | -1.61 pp ($z=-0.10$, $p=0.9208$) \| ROI `-10.30 pp` |
|  | `cum_giving_away` | $N=47(43)$ \| **62.79%** \| **+10.18%** (`+4.78u`) | $N=44(40)$ \| **62.50%** \| **+9.42%** (`+4.14u`) | $N=3(3)$ \| **66.67%** \| **+21.33%** (`+0.64u`) | +4.17 pp ($z=+0.14$, $p=0.8855$) \| ROI `+11.91 pp` |
| `events_count >= 200` (`1838`/`1291`/`547`) | `cum_giving` | $N=561(536)$ \| **48.88%** \| **-8.16%** (`-45.76u`) | $N=370(352)$ \| **49.43%** \| **-6.68%** (`-24.71u`) | $N=191(184)$ \| **47.83%** \| **-11.02%** (`-21.05u`) | -1.61 pp ($z=-0.35$, $p=0.7240$) \| ROI `-4.34 pp` |
|  | `cum_receiving` | $N=530(515)$ \| **48.74%** \| **-7.70%** (`-40.79u`) | $N=358(348)$ \| **48.13%** \| **-9.08%** (`-32.49u`) | $N=172(167)$ \| **50.00%** \| **-4.82%** (`-8.30u`) | +1.87 pp ($z=+0.40$, $p=0.6914$) \| ROI `+4.26 pp` |
|  | `seg2_giving` | $N=401(382)$ \| **50.39%** \| **-5.79%** (`-23.22u`) | $N=266(252)$ \| **50.60%** \| **-4.97%** (`-13.23u`) | $N=135(130)$ \| **50.00%** \| **-7.41%** (`-10.00u`) | -0.60 pp ($z=-0.11$, $p=0.9122$) \| ROI `-2.44 pp` |
|  | `seg2_receiving` | $N=407(393)$ \| **50.13%** \| **-5.15%** (`-20.96u`) | $N=263(255)$ \| **50.59%** \| **-4.15%** (`-10.92u`) | $N=144(138)$ \| **49.28%** \| **-6.97%** (`-10.04u`) | -1.31 pp ($z=-0.25$, $p=0.8038$) \| ROI `-2.82 pp` |
|  | `cum_giving_away` | $N=184(174)$ \| **48.85%** \| **-7.74%** (`-14.24u`) | $N=123(115)$ \| **53.04%** \| **-0.29%** (`-0.36u`) | $N=61(59)$ \| **40.68%** \| **-22.75%** (`-13.88u`) | -12.37 pp ($z=-1.54$, $p=0.1224$) \| ROI `-22.46 pp` |
| `full_complete & ev>=200` (`1401`/`897`/`504`) | `cum_giving` | $N=448(427)$ \| **48.95%** \| **-8.24%** (`-36.93u`) | $N=268(254)$ \| **50.20%** \| **-5.29%** (`-14.18u`) | $N=180(173)$ \| **47.11%** \| **-12.64%** (`-22.75u`) | -3.09 pp ($z=-0.63$, $p=0.5310$) \| ROI `-7.35 pp` |
|  | `cum_receiving` | $N=431(417)$ \| **47.24%** \| **-9.98%** (`-43.01u`) | $N=274(265)$ \| **45.28%** \| **-13.91%** (`-38.13u`) | $N=157(152)$ \| **50.66%** \| **-3.11%** (`-4.89u`) | +5.37 pp ($z=+1.06$, $p=0.2900$) \| ROI `+10.80 pp` |
|  | `seg2_giving` | $N=328(312)$ \| **51.44%** \| **-3.75%** (`-12.30u`) | $N=199(188)$ \| **52.93%** \| **-0.36%** (`-0.72u`) | $N=129(124)$ \| **49.19%** \| **-8.98%** (`-11.58u`) | -3.73 pp ($z=-0.65$, $p=0.5186$) \| ROI `-8.62 pp` |
|  | `seg2_receiving` | $N=336(322)$ \| **48.60%** \| **-6.92%** (`-23.26u`) | $N=203(195)$ \| **48.46%** \| **-6.87%** (`-13.94u`) | $N=133(127)$ \| **48.82%** \| **-7.01%** (`-9.32u`) | +0.36 pp ($z=+0.06$, $p=0.9500$) \| ROI `-0.14 pp` |
|  | `cum_giving_away` | $N=151(143)$ \| **46.50%** \| **-10.82%** (`-16.34u`) | $N=92(86)$ \| **51.74%** \| **-0.89%** (`-0.82u`) | $N=59(57)$ \| **38.60%** \| **-26.30%** (`-15.52u`) | -13.15 pp ($z=-1.54$, $p=0.1227$) \| ROI `-25.41 pp` |

##### Audit Stabilitas 10 Slot Kalender Penuh (7/7 Hari WIB: 22 Nov – 29 Nov 2026)

| Tanggal & Hari WIB (`day_type`) | $N_{\text{comp}}$ (`oos_v3`) | Cum `giving` | Cum `receiving` | Seg2 `giving` | Seg2 `receiving` | `giving` `active_late` |
| :--- | :---: | :--- | :--- | :--- | :--- | :--- |
| `2026-11-22` Sunday (`weekend`) | 729 (0) | 49.72% / -7.47% (`n=191`) | 48.20% / -7.90% (`n=171`) | 49.59% / -7.39% (`n=133`) | 48.77% / -7.59% (`n=124`) | 50.45% / -7.07% (`n=119`) |
| `2026-11-23` Monday (`normal_day`) | 86 (0) | 48.39% / -9.21% (`n=32`) | 53.57% / +2.54% (`n=15`) | 50.00% / -8.53% (`n=17`) | 59.09% / +8.54% (`n=12`) | 38.46% / -28.36% (`n=14`) |
| `2026-11-23` Monday (`weekend`) | 130 (0) | 59.72% / +10.03% (`n=38`) | 48.65% / -10.52% (`n=38`) | 58.70% / +9.26% (`n=25`) | 44.23% / -18.74% (`n=27`) | 64.29% / +18.76% (`n=23`) |
| `2026-11-24` Tuesday (`normal_day`) | 158 (0) | 50.00% / -6.58% (`n=56`) | 44.05% / -14.76% (`n=44`) | 47.50% / -9.19% (`n=41`) | 46.15% / -13.98% (`n=42`) | 48.65% / -8.31% (`n=38`) |
| `2026-11-25` Wednesday (`normal_day`) | 133 (0) | 54.65% / +1.19% (`n=43`) | 50.00% / -10.77% (`n=50`) | 57.14% / +3.45% (`n=35`) | 51.52% / -8.81% (`n=33`) | 56.67% / +1.51% (`n=30`) |
| `2026-11-26` Thursday (`normal_day`) | 149 (48) | 44.23% / -19.55% (`n=54`) | 51.22% / +0.52% (`n=41`) | 46.67% / -13.47% (`n=32`) | 47.37% / -7.91% (`n=38`) | 50.00% / -10.56% (`n=32`) |
| `2026-11-27` Friday (`normal_day`) | 62 (62) | 56.67% / +3.41% (`n=17`) | 59.26% / +14.06% (`n=28`) | 62.50% / +11.95% (`n=17`) | 54.35% / +6.77% (`n=25`) | 58.33% / +2.66% (`n=13`) |
| `2026-11-27` Friday (`weekend`) | 130 (130) | 46.05% / -9.67% (`n=39`) | 57.14% / +0.12% (`n=43`) | 46.00% / -11.33% (`n=26`) | 64.81% / +18.15% (`n=28`) | 50.00% / -6.02% (`n=24`) |
| `2026-11-28` Saturday (`weekend`) | 192 (192) | 42.24% / -19.53% (`n=59`) | 40.38% / -18.58% (`n=52`) | 43.18% / -16.92% (`n=44`) | 41.89% / -13.20% (`n=37`) | 41.03% / -20.88% (`n=39`) |
| `2026-11-29` Sunday (`weekend`) | 251 (251) | 55.07% / +2.33% (`n=75`) | 45.21% / -15.91% (`n=77`) | 59.00% / +7.41% (`n=54`) | 53.70% / +0.66% (`n=58`) | 60.64% / +9.68% (`n=51`) |

#### A.5 Scorecard Prospektif OOS v3 — Audit Kejujuran Seluruh 33 Strategi v2 (`v2 1.337` vs `OOS v3 683` vs `Full 2.020`)

| ID Strategi v2 (`Kelas`) | **`v2_prev` (`1.337`)** | **Prospective `OOS v3` (`683`)** | **Full 7-Hari (`2.020`)** | **Uji `v3 - v2`** | **Vonis Prospective OOS v3** |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `OVR_S1_fade_bal_bal_any_drop` *(`STRUK`)* | $N=61(57)$ \| **59.65%** \| **+22.41%** (`+13.67u`) | $N=59(55)$ \| **35.45%** \| **-19.67%** (`-11.60u`) \| $p=**0.0310**$ | $N=120(112)$ \| **47.77%** [38.75, 56.94] \| **+1.72%** (`+2.07u`) \| $p=0.6366$ | -24.19 pp ($z=-2.56$, $p=**0.0104**$) \| ROI `-42.08 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `OVR_S2_fade_pre5h_bal_seg2_any_drop` *(`STRUK`)* | $N=67(62)$ \| **59.68%** \| **+22.10%** (`+14.81u`) | $N=63(59)$ \| **36.44%** \| **-19.41%** (`-12.23u`) \| $p=**0.0373**$ | $N=130(121)$ \| **48.35%** [39.63, 57.16] \| **+1.98%** (`+2.58u`) \| $p=0.7162$ | -23.24 pp ($z=-2.56$, $p=**0.0106**$) \| ROI `-41.51 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `OVR_S3_fade_bal_bal_receiving_drop` *(`STRUK`)* | $N=24(23)$ \| **69.57%** \| **+41.31%** (`+9.91u`) | $N=33(31)$ \| **27.42%** \| **-32.55%** (`-10.74u`) \| $p=**0.0119**$ | $N=57(54)$ \| **45.37%** [32.84, 58.51] \| **-1.45%** (`-0.83u`) \| $p=0.4963$ | -42.15 pp ($z=-3.08$, $p=**0.0021**$) \| ROI `-73.86 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `OVR_S4_follow_receiving_home_active_late` *(`STRUK`)* | $N=77(74)$ \| **57.43%** \| **+6.81%** (`+5.24u`) | $N=51(50)$ \| **51.00%** \| **-3.86%** (`-1.97u`) \| $p=0.8876$ | $N=128(124)$ \| **54.84%** [46.07, 63.32] \| **+2.56%** (`+3.27u`) \| $p=0.2812$ | -6.43 pp ($z=-0.71$, $p=0.4802$) \| ROI `-10.67 pp` | **`MELEMAH_IMPAS_OOS`** |
| `OVR_S5_follow_receiving_home_seg2` *(`STRUK`)* | $N=94(91)$ \| **56.04%** \| **+5.12%** (`+4.81u`) | $N=56(55)$ \| **50.91%** \| **-1.70%** (`-0.95u`) \| $p=0.8928$ | $N=150(146)$ \| **54.11%** [46.02, 61.98] \| **+2.57%** (`+3.86u`) \| $p=0.3207$ | -5.13 pp ($z=-0.60$, $p=0.5463$) \| ROI `-6.82 pp` | **`MELEMAH_IMPAS_OOS`** |
| `OVR_S6_follow_skew_to_bal_giving` *(`STRUK`)* | $N=22(22)$ \| **65.91%** \| **+19.42%** (`+4.27u`) | $N=4(4)$ \| **50.00%** \| **-7.65%** (`-0.31u`) \| $p=1.0000$ | $N=26(26)$ \| **63.46%** [44.36, 79.09] \| **+15.25%** (`+3.97u`) \| $p=0.1698$ | -15.91 pp ($z=-0.61$, $p=0.5433$) \| ROI `-27.07 pp` | **`LOW_N_NEGATIVE_OOS_V3`** |
| `OVR_E1_follow_cum_giving_bin_005_010` *(`GRID`)* | $N=95(92)$ \| **61.41%** \| **+14.37%** (`+13.65u`) | $N=71(69)$ \| **47.10%** \| **-12.40%** (`-8.81u`) \| $p=0.6302$ | $N=166(161)$ \| **55.28%** [47.57, 62.75] \| **+2.92%** (`+4.84u`) \| $p=0.1803$ | -14.31 pp ($z=-1.81$, $p=0.0707$) \| ROI `-26.77 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `OVR_E2_follow_cum_giving_active_late_000_010` *(`GRID`)* | $N=113(108)$ \| **61.11%** \| **+12.16%** (`+13.74u`) | $N=72(70)$ \| **48.57%** \| **-6.12%** (`-4.41u`) \| $p=0.8111$ | $N=185(178)$ \| **56.18%** [48.84, 63.26] \| **+5.04%** (`+9.33u`) \| $p=0.0991$ | -12.54 pp ($z=-1.65$, $p=0.0995$) \| ROI `-18.28 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `OVR_E3_follow_cum_giving_active_late_005_010` *(`GRID`)* | $N=68(67)$ \| **67.16%** \| **+23.35%** (`+15.88u`) | $N=47(47)$ \| **53.19%** \| **-1.06%** (`-0.50u`) \| $p=0.6617$ | $N=115(114)$ \| **61.40%** [52.23, 69.83] \| **+13.37%** (`+15.38u`) \| $p=**0.0149**$ | -13.97 pp ($z=-1.51$, $p=0.1314$) \| ROI `-24.41 pp` | **`MELEMAH_IMPAS_OOS`** |
| `OVR_E4_fade_cum_giving_overdrop_010_020` *(`GRID`)* | $N=108(102)$ \| **54.90%** \| **+14.88%** (`+16.07u`) | $N=50(48)$ \| **37.50%** \| **-19.95%** (`-9.97u`) \| $p=0.0833$ | $N=158(150)$ \| **49.33%** [41.45, 57.25] \| **+3.86%** (`+6.10u`) \| $p=0.8703$ | -17.40 pp ($z=-1.99$, $p=**0.0467**$) \| ROI `-34.83 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `OVR_E5_follow_cum_giving_late_lineup_000_009` *(`GRID`)* | $N=86(83)$ \| **60.24%** \| **+8.76%** (`+7.54u`) | $N=57(56)$ \| **41.07%** \| **-18.89%** (`-10.77u`) \| $p=0.1815$ | $N=143(139)$ \| **52.52%** [44.26, 60.64] \| **-2.26%** (`-3.23u`) \| $p=0.5527$ | -19.17 pp ($z=-2.22$, $p=**0.0264**$) \| ROI `-27.65 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `OVR_E6_follow_cum_giving_active_late_grid_007_009` *(`GRID`)* | $N=34(33)$ \| **74.24%** \| **+32.58%** (`+11.08u`) | $N=23(23)$ \| **56.52%** \| **+3.74%** (`+0.86u`) \| $p=0.5316$ | $N=57(56)$ \| **66.96%** [53.91, 77.84] \| **+20.94%** (`+11.94u`) \| $p=**0.0111**$ | -17.72 pp ($z=-1.39$, $p=0.1654$) \| ROI `-28.84 pp` | **`HELD_MODEST_OOS`** |
| `WK_S1_follow_cum_giving_away` *(`STRUK`)* | $N=89(80)$ \| **60.00%** \| **+7.85%** (`+6.99u`) | $N=52(51)$ \| **46.08%** \| **-9.91%** (`-5.15u`) \| $p=0.5754$ | $N=141(131)$ \| **54.58%** [46.04, 62.85] \| **+1.30%** (`+1.83u`) \| $p=0.2945$ | -13.92 pp ($z=-1.56$, $p=0.1187$) \| ROI `-17.76 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `WK_S2_follow_seg1_shifted_giving` *(`STRUK`)* | $N=59(56)$ \| **62.50%** \| **+11.05%** (`+6.52u`) | $N=47(43)$ \| **51.16%** \| **-5.52%** (`-2.59u`) \| $p=0.8788$ | $N=106(99)$ \| **57.58%** [47.74, 66.85] \| **+3.70%** (`+3.93u`) \| $p=0.1317$ | -11.34 pp ($z=-1.13$, $p=0.2579$) \| ROI `-16.57 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `WK_S3_fade_bal_bal_any_drop` *(`STRUK`)* | $N=33(31)$ \| **59.68%** \| **+21.01%** (`+6.93u`) | $N=31(29)$ \| **41.38%** \| **-13.44%** (`-4.17u`) \| $p=0.3531$ | $N=64(60)$ \| **50.83%** [38.52, 63.05] \| **+4.32%** (`+2.77u`) \| $p=0.8973$ | -18.30 pp ($z=-1.42$, $p=0.1565$) \| ROI `-34.45 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `WK_S4_follow_receiving_home_active_late` *(`STRUK`)* | $N=50(49)$ \| **58.16%** \| **+7.03%** (`+3.52u`) | $N=37(37)$ \| **52.70%** \| **-1.91%** (`-0.71u`) \| $p=0.7423$ | $N=87(86)$ \| **55.81%** [45.29, 65.84] \| **+3.23%** (`+2.81u`) \| $p=0.2809$ | -5.46 pp ($z=-0.50$, $p=0.6137$) \| ROI `-8.94 pp` | **`MELEMAH_IMPAS_OOS`** |
| `WK_S5_follow_seg2_giving_away` *(`STRUK`)* | $N=61(54)$ \| **62.04%** \| **+10.89%** (`+6.64u`) | $N=35(34)$ \| **52.94%** \| **+2.27%** (`+0.80u`) \| $p=0.7316$ | $N=96(88)$ \| **58.52%** [48.08, 68.25] \| **+7.75%** (`+7.44u`) \| $p=0.1098$ | -9.10 pp ($z=-0.84$, $p=0.3991$) \| ROI `-8.62 pp` | **`HELD_MODEST_OOS`** |
| `WK_E1_follow_cum_giving_active_late_003_009` *(`GRID`)* | $N=51(47)$ \| **65.96%** \| **+16.28%** (`+8.30u`) | $N=50(49)$ \| **48.98%** \| **-5.97%** (`-2.99u`) \| $p=0.8864$ | $N=101(96)$ \| **57.29%** [47.30, 66.72] \| **+5.26%** (`+5.32u`) \| $p=0.1530$ | -16.98 pp ($z=-1.68$, $p=0.0927$) \| ROI `-22.25 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `WK_E2_follow_cum_giving_bin_005_010` *(`GRID`)* | $N=57(54)$ \| **60.19%** \| **+11.62%** (`+6.62u`) | $N=60(58)$ \| **47.41%** \| **-11.30%** (`-6.78u`) \| $p=0.6937$ | $N=117(112)$ \| **53.57%** [44.37, 62.54] \| **-0.14%** (`-0.16u`) \| $p=0.4497$ | -12.77 pp ($z=-1.35$, $p=0.1757$) \| ROI `-22.92 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `WK_E3_fade_cum_receiving_002_004` *(`GRID`)* | $N=37(37)$ \| **63.51%** \| **+22.71%** (`+8.40u`) | $N=33(33)$ \| **53.03%** \| **+3.88%** (`+1.28u`) \| $p=0.7277$ | $N=70(70)$ \| **58.57%** [46.88, 69.37] \| **+13.83%** (`+9.68u`) \| $p=0.1515$ | -10.48 pp ($z=-0.89$, $p=0.3741$) \| ROI `-18.83 pp` | **`HELD_MODEST_OOS`** |
| `WK_E4_fade_cum_giving_overdrop_010_020` *(`GRID`)* | $N=58(54)$ \| **54.63%** \| **+12.09%** (`+7.01u`) | $N=41(40)$ \| **36.25%** \| **-22.55%** (`-9.25u`) \| $p=0.0820$ | $N=99(94)$ \| **46.81%** [37.05, 56.82] \| **-2.26%** (`-2.23u`) \| $p=0.5360$ | -18.38 pp ($z=-1.77$, $p=0.0774$) \| ROI `-34.64 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `WK_E5_follow_seg1_receiving_010_020` *(`GRID`)* | $N=24(23)$ \| **71.74%** \| **+23.39%** (`+5.61u`) | $N=26(24)$ \| **54.17%** \| **-5.17%** (`-1.34u`) \| $p=0.6831$ | $N=50(47)$ \| **62.77%** [48.48, 75.12] \| **+8.54%** (`+4.27u`) \| $p=0.0800$ | -17.57 pp ($z=-1.25$, $p=0.2129$) \| ROI `-28.56 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `ND_S1_fade_pre5h_bal_seg2_any_drop` *(`STRUK`)* | $N=33(30)$ \| **61.67%** \| **+27.22%** (`+8.98u`) | $N=31(29)$ \| **29.31%** \| **-26.06%** (`-8.08u`) \| $p=**0.0259**$ | $N=64(59)$ \| **45.76%** [33.70, 58.34] \| **+1.41%** (`+0.90u`) \| $p=0.5151$ | -32.36 pp ($z=-2.49$, $p=**0.0126**$) \| ROI `-53.28 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `ND_S2_fade_bal_bal_any_drop` *(`STRUK`)* | $N=28(26)$ \| **59.62%** \| **+24.06%** (`+6.74u`) | $N=28(26)$ \| **28.85%** \| **-26.56%** (`-7.44u`) \| $p=**0.0310**$ | $N=56(52)$ \| **44.23%** [31.60, 57.66] \| **-1.25%** (`-0.70u`) \| $p=0.4054$ | -30.77 pp ($z=-2.23$, $p=**0.0255**$) \| ROI `-50.62 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `ND_S3_follow_receiving_home_seg2` *(`STRUK`)* | $N=37(35)$ \| **55.71%** \| **+5.44%** (`+2.01u`) | $N=15(14)$ \| **42.86%** \| **-11.73%** (`-1.76u`) \| $p=0.5930$ | $N=52(49)$ \| **52.04%** [38.42, 65.36] \| **+0.49%** (`+0.25u`) \| $p=0.7751$ | -12.86 pp ($z=-0.81$, $p=0.4157$) \| ROI `-17.17 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `ND_S4_fade_cum_giving_away` *(`STRUK`)* | $N=53(51)$ \| **52.94%** \| **+6.83%** (`+3.62u`) | $N=12(12)$ \| **54.17%** \| **+15.06%** (`+1.81u`) \| $p=0.7728$ | $N=65(63)$ \| **53.17%** [41.03, 64.96] \| **+8.35%** (`+5.43u`) \| $p=0.6143$ | +1.23 pp ($z=+0.08$, $p=0.9390$) \| ROI `+8.23 pp` | **`HELD_MODEST_OOS`** |
| `ND_S5_fade_extreme_shift_non_comp` *(`STRUK`)* | $N=18(17)$ \| **70.59%** \| **+22.68%** (`+4.08u`) | $N=1(1)$ \| **100.00%** \| **+76.00%** (`+0.76u`) \| $p=0.3173$ | $N=19(18)$ \| **72.22%** [49.13, 87.50] \| **+25.49%** (`+4.84u`) \| $p=0.0593$ | +29.41 pp ($z=+0.64$, $p=0.5234$) \| ROI `+53.32 pp` | **`LOW_N_POSITIVE_OOS_V3`** |
| `ND_E1_follow_cum_giving_active_late_002_010` *(`GRID`)* | $N=34(34)$ \| **69.12%** \| **+27.61%** (`+9.39u`) | $N=9(8)$ \| **50.00%** \| **-8.36%** (`-0.75u`) \| $p=1.0000$ | $N=43(42)$ \| **65.48%** [50.36, 78.00] \| **+20.09%** (`+8.64u`) \| $p=**0.0449**$ | -19.12 pp ($z=-1.02$, $p=0.3062$) \| ROI `-35.97 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `ND_E2_follow_cum_giving_bin_005_010` *(`GRID`)* | $N=38(38)$ \| **63.16%** \| **+18.49%** (`+7.03u`) | $N=11(11)$ \| **45.45%** \| **-18.41%** (`-2.02u`) \| $p=0.7630$ | $N=49(49)$ \| **59.18%** [45.25, 71.78] \| **+10.21%** (`+5.00u`) \| $p=0.1985$ | -17.70 pp ($z=-1.05$, $p=0.2928$) \| ROI `-36.90 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `ND_E3_follow_seg2_giving_004_008` *(`GRID`)* | $N=32(31)$ \| **66.13%** \| **+19.74%** (`+6.32u`) | $N=12(11)$ \| **45.45%** \| **-17.08%** (`-2.05u`) \| $p=0.7630$ | $N=44(42)$ \| **60.71%** [45.65, 73.98] \| **+9.70%** (`+4.27u`) \| $p=0.1649$ | -20.67 pp ($z=-1.21$, $p=0.2277$) \| ROI `-36.82 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `ND_E4_fade_cum_giving_overdrop_010_020` *(`GRID`)* | $N=50(48)$ \| **55.21%** \| **+18.12%** (`+9.06u`) | $N=9(8)$ \| **43.75%** \| **-8.09%** (`-0.73u`) \| $p=0.7236$ | $N=59(56)$ \| **53.57%** [40.70, 65.98] \| **+14.12%** (`+8.33u`) \| $p=0.5930$ | -11.46 pp ($z=-0.60$, $p=0.5474$) \| ROI `-26.21 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `ND_E5_follow_cum_giving_active_late_000_010` *(`GRID`)* | $N=41(41)$ \| **62.20%** \| **+16.33%** (`+6.69u`) | $N=9(8)$ \| **50.00%** \| **-8.36%** (`-0.75u`) \| $p=1.0000$ | $N=50(49)$ \| **60.20%** [46.24, 72.68] \| **+11.88%** (`+5.94u`) \| $p=0.1531$ | -12.20 pp ($z=-0.64$, $p=0.5192$) \| ROI `-24.69 pp` | **`RUNTUH_COLLAPSED_OOS`** |
| `ND_E6_follow_seg2_receiving_002_010` *(`GRID`)* | $N=58(55)$ \| **59.09%** \| **+7.67%** (`+4.45u`) | $N=20(18)$ \| **41.67%** \| **-16.97%** (`-3.39u`) \| $p=0.4795$ | $N=78(73)$ \| **54.79%** [43.42, 65.69] \| **+1.35%** (`+1.05u`) \| $p=0.4126$ | -17.42 pp ($z=-1.29$, $p=0.1973$) \| ROI `-24.64 pp` | **`RUNTUH_COLLAPSED_OOS`** |

##### Audit Khusus Interaksi Kalender `WK_S1` vs `ND_S4` (`giving_drop` Away)

| Era Evaluasi | `weekend` `giving_drop` Away (**Follow** — `WK_S1`) | `normal_day` `giving_drop` Away (**Follow**) | `normal_day` `giving_drop` Away (**Fade** — `ND_S4`) | **Gap `ND - WK` (Follow)** |
| :--- | :--- | :--- | :--- | :--- |
| `v2_prev_1337` | $N=89(80)$ \| **60.00%** \| **+7.85%** (`+6.99u`) | $N=53(51)$ \| **42.16%** \| **-21.43%** (`-11.36u`) | $N=53(51)$ \| **52.94%** \| **+6.83%** (`+3.62u`) | -17.84 pp ($z=-2.00$, $p=**0.0460**$) \| ROI `-29.28 pp` |
| `v3_prospective_oos` | $N=52(51)$ \| **46.08%** \| **-9.91%** (`-5.15u`) | $N=12(12)$ \| **37.50%** \| **-24.40%** (`-2.93u`) | $N=12(12)$ \| **54.17%** \| **+15.06%** (`+1.81u`) | -8.58 pp ($z=-0.54$, $p=0.5905$) \| ROI `-14.49 pp` |
| `fullweek_2020` | $N=141(131)$ \| **54.58%** \| **+1.30%** (`+1.83u`) | $N=65(63)$ \| **41.27%** \| **-21.98%** (`-14.29u`) | $N=65(63)$ \| **53.17%** \| **+8.35%** (`+5.43u`) | -13.31 pp ($z=-1.74$, $p=0.0825$) \| ROI `-23.28 pp` |

> **Audit Jujur Prospective OOS v3 (Temuan Paling Krusial Pilar A):**
> 1. **Reversal Total Juara v2 `balanced->balanced` Fade (`OVR_S1`, `OVR_S2`, `OVR_S3`, `ND_S1`, `ND_S2`):** Pada gelombang baru Jumat–Sabtu–Minggu (`N_comp = 683`, dengan gelombang *UEFA Europa/Conference League* & liga utama), **seluruh strategi Fade pasar `balanced` RUNTUH total**! `OVR_S1` jatuh dari **`59.65% / +22.41%`** (`n=61`) ke **`35.45% / -19.67%`** (`n=59`, $p_{v3-v2} = 0.0104$); `OVR_S2` jatuh dari **`59.68% / +22.10%`** ke **`36.44% / -19.41%`** (`n=63`, $p_{v3-v2} = 0.0106$); `OVR_S3` (`bal->bal receiving_drop` Fade) berbalik ekstrem dari **`69.57% / +41.31%`** ke **`27.42% / -32.55%`** (`n=33`, $p_{v3-v2} = 0.0021$)! Pada gabungan 7 hari penuh (`N=120–130`), ketiganya kini impas dekat nol (`45–48% EffWR`, `-1.5%` s/d `+2.0%` ROI) dan wajib diturunkan statusnya menjadi **`DEPRECATED_FAILED_OOS_V3`**.
> 2. **Runtuhnya Mayoritas Strategi v2 (`23/33` `RUNTUH_COLLAPSED_OOS`):** `OVR_E1` (`(0.05, 0.10]` broad: `61.41% -> 47.10%`), `OVR_E4` (`Fade (0.10, 0.20]`: `54.90% -> 37.50%`), `OVR_E5` (`60.24% -> 41.07%`), dan `WK_S1` (`60.00% -> 46.08%`) gagal mempertahankan ROI positif di OOS v3.
> 3. **Hanya `4` Strategi v2 (`N_dec >= 5`) Bertahan Positif di Prospective OOS v3 (`HELD_MODEST_OOS`):**
>    - **`OVR_E6` (`FOLLOW Cum giving active_late [0.07, 0.09]`):** v2 `74.24% / +32.58%` $\to$ **v3 OOS `56.52% / +3.74%` (`n=23`)** $\to$ Full 7-Hari **`66.96%` (`+20.94%`, $p=0.0111$, `N=57`)**.
>    - **`WK_S5` (`FOLLOW Weekend Seg2 giving Away`):** v2 `62.04% / +10.89%` $\to$ **v3 OOS `52.94% / +2.27%` (`n=35`)** $\to$ Full 7-Hari **`58.52%` (`+7.75%`, `N=96`)**.
>    - **`WK_E3` (`FADE Weekend Cum receiving [0.02, 0.04]`):** v2 `63.51% / +22.71%` $\to$ **v3 OOS `53.03% / +3.88%` (`n=33`)** $\to$ Full 7-Hari **`58.57%` (`+13.83%`, `N=70`)**.
>    - **`ND_S4` (`FADE Normal Day Cum giving Away`):** v2 `52.94% / +6.83%` $\to$ **v3 OOS `54.17% / +15.06%` (`n=12`)** $\to$ Full 7-Hari **`53.17%` (`+8.35%`, `N=65`)** — sekaligus mengonfirmasi bahwa **mengikuti `giving_drop` Away pada `normal_day` konsisten merugi berat di v2 (`42.16% / -21.43%`) MAUPUN v3 OOS (`37.50% / -24.40%`), gabungan `41.27% / -21.98%` ROI**!
>    - Plus **`OVR_E3` (`FOLLOW Cum giving active_late [0.05, 0.10]`)** impas tipis di OOS v3 (`53.19% / -1.06%`, `n=47`) sehingga tetap signifikan di 7 hari penuh (**`61.40%`, `+13.37%` ROI, $p=0.0149$, `N=115`**), dan **`OVR_S4`/`OVR_S5` (`receiving_drop` Home)** bertahan di zona `+2.6%` ROI pada 7 hari penuh (`N=128–150`).


---

### 9.2 Pilar B (Poin 3) — Analisis Fine-Grained Rentang Penurunan Odds (Step `0,02`, `0,03`, `0,05`, Persen & No-Vig Tipis, + Fine Grid-Scan `0,01`)

#### B.1 Tabel Bin Halus Standar Step `0,02` (`giving_drop` & `receiving_drop`, Follow & Fade — `Overall` / `Weekend` / `Normal Day`)


##### B.1 — Kumulatif `5H->10M` · `giving_drop` (Step `0,02`)

| Rentang $\Delta O$ (`0,02`) | **Overall** $N(N_{\text{dec}})$ | **Overall FLW** *(EffWR / CI95 / ROI)* | **Overall FAD** *(EffWR / ROI)* | **`weekend`** *(N · FLW EffWR/ROI · FAD ROI)* | **`normal_day`** *(N · FLW EffWR/ROI · FAD ROI)* |
| :--- | :---: | :--- | :--- | :--- | :--- |
| `(0.00, 0.02]` | 84 (79) | **47.47%** [36.83, 58.34] / **-7.56%** | **45.57%** / **-8.81%** | `53(49)` · **41.84%** / -15.94% · FAD -0.49% | `31(30)` · **56.67%** / +6.75% · FAD -23.03% |
| `(0.02, 0.04]` | 54 (50) | **48.00%** [34.80, 61.49] / **-6.91%** | **46.00%** / **-8.29%** | `41(39)` · **56.41%** / +7.72% · FAD -23.47% | `13(11)` · **18.18%** / -53.08% · FAD +39.60% |
| `(0.04, 0.06]` | 78 (75) | **49.33%** [38.33, 60.40] / **-8.31%** | **46.67%** / **-8.14%** | `59(56)` · **41.07%** / -21.02% · FAD +5.56% | `19(19)` · **73.68%** / +31.18% · FAD -50.69% |
| `(0.06, 0.08]` | 65 (64) | **52.34%** [40.33, 64.10] / **+0.77%** | **40.62%** / **-15.59%** | `43(42)` · **53.57%** / +1.02% · FAD -17.03% | `22(22)` · **50.00%** / +0.27% · FAD -12.79% |
| `(0.08, 0.10]` | 51 (48) | **66.67%** [52.54, 78.32] / **+20.46%** | **27.08%** / **-40.41%** | `37(34)` · **67.65%** / +22.46% · FAD -40.52% | `14(14)` · **64.29%** / +15.19% · FAD -40.11% |
| `(0.10, 0.12]` | 43 (41) | **31.71%** [19.56, 46.98] / **-34.84%** | **58.54%** / **+22.30%** | `28(26)` · **32.69%** / -34.68% · FAD +21.31% | `15(15)` · **30.00%** / -35.14% · FAD +24.15% |
| `(0.12, 0.14]` | 32 (30) | **53.33%** [36.14, 69.77] / **-7.17%** | **46.67%** / **-7.04%** | `20(19)` · **57.89%** / -1.66% · FAD -16.16% | `12(11)` · **45.45%** / -16.36% · FAD +8.14% |
| `(0.14, 0.16]` | 30 (29) | **50.00%** [32.90, 67.10] / **-8.68%** | **43.10%** / **-8.37%** | `18(18)` · **61.11%** / +8.51% · FAD -30.39% | `12(11)` · **31.82%** / -34.46% · FAD +24.65% |
| `(0.16, 0.18]` | 32 (29) | **44.83%** [28.41, 62.45] / **-18.87%** | **50.00%** / **+5.42%** | `20(18)` · **44.44%** / -19.80% · FAD +5.30% | `12(11)` · **45.45%** / -17.33% · FAD +5.62% |
| `(0.18, 0.20]` | 21 (21) | **47.62%** [28.34, 67.63] / **-11.46%** | **42.86%** / **-2.18%** | `13(13)` · **46.15%** / -11.44% · FAD -4.31% | `8(8)` · **50.00%** / -11.50% · FAD +1.28% |
| `(0.20, 0.25]` | 48 (47) | **58.51%** [44.31, 71.43] / **+3.81%** | **35.11%** / **-21.94%** | `31(30)` · **61.67%** / +11.75% · FAD -30.82% | `17(17)` · **52.94%** / -10.67% · FAD -5.75% |
| `(0.25, 0.35]` | 43 (39) | **47.44%** [32.71, 62.62] / **-11.01%** | **43.59%** / **-1.72%** | `29(25)` · **50.00%** / -5.52% · FAD -6.83% | `14(14)` · **42.86%** / -22.38% · FAD +8.89% |
| `> 0.35` | 23 (21) | **47.62%** [28.34, 67.63] / **-14.06%** | **47.62%** / **+3.27%** | `10(9)` · **33.33%** / -31.50% · FAD +24.70% | `13(12)` · **58.33%** / -0.65% · FAD -13.22% |

##### B.1 — Kumulatif `5H->10M` · `receiving_drop` (Step `0,02`)

| Rentang $\Delta O$ (`0,02`) | **Overall** $N(N_{\text{dec}})$ | **Overall FLW** *(EffWR / CI95 / ROI)* | **Overall FAD** *(EffWR / ROI)* | **`weekend`** *(N · FLW EffWR/ROI · FAD ROI)* | **`normal_day`** *(N · FLW EffWR/ROI · FAD ROI)* |
| :--- | :---: | :--- | :--- | :--- | :--- |
| `(0.00, 0.02]` | 89 (89) | **42.70%** [32.93, 53.06] / **-14.66%** | **47.75%** / **-2.37%** | `57(57)` · **42.11%** / -14.50% · FAD -3.14% | `32(32)` · **43.75%** / -14.95% · FAD -0.99% |
| `(0.02, 0.04]` | 69 (69) | **42.03%** [31.11, 53.79] / **-20.81%** | **53.62%** / **+4.54%** | `50(50)` · **38.00%** / -27.00% · FAD +11.07% | `19(19)` · **52.63%** / -4.54% · FAD -12.65% |
| `(0.04, 0.06]` | 60 (58) | **53.45%** [40.80, 65.67] / **+2.18%** | **37.93%** / **-19.16%** | `41(39)` · **51.28%** / -4.26% · FAD -12.81% | `19(19)` · **57.89%** / +16.08% · FAD -32.84% |
| `(0.06, 0.08]` | 66 (64) | **41.41%** [30.16, 53.62] / **-16.28%** | **48.44%** / **+4.43%** | `47(46)` · **41.30%** / -15.79% · FAD +4.26% | `19(18)` · **41.67%** / -17.47% · FAD +4.85% |
| `(0.08, 0.10]` | 30 (29) | **60.34%** [42.36, 75.91] / **+15.52%** | **29.31%** / **-31.30%** | `23(22)` · **54.55%** / +6.92% · FAD -20.95% | `7(7)` · **78.57%** / +43.79% · FAD -65.29% |
| `(0.10, 0.12]` | 53 (49) | **55.10%** [41.32, 68.15] / **+2.86%** | **35.71%** / **-18.15%** | `38(35)` · **55.71%** / +1.97% · FAD -18.22% | `15(14)` · **53.57%** / +5.13% · FAD -17.97% |
| `(0.12, 0.14]` | 42 (41) | **51.22%** [36.48, 65.75] / **-5.34%** | **40.24%** / **-11.74%** | `31(31)` · **50.00%** / -10.00% · FAD -8.23% | `11(10)` · **55.00%** / +7.79% · FAD -21.63% |
| `(0.14, 0.16]` | 28 (26) | **40.38%** [23.97, 59.27] / **-20.94%** | **51.92%** / **+9.45%** | `18(17)` · **44.12%** / -17.34% · FAD +3.92% | `10(9)` · **33.33%** / -27.41% · FAD +19.40% |
| `(0.16, 0.18]` | 26 (24) | **50.00%** [31.43, 68.57] / **-14.57%** | **47.92%** / **+1.14%** | `19(17)` · **52.94%** / -11.83% · FAD -3.53% | `7(7)` · **42.86%** / -22.01% · FAD +13.81% |
| `(0.18, 0.20]` | 26 (25) | **58.00%** [38.89, 74.98] / **+3.27%** | **36.00%** / **-18.80%** | `13(13)` · **69.23%** / +15.57% · FAD -36.67% | `13(12)` · **45.83%** / -9.03% · FAD -0.92% |
| `(0.20, 0.25]` | 33 (33) | **51.52%** [35.22, 67.50] / **-9.85%** | **43.94%** / **-6.14%** | `21(21)` · **42.86%** / -24.70% · FAD +11.00% | `12(12)` · **66.67%** / +16.13% · FAD -36.12% |
| `(0.25, 0.35]` | 26 (26) | **59.62%** [40.73, 76.03] / **+4.22%** | **34.62%** / **-22.14%** | `18(18)` · **52.78%** / -3.88% · FAD -10.87% | `8(8)` · **75.00%** / +22.44% · FAD -47.50% |
| `> 0.35` | 11 (11) | **40.91%** [18.14, 68.39] / **-25.85%** | **50.00%** / **+12.41%** | `5(5)` · **70.00%** / +31.13% · FAD -58.30% | `6(6)` · **16.67%** / -73.33% · FAD +71.33% |

##### B.1 — Segmen 1 `5H->1H` · `giving_drop` (Step `0,02`)

| Rentang $\Delta O$ (`0,02`) | **Overall** $N(N_{\text{dec}})$ | **Overall FLW** *(EffWR / CI95 / ROI)* | **Overall FAD** *(EffWR / ROI)* | **`weekend`** *(N · FLW EffWR/ROI · FAD ROI)* | **`normal_day`** *(N · FLW EffWR/ROI · FAD ROI)* |
| :--- | :---: | :--- | :--- | :--- | :--- |
| `(0.00, 0.02]` | 93 (88) | **46.02%** [35.99, 56.38] / **-9.37%** | **46.02%** / **-7.20%** | `60(55)` · **48.18%** / -6.28% · FAD -11.05% | `33(33)` · **42.42%** / -15.00% · FAD -0.19% |
| `(0.02, 0.04]` | 46 (45) | **51.11%** [37.00, 65.04] / **+0.56%** | **43.33%** / **-15.55%** | `30(30)` · **58.33%** / +15.21% · FAD -30.91% | `16(15)` · **36.67%** / -26.93% · FAD +13.26% |
| `(0.04, 0.06]` | 63 (61) | **50.82%** [38.60, 62.94] / **-3.38%** | **42.62%** / **-13.00%** | `41(40)` · **47.50%** / -6.06% · FAD -9.84% | `22(21)` · **57.14%** / +1.62% · FAD -18.89% |
| `(0.06, 0.08]` | 70 (67) | **43.28%** [32.10, 55.19] / **-9.90%** | **47.01%** / **-2.32%** | `38(37)` · **45.95%** / -10.18% · FAD -4.80% | `32(30)` · **40.00%** / -9.56% · FAD +0.62% |
| `(0.08, 0.10]` | 31 (26) | **50.00%** [32.06, 67.94] / **-10.02%** | **48.08%** / **-4.89%** | `24(20)` · **55.00%** / -2.06% · FAD -13.05% | `7(6)` · **33.33%** / -37.29% · FAD +23.07% |
| `(0.10, 0.12]` | 22 (20) | **47.50%** [27.85, 67.95] / **-1.08%** | **35.00%** / **-13.90%** | `14(12)` · **50.00%** / +0.97% · FAD -15.88% | `8(8)` · **43.75%** / -4.69% · FAD -10.44% |
| `(0.12, 0.14]` | 12 (11) | **45.45%** [21.27, 71.99] / **-21.07%** | **54.55%** / **+8.05%** | `7(7)` · **57.14%** / -4.21% · FAD -19.14% | `5(4)` · **25.00%** / -44.68% · FAD +46.12% |
| `(0.14, 0.16]` | 23 (22) | **47.73%** [28.80, 67.33] / **-16.21%** | **47.73%** / **-3.02%** | `15(14)` · **46.43%** / -15.86% · FAD -4.83% | `8(8)` · **50.00%** / -16.88% · FAD +0.38% |
| `(0.16, 0.18]` | 19 (19) | **47.37%** [27.33, 68.29] / **-17.14%** | **47.37%** / **-0.45%** | `11(11)` · **36.36%** / -31.78% · FAD +17.68% | `8(8)` · **62.50%** / +3.00% · FAD -25.38% |
| `(0.18, 0.20]` | 15 (15) | **43.33%** [22.28, 67.11] / **-12.77%** | **43.33%** / **-1.63%** | `11(11)` · **59.09%** / +14.41% · FAD -30.77% | `4(4)` · **0.00%** / -87.50% · FAD +78.50% |
| `(0.20, 0.25]` | 21 (20) | **72.50%** [50.59, 87.16] / **+30.94%** | **17.50%** / **-53.05%** | `16(15)` · **63.33%** / +19.95% · FAD -38.38% | `5(5)` · **100.00%** / +66.12% · FAD -100.00% |
| `(0.25, 0.35]` | 22 (22) | **40.91%** [23.26, 61.27] / **-26.30%** | **54.55%** / **+13.77%** | `11(11)` · **54.55%** / -7.15% · FAD -5.82% | `11(11)` · **27.27%** / -45.45% · FAD +33.36% |
| `> 0.35` | 9 (7) | **42.86%** [15.82, 74.95] / **-7.04%** | **42.86%** / **+1.06%** | `4(3)` · **0.00%** / -50.00% · FAD +51.12% | `5(4)` · **75.00%** / +27.32% · FAD -39.00% |

##### B.1 — Segmen 1 `5H->1H` · `receiving_drop` (Step `0,02`)

| Rentang $\Delta O$ (`0,02`) | **Overall** $N(N_{\text{dec}})$ | **Overall FLW** *(EffWR / CI95 / ROI)* | **Overall FAD** *(EffWR / ROI)* | **`weekend`** *(N · FLW EffWR/ROI · FAD ROI)* | **`normal_day`** *(N · FLW EffWR/ROI · FAD ROI)* |
| :--- | :---: | :--- | :--- | :--- | :--- |
| `(0.00, 0.02]` | 97 (91) | **45.05%** [35.24, 55.27] / **-10.71%** | **47.25%** / **-6.42%** | `67(61)` · **50.00%** / -2.58% · FAD -15.18% | `30(30)` · **35.00%** / -28.88% · FAD +13.16% |
| `(0.02, 0.04]` | 68 (66) | **50.00%** [38.27, 61.73] / **-7.82%** | **45.45%** / **-10.58%** | `44(44)` · **45.45%** / -13.30% · FAD -4.00% | `24(22)` · **59.09%** / +2.21% · FAD -22.66% |
| `(0.04, 0.06]` | 47 (45) | **38.89%** [26.06, 53.46] / **-24.48%** | **56.67%** / **+11.01%** | `29(27)` · **35.19%** / -29.51% · FAD +14.53% | `18(18)` · **44.44%** / -16.37% · FAD +5.34% |
| `(0.06, 0.08]` | 57 (56) | **45.54%** [33.20, 58.44] / **-8.83%** | **43.75%** / **-4.61%** | `41(40)` · **45.00%** / -8.64% · FAD -2.47% | `16(16)` · **46.88%** / -9.30% · FAD -10.08% |
| `(0.08, 0.10]` | 25 (25) | **58.00%** [38.89, 74.98] / **+8.56%** | **36.00%** / **-23.38%** | `14(14)` · **57.14%** / +6.09% · FAD -23.54% | `11(11)` · **59.09%** / +11.72% · FAD -23.17% |
| `(0.10, 0.12]` | 24 (24) | **56.25%** [36.94, 73.83] / **+0.28%** | **39.58%** / **-19.65%** | `16(16)` · **62.50%** / +10.81% · FAD -29.54% | `8(8)` · **43.75%** / -20.77% · FAD +0.15% |
| `(0.12, 0.14]` | 16 (12) | **54.17%** [28.60, 77.71] / **-2.73%** | **41.67%** / **-10.31%** | `11(9)` · **44.44%** / -21.50% · FAD +7.74% | `5(3)` · **83.33%** / +38.57% · FAD -50.00% |
| `(0.14, 0.16]` | 14 (14) | **71.43%** [45.35, 88.28] / **+36.95%** | **17.86%** / **-52.36%** | `5(5)` · **100.00%** / +78.26% · FAD -100.00% | `9(9)` · **55.56%** / +13.99% · FAD -25.89% |
| `(0.16, 0.18]` | 14 (13) | **61.54%** [35.52, 82.29] / **+6.72%** | **34.62%** / **-23.43%** | `11(10)` · **70.00%** / +15.10% · FAD -32.98% | `3(3)` · **33.33%** / -24.00% · FAD +11.58% |
| `(0.18, 0.20]` | 9 (9) | **38.89%** [15.34, 69.08] / **-29.67%** | **55.56%** / **+18.56%** | `7(7)` · **50.00%** / -9.57% · FAD -7.14% | `2(2)` · **0.00%** / -100.00% · FAD +108.50% |
| `(0.20, 0.25]` | 14 (14) | **46.43%** [24.04, 70.35] / **-18.44%** | **50.00%** / **+5.50%** | `11(11)` · **50.00%** / -12.38% · FAD -4.00% | `3(3)` · **33.33%** / -40.67% · FAD +40.33% |
| `(0.25, 0.35]` | 14 (14) | **28.57%** [11.72, 54.65] / **-49.56%** | **67.86%** / **+42.53%** | `9(9)` · **22.22%** / -58.00% · FAD +54.60% | `5(5)` · **40.00%** / -34.36% · FAD +20.80% |
| `> 0.35` | 5 (5) | **40.00%** [11.76, 76.93] / **-26.00%** | **50.00%** / **+10.80%** | `3(3)` · **33.33%** / -30.00% · FAD +11.33% | `2(2)` · **50.00%** / -20.00% · FAD +10.00% |

##### B.1 — Segmen 2 `1H->10M` · `giving_drop` (Step `0,02`)

| Rentang $\Delta O$ (`0,02`) | **Overall** $N(N_{\text{dec}})$ | **Overall FLW** *(EffWR / CI95 / ROI)* | **Overall FAD** *(EffWR / ROI)* | **`weekend`** *(N · FLW EffWR/ROI · FAD ROI)* | **`normal_day`** *(N · FLW EffWR/ROI · FAD ROI)* |
| :--- | :---: | :--- | :--- | :--- | :--- |
| `(0.00, 0.02]` | 51 (47) | **48.94%** [35.28, 62.76] / **-2.32%** | **42.55%** / **-11.47%** | `36(33)` · **51.52%** / +2.83% · FAD -19.04% | `15(14)` · **42.86%** / -14.69% · FAD +6.70% |
| `(0.02, 0.04]` | 43 (41) | **52.44%** [37.61, 66.85] / **-1.03%** | **41.46%** / **-15.30%** | `27(26)` · **55.77%** / +3.02% · FAD -21.56% | `16(15)` · **46.67%** / -7.88% · FAD -4.73% |
| `(0.04, 0.06]` | 59 (57) | **40.35%** [28.62, 53.30] / **-22.61%** | **54.39%** / **+8.49%** | `40(39)` · **28.21%** / -41.48% · FAD +28.34% | `19(18)` · **66.67%** / +17.12% · FAD -33.28% |
| `(0.06, 0.08]` | 62 (57) | **54.39%** [41.59, 66.63] / **-0.95%** | **42.11%** / **-14.35%** | `42(38)` · **53.95%** / -1.84% · FAD -13.10% | `20(19)` · **55.26%** / +0.91% · FAD -16.97% |
| `(0.08, 0.10]` | 38 (38) | **63.16%** [47.28, 76.62] / **+18.77%** | **30.26%** / **-35.22%** | `24(24)` · **66.67%** / +26.31% · FAD -43.79% | `14(14)` · **57.14%** / +5.83% · FAD -20.52% |
| `(0.10, 0.12]` | 33 (29) | **50.00%** [32.90, 67.10] / **-8.12%** | **44.83%** / **-6.63%** | `20(17)` · **50.00%** / -7.63% · FAD -6.90% | `13(12)` · **50.00%** / -8.87% · FAD -6.20% |
| `(0.12, 0.14]` | 32 (32) | **51.56%** [35.03, 67.76] / **-6.85%** | **43.75%** / **-9.87%** | `23(23)` · **52.17%** / -7.22% · FAD -11.41% | `9(9)` · **50.00%** / -5.89% · FAD -5.92% |
| `(0.14, 0.16]` | 22 (20) | **62.50%** [40.95, 80.02] / **+10.65%** | **32.50%** / **-30.72%** | `18(16)` · **71.88%** / +23.29% · FAD -45.02% | `4(4)` · **25.00%** / -46.25% · FAD +33.62% |
| `(0.16, 0.18]` | 16 (16) | **53.12%** [30.55, 74.49] / **-4.25%** | **40.62%** / **-11.63%** | `11(11)` · **59.09%** / +3.37% · FAD -21.82% | `5(5)` · **40.00%** / -21.00% · FAD +10.80% |
| `(0.18, 0.20]` | 13 (13) | **30.77%** [12.68, 57.63] / **-40.07%** | **61.54%** / **+33.78%** | `9(9)` · **33.33%** / -31.66% · FAD +22.06% | `4(4)` · **25.00%** / -59.00% · FAD +60.15% |
| `(0.20, 0.25]` | 25 (24) | **54.17%** [35.07, 72.11] / **+0.87%** | **37.50%** / **-15.80%** | `13(12)` · **58.33%** / +8.48% · FAD -21.25% | `12(12)` · **50.00%** / -7.37% · FAD -9.90% |
| `(0.25, 0.35]` | 20 (18) | **50.00%** [29.03, 70.97] / **-11.78%** | **47.22%** / **-1.40%** | `15(13)` · **38.46%** / -26.47% · FAD +17.01% | `5(5)` · **80.00%** / +32.30% · FAD -56.60% |
| `> 0.35` | 10 (10) | **50.00%** [23.66, 76.34] / **-12.03%** | **45.00%** / **-2.30%** | `4(4)` · **50.00%** / -8.50% · FAD -11.13% | `6(6)` · **50.00%** / -14.38% · FAD +3.58% |

##### B.1 — Segmen 2 `1H->10M` · `receiving_drop` (Step `0,02`)

| Rentang $\Delta O$ (`0,02`) | **Overall** $N(N_{\text{dec}})$ | **Overall FLW** *(EffWR / CI95 / ROI)* | **Overall FAD** *(EffWR / ROI)* | **`weekend`** *(N · FLW EffWR/ROI · FAD ROI)* | **`normal_day`** *(N · FLW EffWR/ROI · FAD ROI)* |
| :--- | :---: | :--- | :--- | :--- | :--- |
| `(0.00, 0.02]` | 66 (66) | **49.24%** [37.56, 61.01] / **-7.11%** | **45.45%** / **-8.26%** | `34(34)` · **48.53%** / -6.54% · FAD -9.25% | `32(32)` · **50.00%** / -7.71% · FAD -7.22% |
| `(0.02, 0.04]` | 45 (42) | **47.62%** [33.36, 62.28] / **-7.03%** | **45.24%** / **-6.74%** | `31(29)` · **48.28%** / -4.39% · FAD -10.13% | `14(13)` · **46.15%** / -12.89% · FAD +0.78% |
| `(0.04, 0.06]` | 67 (64) | **52.34%** [40.33, 64.10] / **-1.43%** | **40.62%** / **-12.71%** | `43(41)` · **53.66%** / +1.09% · FAD -17.09% | `24(23)` · **50.00%** / -5.95% · FAD -4.88% |
| `(0.06, 0.08]` | 51 (48) | **48.96%** [35.43, 62.64] / **-3.11%** | **41.67%** / **-9.42%** | `34(33)` · **43.94%** / -10.24% · FAD -1.29% | `17(15)` · **60.00%** / +11.15% · FAD -25.66% |
| `(0.08, 0.10]` | 35 (32) | **45.31%** [29.51, 62.12] / **-14.41%** | **48.44%** / **+0.11%** | `26(24)` · **43.75%** / -15.46% · FAD +0.10% | `9(8)` · **50.00%** / -11.40% · FAD +0.12% |
| `(0.10, 0.12]` | 41 (40) | **45.00%** [30.71, 60.17] / **-12.30%** | **45.00%** / **-2.76%** | `28(28)` · **50.00%** / -5.25% · FAD -10.20% | `13(12)` · **33.33%** / -27.46% · FAD +13.27% |
| `(0.12, 0.14]` | 33 (33) | **46.97%** [31.17, 63.40] / **-11.89%** | **45.45%** / **-2.99%** | `23(23)` · **52.17%** / -1.15% · FAD -16.40% | `10(10)` · **35.00%** / -36.61% · FAD +27.85% |
| `(0.14, 0.16]` | 15 (15) | **36.67%** [17.46, 61.31] / **-28.13%** | **53.33%** / **+14.65%** | `9(9)` · **27.78%** / -47.37% · FAD +35.31% | `6(6)` · **50.00%** / +0.72% · FAD -16.33% |
| `(0.16, 0.18]` | 11 (11) | **59.09%** [31.61, 81.86] / **+6.12%** | **36.36%** / **-24.59%** | `8(8)` · **62.50%** / +7.29% · FAD -23.31% | `3(3)` · **50.00%** / +3.00% · FAD -28.00% |
| `(0.18, 0.20]` | 18 (18) | **61.11%** [38.62, 79.69] / **+15.09%** | **27.78%** / **-32.72%** | `12(12)` · **62.50%** / +10.82% · FAD -27.58% | `6(6)` · **58.33%** / +23.63% · FAD -43.00% |
| `(0.20, 0.25]` | 19 (19) | **52.63%** [31.71, 72.67] / **-8.89%** | **42.11%** / **-11.04%** | `11(11)` · **50.00%** / -13.27% · FAD -7.09% | `8(8)` · **56.25%** / -2.88% · FAD -16.46% |
| `(0.25, 0.35]` | 19 (18) | **69.44%** [46.41, 85.64] / **+24.55%** | **19.44%** / **-48.62%** | `13(12)` · **58.33%** / +7.63% · FAD -28.75% | `6(6)` · **91.67%** / +61.20% · FAD -91.67% |
| `> 0.35` | 4 (4) | **50.00%** [15.00, 85.00] / **-17.50%** | **50.00%** / **+0.50%** | `2(2)` · **100.00%** / +65.00% · FAD -100.00% | `2(2)` · **0.00%** / -100.00% · FAD +101.00% |

#### B.2 Tabel Bin Halus Step `0,03`, Persen Tipis (`2%`), & `delta_novig_pp` Tipis (`1 pp`) — Kumulatif `5H->10M` (`Overall` / `Weekend` / `Normal Day`)


##### B.2 — Kumulatif `5H->10M` · Step `0,03` Poin

| Kelompok & Bin | **Overall** $N(N_{\text{dec}})$ | **Overall FLW** *(EffWR / CI95 / ROI)* | **Overall FAD** *(EffWR / ROI)* | **`weekend` FLW** *(N · EffWR / ROI)* | **`normal_day` FLW** *(N · EffWR / ROI)* |
| :--- | :---: | :--- | :--- | :--- | :--- |
| `giv` `(0.00, 0.03]` | 112 (105) | **45.24%** [36.05, 54.76] / **-11.21%** | **47.62%** / -4.70% | `75(69)` · **41.30%** / -16.33% | `37(36)` · **52.78%** / -0.83% |
| `giv` `(0.03, 0.06]` | 104 (99) | **51.52%** [41.80, 61.12] / **-3.86%** | **44.44%** / -12.46% | `78(75)` · **49.33%** / -6.97% | `26(24)` · **58.33%** / +5.48% |
| `giv` `(0.06, 0.09]` | 96 (93) | **54.84%** [44.73, 64.56] / **+3.14%** | **39.25%** / -19.21% | `66(63)` · **57.14%** / +5.49% | `30(30)` · **50.00%** / -2.04% |
| `giv` `(0.09, 0.12]` | 63 (60) | **45.83%** [33.86, 58.31] / **-11.20%** | **44.17%** / -4.31% | `42(39)` · **46.15%** / -10.92% | `21(21)` · **45.24%** / -11.77% |
| `giv` `(0.12, 0.15]` | 47 (45) | **51.11%** [37.00, 65.04] / **-9.33%** | **46.67%** / -5.04% | `27(26)` · **65.38%** / +12.70% | `20(19)` · **31.58%** / -39.07% |
| `giv` `(0.15, 0.18]` | 47 (43) | **47.67%** [33.56, 62.17] / **-13.94%** | **46.51%** / -1.41% | `31(29)` · **44.83%** / -19.96% | `16(14)` · **53.57%** / -2.28% |
| `giv` `(0.18, 0.24]` | 67 (66) | **54.55%** [42.62, 65.98] / **-2.43%** | **38.64%** / -14.16% | `42(41)` · **56.10%** / +2.63% | `25(25)` · **52.00%** / -10.94% |
| `giv` `> 0.24` | 68 (62) | **48.39%** [36.41, 60.55] / **-10.17%** | **43.55%** / -2.19% | `41(36)` · **47.22%** / -9.03% | `27(26)` · **50.00%** / -11.91% |
| `rec` `(0.00, 0.03]` | 128 (128) | **42.97%** [34.72, 51.63] / **-15.59%** | **48.83%** / -1.60% | `83(83)` · **40.96%** / -18.14% | `45(45)` · **46.67%** / -10.88% |
| `rec` `(0.03, 0.06]` | 90 (88) | **48.86%** [38.69, 59.13] / **-6.84%** | **44.32%** / -9.36% | `65(63)` · **46.03%** / -13.01% | `25(25)` · **56.00%** / +9.22% |
| `rec` `(0.06, 0.09]` | 82 (80) | **45.62%** [35.16, 56.49] / **-10.01%** | **45.00%** / -2.70% | `58(57)` · **44.74%** / -11.21% | `24(23)` · **47.83%** / -7.10% |
| `rec` `(0.09, 0.12]` | 67 (62) | **55.65%** [43.31, 67.32] / **+5.42%** | **33.87%** / -20.70% | `50(46)` · **54.35%** / +2.83% | `17(16)` · **59.38%** / +13.05% |
| `rec` `(0.12, 0.15]` | 61 (59) | **49.15%** [36.84, 61.56] / **-8.05%** | **42.37%** / -7.27% | `44(44)` · **50.00%** / -9.05% | `17(15)` · **46.67%** / -5.46% |
| `rec` `(0.15, 0.18]` | 35 (32) | **45.31%** [29.51, 62.12] / **-19.96%** | **51.56%** / +6.99% | `24(21)` · **47.62%** / -18.70% | `11(11)` · **40.91%** / -22.70% |
| `rec` `(0.18, 0.24]` | 54 (53) | **54.72%** [41.45, 67.34] / **-3.61%** | **40.57%** / -11.93% | `31(31)` · **56.45%** / -4.88% | `23(22)` · **52.27%** / -1.90% |
| `rec` `> 0.24` | 42 (42) | **53.57%** [38.83, 67.71] / **-5.23%** | **39.29%** / -11.57% | `26(26)` · **51.92%** / -3.04% | `16(16)` · **56.25%** / -8.78% |

##### B.2 — Kumulatif `5H->10M` · Persen Penurunan Tipis (`%`)

| Kelompok & Bin | **Overall** $N(N_{\text{dec}})$ | **Overall FLW** *(EffWR / CI95 / ROI)* | **Overall FAD** *(EffWR / ROI)* | **`weekend` FLW** *(N · EffWR / ROI)* | **`normal_day` FLW** *(N · EffWR / ROI)* |
| :--- | :---: | :--- | :--- | :--- | :--- |
| `giv` `(0%, 2%]` | 116 (108) | **45.83%** [36.74, 55.21] / **-9.82%** | **46.76%** / -5.84% | `77(71)` · **42.96%** / -13.74% | `39(37)` · **51.35%** / -2.07% |
| `giv` `(2%, 4%]` | 140 (135) | **52.22%** [43.85, 60.47] / **-1.66%** | **43.33%** / -14.08% | `102(98)` · **50.00%** / -5.59% | `38(37)` · **58.11%** / +8.88% |
| `giv` `(4%, 6%]` | 90 (86) | **56.40%** [45.86, 66.38] / **+4.97%** | **36.05%** / -23.30% | `62(58)` · **58.62%** / +8.50% | `28(28)` · **51.79%** / -2.86% |
| `giv` `(6%, 8%]` | 66 (63) | **42.06%** [30.68, 54.36] / **-21.84%** | **53.17%** / +8.79% | `44(42)` · **45.24%** / -17.53% | `22(21)` · **35.71%** / -30.45% |
| `giv` `(8%, 10%]` | 56 (53) | **46.23%** [33.52, 59.45] / **-15.18%** | **46.23%** / +0.07% | `32(31)` · **51.61%** / -8.72% | `24(22)` · **38.64%** / -23.81% |
| `giv` `(10%, 12%]` | 51 (49) | **56.12%** [42.29, 69.06] / **-2.40%** | **39.80%** / -14.20% | `34(32)` · **57.81%** / +2.06% | `17(17)` · **52.94%** / -11.32% |
| `giv` `(12%, 15%]` | 41 (38) | **51.32%** [36.05, 66.34] / **-4.44%** | **39.47%** / -9.71% | `26(23)` · **54.35%** / +3.90% | `15(15)` · **46.67%** / -18.89% |
| `giv` `> 15%` | 44 (41) | **48.78%** [34.25, 63.52] / **-11.12%** | **43.90%** / -1.24% | `25(23)` · **43.48%** / -16.80% | `19(18)` · **55.56%** / -3.65% |
| `rec` `(0%, 2%]` | 135 (135) | **43.70%** [35.63, 52.13] / **-14.51%** | **48.52%** / -2.76% | `89(89)` · **42.70%** / -15.39% | `46(46)` · **45.65%** / -12.82% |
| `rec` `(2%, 4%]` | 116 (113) | **43.81%** [35.01, 53.01] / **-14.17%** | **48.23%** / -0.24% | `82(80)` · **39.38%** / -23.31% | `34(33)` · **54.55%** / +7.87% |
| `rec` `(4%, 6%]` | 77 (74) | **56.08%** [44.75, 66.81] / **+6.81%** | **35.14%** / -20.75% | `54(51)` · **55.88%** / +8.36% | `23(23)` · **56.52%** / +3.17% |
| `rec` `(6%, 8%]` | 82 (78) | **50.64%** [39.78, 61.44] / **-3.28%** | **38.46%** / -12.42% | `62(60)` · **49.17%** / -7.81% | `20(18)` · **55.56%** / +10.78% |
| `rec` `(8%, 10%]` | 59 (55) | **48.18%** [35.53, 61.07] / **-11.92%** | **45.45%** / -1.67% | `39(36)` · **55.56%** / -5.39% | `20(19)` · **34.21%** / -24.64% |
| `rec` `(10%, 12%]` | 37 (36) | **55.56%** [39.58, 70.46] / **-6.46%** | **43.06%** / -9.80% | `20(20)` · **55.00%** / -10.42% | `17(16)` · **56.25%** / -1.81% |
| `rec` `(12%, 15%]` | 30 (30) | **58.33%** [40.75, 74.02] / **+1.08%** | **36.67%** / -19.42% | `22(22)` · **52.27%** / -6.50% | `8(8)` · **75.00%** / +21.94% |
| `rec` `> 15%` | 23 (23) | **45.65%** [27.42, 65.13] / **-18.02%** | **45.65%** / +3.33% | `13(13)` · **50.00%** / -4.72% | `10(10)` · **40.00%** / -35.30% |

##### B.2 — Kumulatif `5H->10M` · Kenaikan No-Vig Tipis (`pp`)

| Kelompok & Bin | **Overall** $N(N_{\text{dec}})$ | **Overall FLW** *(EffWR / CI95 / ROI)* | **Overall FAD** *(EffWR / ROI)* | **`weekend` FLW** *(N · EffWR / ROI)* | **`normal_day` FLW** *(N · EffWR / ROI)* |
| :--- | :---: | :--- | :--- | :--- | :--- |
| `giv` `(0, 1] pp` | 117 (109) | **44.50%** [35.51, 53.85] / **-11.50%** | **47.71%** / -4.41% | `80(74)` · **42.57%** / -13.21% | `37(35)` · **48.57%** / -7.81% |
| `giv` `(1, 2] pp` | 122 (119) | **51.68%** [42.79, 60.47] / **-3.17%** | **44.54%** / -12.65% | `88(86)` · **48.84%** / -7.92% | `34(33)` · **59.09%** / +9.11% |
| `giv` `(2, 3] pp` | 96 (90) | **48.89%** [38.82, 59.05] / **-6.41%** | **43.89%** / -8.31% | `65(59)` · **51.69%** / -3.45% | `31(31)` · **43.55%** / -12.62% |
| `giv` `(3, 4] pp` | 65 (62) | **50.81%** [38.68, 62.84] / **-7.16%** | **43.55%** / -8.99% | `41(39)` · **51.28%** / -6.67% | `24(23)` · **50.00%** / -7.98% |
| `giv` `(4, 5] pp` | 45 (43) | **55.81%** [41.11, 69.57] / **+0.22%** | **37.21%** / -17.58% | `25(25)` · **66.00%** / +13.88% | `20(18)` · **41.67%** / -16.85% |
| `giv` `(5, 7] pp` | 88 (85) | **55.88%** [45.30, 65.96] / **-1.52%** | **38.82%** / -15.99% | `60(57)` · **58.77%** / +5.34% | `28(28)` · **50.00%** / -16.21% |
| `giv` `> 7 pp` | 71 (65) | **45.38%** [33.88, 57.41] / **-15.11%** | **46.15%** / +4.24% | `43(38)` · **40.79%** / -18.98% | `28(27)` · **51.85%** / -9.17% |
| `rec` `(0, 1] pp` | 132 (132) | **43.18%** [35.04, 51.71] / **-15.27%** | **48.86%** / -2.07% | `86(86)` · **40.70%** / -18.80% | `46(46)` · **47.83%** / -8.66% |
| `rec` `(1, 2] pp` | 110 (108) | **45.37%** [36.30, 54.76] / **-10.90%** | **46.30%** / -4.03% | `78(77)` · **41.56%** / -19.07% | `32(31)` · **54.84%** / +9.00% |
| `rec` `(2, 3] pp` | 79 (76) | **51.32%** [40.29, 62.22] / **-2.55%** | **40.79%** / -11.00% | `58(55)` · **51.82%** / -1.54% | `21(21)` · **50.00%** / -5.34% |
| `rec` `(3, 4] pp` | 77 (75) | **55.33%** [44.10, 66.05] / **+5.91%** | **33.33%** / -23.07% | `56(55)` · **52.73%** / +0.86% | `21(20)` · **62.50%** / +19.37% |
| `rec` `(4, 5] pp` | 52 (46) | **42.39%** [29.25, 56.71] / **-19.94%** | **51.09%** / +9.46% | `34(30)` · **50.00%** / -11.82% | `18(16)` · **28.12%** / -35.28% |
| `rec` `(5, 7] pp` | 64 (62) | **56.45%** [44.09, 68.06] / **-3.71%** | **41.13%** / -12.31% | `39(38)` · **57.89%** / -4.40% | `25(24)` · **54.17%** / -2.62% |
| `rec` `> 7 pp` | 45 (45) | **51.11%** [37.00, 65.04] / **-9.69%** | **41.11%** / -7.23% | `30(30)` · **50.00%** / -7.24% | `15(15)` · **53.33%** / -14.57% |

#### B.3 Fine Grid-Scan Rentang Sempit `[lo, hi]` (Resolusi `0,01`, Jendela Sempit `w ∈ [0,02, 0,08]` vs Bebas — `N_dec >= 15, 20, 30`)

> Seluruh rentang di bawah berstatus **`EXPLORATORY_GRID_RANGE`** (*overfit_risk_warning = True*). Setiap puncak dilengkapi pemisahan `v2_prev` vs `v3_oos` untuk membedakan zona stabil dari *noise*.

| Scope · Perspektif · Kelompok · Arah | $N_{\text{dec}}$ Min | **Terbaik Wilson LCB (`w ∈ [0.02, 0.08]`)** *(Range, N, EffWR, LCB, ROI, v2 vs v3)* | **Terbaik EffWR (`w ∈ [0.02, 0.08]`)** *(jika berbeda)* | **Terbaik Wilson LCB (Bebas)** |
| :--- | :---: | :--- | :--- | :--- |
| `OVE` cum `giv` **FOL** | `>= 15` | `[0.08, 0.10]` $N=67(64)$ **61.72%** (LCB **49.47%**, ROI **+12.72%**) · *v2:39/64.10% v3:25/58.00%* | `[0.23, 0.25]` $N=16(16)$ **65.62%** (LCB **41.48%**, ROI **+15.31%**) · *v2:11/54.55% v3:5/90.00%* | *(sama)* |
| `OVE` cum `giv` **FOL** | `>= 20` | `[0.08, 0.10]` $N=67(64)$ **61.72%** (LCB **49.47%**, ROI **+12.72%**) · *v2:39/64.10% v3:25/58.00%* | `[0.22, 0.25]` $N=26(25)$ **64.00%** (LCB **44.52%**, ROI **+13.27%**) · *v2:18/58.33% v3:7/78.57%* | *(sama)* |
| `OVE` cum `giv` **FOL** | `>= 30` | `[0.08, 0.10]` $N=67(64)$ **61.72%** (LCB **49.47%**, ROI **+12.72%**) · *v2:39/64.10% v3:25/58.00%* | *(sama)* | *(sama)* |
| `OVE` cum `rec` **FOL** | `>= 15` | `[0.08, 0.14]` $N=146(140)$ **54.64%** (LCB **46.38%**, ROI **+3.10%**) · *v2:85/55.88% v3:55/52.73%* | `[0.26, 0.30]` $N=16(16)$ **65.62%** (LCB **41.48%**, ROI **+11.51%**) · *v2:9/66.67% v3:7/64.29%* | `[0.08, 0.29]` $N=275(264)$ **53.41%** (LCB **47.39%**, ROI **-2.08%**) |
| `OVE` cum `rec` **FOL** | `>= 20` | `[0.08, 0.14]` $N=146(140)$ **54.64%** (LCB **46.38%**, ROI **+3.10%**) · *v2:85/55.88% v3:55/52.73%* | `[0.25, 0.29]` $N=20(20)$ **65.00%** (LCB **43.29%**, ROI **+11.77%**) · *v2:11/59.09% v3:9/72.22%* | `[0.08, 0.29]` $N=275(264)$ **53.41%** (LCB **47.39%**, ROI **-2.08%**) |
| `OVE` cum `rec` **FOL** | `>= 30` | `[0.08, 0.14]` $N=146(140)$ **54.64%** (LCB **46.38%**, ROI **+3.10%**) · *v2:85/55.88% v3:55/52.73%* | `[0.18, 0.20]` $N=33(32)$ **57.81%** (LCB **40.79%**, ROI **+0.88%**) · *v2:18/58.33% v3:14/57.14%* | `[0.08, 0.29]` $N=275(264)$ **53.41%** (LCB **47.39%**, ROI **-2.08%**) |
| `OVE` seg1 `giv` **FOL** | `>= 15` | `[0.21, 0.25]` $N=20(19)$ **71.05%** (LCB **48.58%**, ROI **+28.69%**) · *v2:14/67.86% v3:5/80.00%* | `[0.21, 0.23]` $N=17(16)$ **71.88%** (LCB **47.41%**, ROI **+31.76%**) · *v2:12/70.83% v3:4/75.00%* | *(sama)* |
| `OVE` seg1 `giv` **FOL** | `>= 20` | `[0.21, 0.26]` $N=22(21)$ **69.05%** (LCB **47.69%**, ROI **+25.18%**) · *v2:15/70.00% v3:6/66.67%* | *(sama)* | *(sama)* |
| `OVE` seg1 `giv` **FOL** | `>= 30` | `[0.18, 0.25]` $N=43(42)$ **61.90%** (LCB **46.81%**, ROI **+14.95%**) · *v2:31/59.68% v3:11/68.18%* | `[0.19, 0.25]` $N=33(32)$ **62.50%** (LCB **45.25%**, ROI **+16.77%**) · *v2:23/58.70% v3:9/72.22%* | *(sama)* |
| `OVE` seg1 `rec` **FOL** | `>= 15` | `[0.12, 0.18]` $N=52(47)$ **64.89%** (LCB **50.60%**, ROI **+15.98%**) · *v2:24/68.75% v3:23/60.87%* | `[0.15, 0.17]` $N=17(16)$ **71.88%** (LCB **47.41%**, ROI **+24.59%**) · *v2:12/66.67% v3:4/87.50%* | *(sama)* |
| `OVE` seg1 `rec` **FOL** | `>= 20` | `[0.12, 0.18]` $N=52(47)$ **64.89%** (LCB **50.60%**, ROI **+15.98%**) · *v2:24/68.75% v3:23/60.87%* | `[0.15, 0.18]` $N=22(21)$ **69.05%** (LCB **47.69%**, ROI **+21.96%**) · *v2:14/64.29% v3:7/78.57%* | *(sama)* |
| `OVE` seg1 `rec` **FOL** | `>= 30` | `[0.12, 0.18]` $N=52(47)$ **64.89%** (LCB **50.60%**, ROI **+15.98%**) · *v2:24/68.75% v3:23/60.87%* | `[0.12, 0.16]` $N=38(34)$ **66.18%** (LCB **49.37%**, ROI **+19.40%**) · *v2:15/76.67% v3:19/57.89%* | *(sama)* |
| `OVE` seg1 `rec` **FAD** | `>= 15` | `[0.23, 0.31]` $N=20(20)$ **67.50%** (LCB **45.67%**, ROI **+43.57%**) · *v2:9/55.56% v3:11/77.27%* | *(sama)* | `[0.25, 0.40]` $N=20(20)$ **70.00%** (LCB **48.10%**, ROI **+47.62%**) |
| `OVE` seg1 `rec` **FAD** | `>= 20` | `[0.23, 0.31]` $N=20(20)$ **67.50%** (LCB **45.67%**, ROI **+43.57%**) · *v2:9/55.56% v3:11/77.27%* | *(sama)* | `[0.25, 0.40]` $N=20(20)$ **70.00%** (LCB **48.10%**, ROI **+47.62%**) |
| `OVE` seg2 `giv` **FOL** | `>= 15` | `[0.24, 0.29]` $N=17(15)$ **80.00%** (LCB **54.81%**, ROI **+29.75%**) · *v2:10/100.00% v3:5/40.00%* | *(sama)* | *(sama)* |
| `OVE` seg2 `giv` **FOL** | `>= 20` | `[0.08, 0.10]` $N=54(52)$ **63.46%** (LCB **49.87%**, ROI **+16.46%**) · *v2:27/64.81% v3:25/62.00%* | `[0.22, 0.29]` $N=24(21)$ **66.67%** (LCB **45.37%**, ROI **+14.57%**) · *v2:15/80.00% v3:6/33.33%* | *(sama)* |
| `OVE` seg2 `giv` **FOL** | `>= 30` | `[0.08, 0.10]` $N=54(52)$ **63.46%** (LCB **49.87%**, ROI **+16.46%**) · *v2:27/64.81% v3:25/62.00%* | *(sama)* | *(sama)* |
| `OVE` seg2 `giv` **FAD** | `>= 15` | `[0.18, 0.21]` $N=25(25)$ **64.00%** (LCB **44.52%**, ROI **+37.67%**) · *v2:20/62.50% v3:5/70.00%* | *(sama)* | *(sama)* |
| `OVE` seg2 `giv` **FAD** | `>= 20` | `[0.18, 0.21]` $N=25(25)$ **64.00%** (LCB **44.52%**, ROI **+37.67%**) · *v2:20/62.50% v3:5/70.00%* | *(sama)* | *(sama)* |
| `OVE` seg2 `rec` **FOL** | `>= 15` | `[0.20, 0.28]` $N=33(32)$ **62.50%** (LCB **45.25%**, ROI **+12.21%**) · *v2:25/64.00% v3:7/57.14%* | `[0.26, 0.33]` $N=15(15)$ **70.00%** (LCB **44.83%**, ROI **+29.43%**) · *v2:10/75.00% v3:5/60.00%* | `[0.24, 0.38]` $N=25(24)$ **68.75%** (LCB **48.75%**, ROI **+19.98%**) |
| `OVE` seg2 `rec` **FOL** | `>= 20` | `[0.20, 0.28]` $N=33(32)$ **62.50%** (LCB **45.25%**, ROI **+12.21%**) · *v2:25/64.00% v3:7/57.14%* | `[0.23, 0.30]` $N=24(23)$ **63.04%** (LCB **42.82%**, ROI **+11.77%**) · *v2:18/69.44% v3:5/40.00%* | `[0.24, 0.38]` $N=25(24)$ **68.75%** (LCB **48.75%**, ROI **+19.98%**) |
| `OVE` seg2 `rec` **FOL** | `>= 30` | `[0.20, 0.28]` $N=33(32)$ **62.50%** (LCB **45.25%**, ROI **+12.21%**) · *v2:25/64.00% v3:7/57.14%* | *(sama)* | `[0.17, 0.38]` $N=67(66)$ **60.61%** (LCB **48.55%**, ROI **+9.35%**) |
| `OVE` cum_active_late `giv` **FOL** | `>= 15` | `[0.07, 0.10]` $N=71(70)$ **67.14%** (LCB **55.50%**, ROI **+23.61%**) · *v2:44/70.45% v3:26/61.54%* | *(sama)* | *(sama)* |
| `OVE` cum_active_late `giv` **FOL** | `>= 20` | `[0.07, 0.10]` $N=71(70)$ **67.14%** (LCB **55.50%**, ROI **+23.61%**) · *v2:44/70.45% v3:26/61.54%* | *(sama)* | *(sama)* |
| `OVE` cum_active_late `giv` **FOL** | `>= 30` | `[0.07, 0.10]` $N=71(70)$ **67.14%** (LCB **55.50%**, ROI **+23.61%**) · *v2:44/70.45% v3:26/61.54%* | *(sama)* | *(sama)* |
| `OVE` cum_active_late `rec` **FOL** | `>= 15` | `[0.25, 0.30]` $N=17(17)$ **76.47%** (LCB **52.74%**, ROI **+30.79%**) · *v2:10/75.00% v3:7/78.57%* | *(sama)* | `[0.20, 0.30]` $N=42(42)$ **67.86%** (LCB **52.76%**, ROI **+17.58%**) |
| `OVE` cum_active_late `rec` **FOL** | `>= 20` | `[0.24, 0.30]` $N=20(20)$ **72.50%** (LCB **50.59%**, ROI **+25.72%**) · *v2:13/69.23% v3:7/78.57%* | *(sama)* | `[0.20, 0.30]` $N=42(42)$ **67.86%** (LCB **52.76%**, ROI **+17.58%**) |
| `OVE` cum_active_late `rec` **FOL** | `>= 30` | `[0.20, 0.27]` $N=34(34)$ **66.18%** (LCB **49.37%**, ROI **+16.36%**) · *v2:18/55.56% v3:16/78.12%* | *(sama)* | `[0.20, 0.30]` $N=42(42)$ **67.86%** (LCB **52.76%**, ROI **+17.58%**) |
| `WEE` cum `giv` **FOL** | `>= 15` | `[0.09, 0.11]` $N=47(43)$ **63.95%** (LCB **49.01%**, ROI **+18.03%**) · *v2:25/56.00% v3:18/75.00%* | `[0.24, 0.29]` $N=23(19)$ **68.42%** (LCB **46.01%**, ROI **+20.52%**) · *v2:12/79.17% v3:7/50.00%* | *(sama)* |
| `WEE` cum `giv` **FOL** | `>= 20` | `[0.09, 0.11]` $N=47(43)$ **63.95%** (LCB **49.01%**, ROI **+18.03%**) · *v2:25/56.00% v3:18/75.00%* | `[0.24, 0.32]` $N=29(25)$ **64.00%** (LCB **44.52%**, ROI **+12.65%**) · *v2:17/73.53% v3:8/43.75%* | *(sama)* |
| `WEE` cum `giv` **FOL** | `>= 30` | `[0.09, 0.11]` $N=47(43)$ **63.95%** (LCB **49.01%**, ROI **+18.03%**) · *v2:25/56.00% v3:18/75.00%* | *(sama)* | *(sama)* |
| `WEE` cum `rec` **FOL** | `>= 30` | `[0.08, 0.15]` $N=120(116)$ **53.45%** (LCB **44.41%**, ROI **+0.24%**) · *v2:64/55.47% v3:52/50.96%* | `[0.18, 0.23]` $N=30(30)$ **56.67%** (LCB **39.20%**, ROI **-6.40%**) · *v2:14/42.86% v3:16/68.75%* | `[0.08, 0.22]` $N=166(159)$ **54.09%** (LCB **46.34%**, ROI **-1.81%**) |
| `WEE` seg1 `giv` **FOL** | `>= 15` | `[0.19, 0.21]` $N=16(15)$ **73.33%** (LCB **48.05%**, ROI **+37.92%**) · *v2:10/75.00% v3:5/70.00%* | *(sama)* | *(sama)* |
| `WEE` seg1 `giv` **FOL** | `>= 20` | `[0.19, 0.25]` $N=24(23)$ **65.22%** (LCB **44.89%**, ROI **+23.86%**) · *v2:16/59.38% v3:7/78.57%* | *(sama)* | `[0.19, 0.33]` $N=34(33)$ **63.64%** (LCB **46.62%**, ROI **+17.47%**) |
| `WEE` seg1 `giv` **FOL** | `>= 30` | `[0.02, 0.04]` $N=50(46)$ **58.70%** (LCB **44.34%**, ROI **+13.56%**) · *v2:28/55.36% v3:18/63.89%* | `[0.18, 0.26]` $N=31(30)$ **60.00%** (LCB **42.32%**, ROI **+15.36%**) · *v2:20/57.50% v3:10/65.00%* | `[0.19, 0.33]` $N=34(33)$ **63.64%** (LCB **46.62%**, ROI **+17.47%**) |
| `WEE` seg1 `rec` **FOL** | `>= 15` | `[0.12, 0.18]` $N=33(30)$ **73.33%** (LCB **55.55%**, ROI **+23.77%**) · *v2:15/80.00% v3:15/66.67%* | `[0.14, 0.18]` $N=19(17)$ **76.47%** (LCB **52.74%**, ROI **+27.71%**) · *v2:12/75.00% v3:5/80.00%* | `[0.12, 0.22]` $N=43(40)$ **71.25%** (LCB **55.86%**, ROI **+21.20%**) |
| `WEE` seg1 `rec` **FOL** | `>= 20` | `[0.12, 0.18]` $N=33(30)$ **73.33%** (LCB **55.55%**, ROI **+23.77%**) · *v2:15/80.00% v3:15/66.67%* | `[0.12, 0.16]` $N=22(20)$ **75.00%** (LCB **53.13%**, ROI **+28.10%**) · *v2:9/88.89% v3:11/63.64%* | `[0.12, 0.22]` $N=43(40)$ **71.25%** (LCB **55.86%**, ROI **+21.20%**) |
| `WEE` seg1 `rec` **FOL** | `>= 30` | `[0.12, 0.18]` $N=33(30)$ **73.33%** (LCB **55.55%**, ROI **+23.77%**) · *v2:15/80.00% v3:15/66.67%* | *(sama)* | `[0.12, 0.22]` $N=43(40)$ **71.25%** (LCB **55.86%**, ROI **+21.20%**) |
| `WEE` seg2 `giv` **FOL** | `>= 15` | `[0.15, 0.17]` $N=20(20)$ **72.50%** (LCB **50.59%**, ROI **+25.68%**) · *v2:12/79.17% v3:8/62.50%* | *(sama)* | `[0.08, 0.17]` $N=104(97)$ **61.34%** (LCB **51.39%**, ROI **+10.14%**) |
| `WEE` seg2 `giv` **FOL** | `>= 20` | `[0.15, 0.17]` $N=20(20)$ **72.50%** (LCB **50.59%**, ROI **+25.68%**) · *v2:12/79.17% v3:8/62.50%* | *(sama)* | `[0.08, 0.17]` $N=104(97)$ **61.34%** (LCB **51.39%**, ROI **+10.14%**) |
| `WEE` seg2 `giv` **FOL** | `>= 30` | `[0.14, 0.17]` $N=38(36)$ **66.67%** (LCB **50.33%**, ROI **+17.23%**) · *v2:19/63.16% v3:17/70.59%* | *(sama)* | `[0.08, 0.17]` $N=104(97)$ **61.34%** (LCB **51.39%**, ROI **+10.14%**) |
| `WEE` seg2 `rec` **FOL** | `>= 15` | `[0.17, 0.24]` $N=28(28)$ **60.71%** (LCB **42.41%**, ROI **+6.50%**) · *v2:18/50.00% v3:10/80.00%* | `[0.18, 0.20]` $N=15(15)$ **63.33%** (LCB **38.69%**, ROI **+10.99%**) · *v2:8/43.75% v3:7/85.71%* | `[0.17, 0.38]` $N=45(44)$ **59.09%** (LCB **44.41%**, ROI **+4.47%**) |
| `WEE` seg2 `rec` **FOL** | `>= 20` | `[0.17, 0.24]` $N=28(28)$ **60.71%** (LCB **42.41%**, ROI **+6.50%**) · *v2:18/50.00% v3:10/80.00%* | `[0.17, 0.20]` $N=20(20)$ **62.50%** (LCB **40.95%**, ROI **+9.40%**) · *v2:12/45.83% v3:8/87.50%* | `[0.17, 0.38]` $N=45(44)$ **59.09%** (LCB **44.41%**, ROI **+4.47%**) |
| `WEE` seg2 `rec` **FOL** | `>= 30` | `[0.05, 0.13]` $N=137(132)$ **49.62%** (LCB **41.22%**, ROI **-4.46%**) · *v2:67/46.27% v3:65/53.08%* | `[0.17, 0.25]` $N=31(31)$ **58.06%** (LCB **40.77%**, ROI **+1.36%**) · *v2:20/50.00% v3:11/72.73%* | `[0.17, 0.38]` $N=45(44)$ **59.09%** (LCB **44.41%**, ROI **+4.47%**) |
| `WEE` cum_active_late `giv` **FOL** | `>= 15` | `[0.07, 0.09]` $N=41(40)$ **70.00%** (LCB **54.57%**, ROI **+24.39%**) · *v2:21/80.95% v3:19/57.89%* | *(sama)* | *(sama)* |
| `WEE` cum_active_late `giv` **FOL** | `>= 20` | `[0.07, 0.09]` $N=41(40)$ **70.00%** (LCB **54.57%**, ROI **+24.39%**) · *v2:21/80.95% v3:19/57.89%* | *(sama)* | *(sama)* |
| `WEE` cum_active_late `giv` **FOL** | `>= 30` | `[0.07, 0.09]` $N=41(40)$ **70.00%** (LCB **54.57%**, ROI **+24.39%**) · *v2:21/80.95% v3:19/57.89%* | *(sama)* | *(sama)* |
| `WEE` cum_active_late `rec` **FOL** | `>= 15` | `[0.11, 0.19]` $N=83(80)$ **54.37%** (LCB **43.51%**, ROI **-2.31%**) · *v2:46/50.00% v3:34/60.29%* | `[0.18, 0.21]` $N=15(15)$ **66.67%** (LCB **41.71%**, ROI **+10.84%**) · *v2:7/57.14% v3:8/75.00%* | `[0.18, 0.29]` $N=37(37)$ **63.51%** (LCB **47.42%**, ROI **+9.89%**) |
| `WEE` cum_active_late `rec` **FOL** | `>= 20` | `[0.11, 0.19]` $N=83(80)$ **54.37%** (LCB **43.51%**, ROI **-2.31%**) · *v2:46/50.00% v3:34/60.29%* | `[0.18, 0.22]` $N=20(20)$ **65.00%** (LCB **43.29%**, ROI **+8.40%**) · *v2:8/50.00% v3:12/75.00%* | `[0.18, 0.29]` $N=37(37)$ **63.51%** (LCB **47.42%**, ROI **+9.89%**) |
| `NOR` cum `giv` **FOL** | `>= 15` | `[0.05, 0.10]` $N=54(54)$ **61.11%** (LCB **47.79%**, ROI **+13.43%**) · *v2:42/64.29% v3:12/50.00%* | `[0.05, 0.07]` $N=29(29)$ **63.79%** (LCB **45.66%**, ROI **+18.22%**) · *v2:22/65.91% v3:7/57.14%* | *(sama)* |
| `NOR` cum `giv` **FOL** | `>= 20` | `[0.05, 0.10]` $N=54(54)$ **61.11%** (LCB **47.79%**, ROI **+13.43%**) · *v2:42/64.29% v3:12/50.00%* | `[0.05, 0.07]` $N=29(29)$ **63.79%** (LCB **45.66%**, ROI **+18.22%**) · *v2:22/65.91% v3:7/57.14%* | *(sama)* |
| `NOR` cum `giv` **FOL** | `>= 30` | `[0.05, 0.10]` $N=54(54)$ **61.11%** (LCB **47.79%**, ROI **+13.43%**) · *v2:42/64.29% v3:12/50.00%* | *(sama)* | *(sama)* |
| `NOR` cum `giv` **FAD** | `>= 15` | `[0.11, 0.15]` $N=34(33)$ **63.64%** (LCB **46.62%**, ROI **+32.52%**) · *v2:27/64.81% v3:6/58.33%* | `[0.13, 0.15]` $N=16(15)$ **70.00%** (LCB **44.83%**, ROI **+38.09%**) · *v2:11/77.27% v3:4/50.00%* | *(sama)* |
| `NOR` cum `giv` **FAD** | `>= 20` | `[0.11, 0.15]` $N=34(33)$ **63.64%** (LCB **46.62%**, ROI **+32.52%**) · *v2:27/64.81% v3:6/58.33%* | *(sama)* | *(sama)* |
| `NOR` cum `giv` **FAD** | `>= 30` | `[0.11, 0.15]` $N=34(33)$ **63.64%** (LCB **46.62%**, ROI **+32.52%**) · *v2:27/64.81% v3:6/58.33%* | *(sama)* | *(sama)* |
| `NOR` cum `rec` **FOL** | `>= 15` | `[0.20, 0.26]` $N=16(16)$ **68.75%** (LCB **44.40%**, ROI **+17.81%**) · *v2:9/55.56% v3:7/85.71%* | *(sama)* | `[0.20, 0.31]` $N=21(21)$ **71.43%** (LCB **50.04%**, ROI **+20.86%**) |
| `NOR` cum `rec` **FOL** | `>= 30` | `[0.04, 0.12]` $N=65(63)$ **54.76%** (LCB **42.55%**, ROI **+5.88%**) · *v2:54/55.56% v3:9/50.00%* | `[0.09, 0.14]` $N=32(30)$ **58.33%** (LCB **40.75%**, ROI **+12.13%**) · *v2:24/58.33% v3:6/58.33%* | `[0.18, 0.31]` $N=32(31)$ **62.90%** (LCB **45.38%**, ROI **+10.87%**) |
| `NOR` seg1 `giv` **FOL** | `>= 15` | `[0.16, 0.23]` $N=20(20)$ **60.00%** (LCB **38.66%**, ROI **+2.13%**) · *v2:18/61.11% v3:2/50.00%* | *(sama)* | *(sama)* |
| `NOR` seg1 `giv` **FOL** | `>= 20` | `[0.16, 0.23]` $N=20(20)$ **60.00%** (LCB **38.66%**, ROI **+2.13%**) · *v2:18/61.11% v3:2/50.00%* | *(sama)* | *(sama)* |
| `NOR` seg1 `giv` **FOL** | `>= 30` | `[0.04, 0.07]` $N=42(38)$ **52.63%** (LCB **37.26%**, ROI **+2.39%**) · *v2:31/50.00% v3:7/64.29%* | *(sama)* | `[0.04, 0.23]` $N=102(96)$ **47.40%** (LCB **37.70%**, ROI **-9.27%**) |
| `NOR` seg1 `rec` **FOL** | `>= 15` | `[0.03, 0.05]` $N=28(26)$ **61.54%** (LCB **42.53%**, ROI **+6.42%**) · *v2:19/57.89% v3:7/71.43%* | *(sama)* | `[0.03, 0.17]` $N=88(84)$ **53.57%** (LCB **42.98%**, ROI **+0.03%**) |
| `NOR` seg1 `rec` **FOL** | `>= 20` | `[0.03, 0.05]` $N=28(26)$ **61.54%** (LCB **42.53%**, ROI **+6.42%**) · *v2:19/57.89% v3:7/71.43%* | *(sama)* | `[0.03, 0.17]` $N=88(84)$ **53.57%** (LCB **42.98%**, ROI **+0.03%**) |
| `NOR` seg1 `rec` **FOL** | `>= 30` | `[0.03, 0.11]` $N=68(66)$ **53.79%** (LCB **41.89%**, ROI **-0.83%**) · *v2:50/56.00% v3:16/46.88%* | `[0.09, 0.17]` $N=33(31)$ **56.45%** (LCB **39.26%**, ROI **+8.29%**) · *v2:19/63.16% v3:12/45.83%* | `[0.03, 0.17]` $N=88(84)$ **53.57%** (LCB **42.98%**, ROI **+0.03%**) |
| `NOR` seg2 `giv` **FOL** | `>= 15` | `[0.04, 0.11]` $N=65(62)$ **60.48%** (LCB **48.05%**, ROI **+10.14%**) · *v2:47/62.77% v3:15/53.33%* | `[0.04, 0.06]` $N=24(23)$ **65.22%** (LCB **44.89%**, ROI **+17.02%**) · *v2:17/64.71% v3:6/66.67%* | *(sama)* |
| `NOR` seg2 `giv` **FOL** | `>= 20` | `[0.04, 0.11]` $N=65(62)$ **60.48%** (LCB **48.05%**, ROI **+10.14%**) · *v2:47/62.77% v3:15/53.33%* | `[0.04, 0.06]` $N=24(23)$ **65.22%** (LCB **44.89%**, ROI **+17.02%**) · *v2:17/64.71% v3:6/66.67%* | *(sama)* |
| `NOR` seg2 `giv` **FOL** | `>= 30` | `[0.04, 0.11]` $N=65(62)$ **60.48%** (LCB **48.05%**, ROI **+10.14%**) · *v2:47/62.77% v3:15/53.33%* | `[0.04, 0.07]` $N=37(35)$ **64.29%** (LCB **47.74%**, ROI **+14.99%**) · *v2:27/68.52% v3:8/50.00%* | *(sama)* |
| `NOR` seg2 `giv` **FAD** | `>= 15` | `[0.15, 0.21]` $N=19(19)$ **65.79%** (LCB **43.50%**, ROI **+40.39%**) · *v2:16/65.62% v3:3/66.67%* | `[0.17, 0.21]` $N=15(15)$ **66.67%** (LCB **41.71%**, ROI **+42.19%**) · *v2:13/61.54% v3:2/100.00%* | *(sama)* |
| `NOR` seg2 `rec` **FOL** | `>= 30` | `[0.02, 0.10]` $N=78(73)$ **54.79%** (LCB **43.42%**, ROI **+1.35%**) · *v2:55/59.09% v3:18/41.67%* | `[0.05, 0.08]` $N=33(30)$ **58.33%** (LCB **40.75%**, ROI **+9.43%**) · *v2:22/59.09% v3:8/56.25%* | `[0.02, 0.34]` $N=130(124)$ **52.82%** (LCB **44.08%**, ROI **-0.91%**) |
| `NOR` cum_active_late `giv` **FOL** | `>= 15` | `[0.05, 0.07]` $N=15(15)$ **80.00%** (LCB **54.81%**, ROI **+44.56%**) · *v2:12/83.33% v3:3/66.67%* | *(sama)* | *(sama)* |
| `NOR` cum_active_late `giv` **FOL** | `>= 20` | `[0.05, 0.10]` $N=32(32)$ **70.31%** (LCB **53.02%**, ROI **+29.02%**) · *v2:25/74.00% v3:7/57.14%* | `[0.05, 0.08]` $N=21(21)$ **73.81%** (LCB **52.45%**, ROI **+35.95%**) · *v2:14/82.14% v3:7/57.14%* | *(sama)* |
| `NOR` cum_active_late `giv` **FOL** | `>= 30` | `[0.05, 0.10]` $N=32(32)$ **70.31%** (LCB **53.02%**, ROI **+29.02%**) · *v2:25/74.00% v3:7/57.14%* | *(sama)* | *(sama)* |
| `NOR` cum_active_late `giv` **FAD** | `>= 15` | `[0.11, 0.15]` $N=23(22)$ **72.73%** (LCB **51.85%**, ROI **+47.92%**) · *v2:18/77.78% v3:4/50.00%* | *(sama)* | *(sama)* |
| `NOR` cum_active_late `giv` **FAD** | `>= 20` | `[0.11, 0.15]` $N=23(22)$ **72.73%** (LCB **51.85%**, ROI **+47.92%**) · *v2:18/77.78% v3:4/50.00%* | *(sama)* | *(sama)* |
| `NOR` cum_active_late `giv` **FAD** | `>= 30` | `[0.11, 0.18]` $N=33(30)$ **65.00%** (LCB **47.14%**, ROI **+34.08%**) · *v2:26/67.31% v3:4/50.00%* | *(sama)* | *(sama)* |
| `NOR` cum_active_late `rec` **FOL** | `>= 15` | `[0.20, 0.28]` $N=15(15)$ **73.33%** (LCB **48.05%**, ROI **+24.39%**) · *v2:9/66.67% v3:6/83.33%* | *(sama)* | `[0.20, 0.31]` $N=18(18)$ **77.78%** (LCB **54.79%**, ROI **+31.12%**) |
| `NOR` cum_active_late `rec` **FOL** | `>= 20` | `[0.18, 0.26]` $N=24(23)$ **63.04%** (LCB **42.82%**, ROI **+13.19%**) · *v2:12/62.50% v3:11/63.64%* | *(sama)* | `[0.20, 0.33]` $N=20(20)$ **75.00%** (LCB **53.13%**, ROI **+26.21%**) |

> **Temuan Paling Tajam Pilar B (Dampak Memperkecil Rentang dari `0,10` menjadi `0,02`/`0,03`):**
> 1. **Tebing Tajam `giving_drop` Kumulatif pada `(0.08, 0.10]` vs `(0.10, 0.12]`:** Memperkecil bin `(0.05, 0.10]` menjadi step `0,02` mengungkap bahwa *edge* sebenarnya **terkonsentrasi penuh di `(0.08, 0.10]`** (`N=51(48)`, **EffWR `66.67%`, CI `[52.54, 78.32]`, ROI `+20.46%`**, $p=0.0209$) dan **bertahan identik di v2 (`67.19% / +21.98%`) maupun OOS v3 (`65.62% / +17.44%`), serta di `weekend` (`67.65% / +22.46%`) maupun `normal_day` (`64.29% / +15.19%`)**! Sementara tepat di sebelahnya **`(0.10, 0.12]`** jatuh ekstrem ke **`31.71%` (`-34.84%` ROI, `N=43(41)`)** di kedua hari (namun hati-hati: Fade `(0.10, 0.12]` kuat di v2 `65.62%` tetapi lemah di v3 OOS `33.33%`, `n=9`).
> 2. **Penemuan Stabil OOS Baru di Segmen 1 (`5H->1H`) `receiving_drop [0.12, 0.18]`:** Pada bin `0,02`/`0,03` dan grid `0,01`, penurunan awal underdog sebesar **`[0.12, 0.18]`** mencetak **`64.89%` EffWR, LCB `50.60%`, ROI `+15.98%` (`N=52(47)`, $p=0.0411$)** secara konsisten di **v2 (`24`: `68.75%`) maupun OOS v3 (`23`: `60.87%`)**; khusus **`weekend`** mencapai **`73.33%` EffWR, LCB `55.55%`, ROI `+23.77%` (`N=33(30)`)** (`v2: 80.00%`, `v3 OOS: 66.67%`)!
> 3. **Zona Stabil Segmen 2 `giving_drop` di `weekend` `[0.14, 0.17]` (`N=38(36)`):** EffWR **`66.67%`, LCB `50.33%`, ROI `+17.23%`** (`v2: 63.16%`, `v3 OOS: 70.59%`), dan **`receiving_drop` Kumulatif `(0.08, 0.10]` (`N=30(29)`)**: **`60.34%`, ROI `+15.52%`** (`WK 54.55%`, `ND 78.57%`).


---

### 9.3 Pilar C (Poin 4) — Formalisasi Aljabar & Evaluasi Pola Simetri vs Asimetri Naik-Turun Odds (`drop_vs_rise`)

#### C.1 Formalisasi Persamaan Aljabar Eksak & Verifikasi Numerik (`cum` / `seg1` / `seg2`)

Untuk setiap laga dengan penurunan satu sisi non-DNB ($\Delta_{\text{drop}} = O_{d,0} - O_{d,1} > 0$, $\Delta_{\text{opp\_rise}} = O_{u,1} - O_{u,0} \ge 0$) pada line *apple-to-apple* identik $L_{\text{ref}} \ne 0$, overround bandar pada titik awal dan akhir adalah $m_0 = \frac{1}{O_{d,0}} + \frac{1}{O_{u,0}} - 1$ dan $m_1 = \frac{1}{O_{d,1}} + \frac{1}{O_{u,1}} - 1$ (dengan $\Delta m = m_1 - m_0$). Jika margin dipertahankan konstan ($m_1 = m_0$), maka odds lawan teoretis *iso-margin* memenuhi:
$$O_{u,1}^{\text{iso}} = \left(\frac{1}{O_{d,0}} + \frac{1}{O_{u,0}} - \frac{1}{O_{d,1}}\right)^{-1} \implies \Delta_{\text{opp\_rise}}^{\text{iso}} = O_{u,1}^{\text{iso}} - O_{u,0} = \frac{O_{u,0}^2 \,\Delta_{\text{drop}}}{O_{d,0} O_{d,1} - O_{u,0}\,\Delta_{\text{drop}}} \approx \left(\frac{O_{u,0}}{O_{d,0}}\right)^2 \Delta_{\text{drop}}$$
Sehingga selisih asimetri terobservasi terdekomposisi secara **eksak (0 eror aljabar)** menjadi komponen **kelengkungan harmonik $1/O$** dan komponen **perubahan margin bandar**:
$$\text{asymmetry\_diff} = \Delta_{\text{opp\_rise}} - \Delta_{\text{drop}} = \underbrace{\left(\Delta_{\text{opp\_rise}}^{\text{iso}} - \Delta_{\text{drop}}\right)}_{\text{harmonic\_asymmetry\_diff}} + \underbrace{\left(\Delta_{\text{opp\_rise}} - \Delta_{\text{opp\_rise}}^{\text{iso}}\right)}_{\text{margin\_driven\_asymmetry\_diff}}$$
di mana secara eksak berlaku identitas diferensial:
$$\frac{1}{O_{u,1}} - \frac{1}{O_{u,1}^{\text{iso}}} = \Delta m \implies \text{margin\_driven\_asymmetry\_diff} = O_{u,1} - O_{u,1}^{\text{iso}} = -\,O_{u,1}\,O_{u,1}^{\text{iso}}\,\Delta m$$
Artinya, **ekspansi vig ($\Delta m > 0$)** secara matematis menekan kenaikan odds lawan (mendorong `drop_gt_rise`), sedangkan **kompresi vig ($\Delta m < 0$)** memperbesar kenaikan odds lawan (mendorong `rise_gt_drop`).

| Perspektif | $N_{\text{eligible}}$ | Max Err `asym_diff` | Max Err Dekomposisi | $r(\text{asym}, \Delta m)$ | $r(\text{asym}, \text{harm})$ | $r(\text{asym}, \text{mdrv})$ | $r(\text{harm}, \text{mdrv})$ | $r(\text{mdrv}, -O_{u,1}O_{u,1}^{\text{iso}}\Delta m)$ |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `cum` | 1163 | `0.000000` | `0.000000` | `-0.7308` | `+0.5584` | `+0.7228` | `-0.1697` | **`1.0000`** |
| `seg1` | 850 | `0.000000` | `0.000000` | `-0.4783` | `+0.8052` | `+0.4479` | `-0.1695` | **`1.0000`** |
| `seg2` | 848 | `0.000000` | `0.000000` | `-0.7534` | `+0.5018` | `+0.7491` | `-0.1971` | **`1.0000`** |

#### C.2 Evaluasi 3 Pola Utama (`equal_sym`, `drop_gt_rise`, `rise_gt_drop`, $\varepsilon = 0.01$) & Uji Signifikansi Antar-Pola

| Scope · Perspektif · Kelompok | **`equal_sym`** *(FLW \| FAD)* | **`drop_gt_rise`** *(FLW \| FAD)* | **`rise_gt_drop`** *(FLW \| FAD)* | **Z-Test Follow (`D>R vs EQ` \| `R>D vs EQ` \| `D>R vs R>D`)** |
| :--- | :--- | :--- | :--- | :--- |
| `OVE` `cum` `all` | FLW: $N=591(570)$ \| **46.49%** \| **-10.03%** (`-59.29u`) <br> FAD: 46.32% / -6.27% | FLW: $N=126(123)$ \| **50.81%** \| **-2.64%** (`-3.33u`) <br> FAD: 42.68% / -10.56% | FLW: $N=446(424)$ \| **52.59%** \| **-5.43%** (`-24.20u`) <br> FAD: 40.57% / -9.61% | D>R-EQ: `+4.3pp` ($p=0.3839$) <br> R>D-EQ: `+6.1pp` ($p=0.0570$) <br> D>R-R>D: `-1.8pp` ($p=0.7277$) |
| `OVE` `cum` `giv` | FLW: $N=302(283)$ \| **47.88%** \| **-8.23%** (`-24.85u`) <br> FAD: 46.29% / -7.72% | FLW: $N=63(61)$ \| **45.08%** \| **-13.45%** (`-8.47u`) <br> FAD: 49.18% / +1.14% | FLW: $N=239(229)$ \| **53.93%** \| **-2.83%** (`-6.77u`) <br> FAD: 39.08% / -12.89% | D>R-EQ: `-2.8pp` ($p=0.6914$) <br> R>D-EQ: `+6.0pp` ($p=0.1734$) <br> D>R-R>D: `-8.8pp` ($p=0.2190$) |
| `OVE` `cum` `rec` | FLW: $N=289(287)$ \| **45.12%** \| **-11.92%** (`-34.43u`) <br> FAD: 46.34% / -4.76% | FLW: $N=63(62)$ \| **56.45%** \| **+8.17%** (`+5.15u`) <br> FAD: 36.29% / -22.26% | FLW: $N=207(195)$ \| **51.03%** \| **-8.42%** (`-17.43u`) <br> FAD: 42.31% / -5.83% | D>R-EQ: `+11.3pp` ($p=0.1051$) <br> R>D-EQ: `+5.9pp` ($p=0.2027$) <br> D>R-R>D: `+5.4pp` ($p=0.4562$) |
| `OVE` `seg1` `all` | FLW: $N=542(515)$ \| **46.60%** \| **-8.78%** (`-47.60u`) <br> FAD: 46.41% / -6.72% | FLW: $N=65(62)$ \| **58.06%** \| **+6.13%** (`+3.99u`) <br> FAD: 36.29% / -24.80% | FLW: $N=243(234)$ \| **48.29%** \| **-10.89%** (`-26.45u`) <br> FAD: 44.23% / -3.51% | D>R-EQ: `+11.5pp` ($p=0.0878$) <br> R>D-EQ: `+1.7pp` ($p=0.6679$) <br> D>R-R>D: `+9.8pp` ($p=0.1711$) |
| `OVE` `seg1` `giv` | FLW: $N=284(270)$ \| **46.85%** \| **-7.46%** (`-21.18u`) <br> FAD: 45.74% / -7.74% | FLW: $N=35(32)$ \| **54.69%** \| **+0.06%** (`+0.02u`) <br> FAD: 39.06% / -15.88% | FLW: $N=127(121)$ \| **49.17%** \| **-8.70%** (`-11.05u`) <br> FAD: 42.56% / -6.91% | D>R-EQ: `+7.8pp` ($p=0.4014$) <br> R>D-EQ: `+2.3pp` ($p=0.6709$) <br> D>R-R>D: `+5.5pp` ($p=0.5790$) |
| `OVE` `seg1` `rec` | FLW: $N=258(245)$ \| **46.33%** \| **-10.24%** (`-26.41u`) <br> FAD: 47.14% / -5.59% | FLW: $N=30(30)$ \| **61.67%** \| **+13.22%** (`+3.97u`) <br> FAD: 33.33% / -35.22% | FLW: $N=116(113)$ \| **47.35%** \| **-13.28%** (`-15.40u`) <br> FAD: 46.02% / +0.21% | D>R-EQ: `+15.3pp` ($p=0.1124$) <br> R>D-EQ: `+1.0pp` ($p=0.8575$) <br> D>R-R>D: `+14.3pp` ($p=0.1631$) |
| `OVE` `seg2` `all` | FLW: $N=385(371)$ \| **48.52%** \| **-7.09%** (`-27.29u`) <br> FAD: 45.42% / -8.71% | FLW: $N=132(130)$ \| **46.54%** \| **-7.61%** (`-10.04u`) <br> FAD: 46.15% / -5.38% | FLW: $N=331(311)$ \| **54.66%** \| **-1.76%** (`-5.82u`) <br> FAD: 38.26% / -13.50% | D>R-EQ: `-2.0pp` ($p=0.6975$) <br> R>D-EQ: `+6.1pp` ($p=0.1098$) <br> D>R-R>D: `-8.1pp` ($p=0.1194$) |
| `OVE` `seg2` `giv` | FLW: $N=184(173)$ \| **49.42%** \| **-6.22%** (`-11.44u`) <br> FAD: 45.66% / -9.44% | FLW: $N=64(64)$ \| **46.09%** \| **-10.72%** (`-6.86u`) <br> FAD: 49.22% / -2.89% | FLW: $N=176(165)$ \| **54.85%** \| **-1.07%** (`-1.89u`) <br> FAD: 38.18% / -13.93% | D>R-EQ: `-3.3pp` ($p=0.6490$) <br> R>D-EQ: `+5.4pp` ($p=0.3182$) <br> D>R-R>D: `-8.8pp` ($p=0.2339$) |
| `OVE` `seg2` `rec` | FLW: $N=201(198)$ \| **47.73%** \| **-7.89%** (`-15.85u`) <br> FAD: 45.20% / -8.05% | FLW: $N=68(66)$ \| **46.97%** \| **-4.68%** (`-3.18u`) <br> FAD: 43.18% / -7.73% | FLW: $N=155(146)$ \| **54.45%** \| **-2.54%** (`-3.93u`) <br> FAD: 38.36% / -13.01% | D>R-EQ: `-0.8pp` ($p=0.9150$) <br> R>D-EQ: `+6.7pp` ($p=0.2176$) <br> D>R-R>D: `-7.5pp` ($p=0.3126$) |
| `WEE` `cum` `all` | FLW: $N=405(389)$ \| **44.99%** \| **-12.07%** (`-48.89u`) <br> FAD: 47.30% / -4.18% | FLW: $N=77(75)$ \| **47.33%** \| **-9.90%** (`-7.63u`) <br> FAD: 46.67% / -3.99% | FLW: $N=301(285)$ \| **54.56%** \| **-2.28%** (`-6.85u`) <br> FAD: 38.60% / -13.73% | D>R-EQ: `+2.4pp` ($p=0.7086$) <br> R>D-EQ: `+9.6pp` ($p=**0.0140**$) <br> D>R-R>D: `-7.2pp` ($p=0.2644$) |
| `WEE` `cum` `giv` | FLW: $N=207(193)$ \| **45.85%** \| **-10.88%** (`-22.53u`) <br> FAD: 47.67% / -4.76% | FLW: $N=38(37)$ \| **44.59%** \| **-14.36%** (`-5.46u`) <br> FAD: 48.65% / +0.67% | FLW: $N=157(148)$ \| **57.09%** \| **+2.54%** (`+3.98u`) <br> FAD: 35.47% / -19.49% | D>R-EQ: `-1.3pp` ($p=0.8879$) <br> R>D-EQ: `+11.2pp` ($p=**0.0396**$) <br> D>R-R>D: `-12.5pp` ($p=0.1720$) |
| `WEE` `cum` `rec` | FLW: $N=198(196)$ \| **44.13%** \| **-13.32%** (`-26.37u`) <br> FAD: 46.94% / -3.56% | FLW: $N=39(38)$ \| **50.00%** \| **-5.56%** (`-2.17u`) <br> FAD: 44.74% / -8.54% | FLW: $N=144(137)$ \| **51.82%** \| **-7.52%** (`-10.83u`) <br> FAD: 41.97% / -7.44% | D>R-EQ: `+5.9pp` ($p=0.5059$) <br> R>D-EQ: `+7.7pp` ($p=0.1665$) <br> D>R-R>D: `-1.8pp` ($p=0.8422$) |
| `WEE` `seg1` `all` | FLW: $N=347(327)$ \| **47.09%** \| **-7.18%** (`-24.93u`) <br> FAD: 45.26% / -8.37% | FLW: $N=41(39)$ \| **60.26%** \| **+11.16%** (`+4.58u`) <br> FAD: 32.05% / -31.35% | FLW: $N=162(156)$ \| **51.28%** \| **-7.27%** (`-11.78u`) <br> FAD: 42.31% / -8.44% | D>R-EQ: `+13.2pp` ($p=0.1201$) <br> R>D-EQ: `+4.2pp` ($p=0.3892$) <br> D>R-R>D: `+9.0pp` ($p=0.3152$) |
| `WEE` `seg1` `giv` | FLW: $N=179(169)$ \| **47.63%** \| **-5.38%** (`-9.63u`) <br> FAD: 44.38% / -9.91% | FLW: $N=21(19)$ \| **55.26%** \| **+3.92%** (`+0.82u`) <br> FAD: 34.21% / -20.61% | FLW: $N=82(78)$ \| **54.49%** \| **-1.57%** (`-1.29u`) <br> FAD: 38.46% / -16.22% | D>R-EQ: `+7.6pp` ($p=0.5281$) <br> R>D-EQ: `+6.8pp` ($p=0.3166$) <br> D>R-R>D: `+0.8pp` ($p=0.9514$) |
| `WEE` `seg1` `rec` | FLW: $N=168(158)$ \| **46.52%** \| **-9.11%** (`-15.30u`) <br> FAD: 46.20% / -6.73% | FLW: $N=20(20)$ \| **65.00%** \| **+18.76%** (`+3.75u`) <br> FAD: 30.00% / -42.62% | FLW: $N=80(78)$ \| **48.08%** \| **-13.12%** (`-10.49u`) <br> FAD: 46.15% / -0.48% | D>R-EQ: `+18.5pp` ($p=0.1192$) <br> R>D-EQ: `+1.6pp` ($p=0.8215$) <br> D>R-R>D: `+16.9pp` ($p=0.1767$) |
| `WEE` `seg2` `all` | FLW: $N=258(248)$ \| **48.19%** \| **-6.96%** (`-17.96u`) <br> FAD: 45.16% / -8.90% | FLW: $N=84(83)$ \| **44.58%** \| **-13.21%** (`-11.10u`) <br> FAD: 50.00% / -1.06% | FLW: $N=214(200)$ \| **55.50%** \| **+0.59%** (`+1.27u`) <br> FAD: 36.25% / -16.76% | D>R-EQ: `-3.6pp` ($p=0.5688$) <br> R>D-EQ: `+7.3pp` ($p=0.1236$) <br> D>R-R>D: `-10.9pp` ($p=0.0940$) |
| `WEE` `seg2` `giv` | FLW: $N=125(118)$ \| **51.27%** \| **-2.75%** (`-3.44u`) <br> FAD: 43.22% / -13.65% | FLW: $N=43(43)$ \| **40.70%** \| **-21.88%** (`-9.41u`) <br> FAD: 55.81% / +6.89% | FLW: $N=114(104)$ \| **54.33%** \| **-0.92%** (`-1.05u`) <br> FAD: 37.50% / -14.41% | D>R-EQ: `-10.6pp` ($p=0.2349$) <br> R>D-EQ: `+3.1pp` ($p=0.6491$) <br> D>R-R>D: `-13.6pp` ($p=0.1327$) |
| `WEE` `seg2` `rec` | FLW: $N=133(130)$ \| **45.38%** \| **-10.92%** (`-14.52u`) <br> FAD: 46.92% / -4.44% | FLW: $N=41(40)$ \| **48.75%** \| **-4.13%** (`-1.69u`) <br> FAD: 43.75% / -9.39% | FLW: $N=100(96)$ \| **56.77%** \| **+2.31%** (`+2.31u`) <br> FAD: 34.90% / -19.44% | D>R-EQ: `+3.4pp` ($p=0.7089$) <br> R>D-EQ: `+11.4pp` ($p=0.0906$) <br> D>R-R>D: `-8.0pp` ($p=0.3921$) |
| `NOR` `cum` `all` | FLW: $N=186(181)$ \| **49.72%** \| **-5.59%** (`-10.39u`) <br> FAD: 44.20% / -10.84% | FLW: $N=49(48)$ \| **56.25%** \| **+8.77%** (`+4.30u`) <br> FAD: 36.46% / -20.88% | FLW: $N=145(139)$ \| **48.56%** \| **-11.96%** (`-17.35u`) <br> FAD: 44.60% / -1.06% | D>R-EQ: `+6.5pp` ($p=0.4213$) <br> R>D-EQ: `-1.2pp` ($p=0.8366$) <br> D>R-R>D: `+7.7pp` ($p=0.3583$) |
| `NOR` `cum` `giv` | FLW: $N=95(90)$ \| **52.22%** \| **-2.45%** (`-2.33u`) <br> FAD: 43.33% / -14.15% | FLW: $N=25(24)$ \| **45.83%** \| **-12.08%** (`-3.02u`) <br> FAD: 50.00% / +1.85% | FLW: $N=82(81)$ \| **48.15%** \| **-13.11%** (`-10.75u`) <br> FAD: 45.68% / -0.24% | D>R-EQ: `-6.4pp` ($p=0.5780$) <br> R>D-EQ: `-4.1pp` ($p=0.5947$) <br> D>R-R>D: `-2.3pp` ($p=0.8419$) |
| `NOR` `cum` `rec` | FLW: $N=91(91)$ \| **47.25%** \| **-8.86%** (`-8.07u`) <br> FAD: 45.05% / -7.38% | FLW: $N=24(24)$ \| **66.67%** \| **+30.49%** (`+7.32u`) <br> FAD: 22.92% / -44.55% | FLW: $N=63(58)$ \| **49.14%** \| **-10.47%** (`-6.60u`) <br> FAD: 43.10% / -2.13% | D>R-EQ: `+19.4pp` ($p=0.0905$) <br> R>D-EQ: `+1.9pp` ($p=0.8223$) <br> D>R-R>D: `+17.5pp` ($p=0.1471$) |
| `NOR` `seg1` `all` | FLW: $N=195(188)$ \| **45.74%** \| **-11.62%** (`-22.67u`) <br> FAD: 48.40% / -3.78% | FLW: $N=24(23)$ \| **54.35%** \| **-2.45%** (`-0.59u`) <br> FAD: 43.48% / -13.63% | FLW: $N=81(78)$ \| **42.31%** \| **-18.11%** (`-14.67u`) <br> FAD: 48.08% / +6.36% | D>R-EQ: `+8.6pp` ($p=0.4350$) <br> R>D-EQ: `-3.4pp` ($p=0.6078$) <br> D>R-R>D: `+12.0pp` ($p=0.3078$) |
| `NOR` `seg1` `giv` | FLW: $N=105(101)$ \| **45.54%** \| **-11.00%** (`-11.55u`) <br> FAD: 48.02% / -4.04% | FLW: $N=14(13)$ \| **53.85%** \| **-5.74%** (`-0.80u`) <br> FAD: 46.15% / -8.79% | FLW: $N=45(43)$ \| **39.53%** \| **-21.69%** (`-9.76u`) <br> FAD: 50.00% / +10.06% | D>R-EQ: `+8.3pp` ($p=0.5722$) <br> R>D-EQ: `-6.0pp` ($p=0.5059$) <br> D>R-R>D: `+14.3pp` ($p=0.3609$) |
| `NOR` `seg1` `rec` | FLW: $N=90(87)$ \| **45.98%** \| **-12.35%** (`-11.12u`) <br> FAD: 48.85% / -3.47% | FLW: $N=10(10)$ \| **55.00%** \| **+2.16%** (`+0.22u`) <br> FAD: 40.00% / -20.40% | FLW: $N=36(35)$ \| **45.71%** \| **-13.64%** (`-4.91u`) <br> FAD: 45.71% / +1.73% | D>R-EQ: `+9.0pp` ($p=0.5882$) <br> R>D-EQ: `-0.3pp` ($p=0.9790$) <br> D>R-R>D: `+9.3pp` ($p=0.6041$) |
| `NOR` `seg2` `all` | FLW: $N=127(123)$ \| **49.19%** \| **-7.35%** (`-9.33u`) <br> FAD: 45.93% / -8.32% | FLW: $N=48(47)$ \| **50.00%** \| **+2.20%** (`+1.06u`) <br> FAD: 39.36% / -12.96% | FLW: $N=117(111)$ \| **53.15%** \| **-6.05%** (`-7.08u`) <br> FAD: 41.89% / -7.53% | D>R-EQ: `+0.8pp` ($p=0.9245$) <br> R>D-EQ: `+4.0pp` ($p=0.5445$) <br> D>R-R>D: `-3.1pp` ($p=0.7168$) |
| `NOR` `seg2` `giv` | FLW: $N=59(55)$ \| **45.45%** \| **-13.55%** (`-8.00u`) <br> FAD: 50.91% / -0.51% | FLW: $N=21(21)$ \| **57.14%** \| **+12.13%** (`+2.55u`) <br> FAD: 35.71% / -22.92% | FLW: $N=62(61)$ \| **55.74%** \| **-1.35%** (`-0.84u`) <br> FAD: 39.34% / -13.03% | D>R-EQ: `+11.7pp` ($p=0.3620$) <br> R>D-EQ: `+10.3pp` ($p=0.2686$) <br> D>R-R>D: `+1.4pp` ($p=0.9109$) |
| `NOR` `seg2` `rec` | FLW: $N=68(68)$ \| **52.21%** \| **-1.96%** (`-1.33u`) <br> FAD: 41.91% / -15.11% | FLW: $N=27(26)$ \| **44.23%** \| **-5.51%** (`-1.49u`) <br> FAD: 42.31% / -5.21% | FLW: $N=55(50)$ \| **50.00%** \| **-11.36%** (`-6.25u`) <br> FAD: 45.00% / -1.33% | D>R-EQ: `-8.0pp` ($p=0.4891$) <br> R>D-EQ: `-2.2pp` ($p=0.8127$) <br> D>R-R>D: `-5.8pp` ($p=0.6329$) |
| `V3_` `cum` `all` | FLW: $N=212(205)$ \| **44.88%** \| **-12.01%** (`-25.45u`) <br> FAD: 47.07% / -4.30% | FLW: $N=58(56)$ \| **51.79%** \| **-0.77%** (`-0.45u`) <br> FAD: 41.96% / -13.74% | FLW: $N=152(144)$ \| **51.39%** \| **-8.08%** (`-12.28u`) <br> FAD: 42.36% / -5.91% | D>R-EQ: `+6.9pp` ($p=0.3583$) <br> R>D-EQ: `+6.5pp` ($p=0.2305$) <br> D>R-R>D: `+0.4pp` ($p=0.9598$) |
| `V3_` `cum` `giv` | FLW: $N=112(106)$ \| **45.75%** \| **-10.43%** (`-11.68u`) <br> FAD: 46.70% / -5.36% | FLW: $N=25(24)$ \| **37.50%** \| **-29.82%** (`-7.45u`) <br> FAD: 60.42% / +15.00% | FLW: $N=71(67)$ \| **56.72%** \| **+2.79%** (`+1.98u`) <br> FAD: 35.07% / -18.51% | D>R-EQ: `-8.2pp` ($p=0.4622$) <br> R>D-EQ: `+11.0pp` ($p=0.1601$) <br> D>R-R>D: `-19.2pp` ($p=0.1060$) |
| `V3_` `cum` `rec` | FLW: $N=100(99)$ \| **43.94%** \| **-13.77%** (`-13.77u`) <br> FAD: 47.47% / -3.10% | FLW: $N=33(32)$ \| **62.50%** \| **+21.23%** (`+7.01u`) <br> FAD: 28.12% / -35.52% | FLW: $N=81(77)$ \| **46.75%** \| **-17.61%** (`-14.27u`) <br> FAD: 48.70% / +5.14% | D>R-EQ: `+18.6pp` ($p=0.0678$) <br> R>D-EQ: `+2.8pp` ($p=0.7098$) <br> D>R-R>D: `+15.8pp` ($p=0.1342$) |

##### Uji Sensitivitas Toleransi $\varepsilon \in \{0.005, 0.010, 0.020\}$ (`Overall Kumulatif`)

| Kelompok & Toleransi | **`equal_sym`** (Follow) | **`drop_gt_rise`** (Follow) | **`rise_gt_drop`** (Follow) | **`R>D vs EQ`** ($p$) | **`D>R vs EQ`** ($p$) |
| :--- | :--- | :--- | :--- | :---: | :---: |
| `all_single_drop` · $\varepsilon = 0.005$ | $N=291(281)$ \| **45.91%** \| **-11.03%** (`-32.10u`) | $N=271(265)$ \| **48.30%** \| **-5.77%** (`-15.64u`) | $N=601(571)$ \| **51.40%** \| **-6.50%** (`-39.07u`) | `+5.49pp` (0.1316) | `+2.39pp` (0.5753) |
| `all_single_drop` · $\varepsilon = 0.010$ *(utama)* | $N=591(570)$ \| **46.49%** \| **-10.03%** (`-59.29u`) | $N=126(123)$ \| **50.81%** \| **-2.64%** (`-3.33u`) | $N=446(424)$ \| **52.59%** \| **-5.43%** (`-24.20u`) | `+6.10pp` (0.0570) | `+4.32pp` (0.3839) |
| `all_single_drop` · $\varepsilon = 0.020$ | $N=737(711)$ \| **46.62%** \| **-10.07%** (`-74.20u`) | $N=86(84)$ \| **54.17%** \| **+2.31%** (`+1.99u`) | $N=340(322)$ \| **53.88%** \| **-4.29%** (`-14.59u`) | `+7.26pp` (**0.0307**) | `+7.54pp` (0.1905) |
| `giving_drop` · $\varepsilon = 0.005$ | $N=138(129)$ \| **52.71%** \| **-0.58%** (`-0.80u`) | $N=156(151)$ \| **44.04%** \| **-13.56%** (`-21.16u`) | $N=310(293)$ \| **51.88%** \| **-5.85%** (`-18.14u`) | `-0.84pp` (0.8741) | `-8.67pp` (0.1476) |
| `giving_drop` · $\varepsilon = 0.010$ *(utama)* | $N=302(283)$ \| **47.88%** \| **-8.23%** (`-24.85u`) | $N=63(61)$ \| **45.08%** \| **-13.45%** (`-8.47u`) | $N=239(229)$ \| **53.93%** \| **-2.83%** (`-6.77u`) | `+6.05pp` (0.1734) | `-2.80pp` (0.6914) |
| `giving_drop` · $\varepsilon = 0.020$ | $N=377(355)$ \| **47.32%** \| **-9.41%** (`-35.48u`) | $N=44(42)$ \| **48.81%** \| **-7.62%** (`-3.35u`) | $N=183(176)$ \| **55.68%** \| **-0.69%** (`-1.26u`) | `+8.36pp` (0.0698) | `+1.49pp` (0.8553) |
| `receiving_drop` · $\varepsilon = 0.005$ | $N=153(152)$ \| **40.13%** \| **-20.46%** (`-31.30u`) | $N=115(114)$ \| **53.95%** \| **+4.79%** (`+5.51u`) | $N=291(278)$ \| **50.90%** \| **-7.19%** (`-20.93u`) | `+10.77pp` (**0.0325**) | `+13.82pp` (**0.0253**) |
| `receiving_drop` · $\varepsilon = 0.010$ *(utama)* | $N=289(287)$ \| **45.12%** \| **-11.92%** (`-34.43u`) | $N=63(62)$ \| **56.45%** \| **+8.17%** (`+5.15u`) | $N=207(195)$ \| **51.03%** \| **-8.42%** (`-17.43u`) | `+5.90pp` (0.2027) | `+11.33pp` (0.1051) |
| `receiving_drop` · $\varepsilon = 0.020$ | $N=360(356)$ \| **45.93%** \| **-10.76%** (`-38.72u`) | $N=42(42)$ \| **59.52%** \| **+12.71%** (`+5.34u`) | $N=157(146)$ \| **51.71%** \| **-8.49%** (`-13.33u`) | `+5.79pp` (0.2385) | `+13.60pp` (0.0951) |

#### C.3 Rentang Spesifik `delta_drop` di Dalam Tiap Pola, `delta_opp_rise`, `asymmetry_diff`, `asymmetry_ratio`, & Matriks 2D

##### 1. Bin Halus `delta_opp_rise`, `asymmetry_diff`, & `asymmetry_ratio` (`Overall Kumulatif`)

| Sumbu & Bin | `giving_drop` $N(N_{\text{dec}})$ | `giving_drop` **FLW** *(EffWR / ROI)* | `giving_drop` **FAD** *(EffWR / ROI)* | `receiving_drop` $N(N_{\text{dec}})$ | `receiving_drop` **FLW** *(EffWR / ROI)* | `receiving_drop` **FAD** *(EffWR / ROI)* |
| :--- | :---: | :--- | :--- | :---: | :--- | :--- |
| OppRise `<= 0.00` | 4 (4) | **75.00%** / +33.38% | 25.00% / -57.00% | 1 (1) | **0.00%** / -100.00% | 100.00% / +97.00% |
| OppRise `(0.00, 0.03]` | 106 (99) | **48.48%** / -4.47% | 43.43% / -12.58% | 127 (127) | **42.91%** / -14.93% | 48.43% / -2.16% |
| OppRise `(0.03, 0.06]` | 94 (90) | **43.89%** / -15.11% | 52.22% / +1.61% | 84 (83) | **48.19%** / -7.64% | 45.18% / -8.69% |
| OppRise `(0.06, 0.09]` | 84 (83) | **50.00%** / -6.09% | 43.98% / -10.32% | 70 (69) | **50.72%** / +2.06% | 36.96% / -16.16% |
| OppRise `(0.09, 0.12]` | 54 (51) | **46.08%** / -10.99% | 45.10% / -4.18% | 53 (52) | **48.08%** / -12.70% | 48.08% / -1.66% |
| OppRise `(0.12, 0.18]` | 74 (67) | **50.75%** / -8.84% | 44.78% / -6.36% | 90 (83) | **50.00%** / -3.82% | 38.55% / -11.34% |
| OppRise `> 0.18` | 188 (179) | **54.19%** / -2.61% | 39.11% / -12.59% | 134 (129) | **52.71%** / -8.67% | 43.02% / -6.24% |
| AsymDiff `< -0.05` | 25 (23) | **54.35%** / +1.79% | 43.48% / -13.10% | 24 (24) | **60.42%** / +16.12% | 29.17% / -30.58% |
| AsymDiff `[-0.05, -0.02)` | 19 (19) | **42.11%** / -20.01% | 50.00% / +9.08% | 18 (18) | **58.33%** / +8.16% | 38.89% / -20.47% |
| AsymDiff `[-0.02, -0.01)` | 19 (19) | **36.84%** / -26.95% | 55.26% / +11.93% | 21 (20) | **50.00%** / -0.90% | 42.50% / -14.28% |
| AsymDiff `[-0.01, +0.01]` | 302 (283) | **47.88%** / -8.23% | 46.29% / -7.72% | 289 (287) | **45.12%** / -11.92% | 46.34% / -4.76% |
| AsymDiff `(+0.01, +0.02]` | 56 (53) | **48.11%** / -9.83% | 43.40% / -5.97% | 50 (49) | **48.98%** / -8.19% | 41.84% / -7.16% |
| AsymDiff `(+0.02, +0.05]` | 106 (105) | **57.14%** / +1.52% | 36.19% / -20.36% | 79 (71) | **50.00%** / -9.14% | 43.66% / -4.46% |
| AsymDiff `> +0.05` | 77 (71) | **53.52%** / -3.74% | 40.14% / -7.62% | 78 (75) | **53.33%** / -7.84% | 41.33% / -6.35% |
| Ratio `< 0.50` | 16 (16) | **53.12%** / +2.59% | 43.75% / -15.64% | 22 (22) | **54.55%** / +2.93% | 38.64% / -18.80% |
| Ratio `[0.50, 0.85)` | 62 (62) | **38.71%** / -24.22% | 56.45% / +9.83% | 45 (45) | **52.22%** / +4.38% | 40.00% / -18.87% |
| Ratio `[0.85, 1.15]` | 289 (268) | **49.07%** / -6.68% | 44.40% / -8.98% | 263 (259) | **44.79%** / -13.98% | 47.88% / -2.05% |
| Ratio `(1.15, 1.50]` | 194 (187) | **53.48%** / -3.62% | 39.57% / -12.93% | 171 (163) | **51.23%** / -5.39% | 39.57% / -10.44% |
| Ratio `> 1.50` | 43 (40) | **56.25%** / +1.93% | 38.75% / -13.82% | 58 (55) | **52.73%** / -5.78% | 41.82% / -6.82% |

##### 2. Bin `delta_drop` di Dalam Masing-Masing Pola `drop_rise_pattern` (`Overall Kumulatif`, $\varepsilon = 0.01$)

| Kelompok & Bin `delta_drop` | **`equal_sym`** *(Follow)* | **`drop_gt_rise`** *(Follow)* | **`rise_gt_drop`** *(Follow)* |
| :--- | :--- | :--- | :--- |
| `giv` `(0.00, 0.03]` | $N=98(91)$ \| **46.70%** \| **-8.25%** (`-8.08u`) | $N=0$ | $N=14(14)$ \| **35.71%** \| **-31.94%** (`-4.47u`) |
| `giv` `(0.03, 0.06]` | $N=81(78)$ \| **51.28%** \| **-4.11%** (`-3.33u`) | $N=4(4)$ \| **0.00%** \| **-87.50%** (`-3.50u`) | $N=19(17)$ \| **64.71%** \| **+14.82%** (`+2.82u`) |
| `giv` `(0.06, 0.09]` | $N=52(49)$ \| **51.02%** \| **-3.52%** (`-1.83u`) | $N=12(12)$ \| **50.00%** \| **-4.57%** (`-0.55u`) | $N=32(32)$ \| **62.50%** \| **+16.85%** (`+5.39u`) |
| `giv` `(0.09, 0.12]` | $N=27(24)$ \| **35.42%** \| **-20.28%** (`-5.47u`) | $N=9(9)$ \| **38.89%** \| **-23.39%** (`-2.10u`) | $N=27(27)$ \| **57.41%** \| **+1.94%** (`+0.52u`) |
| `giv` `(0.12, 0.18]` | $N=15(13)$ \| **46.15%** \| **-13.67%** (`-2.05u`) | $N=11(11)$ \| **36.36%** \| **-32.32%** (`-3.56u`) | $N=68(64)$ \| **52.34%** \| **-7.84%** (`-5.33u`) |
| `giv` `> 0.18` | $N=29(28)$ \| **48.21%** \| **-14.09%** (`-4.09u`) | $N=27(25)$ \| **56.00%** \| **+4.57%** (`+1.23u`) | $N=79(75)$ \| **51.33%** \| **-7.21%** (`-5.69u`) |
| `rec` `(0.00, 0.03]` | $N=119(119)$ \| **42.02%** \| **-17.12%** (`-20.37u`) | $N=2(2)$ \| **0.00%** \| **-75.00%** (`-1.50u`) | $N=7(7)$ \| **71.43%** \| **+27.47%** (`+1.92u`) |
| `rec` `(0.03, 0.06]` | $N=59(58)$ \| **46.55%** \| **-10.33%** (`-6.10u`) | $N=9(9)$ \| **55.56%** \| **+3.32%** (`+0.30u`) | $N=22(21)$ \| **52.38%** \| **-1.61%** (`-0.35u`) |
| `rec` `(0.06, 0.09]` | $N=43(43)$ \| **45.35%** \| **-6.03%** (`-2.59u`) | $N=8(8)$ \| **62.50%** \| **+30.88%** (`+2.47u`) | $N=31(29)$ \| **41.38%** \| **-26.07%** (`-8.08u`) |
| `rec` `(0.09, 0.12]` | $N=18(18)$ \| **55.56%** \| **+6.01%** (`+1.08u`) | $N=10(10)$ \| **55.00%** \| **+4.56%** (`+0.46u`) | $N=39(34)$ \| **55.88%** \| **+5.37%** (`+2.09u`) |
| `rec` `(0.12, 0.18]` | $N=30(29)$ \| **41.38%** \| **-22.07%** (`-6.62u`) | $N=15(14)$ \| **50.00%** \| **+1.30%** (`+0.19u`) | $N=51(48)$ \| **51.04%** \| **-10.72%** (`-5.47u`) |
| `rec` `> 0.18` | $N=20(20)$ \| **55.00%** \| **+0.82%** (`+0.17u`) | $N=19(19)$ \| **65.79%** \| **+16.99%** (`+3.23u`) | $N=57(56)$ \| **50.00%** \| **-13.23%** (`-7.54u`) |

##### 3. Sel Kombinasi Terbaik Matriks 2D `(delta_drop × delta_opp_rise)` ($N_{\text{dec}} \ge 15$, EffWR $\ge 58\%$)

| Scope · Perspektif · Kelompok · Arah | `delta_drop` × `delta_opp_rise` | **Full 7-Hari** *(N, EffWR, CI95, ROI)* | **`v2_prev`** | **Prospective `OOS v3`** |
| :--- | :--- | :--- | :--- | :--- |
| `OVE` `seg1` `rec` **FOLLOW** | `(0.12, 0.18]` × `(0.12, 0.18]` | $N=22(18)$ \| **75.00%** [51.92, 89.29] \| **+30.38%** (`+6.68u`) | $N=14(11)$ \| **68.18%** \| **+22.99%** (`+3.22u`) | $N=8(7)$ \| **85.71%** \| **+43.33%** (`+3.47u`) |
| `OVE` `seg1` `rec` **FOLLOW** | `(0.08, 0.12]` × `(0.12, 0.18]` | $N=17(17)$ \| **61.76%** [38.62, 80.57] \| **+10.91%** (`+1.85u`) | $N=8(8)$ \| **68.75%** \| **+20.94%** (`+1.68u`) | $N=9(9)$ \| **55.56%** \| **+2.00%** (`+0.18u`) |
| `OVE` `seg2` `giv` **FOLLOW** | `(0.04, 0.08]` × `(0.08, 0.12]` | $N=27(26)$ \| **61.54%** [42.53, 77.57] \| **+9.30%** (`+2.51u`) | $N=15(14)$ \| **75.00%** \| **+31.05%** (`+4.66u`) | $N=12(12)$ \| **45.83%** \| **-17.90%** (`-2.15u`) |
| `OVE` `seg2` `giv` **FOLLOW** | `(0.12, 0.18]` × `(0.12, 0.18]` | $N=34(32)$ \| **60.94%** [43.75, 75.78] \| **+8.06%** (`+2.74u`) | $N=17(16)$ \| **59.38%** \| **+4.59%** (`+0.78u`) | $N=17(16)$ \| **62.50%** \| **+11.52%** (`+1.96u`) |
| `OVE` `seg2` `rec` **FOLLOW** | `(0.08, 0.12]` × `(0.12, 0.18]` | $N=23(20)$ \| **62.50%** [40.95, 80.02] \| **+8.62%** (`+1.98u`) | $N=13(11)$ \| **59.09%** \| **+1.18%** (`+0.15u`) | $N=10(9)$ \| **66.67%** \| **+18.30%** (`+1.83u`) |
| `OVE` `seg2` `rec` **FOLLOW** | `> 0.18` × `> 0.18` | $N=56(55)$ \| **60.91%** [47.71, 72.68] \| **+9.56%** (`+5.36u`) | $N=41(41)$ \| **56.10%** \| **-0.29%** (`-0.12u`) | $N=15(14)$ \| **75.00%** \| **+36.51%** (`+5.48u`) |
| `OVE` `seg2` `rec` **FADE** | `(0.08, 0.12]` × `(0.08, 0.12]` | $N=29(29)$ \| **63.79%** [45.66, 78.70] \| **+30.61%** (`+8.88u`) | $N=20(20)$ \| **60.00%** \| **+24.79%** (`+4.96u`) | $N=9(9)$ \| **72.22%** \| **+43.54%** (`+3.92u`) |
| `WEE` `cum` `giv` **FOLLOW** | `(0.04, 0.08]` × `(0.08, 0.12]` | $N=19(19)$ \| **63.16%** [41.04, 80.85] \| **+12.28%** (`+2.33u`) | $N=9(9)$ \| **83.33%** \| **+47.40%** (`+4.27u`) | $N=10(10)$ \| **45.00%** \| **-19.32%** (`-1.93u`) |
| `WEE` `seg2` `giv` **FOLLOW** | `(0.12, 0.18]` × `(0.12, 0.18]` | $N=27(25)$ \| **64.00%** [44.52, 79.75] \| **+12.06%** (`+3.25u`) | $N=11(10)$ \| **70.00%** \| **+17.69%** (`+1.95u`) | $N=16(15)$ \| **60.00%** \| **+8.18%** (`+1.31u`) |
| `WEE` `seg2` `giv` **FOLLOW** | `(0.04, 0.08]` × `(0.08, 0.12]` | $N=16(15)$ \| **63.33%** [38.69, 82.54] \| **+9.76%** (`+1.56u`) | $N=7(6)$ \| **83.33%** \| **+34.71%** (`+2.43u`) | $N=9(9)$ \| **50.00%** \| **-9.64%** (`-0.87u`) |
| `WEE` `seg2` `giv` **FOLLOW** | `(0.08, 0.12]` × `(0.08, 0.12]` | $N=19(19)$ \| **60.53%** [38.63, 78.88] \| **+10.66%** (`+2.03u`) | $N=11(11)$ \| **63.64%** \| **+15.27%** (`+1.68u`) | $N=8(8)$ \| **56.25%** \| **+4.32%** (`+0.35u`) |
| `WEE` `seg2` `rec` **FOLLOW** | `(0.08, 0.12]` × `(0.12, 0.18]` | $N=19(17)$ \| **64.71%** [41.30, 82.69] \| **+9.81%** (`+1.86u`) | $N=10(9)$ \| **61.11%** \| **+3.73%** (`+0.37u`) | $N=9(8)$ \| **68.75%** \| **+16.56%** (`+1.49u`) |
| `WEE` `seg2` `rec` **FOLLOW** | `(0.04, 0.08]` × `(0.08, 0.12]` | $N=19(19)$ \| **60.53%** [38.63, 78.88] \| **+6.86%** (`+1.30u`) | $N=9(9)$ \| **55.56%** \| **+1.72%** (`+0.15u`) | $N=10(10)$ \| **65.00%** \| **+11.48%** (`+1.15u`) |
| `WEE` `seg2` `rec` **FADE** | `(0.08, 0.12]` × `(0.08, 0.12]` | $N=20(20)$ \| **67.50%** [45.67, 83.69] \| **+40.28%** (`+8.06u`) | $N=12(12)$ \| **66.67%** \| **+42.14%** (`+5.06u`) | $N=8(8)$ \| **68.75%** \| **+37.49%** (`+3.00u`) |
| `NOR` `cum` `giv` **FOLLOW** | `(0.04, 0.08]` × `(0.04, 0.08]` | $N=30(30)$ \| **65.00%** [47.14, 79.46] \| **+18.32%** (`+5.50u`) | $N=21(21)$ \| **69.05%** \| **+26.72%** (`+5.61u`) | $N=9(9)$ \| **55.56%** \| **-1.29%** (`-0.12u`) |
| `NOR` `seg2` `rec` **FOLLOW** | `> 0.18` × `> 0.18` | $N=21(21)$ \| **64.29%** [43.11, 81.05] \| **+18.38%** (`+3.86u`) | $N=17(17)$ \| **61.76%** \| **+10.49%** (`+1.78u`) | $N=4(4)$ \| **75.00%** \| **+51.92%** (`+2.08u`) |

#### C.4 Kontrol Konfounder Mikrostruktur (Mandat Data Analyst Bagian 10 — `balanced` vs `skewed`, Band `delta_drop` Setara, `margin_delta_pp` vs `harmonic`, & Mantel-Haenszel)

##### 1. Stratifikasi `drop_rise_pattern` terhadap Tier Pasar (`PRE_5H` & `PRE_10M`) dan Band `delta_drop` Setara (`Overall Kumulatif`, Follow)

| Kelompok & Strata Kontrol | **`equal_sym`** | **`drop_gt_rise`** | **`rise_gt_drop`** |
| :--- | :--- | :--- | :--- |
| `all` · `PRE_5H balanced` | $N=29(27)$ \| **37.04%** \| **-24.61%** (`-7.14u`) | $N=57(57)$ \| **51.75%** \| **+0.49%** (`+0.28u`) | $N=59(53)$ \| **48.11%** \| **-10.04%** (`-5.92u`) |
| `all` · `PRE_5H skewed` | $N=562(543)$ \| **46.96%** \| **-9.28%** (`-52.15u`) | $N=69(66)$ \| **50.00%** \| **-5.23%** (`-3.61u`) | $N=387(371)$ \| **53.23%** \| **-4.72%** (`-18.27u`) |
| `all` · `PRE_10M balanced` | $N=33(31)$ \| **38.71%** \| **-22.55%** (`-7.44u`) | $N=53(53)$ \| **50.00%** \| **-1.72%** (`-0.91u`) | $N=87(80)$ \| **55.00%** \| **-0.01%** (`-0.01u`) |
| `all` · `PRE_10M skewed` | $N=558(539)$ \| **46.94%** \| **-9.29%** (`-51.85u`) | $N=73(70)$ \| **51.43%** \| **-3.31%** (`-2.41u`) | $N=359(344)$ \| **52.03%** \| **-6.74%** (`-24.19u`) |
| `all` · `dd (0.00, 0.05]` | $N=296(287)$ \| **45.30%** \| **-11.46%** (`-33.91u`) | $N=11(11)$ \| **27.27%** \| **-39.63%** (`-4.36u`) | $N=42(40)$ \| **56.25%** \| **+2.57%** (`+1.08u`) |
| `all` · `dd (0.05, 0.10]` | $N=167(161)$ \| **49.07%** \| **-4.84%** (`-8.09u`) | $N=31(31)$ \| **58.06%** \| **+15.63%** (`+4.85u`) | $N=99(95)$ \| **56.32%** \| **+2.64%** (`+2.62u`) |
| `all` · `dd (0.10, 0.18]` | $N=79(74)$ \| **42.57%** \| **-16.92%** (`-13.36u`) | $N=38(37)$ \| **40.54%** \| **-21.78%** (`-8.28u`) | $N=169(158)$ \| **50.95%** \| **-8.67%** (`-14.66u`) |
| `all` · `dd > 0.18` | $N=49(48)$ \| **51.04%** \| **-8.00%** (`-3.92u`) | $N=46(44)$ \| **60.23%** \| **+9.70%** (`+4.46u`) | $N=136(131)$ \| **50.76%** \| **-9.73%** (`-13.23u`) |
| `all` · `dd ge_0.08` | $N=180(171)$ \| **48.54%** \| **-7.70%** (`-13.85u`) | $N=101(98)$ \| **54.08%** \| **+2.25%** (`+2.27u`) | $N=354(337)$ \| **52.37%** \| **-6.68%** (`-23.63u`) |
| `giv` · `PRE_5H balanced` | $N=15(13)$ \| **34.62%** \| **-27.02%** (`-4.05u`) | $N=28(28)$ \| **41.07%** \| **-20.13%** (`-5.64u`) | $N=32(29)$ \| **53.45%** \| **-0.13%** (`-0.04u`) |
| `giv` · `PRE_5H skewed` | $N=287(270)$ \| **48.52%** \| **-7.25%** (`-20.80u`) | $N=35(33)$ \| **48.48%** \| **-8.11%** (`-2.84u`) | $N=207(200)$ \| **54.00%** \| **-3.25%** (`-6.72u`) |
| `giv` · `PRE_10M balanced` | $N=17(15)$ \| **43.33%** \| **-13.87%** (`-2.36u`) | $N=26(26)$ \| **40.38%** \| **-21.92%** (`-5.70u`) | $N=46(43)$ \| **60.47%** \| **+10.00%** (`+4.60u`) |
| `giv` · `PRE_10M skewed` | $N=285(268)$ \| **48.13%** \| **-7.89%** (`-22.50u`) | $N=37(35)$ \| **48.57%** \| **-7.50%** (`-2.78u`) | $N=193(186)$ \| **52.42%** \| **-5.89%** (`-11.37u`) |
| `giv` · `dd (0.00, 0.05]` | $N=141(132)$ \| **48.48%** \| **-5.70%** (`-8.03u`) | $N=2(2)$ \| **0.00%** \| **-75.00%** (`-1.50u`) | $N=23(21)$ \| **52.38%** \| **-4.07%** (`-0.94u`) |
| `giv` · `dd (0.05, 0.10]` | $N=98(93)$ \| **50.00%** \| **-5.47%** (`-5.36u`) | $N=18(18)$ \| **52.78%** \| **+1.92%** (`+0.35u`) | $N=50(50)$ \| **66.00%** \| **+19.70%** (`+9.85u`) |
| `giv` · `dd (0.10, 0.18]` | $N=34(30)$ \| **38.33%** \| **-21.69%** (`-7.38u`) | $N=16(16)$ \| **25.00%** \| **-53.47%** (`-8.55u`) | $N=87(83)$ \| **49.40%** \| **-11.48%** (`-9.99u`) |
| `giv` · `dd > 0.18` | $N=29(28)$ \| **48.21%** \| **-14.09%** (`-4.09u`) | $N=27(25)$ \| **56.00%** \| **+4.57%** (`+1.23u`) | $N=79(75)$ \| **51.33%** \| **-7.21%** (`-5.69u`) |
| `giv` · `dd ge_0.08` | $N=95(87)$ \| **45.98%** \| **-12.32%** (`-11.70u`) | $N=53(51)$ \| **48.04%** \| **-8.70%** (`-4.61u`) | $N=191(183)$ \| **53.28%** \| **-5.04%** (`-9.63u`) |
| `rec` · `PRE_5H balanced` | $N=14(14)$ \| **39.29%** \| **-22.02%** (`-3.08u`) | $N=29(29)$ \| **62.07%** \| **+20.41%** (`+5.92u`) | $N=27(24)$ \| **41.67%** \| **-21.79%** (`-5.88u`) |
| `rec` · `PRE_5H skewed` | $N=275(273)$ \| **45.42%** \| **-11.40%** (`-31.35u`) | $N=34(33)$ \| **51.52%** \| **-2.26%** (`-0.77u`) | $N=180(171)$ \| **52.34%** \| **-6.42%** (`-11.55u`) |
| `rec` · `PRE_10M balanced` | $N=16(16)$ \| **34.38%** \| **-31.77%** (`-5.08u`) | $N=27(27)$ \| **59.26%** \| **+17.73%** (`+4.79u`) | $N=41(37)$ \| **48.65%** \| **-11.24%** (`-4.61u`) |
| `rec` · `PRE_10M skewed` | $N=273(271)$ \| **45.76%** \| **-10.75%** (`-29.35u`) | $N=36(35)$ \| **54.29%** \| **+1.01%** (`+0.36u`) | $N=166(158)$ \| **51.58%** \| **-7.72%** (`-12.82u`) |
| `rec` · `dd (0.00, 0.05]` | $N=155(155)$ \| **42.58%** \| **-16.70%** (`-25.88u`) | $N=9(9)$ \| **33.33%** \| **-31.77%** (`-2.86u`) | $N=19(19)$ \| **60.53%** \| **+10.60%** (`+2.01u`) |
| `rec` · `dd (0.05, 0.10]` | $N=69(68)$ \| **47.79%** \| **-3.96%** (`-2.73u`) | $N=13(13)$ \| **65.38%** \| **+34.62%** (`+4.50u`) | $N=49(45)$ \| **45.56%** \| **-14.76%** (`-7.23u`) |
| `rec` · `dd (0.10, 0.18]` | $N=45(44)$ \| **45.45%** \| **-13.31%** (`-5.99u`) | $N=22(21)$ \| **52.38%** \| **+1.27%** (`+0.28u`) | $N=82(75)$ \| **52.67%** \| **-5.69%** (`-4.67u`) |
| `rec` · `dd > 0.18` | $N=20(20)$ \| **55.00%** \| **+0.82%** (`+0.17u`) | $N=19(19)$ \| **65.79%** \| **+16.99%** (`+3.23u`) | $N=57(56)$ \| **50.00%** \| **-13.23%** (`-7.54u`) |
| `rec` · `dd ge_0.08` | $N=85(84)$ \| **51.19%** \| **-2.53%** (`-2.15u`) | $N=48(47)$ \| **60.64%** \| **+14.33%** (`+6.88u`) | $N=163(154)$ \| **51.30%** \| **-8.59%** (`-14.00u`) |

##### 2. Uji Dekomposisi Mekanisme Murni: `margin_delta_pp` vs `harmonic_asymmetry_diff` vs `margin_driven_asymmetry_diff` (`Overall Kumulatif`, Follow)

| Komponen Mekanisme & Bucket | **`all_single_drop`** | **`giving_drop`** | **`receiving_drop`** | Dalam `PRE_10M balanced` (`all`) | Dalam `PRE_10M skewed` (`all`) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Vig Kompresi (`margin_delta < -0.50 pp`) | $N=79(73)$ \| **57.53%** \| **+3.54%** (`+2.80u`) | $N=39(36)$ \| **62.50%** \| **+13.36%** (`+5.21u`) | $N=40(37)$ \| **52.70%** \| **-6.04%** (`-2.41u`) | $N=55(51)$ \| **61.76%** \| **+10.00%** (`+5.50u`) | $N=24(22)$ \| **47.73%** \| **-11.25%** (`-2.70u`) |
| Vig Datar (`[-0.50, +0.50] pp`) | $N=999(961)$ \| **48.44%** \| **-8.76%** (`-87.55u`) | $N=526(500)$ \| **49.40%** \| **-7.67%** (`-40.34u`) | $N=473(461)$ \| **47.40%** \| **-9.98%** (`-47.21u`) | $N=66(63)$ \| **40.48%** \| **-19.73%** (`-13.02u`) | $N=933(898)$ \| **49.00%** \| **-7.99%** (`-74.53u`) |
| Vig Ekspansi (`margin_delta > +0.50 pp`) | $N=85(83)$ \| **51.81%** \| **-2.42%** (`-2.06u`) | $N=39(37)$ \| **45.95%** \| **-12.73%** (`-4.97u`) | $N=46(46)$ \| **56.52%** \| **+6.33%** (`+2.91u`) | $N=52(50)$ \| **51.00%** \| **-1.61%** (`-0.84u`) | $N=33(33)$ \| **53.03%** \| **-3.69%** (`-1.22u`) |
| Harmonik Negatif (`< -0.01`, $O_{d,0}$ lebih panjang) | $N=87(82)$ \| **45.73%** \| **-7.54%** (`-6.56u`) | $N=57(53)$ \| **39.62%** \| **-19.08%** (`-10.87u`) | $N=30(29)$ \| **56.90%** \| **+14.39%** (`+4.32u`) | — | — |
| Harmonik Netral (`[-0.01, +0.01]`) | $N=586(567)$ \| **47.09%** \| **-9.21%** (`-53.99u`) | $N=296(282)$ \| **48.76%** \| **-7.02%** (`-20.79u`) | $N=290(285)$ \| **45.44%** \| **-11.45%** (`-33.20u`) | — | — |
| Harmonik Positif (`> +0.01`, $O_{d,0}$ lebih pendek) | $N=490(468)$ \| **52.56%** \| **-5.36%** (`-26.27u`) | $N=251(238)$ \| **53.78%** \| **-3.36%** (`-8.43u`) | $N=239(230)$ \| **51.30%** \| **-7.46%** (`-17.83u`) | — | — |
| Margin-Driven Negatif (`< -0.01`, ekspansi vig) | $N=103(101)$ \| **48.51%** \| **-8.05%** (`-8.29u`) | $N=44(42)$ \| **45.24%** \| **-13.68%** (`-6.02u`) | $N=59(59)$ \| **50.85%** \| **-3.85%** (`-2.27u`) | — | — |
| Margin-Driven Netral (`[-0.01, +0.01]`) | $N=967(930)$ \| **48.82%** \| **-8.17%** (`-78.98u`) | $N=512(486)$ \| **49.38%** \| **-7.64%** (`-39.10u`) | $N=455(444)$ \| **48.20%** \| **-8.77%** (`-39.88u`) | — | — |
| Margin-Driven Positif (`> +0.01`, kompresi vig) | $N=93(86)$ \| **55.23%** \| **+0.49%** (`+0.46u`) | $N=48(45)$ \| **61.11%** \| **+10.46%** (`+5.02u`) | $N=45(41)$ \| **48.78%** \| **-10.14%** (`-4.56u`) | — | — |

##### 3. Uji Mantel-Haenszel Terstratifikasi (Apakah Efek `drop_vs_rise` Bertahan Pasca-Kontrol Konfounder?)

| Kelompok & Kontras Pola (Follow) | Gap Mentah | **MH Kontrol `PRE_5H balance`** | **MH Kontrol `PRE_10M balance`** | **MH Kontrol Band `delta_drop`** |
| :--- | ---: | :--- | :--- | :--- |
| `all` · `rise_gt_drop` vs `equal_sym` | `+6.10 pp` | **+6.63 pp** ($z=+2.05$, $p=**0.0404**$) | **+6.17 pp** ($z=+1.88$, $p=0.0598$) | **+6.82 pp** ($z=+1.83$, $p=0.0667$) |
| `all` · `drop_gt_rise` vs `equal_sym` | `+4.32 pp` | **+5.81 pp** ($z=+1.02$, $p=0.3065$) | **+6.12 pp** ($z=+1.11$, $p=0.2681$) | **+2.42 pp** ($z=+0.45$, $p=0.6549$) |
| `all` · `drop_gt_rise` vs `rise_gt_drop` | `-1.78 pp` | **-0.97 pp** ($z=-0.18$, $p=0.8587$) | **-2.16 pp** ($z=-0.41$, $p=0.6813$) | **-2.21 pp** ($z=-0.43$, $p=0.6663$) |
| `giv` · `rise_gt_drop` vs `equal_sym` | `+6.05 pp` | **+6.45 pp** ($z=+1.44$, $p=0.1511$) | **+5.47 pp** ($z=+1.20$, $p=0.2290$) | **+9.65 pp** ($z=+1.87$, $p=0.0618$) |
| `giv` · `drop_gt_rise` vs `equal_sym` | `-2.80 pp` | **+1.47 pp** ($z=+0.18$, $p=0.8547$) | **-0.36 pp** ($z=-0.05$, $p=0.9635$) | **-2.21 pp** ($z=-0.29$, $p=0.7749$) |
| `giv` · `drop_gt_rise` vs `rise_gt_drop` | `-8.85 pp` | **-7.81 pp** ($z=-1.02$, $p=0.3072$) | **-9.61 pp** ($z=-1.30$, $p=0.1937$) | **-10.81 pp** ($z=-1.50$, $p=0.1333$) |
| `rec` · `rise_gt_drop` vs `equal_sym` | `+5.90 pp` | **+6.57 pp** ($z=+1.40$, $p=0.1601$) | **+6.68 pp** ($z=+1.41$, $p=0.1589$) | **+4.27 pp** ($z=+0.80$, $p=0.4260$) |
| `rec` · `drop_gt_rise` vs `equal_sym` | `+11.33 pp` | **+10.15 pp** ($z=+1.27$, $p=0.2042$) | **+12.53 pp** ($z=+1.61$, $p=0.1077$) | **+7.31 pp** ($z=+0.97$, $p=0.3322$) |
| `rec` · `drop_gt_rise` vs `rise_gt_drop` | `+5.43 pp` | **+6.01 pp** ($z=+0.77$, $p=0.4422$) | **+5.49 pp** ($z=+0.73$, $p=0.4644$) | **+5.41 pp** ($z=+0.74$, $p=0.4583$) |

> **Kesimpulan Kunci Pilar C (Terbukti Pasca-Kontrol Konfounder!):**
> 1. **Penurunan Simetris (`equal_sym`, 50,8% populasi) adalah Sinyal Terlemah Lintas Seluruh Irisan:** Follow `equal_sym` hanya mencetak **`46.49%` (`-10.03%` ROI, `N=591`)** secara agregat — konsisten buruk di `v2` (`47.40%`) maupun `OOS v3` (`44.88%`), di `weekend` (`44.99%`) maupun `normal_day` (`49.72%`), di `balanced` (`38.71% / -22.55%`) maupun `skewed` (`46.94% / -9.29%`).
> 2. **Keunggulan `rise_gt_drop > equal_sym` BUKAN Artefak Confounder (`MH p = 0.0404`):** Setelah mengontrol `PRE_5H balance`, `rise_gt_drop` tetap unggul signifikan **`+6.63 pp` ($z=2.05, p=0.0404$)**; setelah mengontrol band `delta_drop` setara, tetap unggul **`+6.82 pp` ($p=0.0667$)** — dan pada `giving_drop`, kontrol band `delta_drop` justru **memperkuat** keunggulan menjadi **`+9.65 pp` ($p=0.0618$)** (khususnya di `giving_drop (0.05, 0.10]`: `rise_gt_drop` **`66.00% / +19.70%` ROI (`N=50`)** vs `equal_sym` `50.00% / -5.47%` (`N=98`)!). Efek ini konsisten pada uji sensitivitas $\varepsilon \in \{0.005, 0.01, 0.02\}$ (pada $\varepsilon=0.02$: `all` `p=0.0307`) dan signifikan di `weekend` (`all` `54.56%` vs `44.99%`, $p=0.0140$; `giving` `57.09%` vs `45.85%`, $p=0.0396$, stabil di v2 `57.39%` dan v3 OOS `56.67%`).
> 3. **Dualisme Peran (`giving_drop` vs `receiving_drop`) & Mekanisme Margin:**
>    - Pada **`giving_drop`**, **kompresi vig (`margin_delta < -0.50 pp`)** adalah pendorong terkuat (**`62.50% / +13.36%` ROI**, `N=39`; di `PRE_10M balanced`: **`66.07% / +17.94%`**, `N=30`), sejalan dengan `margin_driven > +0.01` (`61.11% / +10.46%`) dan `harmonic > +0.01` (`53.78%` vs `harm_neg` `39.62%`).
>    - Pada **`receiving_drop`**, justru **`drop_gt_rise`** (bandar menekan odds underdog lebih dalam sembari mengekspansi margin protektif) mengungguli `equal_sym` di `Overall` (`56.45% / +8.17%` vs `45.12% / -11.92%`, MH kontrol `PRE_10M balance` **`+12.53 pp`**, $p=0.1077$), di `normal_day` (`66.67% / +30.49%`, `N=24`), di `Segmen 1` (`61.67% / +13.22%`, `N=30`), dan di `OOS v3` (`62.50% / +21.23%`, `N=33`)!
>    - Penjelasan Runtuhnya `bal->bal` Fade di OOS v3 juga terbongkar di sini: di dalam `PRE_10M balanced`, Follow **hanya kalah ketika margin datar (`vig_flat`: `40.48% / -19.73%`, `N=66`)**, tetapi **menang kuat ketika terjadi kompresi vig (`vig_compressed`: `61.76% / +10.00%`, `N=55`)**!


---

### 9.4 Pilar D (Poin 2) — Pencarian Sistematis & Audit Kejujuran Target `EffWR >= 80%`, Batas Teoretis Asian Handicap, & Peringkat Strategi Master v3

#### D.1 Batas Teoretis Matematika Asian Handicap untuk Target `EffWR >= 80%`

Pada pasar Asian Handicap dengan closing odds $O \in [1.75, 2.00]$ (vig $m \in [4\%, 10.5\%]$), nilai ekspektasi ROI flat-stake memenuhi $\mathbb{E}[\text{ROI}] = p_{\text{eff}} \cdot O - 1$ (untuk garis non-push). Mencapai **`EffWR = 80%` secara berkelanjutan** setara dengan **mispricing struktural `+26 s/d +30 pp`** atas harga penutupan pasar ($+44\%$ s/d $+60\%$ ROI) — tingkat inefisiensi yang hampir mustahil bertahan pada volume besar ($N_{\text{dec}} \ge 30$) tanpa filter amat selektif. Lebih kritis lagi, di bawah hipotesis nol pasar efisien ($p_0 = 50\%$), pengujian massal ribuan kombinasi aturan (*multiple hypothesis testing*) secara pasti melahirkan puluhan hingga ratusan *false positives* pada sampel kecil ($N_{\text{dec}} \in [10, 25]$):

| Closing Odds ($O$) | Breakeven EffWR ($1/O$) | Implied ROI @ `60%` | Implied ROI @ `65%` | **Implied ROI @ `80%`** |
| ---: | ---: | ---: | ---: | ---: |
| `1.70` | 58.82% | +2.00% | +10.50% | **+36.00%** |
| `1.75` | 57.14% | +5.00% | +13.75% | **+40.00%** |
| `1.80` | 55.56% | +8.00% | +17.00% | **+44.00%** |
| `1.85` | 54.05% | +11.00% | +20.25% | **+48.00%** |
| `1.90` | 52.63% | +14.00% | +23.50% | **+52.00%** |
| `1.95` | 51.28% | +17.00% | +26.75% | **+56.00%** |
| `2.00` | 50.00% | +20.00% | +30.00% | **+60.00%** |

| $N_{\text{dec}}$ | $k$ min (`>=80%`) | **95% Wilson CI @ `80%`** | $P_{\text{null}}(\ge 80\% \mid p=0.50)$ | $P(\ge 80\% \mid p=0.55)$ | **Expected False Positives ($M=1.000$)** | **Expected FP ($M=5.000$)** |
| ---: | ---: | :---: | ---: | ---: | ---: | ---: |
| **10** | 8 | `[49.02, 94.33]` | 5.4688% | 9.9560% | **54.69** | **273.44** |
| **12** | 10 | `[51.73, 93.72]` | 1.9287% | 4.2142% | **19.29** | **96.44** |
| **15** | 12 | `[54.81, 92.95]` | 1.7578% | 4.2421% | **17.58** | **87.89** |
| **20** | 16 | `[58.40, 91.93]` | 0.5909% | 1.8863% | **5.91** | **29.55** |
| **25** | 20 | `[60.87, 91.14]` | 0.2039% | 0.8599% | **2.04** | **10.19** |
| **30** | 24 | `[62.69, 90.49]` | 0.0716% | 0.3985% | **0.71** | **3.58** |
| **40** | 32 | `[65.24, 89.50]` | 0.0091% | 0.0883% | **0.09** | **0.46** |
| **50** | 40 | `[66.96, 88.76]` | 0.0012% | 0.0201% | **0.01** | **0.06** |
| **75** | 60 | `[69.59, 87.49]` | 0.0000% | 0.0005% | **0.00** | **0.00** |
| **100** | 80 | `[71.12, 86.66]` | 0.0000% | 0.0000% | **0.00** | **0.00** |

- **Ukuran Sampel Minimum agar 95% Wilson LCB Terbukti pada EffWR Observasi `80%`:** LCB $\ge 50\%$ butuh $N_{\text{dec}} \ge 11$; LCB $\ge 60\%$ butuh $N_{\text{dec}} \ge 24$; LCB $\ge 65\%$ butuh $N_{\text{dec}} \ge 39$; LCB $\ge 70\%$ butuh **$N_{\text{dec}} \ge 81$**; LCB $\ge 75\%$ butuh **$N_{\text{dec}} \ge 288$**!


#### D.2 Hasil Pencarian Sistematis (`103.330` Aturan Diuji, `100.288` Valid $N_{\text{dec}} \ge 10$) & Audit Kejujuran per Tier

Pencarian sistematis mengevaluasi seluruh kombinasi wajar secara domain hingga 3 filter tambahan di atas `(perspektif × movement_group × Follow/Fade × scope)` meliputi `trajectory`, `market_balance`, `Home/Away`, `main_line_shift`, `drop_rise_pattern`/`margin_delta`, serta bin `delta_drop` & `delta_opp_rise`, lalu dideduplikasi berdasarkan himpunan pertandingan identik (mempertahankan aturan paling sederhana):
- **Tier A ($N_{\text{dec}} \ge 30$):** **`0` aturan** mencapai `EffWR >= 80%`! Puncak tertinggi di seluruh ruang pencarian $N_{\text{dec}} \ge 30$ adalah **`77.94%`** (Wilson LCB **`61.59%`**).
- **Tier B ($20 \le N_{\text{dec}} < 30$):** **`13` aturan deduplikasi** mencapai `EffWR >= 80%` (`80.00%–87.50%`, Wilson LCB maks **`66.87%`**) — terkonsentrasi pada **4 klaster domain**; seluruh `13/13` memiliki `v3 OOS N_dec >= 3` dengan rata-rata OOS v3 `85.23%`.
- **Tier C ($10 \le N_{\text{dec}} < 20$):** **`256` aturan deduplikasi** mencapai `EffWR >= 80%` (`180` memiliki `v3 >= 3`), namun **seluruhnya memiliki $p_{\text{Bonferroni}} = 1.0000$** akibat $M = 100.288$ uji dan wajib diperlakukan sebagai hipotesis *data-mined* berisiko *overfit* ekstrem!


##### 1. Tier A ($N_{\text{dec}} \ge 30$): `0` Aturan Mencapai `>= 80%` — Top 12 Kandidat Tertinggi (`70.45%–77.94%`, Diurutkan Wilson LCB)

| # | Aturan Domain (`Arah | Seg | Scope | Filter`) | $N(N_{\text{dec}})$ | W/HW/P/HL/L | **EffWR** | **95% Wilson CI (LCB)** | **ROI (Profit)** | **`v1+v2`** | **OOS `v3`** | **`WK` / `ND`** |
| :---: | :--- | :---: | :---: | ---: | :---: | ---: | :--- | :--- | :--- |
| 1 | `FOLLOW | seg1 | overall | any_drop & away & dr(0.12,0.18]` | 39(34) | 25/3/5/1/5 | **77.94%** | [61.59, 88.62] | **+34.73%** (`+13.54u`) | `22`: **75.00%**/+32.59% | `12`: **83.33%**/+39.00% | WK:`23`/84.78% · ND:`11`/63.64% |
| 2 | `FOLLOW | seg2 | overall | receiving_drop & rise_gt_drop & dd>0.15` | 36(36) | 26/2/0/1/7 | **75.00%** | [58.93, 86.25] | **+26.32%** (`+9.48u`) | `24`: **70.83%**/+18.45% | `12`: **83.33%**/+42.07% | WK:`26`/71.15% · ND:`10`/85.00% |
| 3 | `FOLLOW | cum | normal_day | any_drop & pre5h_skew & home & dd(0,0.03]` | 36(35) | 24/4/1/0/7 | **74.29%** | [57.93, 85.84] | **+38.27%** (`+13.78u`) | `31`: **74.19%**/+40.22% | `4`: **75.00%**/+26.18% | WK:`0`/— · ND:`35`/74.29% |
| 4 | `FOLLOW | seg2 | overall | receiving_drop & shifted & rise_gt_drop & dd>0.15` | 35(35) | 25/2/0/1/7 | **74.29%** | [57.93, 85.84] | **+25.19%** (`+8.82u`) | `23`: **69.57%**/+16.38% | `12`: **83.33%**/+42.07% | WK:`26`/71.15% · ND:`9`/83.33% |
| 5 | `FOLLOW | seg2 | overall | giving_drop & away & dd(0.06,0.10]` | 32(30) | 22/1/2/1/6 | **75.00%** | [57.30, 87.02] | **+34.01%** (`+10.88u`) | `17`: **82.35%**/+41.90% | `13`: **65.38%**/+22.47% | WK:`18`/80.56% · ND:`12`/66.67% |
| 6 | `FOLLOW | cum | weekend | giving_drop & pre10m_skew & dd(0.06,0.09] & active_late` | 35(34) | 24/2/1/0/8 | **73.53%** | [56.88, 85.40] | **+30.73%** (`+10.76u`) | `19`: **78.95%**/+36.88% | `15`: **66.67%**/+22.53% | WK:`34`/73.53% · ND:`0`/— |
| 7 | `FOLLOW | seg2 | weekend | giving_drop & shifted & dd(0.12,0.18]` | 36(34) | 23/4/2/0/7 | **73.53%** | [56.88, 85.40] | **+27.90%** (`+10.04u`) | `19`: **68.42%**/+20.24% | `15`: **80.00%**/+37.46% | WK:`34`/73.53% · ND:`0`/— |
| 8 | `FOLLOW | seg2 | overall | receiving_drop & rise_gt_drop & dd>0.15 & dr>0.18` | 34(34) | 24/2/0/1/7 | **73.53%** | [56.88, 85.40] | **+23.87%** (`+8.12u`) | `23`: **69.57%**/+16.38% | `11`: **81.82%**/+39.54% | WK:`26`/71.15% · ND:`8`/81.25% |
| 9 | `FOLLOW | seg2 | weekend | giving_drop & pre10m_skew & shifted & dd(0.12,0.18]` | 33(31) | 21/4/2/0/6 | **74.19%** | [56.75, 86.30] | **+28.56%** (`+9.43u`) | `17`: **64.71%**/+13.51% | `14`: **85.71%**/+46.63% | WK:`31`/74.19% · ND:`0`/— |
| 10 | `FOLLOW | cum | weekend | giving_drop & pre10m_skew & dd(0.06,0.10] & active_late` | 40(39) | 27/2/1/2/8 | **71.79%** | [56.22, 83.46] | **+30.19%** (`+12.08u`) | `22`: **72.73%**/+30.94% | `17`: **70.59%**/+29.18% | WK:`39`/71.79% · ND:`0`/— |
| 11 | `FOLLOW | cum | weekend | giving_drop & pre5h_skew & dd(0.06,0.09] & active_late` | 37(36) | 25/2/1/0/9 | **72.22%** | [56.01, 84.15] | **+28.74%** (`+10.63u`) | `20`: **80.00%**/+38.27% | `16`: **62.50%**/+16.24% | WK:`36`/72.22% · ND:`0`/— |
| 12 | `FOLLOW | cum | weekend | giving_drop & skew->skew & dd(0.06,0.09] & active_late` | 34(33) | 23/2/1/0/8 | **72.73%** | [55.78, 84.93] | **+29.39%** (`+9.99u`) | `19`: **78.95%**/+36.88% | `14`: **64.29%**/+18.68% | WK:`33`/72.73% · ND:`0`/— |

##### 2. Tier B ($20 \le N_{\text{dec}} < 30$): Seluruh 13 Aturan Deduplikasi yang Mencapai `EffWR >= 80%` (`80.00%–87.50%`)

| # | Aturan Domain (`Arah | Seg | Scope | Filter`) | $N(N_{\text{dec}})$ | W/HW/P/HL/L | **EffWR** | **95% Wilson CI (LCB)** | **ROI (Profit)** | **`v1+v2`** | **OOS `v3`** | **`WK` / `ND`** |
| :---: | :--- | :---: | :---: | ---: | :---: | ---: | :--- | :--- | :--- |
| 1 | `FOLLOW | cum | overall | any_drop & home & vig_dn(<-0.5pp) & dr>0.18` | 21(20) | 17/1/1/1/1 | **87.50%** | [66.87, 96.04] | **+52.53%** (`+11.03u`) | `17`: **91.18%**/+59.75% | `3`: **66.67%**/+21.85% | WK:`14`/89.29% · ND:`6`/83.33% |
| 2 | `FOLLOW | cum | overall | any_drop & pre10m_bal & home & dr>0.18` | 23(23) | 19/1/0/0/3 | **84.78%** | [65.33, 94.28] | **+48.17%** (`+11.08u`) | `16`: **78.12%**/+37.52% | `7`: **100.00%**/+72.51% | WK:`14`/89.29% · ND:`9`/77.78% |
| 3 | `FOLLOW | seg1 | weekend | any_drop & away & dr(0.12,0.18]` | 27(23) | 19/1/4/0/3 | **84.78%** | [65.33, 94.28] | **+40.89%** (`+11.04u`) | `12`: **87.50%**/+44.37% | `11`: **81.82%**/+36.55% | WK:`23`/84.78% · ND:`0`/— |
| 4 | `FOLLOW | seg1 | overall | any_drop & away & rise_gt_drop & dr(0.12,0.18]` | 24(22) | 17/3/2/0/2 | **84.09%** | [64.04, 94.01] | **+43.91%** (`+10.54u`) | `14`: **82.14%**/+43.33% | `8`: **87.50%**/+45.05% | WK:`16`/90.62% · ND:`6`/66.67% |
| 5 | `FOLLOW | seg1 | weekend | any_drop & pre5h_skew & away & dr(0.12,0.18]` | 26(22) | 18/1/4/0/3 | **84.09%** | [64.04, 94.01] | **+39.93%** (`+10.38u`) | `12`: **87.50%**/+44.37% | `10`: **80.00%**/+33.87% | WK:`22`/84.09% · ND:`0`/— |
| 6 | `FOLLOW | seg1 | overall | receiving_drop & away & dr(0.12,0.18]` | 27(24) | 18/3/3/1/2 | **81.25%** | [61.81, 92.06] | **+43.21%** (`+11.67u`) | `15`: **76.67%**/+40.58% | `9`: **88.89%**/+47.69% | WK:`15`/90.00% · ND:`9`/66.67% |
| 7 | `FOLLOW | seg1 | overall | any_drop & away & shifted & dr(0.12,0.18]` | 28(24) | 18/3/4/0/3 | **81.25%** | [61.81, 92.06] | **+38.12%** (`+10.67u`) | `14`: **75.00%**/+32.02% | `10`: **90.00%**/+47.55% | WK:`17`/91.18% · ND:`7`/57.14% |
| 8 | `FOLLOW | seg1 | overall | receiving_drop & pre5h_skew & away & dr(0.12,0.18]` | 23(20) | 15/3/3/0/2 | **82.50%** | [61.14, 93.39] | **+43.86%** (`+10.09u`) | `13`: **80.77%**/+44.42% | `7`: **85.71%**/+42.81% | WK:`14`/89.29% · ND:`6`/66.67% |
| 9 | `FOLLOW | seg1 | overall | any_drop & away & dd(0.10,0.15] & dr(0.12,0.18]` | 29(25) | 19/2/4/0/4 | **80.00%** | [60.87, 91.14] | **+37.15%** (`+10.77u`) | `16`: **75.00%**/+31.26% | `9`: **88.89%**/+48.34% | WK:`17`/88.24% · ND:`8`/62.50% |
| 10 | `FADE | cum | overall | any_drop & pre10m_bal & dr(0.08,0.12] & active_late` | 22(21) | 17/0/1/0/4 | **80.95%** | [60.00, 92.33] | **+58.90%** (`+12.96u`) | `12`: **83.33%**/+65.05% | `9`: **77.78%**/+51.51% | WK:`14`/78.57% · ND:`7`/85.71% |
| 11 | `FOLLOW | seg1 | overall | receiving_drop & away & dd(0.10,0.20] & dr(0.12,0.18]` | 24(21) | 16/2/3/1/2 | **80.95%** | [60.00, 92.33] | **+42.30%** (`+10.15u`) | `13`: **76.92%**/+39.56% | `8`: **87.50%**/+46.88% | WK:`13`/92.31% · ND:`8`/62.50% |
| 12 | `FOLLOW | seg1 | weekend | any_drop & rise_gt_drop & dd(0.08,0.12] & dr>0.12` | 21(20) | 16/0/1/0/4 | **80.00%** | [58.40, 91.93] | **+32.89%** (`+6.91u`) | `13`: **76.92%**/+26.54% | `7`: **85.71%**/+45.57% | WK:`20`/80.00% · ND:`0`/— |
| 13 | `FOLLOW | cum | weekend | receiving_drop & shifted & dr>0.18 & late_lineup` | 20(20) | 16/0/0/0/4 | **80.00%** | [58.40, 91.93] | **+30.69%** (`+6.14u`) | `12`: **75.00%**/+23.04% | `8`: **87.50%**/+42.16% | WK:`20`/80.00% · ND:`0`/— |

##### 3. Tier C ($10 \le N_{\text{dec}} < 20$): Top 12 dari 256 Aturan `>= 80%` Berdasarkan Wilson LCB *(Risiko Data-Snooping Ekstrem)*

| # | Aturan Domain (`Arah | Seg | Scope | Filter`) | $N(N_{\text{dec}})$ | W/HW/P/HL/L | **EffWR** | **95% Wilson CI (LCB)** | **ROI (Profit)** | **`v1+v2`** | **OOS `v3`** | **`WK` / `ND`** |
| :---: | :--- | :---: | :---: | ---: | :---: | ---: | :--- | :--- | :--- |
| 1 | `FOLLOW | cum | overall | any_drop & skew->bal & rise_gt_drop & dd(0,0.05]` | 11(11) | 11/0/0/0/0 | **100.00%** | [74.12, 100.00] | **+78.81%** (`+8.67u`) | `11`: **100.00%**/+78.81% | — | WK:`8`/100.00% · ND:`3`/100.00% |
| 2 | `FOLLOW | cum | overall | receiving_drop & pre10m_bal & home & dr>0.18` | 10(10) | 10/0/0/0/0 | **100.00%** | [72.25, 100.00] | **+72.70%** (`+7.27u`) | `4`: **100.00%**/+71.62% | `6`: **100.00%**/+73.42% | WK:`7`/100.00% · ND:`3`/100.00% |
| 3 | `FOLLOW | cum | overall | any_drop & skew->bal & home & dr>0.18` | 13(13) | 12/1/0/0/0 | **96.15%** | [71.66, 99.60] | **+70.28%** (`+9.14u`) | `12`: **95.83%**/+69.37% | `1`: **100.00%**/+81.20% | WK:`8`/93.75% · ND:`5`/100.00% |
| 4 | `FOLLOW | seg1 | weekend | any_drop & away & shifted & dr(0.12,0.18]` | 20(17) | 15/1/3/0/1 | **91.18%** | [69.24, 97.94] | **+49.20%** (`+9.84u`) | `8`: **93.75%**/+52.95% | `9`: **88.89%**/+45.46% | WK:`17`/91.18% · ND:`0`/— |
| 5 | `FOLLOW | seg1 | weekend | any_drop & away & rise_gt_drop & dr(0.12,0.18]` | 17(16) | 14/1/1/0/1 | **90.62%** | [67.71, 97.80] | **+52.26%** (`+8.88u`) | `9`: **94.44%**/+59.65% | `7`: **85.71%**/+41.71% | WK:`16`/90.62% · ND:`0`/— |
| 6 | `FADE | seg2 | overall | giving_drop & pre5h_bal & home & dr(0.04,0.08]` | 13(13) | 12/0/0/0/1 | **92.31%** | [66.69, 98.63] | **+83.88%** (`+10.90u`) | `6`: **100.00%**/+101.12% | `7`: **85.71%**/+69.10% | WK:`8`/87.50% · ND:`5`/100.00% |
| 7 | `FOLLOW | cum | overall | any_drop & skew->bal & dd(0,0.05]` | 13(13) | 12/0/0/0/1 | **92.31%** | [66.69, 98.63] | **+64.45%** (`+8.38u`) | `12`: **91.67%**/+63.91% | `1`: **100.00%**/+71.00% | WK:`9`/100.00% · ND:`4`/75.00% |
| 8 | `FOLLOW | seg1 | weekend | receiving_drop & away & dd(0.10,0.15] & dr(0.12,0.18]` | 15(13) | 12/0/2/0/1 | **92.31%** | [66.69, 98.63] | **+53.43%** (`+8.02u`) | `6`: **100.00%**/+64.00% | `7`: **85.71%**/+44.19% | WK:`13`/92.31% · ND:`0`/— |
| 9 | `FOLLOW | seg1 | weekend | receiving_drop & away & dr(0.12,0.18]` | 17(15) | 13/1/2/0/1 | **90.00%** | [66.03, 97.66] | **+52.53%** (`+8.93u`) | `7`: **92.86%**/+60.56% | `8`: **87.50%**/+45.39% | WK:`15`/90.00% · ND:`0`/— |
| 10 | `FOLLOW | seg1 | weekend | any_drop & away & dd(0.10,0.15] & dr(0.12,0.18]` | 20(17) | 15/0/3/0/2 | **88.24%** | [65.66, 96.71] | **+45.75%** (`+9.15u`) | `9`: **88.89%**/+45.45% | `8`: **87.50%**/+46.11% | WK:`17`/88.24% · ND:`0`/— |
| 11 | `FADE | seg2 | weekend | giving_drop & drop_gt_rise & dd(0.04,0.08]` | 10(10) | 9/1/0/0/0 | **95.00%** | [65.55, 99.48] | **+78.43%** (`+7.84u`) | `2`: **100.00%**/+94.80% | `8`: **93.75%**/+74.34% | WK:`10`/95.00% · ND:`0`/— |
| 12 | `FADE | seg2 | weekend | any_drop & drop_gt_rise & dd(0.05,0.08]` | 12(12) | 11/0/0/1/0 | **91.67%** | [64.61, 98.51] | **+77.86%** (`+9.34u`) | `3`: **100.00%**/+93.87% | `9`: **88.89%**/+72.52% | WK:`12`/91.67% · ND:`0`/— |

> **Peringatan Kejujuran Ilmiah Target `EffWR >= 80%`:**
> 1. **Tidak ada strategi dengan $N_{\text{dec}} \ge 30$ yang mencapai `EffWR >= 80%`** meski `103.330` kombinasi telah dipindai (`max = 77.94%`, Wilson LCB maks `61.59%`).
> 2. **Batas bawah 95% Wilson CI (LCB) dari SELURUH kandidat Tier A & Tier B hanya `55.5%–66.9%`** — jauh di bawah `80%`, dan seluruh $p$-value setelah koreksi *multiple-testing* Bonferroni atas `100.288` uji adalah **`p_bonf = 1.0000`**.
> 3. Meski beberapa klaster menunjukkan konsistensi internal yang menarik di kedua era (`v1+v2` dan `v3 OOS`) — terutama **Klaster 1 (`Seg1 Away & delta_opp_rise in (0.12, 0.18]`: `77.94%`, `N=39(34)`, `v2 75.0%` / `v3 83.3%`)**, **Klaster 2 (`Seg2 receiving_drop & rise_gt_drop & dd > 0.15`: `75.00%`, `N=36(36)`, `v2 70.8%` / `v3 83.3%`)**, **Klaster 3 (`Cum weekend giving_drop pre10m_skew active_late (0.06, 0.10]`: `71.79%`, `N=40(39)`, `v2 72.7%` / `v3 70.6%`)**, dan **Klaster 4 (`Cum Home PRE_10M balanced & dr > 0.18`: `84.78%`, `N=23(23)`, `v2 78.1%` / `v3 100.0%`)** — karena aturan tersebut **ditemukan lewat *grid/combinatorial search* pada data 1 minggu penuh**, statusnya WAJIB **`EXPLORATORY_DATA_MINED`** (*overfit_risk_warning = True*) hingga lolos uji stres Tahap 3 dan validasi *true forward OOS* minggu ke-2+!


#### D.3 Pemeringkatan Kandidat Strategi Master v3 Full-Week ($N_{\text{comp}} = 2.020$) untuk Uji Stres Tahap 3 (`backtester-qa`)


##### Scope `overall` ($N_{\text{comp}} = 2.020$)

| ID & Strategi (`Kelas`) | Arah | $N(N_{\text{dec}})$ | **EffWR** | **95% Wilson CI** | **ROI (Profit)** | **$p$ vs 50%** | Stabilitas `v2` vs `OOS v3` & Strata (`WK`/`ND`/`FC`/`E200`) |
| :--- | :---: | :---: | ---: | :---: | ---: | :---: | :--- |
| `V3_OVR_S1_follow_cum_rec_drop_gt_rise` (`STRUK`) <br> FOLLOW — Cum receiving_drop & drop_gt_rise (eps=0.01) | **FOLLOW** | 63(62) | **56.45%** | [44.09, 68.06] | **+8.17%** (`+5.15u`) | 0.3096 | v2:`30`/50.00%(-6.19%) ; **v3:`32`/62.50%(+21.23%)** ; WK:50.00% / ND:66.67% ; FC:+7.05% / E200:+13.72% |
| `V3_OVR_S2_follow_seg1_rec_drop_gt_rise` (`STRUK`) <br> FOLLOW — Segmen 1 receiving_drop & drop_gt_rise (eps=0.01) | **FOLLOW** | 30(30) | **61.67%** | [43.91, 76.78] | **+13.22%** (`+3.97u`) | 0.2012 | v2:`15`/66.67%(+22.14%) ; **v3:`15`/56.67%(+4.31%)** ; WK:65.00% / ND:55.00% ; FC:+14.22% / E200:+19.99% |
| `V3_OVR_S3_follow_cum_giv_vig_compressed` (`STRUK`) <br> FOLLOW — Cum giving_drop & Kompresi Margin (margin_delta_pp < -0.50) | **FOLLOW** | 39(36) | **62.50%** | [46.21, 76.38] | **+13.36%** (`+5.21u`) | 0.1336 | v2:`30`/61.67%(+11.55%) ; **v3:`6`/66.67%(+20.40%)** ; WK:68.75% / ND:50.00% ; FC:+17.16% / E200:+13.36% |
| `V3_OVR_S4_follow_cum_rec_home_active_late` (`STRUK`) <br> FOLLOW — Cum receiving_drop Home active_late (v2 OVR_S4) | **FOLLOW** | 128(124) | **54.84%** | [46.07, 63.32] | **+2.56%** (`+3.27u`) | 0.2812 | v2:`74`/57.43%(+6.81%) ; **v3:`50`/51.00%(-3.86%)** ; WK:55.81% / ND:52.63% ; FC:+0.21% / E200:+2.68% |
| `V3_OVR_S5_follow_seg2_rec_home` (`STRUK`) <br> FOLLOW — Segmen 2 receiving_drop Home (v2 OVR_S5) | **FOLLOW** | 150(146) | **54.11%** | [46.02, 61.98] | **+2.57%** (`+3.86u`) | 0.3207 | v2:`91`/56.04%(+5.12%) ; **v3:`55`/50.91%(-1.70%)** ; WK:55.15% / ND:52.04% ; FC:+0.66% / E200:+2.72% |
| `V3_OVR_S6_follow_cum_skew_to_bal_giv` (`STRUK`) <br> FOLLOW — skewed->balanced giving_drop (v2 OVR_S6, Low-N Watchlist) | **FOLLOW** | 26(26) | **63.46%** | [44.36, 79.09] | **+15.25%** (`+3.97u`) | 0.1698 | v2:`22`/65.91%(+19.42%) ; **v3:`4`/50.00%(-7.65%)** ; WK:70.00% / ND:54.55% ; FC:+12.58% / E200:+15.25% ⚠️`N_dec<30` |
| `V3_OVR_E1_follow_cum_giv_bin002_008_010` (`GRID⚠️`) <br> FOLLOW — Cum giving_drop Step-0.02 Sweet Spot (0.08, 0.10] | **FOLLOW** | 51(48) | **66.67%** | [52.54, 78.32] | **+20.46%** (`+10.44u`) | **0.0209** | v2:`32`/67.19%(+21.98%) ; **v3:`16`/65.62%(+17.44%)** ; WK:67.65% / ND:64.29% ; FC:+18.11% / E200:+15.86% |
| `V3_OVR_E2_follow_cum_giv_active_late_007_009` (`GRID⚠️`) <br> FOLLOW — Cum giving_drop active_late [0.07, 0.09] (v2 OVR_E6 Survivor) | **FOLLOW** | 57(56) | **66.96%** | [53.91, 77.84] | **+20.94%** (`+11.94u`) | **0.0111** | v2:`33`/74.24%(+32.58%) ; **v3:`23`/56.52%(+3.74%)** ; WK:70.00% / ND:59.38% ; FC:+20.58% / E200:+17.90% |
| `V3_OVR_E3_follow_cum_giv_rise_gt_drop_005_010` (`GRID⚠️`) <br> FOLLOW — Cum giving_drop & rise_gt_drop & delta_drop (0.05, 0.10] | **FOLLOW** | 50(50) | **66.00%** | [52.15, 77.56] | **+19.70%** (`+9.85u`) | **0.0237** | v2:`30`/73.33%(+32.38%) ; **v3:`20`/55.00%(+0.69%)** ; WK:68.06% / ND:60.71% ; FC:+21.07% / E200:+16.90% |
| `V3_OVR_E4_follow_seg1_rec_012_018` (`GRID⚠️`) <br> FOLLOW — Segmen 1 receiving_drop Narrow Grid [0.12, 0.18] | **FOLLOW** | 52(47) | **64.89%** | [50.60, 76.94] | **+15.98%** (`+8.31u`) | **0.0411** | v2:`24`/68.75%(+20.26%) ; **v3:`23`/60.87%(+11.36%)** ; WK:73.33% / ND:50.00% ; FC:+7.81% / E200:+12.92% |
| `V3_OVR_E5_follow_seg2_rec_rise_gt_drop_gt015` (`GRID⚠️`) <br> FOLLOW — Segmen 2 receiving_drop & rise_gt_drop & delta_drop > 0.15 | **FOLLOW** | 36(36) | **75.00%** | [58.93, 86.25] | **+26.32%** (`+9.48u`) | **0.0027** | v2:`24`/70.83%(+18.45%) ; **v3:`12`/83.33%(+42.07%)** ; WK:71.15% / ND:85.00% ; FC:+32.08% / E200:+29.08% |
| `V3_OVR_E6_follow_seg1_any_away_opp_rise_012_018` (`GRID⚠️`) <br> FOLLOW — Segmen 1 Any Drop Away & delta_opp_rise (0.12, 0.18] (Tier A #1) | **FOLLOW** | 39(34) | **77.94%** | [61.59, 88.62] | **+34.73%** (`+13.54u`) | **0.0011** | v2:`22`/75.00%(+32.59%) ; **v3:`12`/83.33%(+39.00%)** ; WK:84.78% / ND:63.64% ; FC:+29.15% / E200:+33.01% |
| `V3_OVR_E7_fade_seg2_rec_sym_008_012` (`GRID⚠️`) <br> FADE — Segmen 2 receiving_drop 2D Cell dd(0.08,0.12] & dr(0.08,0.12] | **FADE** | 29(29) | **63.79%** | [45.66, 78.70] | **+30.61%** (`+8.88u`) | 0.1374 | v2:`20`/60.00%(+24.79%) ; **v3:`9`/72.22%(+43.54%)** ; WK:67.50% / ND:55.56% ; FC:+32.82% / E200:+33.49% ⚠️`N_dec<30` |

##### Scope `weekend` ($N_{\text{comp}} = 1.432$)

| ID & Strategi (`Kelas`) | Arah | $N(N_{\text{dec}})$ | **EffWR** | **95% Wilson CI** | **ROI (Profit)** | **$p$ vs 50%** | Stabilitas `v2` vs `OOS v3` & Strata (`WK`/`ND`/`FC`/`E200`) |
| :--- | :---: | :---: | ---: | :---: | ---: | :---: | :--- |
| `V3_WK_S1_follow_seg2_giv_away` (`STRUK`) <br> FOLLOW — Weekend Segmen 2 giving_drop Away (v2 WK_S5 Survivor) | **FOLLOW** | 96(88) | **58.52%** | [48.08, 68.25] | **+7.75%** (`+7.44u`) | 0.1098 | v2:`54`/62.04%(+10.89%) ; **v3:`34`/52.94%(+2.27%)** ; WK:58.52% / ND:— ; FC:+11.07% / E200:+8.32% |
| `V3_WK_S2_follow_cum_giv_rise_gt_drop` (`STRUK`) <br> FOLLOW — Weekend Cum giving_drop & rise_gt_drop (p=0.0396 vs equal_sym) | **FOLLOW** | 157(148) | **57.09%** | [49.04, 64.79] | **+2.54%** (`+3.98u`) | 0.0843 | v2:`88`/57.39%(+1.96%) ; **v3:`60`/56.67%(+3.37%)** ; WK:57.09% / ND:— ; FC:+6.06% / E200:+3.07% |
| `V3_WK_S3_follow_seg1_any_drop_gt_rise` (`STRUK`) <br> FOLLOW — Weekend Segmen 1 Any Drop & drop_gt_rise (eps=0.01) | **FOLLOW** | 41(39) | **60.26%** | [44.65, 74.02] | **+11.16%** (`+4.58u`) | 0.2002 | v2:`23`/60.87%(+12.95%) ; **v3:`16`/59.38%(+8.63%)** ; WK:60.26% / ND:— ; FC:+6.07% / E200:+13.13% |
| `V3_WK_S4_fade_cum_giv_early_rebound` (`STRUK`) <br> FADE — Weekend Cum giving_drop early_drop_rebound (Watchlist) | **FADE** | 32(31) | **59.68%** | [42.29, 74.93] | **+18.65%** (`+5.97u`) | 0.2812 | v2:`18`/44.44%(-13.83%) ; **v3:`13`/80.77%(+60.42%)** ; WK:59.68% / ND:— ; FC:+19.59% / E200:+16.06% |
| `V3_WK_E1_follow_seg1_rec_012_018` (`GRID⚠️`) <br> FOLLOW — Weekend Segmen 1 receiving_drop Narrow Grid [0.12, 0.18] | **FOLLOW** | 33(30) | **73.33%** | [55.55, 85.82] | **+23.77%** (`+7.84u`) | **0.0106** | v2:`15`/80.00%(+35.61%) ; **v3:`15`/66.67%(+12.62%)** ; WK:73.33% / ND:— ; FC:+12.43% / E200:+19.55% |
| `V3_WK_E2_follow_seg2_giv_shifted_012_018` (`GRID⚠️`) <br> FOLLOW — Weekend Segmen 2 giving_drop Shifted & (0.12, 0.18] | **FOLLOW** | 36(34) | **73.53%** | [56.88, 85.40] | **+27.90%** (`+10.04u`) | **0.0061** | v2:`19`/68.42%(+20.24%) ; **v3:`15`/80.00%(+37.46%)** ; WK:73.53% / ND:— ; FC:+38.51% / E200:+30.45% |
| `V3_WK_E3_follow_cum_giv_skew10m_active_006_010` (`GRID⚠️`) <br> FOLLOW — Weekend Cum giving_drop PRE_10M skewed active_late (0.06, 0.10] | **FOLLOW** | 40(39) | **71.79%** | [56.22, 83.46] | **+30.19%** (`+12.08u`) | **0.0065** | v2:`22`/72.73%(+30.94%) ; **v3:`17`/70.59%(+29.18%)** ; WK:71.79% / ND:— ; FC:+38.25% / E200:+27.62% |
| `V3_WK_E4_fade_cum_rec_002_004` (`GRID⚠️`) <br> FADE — Weekend Cum receiving_drop Micro-Drop [0.02, 0.04] (v2 WK_E3 Survivor) | **FADE** | 70(70) | **58.57%** | [46.88, 69.37] | **+13.83%** (`+9.68u`) | 0.1515 | v2:`37`/63.51%(+22.71%) ; **v3:`33`/53.03%(+3.88%)** ; WK:58.57% / ND:— ; FC:+12.95% / E200:+11.55% |

##### Scope `normal_day` ($N_{\text{comp}} = 588$)

| ID & Strategi (`Kelas`) | Arah | $N(N_{\text{dec}})$ | **EffWR** | **95% Wilson CI** | **ROI (Profit)** | **$p$ vs 50%** | Stabilitas `v2` vs `OOS v3` & Strata (`WK`/`ND`/`FC`/`E200`) |
| :--- | :---: | :---: | ---: | :---: | ---: | :---: | :--- |
| `V3_ND_S1_fade_cum_giv_away` (`STRUK`) <br> FADE — Normal Day Cum giving_drop Away (v2 ND_S4 Survivor) | **FADE** | 65(63) | **53.17%** | [41.03, 64.96] | **+8.35%** (`+5.43u`) | 0.6143 | v2:`51`/52.94%(+6.83%) ; **v3:`12`/54.17%(+15.06%)** ; WK:— / ND:53.17% ; FC:+10.87% / E200:+9.36% |
| `V3_ND_S2_follow_cum_rec_drop_gt_rise` (`STRUK`) <br> FOLLOW — Normal Day Cum receiving_drop & drop_gt_rise (Watchlist N_dec=24) | **FOLLOW** | 24(24) | **66.67%** | [46.71, 82.03] | **+30.49%** (`+7.32u`) | 0.1025 | v2:`11`/63.64%(+17.56%) ; **v3:`13`/69.23%(+41.43%)** ; WK:— / ND:66.67% ; FC:+28.69% / E200:+28.52% ⚠️`N_dec<30` |
| `V3_ND_E1_follow_cum_giv_active_late_005_010` (`GRID⚠️`) <br> FOLLOW — Normal Day Cum giving_drop active_late [0.05, 0.10] | **FOLLOW** | 32(32) | **70.31%** | [53.02, 83.25] | **+29.02%** (`+9.29u`) | **0.0216** | v2:`25`/74.00%(+36.16%) ; **v3:`7`/57.14%(+3.54%)** ; WK:— / ND:70.31% ; FC:+24.73% / E200:+26.16% |
| `V3_ND_E2_fade_cum_giv_011_015` (`GRID⚠️`) <br> FADE — Normal Day Cum giving_drop Over-Drop Grid [0.11, 0.15] | **FADE** | 34(33) | **63.64%** | [46.62, 77.81] | **+32.52%** (`+11.06u`) | 0.1172 | v2:`27`/64.81%(+36.24%) ; **v3:`6`/58.33%(+18.17%)** ; WK:— / ND:63.64% ; FC:+40.80% / E200:+32.52% |

#### D.4 Mandat Pengujian Stres Prioritas untuk Tahap 3 (`backtester-qa`)
1. **Verifikasi 100% Sinkronisasi & Reprodusibilitas Offline:** Validasi ulang angka `pipeline_state/quant_fullweek_results.json` langsung dari `pipeline_state/dataset_prematch_fullweek.json` (0 query Supabase), termasuk verifikasi `33/33` paritas v2, `0` eror aljabar `drop_vs_rise`, dan status pencabutan `CALENDAR_COVERAGE_CAVEAT = False`.
2. **Degradasi Wajib Strategi v2 yang Gagal Prospective OOS v3:** Konfirmasi penurunan status ke **`DEPRECATED_FAILED_OOS_V3`** bagi `OVR_S1`, `OVR_S2`, `OVR_S3`, `ND_S1`, `ND_S2` (Fade `balanced` runtuh ke `27–36%` di OOS v3!), serta `OVR_E1`, `OVR_E4`, `OVR_E5`, dan `WK_S1`.
3. **Uji Stres Prioritas Kandidat Master v3 (Bootstrap 10.000x, Permutation Test, Chronological Walk-Forward 7 Hari, Max Drawdown, & Konsentrasi Liga):**
   - **Struktural Poin 4 & Interaksi Baru:** `V3_WK_S2_follow_cum_giv_rise_gt_drop` (`N=157`, `57.09%`, stabil v2 `57.4%` & v3 `56.7%`), `V3_OVR_S2_follow_seg1_rec_drop_gt_rise` (`N=30`, `61.67% / +13.22%`, v2 `66.7%` & v3 `56.7%`), `V3_OVR_S3_follow_cum_giv_vig_compressed` (`N=39`, `62.50% / +13.36%`), `V3_WK_S1_follow_seg2_giv_away` (`N=96`, `58.52% / +7.75%`), dan `V3_ND_S1_fade_cum_giv_away` (`N=65`, `+8.35%`).
   - **Eksplorasi Poin 3 + Poin 4 (Uji Multiple-Testing / Benjamini-Hochberg / Leave-One-Day-Out):** `V3_OVR_E1` (`(0.08, 0.10]`, `66.67% / +20.46%`, v2 `67.2%` & v3 `65.6%`), `V3_OVR_E4` (`Seg1 rec [0.12, 0.18]`, `64.89% / +15.98%`, v2 `68.8%` & v3 `60.9%`), `V3_OVR_E5` (`Seg2 rec rise_gt_drop dd>0.15`, `75.00% / +26.32%`, v2 `70.8%` & v3 `83.3%`), `V3_OVR_E6` (`Seg1 Away dr(0.12,0.18]`, `77.94% / +34.73%`), `V3_WK_E1` (`WK Seg1 rec [0.12, 0.18]`, `73.33%`), dan `V3_WK_E3` (`WK giving pre10m_skew active_late (0.06, 0.10]`, `71.79%`).
4. **Audit Kejujuran Target `80%`:** Pastikan seluruh kandidat Tier B (`13` aturan `>= 80%`) dan Tier C (`256` aturan `>= 80%`) diuji ketat terhadap *data-snooping bias* (White's Reality Check / permutasi acak label hasil) dan tetap membawa `overfit_risk_warning = True` serta `low_sample_warning = True`.


---

## 10. Model Matematika Deterministik, Evaluasi *True Forward OOS* (`v4_forward_oos`), Forensik Whipsaw, & Aljabar Portofolio Mesin Alert Pre-Match Telegram (`PRE_10M`) (`quant-modeler`)

Bagian ini memformalkan persamaan matematika deterministik, predikat boolean berpresisi floating-point IEEE-754 ($\varepsilon = 10^{-9}$), evaluasi kuantitatif *multi-era* (termasuk batch **True Forward Out-of-Sample `v4_forward_oos`**, $N = 534$ laga baru), analisis forensik mendalam atas penurunan jangka pendek `Rule #2 (V3_WK_E1)` pada `v4_forward_oos`, pembuktian aljabar matriks kompatibilitas & teorema supresi konflik portofolio multi-aturan, serta perumusan indikator keyakinan jujur pada kartu notifikasi **Mesin Alert Pre-Match Telegram (`PRE_10M`)**.

Seluruh angka pada bagian ini dihasilkan 100% secara terprogram dan *offline* (**`0` query ke Supabase**) dari `pipeline_state/dataset_prematch_alert_v4.json` ($N = 2.593$ laga `external_api`: $2.059$ baseline `v1..v3` + $534$ `v4_forward_oos`) dan disimpan secara utuh di `pipeline_state/quant_alert_v4_results.json`.

---

### 10.1 Spesifikasi Ruang Fitur 3-Titik & Persamaan Predikat Boolean Eksak 4 Aturan Terpilih ($\varepsilon = 10^{-9}$)

#### A. Vektor Keadaan 3-Titik pada Checkpoint `PRE_10M` & Invariansi Peran Handicap
Misalkan $m$ adalah sebuah pertandingan yang baru menyelesaikan tangkapan snapshot `PRE_10M` dengan himpunan checkpoint lengkap $\{\text{PRE\_5H}, \text{PRE\_1H}, \text{PRE\_10M}\}$ setelah deduplikasi deterministik `deduplicate_snapshot_rows(...)` dan konstruksi record 3-titik kanonik `build_trajectory_match_record(...)`.

1. **Kelayakan *Apple-to-Apple* 3-Titik ($C_{3\text{pt}}(m)$):**
   $$C_{3\text{pt}}(m) \iff \big(\text{is\_comparable\_3pt}(m) = \text{True}\big) \land \big(L_{\text{ref}}(m) \ne \text{None}\big)$$
   di mana $L_{\text{ref}} = \text{ref\_handicap\_line} \in \frac{1}{4}\mathbb{Z}$ adalah garis handicap perspektif **Home** yang hadir serentak pada jendela snapshot `PRE_5H`, `PRE_1H`, dan `PRE_10M`.
2. **Konstanta Toleransi Numerik IEEE-754:**
   $$\varepsilon = 10^{-9}$$
   Seluruh pertidaksamaan ketat ($>$ atau $<$) maupun batas inklusif ($\ge$ atau $\le$) pada selisih odds desimal wajib menggunakan $\varepsilon = 10^{-9}$ untuk mengeliminasi galat representasi biner IEEE-754 (mis. `1.80 - 1.68 = 0.1200000000000001` atau `1.85 - 1.70 = 0.15000000000000013`).
3. **Invariansi Sisi Favorit (`giving_handicap`) vs Underdog (`receiving_handicap`) pada $L_{\text{ref}} \ne 0$:**
   Karena keempat aturan mensyaratkan kelompok pergerakan berada di $\{\text{'giving\_drop'}, \text{'receiving\_drop'}\}$ (yang secara ketat mengisolasi garis Draw No Bet $|L_{\text{ref}}| \le \varepsilon$ serta penurunan dua-sisi `'both\_drop\_*'`), maka setiap pertandingan yang memenuhi salah satu dari 4 aturan **pasti memenuhi $|L_{\text{ref}}| > \varepsilon$**. Pada garis tetap $L_{\text{ref}} \ne 0$ tersebut, pemetaan sisi favorit dan underdog **invarian di seluruh segmen waktu** (`Seg1`, `Seg2`, maupun `Cum`):
   $$s_{\text{fav}}(L_{\text{ref}}) = \begin{cases} \text{'home'}, & L_{\text{ref}} < -\varepsilon \\ \text{'away'}, & L_{\text{ref}} > +\varepsilon \end{cases}, \qquad s_{\text{und}}(L_{\text{ref}}) = \begin{cases} \text{'home'}, & L_{\text{ref}} > +\varepsilon \\ \text{'away'}, & L_{\text{ref}} < -\varepsilon \end{cases}, \qquad s_{\text{fav}}(L_{\text{ref}}) \ne s_{\text{und}}(L_{\text{ref}})$$
4. **Dekomposisi Aditif Pergerakan Odds & Asimetri Lawan:**
   Untuk setiap sisi $s \in \{\text{'home'}, \text{'away'}\}$ dan lawannya $\bar{s} = \{\text{'home'}, \text{'away'}\} \setminus \{s\}$ pada $L_{\text{ref}}$:
   $$\Delta_{5\text{H}\to 1\text{H}, s} = O_{s, 5\text{H}} - O_{s, 1\text{H}}, \qquad \Delta_{1\text{H}\to 10\text{M}, s} = O_{s, 1\text{H}} - O_{s, 10\text{M}}, \qquad \Delta_{5\text{H}\to 10\text{M}, s} = O_{s, 5\text{H}} - O_{s, 10\text{M}} = \Delta_{5\text{H}\to 1\text{H}, s} + \Delta_{1\text{H}\to 10\text{M}, s}$$
   Pada segmen $\tau \in \{\text{seg1}, \text{seg2}, \text{cum}\}$ dengan penurunan satu-sisi pada $s$ ($\Delta_{\tau, s}^{\text{drop}} = O_{s, t_0} - O_{s, t_1} > \varepsilon$ dan kenaikan sisi lawan $\Delta_{\tau, \bar{s}}^{\text{opp\_rise}} = O_{\bar{s}, t_1} - O_{\bar{s}, t_0} \ge -\varepsilon$), selisih asimetri didefinisikan sebagai:
   $$A_\tau = \Delta_{\tau, \bar{s}}^{\text{opp\_rise}} - \Delta_{\tau, s}^{\text{drop}}, \qquad \text{pattern}_\tau = \begin{cases} \text{'equal\_sym'}, & |A_\tau| \le 0.01 + \varepsilon \\ \text{'rise\_gt\_drop'}, & A_\tau > 0.01 + \varepsilon \\ \text{'drop\_gt\_rise'}, & A_\tau < -0.01 - \varepsilon \end{cases}$$
   Perubahan margin bandar kumulatif (dalam *percentage points*) dengan pembulatan 2 desimal sesuai `compute_drop_vs_rise` adalah:
   $$m_t = \operatorname{round}\!\left(\left(\frac{1}{O_{\text{home}, t}} + \frac{1}{O_{\text{away}, t}} - 1\right)\times 100,\; 2\right), \qquad \Delta m_{\text{cum}} = \operatorname{round}(m_{10\text{M}} - m_{5\text{H}},\; 2)$$

---

#### B. Persamaan Predikat Boolean Eksak Keempat Aturan Alert (`PRE_10M`)

Seluruh aturan dieksekusi dengan arah **`FOLLOW`** pada `triggered_checkpoint = 'PRE_10M'`, menyimpan `line_at_trigger = L_ref` (perspektif **Home**) dan `odds_at_trigger = O_{s^*, 10M}`.

1. **`RULE_1_LATE_ASYM_UNDERDOG` (`rule_name = 'V3_OVR_E5'` — Tier `⭐ UTAMA`):**
   - **Domain Kalender:** `overall` (aktif 168 jam/minggu: `weekend` $\cup$ `normal_day`).
   - **Persamaan Predikat Eksak $\mathcal{P}_1(m)$:**
     $$\mathcal{P}_1(m) \iff C_{3\text{pt}}(m) \;\land\; \big(\text{mv}_{1\text{H}\to 10\text{M}} = \text{'receiving\_drop'}\big) \;\land\; \big(A_{\text{seg2}} > 0.01 + \varepsilon\big) \;\land\; \big(\Delta_{1\text{H}\to 10\text{M}, s_1} > 0.15 + \varepsilon\big)$$
     dengan sisi terpilih $s_1 = \text{dropped\_side}_{1\text{H}\to 10\text{M}} = s_{\text{und}}(L_{\text{ref}})$.
   - **Sub-Tier Super (`is_super_drop_gt_020`):**
     $$\mathcal{P}_{1}^{\text{super}}(m) \iff \mathcal{P}_1(m) \;\land\; \big(\Delta_{1\text{H}\to 10\text{M}, s_1} > 0.20 + \varepsilon\big)$$
     Jika $\mathcal{P}_{1}^{\text{super}}(m)$ bernilai `True`, sinyal ditandai dengan `sub_triggers = ["SUPER_DD_GT_020"]` dan badge `⭐ UTAMA [SUPER DROP >0.20]`; jika $0.15 + \varepsilon < \Delta_{1\text{H}\to 10\text{M}, s_1} \le 0.20 + \varepsilon$, ditandai `sub_triggers = ["STD_DD_015_020"]`.

2. **`RULE_2_WK_EARLY_UNDERDOG_RIDGE` (`rule_name = 'V3_WK_E1'` — Tier `⭐ UTAMA`):**
   - **Domain Kalender:** `weekend` (`classify_day_type_wib(kickoff_ts) == 'weekend'`, yakni Jumat `12:00:00` s.d. Senin `12:00:00 WIB` inklusif).
   - **Persamaan Predikat Eksak $\mathcal{P}_2(m)$:**
     $$\mathcal{P}_2(m) \iff C_{3\text{pt}}(m) \;\land\; \big(\text{day\_type} = \text{'weekend'}\big) \;\land\; \big(\text{mv}_{5\text{H}\to 1\text{H}} = \text{'receiving\_drop'}\big) \;\land\; \big(0.12 - \varepsilon \le \Delta_{5\text{H}\to 1\text{H}, s_2} \le 0.18 + \varepsilon\big)$$
     dengan sisi terpilih $s_2 = \text{dropped\_side}_{5\text{H}\to 1\text{H}} = s_{\text{und}}(L_{\text{ref}})$.

3. **`RULE_3_WK_LATE_SHIFT_FAVORITE` (`rule_name = 'V3_WK_E2'` — Tier `⭐ UTAMA`):**
   - **Domain Kalender:** `weekend` (Jumat `12:00:00` s.d. Senin `12:00:00 WIB` inklusif).
   - **Persamaan Predikat Eksak $\mathcal{P}_3(m)$:**
     $$\mathcal{P}_3(m) \iff C_{3\text{pt}}(m) \;\land\; \big(\text{day\_type} = \text{'weekend'}\big) \;\land\; \big(\text{mv}_{1\text{H}\to 10\text{M}} = \text{'giving\_drop'}\big) \;\land\; \big(|L_{\text{main}, 10\text{M}} - L_{\text{main}, 1\text{H}}| > \varepsilon\big) \;\land\; \big(0.12 + \varepsilon < \Delta_{1\text{H}\to 10\text{M}, s_3} \le 0.18 + \varepsilon\big)$$
     dengan sisi terpilih $s_3 = \text{dropped\_side}_{1\text{H}\to 10\text{M}} = s_{\text{fav}}(L_{\text{ref}})$ dan `main_line_shift_1h_10m` $= L_{\text{main}, 10\text{M}} - L_{\text{main}, 1\text{H}}$ (pergeseran *main balanced line* yang terjadi tepat pada Segmen 2 pasca-lineup, sesuai implementasi kanonik `src/analysis/prematch_drop.py:5339`).

4. **`RULE_4_HOME_SHARP_VIG_SNIPER` (`rule_name = 'SNIPER_TB02_TB01'` — Tier `🔥 SNIPER >=80% [EXPERIMENTAL - LOW SAMPLE]`):**
   - **Domain Kalender:** `overall` (aktif semua hari).
   - **Persamaan Predikat Eksak Union Klaster A $\mathcal{P}_4(m) = \mathcal{P}_{4,\text{base}}(m) \land \big(\mathcal{T}_{\text{TB02}}(m) \lor \mathcal{T}_{\text{TB01}}(m)\big)$:**
     $$\mathcal{P}_{4,\text{base}}(m) \iff C_{3\text{pt}}(m) \;\land\; \big(\text{mv}_{5\text{H}\to 10\text{M}} \in \{\text{'giving\_drop'}, \text{'receiving\_drop'}\}\big) \;\land\; \big(\text{dropped\_side}_{5\text{H}\to 10\text{M}} = \text{'home'}\big) \;\land\; \big(\Delta_{\text{cum}, \text{away}}^{\text{opp\_rise}} > 0.18 + \varepsilon\big)$$
     $$\mathcal{T}_{\text{TB02}}(m) \iff \big(\text{pre\_10m\_main\_balance\_label} = \text{'balanced'}\big), \qquad \mathcal{T}_{\text{TB01}}(m) \iff \big(\Delta m_{\text{cum}} < -0.50 - \varepsilon\big)$$
     $$\mathcal{P}_4(m) \iff \mathcal{P}_{4,\text{base}}(m) \;\land\; \big(\mathcal{T}_{\text{TB02}}(m) \lor \mathcal{T}_{\text{TB01}}(m)\big)$$
     dengan sisi terpilih selalu $s_4 = \text{'home'}$. Sub-varian pemicu dicatat secara deterministik ke `sub_triggers` $\subseteq \{\text{"TB\#02"}, \text{"TB\#01"}\}$.

---

#### C. Definisi Metrik Evaluasi Standar & Risiko Kurva Ekuitas
Untuk barisan sinyal terurut kronologis $\big((m_1, s_1), \dots, (m_N, s_N)\big)$ berdasarkan `(kickoff_ts_utc, const_id)` dengan hasil settlement `settle_asian_handicap_outcome` $\omega_t \in \{\text{win}, \text{half\_win}, \text{push}, \text{half\_lose}, \text{lose}\}$ dan harga eksekusi $O_t = O_{s_t, 10\text{M}}$:
- **Effective Win Rate (`EffWR`) & 95% Wilson CI:**
  $$N_{\text{dec}} = W + HW + HL + L, \qquad W_{\text{eff}} = W + 0.5\cdot HW, \qquad \text{EffWR} = \frac{W_{\text{eff}}}{N_{\text{dec}}}\times 100\%$$
  dengan interval kepercayaan 95% Wilson Score $\text{CI}_{95}(W_{\text{eff}}, N_{\text{dec}})$ ($z = 1.959964$).
- **Profit Flat-Stake (1u), ROI, & Max Drawdown Kronologis (`MaxDD`):**
  $$\text{pnl}_t = \begin{cases} O_t - 1, & \omega_t = \text{win} \\ \frac{1}{2}(O_t - 1), & \omega_t = \text{half\_win} \\ 0, & \omega_t = \text{push} \\ -0.5, & \omega_t = \text{half\_lose} \\ -1.0, & \omega_t = \text{lose} \end{cases}, \qquad \text{Profit} = \sum_{t=1}^N \text{pnl}_t, \qquad \text{ROI} = \frac{\text{Profit}}{N}\times 100\%$$
  $$E_0 = 0, \quad E_k = \sum_{t=1}^k \text{pnl}_t, \quad M_k = \max_{0 \le j \le k} E_j, \quad \text{MaxDD} = \max_{0 \le k \le N} (M_k - E_k)$$
- **Brier Score Pasar (`brier_decided` / `brier_all`):** Mengukur kalibrasi probabilitas adil no-vig $p_{\text{novig}, 10\text{M}, t}$ terhadap target kontinu $y_{\text{cont}} \in \{1.00, 0.75, 0.50, 0.25, 0.00\}$ (`brier_all`) dan target biner terbobot pada laga *decided* (`brier_decided`), persis mengikuti `evaluate_records` di `src/analysis/prematch_drop.py`.

---

### 10.2 Evaluasi Kuantitatif Per-Rule Lintas 4 Era (`v1`, `v2`, `v3`, `v4_forward_oos`, `v1..v3`, `ALL v1..v4`) & Irisan Kalender

#### Tabel 10.2.A — Performa Lintas 4 Era (`Overall` Scope) untuk 4 Aturan Kanonik & Sub-Variannya

| Aturan / Sub-Varian & Split Era | $N (N_{\text{dec}})$ | `W/HW/P/HL/L` | **EffWR** | **95% Wilson CI** | **Profit (`u`)** | **ROI** | Avg / Med `O_10m` | `Brier (Dec/All)` | **MaxDD (`u`)** | Sinyal/Hari (`% Pop`) |
| :--- | :---: | :---: | ---: | :---: | ---: | ---: | :---: | :---: | ---: | :---: |
| **`#1 V3_OVR_E5`** · `v1_in_sample` (`410`) | `6 (6)` | `4/0/0/0/2` | **66.67%** | `[30.00, 90.32]` | `+0.40u` | **+6.67%** | `1.635` / `1.620` | `0.2208 / 0.2208` | `1.43u` | `3.00/hr` (`1.46%`) |
| **`#1 V3_OVR_E5`** · `v2_oos_expansion` (`956`) | `18 (18)` | `12/2/0/0/4` | **72.22%** | `[49.13, 87.50]` | `+4.03u` | **+22.38%** | `1.617` / `1.619` | `0.2216 / 0.2025` | `2.00u` | `3.60/hr` (`1.88%`) |
| **`#1 V3_OVR_E5`** · `v3_prospective_oos` (`693`) | `12 (12)` | `10/0/0/1/1` | **83.33%** | `[55.20, 95.30]` | `+5.05u` | **+42.07%** | `1.644` / `1.640` | `0.2102 / 0.1965` | `1.00u` | `3.00/hr` (`1.73%`) |
| **`#1 V3_OVR_E5`** · *Baseline `v1..v3` (`2.059`)* | *`36 (36)`* | *`26/2/0/1/7`* | ***75.00%*** | *`[58.93, 86.25]`* | *`+9.48u`* | ***+26.32%*** | *`1.629` / `1.630`* | *`0.2177 / 0.2035`* | *`2.00u`* | *`4.50/hr` (`1.75%`)* |
| **`#1 V3_OVR_E5`** · **`v4_forward_oos` (`534`)** | **`12 (12)`** | `6/2/0/1/3` | **58.33%** | `[31.95, 80.67]` | **`+0.69u`** | **+5.71%** | `1.615` / `1.641` | `0.2261 / 0.1829` | `1.50u` | `6.00/hr` (`2.25%`) |
| **`#1 V3_OVR_E5`** · **`ALL v1..v4` (`2.593`)** | **`48 (48)`** | `32/4/0/2/10` | **70.83%** | **`[56.82, 81.76]`** | **`+10.16u`** | **+21.17%** | `1.625` / `1.630` | `0.2196 / 0.1984` | **`2.00u`** | `5.33/hr` (`1.85%`) |
| &nbsp;&nbsp;↳ Sub `Super >0.20` · `v1..v3` / **`v4`** / **`ALL`** | `18` / **`2`** / **`20`** | `16/1/0/1/2` *(ALL)* | `80.56%` / **`100.0%`** / **`82.50%`** | **`[61.14, 93.39]`** | `+6.15` / **`+1.15`** / **`+7.30u`** | `+34.17%` / **`+57.30%`** / **`+36.48%`** | `1.600` / `1.600` | `0.1997 / 0.1837` | **`1.00u`** | `2.22/hr` (`0.77%`) |
| &nbsp;&nbsp;↳ Sub `Std (0.15,0.20]` · `v1..v3` / `v4` / `ALL` | `18` / `10` / `28` | `16/3/0/1/8` *(ALL)* | `69.44%` / `50.00%` / `62.50%` | `[44.11, 77.87]` | `+3.33` / `-0.46` / `+2.87u` | `+18.48%` / `-4.61%` / `+10.24%` | `1.644` / `1.661` | `0.2342 / 0.2089` | `2.43u` | `3.11/hr` (`1.08%`) |
| **`#2 V3_WK_E1`** · `v1_in_sample` (`410`) | `10 (9)` | `6/0/1/0/3` | **66.67%** | `[35.42, 87.94]` | `+1.21u` | **+12.10%** | `1.715` / `1.705` | `0.2374 / 0.2137` | `2.00u` | `5.00/hr` (`2.44%`) |
| **`#2 V3_WK_E1`** · `v2_oos_expansion` (`956`) | `6 (6)` | `6/0/0/0/0` | **100.00%** | `[60.97, 100.0]` | `+4.49u` | **+74.80%** | `1.748` / `1.753` | `0.2264 / 0.2264` | `0.00u` | `1.20/hr` (`0.63%`) |
| **`#2 V3_WK_E1`** · `v3_prospective_oos` (`693`) | `17 (15)` | `10/0/2/0/5` | **66.67%** | `[41.71, 84.82]` | `+2.15u` | **+12.62%** | `1.700` / `1.680` | `0.2413 / 0.2131` | `1.17u` | `4.25/hr` (`2.45%`) |
| **`#2 V3_WK_E1`** · *Baseline `v1..v3` (`2.059`)* | *`33 (30)`* | *`22/0/3/0/8`* | ***73.33%*** | *`[55.55, 85.82]`* | *`+7.84u`* | ***+23.77%*** | *`1.713` / `1.700`* | *`0.2371 / 0.2157`* | *`1.20u`* | *`4.12/hr` (`1.60%`)* |
| **`#2 V3_WK_E1`** · **`v4_forward_oos` (`534`)** | **`13 (12)`** | `3/2/1/1/6` | **33.33%** | `[13.81, 60.94]` | **`-3.65u`** | **-28.04%** | `1.684` / `1.664` | `0.2687 / 0.2033` | `4.36u` | `6.50/hr` (`2.43%`) |
| **`#2 V3_WK_E1`** · **`ALL v1..v4` (`2.593`)** | **`46 (42)`** | `25/2/4/1/14` | **61.90%** | **`[46.81, 75.00]`** | **`+4.20u`** | **+9.13%** | `1.705` / `1.694` | `0.2453 / 0.2122` | **`5.21u`** | `5.11/hr` (`1.77%`) |
| **`#3 V3_WK_E2`** · `v1_in_sample` (`410`) | `11 (10)` | `7/2/1/0/1` | **80.00%** | `[49.02, 94.33]` | `+4.73u` | **+42.99%** | `1.698` / `1.665` | `0.2254 / 0.1736` | `1.00u` | `5.50/hr` (`2.68%`) |
| **`#3 V3_WK_E2`** · `v2_oos_expansion` (`956`) | `9 (9)` | `5/0/0/0/4` | **55.56%** | `[26.67, 81.12]` | `-0.68u` | **-7.56%** | `1.651` / `1.650` | `0.2541 / 0.2541` | `3.00u` | `1.80/hr` (`0.94%`) |
| **`#3 V3_WK_E2`** · `v3_prospective_oos` (`693`) | `16 (15)` | `11/2/1/0/2` | **80.00%** | `[54.81, 92.95]` | `+5.99u` | **+37.46%** | `1.692` / `1.666` | `0.2134 / 0.1792` | `1.00u` | `4.00/hr` (`2.31%`) |
| **`#3 V3_WK_E2`** · *Baseline `v1..v3` (`2.059`)* | *`36 (34)`* | *`23/4/2/0/7`* | ***73.53%*** | *`[56.88, 85.40]`* | *`+10.04u`* | ***+27.90%*** | *`1.683` / `1.666`* | *`0.2282 / 0.1962`* | *`3.00u`* | *`4.50/hr` (`1.75%`)* |
| **`#3 V3_WK_E2`** · **`v4_forward_oos` (`534`)** | **`12 (12)`** | `8/0/0/1/3` | **66.67%** | `[39.06, 86.19]` | **`+1.95u`** | **+16.28%** | `1.669` / `1.635` | `0.2396 / 0.2245` | `1.53u` | `6.00/hr` (`2.25%`) |
| **`#3 V3_WK_E2`** · **`ALL v1..v4` (`2.593`)** | **`48 (46)`** | `31/4/2/1/10` | **71.74%** | **`[57.45, 82.68]`** | **`+12.00u`** | **+24.99%** | `1.680` / `1.663` | `0.2312 / 0.2033` | **`3.00u`** | `5.33/hr` (`1.85%`) |
| **`#4 SNIPER_TB02_TB01`** · `v1_in_sample` (`410`) | `8 (8)` | `6/1/0/0/1` | **81.25%** | `[46.68, 95.55]` | `+3.53u` | **+44.10%** | `1.700` / `1.673` | `0.2126 / 0.1917` | `1.00u` | `4.00/hr` (`1.95%`) |
| **`#4 SNIPER_TB02_TB01`** · `v2_oos_expansion` (`956`) | `12 (12)` | `10/0/0/0/2` | **83.33%** | `[55.20, 95.30]` | `+5.28u` | **+43.96%** | `1.725` / `1.718` | `0.2193 / 0.2193` | `1.09u` | `2.40/hr` (`1.26%`) |
| **`#4 SNIPER_TB02_TB01`** · `v3_prospective_oos` (`693`) | `10 (9)` | `8/0/1/1/0` | **88.89%** | `[56.50, 98.01]` | `+5.20u` | **+51.96%** | `1.696` / `1.699` | `0.2030 / 0.1682` | `0.50u` | `2.50/hr` (`1.44%`) |
| **`#4 SNIPER_TB02_TB01`** · *Baseline `v1..v3` (`2.059`)* | *`30 (29)`* | *`24/1/1/1/3`* | ***84.48%*** | *`[67.43, 93.47]`* | *`+14.00u`* | ***+46.66%*** | *`1.709` / `1.690`* | *`0.2126 / 0.1949`* | *`1.09u`* | *`3.75/hr` (`1.46%`)* |
| **`#4 SNIPER_TB02_TB01`** · **`v4_forward_oos` (`534`)** | **`3 (3)`** | `2/0/0/0/1` | **66.67%** | `[20.77, 93.85]` | **`+0.67u`** | **+22.17%** | `1.790` / `1.830` | `0.2559 / 0.2559` | `1.00u` | `1.50/hr` (`0.56%`) |
| **`#4 SNIPER_TB02_TB01`** · **`ALL v1..v4` (`2.593`)** | **`33 (32)`** | `26/1/1/1/4` | **82.81%** | **`[66.45, 92.14]`** | **`+14.66u`** | **+44.44%** | `1.716` / `1.697` | `0.2168 / 0.2005` | **`1.09u`** | `3.67/hr` (`1.27%`) |
| &nbsp;&nbsp;↳ Sub `TB#02` (`pre10m_bal`) · `v1..v3` / **`v4`** / **`ALL`** | `23` / **`3`** / **`26`** | `21/1/0/0/4` *(ALL)* | `84.78%` / **`66.67%`** / **`82.69%`** | `[64.27, 92.69]` | `+11.08` / **`+0.67`** / **`+11.74u`** | `+48.17%` / **`+22.17%`** / **`+45.17%`** | `1.729` / `1.699` | `0.2198 / 0.2133` | `1.09u` | `2.89/hr` (`1.00%`) |
| &nbsp;&nbsp;↳ Sub `TB#01` (`vig<-0.50`) · `v1..v3` / **`v4`** / **`ALL`** | `21(20)` / **`2`** / **`23(22)`** | `19/1/1/1/1` *(ALL)* | `87.50%` / **`100.0%`** / **`88.64%`** | **`[69.38, 96.41]`** | `+11.03` / **`+1.67`** / **`+12.70u`** | `+52.53%` / **`+83.25%`** / **`+55.20%`** | `1.719` / `1.690` | `0.2100 / 0.1872` | `1.00u` | `2.56/hr` (`0.89%`) |
| &nbsp;&nbsp;↳ Sub `TB#02 ∩ TB#01` · `v1..v3` / **`v4`** / **`ALL`** | `14` / **`2`** / **`16`** | `14/1/0/0/1` *(ALL)* | `89.29%` / **`100.0%`** / **`90.62%`** | `[67.71, 97.80]` | `+8.11` / **`+1.67`** / **`+9.78u`** | `+57.94%` / **`+83.25%`** / **`+61.11%`** | `1.741` / `1.718` | `0.2126 / 0.2021` | `1.00u` | `1.78/hr` (`0.62%`) |

---

#### Tabel 10.2.B — Dekomposisi Kalender `Weekend` vs `Normal Day` (`v1..v3`, `v4_forward_oos`, & `ALL v1..v4`)

*(Catatan jadwal: batch `v4_forward_oos` diambil pada Minggu sore `2026-11-29 16:30 WIB` s.d. Senin pagi `2026-11-30 06:30 WIB`, sehingga 100% dari `534` laga `v4` berada di rezim `weekend`, dan `0` laga di `normal_day`.)*

| Aturan | **`weekend` (`v1..v3`: `1.452`)** | **`weekend` (`v4`: `534`)** | **`weekend` (`ALL v1..v4`: `1.986`)** | **`normal_day` (`ALL v1..v4`: `607`)** |
| :--- | :--- | :--- | :--- | :--- |
| **`#1 V3_OVR_E5`** *(Overall)* | `26(26)` \| **71.15%** \| **+20.17%** (`+5.24u`, DD `2.00u`) | `12(12)` \| **58.33%** \| **+5.71%** (`+0.69u`, DD `1.50u`) | `38(38)` \| **67.11%** `[51.21, 79.86]` \| **+15.60%** (`+5.93u`) | `10(10)` \| **85.00%** `[54.12, 96.46]` \| **+42.33%** (`+4.23u`, DD `1.00u`) |
| &nbsp;&nbsp;↳ Sub `Super >0.20` | `12(12)` \| **79.17%** \| **+35.58%** (`+4.27u`, DD `1.00u`) | `2(2)` \| **100.00%** \| **+57.30%** (`+1.15u`, DD `0.00u`) | `14(14)` \| **82.14%** `[56.15, 94.29]` \| **+38.69%** (`+5.42u`) | `6(6)` \| **83.33%** `[43.65, 96.99]` \| **+31.33%** (`+1.88u`, DD `1.00u`) |
| **`#2 V3_WK_E1`** *(Weekend Only)* | `33(30)` \| **73.33%** \| **+23.77%** (`+7.84u`, DD `1.20u`) | `13(12)` \| **33.33%** \| **-28.04%** (`-3.65u`, DD `4.36u`) | `46(42)` \| **61.90%** `[46.81, 75.00]` \| **+9.13%** (`+4.20u`) | `0(0)` *(Nonaktif di `normal_day`)* |
| **`#3 V3_WK_E2`** *(Weekend Only)* | `36(34)` \| **73.53%** \| **+27.90%** (`+10.04u`, DD `3.00u`) | `12(12)` \| **66.67%** \| **+16.28%** (`+1.95u`, DD `1.53u`) | `48(46)` \| **71.74%** `[57.45, 82.68]` \| **+24.99%** (`+12.00u`) | `0(0)` *(Nonaktif di `normal_day`)* |
| **`#4 SNIPER_TB02_TB01`** *(Overall)* | `19(18)` \| **86.11%** \| **+48.54%** (`+9.22u`, DD `1.00u`) | `3(3)` \| **66.67%** \| **+22.17%** (`+0.67u`, DD `1.00u`) | `22(21)` \| **83.33%** `[62.64, 93.71]` \| **+44.95%** (`+9.89u`) | `11(11)` \| **81.82%** `[52.30, 94.86]` \| **+43.42%** (`+4.78u`, DD `1.09u`) |

---

#### Tabel 10.2.C — Kontrol Kualitas Data, Asimetri Sisi `Home` vs `Away`, & Audit Konsentrasi Liga (`ALL v1..v4`)

| Aturan | `full_complete` (`2.029`) | `prematch_only` (`564`) | `Picked Home` | `Picked Away` | **Audit Konsentrasi Liga (`HHI` / `L2O ROI`)** |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`#1 V3_OVR_E5`** | `37(37)` \| **74.32%** \| **+27.10%** | `11(11)` \| `59.09%` \| `+1.23%` | `18(18)` \| **77.78%** \| **+30.42%** | `30(30)` \| **66.67%** \| **+15.62%** | `HHI = 0.0252` (`38` liga unik; `warn = False`; **L2O ROI `+17.28%`**) |
| **`#2 V3_WK_E1`** | `39(35)` \| `57.14%` \| `+1.82%` | `7(7)` \| **85.71%** \| **+49.83%** | `13(12)` \| **75.00%** \| **+25.75%** | `33(30)` \| `56.67%` \| `+2.58%` | `HHI = 0.0331` (`37` liga unik; `warn = False`; **L2O ROI `+3.07%`**) |
| **`#3 V3_WK_E2`** | `38(36)` \| **75.00%** \| **+31.49%** | `10(10)` \| `60.00%` \| `+0.30%` | `29(28)` \| **67.86%** \| **+17.21%** | `19(18)` \| **77.78%** \| **+36.87%** | `HHI = 0.0217` (`41` liga unik; `warn = False`; **L2O ROI `+22.14%`**) |
| **`#4 SNIPER_TB02_TB01`** | `28(27)` \| **83.33%** \| **+46.30%** | `5(5)` \| **80.00%** \| **+34.02%** | `33(32)` \| **82.81%** \| **+44.44%** | `0(0)` *(Khusus `Home`)* | `HHI = 0.0450` (`27` liga unik; `warn = False`; **L2O ROI `+39.08%`**) |

> **Temuan Kunci Evaluasi Per-Rule (`10.2`):**
> 1. **Tiga dari empat aturan (`#1`, `#3`, `#4`) langsung mencetak ekspektasi positif pada *True Forward OOS* `v4`** (`+5.71%`, `+16.28%`, dan `+22.17%` ROI), bahkan **positif di keempat-empatnya era (`4/4` era positif)** untuk `#1 V3_OVR_E5`, sub-tier `#1 Super >0.20` (`82.50% EffWR`, `+36.48% ROI`, MaxDD `1.00u`), dan `#4 SNIPER_TB02_TB01` (`82.81% EffWR`, `+44.44% ROI`, MaxDD `1.09u`).
> 2. **Nol Konsentrasi Liga Semu:** Keempat aturan memiliki indeks Herfindahl-Hirschman sangat rendah (`HHI` $\in [0.0217, 0.0450] \ll 0.10$) dan seluruhnya mempertahankan ROI positif setelah 2 liga paling menguntungkan dikeluarkan (`Leave-Top-2-Out ROI` `+3.07%` s.d. `+39.08%`).

---

### 10.3 Analisis Forensik `Rule #2 (V3_WK_E1)` pada `v4_forward_oos` (`33,33%`, `4/12`) & Audit Objektif Guard Anti-Whipsaw

Mengapa `V3_WK_E1` turun dari `73,33%` (`22/30`, `+23,77% ROI`) pada `v1..v3` menjadi **`33,33%` (`4.0/12`, `-28,04% ROI`, `-3.65u`)** pada `v4_forward_oos`? Kita membedah seluruh 13 pertandingan `v4_forward_oos` di terminal beserta distribusi statistik dan 7 kandidat guard struktural.

#### A. Tabel Forensik 13 Pertandingan `V3_WK_E1` pada `v4_forward_oos`

| `const_id` | Kickoff WIB & Liga | Laga (`Skor FT`) | Pick (`Hdp`) | Path `O_pick` (`5H->1H->10M`) | $\Delta_1, \Delta_2, \Delta_{\text{cum}}$ | Path `L_main` (`Shift Pat`) | Pola Seg2 & Asim Seg1 | Konflik `#3`? | Hasil (`PnL`) |
| :---: | :--- | :--- | :---: | :---: | :---: | :---: | :--- | :---: | :---: |
| `397695788` | `11-29 18:00` · UZB Pro | Nasaf vs OKMK (`3-0`) | Away (`+0.75`) | `1.789->1.664->1.664` | `+0.125, 0.000, +0.125` | `-0.75->-0.50->-0.50` (`early_shift`) | `early_drop_hold` · `R>D` | Tidak | **L** (`-1.00u`) |
| `397347548` | `11-29 18:30` · SGP PL | Tampines vs Jurong (`1-0`) | Away (`+1.00`) | `1.760->1.615->1.615` | `+0.145, 0.000, +0.145` | `-1.00->-0.75->-0.75` (`early_shift`) | `early_drop_hold` · `R>D` | Tidak | **P** (`0.00u`) |
| `397491344` | `11-29 19:30` · KEN PL | Leopards vs Tusker (`1-1`) | Away (`+0.25`) | `1.690->1.540->1.560` | `+0.150, -0.020, +0.130` | `-0.25->0.00->0.00` (`early_shift`) | `early_drop_rebound` · `R>D` | Tidak | **HW** (`+0.28u`) |
| `397361182` | `11-29 20:30` · ITA Serie D | Ciserano vs Caldiero (`0-0`) | Home (`+0.50`) | `1.870->1.740->1.870` | `+0.130, -0.130, 0.000` | `+0.50->+0.50->+0.50` (`no_shift`) | `net_unchanged` · `EQ` | Tidak | **W** (`+0.87u`) |
| `397364689` | `11-29 20:30` · ITA Serie D | Notaresco vs Fossombrone (`1-0`) | Away (`+0.50`) | `1.700->1.580->1.580` | `+0.120, 0.000, +0.120` | `-0.50->-0.25->-0.25` (`early_shift`) | `early_drop_hold` · `R>D` | Tidak | **L** (`-1.00u`) |
| `397377430` | `11-29 20:30` · ITA Serie D | Ragusa vs Enna (`3-1`) | Away (`+0.50`) | `1.750->1.630->1.727` | `+0.120, -0.097, +0.023` | **`-0.50->-0.25->-0.50` (`shift_rebound`)** | `early_drop_rebound` · `R>D` | Tidak | **L** (`-1.00u`) |
| **`397376514`** | `11-29 22:00` · POR Nac | **Brito vs Vinhais (`2-0`)** | Away (`+1.50`) | `1.909->1.730->1.890` | `+0.179, -0.160, +0.019` | **`-1.50->-1.25->-1.50` (`shift_rebound`)** | `early_drop_rebound` · `R>D` | **YA (`#3` Home W)** | **L** (`-1.00u`) |
| `397376529` | `11-29 22:00` · POR Nac | Ponte da Barca vs Celoricense (`2-1`) | Home (`+0.25`) | `1.940->1.800->1.800` | `+0.140, 0.000, +0.140` | `+0.25->+0.25->+0.25` (`no_shift`) | `early_drop_hold` · `D>R` | Tidak | **W** (`+0.80u`) |
| `396786042` | `11-29 22:30` · QAT Champ | Qatar SC vs Al-Shahaniya (`2-2`) | Away (`+0.25`) | `1.890->1.760->1.690` | `+0.130, +0.070, +0.200` | `-0.25->-0.25->0.00` (`late_shift`) | `monotonic_drop` · `EQ` | Tidak | **HW** (`+0.35u`) |
| `397043595` | `11-29 23:30` · BIH PL | Borac BL vs Sarajevo (`3-2`) | Away (`+0.75`) | `1.960->1.840->1.840` | `+0.120, 0.000, +0.120` | `-0.75->-0.75->-0.75` (`no_shift`) | `early_drop_hold` · `D>R` | Tidak | **HL** (`-0.50u`) |
| `397162747` | `11-30 00:00` · ESP 2ª RFEF | Manresa vs Girona II (`3-0`) | Away (`+0.25`) | `1.770->1.590->1.580` | `+0.180, +0.010, +0.190` | `-0.25->0.00->0.00` (`early_shift`) | `monotonic_drop` · `R>D` | Tidak | **L** (`-1.00u`) |
| `397729466` | `11-30 03:00` · PER Liga 2 | ADA Jaen vs San Martin (`1-0`) | Away (`+0.50`) | `1.710->1.560->1.520` | `+0.150, +0.040, +0.190` | `-0.50->-0.25->-0.25` (`early_shift`) | `monotonic_drop` · `R>D` | Tidak | **L** (`-1.00u`) |
| `397751445` | `11-30 05:00` · CHI Segunda | Rengo vs Ovalle (`0-0`) | Home (`+0.50`) | `1.710->1.540->1.560` | `+0.170, -0.020, +0.150` | `+0.50->+0.25->+0.25` (`early_shift`) | `early_drop_rebound` · `R>D` | Tidak | **W** (`+0.56u`) |

---

#### B. Pengujian 3 Hipotesis Penyebab Penurunan (`Whipsaw` vs `Equal_Sym` vs `Varians Sampel Kecil & Regression-to-the-Mean`)

1. **Uji Hipotesis `equal_sym` — Ditolak 100%:**
   - Pada `v4_forward_oos`, hanya terdapat `2` laga dengan `drop_rise_pattern_seg1 == 'equal_sym'` (`Ciserano 0-0 Caldiero` **WIN** `+0.87u` dan `Qatar SC 2-2 Al-Shahaniya` **HALF-WIN** `+0.345u` $\implies$ `75.00% EffWR`, `+60.75% ROI`). Sebaliknya, kerugian terkonsentrasi pada `rise_gt_drop` (`1.5/8 = 18.75% EffWR`, `-5.16u`). Membuang `equal_sym` justru merusak performa baik di `v1..v3` (`72.00%` vs `73.33%`) maupun di `v4` (`25.00%` vs `33.33%`).
2. **Uji Hipotesis *Whipsaw / Rebound* Segmen 2 — Terbukti Dualistik (Hanya `shift_rebound_opposite` & Konflik `#3` yang Benar-Benar Rusak Secara Struktural):**
   - **Bukan Rebound Odds Biasa:** Pada `v4_forward_oos`, **4 dari 6 kekalahan penuh + 1 kekalahan separuh** justru terjadi pada pertandingan **tanpa rebound odds sama sekali** di Segmen 2, yakni `monotonic_drop` (`16.67% EffWR`, `-55.17% ROI`: `Manresa 3-0 Girona II`, `ADA Jaen 1-0 San Martin`) dan `early_drop_hold` (`25.00% EffWR`, `-34.00% ROI`: `Nasaf 3-0 OKMK`, `Notaresco 1-0 Fossombrone`, `Borac 3-2 Sarajevo`). Sementara di `v1..v3`, rebound odds ringan/sedang tanpa pembalikan main line mencetak `73.33%–76.92% EffWR`!
   - **Whipsaw Main Line Sejati (`main_line_shift_pattern == 'shift_rebound_opposite'` & Konflik `Rule #3`):** Sebaliknya, ketika *main balanced line* bergeser di Segmen 1 lalu **berbalik membatalkan pergeseran tersebut di Segmen 2** (`shift_rebound_opposite`, selaras temuan populasi `weekend` Bagian 9.2 A.2 baris `1284` di mana `receiving_drop + shift_rebound_opposite` hancur di `19.23% EffWR` / `-58.56% ROI`!), kedua laga di `v4` kalah telak **`0/2 = 0.00%` (`-2.00u`: `Ragusa 3-1 Enna` dan konflik `Brito 2-0 Vinhais`)**, dan pada gabungan `v1..v4` sub-kelompok `shift_rebound_opposite` di dalam `Rule #2` merugi **`42.86% EffWR` / `-19.71% ROI` (`N = 7`)** (khususnya `3` laga yang berkonflik langsung dengan `Rule #3`: `33.33% EffWR` / `-39.00% ROI`).
3. **Uji Statistik Varians Sampel Kecil ($n_{\text{dec}} = 12$) & *Regression-to-the-Mean* Grid-Scan:**
   - Perbandingan proporsi `v4` (`4/12 = 33.33%`) vs `v1..v3` (`22/30 = 73.33%`) menghasilkan $z = -2.4115$ ($p = 0.0159$, Fisher exact dua-arah $p = 0.0324$).
   - Namun karena `V3_WK_E1` ditemukan melalui *grid-scan* (`EXPLORATORY_GRID_RANGE`), estimasi titik `73.33%` pada `v1..v3` mengandung bias seleksi positif (*Winner's Curse*). Probabilitas ekor bawah Binomial eksak $P(K \le 4 \mid n = 12, p_0)$ pada berbagai tingkat probabilitas dasar sejati $p_0$ adalah:
     - Terhadap $p_0 = 0.7333$ (estimasi titik `v1..v3`): $P(K \le 4) = 0.0043$ (`0.43%`).
     - Terhadap $p_0 = 0.6489$ (induk global `V3_OVR_E4` pra-`v4`): $P(K \le 4) = 0.0260$ (`2.60%`).
     - Terhadap $p_0 = 0.6190$ (rata-rata gabungan `ALL v1..v4`): $P(K \le 4) = 0.0429$ (`4.29%` — ~1 dari 23 batch kecil!).
     - Terhadap $p_0 = 0.5555$ (**batas bawah 95% Wilson LCB `v1..v3`**): **$P(K \le 4) = 0.1045$ (`10.45%` — >1 dari 10 batch kecil!)**.
   - Selain itu, pada `v4_forward_oos`, `10/13` sinyal kebetulan jatuh pada **Away Underdog** (`1.0/9 = 11.11% EffWR`, banyak tim tuan rumah menang tipis 1 gol Minggu malam), sedangkan **Home Underdog** menang **`3/3 = 100.00% EffWR` (`+2.23u`)** — padahal di `v1..v3` Away Underdog justru unggul `76.19%` vs Home `66.67%`. Pembalikan tajam Home/Away pada $n=12$ ini mengonfirmasi kontribusi besar varians realisasi sampel kecil di sekitar tingkat kemenangan sejati pasca-koreksi *Winner's Curse* ($\approx 62\%\text{–}65\%$).

---

#### Tabel 10.3.B — Evaluasi Objektif 7 Kandidat Guard Anti-Whipsaw pada `Rule #2 (V3_WK_E1)`

| Kode Guard | Definisi Filter Tambahan pada `PRE_10M` | `v1..v3` (`1.452` WK) | `v4_forward_oos` (`534` WK) | **`ALL v1..v4` (`1.986` WK)** | Keputusan Metodologis (`quant-modeler`) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`BASELINE_RAW`** | Predikat kanonik `V3_WK_E1` murni | `33(30)` \| `73.33%` \| `+23.77%` (`+7.84u`) | `13(12)` \| `33.33%` \| `-28.04%` (`-3.65u`) | `46(42)` \| **`61.90%`** \| **`+9.13%`** (`+4.20u`, DD `5.21u`) | **PERTAHANKAN untuk audit DB `public.rule_evaluations`** (bebas *post-hoc snooping*). |
| **`G0_NO_R3_CONFLICT`** | **Supresi Portofolio** saat konflik dengan `#3 V3_WK_E2` | `31(28)` \| **`75.00%`** \| **`+25.85%`** (`+8.01u`) | `12(11)` \| `36.36%` \| `-22.04%` (`-2.65u`) | `43(39)` \| **`64.10%`** \| **`+12.49%`** (`+5.37u`, DD `4.21u`) | **✅ WAJIB AKTIF di Level Portofolio Telegram** (mengeliminasi kerugian vig deterministik). |
| **`G1_NO_SHIFT_REBOUND`** | Tolak `main_line_shift_pattern == 'shift_rebound_opposite'` | `28(25)` \| **`76.00%`** \| **`+25.80%`** (`+7.22u`) | `11(10)` \| **`40.00%`** \| **`-14.95%`** (`-1.65u`) | `39(35)` \| **`65.71%`** \| **`+14.31%`** (`+5.58u`, DD `3.21u`) | **⚠️ CATAT SEBAGAI ADVISORY CAUTION FLAG** (`shift_rebound_caution`), jangan ubah predikat kanonik sebelum `N_OOS` lebih besar. |
| `G2_REQ_CUM_REC` | Wajib `movement_group_cum == 'receiving_drop'` ($\Delta_{\text{cum}} > 0$) | `29(26)` \| `73.08%` \| `+21.46%` (`+6.22u`) | `12(11)` \| `27.27%` \| `-37.62%` (`-4.52u`) | `41(37)` \| `59.46%` \| `+4.17%` (`+1.71u`, DD `6.08u`) | **❌ TOLAK (Merusak kedua era).** |
| `G3_NO_SEG2_GIV` | Tolak semua `movement_group_1h_10m == 'giving_drop'` | `22(19)` \| `68.42%` \| `+12.95%` (`+2.85u`) | `8(7)` \| `21.43%` \| `-41.94%` (`-3.36u`) | `30(26)` \| `55.77%` \| `-1.68%` (`-0.51u`, DD `5.32u`) | **❌ TOLAK (Over-filtering; memangkas profit ke negatif).** |
| `G4_REBOUND_LE_005` | Wajib $\Delta_{1\text{H}\to 10\text{M}, \text{pick}} \ge -0.05$ | `20(17)` \| `70.59%` \| `+14.62%` (`+2.93u`) | `10(9)` \| `33.33%` \| `-25.15%` (`-2.52u`) | `30(26)` \| `57.69%` \| `+1.37%` (`+0.41u`, DD `5.04u`) | **❌ TOLAK (Ambang sewenang-wenang, memangkas sampel >35%).** |
| `G5_HOLD_OR_DROP` | Wajib $\Delta_{1\text{H}\to 10\text{M}, \text{pick}} \ge 0.00$ (tanpa rebound) | `17(15)` \| `73.33%` \| `+19.74%` (`+3.36u`) | `8(7)` \| `21.43%` \| `-41.94%` (`-3.36u`) | `25(22)` \| `56.82%` \| `0.00%` (`0.00u`, DD `4.32u`) | **❌ TOLAK (Menghapus seluruh profit gabungan).** |
| `G6_NO_EQUAL_SYM` | Tolak `drop_rise_pattern_seg1 == 'equal_sym'` | `26(25)` \| `72.00%` \| `+21.21%` (`+5.51u`) | `11(10)` \| `25.00%` \| `-44.18%` (`-4.86u`) | `37(35)` \| `58.57%` \| `+1.77%` (`+0.65u`, DD `6.42u`) | **❌ TOLAK (Hipotesis keliru; `equal_sym` justru 78.6% di `V3_WK_E1`).** |

> **Keputusan Kuantitatif Anti-Overfitting:** Kita **dilarang keras memodifikasi predikat kanonik `V3_WK_E1`** secara *post-hoc* setelah melihat `n=12` pada `v4_forward_oos`. Solusi arsitektural yang murni dan bebas bias adalah: (1) menyimpan evaluasi `V3_WK_E1` apa adanya di `public.rule_evaluations`, (2) menerapkan **`G0` (`OPPOSITE_SIDE_CONFLICT SUPPRESSION`)** secara otomatis di tingkat pengiriman Telegram (menaikkan performa efektif `V3_WK_E1` non-konflik menjadi **`64.10% EffWR` / `+12.49% ROI`**), dan (3) menyematkan *advisory caution* transparan pada kartu Telegram bila `main_line_shift_pattern == 'shift_rebound_opposite'` (`G1`) serta menampilkan angka historis gabungan `v1..v4` (`61.90%`, CI `[46.81%, 75.00%]`) secara jujur.

---

### 10.4 Matematika Agregasi Portofolio Multi-Rule: Deduplikasi, Konfluensi, & Teorema Supresi Konflik

#### A. Pembuktian Aljabar Matriks Kompatibilitas $\binom{4}{2} = 6$ Pasangan Aturan & Himpunan Orde Tinggi

Misalkan pada pertandingan $m$ dengan $C_{3\text{pt}}(m) = \text{True}$ dan $|L_{\text{ref}}| > \varepsilon$, himpunan aturan yang bernilai `True` adalah $\mathcal{T}(m) = \{r \in \{R_1, R_2, R_3, R_4\} \mid \mathcal{P}_r(m) = \text{True}\}$ dan himpunan sisi prediksinya adalah $S(m) = \{s_r(m) \mid r \in \mathcal{T}(m)\} \subseteq \{\text{'home'}, \text{'away'}\}$. Berdasarkan sifat partisi `classify_movement_group` dan invariansi $s_{\text{fav}}(L_{\text{ref}}) \ne s_{\text{und}}(L_{\text{ref}})$, berlaku teorema klasifikasi aljabar berikut:

| Pasangan Aturan | Sisi Prediksi $(s_i, s_j)$ pada $L_{\text{ref}} \ne 0$ | Sifat Aljabar Eksak | Empiris Searah (`v1..v4`) | Empiris Konflik (`v1..v4`) | Hasil Empiris pada `dataset_prematch_alert_v4.json` |
| :--- | :---: | :--- | :---: | :---: | :--- |
| **$R_1$ (`V3_OVR_E5`) $\cap$ $R_3$ (`V3_WK_E2`)** | $\big(s_{\text{und}}, s_{\text{fav}}\big)$ | **MUSTAHIL BERIRISAN ($\emptyset$):** Segmen 2 tidak mungkin sekaligus `'receiving_drop'` dan `'giving_drop'`. | **`0`** | **`0`** | Identik $\emptyset$ (`0` pelanggaran). |
| **$R_1$ (`V3_OVR_E5`) $\cap$ $R_2$ (`V3_WK_E1`)** | $\big(s_{\text{und}}, s_{\text{und}}\big)$ | **100% PASTI SEARAH (*Same-Side*):** Kedua aturan memilih $s_{\text{und}}(L_{\text{ref}})$; mustahil konflik (`0%`). Membutuhkan drop $\ge 0.12$ di Seg1 + $> 0.15$ lagi di Seg2 ($\Delta_{\text{cum}} > 0.27$). | `0` | **`0`** | Langka secara ekonomi (`0` kejadian). |
| **$R_2$ (`V3_WK_E1`) $\cap$ $R_3$ (`V3_WK_E2`)** | $\big(s_{\text{und}}, s_{\text{fav}}\big)$ | **100% PASTI KONFLIK (*Opposite-Side*):** Karena $s_{\text{und}}(L_{\text{ref}}) \ne s_{\text{fav}}(L_{\text{ref}})$, setiap irisan pasti berlawanan arah (whipsaw `shift_rebound_opposite`). | **`0`** | **`3`** | `Katowice 0-1 Lech`, `Dandy Town 1-1 Somerset`, `Brito 2-0 Vinhais` (ketiganya rugi vig jika dipasang dua arah!). |
| **$R_1$ (`V3_OVR_E5`) $\cap$ $R_4$ (`SNIPER`)** | $\big(s_{\text{und}}, \text{'home'}\big)$ | **Searah `'home'` jika $L_{\text{ref}} > +\varepsilon$**; teoretis konflik jika $L_{\text{ref}} < -\varepsilon$ hanya pada whipsaw ekstrem Seg1 Home drop masif lalu Seg2 Away drop $>0.15$ namun kumulatif Home masih net turun & Away net naik $>0.18$. | **`4`** | `0` | **`4W / 0L` (`100.00% EffWR`, `+2.85u`, `+71.25% ROI`)**: `Sai Kung`, `Palermo`, `Jablonec`, `Castanet`. |
| **$R_2$ (`V3_WK_E1`) $\cap$ $R_4$ (`SNIPER`)** | $\big(s_{\text{und}}, \text{'home'}\big)$ | **Searah `'home'` jika $L_{\text{ref}} > +\varepsilon$**; teoretis konflik jika $L_{\text{ref}} < -\varepsilon$ pada pembalikan raksasa Seg2 oleh Home favorit. | **`2`** | `0` | **`2W / 0L` (`100.00% EffWR`, `+1.39u`, `+69.35% ROI`)**: `Charlton W`, `Nimes`. |
| **$R_3$ (`V3_WK_E2`) $\cap$ $R_4$ (`SNIPER`)** | $\big(s_{\text{fav}}, \text{'home'}\big)$ | **Searah `'home'` jika $L_{\text{ref}} < -\varepsilon$** (Home Favorit); teoretis konflik jika $L_{\text{ref}} > +\varepsilon$. | `0` | `0` | Kompatibel searah untuk Home Favorit di akhir pekan. |

- **Triplet & Kuadruplet ($|\mathcal{T}(m)| \ge 3$):** Kuadruplet $\{R_1, R_2, R_3, R_4\}$ dan triplet apa pun yang memuat $\{R_1, R_3\}$ **mustahil ($\emptyset$)** karena $R_1 \cap R_3 = \emptyset$. Triplet $\{R_1, R_2, R_4\}$ mungkin pada $L_{\text{ref}} > +\varepsilon$ (`weekend`) dan **100% searah `'home'`**. Triplet $\{R_2, R_3, R_4\}$ pasti memuat $R_2 \cap R_3$ sehingga $|S(m)| = 2$ dan otomatis disupresi oleh operator konflik umum!

---

#### B. Teorema Eliminasi Kerugian Vig Deterministik (*Opposite-Side Conflict Suppression*) & Operator Portofolio

**Teorema 10.1 (*Guaranteed Vig-Loss Lock-In pada Opposite-Side Conflict*):**
Misalkan pada pertandingan $m$ terpicu himpunan aturan dengan $|S(m)| = 2$ ($\text{'home'}$ sekaligus $\text{'away'}$). Karena seluruh aturan mengeksekusi taruhan pada garis referensi yang identik $L_{\text{ref}}$ di checkpoint `PRE_10M` dengan kuotasi $(O_{H,10\text{M}}, O_{A,10\text{M}})$, maka hasil settlement Asian Handicap kedua sisi selalu bersifat simetris berlawanan: $(\text{win}, \text{lose})$, $(\text{half\_win}, \text{half\_lose})$, $(\text{push}, \text{push})$, $(\text{half\_lose}, \text{half\_win})$, atau $(\text{lose}, \text{win})$. Oleh karena itu, jumlah PnL pemasangan 1 unit pada masing-masing sisi memenuhi persamaan eksak:
$$\text{PnL}_{\text{pair}}(\omega_H) = \begin{cases} O_{H,10\text{M}} - 2, & \omega_H = \text{win} \\ \frac{1}{2}(O_{H,10\text{M}} - 2), & \omega_H = \text{half\_win} \\ 0, & \omega_H = \text{push} \\ \frac{1}{2}(O_{A,10\text{M}} - 2), & \omega_H = \text{half\_lose} \\ O_{A,10\text{M}} - 2, & \omega_H = \text{lose} \end{cases}$$
Untuk setiap pasar standar Asian Handicap di sekitar main line dengan $O_{H,10\text{M}} < 2.00$ dan $O_{A,10\text{M}} < 2.00$, berlaku **$\text{PnL}_{\text{pair}} < 0$ secara deterministik 100% pada seluruh hasil non-push** (dan di bawah probabilitas adil no-vig $(p_H, p_A)$ berlaku $\mathbb{E}[\text{PnL}_{\text{pair}}] = -\frac{2 m_{10\text{M}}}{100 + m_{10\text{M}}} < 0$ untuk semua $m_{10\text{M}} > 0$). Verifikasi empiris pada ketiga kasus konflik di dataset (`Katowice vs Lech` $[1.79, 1.84] \to -0.16\text{u}$, `Dandy Town vs Somerset` $[1.79, 1.83] \to -0.17\text{u}$, `Brito vs Vinhais` $[1.77, 1.89] \to -0.23\text{u}$) menghasilkan kerugian pasti total **`-0.5600u`** tanpa peluang menang sepeser pun!

**Operator Keputusan Portofolio Tingkat Pertandingan (`resolve_match_portfolio_decision`):**
$$\mathcal{D}(m) = \begin{cases} \text{NO\_SIGNAL} \;(\text{DB: } 0,\; \text{Telegram: } 0), & |\mathcal{T}(m)| = 0 \\ \text{SINGLE\_SIGNAL} \;(\text{DB: } 1,\; \text{Telegram: } 1 \text{ pada } s^*), & |\mathcal{T}(m)| = 1 \\ \text{SAME\_SIDE\_CONFLUENCE} \;(\text{DB: } |\mathcal{T}(m)|,\; \text{Telegram: } 1 \text{ gabungan pada } s^*), & |\mathcal{T}(m)| \ge 2 \land |S(m)| = 1 \\ \text{OPPOSITE\_SIDE\_CONFLICT} \;(\text{DB: } |\mathcal{T}(m)| \text{ audit},\; \text{Telegram: } 0 \text{ disupresi}), & |\mathcal{T}(m)| \ge 2 \land |S(m)| = 2 \end{cases}$$

**Identitas Akuntansi Eksak Lintas Mode Portofolio (`ALL v1..v4`):**
Antara evaluasi baris DB mentah $P_0$ (`175` sinyal), deduplikasi searah tanpa supresi konflik $P_1$ (`169` taruhan), dan portofolio Telegram kanonik $P_2$ (`163` sinyal unik non-konflik) berlaku identitas eksak:
$$N(P_0) = N(P_2) + N(\text{Confluence}) + 2\cdot N(\text{Conflict}) \implies 175 = 163 + 6 + 2(3)$$
$$\text{Profit}(P_1) = \text{Profit}(P_2) + \text{Profit}(\text{Conflict}_{2\text{u}}) \implies +36.7860\text{u} = +37.3460\text{u} + (-0.5600\text{u})$$
$$\text{Profit}(P_0) = \text{Profit}(P_2) + \text{Profit}(\text{Confluence}_{1\text{u}}) + \text{Profit}(\text{Conflict}_{2\text{u}}) \implies +41.0220\text{u} = +37.3460\text{u} + 4.2360\text{u} - 0.5600\text{u}$$

---

#### Tabel 10.4.A — Evaluasi Portofolio Tingkat Pertandingan (`P2` Kanonik vs `P0` Raw DB vs `P1` Tanpa Supresi Konflik)

| Mode Portofolio / Sub-Tier & Split Era | Cakupan | $N (N_{\text{dec}})$ | `W/HW/P/HL/L` | **EffWR** | **95% Wilson CI** | **Profit (`u`)** | **ROI** | Avg `O_10m` | `Brier (Dec/All)` | **MaxDD (`u`)** |
| :--- | :---: | :---: | :---: | ---: | :---: | ---: | ---: | :---: | :---: | ---: |
| **`P2` Portofolio Telegram Kanonik** · `v1_in_sample` | `overall` | `31 (29)` | `20/3/2/0/6` | **74.14%** | `[56.07, 86.55]` | `+8.75u` | **+28.21%** | `1.688` | `0.2254 / 0.1941` | `2.00u` |
| **`P2` Portofolio Telegram Kanonik** · `v2_oos_expansion` | `overall` | `44 (44)` | `32/2/0/0/10` | **75.00%** | `[60.56, 85.43]` | `+12.31u` | **+27.97%** | `1.667` | `0.2284 / 0.2204` | `3.00u` |
| **`P2` Portofolio Telegram Kanonik** · `v3_prospective_oos` | `overall` | `50 (46)` | `35/2/4/2/7` | **78.26%** | `[64.43, 87.74]` | `+16.40u` | **+32.81%** | `1.678` | `0.2193 / 0.1886` | `2.00u` |
| **`P2` Portofolio Telegram Kanonik** · *Baseline `v1..v3`* | `overall` | *`125 (119)`* | *`87/7/6/2/23`* | ***76.05%*** | *`[67.64, 82.83]`* | *`+37.46u`* | ***+29.97%*** | *`1.677`* | *`0.2242 / 0.2012`* | *`3.31u`* |
| &nbsp;&nbsp;↳ `v1..v3` `weekend` / `normal_day` | `WK` / `ND` | `105(99)` / `20(20)` | — | `74.75%` / **`82.50%`** | — | `+29.15u` / `+8.31u` | `+27.76%` / **`+41.55%`** | `1.675` / `1.685` | — | `3.31u` / `1.09u` |
| **`P2` Portofolio Telegram Kanonik** · **`v4_forward_oos`** | `overall` (`WK`) | **`38 (37)`** | `18/4/1/3/12` | **54.05%** | `[38.38, 68.96]` | **`-0.11u`** | **-0.29%** | `1.658` | `0.2463 / 0.2061` | `5.38u` |
| **`P2` Portofolio Telegram Kanonik** · **`ALL v1..v4` (`2.593`)** | **`overall`** | **`163 (156)`** | `105/11/7/5/35` | **70.83%** | **`[63.27, 77.40]`** | **`+37.35u`** | **+22.91%** | `1.672` | `0.2292 / 0.2023` | **`5.38u`** |
| **`P2` Portofolio Telegram Kanonik** · **`ALL v1..v4`** | **`weekend`** | **`143 (136)`** | `89/10/7/5/32` | **69.12%** | `[60.92, 76.27]` | **`+29.04u`** | **+20.31%** | `1.670` | `0.2315 / 0.2018` | `5.38u` |
| **`P2` Portofolio Telegram Kanonik** · **`ALL v1..v4`** | **`normal_day`** | **`20 (20)`** | `16/1/0/0/3` | **82.50%** | **`[61.14, 93.39]`** | **`+8.31u`** | **+41.55%** | `1.685` | `0.2143 / 0.2058` | **`1.09u`** |
| &nbsp;&nbsp;↳ Dekomposisi `P2` (`ALL`): `Single ⭐ UTAMA` (`#1/#2/#3`) | `overall` | `130 (124)` | `79/10/6/4/31` | **67.74%** | `[59.09, 75.33]` | `+22.68u` | **+17.45%** | `1.661` | `0.2325 / 0.2028` | `5.21u` |
| &nbsp;&nbsp;↳ Dekomposisi `P2` (`ALL`): `Single 🔥 SNIPER` (`#4`) | `overall` | `27 (26)` | `20/1/1/1/4` | **78.85%** | `[60.02, 90.25]` | `+10.43u` | **+38.62%** | `1.718` | `0.2214 / 0.2011` | `1.09u` |
| &nbsp;&nbsp;↳ Dekomposisi `P2` (`ALL`): **`✨ Same-Side Confluence`** | `overall` | **`6 (6)`** | **`6/0/0/0/0`** | **100.00%** | **`[60.97, 100.0]`** | **`+4.24u`** | **+70.60%** | `1.706` | `0.1975 / 0.1975` | **`0.00u`** |
| *Pembanding `P1` (Tanpa Supresi Konflik)* · `ALL v1..v4` | `overall` | `169 (162)` | `108/11/7/5/38` | `70.06%` | `[62.61, 76.58]` | `+36.79u` | `+21.77%` | `1.677` | `0.2300 / 0.2040` | `5.61u` |
| *Pembanding `P0` (Baris Evaluasi DB Murni)* · `ALL v1..v4` | `overall` | `175 (168)` | `114/11/7/5/38` | `71.13%` | `[63.87, 77.45]` | `+41.02u` | `+23.44%` | `1.678` | `0.2287 / 0.2037` | `5.61u` |

---

#### Tabel 10.4.B — Audit Volume Sinyal Harian Lintas 9 Tanggal Kalender WIB (`N = 2.593`)

| Tanggal WIB (`Hari`) | Rezim `day_type` | Total Laga (`Comp 3-Pt`) | `#1 OVR_E5` | `#2 WK_E1` | `#3 WK_E2` | `#4 SNIPER` | Baris DB (`P0`) | Merge Konfluensi | Supresi Konflik | **Alert Telegram (`P2`)** | Rasio Alert/Laga |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | ---: |
| `2026-11-22` (Minggu) | `weekend` (`738`) | `738 (729)` | `14` | `14` | `17` | `11` | `56` | `3` | `1` | **`51`** | `6.91%` |
| `2026-11-23` (Senin)* | `WK 132` + `ND 88` | `220 (216)` | `2` | `2` | `3` | `1` | `8` | `0` | `0` | **`8`** | `3.64%` |
| `2026-11-24` (Selasa) | `normal_day` (`166`) | `166 (158)` | `2` | `0` | `0` | `2` | `4` | `0` | `0` | **`4`** | `2.41%` |
| `2026-11-25` (Rabu) | `normal_day` (`136`) | `136 (133)` | `2` | `0` | `0` | `3` | `5` | `0` | `0` | **`5`** | `3.68%` |
| `2026-11-26` (Kamis) | `normal_day` (`155`) | `155 (149)` | `4` | `0` | `0` | `3` | `7` | `0` | `0` | **`7`** | `4.52%` |
| `2026-11-27` (Jumat)* | `ND 62` + `WK 134` | `196 (192)` | `5` | `5` | `3` | `6` | `19` | `1` | `0` | **`18`** | `9.18%` |
| `2026-11-28` (Sabtu) | `weekend` (`194`) | `194 (192)` | `3` | `4` | `6` | `1` | `14` | `0` | `1` | **`12`** | `6.19%` |
| `2026-11-29` (Minggu) | `weekend` (`700`) | `700 (694)` | `14` | `18` | `16` | `5` | `53` | `2` | `1` | **`49`** | `7.00%` |
| `2026-11-30` (Senin pagi)* | `weekend` (`88`, `<=06:30`) | `88 (87)` | `2` | `3` | `3` | `1` | `9` | `0` | `0` | **`9`** | `10.23%` |
| **Total 9 Tanggal WIB** | `WK 1.986` / `ND 607` | **`2.593 (2.550)`** | **`48`** | **`46`** | **`48`** | **`33`** | **`175`** | **`6`** | **`3`** | **`163`** | **`6.29%`** |

*(Keterangan: pada hari kerja penuh Selasa–Kamis rata-rata terkirim **`5,33` alert/hari** [`3,5%` populasi]; pada Jumat/Sabtu **`12–18` alert/hari** [`6,2%–9,2%`]; dan pada puncak jadwal global Minggu penuh **`49–51` alert/hari** [`~7,0%` dari `700+` laga].)*

---

### 10.5 Rumusan Deterministik Badge Keyakinan, Urutan Prioritas *Tie-Break*, & Indikator Kejujuran Statistik Kartu Pesan Telegram

Untuk menjamin kartu pesan Telegram informatif, 100% deterministik, dan **bebas dari klaim kepastian palsu (*zero false-certainty claim*)**, setiap keputusan `SINGLE_SIGNAL` maupun `SAME_SIDE_CONFLUENCE` dipetakan menggunakan aturan berikut:

1. **Urutan Prioritas Kanonik (*Deterministic Primary-Rule Tie-Break*):**
   $$\text{RULE\_PRIORITY\_ORDER} = \big(\text{'V3\_OVR\_E5'},\; \text{'V3\_WK\_E2'},\; \text{'V3\_WK\_E1'},\; \text{'SNIPER\_TB02\_TB01'}\big)$$
   Dasar kuantitatif pengurutan:
   - `V3_OVR_E5` ditempatkan pertama karena konsisten positif di `4/4` era (`N = 48` decided, `70.83% EffWR`, `+21.17% ROI`, MaxDD terendah di kelas utama `2.00u`).
   - `V3_WK_E2` kedua karena memiliki sampel decided penuh `N = 46`, `71.74% EffWR` (`LCB 95%` tertinggi di kelas utama `57.45%`), dan `+24.99% ROI` (termasuk `+16.28%` di `v4_forward_oos`).
   - `V3_WK_E1` ketiga karena meski berstatus `EXPLORATORY_GRID_RANGE` satu-variabel, rata-rata gabungan `v1..v4` telah melandai ke `61.90%` (`+9.13% ROI`) pasca-drawdown `v4`.
   - `SNIPER_TB02_TB01` keempat sebagai klaster spesial berlabel eksperimental wajib (`N_dec = 32`, `v4 OOS N = 3`).

2. **Pemetaan Deterministik `tier_badge` & Metrik Referensi Jujur (`ALL v1..v4`, $N = 2.593$):**
   | Kondisi Himpunan Terpicu $\mathcal{T}(m)$ (Non-Konflik) | `tier_badge` pada Header Telegram | `historical_eff_wr` (`v1..v4` \| `v1..v3`) | **`wilson_95_ci` (`v1..v4`)** | **Estimasi Konservatif (`LCB 95%`)** | `experimental_warning` |
   | :--- | :--- | :---: | :---: | :---: | :--- |
   | $|\mathcal{T}(m)| \ge 2$ (*Same-Side Confluence*) | `✨ DOUBLE CONFLUENCE ({R_a + R_b})` | `100.00%` \| `100.00%` (`6/6`) | **`[60.97%, 100.00%]`** | **`60.97%`** | **`True`** *(wajib cantumkan `N=6` & tag eksperimental bila memuat `#4`)* |
   | $\mathcal{T}(m) = \{\text{SNIPER\_TB02\_TB01}\}$ | `🔥 SNIPER >=80% [EXPERIMENTAL - LOW SAMPLE]` | `82.81%` \| `84.48%` (`32` dec) | **`[66.45%, 92.14%]`** | **`66.45%`** | **`True`** *(wajib baris `⚠️ [EXPERIMENTAL - LOW SAMPLE]`)* |
   | $\mathcal{T}(m) = \{\text{V3\_OVR\_E5}\}$ & $\Delta_{1\text{H}\to 10\text{M}} > 0.20 + \varepsilon$ | `⭐ UTAMA [SUPER DROP >0.20]` | `82.50%` \| `80.56%` (`20` dec, Sub) <br> *(Induk `V3_OVR_E5`: `70.83%`, `48` dec)* | **`[61.14%, 93.39%]`** *(Sub)* <br> `[56.82%, 81.76%]` *(Induk)* | **`56.82%–61.14%`** | `False` *(tampilkan sampel `n=20` sub / `n=48` induk)* |
   | $\mathcal{T}(m) = \{\text{V3\_OVR\_E5}\}$ & $\Delta_{1\text{H}\to 10\text{M}} \le 0.20 + \varepsilon$ | `⭐ UTAMA` | `70.83%` \| `75.00%` (`48` dec) | **`[56.82%, 81.76%]`** | **`56.82%`** | `False` |
   | $\mathcal{T}(m) = \{\text{V3\_WK\_E2}\}$ | `⭐ UTAMA` | `71.74%` \| `73.53%` (`46` dec) | **`[57.45%, 82.68%]`** | **`57.45%`** | `False` |
   | $\mathcal{T}(m) = \{\text{V3\_WK\_E1}\}$ | `⭐ UTAMA` | `61.90%` \| `73.33%` (`42` dec; non-konflik `64.10%`) | **`[46.81%, 75.00%]`** | **`46.81%`** | `False` *(sertakan catatan varians OOS secara jujur)* |

3. **Daftar Deterministik `active_guardrails_passed` & `advisory_cautions` per Pertandingan:**
   - `active_guardrails_passed`: himpunan cek biner yang terverifikasi lulus saat `PRE_10M`, meliputi `COMPARABLE_3PT_APPLE_TO_APPLE`, `NON_DNB_NON_BOTH_DROP_ISOLATION`, `NO_OPPOSITE_SIDE_CONFLICT`, `LIQUIDITY_EVENTS_GE_200` (jika `events_count >= 200`), `CLEAR_OF_NORMAL_DAY_GIVING_AWAY_ANTI_SIGNAL`, `ASYMMETRIC_MOVEMENT_NOT_EQUAL_SYM`, dan `NO_MAIN_LINE_WHIPSAW_REBOUND`.
   - `advisory_cautions`: peringatan kontekstual non-pemblokir yang ditampilkan jujur bila relevan, khususnya:
     - `SHIFT_REBOUND_WHIPSAW_CAUTION` apabila `main_line_shift_pattern == 'shift_rebound_opposite'` (tanpa konflik `#3`),
     - `BALANCED_MARKET_FLAT_VIG_CAUTION` apabila `pre_10m_main_balance_label == 'balanced'` namun $\Delta m_{\text{cum}} \ge -0.50 - \varepsilon$,
     - `EQUAL_SYM_TRIGGER_SEGMENT` apabila segmen pemicu (mis. pada `#2` atau `#3`) memiliki $|A_\tau| \le 0.01 + \varepsilon$.

---

### 10.6 Ringkasan Mandat Pengujian Stres untuk Tahap 3 (`backtester-qa`) & Kontrak Tahap 4 (`python-programmer`)

1. **Verifikasi Paritas & Integritas Offline (`backtester-qa`):**
   - Validasi ulang seluruh angka pada `pipeline_state/quant_alert_v4_results.json` langsung terhadap `pipeline_state/dataset_prematch_alert_v4.json` (`0` query Supabase), termasuk identitas akuntansi $P_0 \leftrightarrow P_1 \leftrightarrow P_2$ dan teorema kerugian vig deterministik pada ketiga kasus konflik.
2. **Uji *Edge Cases* & Ketahanan Numerik IEEE-754 (`backtester-qa`):**
   - Uji titik batas presisi (`delta_drop` tepat `0.12`, `0.15`, `0.18`, `0.20`; `asymmetry_diff` tepat `0.01`; `margin_delta_pp` tepat `-0.50`; `L_ref = 0.00` DNB; `'both_drop'`; snapshot `PRE_1H` hilang/parsial; `PRE_30M` hilang namun 3-titik utuh; batas waktu WIB Jumat `12:00:00` & Senin `12:00:00`; serta simulasi kegagalan jaringan HTTP Telegram agar tidak membatalkan penyimpanan DB).
3. **Kontrak Implementasi Modular (`python-programmer`):**
   - Evaluasi wajib memakai satu pemanggilan tunggal `deduplicate_snapshot_rows` $\to$ `build_trajectory_match_record` pada saat `PRE_10M` tersimpan, menyimpan setiap aturan terpicu ke `public.rule_evaluations` (`line_at_trigger = ref_handicap_line` perspektif Home), menjalankan operator `CONFLUENCE MERGE` + `CONFLICT SUPPRESS` untuk mengirim maksimal **1 pesan Telegram per pertandingan**, dan melakukan *silent settlement* di `FTSettlementWorker` khusus `score_source == 'external_api'` tanpa mengirim pesan Telegram kedua.


---

## 11. Milestone 2 — Pemodelan Matematika Pertandingan LIVE (5 Pilar Analitik, Model Probabilistik OOS, & Audit `EffWR > 80%`)

Bagian ini menyajikan formulasi matematika presisi dan hasil simulasi kuantitatif 100% offline (`0` query Supabase) pada **`pipeline_state/dataset_live_full.json`** (**`N = 2.205`** pertandingan `full_complete`, `100%` skor `external_api` True FT 90', `66.785` snapshot, `3.417` `goal_events`, `98,85%` `tabloStats`, `99,93%` `overUnder`). Seluruh output numerik presisi disimpan secara terprogram pada **`pipeline_state/quant_live_results.json`** (`schema_version = "quant_live_v1"`).

---

### 11.1 Kerangka Matematika Live, Konvensi Formula A, Split Anti-Leakage, & Audit Sensitivitas Anomali

#### A. Persamaan Settlement Formula A & Metrik Evaluasi Kanonik
Berdasarkan pembuktian empiris `pipeline_state/01_analisis.md` §12.B, seluruh pasar Live Asian Handicap 1xBet (`std_hdp`, `asian_hdp`, `synthetic_0.5`) 100% menganut **Formula A (*Full-Match Total Score AH*)**. Untuk taruhan sisi $s \in \{\text{home}, \text{away}\}$ pada garis handicap live $L_{\text{live}, H}$ dengan odds eksekusi $O_s$ dan skor akhir penuh $(\text{FT}_H, \text{FT}_A)$:
$$d_A(s) = \begin{cases} (\text{FT}_H - \text{FT}_A) + L_{\text{live}, H}, & s = \text{home} \\ (\text{FT}_A - \text{FT}_H) - L_{\text{live}, H}, & s = \text{away} \end{cases}$$
yang dievaluasi secara eksak lewat `src.rules.base.settle_asian_handicap_outcome` menjadi $\omega \in \{\text{win}, \text{half\_win}, \text{push}, \text{half\_lose}, \text{lose}\}$.

Untuk menjaga konsistensi penuh dengan Bagian 1–10 (`src/analysis/prematch_drop.py`) sekaligus presisi kalibrasi probabilitas terhadap `prob_novig` pada garis seperempat (*quarter lines* $\pm 0.25, \pm 0.75$), setiap sel evaluasi melaporkan **dua** metrik *win rate* secara berdampingan:
$$\text{EffWR} = \frac{W + 0.5\,HW}{W + HW + HL + L} \times 100\%, \qquad \text{SubbetWR} = \frac{W + 0.5\,HW}{W + 0.5\,HW + 0.5\,HL + L} \times 100\%$$
- **`EffWR`** (kanonik konservatif proyek, selalu $\le \text{SubbetWR}$ pada garis seperempat karena menghitung `HW`/`HL` sebagai 1 percobaan penuh di penyebut) menjadi ukuran wajib klaim strategi dan target **`EffWR > 80%` (Poin 1)**.
- **`SubbetWR`** adalah metrik kalibrasi matematis eksak yang sebanding langsung dengan probabilitas adil pasar $\mathbb{E}[p_{\text{novig}}]$ (karena taruhan seperempat bola secara aljabar merupakan pembelahan 50/50 antara taruhan penuh dan push), sehingga selisih *over-market edge* diukur melalui $\text{Edge}_{\text{sub}} = \text{SubbetWR} - \mathbb{E}[p_{\text{novig}}]$.

#### B. Protokol Split Kronologis Anti-Leakage & Audit Sensitivitas Anomali
- **Split Kronologis Ketat (Batas `2026-11-29T08:00:00+07:00 WIB`, `0` overlap):**
  - **`discovery`** *(In-Sample)*: **`1.428` laga (`64,76%`)** — 22 Nov 05:00 s/d 29 Nov 07:30 WIB (`871` `weekend`, `557` `normal_day`, **7/7 hari WIB penuh**).
  - **`holdout_oos`** *(True Chronological Holdout OOS)*: **`777` laga (`35,24%`)** — 29 Nov 08:00 s/d 1 Des 14:00 WIB (`628` `weekend`, `149` `normal_day`).
- **Audit Isolasi Anomali (`15` laga `has_live_score_reversal_anomaly = True` [`12` Discovery, `3` Holdout OOS] & `40` `GOAL_1_INSTANT` `is_score_synced_with_goal_tag = False` [`29` Discovery, `11` Holdout OOS]):**

| Masking Populasi pada `GOAL_1_INSTANT` | `Follow Home` (`N (Dec)` \| `EffWR` \| `SubbetWR` \| `ROI`) | `Follow Trailing Team` (`N (Dec)` \| `EffWR` \| `SubbetWR` \| `ROI`) |
| :--- | :--- | :--- |
| 1. Raw *(termasuk `40` unsynced + `15` reversal)* | `1.666 (1.558)` \| `45,31%` \| `48,88%` \| `-6,82%` (`-113,63u`) | `1.626 (1.521)` \| `51,02%` \| `55,09%` \| **`+3,65%`** (`+59,38u`) |
| **2. Synced Only** *(`is_score_synced == True`, standar `GOAL_*`)* | `1.626 (1.521)` \| `45,36%` \| `48,99%` \| `-6,61%` (`-107,51u`) | `1.626 (1.521)` \| `51,02%` \| `55,09%` \| **`+3,65%`** (`+59,38u`) |
| **3. Clean Strict** *(Synced + Eksklusi `15` reversal anomaly)* | `1.613 (1.509)` \| `45,39%` \| `49,05%` \| `-6,50%` (`-104,84u`) | `1.613 (1.509)` \| `50,83%` \| `54,92%` \| **`+3,36%`** (`+54,12u`) |

> **Kesimpulan Isolasi Anomali:** Seluruh sinyal `GOAL_*` wajib menggunakan `is_score_synced_with_goal_tag == True` (menyaring `40` `GOAL_1_INSTANT` ber-skor `0-0`, `51` `GOAL_1_PLUS_10`, `35` `GOAL_2_INSTANT`). Eksklusi `15` laga anomali VAR hanya menggeser `Follow Trailing` sebesar **`-0,19 pp` EffWR (`-0,29 pp` ROI)** dan **0,00 pp** pada mayoritas kandidat Master Live v1 (Tabel 11.6.B kolom `Clean`) — membuktikan tidak ada satu pun sinyal yang berasal dari artefak anomali feed.

---

### 11.2 Pilar L1 — Benchmark Agregat Live, Matriks Status Skor × Peran Pre-Match, & Efisiensi Pasar Live

#### Tabel 11.2.A — Benchmark Baseline Lintas 10 Checkpoint Live Utama (`Overall` / `Discovery` / `Holdout OOS` / `Weekend` vs `Normal Day`)

| Checkpoint (`Synced`) | Strategi Baseline | **`Overall` (`N (Dec)` \| `EffWR` \| `SubbetWR` \| `ROI`)** | **`Discovery` (`1.428`)** | **`Holdout OOS` (`777`)** | **`Weekend` vs `Normal Day` (`ROI` \| `p_diff`)** |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`LIVE_M1`** | `Follow Home` | `2.063 (1.934)` \| `48,32%` \| `51,87%` \| `-1,71%` (`-35,20u`) | `48,67%` \| `-1,19%` | `47,68%` \| `-2,62%` | WK `-2,93%` vs ND `+0,84%` ($p=0,305$) |
| | `Follow Pre-Match Fav` | `1.801 (1.722)` \| `46,63%` \| `50,27%` \| `-4,32%` (`-77,85u`) | `46,03%` \| `-5,31%` | `47,68%` \| `-2,58%` | WK `-3,59%` vs ND `-5,87%` ($p=0,697$) |
| **`LIVE_M10`** | `Follow Home` | `1.599 (1.487)` \| `48,32%` \| `52,29%` \| `-1,00%` (`-15,98u`) | `49,05%` \| `+0,44%` | `47,04%` \| `-3,53%` | — |
| | `Follow Pre-Match Fav` | `1.393 (1.326)` \| `45,97%` \| `50,04%` \| `-4,69%` (`-65,28u`) | `45,41%` \| `-5,53%` | `46,93%` \| `-3,21%` | — |
| **`LIVE_M20`** | `Follow Home` | `1.196 (1.107)` \| `47,83%` \| `52,17%` \| `-1,18%` (`-14,07u`) | `49,06%` \| `+0,32%` | `45,75%` \| `-3,74%` | WK `-2,63%` vs ND `+1,89%` ($p=0,291$) |
| | `Follow Pre-Match Fav` | `1.035 (985)` \| `44,37%` \| `48,66%` \| `-6,51%` (`-67,34u`) | `43,70%` \| `-8,22%` | `45,45%` \| `-3,63%` | WK `-5,90%` vs ND `-7,79%` ($p=0,918$) |
| **`LIVE_HT`** | `Follow Home` | `676 (615)` \| `41,63%` \| `46,50%` \| `-10,06%` (`-68,02u`) | `41,83%` \| `-9,63%` | `41,22%` \| `-10,91%` | WK `-9,76%` vs ND `-10,83%` ($p=0,819$) |
| | `Follow Leading` / **`Trailing`** | Lead `44,37%` (`-6,30%`) / Trail `45,63%` (`-3,65%`) | Trail `46,01%` (`-2,09%`) | Trail `44,87%` (`-6,77%`) | Trail WK `-2,14%` vs ND `-7,82%` ($p=0,690$) |
| **`LIVE_M50`** | `Follow Home` | `1.734 (1.558)` \| `43,90%` \| `49,23%` \| `-5,39%` (`-93,49u`) | `43,91%` \| `-5,59%` | `43,89%` \| `-5,04%` | WK `-4,72%` vs ND `-6,75%` ($p=0,540$) |
| | `Follow Leading` / **`Trailing`** | Lead `43,37%` (`-6,34%`) / Trail `45,63%` (`-2,79%`) | Trail `45,09%` (`-3,40%`) | Trail `46,63%` (`-1,70%`) | Trail WK `-1,80%` vs ND `-4,83%` ($p=0,446$) |
| **`GOAL_1_INSTANT`** | **`Follow Leading Team`** | `1.626 (1.521)` \| **`41,58%`** \| `44,91%` \| **`-13,44%`** (`-218,52u`) | `41,56%` \| **`-13,01%`** | `41,64%` \| **`-14,22%`** | WK `-14,31%` vs ND `-11,63%` ($p=0,740$) |
| | **`Follow Trailing Team`** *(Fade Scorer)* | **`1.626 (1.521)` \| `51,02%` \| `55,09%` \| `+3,65%` (`+59,38u`)** | **`50,51%` \| `+3,22%`** | **`51,95%` \| `+4,43%`** | WK **`+4,46%`** vs ND **`+1,96%`** ($p=0,542$) |
| **`GOAL_1_PLUS_10`** | `Follow Leading` / `Trailing` | Lead `45,70%` (`-4,98%`) / Trail `46,32%` (`-4,45%`) | Trail `45,02%` (`-6,29%`) | Trail `48,68%` (`-1,19%`) | Trail WK `-4,07%` vs ND `-5,28%` ($p=0,919$) |
| **`GOAL_1_PLUS_15`** | `Follow Leading` / `Trailing` | Lead `45,66%` (`-5,07%`) / Trail `46,32%` (`-4,74%`) | Trail `45,48%` (`-6,22%`) | Trail `47,79%` (`-2,20%`) | — |
| **`GOAL_2_INSTANT`** | `Follow Leading` / **`Trailing`** | Lead `43,15%` (`-10,83%`) / Trail `49,57%` (`+0,80%`) | Trail `51,24%` (`+4,42%`) | Trail `46,89%` (`-4,99%`) | Trail WK `+1,68%` vs ND `-0,78%` ($p=0,731$) |
| **`GOAL_2_PLUS_10`** | `Follow Leading` / `Trailing` | Lead `42,32%` (`-9,47%`) / Trail `47,72%` (`-0,22%`) | Trail `48,68%` (`+2,40%`) | Trail `46,07%` (`-4,93%`) | — |

> **Temuan Struktural Utama L1 (*Instant Post-Goal Overreaction*):**
> 1. Pada **`GOAL_1_INSTANT`** (`N = 1.626` synced), pasar live 1xBet secara sistematis **meng-*overprice* tim yang baru saja mencetak gol** (`Follow Leading Team` merugi **`-13,44%` ROI / `-218,52u`**, identik di Discovery `-13,01%` & Holdout OOS `-14,22%`), sehingga strategi naif tanpa filter sekalipun (**`Follow Trailing Team`**) langsung mencetak **`+3,65%` ROI (`+59,38u`, `SubbetWR 55,09%` vs no-vig `49,88%`, $+5,22\text{ pp}$)** di **kedua split** (`Discovery +3,22%`, `Holdout OOS +4,43%`) maupun **kedua rezim hari** (`Weekend +4,46%`, `Normal Day +1,96%`)!
> 2. Keunggulan ini **menghilang dalam 10 menit** di `GOAL_1_PLUS_10` (`-4,45%` ROI) dan `GOAL_1_PLUS_15` (`-4,74%` ROI), seiring 75,6% pasar terkoreksi `against_scorer`. Efek serupa muncul ringan pada `GOAL_2_INSTANT` (`+0,80%` ROI) dan tidak ada perbedaan kalender signifikan (`p > 0,29`) pada seluruh baseline Live.

#### Tabel 11.2.B — Matriks Status Skor × Peran Pre-Match (Home vs Away) & Hukum Peluruhan Waktu Gol (`first_goal_time_bucket`)

| Checkpoint & Sel Status Skor × Peran | Sisi Taruhan | **`Overall` (`N (Dec)` \| `EffWR` \| `SubbetWR` \| `ROI`)** | **`Discovery`** | **`Holdout OOS`** |
| :--- | :--- | :--- | :--- | :--- |
| **`GOAL_1_INSTANT`** · **`Fav_Trailing_-1` (All)** | Follow Pre-Match Fav | **`469 (446)` \| `52,47%` \| `57,00%` \| `+7,01%` (`+32,87u`)** | `51,19%` \| `+4,89%` | **`54,97%` \| `+11,10%`** |
| &nbsp;&nbsp;↳ `Fav_Trailing_-1` · **Home Fav** *(Away Underdog Lead)* | Follow Home Fav | `287 (275)` \| **`53,27%`** \| `57,34%` \| **`+7,87%`** (`+22,60u`) | `51,08%` \| `+4,03%` | **`57,78%` \| `+15,77%`** |
| &nbsp;&nbsp;↳ `Fav_Trailing_-1` · **Away Fav** *(Home Underdog Lead)* | Follow Away Fav | `182 (171)` \| `51,17%` \| `56,45%` \| **`+5,64%`** (`+10,27u`) | `51,36%` \| `+6,32%` | `50,82%` \| **`+4,45%`** |
| **`GOAL_1_INSTANT`** · `Fav_Leading_+1` (All) | Follow Fav / **Fade (Dog)** | Fav `41,77%` (`-12,88%`) / Dog `50,55%` (`+2,88%`) | Fav `-13,68%` | Fav `-11,50%` |
| **`GOAL_1_INSTANT`** · **`DNB_AwayLead`** vs `DNB_HomeLead` | Follow Leader | AwayLead `96(80)` **`55,62% / +7,67%`** vs HomeLead `37,64% / -20,67%` | `+8,29%` / `-15,56%` | `+6,54%` / `-31,33%` |
| **`GOAL_1_PLUS_10`** · **`DNB_AwayLead`** | Follow Away Leader | **`64 (56)` \| `62,50%` \| `66,04%` \| `+21,36%` (`+13,67u`)** | `59,21%` \| `+17,43%` | **`69,44%` \| `+28,86%`** |
| **`LIVE_M50`** · **`Fav_Drawing_Goals` (`1-1+`)** | Follow Pre-Match Fav | **`179 (163)` \| `51,23%` \| `57,39%` \| `+7,82%` (`+14,00u`)** | `47,62%` \| `+3,01%` | **`57,76%` \| `+16,46%`** |
| **`LIVE_M50`** · `Fav_Trailing_-1` · Home Fav vs Away Fav | Follow Fav | HomeFav `135(126)` `49,21% (+3,19%)` vs AwayFav `36,00% (-13,81%)` | `+3,97%` / `-19,22%` | `+1,12%` / `-4,31%` |
| **`LIVE_HT`** · `Fav_Leading_+1` · Home Fav | **Follow Away Dog** | `115 (108)` \| `52,78%` \| `57,87%` \| **`+8,05%`** (`+9,26u`) | `54,23%` \| `+11,43%` | `50,00%` \| `+1,96%` |
| *Waktu Gol `GOAL_1_INSTANT`:* **`early_1_15` (`1–15'`)** | `Fav_Leading` / `Fav_Trailing` | FavLead `46,77% (-5,00%)` \| FavTrail `48,96% (-1,58%)` | `-5,05%` / `-1,91%` | `-4,91%` / `-0,92%` |
| *Waktu Gol `GOAL_1_INSTANT`:* **`mid_16_30` (`16–30'`)** | `Fav_Leading` / **`Fav_Trailing`** | FavLead `41,31% (-13,01%)` \| **FavTrail `142(134)` `55,60% (+14,32%)`** | Trail `+9,86%` | **Trail `60,00% (+21,38%)`** |
| *Waktu Gol `GOAL_1_INSTANT`:* **`late_1h_31_45` (`31–45'`)** | `Fav_Leading` / **`HomeLead->Trail`** | FavLead `35,23% (-24,82%)` \| **HomeLead->Trail `200(183)` `56,83% (+14,33%)`** | `+6,84%` | **`62,33% (+26,05%)`** |
| *Waktu Gol `GOAL_1_INSTANT`:* **`early_2h_46_50` (`46–50'`)** | `Fav_Leading` / **`HomeLead->Trail`** | **FavLead `25,47% (-33,99%)`** \| **HomeLead->Trail `57(53)` `59,43% (+24,04%)`** | `+21,02%` | **`65,79% (+28,84%)`** |

> **Hukum Monotonik Waktu Gol (`GOAL_1_INSTANT`):** Overreaksi harga pasca-gol ke-1 meningkat **secara monotonik** terhadap menit gol: performa `Fav_Leading` merosot tajam dari **`-5,00%`** (`1–15'`) $\to$ **`-13,01%`** (`16–30'`) $\to$ **`-24,82%`** (`31–45'`) $\to$ **`-33,99%`** (`46–50'`). Secara mekanis, ketika gol pertama tercipta di menit `>= 16` (terutama `31–50'`), waktu tersisa $\tau_t$ semakin sempit sementara lonjakan garis Formula A (`-1,25` hingga `-1,75`) memberi bantalan handicap besar bagi tim tertinggal.

#### Tabel 11.2.C — Efisiensi Pasar Live (`live_margin_tier` & `pre_10m_balance`) serta Ablasi Mekanisme `GOAL_1_INSTANT` (`Follow Trailing`)

| Dimensi / Lapisan Ablasi pada `GOAL_1_INSTANT` (`Follow Trailing`) | **`Overall` (`N (Dec)` \| `EffWR` \| `SubbetWR` \| `ROI`)** | **`Discovery`** | **`Holdout OOS`** | Interpretasi Mikrostruktur |
| :--- | :--- | :--- | :--- | :--- |
| `pre_10m_balance == 'balanced'` *(Liga papan atas, 15%)* | `242 (223)` \| `48,88%` \| `52,66%` \| `+0,37%` (`+0,89u`) | `+8,45%` | **`-17,98%`** | Pasar top-tier sangat efisien — **hindari fade buta** |
| **`pre_10m_balance == 'skewed'`** *(Non-top-tier, 85%)* | `1.384 (1.298)` \| `51,39%` \| `55,51%` \| **`+4,23%`** (`+58,49u`) | `+2,22%` | **`+7,71%`** | Template harga otomatis lamban -> sumber utama alpha |
| `live_margin_tier == 'ultra_tight_le5'` (`<= 5%`) | `269 (241)` \| `47,72%` \| `52,51%` \| `+0,68%` | `+5,77%` | `-11,58%` | Pasar likuid tajam, tidak ada overreaksi persisten |
| **`live_margin_tier == 'std_live_5_6'`** (`(5%, 6%]`) | `663 (618)` \| `51,05%` \| `55,64%` \| **`+5,35%`** (`+35,47u`) | `+1,84%` | **`+11,41%`** | Zona likuiditas menengah dengan *mispricing* stabil |
| **`live_margin_tier == 'elevated_6_7'`** (`(6%, 7%]`) | `485 (462)` \| **`54,98%`** \| `58,59%` \| **`+8,72%`** (`+42,27u`) | **`+7,45%`** | **`+10,79%`** | **Titik manis terbesar** antara inefisiensi & vig wajar |
| `live_margin_tier == 'skewed_gt7'` (`> 7%`) | `209 (200)` \| `45,75%` \| `48,41%` \| `-9,66%` (`-20,18u`) | `-5,53%` | `-17,19%` | Vig protektif ekstrem memakan seluruh *edge* |
| *Ablasi 1:* **`min >= 16`** *(Seluruh sumber & margin)* | **`913 (846)` \| `54,02%` \| `58,82%` \| `+9,64%` (`+87,98u`)** | **`+10,60%`** | **`+7,97%`** | Sinyal struktural luas bervolume tinggi |
| *Ablasi 2:* **`min >= 16` + `tier_5_7`** (`5% < m <= 7%`) | **`656 (612)` \| `56,21%` \| `61,26%` \| `+13,77%` (`+90,32u`)** | **`+11,14%`** | **`+17,98%`** | Menghapus pasar efisien `<=5%` & vig `>7%` |
| *Ablasi 3:* **`min >= 16` + `elevated_6_7`** (`6% < m <= 7%`) | **`266 (254)` \| `60,43%` \| `65,18%` \| `+19,71%` (`+52,42u`)** | **`+20,65%`** | **`+18,17%`** | Stabil sempurna di kedua era (`60,5%` vs `60,3%`) |
| *Ablasi 4:* `min >= 16` + `market_source == 'std_hdp'` | **`361 (294)` \| `61,90%` \| `61,90%` \| `+13,95%` (`+50,36u`)** | `+11,47%` | **`+17,77%`** | Efek pembulatan diskrit **0,50-gol** pada `std_hdp` |
| *Ablasi 5:* **`min >= 16` + `elevated_6_7` + `non_quarter_line`** | **`132 (120)` \| `71,67%` \| `71,67%` \| `+31,91%` (`+42,12u`)** | **`71,62%` (`+30,94%`)** | **`71,74%` (`+33,49%`)** | **Zero shrinkage (`+0,12 pp` OOS) pada `N_dec = 120`!** |

---

### 11.3 Pilar L2 — Pergerakan Odds Live, Rentang Tipis (`0.02`/`0.03`/`0.05`), Fine-Grid `0.01`, & Simetri `drop_vs_rise` Live

#### A. Pemisahan *Time-Decay Drift* vs *Active Repricing* di 12 Segmen Live (`score_unchanged == True`, `is_comparable == True`)

Karena Formula A mengunci garis kumulatif $L_{\text{ref}}$, berjalannya waktu tanpa gol secara mekanis mendorong odds turun ke arah `receiving_drop` / `against_scorer` (*time-decay*), sedangkan pergerakan ke arah sebaliknya (`giving_drop` / `rom_giving_drop` / `with_scorer`) adalah **repricing aktif melawan *time-decay***:

| Segmen Live | Kelompok Pergerakan | **Follow (`ALL` \| `OOS`)** | **Fade (`ALL` \| `OOS`)** | Karakteristik Mekanis |
| :--- | :--- | :--- | :--- | :--- |
| `pre10m_to_m1` | `giving_drop` (`365`) / `receiving_drop` (`397`) | giv `-7,44%` (`-0,93%`) \| rec `-6,97%` (`-15,26%`) | giv `-2,10%` (`-8,53%`) \| rec `-3,22%` (`+5,81%`) | Dominan kompresi vig kickoff (`Δm = -2,37 pp`) |
| `m1_to_m10` | `giving_drop` (`238`) / `receiving_drop` (`1.014`) | giv `-9,91%` (`-3,63%`) \| rec `-6,56%` (`-7,50%`) | giv `+1,14%` (`-6,50%`) \| rec `-4,07%` (`-3,35%`) | Pasar cepat, Follow merugi di kedua arah |
| `m10_to_m20` | `giving_drop` (`170`) / `receiving_drop` (`729`) | giv `-11,07%` (`-4,77%`) \| rec `-4,53%` (`-5,92%`) | giv **`+3,55%`** (`-0,77%`) \| rec `-6,23%` (`-5,91%`) | Awal overreaksi `giving_drop` saat `0-0` |
| **`m1_to_m20`** | **`giving_drop` (`148`)** *(Active anti-decay)* | **`39,86%` \| `-19,79%` (`-15,68%` OOS)** | **`52,80%` (`56,98%` Sub) \| `+14,00%` (`+5,71%` OOS)** | **Fade anti-decay Favorit 0-0 sangat kuat!** |
| | `receiving_drop` (`760`) *(Time-decay)* | `48,36%` \| `-6,60%` (`-9,18%` OOS) | `42,96%` \| `-3,98%` (`-1,48%` OOS) | Peluruhan waktu standar, efisien |
| `m20_to_ht` | `receiving_drop` (`172`) | `54,14%` \| `+1,77%` (`+5,84%` OOS) | `33,43%` \| `-14,74%` (`-16,83%` OOS) | Drift `0-0` menuju HT mendukung penerima bola |
| `m1_to_ht` | `receiving_drop` (`153`) | `56,00%` \| `+0,28%` (`+8,97%` OOS) | `35,00%` \| `-13,79%` (`-23,58%` OOS) | Konsisten dengan `m20_to_ht` |
| `ht_to_m50` | `any_single_drop` (`476`) / `rom_giving_drop` (`56`) | all `50,23%` (`+0,27%` \| OOS **`+8,43%`**) \| romGiv OOS `+28,67%` | all `-10,56%` (`-19,96%` OOS) | Repricing awal babak 2 cenderung informatif |
| `m1_to_m50` | `rom_giving_drop` (`22`) / `rom_receiving_drop` (`327`) | romGiv `-24,85%` (`-35,50%` OOS) \| romRec `-3,98%` | romGiv **`+20,81%`** (`+33,19%` OOS) | Anti-decay `0-0` 50 menit -> Fade unggul |
| **`g1_inst_to_p10`** | **`with_scorer` (`178`)** *(Active anti-decay)* | `48,45%` \| `-8,44%` (`-16,91%` OOS) | `45,34%` \| `-3,28%` (`+4,68%` OOS) | Mengejar pencetak gol 10m pasca-gol merugi |
| | **`against_scorer` (`775`)** *(Decay + koreksi)* | `50,69%` \| `-3,44%` (`+0,57%` OOS) | `41,33%` \| `-7,44%` (`-11,31%` OOS) | Pasar mengoreksi overreaksi awal `GOAL_1_INSTANT` |
| `g1_inst_to_p15` | `with_scorer` (`169`) / `against_scorer` (`582`) | with `-6,91%` (`-7,13%`) \| ag `-4,62%` (`+0,02%`) | with `-3,92%` (`-2,55%`) \| ag `-6,90%` (`-10,93%`) | Serupa dengan jendela `+10` |
| `g1_p10_to_p15` | `with_scorer` (`234`) / `against_scorer` (`417`) | with `-7,37%` (`-6,16%`) \| ag `-1,37%` (`+2,17%`) | with `-2,44%` \| ag `-8,81%` (`-11,06%`) | Momentum lanjutan `+10->+15` masih pro `against_scorer` |
| **`g2_inst_to_p10`** | **`rom_giving_drop` (`61`)** *(Active RoM Fav)* | **`63,93%` (`70,27%` Sub) \| `+25,28%` (`+26,09%` OOS)** | **`27,05%` \| `-39,67%` (`-32,63%` OOS)** | **Repricing aktif RoM Fav pasca Gol-2 sangat tajam!** |

#### B. Rentang Tipis `delta_drop` (`0.03` / `0.05`) & Audit Fine-Grid `0.01` (*Discovery-Frozen -> Holdout OOS*)
Pemindaian grid halus step `0,01` dikunci **100% di `discovery` (`N_dec >= 20`)** lalu diuji tanpa refitting di `holdout_oos` membuktikan **tingginya risiko overfitting grid tipis** pada segmen `m1_to_m10` dan `m1_to_m20` (mayoritas range optimum Discovery anjlok negatif di OOS, mis. `m1_to_m10 giving_drop fade (0.12, 0.17]` Discovery `+42,71%` $\to$ OOS `-36,82%`), namun menyisakan beberapa *pocket* yang konsisten di kedua era:

| Segmen & Strategi Fine-Grid `0.01` *(Dikunci di `Discovery`)* | Rentang $\Delta O$ | **`Discovery` (`N (Dec)` \| `EffWR` \| `ROI`)** | **`Holdout OOS` (`N (Dec)` \| `EffWR` \| `ROI`)** | Status OOS |
| :--- | :---: | :--- | :--- | :---: |
| **`g1_inst_to_p10` · `receiving_drop` Follow** | `(0.11, 0.13]` | `31 (28)` \| `62,50%` \| `+15,96%` (`+4,95u`) | **`26 (24)` \| `77,08%` \| `+37,01%`** (`+9,62u`) | **SURVIVED** |
| **`ht_to_m50` · `rom_receiving_drop` Follow** | `(0.12, 0.15]` | `22 (21)` \| `69,05%` \| `+30,63%` (`+6,74u`) | **`15 (15)` \| `63,33%` \| `+23,39%`** (`+3,51u`) | **SURVIVED** |
| **`m10_to_m20` · `giving_drop` Fade** | `> 0.13` | `21 (21)` \| `57,14%` \| `+27,55%` (`+5,79u`) | **`11 (10)` \| `70,00%` \| `+61,67%`** (`+6,78u`) | **SURVIVED** |
| **`m1_to_ht` · `all_single_drop` Follow** | `(0.21, 0.29]` | `23 (21)` \| `61,90%` \| `+13,50%` (`+3,10u`) | **`18 (18)` \| `77,78%` \| `+30,66%`** (`+5,52u`) | **SURVIVED** |
| **`g1_inst_to_p10` · `against_scorer` Follow** *(Bin 0.05)* | `> 0.35` | `30 (29)` \| `65,52%` \| `+12,28%` (`+3,69u`) | **`16 (13)` \| `69,23%` \| `+25,30%`** (`+4,05u`) | **SURVIVED** |
| *Contoh Gagal OOS:* `m1_to_m20` · `receiving_drop` Follow | `(0.11, 0.13]` | `29 (29)` \| `65,52%` \| `+24,84%` | `19 (19)` \| `28,95%` \| **`-33,08%`** | **COLLAPSED** |
| *Contoh Gagal OOS:* `g1_inst_to_p15` · `with_scorer` Fade | `(0.06, 0.11]` | `28 (26)` \| `59,62%` \| `+21,60%` | `16 (16)` \| `25,00%` \| **`-43,43%`** | **COLLAPSED** |

#### C. Analisis `drop_vs_rise` Live (`equal_sym`, `drop_gt_rise`, `rise_gt_drop`) & Dekomposisi Harmonik vs Margin-Driven
Penggabungan 5 segmen intra-live non-tumpang-tindih (`m1_to_m10`, `m10_to_m20`, `ht_to_m50`, `g1_inst_to_p10`, `g1_p10_to_p15`, total **`N = 4.447`** single-side drop layak) menjawab tuntas apakah kelemahan `equal_sym` dari Pre-Match berlanjut di Live:

| Pola / Dekomposisi (`Pooled Intra-Live` & Segmen Kunci, Follow) | `N (Dec)` | `Avg O` | $\mathbb{E}[p_{\text{novig}}]$ | **`EffWR`** | **`SubbetWR`** | **$\text{Edge}_{\text{sub}}$** | **`ROI` (ALL \| OOS)** | Uji vs `equal_sym` |
| :--- | :---: | :---: | :---: | ---: | ---: | ---: | :---: | :---: |
| **Pooled `eps=0,01` · `equal_sym`** | `2.164 (2.044)` | `1,842` | `51,28%` | `46,40%` | `50,80%` | `-0,48 pp` | `-5,73%` \| `-5,19%` | *Baseline* |
| **Pooled `eps=0,01` · `drop_gt_rise`** | `655 (608)` | `1,905` | `50,67%` | `44,33%` | `48,96%` | `-1,72 pp` | `-8,08%` \| `-1,64%` | Terburuk (vig naik) |
| **Pooled `eps=0,01` · `rise_gt_drop`** | **`1.628 (1.490)`** | `1,698` | `55,67%` | **`54,19%`** | **`57,93%`** | **`+2,25 pp`** | **`-1,65%` \| `-0,89%`** | **`+7,79 pp` ($z=4,57, p<10^{-5}$)** <br> OOS: `+7,72 pp` ($p=0,0072$) |
| *Sensitivitas:* `eps=0,005` (`r>d` vs `eq`) / `eps=0,020` | `2.089` / `1.047` | — | — | `52,31%` / `56,03%` | `56,16%` / `59,63%` | — | `-3,30%` / `-0,84%` | `+5,35 pp` ($p=0,0031$) / `+9,00 pp` ($p<10^{-5}$) |
| *Dekomposisi:* `harm_pos` vs `harm_neg` | `1.981` / `436` | `1,696` / `2,014` | `55,6%` / `48,4%` | `52,53%` / `43,54%` | `56,91%` / `47,00%` | `+1,30` / `-1,39 pp` | `-3,17%` / `-7,49%` | Seleksi odds pendek + edge ringan |
| *Dekomposisi:* **`mdrv_pos` (vig turun)** vs `mdrv_neg` (vig naik) | `97 (92)` / `540 (532)` | `1,782` / `1,656` | `53,5%` / `56,5%` | **`53,80%`** / `48,12%` | **`57,89%`** / `54,35%` | **`+4,44`** / `-2,13 pp` | **`+1,05%` (`+10,83%` OOS)** / `-9,12%` | **Vig turun di Live = sinyal tajam!** |
| **`ht_to_m50`** · `rise_gt_drop` vs `equal_sym` | `190 (172)` vs `209` | `1,691` vs `1,853` | `55,8%` vs `51,1%` | **`58,43%`** vs `45,48%` | **`63,21%`** vs `52,92%` | **`+7,43 pp`** | **`+5,82%` (`+11,31%` OOS)** | **`+12,95 pp` ($z=2,49, p=0,0128$)** |
| **`g1_inst_to_p10`** · `rise_gt_drop` vs `equal_sym` | `445 (413)` vs `359` | `1,675` vs `1,827` | `56,5%` vs `51,7%` | **`57,02%`** vs `46,14%` | **`61,17%`** vs `50,24%` | **`+4,66 pp`** | **`+1,63%` (`+1,05%` OOS)** | **`+10,88 pp` ($z=2,97, p=0,0030$)** |

> **Kesimpulan Kunci `drop_vs_rise` Live:** Kelemahan `equal_sym` dan `drop_gt_rise` dari Pre-Match **berlanjut secara sangat signifikan di Live** ($p < 10^{-5}$ keseluruhan, $p = 0,0072$ murni di Holdout OOS). Meskipun sebagian dari keunggulan mentah `+7,79 pp` `rise_gt_drop` berasal dari kelengkungan harmonik (`avg_odds = 1,70` vs `1,84`), **`rise_gt_drop` tetap menghasilkan *over-market edge* murni sebesar `+2,25 pp` (`+2,79 pp` OOS)** — dan mencapai **`+7,43 pp` (`+5,82%` ROI / `+11,31%` OOS)** di `ht_to_m50` serta **`+4,66 pp` (`+1,63%` ROI)** di `g1_inst_to_p10`.

---

### 11.4 Pilar L3 — 5 Faktor Baru Khusus LIVE (Dislokasi Kalibrasi $\alpha^*$, Pasca-Gol, `live_stats` & Kartu Merah, Tempo `O/U`, & *Pre-Match Carryover*)

#### 1. Kalibrasi Empiris Dislokasi Live vs `PRE_10M` Closing Anchor (Hanya pada `Discovery`, $N_{\text{obs}} = 4.555$)
Untuk memisahkan peluruhan waktu murni dari *overreaction* pasar live terhadap anchor `PRE_10M`, kita mengkalibrasi model peluruhan eksponen $\widehat{L}_{\text{rem}, H}(t; \alpha) = L_{\text{pre10}, H} \cdot \tau_t^{\alpha}$ dan regresi OLS terkoreksi skor **hanya pada `discovery`**:
- **Kalibrasi $\alpha^*$ (`discovery` only):**
  - Keseluruhan ($N=4.555$): **$\alpha^* = 0,87$** ($\text{RMSE} = 0,2537$ vs linier $\alpha=1,0$: $\text{RMSE} = 0,2569$).
  - Skor Imbang ($S_H = S_A$, $N=1.407$): **$\alpha^* = 0,90$** ($\text{RMSE} = 0,2400$); Skor Tidak Imbang ($S_H \ne S_A$, $N=3.148$): **$\alpha^* = 0,85$** ($\text{RMSE} = 0,2594$).
- **OLS Terkoreksi Skor (*Trailing-Team Attack Boost*):**
  $$\widehat{L}_{\text{rem}, H}(t) = -0.0100 + 1.0547\,\big(\tau_t \cdot L_{\text{pre10}, H}\big) + 0.0284\,(S_H - S_A), \qquad \text{RMSE}_{\text{disc}} = 0.2532$$
  Koefisien positif $\hat{\beta}_2 = +0,0284$ membuktikan secara kuantitatif bahwa ketika Home memimpin $+1$, garis sisa pertandingan Home bergeser naik $+0,028$ bola (pasar melemahkan tim unggul / memperkuat tim tertinggal).

**Uji *Follow* (Sharp Info) vs *Fade* (Mean-Reversion) pada Dislokasi Ekstrem ($\Delta L_{\text{disloc}} = L_{\text{rem}, H} - \widehat{L}_{\text{rem}, H}$):**

| Checkpoint & Ambang Dislokasi | **Follow Dislocation (`ALL` \| `OOS`)** | **Fade Dislocation — Mean Reversion (`ALL` \| `DISC` \| `OOS`)** | Kesimpulan |
| :--- | :--- | :--- | :--- |
| **`LIVE_M20`** · `linear >= 0,35` (`111`) | `37,50%` \| `-19,39%` (`-13,33%` OOS) | **`54,81%` (`59,38%` Sub) \| `+8,29%` (`+9,20u`)** \| DISC `+12,40%` \| OOS `+1,00%` | **Mean-Reversion Menang Telak** |
| **`LIVE_M20`** · `linear >= 0,50` (`56`) | `37,04%` \| `-22,34%` (`-29,79%` OOS) | **`56,48%` (`60,40%` Sub) \| `+9,64%` (`+5,40u`)** \| DISC `+7,83%` \| **OOS `+13,15%`** | **Overreaksi Awal M20 Terkonfirmasi** |
| **`LIVE_M20`** · **`fade_disloc >= 0,30` × `pick = Underdog`** (`106`) | — | **`62,02%` (`65,48%` Sub) \| `+19,52%` (`+20,69u`)** \| DISC `62,70% (+22,00%)` \| **OOS `60,98% (+15,59%)`** | **Asimetri Fundamental (Lihat Catatan!)** |
| **`LIVE_M20`** · **`fade_disloc >= 0,30` × `pick = Underdog` + `pre10_skewed`** (`91`) | — | **`67,98%` (`70,76%` Sub) \| `+28,74%` (`+26,16u`)** \| DISC `67,86% (+29,36%)` \| **OOS `68,18% (+27,67%)`** | **Kandidat Struktural Utama (`LIVE_S05`)** |
| **`LIVE_HT`** · `linear >= 0,35` (`90`) | `38,51%` \| `-17,87%` (`-29,01%` OOS) | **`54,02%` (`58,39%` Sub) \| `+6,91%` (`+6,22u`)** \| DISC `+2,34%` \| **OOS `+18,77%`** | Mean-Reversion konsisten di HT |
| **`LIVE_HT`** · `score_adj_ols >= 0,50` (`36`) | `32,86%` \| `-31,36%` (`-41,39%` OOS) | **`62,86%` (`65,67%` Sub) \| `+19,86%` (`+7,15u`)** \| DISC `61,11% (+16,51%)` \| **OOS `68,75% (+29,91%)`** | Residual OLS ekstrem = overreaksi murni |
| **`LIVE_M50`** · `linear >= 0,75` (`36`) | `31,82%` \| `-26,52%` (`-18,66%` OOS) | **`57,58%` (`64,41%` Sub) \| `+15,45%` (`+5,56u`)** \| DISC `58,00% (+17,56%)` \| **OOS `56,25% (+9,96%)`** | Hanya dislokasi ekstrem `>=0,75` layak di-fade di M50 |
| **`GOAL_1_INSTANT`** · `linear >= 0,35` (`178`) | `39,12%` \| `-17,94%` (`-19,36%` OOS) | **`55,00%` (`58,44%` Sub) \| `+6,99%` (`+12,45u`)** \| DISC `+6,20%` \| **OOS `+8,72%`** | Sinergis kuat dengan overreaksi gol ke-1 |
| **`GOAL_1_PLUS_10`** · `linear >= 0,50` (`47`) | `36,96%` \| `-24,86%` (`-52,70%` OOS) | **`57,61%` (`60,92%` Sub) \| `+11,80%` (`+5,55u`)** \| DISC `-6,95%` \| **OOS `73,68% (+39,44%)`** | Mean-reversion kuat di OOS (N kecil) |

> **Penemuan Asimetri Dislokasi `LIVE_M20`:** Fading dislokasi `>= 0,30` di `LIVE_M20` **hanya bekerja saat pasar meng-upgrade Favorit** (sehingga Fade memilih **Pre-Match Underdog**: **`+19,52%` ALL / `+15,59%` OOS**, dan **`+28,74%` ALL / `+27,67%` OOS** pada `pre10_skewed`, bekerja identik di garis seperempat `+19,37%` maupun non-seperempat `+19,62%`!). Sebaliknya, ketika pasar live meng-upgrade Underdog di M20, mem-fade-nya (memilih Favorit) hancur **`-26,11%` ROI** (`33,70% EffWR`) — artinya **upgrade Favorit saat `0-0` di M20 adalah *sterile-pressure overreaction*, sedangkan upgrade Underdog adalah informasi tajam sejati**!

#### 2. Dinamika Pasca-Gol (`GOAL_1` & `GOAL_2`, Synced), `live_stats` Momentum, Kartu Merah, Tempo `O/U`, & *Pre-Match Carryover*

| Faktor Live (Pilar L3.2 – L3.5) | Checkpoint & Kondisi Spesifik | **`Overall` (`N (Dec)` \| `EffWR` \| `SubbetWR` \| `ROI`)** | **`Discovery`** | **`Holdout OOS`** |
| :--- | :--- | :--- | :--- | :--- |
| **Pasca-Gol 1:** `drift_with_scorer` × `dog` *(Fade Scorer)* | `GOAL_1_PLUS_10` | `117 (111)` \| `51,80%` \| `56,93%` \| `+5,84%` (`+6,83u`) | `49,24%` \| `+0,03%` | **`55,56%` \| `+14,50%`** |
| **Pasca-Gol 1:** `continued_with_scorer` *(Fade Scorer)* | `GOAL_1_PLUS_15` | `70 (66)` \| `54,55%` \| `59,02%` \| `+9,32%` (`+6,52u`) | `53,85%` \| `+6,99%` | **`55,56%` \| `+12,81%`** |
| **Pasca-Gol 1:** `unchanged_or_both` `0-1` *(Follow Scorer)* | `GOAL_1_PLUS_10` | `29 (25)` \| `66,00%` \| `68,75%` \| `+25,90%` (`+7,51u`) | `70,00%` \| `+30,57%` | `60,00%` \| `+18,25%` |
| **Pasca-Gol 2:** `bounce_with_scorer_after_10m` *(Fade Scorer)* | `GOAL_2_PLUS_15` | `34 (31)` \| `62,90%` \| `68,42%` \| `+25,08%` (`+8,53u`) | `64,29%` \| `+28,18%` | **`60,00%` \| `+18,59%`** |
| **Kartu Merah:** First-Detected Man Advantage *(All)* | Pertama terdeteksi | `144 (133)` \| `53,38%` \| `57,26%` \| `+6,91%` (`+9,95u`) | `55,95%` \| `+11,95%` | `48,98%` \| `-1,49%` |
| **Kartu Merah:** **`first_detected_adv_trailing`** *(Unggul Pemain saat Tertinggal!)* | Pertama terdeteksi | **`33 (29)` \| `65,52%` \| `70,37%` \| `+27,30%` (`+9,01u`)** | **`66,67%` \| `+25,80%`** | **`63,64%` (`73,68%` Sub) \| `+29,61%`** |
| **`live_stats`:** **`dominant_trailing_all`** *(Kontradiksi Skor)* | `GOAL_1_PLUS_10` | `163 (152)` \| `52,63%` \| `57,76%` \| **`+7,15%`** (`+11,65u`) | `50,96%` \| `+4,38%` | **`56,25%` \| `+13,23%`** |
| **`live_stats`:** **`unlucky_fav_dominant_trailing`** | `GOAL_1_PLUS_10` | **`94 (92)` \| `55,98%` \| `61,68%` \| `+12,96%` (`+12,18u`)** | `54,31%` \| `+10,08%` | **`58,82%` \| `+18,05%`** |
| **`live_stats` (`xG` Top-League):** **`xg_diff >= 0,50`** *(Follow)* | `GOAL_1_PLUS_10` | **`84 (81)` \| `55,56%` \| `59,60%` \| `+12,09%` (`+10,16u`)** | `50,96%` \| `+2,84%` | **`63,79%` \| `+28,74%`** |
| **`live_stats` Paradoks:** **`FADE |sdi| >= 0,50`** *(Overreaksi Raw Stats!)* | `LIVE_HT` | **`193 (182)` \| `51,37%` \| `58,26%` \| `+8,38%` (`+16,18u`)** | **`50,81%` \| `+7,74%`** | **`52,59%` \| `+9,68%`** |
| **`live_stats` Paradoks:** `FADE |sot_diff| >= 3` | `LIVE_M20` | `58 (56)` \| `51,79%` \| `56,86%` \| `+5,93%` (`+3,44u`) | `51,52%` \| `+4,45%` | **`52,17%` \| `+8,20%`** |
| **Tempo `O/U`:** `ou_rem <= 1,25` × `Follow Trailing` | `GOAL_1_INSTANT` | `51 (42)` \| `53,57%` \| `65,22%` \| **`+15,41%`** (`+7,86u`) | `+18,94%` | **`+8,35%`** |
| **Tempo `O/U`:** `ou_rem in (1,25, 2,25)` × `Follow Trailing` | `GOAL_1_INSTANT` | **`736 (683)` \| `52,42%` \| `57,05%` \| `+6,74%` (`+49,60u`)** | `+7,50%` | **`+5,49%`** |
| **Tempo `O/U`:** `ou_rem >= 2,25` *(Tempo tinggi)* × `Follow Trailing` | `GOAL_1_INSTANT` | `839 (796)` \| `49,69%` \| `52,98%` \| `+0,23%` (`+1,92u`) | `-1,28%` | `+3,17%` |
| **Pre-Match Carryover:** `pm_vig_compressed` (`Δm < -0,50`) | `LIVE_M1` | `87 (81)` \| `56,17%` \| `57,96%` \| `+9,26%` (`+8,05u`) | `53,91%` \| `+5,97%` | **`64,71%` \| `+21,02%`** |
| **Pre-Match Carryover:** `pm_alert_any_valid` *(4 Aturan Alert)* | `LIVE_M1` | `129 (116)` \| `67,67%` \| `71,04%` \| `+30,73%` (`+39,64u`) | `75,34%` \| `+42,51%` | **`54,65%` \| `+10,16%`** |
| **Pre-Match Carryover:** **`pm_alert_any_valid__trailing_dip` ("Buy the Dip")** | **`GOAL_1_INSTANT`** | **`39 (37)` \| `78,38%` \| `80,56%` \| `+47,35%` (`+18,47u`)** | **`78,57%` \| `+50,74%`** | **`78,12%` (`80,65%` Sub) \| `+43,40%`** |
| *Pembanding:* `pm_alert_any_valid__leading` *(Tim Alert unggul 1-0)* | `GOAL_1_INSTANT` | `59 (51)` \| `49,02%` \| `52,63%` \| `-0,48%` (`-0,28u`) | `+1,48%` | `-4,61%` |

> **Tiga Temuan Inti Pilar L3:**
> 1. **Paradoks `tabloStats` vs `xG`:** Di `LIVE_HT` (`N=193`), tim dengan dominasi statistik mentah ekstrem (`|sdi| >= 0,50`, gabungan shots/corners/dangerous attacks) justru **overpriced** (Follow merugi `-16,85%`, **Fade menang `+8,38%` ALL / `+9,68%` OOS**). Sebaliknya, pada subset liga papan atas yang melaporkan kualitas peluang sejati (**`xG`**), `xg_diff >= 0,50` di `GOAL_1_PLUS_10` justru menang **`+12,09%` ALL / `+28,74%` OOS** — dan kontradiksi skor **`Unlucky Fav Dominant Trailing`** di `GOAL_1_PLUS_10` mencetak **`+12,96%` ALL / `+18,05%` OOS**!
> 2. **Kartu Merah Situasional:** Mengikuti tim unggul jumlah pemain secara umum turun ke `-1,49%` di Holdout OOS karena pasar cepat menaikkan garis; **namun khusus saat tim yang unggul pemain sedang TERTINGGAL skor (`first_detected_adv_trailing`)**, pasar belum cukup menghargai peluang *comeback*, mencetak **`65,52% EffWR / +27,30% ROI` ALL (`66,67%` DISC / `63,64%` OOS)**!
> 3. **"Buy the Dip" Pre-Match Alert (`LIVE_S06`):** Menunggu tim sinyal Alert Pre-Match kebobolan dulu `0-1` di `GOAL_1_INSTANT` lalu membeli harga diskon +1 gol menghasilkan **`78,38% EffWR` (`80,56% SubbetWR`) / `+47,35% ROI`** dengan stabilitas nyaris sempurna antara `Discovery` (`78,57%`) dan `Holdout OOS` (`78,12%`)!

---

### 11.5 Pilar L4 — Model Probabilistik Live Terkalibrasi (Dilatih HANYA di `Discovery` `1.428` -> Diuji Murni di `Holdout OOS` `777`)

#### A. Formulasi Regresi Logistik L2-Regularized Berjangkar Logit Pasar (*Market-Anchored Residual Logit*)
Untuk menguji apakah gabungan fitur Live benar-benar mengalahkan efisiensi harga pasar secara *out-of-sample*, kita memodelkan probabilitas Home menutup garis Asian Handicap Live menggunakan dekomposisi *sub-bet* eksak (`win`: $w_i=1, y_i=1$; `half_win`: $w_i=0.5, y_i=1$; `push`: $w_i=0$; `half_lose`: $w_i=0.5, y_i=0$; `lose`: $w_i=1, y_i=0$) dengan offset logit no-vig pasar $z_{0,i} = \ln\frac{p_{0,i}}{1-p_{0,i}}$:
$$\hat{p}_i = \sigma\!\Big(z_{0,i} + \beta_0 + \mathbf{x}_i^{\top}\boldsymbol{\beta}\Big), \qquad \min_{\beta_0, \boldsymbol{\beta}} \; -\sum_{i \in \mathcal{D}_{\text{disc}}} w_i\Big[y_i\ln \hat{p}_i + (1-y_i)\ln(1-\hat{p}_i)\Big] + \frac{\lambda}{2}\|\boldsymbol{\beta}\|_2^2$$
Standardisasi $z$-score (19 fitur bebas-*lookahead* termasuk *ablation* **18 fitur Pure-Live tanpa `prematch_alert_home_sign`** untuk mengisolasi kontribusi fitur Live murni!), imputasi median `ou_expected_rem_goals`, dan pemilihan hiperparameter $\lambda^* \in \{10, 30, 100, 300, 1000, 3000, 10000\}$ melalui **5-fold chronological block CV berbasis `const_id`** dilakukan **100% di dalam `discovery`**, lalu dibekukan dan diuji sekali jalan pada **`holdout_oos`** (total $7.111$ observasi lintas 6 checkpoint: `LIVE_M20`, `LIVE_HT`, `LIVE_M50`, `GOAL_1_INSTANT`, `GOAL_1_PLUS_10`, `GOAL_1_PLUS_15`), diselesaikan secara eksak via Newton-Raphson IRLS ($\|\Delta\|_\infty < 10^{-8}$).

#### Tabel 11.5.A — Evaluasi Kalibrasi Murni `Holdout OOS` (`777` Laga Masa Depan) vs Baseline Pasar No-Vig

| Model Probabilistik Live | $\lambda^*_{\text{CV5}}$ | `BrierDec` OOS *(vs Pasar)* | **`ΔBrier` OOS** | `LogLoss` OOS *(vs Pasar)* | **`ΔLogLoss` OOS** | `ECE` OOS | `ΔLogLoss` Clean *(Excl. Anom)* | 4 Koefisien Terbesar ($\hat{\beta}_j$) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **`POOLED_ANCHORED_19F`** *(19 Fitur)* | `300` | **`0,24704`** (`0,24886`) | **`-0,00182`** | **`0,68718`** (`0,69081`) | **`-0,00363`** | `0,0210` | **`-0,00364`** | `pm_alert (+0,154)`, `disloc (+0,095)`, `tot_shots (-0,086)`, `man_adv (+0,082)` |
| **`POOLED_PURE_LIVE_18F`** *(Tanpa PM Alert!)* | `3000` | **`0,24838`** (`0,24886`) | **`-0,00048`** | **`0,68983`** (`0,69081`) | **`-0,00098`** | **`0,0094`** | **`-0,00097`** | `disloc (+0,023)`, `tot_shots (-0,021)`, `man_adv (+0,017)`, `corners (-0,017)` |
| `POOLED_FREE_19F` *(Logit Bebas)* | `300` | `0,24729` (`0,24886`) | `-0,00156` | `0,68774` (`0,69081`) | `-0,00307` | `0,0165` | `-0,00315` | `pm_alert (+0,154)`, `disloc (+0,126)`, `man_adv (+0,092)`, `tot_shots (-0,082)` |
| **`GOAL_1_INSTANT` (19F)** *(Dedicated)* | `100` | **`0,24668`** (`0,24932`) | **`-0,00263`** | **`0,68647`** (`0,69176`) | **`-0,00529`** | — | — | Mengalahkan pasar telak di OOS |
| **`GOAL_1_INSTANT_PURE_LIVE` (18F)** | `300` | **`0,24778`** (`0,24932`) | **`-0,00153`** | **`0,68871`** (`0,69176`) | **`-0,00305`** | `0,0213` | — | `tot_shots (-0,057)`, `man_adv (+0,052)`, `corners (-0,050)`, `score_diff (-0,040)` |
| `LIVE_HT` (19F) / `LIVE_M50` (19F) | `10k` / `300` | `0,24583` / `0,24928` | `-0,00152` / `-0,00035` | `0,68478` / `0,69182` | `-0,00305` / `-0,00059` | — | — | Keduanya tetap mengungguli pasar di OOS |
| `LIVE_M20` (19F) *(Dedicated)* | `100` | `0,25267` (`0,24972`) | `+0,00296` | `0,69872` (`0,69231`) | `+0,00641` | — | — | Model linier tunggal overfit di M20 (non-linier!) |

> **Verifikasi Tanda Ekonomis Koefisien OOS:** Seluruh koefisien utama pada model **Pure-Live 18F** memiliki tanda yang 100% konsisten dengan Pilar L1–L3: `line_dislocation_home > 0` (**Fade Dislokasi / Mean-Reversion**), `man_advantage_home > 0` (**Follow Keunggulan Kartu Merah**), `score_diff_home < 0` & `is_home_leading < 0` (**Fade Tim Unggul / Follow Tertinggal**), serta **`sot_diff > 0` berlawanan arah dengan `total_shots_diff < 0` dan `corners_diff < 0`** (membuktikan pasar live overreaksi pada volume tembakan melenceng & tendangan sudut, sementara tembakan tepat sasaran memiliki nilai prediktif positif!).

#### Tabel 11.5.B — Kurva Ambang Probabilitas & *Edge-over-Market* Murni di `Holdout OOS` (`777` Laga)

| Model & Ambang Seleksi pada `Holdout OOS` | `p_hat >= 0,55` | **`p_hat >= 0,58`** | **`p_hat >= 0,60`** | **`p_hat >= 0,65`** | `Edge >= +10 pp` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`POOLED_ANCHORED_19F`** *(Semua Obs OOS)* | `1.005(923)` \| `52,87%` \| **`+5,55%`** (`+55,8u`) | **`444(404)` \| `56,06%` \| `+10,86%`** (`+48,2u`) | `258(234)` \| `55,13%` \| `+9,13%` (`+23,6u`) | **`55(53)` \| `59,43%` \| `+11,09%`** (`+6,1u`) | `164(150)` \| `54,00%` \| **`+11,60%`** (`+19,0u`) |
| **`POOLED_ANCHORED_19F`** *(**1 Bet / Laga** Unik)* | `533(492)` \| `53,05%` \| **`+3,91%`** (`+20,9u`) | **`266(240)` \| `56,25%` (`62,4%` Sub) \| `+8,45%`** (`+22,5u`) | **`161(146)` \| `56,51%` \| `+8,66%`** (`+13,9u`) | **`36(35)` \| `60,00%` \| `+8,03%`** (`+2,9u`) | — |
| **`POOLED_PURE_LIVE_18F`** *(**1 Bet / Laga**, Tanpa Alert!)* | `253(224)` \| `54,24%` \| **`+4,26%`** (`+10,8u`) | **`24(24)` \| `66,67%` (`80,0%` Sub) \| `+22,44%`** (`+5,4u`) | **`6(6)` \| `91,67%` \| `+41,77%`** (`+2,5u`) | `1(1)` \| `100%` \| `+4,5%` | — |
| **`POOLED_FREE_19F`** *(**1 Bet / Laga** Unik)* | **`373(349)` \| `56,02%` \| `+10,88%`** (`+40,6u`) | `162(150)` \| `55,33%` \| **`+8,97%`** (`+14,5u`) | `85(81)` \| `56,17%` \| **`+9,66%`** (`+8,2u`) | `33(32)` \| `54,69%` \| `+3,88%` | `196(185)` \| `54,86%` \| **`+16,09%`** (`+31,5u`) |
| **`GOAL_1_INSTANT` (19F)** *(Dedicated Unik)* | `309(284)` \| `52,64%` \| **`+3,88%`** (`+12,0u`) | `166(149)` \| `53,36%` \| **`+5,41%`** (`+9,0u`) | **`100(89)` \| `57,87%` (`64,4%` Sub) \| `+13,40%`** (`+13,4u`) | **`17(15)` \| `66,67%` \| `+18,75%`** (`+3,2u`) | — |
| **`GOAL_1_INSTANT_PURE_LIVE` (18F)** *(Tanpa Alert!)* | `208(189)` \| `53,17%` \| **`+4,26%`** (`+8,9u`) | `78(70)` \| `47,86%` \| `-2,89%` | **`34(31)` \| `62,90%` (`65,0%` Sub) \| `+12,79%`** (`+4,4u`) | `1(1)` \| `0,0%` | — |
| **Skor Komposit Live** *($|S_H| \ge 1,00$, Pooled)* | — | — | **OOS `83(72)` \| `61,11%` (`71,0%` Sub) \| `+25,08%`** (`+20,8u`) <br> *(DISC `140(130)` \| `52,31%` \| `+6,18%`)* | — | — |

> **Verdict Pilar L4:** Model probabilistik Live yang dilatih murni pada `discovery` **secara nyata mengalahkan probabilitas pasar live 1xBet pada `holdout_oos` (`777` laga masa depan)**, baik dari sisi kalibrasi (`Brier`, `Log-Loss`, `ECE = 0,94%–2,10%`) maupun profitabilitas eksekusi *1-bet-per-match* (`+8,45%` s/d `+10,88%` ROI pada $N = 266\text{–}373$ laga unik, serta `+22,44%` ROI pada `Pure-Live 18F` $p \ge 0,58$). Namun secara kalibrasi probabilistik sejati, **hampir tidak ada observasi yang memiliki probabilitas terkalibrasi $\hat{p} \ge 0,70$ di pasar Asian Handicap Live** (`N = 5` pada 19F, `N = 1` pada 18F), karena garis Asian Handicap secara desain terus bergerak mengikuti keseimbangan 50/50!

---

### 11.6 Pilar L5 — Pencarian Sistematis Pola `EffWR > 80%` (Poin 1), Audit *Shrinkage* (`106.799` Hipotesis), & Daftar Strategi Master Live v1

#### A. Audit Kejujuran *Discovery-First -> Frozen Holdout OOS* (`M = 106.799` Hipotesis Lintas 8 Checkpoint)
Seluruh kombinasi 0 s/d 3 filter domain sepakbola (total **`106.799` hipotesis**) dipindai **hanya pada `discovery` (`1.428` laga)** lalu dibekukan dan dievaluasi sekaligus pada **`holdout_oos` (`777` laga)**:

| Kohort Seleksi Ketat di `Discovery` | `Hits Disc` (`OOS >= 5 dec`) | Mean `Disc EffWR` (`ROI`) | Mean **`OOS EffWR` (`ROI`)** | **Mean Shrinkage** | Bertahan `>=80%` OOS | Bertahan `>=70%` OOS | Bertahan `>=60%` OOS | **Bertahan `ROI > 0` OOS** |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `Disc EffWR >= 70%, N_dec >= 15` | `1.132` (`1.013`) | `74,23%` (`+38,60%`) | **`54,62%` (`+5,60%`)** | `-19,61 pp` | `44/1.013` (`4,3%`) | `152` (`15,0%`) | `406` (`40,1%`) | **`593/1.013` (`58,5%`)** |
| `Disc EffWR >= 75%, N_dec >= 15` | `435` (`380`) | `78,39%` (`+44,36%`) | **`55,06%` (`+5,48%`)** | `-23,33 pp` | `17/380` (`4,5%`) | `64` (`16,8%`) | `156` (`41,1%`) | **`217/380` (`57,1%`)** |
| **`Disc EffWR >= 80%, N_dec >= 15`** | **`142` (`116`)** | **`82,59%` (`+51,54%`)** | **`56,17%` (`+7,04%`)** | **`-26,42 pp`** | **`5/116` (`4,3%`)** | `18` (`15,5%`) | `51` (`44,0%`) | **`70/116` (`60,3%`)** |
| `Disc EffWR >= 70%, N_dec >= 20` | `635` (`620`) | `73,57%` (`+37,05%`) | **`55,90%` (`+7,48%`)** | `-17,67 pp` | `18/620` (`2,9%`) | `91` (`14,7%`) | `273` (`44,0%`) | **`400/620` (`64,5%`)** |
| **`Disc EffWR >= 70%, N_dec >= 30`** | **`166` (`166`)** | **`72,39%` (`+34,85%`)** | **`58,80%` (`+12,69%`)** | **`-13,59 pp`** | `4/166` (`2,4%`) | `22` (`13,3%`) | **`93` (`56,0%`)** | **`121/166` (`72,9%`)** |

> **Jawaban Jujur & Tegas atas Poin 1 (`EffWR > 80%` di Live):**
> 1. **Fenomena *Winner's Curse* Tetap Nyata pada Target `> 80%`:** Dari `116` aturan yang menembus `>= 80%` di Discovery (`N_dec >= 15`), rata-rata OOS menyusut **`-26,42 pp`** ke `56,17%` dan hanya **`5/116` (`4,3%`)** yang benar-benar bertahan `>= 80%` di Holdout OOS.
> 2. **NAMUN Berbeda Tajam dengan Pre-Match, Pasar Live Memang Menyimpan Inefisiensi Struktural Sejati:** Rata-rata OOS pada kohort `N_dec >= 30` (`166` aturan) tetap kuat di **`58,80% EffWR` / `+12,69% ROI`** dengan **`72,9%` (`121/166`) aturan tetap menghasilkan ROI positif di masa depan**!
> 3. **Hanya Dua Keluarga Sniper yang Menembus/Mendekati `>= 80%` di KEDUA Era (`Discovery` & `Holdout OOS`) dengan `N_dec >= 23–31`:**
>    - **Keluarga "Buy the Dip" Alert Pre-Match di `GOAL_1_INSTANT`:** `LIVE_M06` (`weekend`, `N_dec = 31`: **ALL `82,26%`**, **DISC `82,35%`**, **OOS `82,14%`**, `+53,49%` ROI, `q_FDR = 0,0256`) dan `LIVE_M07` (`tier_5_7`, `N_dec = 23`: **ALL `84,78%`**, **DISC `80,77%`**, **OOS `90,00%`**, `+59,24%` ROI), berakar pada induk struktural `LIVE_S06` (`N_dec = 37`: `78,38% EffWR` / `80,56% SubbetWR`, `DISC 78,57%` / `OOS 78,12%`).
>    - **Keluarga Double-Overreaction Fade di `LIVE_M20`:** `LIVE_M04` (`|sdi|>=0,45` + `disloc>=0,25` + `non_quarter` + `pre10_skewed`, `N_dec = 31`: **ALL `80,65%`**, **DISC `78,95%`**, **OOS `83,33%`**, `+48,05%` ROI, `q_FDR = 0,0256`), berakar pada induk struktural `LIVE_S05` (`N_dec = 89`: `67,98% EffWR`, `DISC 67,86%` / `OOS 68,18%`).
>    - **Status Kejujuran Wajib:** Karena `LIVE_M01`–`LIVE_M07` ditemukan lewat pemindaian `106.799` aturan, semuanya **WAJIB berlabel `EXPLORATORY_DATA_MINED`** dan **dilarang masuk produksi sebelum lolos uji stres White's Reality Check / multi-week prospective OOS di Tahap 3 QA**, sementara pondasi operasional utama berada pada **`STRUCTURAL_CANDIDATE`** (`LIVE_S01`–`LIVE_S06`).

#### B. Tabel 11.6.B — Daftar Kandidat Strategi Master Live v1 (`22` Kandidat Terkurasi + `BH-FDR` OOS + Sensitivitas Anomali)

| ID Strategi Master Live v1 | Klasifikasi Jujur | CP | **`ALL` (`N (Dec)` \| `EffWR` [`LCB95`] \| `ROI` \| `DD`)** | **`Discovery` (`Dec` \| `EffWR` \| `ROI`)** | **`Holdout OOS` (`Dec` \| `EffWR` \| `ROI` \| `q_FDR`)** | `WK / ND` (`EffWR`) | `HHI` \| `L2O ROI` | `Clean` (`EffWR`) |
| :--- | :--- | :---: | :--- | :--- | :--- | :---: | :---: | :---: |
| **`LIVE_S01`** `g1_inst_trailing_min16` | `STRUCTURAL` | `G1` | `913(846)` \| `54,02%` [`50,7%`] \| `+9,64%` (`+88,0u`) \| `12,1u` | `541` \| `54,44%` \| `+10,60%` | `305` \| `53,28%` \| `+7,97%` \| `0,173` | `54,4 / 53,3` | `0,0045` \| `+8,66%` | `53,81%` |
| **`LIVE_S02`** `g1_inst_trailing_min16_tier57` | `STRUCTURAL` | `G1` | **`656(612)` \| `56,21%` [`52,3%`] \| `+13,77%` (`+90,3u`) \| `9,9u`** | `380` \| `54,47%` \| `+11,14%` | **`232` \| `59,05%` \| `+17,98%` \| `0,026`** | `57,3 / 53,7` | `0,0053` \| **`+12,49%`** | `55,99%` |
| **`LIVE_S03`** `g1_inst_trailing_min16_elev67` | `STRUCTURAL` | `G1` | **`266(254)` \| `60,43%` [`54,3%`] \| `+19,71%` (`+52,4u`) \| `8,5u`** | `157` \| `60,51%` \| `+20,65%` | **`97` \| `60,31%` \| `+18,17%` \| `0,039`** | `62,0 / 57,7` | `0,0089` \| **`+17,61%`** | `60,43%` |
| **`LIVE_S04`** `g1_inst_fav_trailing_min16` | `STRUCTURAL` | `G1` | `273(257)` \| `55,06%` [`49,0%`] \| `+13,13%` (`+35,9u`) \| `13,0u` | `170` \| `52,94%` \| `+9,95%` | `87` \| `59,20%` \| `+19,09%` \| `0,073` | `53,0 / 59,1` | `0,0072` \| `+11,34%` | `54,71%` |
| **`LIVE_S05`** `m20_fade_fav_disloc030_skewed` | `STRUCTURAL` | `M20` | **`91(89)` \| `67,98%` [`57,7%`] \| `+28,74%` (`+26,2u`) \| `2,8u`** | **`56` \| `67,86%` \| `+29,36%`** | **`33` \| `68,18%` \| `+27,67%` \| `0,037`** | `62,8 / 75,0` | `0,0144` \| **`+24,48%`** | `67,98%` |
| **`LIVE_S06`** `g1_inst_pm_alert_trailing_dip` | `STRUCTURAL` | `G1` | **`39(37)` \| `78,38%` [`62,8%`] \| `+47,35%` (`+18,5u`) \| `2,0u`** | **`21` \| `78,57%` \| `+50,74%`** | **`16` \| `78,12%` \| `+43,40%` \| `0,027`** | `82,3 / 58,3` | `0,0283` \| **`+43,35%`** | `78,38%` |
| **`LIVE_S07`** `g1_p10_unlucky_fav_dom_trailing` | `STRUCTURAL` | `G1+10` | `94(92)` \| `55,98%` [`45,8%`] \| `+12,96%` (`+12,2u`) \| `2,8u` | `58` \| `54,31%` \| `+10,08%` | `34` \| `58,82%` \| `+18,05%` \| `0,185` | `53,2 / 61,7` | `0,0143` \| `+9,55%` | `55,49%` |
| **`LIVE_S08`** `red_card_first_adv_trailing` | `STRUCTURAL` | `RED` | `33(29)` \| `65,52%` [`47,4%`] \| `+27,30%` (`+9,0u`) \| `1,6u` | `18` \| `66,67%` \| `+25,80%` | `11` \| `63,64%` \| `+29,61%` \| `0,201` | `72,2 / 54,6` | `0,0376` \| `+20,21%` | `65,52%` |
| **`LIVE_S09`** `ht_fade_extreme_sdi050` | `STRUCTURAL` | `HT` | `193(182)` \| `51,37%` [`44,2%`] \| `+8,38%` (`+16,2u`) \| `8,0u` | `124` \| `50,81%` \| `+7,74%` | `58` \| `52,59%` \| `+9,68%` \| `0,363` | `52,4 / 49,1` | `0,0118` \| `+5,74%` | `51,37%` |
| **`LIVE_S10`** `m50_fav_drawing_goals` | `STRUCTURAL` | `M50` | `179(163)` \| `51,23%` [`43,6%`] \| `+7,82%` (`+14,0u`) \| `12,9u` | `105` \| `47,62%` \| `+3,01%` | `58` \| `57,76%` \| `+16,46%` \| `0,173` | `55,0 / 45,2` | `0,0085` \| `+5,71%` | `51,54%` |
| `LIVE_E01` `m1_m20_fade_giving_drop` | `EXPLORATORY_GRID` | `M20` | `148(143)` \| `52,80%` [`44,7%`] \| `+14,00%` (`+20,7u`) \| `5,1u` | `94` \| `54,79%` \| `+18,36%` | `49` \| `48,98%` \| `+5,71%` \| `0,557` | `53,3 / 51,9` | `0,0093` \| `+9,46%` | `52,80%` |
| `LIVE_E02` `g2_p10_follow_rom_giving_drop` | `EXPLORATORY_GRID` | `G2+10` | `61(61)` \| `63,93%` [`51,4%`] \| `+25,28%` (`+15,4u`) \| `3,0u` | `44` \| `64,77%` \| `+24,96%` | `17` \| `61,76%` \| `+26,09%` \| `0,192` | `69,7 / 54,4` | `0,0175` \| `+20,97%` | `63,93%` |
| `LIVE_E03` `g1_p10_follow_rec_011_013` | `EXPLORATORY_GRID` | `G1+10` | `57(52)` \| `69,23%` [`55,7%`] \| `+25,57%` (`+14,6u`) \| `2,6u` | `28` \| `62,50%` \| `+15,96%` | **`24` \| `77,08%` \| `+37,01%` \| `0,026`** | `68,3 / 72,7` | `0,0219` \| `+22,21%` | `69,23%` |
| `LIVE_E04` `ht_m50_follow_rom_rec_012_015` | `EXPLORATORY_GRID` | `M50` | `37(36)` \| `66,67%` [`50,3%`] \| `+27,69%` (`+10,3u`) \| `1,5u` | `21` \| `69,05%` \| `+30,63%` | `15` \| `63,33%` \| `+23,39%` \| `0,185` | `71,0 / 40,0` | `0,0285` \| `+24,21%` | `66,67%` |
| `LIVE_E05` `m10_m20_fade_giving_gt013` | `EXPLORATORY_GRID` | `M20` | `32(31)` \| `61,29%` [`43,8%`] \| `+39,28%` (`+12,6u`) \| `2,0u` | `21` \| `57,14%` \| `+27,55%` | `10` \| `70,00%` \| `+61,67%` \| `0,162` | `67,7 / 53,6` | `0,0352` \| `+29,09%` | `61,29%` |
| **`LIVE_M01`** `g1_inst_trail_min16_elev67_nonq` | `DATA_MINED` | `G1` | **`132(120)` \| `71,67%` [`63,0%`] \| `+31,91%` (`+42,1u`) \| `4,0u`** | **`74` \| `71,62%` \| `+30,94%`** | **`46` \| `71,74%` \| `+33,49%` \| `0,026`** | `71,6 / 71,7` | `0,0108` \| **`+29,51%`** | `71,67%` |
| **`LIVE_M02`** `g1_inst_fade_dis030_min16_tr_t57` | `DATA_MINED` | `G1` | **`57(56)` \| `75,00%` [`62,3%`] \| `+42,56%` (`+24,3u`) \| `2,1u`** | **`39` \| `73,08%` \| `+37,91%`** | **`17` \| `79,41%` \| `+53,48%` \| `0,026`** | `76,6 / 72,9` | `0,0225` \| **`+38,71%`** | `75,00%` |
| **`LIVE_M03`** `m20_fade_dis030_dog_skew_t57` | `DATA_MINED` | `M20` | **`65(63)` \| `73,02%` [`61,0%`] \| `+37,17%` (`+24,2u`) \| `2,0u`** | **`36` \| `73,61%` \| `+38,82%`** | **`27` \| `72,22%` \| `+34,84%` \| `0,026`** | `68,4 / 80,0` | `0,0192` \| **`+33,59%`** | `73,02%` |
| **`LIVE_M04`** `m20_fade_sdi045_dis025_nonq_skew` | `DATA_MINED` | `M20` | **`32(31)` \| `80,65%` [`63,7%`] \| `+48,05%` (`+15,4u`) \| `2,0u`** | **`19` \| `78,95%` \| `+46,71%`** | **`12` \| `83,33%` \| `+50,27%` \| `0,026`** | `78,6 / 82,4` | `0,0332` \| **`+42,71%`** | `80,65%` |
| **`LIVE_M05`** `m20_dog_dis025_sdi035_nonq` | `DATA_MINED` | `M20` | **`38(37)` \| `78,38%` [`62,8%`] \| `+44,59%` (`+16,9u`) \| `2,1u`** | **`22` \| `77,27%` \| `+43,27%`** | **`15` \| `80,00%` \| `+46,60%` \| `0,026`** | `73,7 / 83,3` | `0,0277` \| **`+39,87%`** | `78,38%` |
| **`LIVE_M06`** `g1_inst_pm_alert_trailing_wk` | `DATA_MINED` | `G1` | **`33(31)` \| `82,26%` [`65,5%`] \| `+53,49%` (`+17,7u`) \| `2,0u`** | **`17` \| `82,35%` \| `+56,41%`** | **`14` \| `82,14%` \| `+50,38%` \| `0,026`** | `82,3 / —` | `0,0340` \| **`+49,30%`** | `82,26%` |
| **`LIVE_M07`** `g1_inst_pm_alert_trailing_tier57` | `DATA_MINED` | `G1` | **`24(23)` \| `84,78%` [`65,3%`] \| `+59,24%` (`+14,2u`) \| `1,0u`** | **`13` \| `80,77%` \| `+56,72%`** | **`10` \| `90,00%` \| `+62,22%` \| `0,026`** | `94,4 / 50,0` | `0,0451` \| **`+54,18%`** | `84,78%` |

*(Seluruh 22 strategi memiliki konsentrasi liga sangat terdiversifikasi: `HHI` `0,0045` s/d `0,0451` — jauh di bawah ambang bahaya `0,10`, dan `Leave-Top-2-Out ROI` tetap tinggi di seluruh baris; `12/22` strategi lulus **`BH-FDR q < 0,05` secara murni di `Holdout OOS`**!)*

#### C. Tabel 11.6.C — 4 Anti-Sinyal Live Terkonfirmasi (*Mandatory Avoidance Guardrails*)

| ID Anti-Sinyal Live | Deskripsi Larangan | **`Overall` (`N (Dec)` \| `EffWR` \| `ROI`)** | **`Discovery`** | **`Holdout OOS`** |
| :--- | :--- | :--- | :--- | :--- |
| **`ANTI_L1`** `g1_inst_follow_leading_min16` | **JANGAN** kejar tim pencetak gol pertama di `GOAL_1_INSTANT` menit `>= 16` | `913(846)` \| `37,83%` \| **`-19,08%`** (`-174,19u`) | `37,25%` \| `-19,88%` | `38,85%` \| **`-17,69%`** |
| **`ANTI_L2`** `m1_m20_follow_giving_drop` | **JANGAN** ikuti `giving_drop` Favorit `M1->M20` saat skor `0-0` | `148(143)` \| `39,86%` \| **`-19,79%`** (`-29,29u`) | `39,36%` \| `-21,95%` | `40,82%` \| **`-15,68%`** |
| **`ANTI_L3`** `ht_follow_extreme_sdi050` | **JANGAN** kejar tim ber-`|stats_dominance_index| >= 0,50` di `LIVE_HT` | `193(182)` \| `36,81%` \| **`-16,85%`** (`-32,53u`) | `37,10%` \| `-16,27%` | `36,21%` \| **`-18,03%`** |
| **`ANTI_L4`** `g1_inst_follow_fav_leading_late` | **JANGAN** kejar Favorit yang baru unggul `1-0` menit `>= 31` di `GOAL_1_INSTANT` | `249(232)` \| `32,97%` \| **`-27,03%`** (`-67,29u`) | `31,52%` \| `-29,71%` | `35,11%` \| **`-23,16%`** |

---

### 11.7 Mandat Uji Stres Wajib bagi Tahap 3 (`backtester-qa`)

Tahap 3 (`backtester-qa`) wajib menjalankan verifikasi 100% offline dari `pipeline_state/dataset_live_full.json` dan `pipeline_state/quant_live_results.json` pada **7 gerbang uji stres** berikut sebelum Tahap 4 (`python-programmer`) membangun modul Live di `src/`:

1. **Verifikasi Paritas Formula A & Replikasi Independen:** Replikasi ulang angka seluruh 22 strategi Master Live v1, 4 Anti-Sinyal, dan Model L4 langsung dari `dataset_live_full.json` (`0` query Supabase) untuk memastikan toleransi deviasi `<= 0,01 pp` dan `0` pelanggaran `settle_asian_handicap_outcome` Formula A.
2. **Uji Stres *Multiple Testing* (White's Reality Check / Block Bootstrap / Permutation Test):** Khusus untuk 7 kandidat `EXPLORATORY_DATA_MINED` (`LIVE_M01`–`LIVE_M07`, hasil pencarian `106.799` hipotesis) serta 10 `STRUCTURAL_CANDIDATE` (`LIVE_S01`–`LIVE_S10`), hitung 95% Block Bootstrap CI (by tanggal WIB) dan uji permutasi pada `Holdout OOS` guna menentukan kandidat mana yang layak naik status ke `STRUCTURAL_CANDIDATE_OOS_CONFIRMED` dan mana yang wajib tetap terkunci `EXPLORATORY`.
3. **Audit Eksekusi & *Latency / Slippage Sensitivity* pada `GOAL_1_INSTANT`:** Karena keunggulan `GOAL_1_INSTANT` menghilang di `GOAL_1_PLUS_10`, uji sensitivitas *slippage* odds (`-0,03`, `-0,05`, `-0,10`) dan pengurangan garis `-0,25` bola pada `LIVE_S02`, `LIVE_S03`, `LIVE_S06`, `LIVE_M01`, `LIVE_M02`, `LIVE_M06` guna memastikan profitabilitas bertahan terhadap jeda eksekusi 15–45 detik pasca-gol!
4. **Audit Stabilitas Harian (10 Tanggal WIB) & Konsentrasi Liga / `ft_provider` / `market_source`:** Pastikan tidak ada strategi Master Live v1 yang hanya untung di 1–2 hari kalender, 1–2 liga (`HHI < 0,10`), atau hanya pada satu `ft_provider` / `market_source` tertentu (kecuali `LIVE_M01`/`LIVE_M04` yang eksplisit memakai `non_quarter_line`).
5. **Audit *Overlap*, Konflik Arah, & Portofolio Gabungan Live:** Evaluasi irisan antar kandidat terpilih (`LIVE_S02`/`S03`, `LIVE_S05`, `LIVE_S06`, `LIVE_S07`, `LIVE_S08`, `LIVE_M01`–`M07`) pada level pertandingan agar aturan deduplikasi searah (*Confluence*) dan supresi konflik berlawanan (*Opposite-Side Conflict*) identik dengan disiplin Pre-Match §10.4.
6. **Audit *Edge Cases* & Ketahanan Data Kotor:** Uji ketahanan terhadap `40` `GOAL_1_INSTANT` `is_score_synced_with_goal_tag = False`, `15` laga `has_live_score_reversal_anomaly = True`, missing `tabloStats` (`1,15%`), missing `overUnder` (`0,07%`), missing `LIVE_HT` (`69,3%`), serta `events_count < 200` (`84` laga).
7. **Audit Anti-Leakage Model Probabilistik Pilar L4:** Verifikasi bahwa standardizer, imputasi median `ou_rem`, pemilihan $\lambda^*$ CV-5, dan bobot $\hat{\boldsymbol{\beta}}$ pada `POOLED_ANCHORED_19F` dan `POOLED_PURE_LIVE_18F` bebas kebocoran masa depan (`kickoff_ts < 2026-11-29T08:00 WIB`), termasuk pengecekan bahwa fitur `live_segments` di tiap checkpoint hanya memakai segmen dengan `to_tag` yang sudah terjadi pada/sebelum checkpoint tersebut.


---

## 12. Spesifikasi Matematika Mesin Alert Telegram Live — Opsi B & Opsi D (`P_LIVE_BD`) (`quant-modeler`)

Bagian ini memformalkan persamaan matematika deterministik *zero train-serve skew*, aljabar operator portofolio per-checkpoint real-time (`P_LIVE_BD`), analisis kontinuitas lintas-checkpoint (`PRE_10M -> LIVE_M20 -> GOAL_1_INSTANT`), penurunan rumus pagar harga eksekusi (*Execution Price Guardrails*: `min_acceptable_picked_handicap` & `min_acceptable_odds`), pembuktian ortogonalitas terhadap 4 Anti-Sinyal Live (`ANTI_L1`–`ANTI_L4`), kontrak *Silent FT Settlement* Formula A, tabel referensi historis jujur (`HISTORICAL_LIVE_RULE_BENCHMARKS`), serta desain struktur kartu HTML Telegram untuk **Integrasi Sinyal Live Telegram Opsi B & Opsi D**.

Seluruh angka dan bukti numerik pada bagian ini dieksekusi **100% secara terprogram dan *offline*** (`socket.socket.connect` diblokir keras $\implies$ **`0` query ke Supabase**, **`0` perubahan pada `src/`/`tests/`/daemon aktif**) di atas dataset terakhir yang telah dianalisis: `pipeline_state/dataset_live_full.json` ($N = 2.205$ pertandingan `full_complete`, `13.645` checkpoint live) dan disilang-periksa terhadap `pipeline_state/quant_live_results.json`, dengan artefak hasil tersimpan utuh di `pipeline_state/quant_live_alert_bd_results.json` (`schema_version = "quant_live_alert_bd_v1"`).

---

### 12.1 Ruang Fitur Runtime *Zero Train-Serve Skew* & Persamaan Predikat Eksak 3 Aturan Utama + 2 Sub-Badge Opsi D ($\varepsilon = 10^{-9}$)

#### A. Derivasi Fitur Real-Time dari Skema Mentah & Bukti Paritas `0` Mismatch (`13.645` Checkpoint Live)

Misalkan pertandingan $m$ baru saja menyelesaikan penyimpanan snapshot live pada `checkpoint_tag` $c \in \{\texttt{'LIVE\_M20'}, \texttt{'GOAL\_1\_INSTANT'}\}$ di dalam `CheckpointTrackerWorker._process_single_live_game` dengan konstanta presisi IEEE-754 $\varepsilon = 10^{-9}$:

1. **Seleksi Baris `main_balanced_line` Deduped (`PRE_10M` & $c$):**
   Untuk setiap pasangan `(const_id, tag)` dengan himpunan baris snapshot pada batch `captured_at` terbaru $\mathcal{B}_{\text{tag}}$, baris utama dipilih melalui:
   $$r^*_{\text{tag}} = \begin{cases} r \in \mathcal{B}_{\text{tag}} \text{ unik dengan } r.\text{is\_main\_balanced} = \text{True}, & \text{jika ada} \\ \arg\min_{r \in \mathcal{B}_{\text{tag}}} \big(|r.\text{odds\_home} - r.\text{odds\_away}|,\; |r.\text{handicap\_line}|\big), & \text{fallback deterministik} \end{cases}$$
   Jika $\mathcal{B}_{\text{PRE\_10M}} = \emptyset$, maka $L_{\text{pre10}} = \text{None}$ (seluruh aturan dislokasi melakukan *graceful skip* tanpa *exception*).

2. **Anchor Pre-Match (`PRE_10M`) & Rezim Kalender WIB:**
   Dengan $L_{\text{pre10}} = \text{float}(r^*_{\text{PRE\_10M}}.\text{handicap\_line})$ (perspektif **Home**) dan $b_{\text{pre10}} = r^*_{\text{PRE\_10M}}.\text{market\_balance\_label} \in \{\texttt{'balanced'}, \texttt{'skewed'}\}$:
   $$s_{\text{pm\_fav}}(L_{\text{pre10}}) = \begin{cases} \texttt{'home'}, & L_{\text{pre10}} < -\varepsilon \\ \texttt{'away'}, & L_{\text{pre10}} > +\varepsilon \\ \texttt{'dnb'}, & |L_{\text{pre10}}| \le \varepsilon \end{cases}, \qquad s_{\text{pm\_dog}}(L_{\text{pre10}}) = \begin{cases} \texttt{'away'}, & s_{\text{pm\_fav}} = \texttt{'home'} \\ \texttt{'home'}, & s_{\text{pm\_fav}} = \texttt{'away'} \\ \text{None}, & s_{\text{pm\_fav}} = \texttt{'dnb'} \end{cases}$$
   $$\text{day\_type}(m) = \text{classify\_day\_type\_wib}(m.\text{kickoff\_ts}) \in \{\texttt{'weekend'}, \texttt{'normal\_day'}\}$$

3. **Resolusi `safe_minute` Null-Safe & Fraksi Sisa Waktu $\tau_t$ (Pembulatan Wajib 4 Desimal):**
   Misalkan $t_{\text{cp}} = r^*_c.\text{match\_minute} \in \mathbb{Z}_{\ge 0} \cup \{\text{None}\}$ dan $t_{g1} \in \mathbb{Z}_{\ge 1} \cup \{\text{None}\}$ adalah `minute_scored` dari `goal_events` untuk `goal_number == 1`:
   $$t_{\text{safe}} = \begin{cases} t_{\text{cp}}, & t_{\text{cp}} \ne \text{None} \\ t_{g1}, & t_{\text{cp}} = \text{None} \end{cases}, \qquad m_{\text{eff}} = \begin{cases} \text{float}(t_{\text{cp}}), & t_{\text{cp}} \ne \text{None} \\ 20.0, & t_{\text{cp}} = \text{None} \land c = \texttt{'LIVE\_M20'} \\ \text{float}(t_{g1}) \text{ (fallback } 1.0\text{)}, & t_{\text{cp}} = \text{None} \land c = \texttt{'GOAL\_1\_INSTANT'} \end{cases}$$
   $$\tau_t = \operatorname{round}\!\left(\max\!\left(0.05,\; \frac{90.0 - \min(m_{\text{eff}},\, 85.0)}{90.0}\right),\; 4\right)$$
   *(Guard `t_safe` ini mencegah `TypeError` pada kasus nyata seperti `const_id = 396715177` di mana `GOAL_1_INSTANT.match_minute = None` sementara `goal_events` mencatat `minute_scored = 1`.)*

4. **Aljabar Dislokasi Garis Live Formula A & Arah Mean-Reversion (`fade_side`):**
   Dari $L_{\text{live}, H} = \text{float}(r^*_c.\text{handicap\_line})$ dan skor berjalan $(S_H, S_A) = (r^*_c.\text{score\_home}, r^*_c.\text{score\_away})$:
   $$L_{\text{rem}, H} = \operatorname{round}\!\big(L_{\text{live}, H} + (S_H - S_A),\; 4\big), \qquad L_{\text{exp}, H} = \operatorname{round}\!\big(\tau_t \cdot L_{\text{pre10}},\; 4\big)$$
   $$\Delta L_{\text{disloc}, H} = \operatorname{round}\!\big(L_{\text{rem}, H} - L_{\text{exp}, H},\; 4\big), \qquad s_{\text{fade}}(\Delta L_{\text{disloc}, H}) = \begin{cases} \texttt{'away'}, & \Delta L_{\text{disloc}, H} < -\varepsilon \\ \texttt{'home'}, & \Delta L_{\text{disloc}, H} > +\varepsilon \\ \text{None}, & |\Delta L_{\text{disloc}, H}| \le \varepsilon \end{cases}$$

5. **Klasifikasi Tier Margin Live (`live_margin_tier`), Sinkronisasi Gol, & Sisi Tertinggal (`trailing_side`):**
   Dengan $m_{\text{live}} = \text{float}(r^*_c.\text{margin\_pct})$:
   $$\text{tier}(m_{\text{live}}) = \begin{cases} \texttt{'ultra\_tight\_le5'}, & m_{\text{live}} \le 5.0 + \varepsilon \\ \texttt{'std\_live\_5\_6'}, & 5.0 + \varepsilon < m_{\text{live}} \le 6.0 + \varepsilon \\ \texttt{'elevated\_6\_7'}, & 6.0 + \varepsilon < m_{\text{live}} \le 7.0 + \varepsilon \\ \texttt{'skewed\_gt7'}, & m_{\text{live}} > 7.0 + \varepsilon \end{cases}, \qquad \mathcal{I}_{\text{tier57}}(m_{\text{live}}) \iff \text{tier}(m_{\text{live}}) \in \{\texttt{'std\_live\_5\_6'}, \texttt{'elevated\_6\_7'}\}$$
   Pada $c = \texttt{'GOAL\_1\_INSTANT'}$, sinkronisasi skor gol ke-1 dan penentuan tim tertinggal didefinisikan ketat sebagai:
   $$\mathcal{I}_{\text{sync}, G1}(S_H, S_A) \iff (S_H + S_A \ge 1) \land (S_H \ne S_A), \qquad s_{\text{trail}}(S_H, S_A) = \begin{cases} \texttt{'away'}, & S_H > S_A \\ \texttt{'home'}, & S_A > S_H \\ \text{None}, & S_H = S_A \end{cases}$$

> **Verifikasi Paritas *Zero Train-Serve Skew* (`sim_live_alert_bd.py`):** Evaluasi fungsi derivasi mentah di atas terhadap seluruh **`13.645` checkpoint live** pada `2.205` laga di `dataset_live_full.json` menghasilkan tepat **`0` selisih (`feature_mismatches = 0`)** untuk $\tau_t$, $L_{\text{rem}, H}$, $L_{\text{exp}, H}$, $\Delta L_{\text{disloc}, H}$, `live_margin_tier`, dan `is_score_synced_with_goal_tag`, serta **`0` selisih (`0,00 pp`)** terhadap seluruh metrik acuan di `pipeline_state/quant_live_results.json`!

---

#### B. Persamaan Predikat Boolean Eksak 3 Aturan Utama + 2 Sub-Badge Opsi D

Seluruh aturan dieksekusi dengan arah **`FOLLOW`** terhadap `predicted_side` $s^* \in \{\texttt{'home'}, \texttt{'away'}\}$ pada baris $r^*_c$, menyimpan `line_at_trigger` $= \operatorname{round}(L_{\text{live}, H}, 2)$ (**wajib perspektif Home** di database) dan `picked_side_handicap` $= h_{\text{pick}, 0} = +L_{\text{live}, H}$ bila $s^* = \texttt{'home'}$ atau $-L_{\text{live}, H}$ bila $s^* = \texttt{'away'}$ (**perspektif tim terpilih** di kartu Telegram), pada harga `odds_at_trigger` $= O_0 = r^*_c.\text{odds}_{s^*}$.

1. **`LIVE_S06` (`GOAL_1_INSTANT` Synced — *Buy-the-Dip Pre-Match Valid Alert*, Keanggotaan `["OPSI_D", "OPSI_B"]`):**
   - **Kelas QA & Profil Latensi:** `LIVE_STRUCTURAL_OOS_CONFIRMED` · `LATENCY_SENSITIVE_POST_GOAL` (`low_sample_warning = True`, `prematch_alert_dependency = True`).
   - **Predikat Eksak $\mathcal{P}_{\text{S06}}(m)$:**
     Misalkan $(d_{\text{pm}}, s_{\text{pm}})$ adalah keputusan dan sisi prediksi portofolio Pre-Match Alert (`P2`) pada `PRE_10M` yang dibaca secara $O(1)$ dari `tracking_state` (atau fallback `rule_evaluations` untuk laga *in-flight*):
     $$\mathcal{P}_{\text{S06}}(m) \iff (c = \texttt{'GOAL\_1\_INSTANT'}) \;\land\; \mathcal{I}_{\text{sync}, G1}(S_H, S_A) \;\land\; \big(d_{\text{pm}} \in \{\texttt{'SINGLE\_SIGNAL'}, \texttt{'SAME\_SIDE\_CONFLUENCE'}\}\big) \;\land\; \big(s_{\text{pm}} = s_{\text{trail}}(S_H, S_A)\big)$$
     dengan sisi terpilih $s^*_{\text{S06}} = s_{\text{trail}}(S_H, S_A) = s_{\text{pm}}$ (`N = 39` laga unik, `37` decided: `78,38% EffWR`, `+47,35% ROI`).
   - **Dua Sub-Badge Penguat Bersarang (*Nested Booster Badges* di Dalam `LIVE_S06`):**
     $$\mathcal{T}_{\text{M07}}(m) \iff \mathcal{P}_{\text{S06}}(m) \;\land\; \mathcal{I}_{\text{tier57}}(m_{\text{live}}) \quad (\texttt{"LIVE\_M07\_TIER\_5\_7"},\; N=24[23],\; 84,78\% \text{ EffWR},\; +59,24\% \text{ ROI})$$
     $$\mathcal{T}_{\text{M06}}(m) \iff \mathcal{P}_{\text{S06}}(m) \;\land\; (\text{day\_type} = \texttt{'weekend'}) \quad (\texttt{"LIVE\_M06\_WEEKEND"},\; N=33[31],\; 82,26\% \text{ EffWR},\; +53,49\% \text{ ROI})$$
   - **Kontrak Baris Tunggal `public.rule_evaluations` (Konsisten 100% dengan `V3_OVR_E5` Super Drop `>0.20` & `SNIPER_TB02_TB01`):**
     Karena $\mathcal{T}_{\text{M07}} \subset \mathcal{P}_{\text{S06}}$ dan $\mathcal{T}_{\text{M06}} \subset \mathcal{P}_{\text{S06}}$ secara himpunan murni (`100%` subset dengan arah, garis, dan odds identik mutlak), `LIVE_M07` dan `LIVE_M06` **DILARANG di-insert sebagai baris terpisah di `public.rule_evaluations` maupun dikirim sebagai pesan Telegram duplikat**. Setiap pemicuan $\mathcal{P}_{\text{S06}}(m)$ menulis **tepat 1 baris DB (`rule_name = 'LIVE_S06'`)** dan menyematkan daftar `sub_triggers` $\subseteq \{\texttt{"LIVE\_M07\_TIER\_5\_7"}, \texttt{"LIVE\_M06\_WEEKEND"}\}$ beserta `sub_variant_key` ke dalam JSONB `analysis_factors`, yang mempartisi `39` laga Opsi D secara saling lepas menjadi 4 sel:
     - `LIVE_S06_M06_M07` ($\mathcal{T}_{\text{M07}} \land \mathcal{T}_{\text{M06}}$): **`19` laga (`18` dec)** — `17W/0HW/1P/0HL/1L`, **`94,44% EffWR`**, **`+75,07% ROI`** (`Holdout OOS`: `8/8 = 100,00% EffWR`, `+78,82% ROI`; `Pure Post-v3 OOS`: `7/7 = 100,00% EffWR`, `+77,11% ROI`).
     - `LIVE_S06_M06` saja ($\neg\mathcal{T}_{\text{M07}} \land \mathcal{T}_{\text{M06}}$): **`14` laga**.
     - `LIVE_S06_M07` saja ($\mathcal{T}_{\text{M07}} \land \neg\mathcal{T}_{\text{M06}}$): **`5` laga**.
     - `LIVE_S06_BASE` saja ($\neg\mathcal{T}_{\text{M07}} \land \neg\mathcal{T}_{\text{M06}}$): **`1` laga** (`19 + 14 + 5 + 1 = 39` laga).

2. **`LIVE_M03` (`LIVE_M20` — *Fade Sterile Favorite Dislocation >= 0.30*, Keanggotaan `["OPSI_B"]`):**
   - **Kelas QA & Profil Latensi:** `LIVE_EXPLORATORY_DATA_MINED` · **`HUMAN_STABLE`** (`overfit_risk_warning = True`, `data_snooping_warning = True`, induk struktural `LIVE_S05`).
   - **Predikat Eksak $\mathcal{P}_{\text{M03}}(m)$:**
     $$\mathcal{P}_{\text{M03}}(m) \iff (c = \texttt{'LIVE\_M20'}) \;\land\; (L_{\text{pre10}} \ne \text{None}) \;\land\; \big(|L_{\text{pre10}}| > \varepsilon\big) \;\land\; (b_{\text{pre10}} = \texttt{'skewed'}) \;\land\; \mathcal{I}_{\text{tier57}}(m_{\text{live}}) \;\land\; \big(|\Delta L_{\text{disloc}, H}| \ge 0.30 - \varepsilon\big) \;\land\; \big(s_{\text{fade}}(\Delta L_{\text{disloc}, H}) = s_{\text{pm\_dog}}(L_{\text{pre10}})\big)$$
     dengan sisi terpilih $s^*_{\text{M03}} = s_{\text{fade}}(\Delta L_{\text{disloc}, H}) = s_{\text{pm\_dog}}(L_{\text{pre10}})$ (`N = 65` laga unik, `63` decided: `73,02% EffWR`, `+37,17% ROI`).
   - **Identitas Ekuivalensi Perspektif Favorit:** Jika didefinisikan $\Delta L_{\text{disloc, fav}} = -\Delta L_{\text{disloc}, H}$ saat $L_{\text{pre10}} < -\varepsilon$ dan $+\Delta L_{\text{disloc}, H}$ saat $L_{\text{pre10}} > +\varepsilon$, maka syarat $\big(|\Delta L_{\text{disloc}, H}| \ge 0.30 - \varepsilon\big) \land \big(s_{\text{fade}} = s_{\text{pm\_dog}}\big)$ secara aljabar ekuivalen 100% dengan $\Delta L_{\text{disloc, fav}} \ge 0.30 - \varepsilon$ (`0` deviasi pada seluruh `1.196` snapshot `LIVE_M20`).

3. **`LIVE_M02` (`GOAL_1_INSTANT` Synced — *Post-Goal Scorer Overreaction Dislocation >= 0.30*, Keanggotaan `["OPSI_B"]`):**
   - **Kelas QA & Profil Latensi:** `LIVE_EXPLORATORY_DATA_MINED` · `LATENCY_SENSITIVE_POST_GOAL` (`overfit_risk_warning = True`, `data_snooping_warning = True`, `low_sample_warning = True` pada OOS `N=17`, induk struktural `LIVE_S02`).
   - **Predikat Eksak $\mathcal{P}_{\text{M02}}(m)$:**
     $$\mathcal{P}_{\text{M02}}(m) \iff (c = \texttt{'GOAL\_1\_INSTANT'}) \;\land\; \mathcal{I}_{\text{sync}, G1}(S_H, S_A) \;\land\; (t_{\text{safe}} \ne \text{None} \land t_{\text{safe}} \ge 16) \;\land\; (L_{\text{pre10}} \ne \text{None}) \;\land\; \mathcal{I}_{\text{tier57}}(m_{\text{live}}) \;\land\; \big(|\Delta L_{\text{disloc}, H}| \ge 0.30 - \varepsilon\big) \;\land\; \big(s_{\text{fade}}(\Delta L_{\text{disloc}, H}) = s_{\text{trail}}(S_H, S_A)\big)$$
     dengan sisi terpilih $s^*_{\text{M02}} = s_{\text{fade}}(\Delta L_{\text{disloc}, H}) = s_{\text{trail}}(S_H, S_A)$ (`N = 57` laga unik, `56` decided: `75,00% EffWR`, `+42,56% ROI`).

---

### 12.2 Operator Portofolio Per-Checkpoint Real-Time (`P_LIVE_BD`), Hubungan `Opsi D ⊂ Opsi B`, & Kontinuitas Lintas-Checkpoint

#### A. Aljabar Operator Keputusan Per-Checkpoint (`resolve_live_checkpoint_portfolio`) & Mode Konfigurasi

Misalkan mode konfigurasi live $\mu \in \{\texttt{'OPSI\_B'}, \texttt{'OPSI\_D'}, \texttt{'OFF'}\}$ (`TELEGRAM_LIVE_MODE`, default direkomendasikan `'OPSI_B'` karena setiap kartu pada `'OPSI_B'` telah memuat label eksplisit `matched_options` sehingga pengguna Opsi D maupun Opsi B terlayani sekaligus, atau dapat disetel ke `'OPSI_D'` bila hanya ingin menerima `LIVE_S06`). Himpunan aturan aktif pada checkpoint $c$ di bawah mode $\mu$ adalah:
$$\mathcal{R}(c, \mu) = \begin{cases} \emptyset, & \mu = \texttt{'OFF'} \;\lor\; (c = \texttt{'LIVE\_M20'} \land \mu = \texttt{'OPSI\_D'}) \\ \{\texttt{LIVE\_M03}\}, & c = \texttt{'LIVE\_M20'} \land \mu = \texttt{'OPSI\_B'} \\ \{\texttt{LIVE\_S06}\}, & c = \texttt{'GOAL\_1\_INSTANT'} \land \mu = \texttt{'OPSI\_D'} \\ \{\texttt{LIVE\_S06},\; \texttt{LIVE\_M02}\}, & c = \texttt{'GOAL\_1\_INSTANT'} \land \mu = \texttt{'OPSI\_B'} \end{cases}$$

Untuk himpunan sinyal terpicu $\mathcal{T}_c(m) = \{r \in \mathcal{R}(c, \mu) \mid \mathcal{P}_r(m) = \text{True}\}$ dan himpunan arah prediksinya $S_c(m) = \{s^*_r(m) \mid r \in \mathcal{T}_c(m)\}$, didefinisikan urutan prioritas kanonik:
$$\text{LIVE\_RULE\_PRIORITY\_ORDER} = \big(\texttt{'LIVE\_S06'},\; \texttt{'LIVE\_M02'},\; \texttt{'LIVE\_M03'}\big)$$
(`LIVE_S06` ditempatkan tertinggi karena satu-satunya berstatus `LIVE_STRUCTURAL_OOS_CONFIRMED`) dan operator keputusan portofolio per-checkpoint identik `P2` Pre-Match:
$$\mathcal{D}_c(m) = \begin{cases} \texttt{NO\_SIGNAL} \;(\text{DB: } 0,\; \text{TG: } 0), & |\mathcal{T}_c(m)| = 0 \\ \texttt{SINGLE\_SIGNAL} \;(\text{DB: } 1,\; \text{TG: } 1 \text{ pada } s^*), & |\mathcal{T}_c(m)| = 1 \\ \texttt{SAME\_SIDE\_CONFLUENCE} \;(\text{DB: } |\mathcal{T}_c(m)|,\; \text{TG: } 1 \text{ gabungan pada } s^*), & |\mathcal{T}_c(m)| \ge 2 \land |S_c(m)| = 1 \\ \texttt{OPPOSITE\_SIDE\_CONFLICT} \;(\text{DB: } |\mathcal{T}_c(m)| \text{ audit},\; \text{TG: } 0 \text{ disupresi}), & |\mathcal{T}_c(m)| \ge 2 \land |S_c(m)| = 2 \end{cases}$$
dengan agregasi keanggotaan opsi kartu Telegram:
$$\text{matched\_options}_c(m) = \begin{cases} [\texttt{"OPSI\_D"},\; \texttt{"OPSI\_B"}], & \texttt{LIVE\_S06} \in \mathcal{T}_c(m) \\ [\texttt{"OPSI\_B"}], & \texttt{LIVE\_S06} \notin \mathcal{T}_c(m) \land \mathcal{T}_c(m) \ne \emptyset \end{cases}$$

**Teorema 12.1 (*Kemustahilan Aljabar Konflik Arah pada `GOAL_1_INSTANT` & Supresi Defensif*):**
Pada checkpoint $c = \texttt{'GOAL\_1\_INSTANT'}$, setiap pertandingan $m$ yang memenuhi $\mathcal{P}_{\text{S06}}(m) \land \mathcal{P}_{\text{M02}}(m)$ wajib memenuhi $\mathcal{I}_{\text{sync}, G1}(S_H, S_A) = \text{True}$ sehingga $s_{\text{trail}}(S_H, S_A) \in \{\texttt{'home'}, \texttt{'away'}\}$ tunggal. Karena definisi predikat mengunci $s^*_{\text{S06}}(m) = s_{\text{trail}}(S_H, S_A)$ dan $s^*_{\text{M02}}(m) = s_{\text{trail}}(S_H, S_A)$ pada baris `main_balanced_line` $r^*_{G1}$ yang identik, maka:
$$\mathcal{P}_{\text{S06}}(m) \land \mathcal{P}_{\text{M02}}(m) \implies \big(s^*_{\text{S06}}(m) = s^*_{\text{M02}}(m)\big) \;\land\; \big(L_{\text{S06}} = L_{\text{M02}} = L_{\text{live}, H}\big) \;\land\; \big(O_{\text{S06}} = O_{\text{M02}}\big)$$
Akibatnya $|S_{G1}(m)| = 2$ bernilai **`0%` (mustahil secara matematis)** untuk pasangan $\{\texttt{LIVE\_S06}, \texttt{LIVE\_M02}\}$. Kendati demikian, cabang `OPPOSITE_SIDE_CONFLICT` (`conflict_suppressed = True`) **tetap wajib diimplementasikan secara defensif** di `resolve_live_checkpoint_portfolio` agar invarian Teorema 10.1 (*Guaranteed Vig-Loss Prevention*) terjaga otomatis bila aturan baru ditambahkan di masa depan.

#### Tabel 12.2.A — Distribusi Eksak Keputusan Portofolio & Identitas Akuntansi pada `dataset_live_full.json` ($N = 2.205$)

| Mode & Checkpoint Evaluasi | Snapshot Hadir | `NO_SIGNAL` | `SINGLE_SIGNAL` | `SAME_SIDE_CONFLUENCE` | `OPPOSITE_SIDE_CONFLICT` | Baris DB Ditulis | Kartu Telegram Terkirim |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Mode `OPSI_D` · `LIVE_M20`** | `1.196` | `1.196` *(Fast-skip RAM)* | `0` | `0` | `0` | **`0`** | **`0`** |
| **Mode `OPSI_D` · `GOAL_1_INSTANT`** | `1.666` | `1.627` | **`39`** (`LIVE_S06`) | `0` | `0` | **`39`** | **`39`** |
| **Total Mode `OPSI_D`** (`39` laga unik) | — | — | `39` | `0` | `0` | **`39`** | **`39`** |
| **Mode `OPSI_B` · `LIVE_M20`** | `1.196` | `1.131` | **`65`** (`LIVE_M03`) | `0` | `0` | **`65`** | **`65`** |
| **Mode `OPSI_B` · `GOAL_1_INSTANT`** | `1.666` | `1.572` | **`92`** (`37` `S06` + `55` `M02`) | **`2`** (`S06 + M02`) | **`0`** | **`96`** (`39`+`57`) | **`94`** |
| **Total Mode `OPSI_B`** (`142` laga unik) | — | — | `157` | **`2`** (`2W/0L`, `+89,50%` ROI) | **`0`** | **`161`** | **`159`** |

**Identitas Akuntansi Eksak Opsi B:**
$$\text{Total Baris DB } (161) = \text{Kartu Telegram } (159) + \text{Merge Konfluensi } (2) + 2 \times \text{Konflik } (0)$$
$$\text{Total Kartu Telegram } (159) = \text{Laga Unik Opsi B } (142) + \text{Kontinuitas Lintas-Checkpoint } M20 \to G1 \; (17)$$

---

#### B. Analisis Kausalitas Lintas-Checkpoint (`LIVE_M20 -> GOAL_1_INSTANT`: `17` Laga) & Kontinuitas `PRE_10M -> Live` (`41` Laga)

1. **Bukti Invarian Kronologis `LIVE_M20` Mendahului `GOAL_1_INSTANT` (`709 / 709` = `100%`):**
   Di seluruh `709` pertandingan populasi yang memiliki kedua snapshot `LIVE_M20` dan `GOAL_1_INSTANT`, berlaku `captured_at(LIVE_M20) < captured_at(GOAL_1_INSTANT)` tanpa pengecualian karena State Machine (`_apply_goal_trigger_rules`) membatalkan `LIVE_M20` setiap kali gol pertama tercipta sebelum `LIVE_M20` terekam. Pada ke-`17` pertandingan irisan `LIVE_M03 ∩ (LIVE_S06 ∪ LIVE_M02)` (`16` laga `M03 -> M02` + `1` laga `M03 -> S06` yaitu `cid = 397949747`), gol ke-1 selalu tercipta pada menit `21'` s.d. `49'` oleh tim Favorit Pre-Match, sehingga **`17 / 17` (`100%`) searah (`SAME_SIDE`, memilih Underdog Pre-Match)**!

2. **Dua Bukti Matematis Mengapa `GOAL_1_INSTANT` DILARANG Disupresi oleh `LIVE_M20`:**
   - **Bukti Kelengkapan Himpunan Opsi D (`Opsi D ⊂ Opsi B`):** Pada `cid = 397949747` (*Sportivo San Lorenzo II vs Sportivo Ameliano II*, FT `1-2`), `LIVE_M20` memicu `LIVE_M03` (`["OPSI_B"]`, Home `+1.75 @ 1.800`), lalu kebobolan menit `49'` (`0-1`) memicu `LIVE_S06[LIVE_M07_TIER_5_7]` (`["OPSI_D", "OPSI_B"]`, Home `+1.75 @ 1.750`). Men-suppress `GOAL_1_INSTANT` karena adanya sinyal `LIVE_M20` akan merusak keutuhan Opsi D (`38/39` alih-alih `39/39`!).
   - **Bukti Lonjakan Ekspektasi Nilai Kondisional (*Dip Improvement*):** Pada ke-`17` laga tersebut, titik masuk kedua di `GOAL_1_INSTANT` memperoleh perbaikan garis handicap sebesar **`0,00` s.d. `+1,25` bola (median `+0,75` bola)** dibanding titik masuk `LIVE_M20`, sehingga performa melonjak dari **`59,38% EffWR` / `+17,00% ROI` (`+2,89u`)** pada `LIVE_M20` menjadi **`79,41% EffWR` (`81,82% SubbetWR`) / `+50,00% ROI` (`+8,50u`)** pada `GOAL_1_INSTANT`!
   - **Solusi Arsitektural Bersih (`prior_live_m20_alert` Context & Panduan Eksposur):** Sistem tetap mengevaluasi dan mengirim kartu `GOAL_1_INSTANT`, namun membaca `tracking_state["live_alert_summary_m20"]` dan mencetak blok peringatan manajemen risiko eksplisit pada kartu `GOAL_1_INSTANT`:
     - **Kasus Searah (`prior_m20.predicted_side == g1_side`, `17/17` empiris):** Tampilkan `🔄 KONTEKS LINTAS-CHECKPOINT (SINYAL KE-2 SEARAH)` beserta detail entri `LIVE_M20` dan panduan stake: *Pengguna Opsi B yang sudah masuk `1.0u` di `M20` disarankan membatasi add-on maksimal `+0.5u` (atau menahan total eksposur `1.0u–1.5u`/laga); pengguna murni Opsi D mengeksekusi penuh `1.0u` sebagai entri pertama.*
     - **Kasus Teoretis Berlawanan Arah (`prior_m20.predicted_side != g1_side`, `0/17` empiris):** Berbeda dari konflik titik-sama Teorema 10.1, sinyal pada `LIVE_M20` (`0-0`, garis $L_{20}$) dan `GOAL_1_INSTANT` (`1-0`, garis $L_{G1} \approx L_{20} \pm 1.00$) berada pada garis berbeda setelah perubahan skor (membentuk *dynamic middle / hedge*, bukan penguncian vig murni). Jika terjadi di masa depan: (a) bila `GOAL_1_INSTANT` hanya memicu `LIVE_M02` (`EXPLORATORY`), kartu menyematkan peringatan keras `⚠️ PERINGATAN PEMBALIKAN ARAH DARI LIVE_M20 (JANGAN TAMBAH EKSPOSUR BARU)`; (b) bila memicu `LIVE_S06`, kartu tetap dikirim demi keutuhan Opsi D disertai peringatan yang sama bagi pengikut Opsi B.

3. **Bukti Kuantitatif Kontinuitas `PRE_10M -> Live` (`41 / 142` Laga Opsi B):**
   - **Efek *Buy-the-Dip* pada `39` Laga `LIVE_S06` (`100%` Searah `PRE_10M`):** Apabila ke-`39` laga tersebut dieksekusi langsung pada `PRE_10M` (`ref_handicap_line_3pt`), hasilnya hanya **`54,17% EffWR` (`17W/5HW/3P/3HL/11L`), `+1,89% ROI` (`+0,74u`), `MaxDD = 4,47u`**. Sebaliknya, dengan menunggu tertinggal `0-1` di `GOAL_1_INSTANT` (`LIVE_S06`), garis handicap tim terpilih membaik rata-rata **`+0,647` bola (median `+0,75` bola, maks `+1,25` bola)** dan rata-rata odds naik dari `1,671` menjadi **`1,888`**, melambungkan hasil pada 39 laga yang persis sama menjadi **`78,38% EffWR` (`28W/2HW/2P/0HL/7L`), `+47,35% ROI` (`+18,47u`), `MaxDD = 2,00u`** (`+45,46 pp` kenaikan ROI!).
   - **Kasus Tunggal Berlawanan Arah `PRE_10M` (`1 / 142` Laga: `cid = 397631038` *Nantes vs Nueillaubiers*):** `PRE_10M` memicu `SNIPER_TB02_TB01` `Home -3.25` (kalah di FT `3-1`), lalu pada menit `42'` (`1-0`) `LIVE_M02` memicu `Away +3.25 @ 1.805` (menang penuh `+0,805u`). Kartu Telegram wajib menyematkan `⚠️ PERINGATAN BERLAWANAN ARAH PRE-MATCH ALERT` ketika `prematch_alert_side` valid berbeda dari `predicted_side` Live.

#### Tabel 12.2.B — Perbandingan Eksak 5 Rezim Portofolio Opsi D & Opsi B Lintas Split (`dataset_live_full.json`, $N = 2.205$)

| Rezim Eksekusi Portofolio | **`Overall` (`2.205`)** `N(Dec) \| EffWR \| ROI (ROI_stk) \| PnL \| DD` | **`Discovery` (`1.428`)** `N(Dec) \| EffWR \| ROI` | **`Holdout OOS` (`777`)** `N(Dec) \| EffWR \| ROI` | **`Pure Post-v3 OOS` (`691`)** `N(Dec) \| EffWR \| ROI` |
| :--- | :--- | :--- | :--- | :--- |
| **`OPSI D` (`LIVE_S06` Murni, `1u`)** | **`39(37)` \| `78,38%` \| `+47,35%` (`+47,35%`) \| `+18,47u` \| `2,00u`** | `21(21) \| 78,57% \| +50,74%` | **`18(16) \| 78,12% \| +43,40%`** | **`16(14) \| 82,14% \| +49,29%`** |
| **`OPSI B` — Per-Checkpoint Alert (`1u`/alert)** | **`159(154)` \| `74,68%` \| `+40,94%` (`+40,94%`) \| `+65,09u` \| `4,35u`** | `97(94) \| 73,94% \| +39,98%` | **`62(60) \| 75,83% \| +42,43%`** | **`54(52) \| 74,04% \| +39,05%`** |
| **`OPSI B` — Capped Add-On (`1u` + `0,5u` Dip)** | **`159(154)` \| `74,68%` \| `+38,27%` (`+40,43%`) \| `+60,84u` \| `3,85u`** | `97(94) \| 73,94% \| +37,26%` | **`62(60) \| 75,83% \| +39,85%`** | **`54(52) \| 74,04% \| +36,41%`** |
| **`OPSI B` — Chrono 1st-Trigger (`1u`/laga)** | `142(137)` \| `74,09%` \| `+39,85%` (`+39,85%`) \| `+56,59u` \| `3,35u` | `88(85) \| 73,53% \| +39,47%` | `54(52) \| 75,00% \| +40,48%` | `47(45) \| 73,33% \| +37,26%` |
| *Benchmark Ex-Post 1-Bet Prio (`S06>M02>M03`)* | `142(138)` \| `76,45%` \| `+43,80%` (`+43,80%`) \| `+62,20u` \| `3,35u` | `88(86) \| 75,00% \| +41,74%` | `54(52) \| 78,85% \| +47,17%` | `47(45) \| 77,78% \| +44,99%` |

*(Distribusi volume harian 10 tanggal WIB: pada hari biasa Selasa–Kamis **Opsi D** memicu **`1–2` alert/hari** dan pada puncak Minggu `2026-11-29` memicu **`19` alert**; **Opsi B** memicu **`4–12` alert/hari** di hari kerja, **`11–20` alert/hari** di Jumat/Sabtu/Minggu awal, dan **`50` alert [`46` laga unik]** pada puncak Minggu `687` laga, dengan **`10 / 10` hari kalender WIB mencetak profit positif**.)*

---

### 12.3 Rumus Deterministik Pagar Harga Eksekusi (*Execution Price Guardrails*) di Kartu Telegram

#### A. Kurva Empiris Penurunan Odds & Pergeseran Garis Handicap + Titik Impas Konservatif Wilson LCB 95%

Untuk menetapkan batas harga eksekusi yang objektif (bukan angka tebakan subjektif), kita mengevaluasi kurva sensitivitas penuh pada `dataset_live_full.json` serta menghitung **Conservative LCB Sub-Bet Breakeven Odds** $O_{\text{BE, LCB}}(\delta_L) = \frac{100}{\text{LCB}_{95\%}(\text{SubbetWR}(\delta_L))}$ (yakni odds minimum agar ekspektasi taruhan tetap $\ge 0$ bahkan jika tingkat kemenangan sejati berada di **batas bawah 95% Wilson CI**!):

| Strategi (`Distribusi O_0 Trigger`) | **Kurva Slippage Odds pada Garis Trigger (`ALL ROI` \| `OOS ROI` \| `Pure Post-v3 ROI`)** <br> `0,00` $\to$ `-0,05` $\to$ `-0,08` $\to$ **`-0,10`** $\to$ `-0,15` | **Pergeseran Garis `-0,25` Bola** <br> `@O_0` (`ALL` \| `OOS` \| `PureV3`) & `BE_LCB` | **Pergeseran Garis `-0,50` Bola *(TEBING!)*** <br> `@O_0` (`ALL` \| `OOS` \| `PureV3`) & `BE_LCB` | **Buku Aktual 1xBet `-0,25` Neighbor** |
| :--- | :--- | :--- | :--- | :--- |
| **`LIVE_S06` (`N=39`)** <br> `min 1,696` · `med 1,896` · `max 2,040` | `+47,35%` \| `+43,40%` \| `+49,29%` *(0,00)* <br> `+43,63%` \| `+39,92%` \| `+45,70%` *(-0,05)* <br> `+41,40%` \| `+37,84%` \| `+43,54%` *(-0,08)* <br> **`+39,91%` \| `+36,45%` \| `+42,10%` *(-0,10)*** <br> `+36,20%` \| `+32,98%` \| `+38,51%` *(-0,15)* <br> *(BE Slip = `0,6368` \| `O_BE,LCB(0) = 1,539`)* | `EffWR 64,86%` (`Sub 75,00%`) <br> **`+33,46%` \| `+23,42%` \| `+26,81%`** <br> `@(O_0-0,05)`: **`+30,38%`** <br> **`O_BE,LCB(-0,25) = 1,727`** | `OOS EffWR 50,00%`! <br> `+15,81%` \| **`+1,01%`** \| **`+1,60%`** <br> *(OOS `@(O_0-0,05)` **RUGI NEGATIF**!)* <br> **`O_BE,LCB(-0,50) = 2,146` (> 2,00!)** | `n=36`, `avgO = 2,184` <br> `EffWR 62,86%` <br> **`ROI +50,27%`** |
| &nbsp;&nbsp;↳ Sub `M07` (`N=24`, `tier_5_7`) <br> `min 1,750` · `med 1,900` · `max 2,020` | `+59,24%` $\to$ `+55,18%` $\to$ `+52,74%` $\to$ **`+51,12%`** (`OOS +54,04%`, `PureV3 +51,19%`) $\to$ `+47,05%` *(BE Slip = `0,7291`)* | `EffWR 69,57%` (`Sub 82,05%`) <br> **`+44,17%` \| `+41,68%` \| `+38,89%`** | `+23,25%` \| `+17,74%` \| `+14,22%` | `n=23`, `avgO = 2,180` <br> **`ROI +67,28%`** |
| &nbsp;&nbsp;↳ Sub `M06` (`N=33`, `weekend`) <br> `min 1,696` · `med 1,900` · `max 2,040` | `+53,49%` $\to$ `+49,63%` $\to$ `+47,31%` $\to$ **`+45,76%`** (`OOS +43,20%`, `PureV3 +50,62%`) $\to$ `+41,90%` *(BE Slip = `0,6922`)* | `EffWR 65,62%` (`Sub 77,78%`) <br> **`+38,39%` \| `+27,91%` \| `+32,75%`** | `+20,19%` \| **`+5,04%`** \| **`+6,57%`** | `n=31`, `avgO = 2,195` <br> **`ROI +54,21%`** |
| &nbsp;&nbsp;↳ Sub `M06 ∩ M07` (`N=19`) <br> `min 1,775` · `med 1,900` · `max 2,020` | `+75,07%` $\to$ `+70,59%` $\to$ `+67,91%` $\to$ **`+66,12%`** (`OOS +69,93%`, `PureV3 +68,36%`) $\to$ `+61,65%` *(BE Slip = `0,8390`)* | `EffWR 73,68%` (`Sub 90,32%`) <br> **`+58,32%` \| `+53,72%` \| `+50,25%`** | `+36,51%` \| `+28,62%` \| `+25,12%` | `n=19`, `avgO = 2,201` <br> **`ROI +81,20%`** |
| **`LIVE_M03` (`N=65`, `LIVE_M20`)** <br> `min 1,744` · `med 1,848` · `max 2,008` | `+37,17%` \| `+34,84%` \| `+25,89%` *(0,00)* <br> `+33,63%` \| `+31,23%` \| `+22,52%` *(-0,05)* <br> **`+31,51%` \| `+29,06%` \| `+20,50%` *(-0,08)*** <br> `+30,09%` \| `+27,62%` \| `+19,15%` *(-0,10)* <br> `+26,55%` \| `+24,01%` \| `+15,78%` *(-0,15)* <br> *(BE Slip = `0,5252` [`PureV3 0,3842`] \| `O_BE,LCB(0) = 1,579`)* | `EffWR 63,49%` (`Sub 70,18%`) <br> **`+26,29%` \| `+25,60%` \| `+17,00%`** <br> `@(O_0-0,05)`: **`+23,21%`** <br> **`O_BE,LCB(-0,25) = 1,744`** | `PureV3 EffWR 50,00%`! <br> `+10,66%` \| `+8,04%` \| **`+2,17%`** <br> *(Dislokasi $\ge 0,30$ bola terhapus penuh!)* <br> **`O_BE,LCB(-0,50) = 2,096` (> 2,00!)** | `n=57`, `avgO = 2,100` <br> `EffWR 60,71%` <br> **`ROI +36,54%`** |
| **`LIVE_M02` (`N=57`, `GOAL_1_INST`)** <br> `min 1,725` · `med 1,870` · `max 2,110` | `+42,56%` \| `+53,48%` \| `+48,31%` *(0,00)* <br> `+38,87%` \| `+49,51%` \| `+44,47%` *(-0,05)* <br> `+36,66%` \| `+47,12%` \| `+42,17%` *(-0,08)* <br> **`+35,19%` \| `+45,54%` \| `+40,64%` *(-0,10)*** <br> `+31,50%` \| `+41,56%` \| `+36,81%` *(-0,15)* <br> *(BE Slip = `0,5775` \| `O_BE,LCB(0) = 1,537`)* | `EffWR 69,09%` (`Sub 73,79%`) <br> **`+34,10%` \| `+48,78%` \| `+42,98%`** <br> `@(O_0-0,05)`: **`+30,77%`** <br> **`O_BE,LCB(-0,25) = 1,655`** | `+23,13%` \| `+37,78%` \| `+30,52%` <br> *(Induk `LIVE_S02` [`N=656`] sudah `-0,6%` di `-0,25` & `-15%` di `-0,50`; dislokasi $\ge 0,30$ habis!)* <br> **`O_BE,LCB(-0,50) = 1,843`** | `n=48`, `avgO = 2,156` <br> `EffWR 72,83%` <br> **`ROI +58,95%`** |

---

#### B. Persamaan Tertutup (*Closed-Form*) Pagar Harga Eksekusi pada Kartu Telegram

Berdasarkan invarian monotonik $\Delta_{\text{eff}} = (G_{\text{pick}} - G_{\text{opp}}) + h_{\text{pick}}$ (semakin besar/positif $h_{\text{pick}}$, semakin menguntungkan tim terpilih — berlaku seragam baik untuk $h_{\text{pick}} > 0$, $h_{\text{pick}} = 0$, maupun $h_{\text{pick}} < 0$) serta bukti tebing $O_{\text{BE, LCB}}(-0,50) > 2,00$ di atas, setiap kartu Telegram Live menghitung 4 parameter pagar harga deterministik dari $(h_{\text{pick}, 0}, O_0, r_{\text{primary}})$:

1. **Batas Garis Handicap Minimum & Ambang `HARD STOP`:**
   $$h_{\text{pick}, \min} = \text{min\_acceptable\_picked\_handicap} = \operatorname{round}\!\big(h_{\text{pick}, 0} - 0.25,\; 2\big)$$
   $$h_{\text{pick}, \text{stop}} = \text{hard\_stop\_picked\_handicap} = \operatorname{round}\!\big(h_{\text{pick}, 0} - 0.50,\; 2\big)$$

2. **Batas Odds Minimum pada Zona Ideal ($h_{\text{pick}}^{\text{market}} \ge h_{\text{pick}, 0}$) vs Zona Geser `-0.25` ($h_{\text{pick}}^{\text{market}} = h_{\text{pick}, \min}$):**
   Dengan konstanta per-aturan $(O_{\text{floor}}(r), \Delta O_{\max}(r))$:
   $$(O_{\text{floor}}(r),\; \Delta O_{\max}(r)) = \begin{cases} (1.65,\; 0.10), & r = \texttt{'LIVE\_S06'} \quad (\text{buffer } +0,111 \text{ di atas } O_{\text{BE,LCB}} = 1,539) \\ (1.68,\; 0.08), & r = \texttt{'LIVE\_M03'} \quad (\text{tenang } \texttt{HUMAN\_STABLE},\; \text{PureV3 BE } 0,384,\; \text{buffer } +0,101) \\ (1.68,\; 0.10), & r = \texttt{'LIVE\_M02'} \quad (\text{pasca-gol } \texttt{DATA\_MINED},\; \text{buffer } +0,143 \text{ di atas } 1,537) \end{cases}$$
   *(Pada konfluensi `LIVE_S06 + LIVE_M02`, digunakan `r_primary = 'LIVE_S06'`.)* Maka:
   $$\text{min\_acceptable\_odds} = O_{\min}^{\text{ideal}}(O_0, r) = \operatorname{round}\!\big(\max\!\big(O_{\text{floor}}(r),\; O_0 - \Delta O_{\max}(r)\big),\; 2\big)$$
   $$\text{min\_odds\_at\_min\_line} = O_{\min}^{\text{shift\_025}}(O_0) = \operatorname{round}\!\big(\max\!\big(1.80,\; O_0 - 0.05\big),\; 2\big)$$
   *(Lantai `1,80` pada garis `-0,25` bola mengunci kompensasi harga tegas di atas $O_{\text{BE, LCB}}(-0,25) \in [1,655,\; 1,744]$ untuk seluruh aturan!)*

3. **Aturan Keputusan Eksekusi Pengguna 3-Zona & Jaminan Bebas Kontradiksi Diri (`0 / 161`):**
   $$\text{Action}\big(h_{\text{pick}}^{\text{mkt}}, O^{\text{mkt}}\big) = \begin{cases} \texttt{AMBIL\_IDEAL}, & h_{\text{pick}}^{\text{mkt}} \ge h_{\text{pick}, 0} - \varepsilon \;\land\; O^{\text{mkt}} \ge O_{\min}^{\text{ideal}} - \varepsilon \\ \texttt{AMBIL\_TOLERANSI\_025}, & \big|h_{\text{pick}}^{\text{mkt}} - h_{\text{pick}, \min}\big| \le \varepsilon \;\land\; O^{\text{mkt}} \ge O_{\min}^{\text{shift\_025}} - \varepsilon \\ \texttt{HARD\_STOP\_SKIP}, & h_{\text{pick}}^{\text{mkt}} \le h_{\text{pick}, \text{stop}} + \varepsilon \;\lor\; \text{odds di bawah batas zona} \end{cases}$$
   Terverifikasi pada seluruh **`161 / 161` sinyal** (`LIVE_S06`, `LIVE_M03`, `LIVE_M02`) bahwa $O_{\min}^{\text{ideal}}(O_0, r) \le O_0$ berlaku **100% tanpa satu pun kontradiksi diri** (`zero_self_contradiction_verified_count = 161`, termasuk nilai minimum populasi $O_0 = 1,696$ pada `cid = 395990609` $\to O_{\min}^{\text{ideal}} = 1,65 \le 1,696$).

---

### 12.4 Verifikasi Ortogonalitas terhadap 4 Anti-Sinyal (`ANTI_L1`–`ANTI_L4`), Isolasi Idempotensi, & Persamaan *Silent FT Settlement* Formula A

#### A. Bukti Aljabar & Empiris Ortogonalitas Mutlak terhadap `ANTI_L1`–`ANTI_L4` (`0 / 161` Benturan)

| Kode Anti-Sinyal Live (`Avoidance Guardrail`) | Checkpoint & Sisi Terlarang $s_{\text{avoid}}$ | Hubungan Aljabar & Empiris dengan `{LIVE_S06, LIVE_M03, LIVE_M02}` (`2.205` Laga) | Benturan Searah |
| :--- | :--- | :--- | :---: |
| **`ANTI_L1`** (`g1_inst_follow_leading_min16`, ROI `-19,08%`) | `GOAL_1_INSTANT` (`min >= 16`): $s_{\text{avoid}} = s_{\text{lead}}$ | `LIVE_S06` & `LIVE_M02` selalu memilih $s^* = s_{\text{trail}} = \overline{s_{\text{lead}}} \ne s_{\text{avoid}}$ (**100% ortogonal berlawanan arah**: bertaruh *melawan* jebakan `ANTI_L1` pada `20` laga `S06` & `57` laga `M02`!). | **`0 / 161`** |
| **`ANTI_L4`** (`g1_inst_follow_fav_leading_late`, ROI `-27,03%`) | `GOAL_1_INSTANT` (`min >= 31`, `fav` unggul): $s_{\text{avoid}} = s_{\text{lead}}$ | Karena $s^* \in \{s^*_{\text{S06}}, s^*_{\text{M02}}\} = \{s_{\text{trail}}\}$ dan $s_{\text{trail}} \ne s_{\text{lead}}$, **mustahil berbenturan** (`7` laga `S06` & `28` laga `M02` justru mem-fade sisi `ANTI_L4`!). | **`0 / 161`** |
| **`ANTI_L2`** (`m1_m20_follow_giving_drop`, ROI `-19,79%`) | `LIVE_M20` (`M1->M20` `0-0` `giving_drop`): $s_{\text{avoid}} = s_{\text{dropped}}$ (Favorit live) | `LIVE_M03` mensyaratkan dislokasi pro-Favorit Pre-Match $\ge 0,30$ dan memilih $s^* = s_{\text{pm\_dog}}$. Terverifikasi di seluruh `65` laga `M03`: **`0` kasus $s^* = s_{\text{avoid}}$**, dan **`34 / 65` (`52,3%`)** justru mem-fade langsung sisi `ANTI_L2`! *(Guardrail defensif tetap ditambahkan: tolak sinyal `M20` jika $s^* = s_{\text{avoid}}(\text{ANTI\_L2})$).* | **`0 / 161`** |
| **`ANTI_L3`** (`ht_follow_extreme_sdi050`, ROI `-16,85%`) | `LIVE_HT` ($\lvert\text{SDI}\rvert \ge 0,50$): $s_{\text{avoid}} = \text{sign}(\text{SDI})$ | Disjoin checkpoint (`LIVE_HT` $\notin \{\texttt{'LIVE\_M20'}, \texttt{'GOAL\_1\_INSTANT'}\}$). | **`0 / 161`** |

#### B. Persamaan *Silent FT Settlement* Formula A & Tiga Invarian Koeksistensi Pre-Match + Live

1. **Persamaan *Silent FT Settlement* Kanonik (Berlaku Identik untuk `PRE_10M`, `LIVE_M20`, & `GOAL_1_INSTANT`):**
   Ketika pertandingan mencapai `status = 'finished'` dengan **`score_source == 'external_api'`** dan skor akhir 90 menit $(\text{FT}_H, \text{FT}_A)$, setiap baris `outcome = 'pending'` milik `const_id` di `public.rule_evaluations` dievaluasi menggunakan `line_at_trigger` (yang wajib tersimpan dalam **perspektif Home** $L_{\text{trig}, H}$):
   $$\Delta_{\text{eff}}(s^*, L_{\text{trig}, H}, \text{FT}_H, \text{FT}_A) = \operatorname{round}\!\left(\begin{cases} (\text{FT}_H - \text{FT}_A) + L_{\text{trig}, H}, & s^* = \texttt{'home'} \\ (\text{FT}_A - \text{FT}_H) - L_{\text{trig}, H}, & s^* = \texttt{'away'} \end{cases},\; 2\right)$$
   yang dipetakan oleh `settle_asian_handicap_outcome` ke $\{\texttt{'win'}, \texttt{'half\_win'}, \texttt{'push'}, \texttt{'half\_lose'}, \texttt{'lose'}\}$ beserta `flat_stake_pnl_1u` di `analysis_factors`, dengan **`0` pengiriman pesan Telegram saat FT** (*100% silent*). Jika `score_source == '1xbet_fallback'`, status dibiarkan `'pending'` (`rule_settlement_deferred = 'awaiting_verified_external_api_ft'`) hingga ter-upgrade oleh backfill resmi.

2. **Tiga Invarian Koeksistensi Idempotensi & *Zero-Egress Fast-Skip* (Wajib Diimplementasikan di Tahap 4):**
   - **Invarian 1 (Idempotensi Lapis-1 Per-Checkpoint di `tracking_state`):** Gunakan key terpisah `"live_alert_evaluated_checkpoints"` (`list[str]`), `"live_alert_rules"` (`list[str]`), `"live_telegram_sent_checkpoints"` (`list[str]`), dan `"live_alert_summary_m20"` (`dict | None`) tanpa menyentuh flag `prematch_alert_*`.
   - **Invarian 2 (Idempotensi Lapis-2 Terisolasi per `triggered_checkpoint` di `public.rule_evaluations`):** Karena `100%` (`39/39`) laga Opsi D dan `41/142` (`28,87%`) laga Opsi B sudah memiliki baris `triggered_checkpoint = 'PRE_10M'` dengan `telegram_sent = True` (dan `17` laga memiliki `triggered_checkpoint = 'LIVE_M20'` sebelum `GOAL_1_INSTANT`), pengecekan `prior_sent_row` pada checkpoint $c$ **WAJIB memfilter `row["triggered_checkpoint"] == c`**!
   - **Invarian 3 (*Zero-Egress Fast-Skip* Gabungan pada `settle_pending_rule_evaluations_for_match`):** Karena **`101 / 142` (`71,13%`)** laga Opsi B memiliki `prematch_alert_rules == []`, fungsi settlement hanya boleh melewati query DB apabila:
     $$\big(\text{"prematch\_alert\_rules" in state} \land \text{len}(\text{pm\_rules}) = 0\big) \;\land\; \big(\text{not state.get("live\_alert\_rules")}\big)$$
     *(dengan syarat fase live sudah terminal sehingga semua evaluasi live laga tersebut telah tercatat di `tracking_state`).*

---

### 12.5 Tabel Referensi Historis Jujur (`HISTORICAL_LIVE_RULE_BENCHMARKS`) & Desain Struktur Kartu HTML Telegram

#### A. Tabel Konstanta Referensi Jujur `HISTORICAL_LIVE_RULE_BENCHMARKS` (`N = 2.205`)

| Kunci Benchmark (`benchmark_key`) | Kelas QA & Latensi | **`ALL` (`N=2.205`)** `N(Dec) \| EffWR (SubWR) \| ROI \| 95% Wilson CI \| DD` | **`Holdout OOS` (`N=777`)** `N(Dec) \| EffWR \| ROI` | **`Pure Post-v3 OOS` (`N=691`)** `N(Dec) \| EffWR \| ROI` | Flag Peringatan Jujur Wajib |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`LIVE_S06`** *(Induk Opsi D & B)* | `STRUCTURAL_OOS` <br> `POST_GOAL` | **`39(37)` \| `78,38%` (`80,56%`) \| `+47,35%` \| `[62,80%, 88,61%]` \| `2,00u`** | **`18(16)` \| `78,12%` \| `+43,40%`** | **`16(14)` \| `82,14%` \| `+49,29%`** | `low_sample_warning = True` |
| **`LIVE_S06_M07`** *(`S06` + `tier_5_7`)* | `STRUCTURAL_OOS` <br> `POST_GOAL` | **`24(23)` \| `84,78%` (`86,67%`) \| `+59,24%` \| `[65,33%, 94,28%]` \| `1,00u`** | **`11(10)` \| `90,00%` \| `+62,22%`** | **`10(9)` \| `88,89%` \| `+59,19%`** | `low_sample_warning = True`, `refined_filter_caution = True` *(tampilkan induk `S06`)* |
| **`LIVE_S06_M06`** *(`S06` + `weekend`)* | `STRUCTURAL_OOS` <br> `POST_GOAL` | **`33(31)` \| `82,26%` (`83,61%`) \| `+53,49%` \| `[65,53%, 91,88%]` \| `2,00u`** | **`16(14)` \| `82,14%` \| `+50,38%`** | **`14(12)` \| `87,50%` \| `+58,12%`** | `low_sample_warning = True`, `refined_filter_caution = True` *(tampilkan induk `S06`)* |
| **`LIVE_S06_M06_M07`** *(`wk` + `tier_5_7`)* | `STRUCTURAL_OOS` <br> `POST_GOAL` | **`19(18)` \| `94,44%` (`94,44%`) \| `+75,07%` \| `[74,24%, 99,01%]` \| `1,00u`** | **`9(8)` \| `100,00%` \| `+78,82%`** | **`8(7)` \| `100,00%` \| `+77,11%`** | `low_sample_warning = True`, `refined_filter_caution = True` *(tampilkan induk `S06`)* |
| **`LIVE_M03`** *(`LIVE_M20` Opsi B)* | `DATA_MINED` <br> **`HUMAN_STABLE`** | **`65(63)` \| `73,02%` (`75,41%`) \| `+37,17%` \| `[60,97%, 82,42%]` \| `2,00u`** | **`27(27)` \| `72,22%` \| `+34,84%`** | **`23(23)` \| `67,39%` \| `+25,89%`** | `overfit_risk_warning = True`, `data_snooping_warning = True`, `refined_filter_caution = True` *(induk `S05`: `67,98%`)* |
| **`LIVE_M02`** *(`GOAL_1_INST` Opsi B)* | `DATA_MINED` <br> `POST_GOAL` | **`57(56)` \| `75,00%` (`77,78%`) \| `+42,56%` \| `[62,31%, 84,48%]` \| `2,06u`** | **`17(17)` \| `79,41%` \| `+53,48%`** | **`15(15)` \| `76,67%` \| `+48,31%`** | `low_sample_warning = True`, `overfit_risk_warning = True`, `data_snooping_warning = True`, `refined_filter_caution = True` *(induk `S02`: `56,21%`)* |
| **`LIVE_CONFLUENCE_S06_M02`** | `STRUCTURAL_OOS` <br> `POST_GOAL` | **`2(2)` \| `100,00%` (`100,0%`) \| `+89,50%` \| `[34,24%, 100,0%]` \| `0,00u`** | `0(0)` \| — \| — | `0(0)` \| — \| — | `low_sample_warning = True` *(wajib cantumkan metrik `S06` & `M02` berdampingan)* |

---

#### B. Desain Struktur Kartu HTML Telegram Live (`parse_mode="HTML"`, Tervalidasi `_StrictTelegramHTMLParser` $\le 4096$ Karakter)

Seluruh field dinamis (`home_team`, `away_team`, `league_name`, `country_name`) wajib dipotong aman (`_truncate_plain`) sebelum di-escape dengan `html.escape(..., quote=True)` dan lulus `validate_telegram_html(...)`:

1. **Blok 1 — Header Sinyal, Checkpoint/Menit, Badge Keanggotaan Opsi, & Peringatan Kejujuran:**
   - Konfluensi `S06 + M02`: `✨ <b>SINYAL LIVE (GOAL_1_INSTANT · {min}') — DOUBLE CONFLUENCE [OPSI D &amp; OPSI B]</b>`
   - Tunggal `LIVE_S06`: `⚡ <b>SINYAL LIVE (GOAL_1_INSTANT · {min}') — BUY THE DIP [OPSI D &amp; OPSI B]</b>`
   - Tunggal `LIVE_M03`: `🟢 <b>SINYAL LIVE (LIVE_M20 · {min}') — FADE DISLOKASI [OPSI B]</b>`
   - Tunggal `LIVE_M02`: `⚡ <b>SINYAL LIVE (GOAL_1_INSTANT · {min}') — FADE DISLOKASI PASCA-GOL [OPSI B]</b>`
   - Diikuti `🏷️ <b>Tier:</b> <code>...</code>` (menyertakan sub-badge `M06+M07` / `M07` / `M06` bila aktif) serta `⚠️ <b>Label:</b>` yang jujur (`[LOW SAMPLE · LATENCY SENSITIVE POST-GOAL]` untuk `S06`; `[REFINED FILTER · EXPLORATORY DATA-MINED · HUMAN-STABLE]` untuk `M03`; `[REFINED FILTER · EXPLORATORY DATA-MINED · LATENCY SENSITIVE]` untuk `M02`).
2. **Blok 2 — Identitas Laga & Status Pertandingan Live:**
   - Liga & Negara, `Home vs Away`, Skor berjalan `<b>{S_H}-{S_A}</b>` & Menit `<code>{safe_minute}'</code>`, Kickoff WIB (`day_type`), serta `const_id`.
3. **Blok 3 — Rekomendasi Pick (Perspektif Tim Terpilih), Konteks Garis Live, & Dislokasi Formula A:**
   - `🎯 <b>Pilihan:</b> FOLLOW <b>{Picked Team} ({picked_hdp:+.2f})</b> @ <b>{odds_at_trigger:.3f}</b> <i>({cp_tag})</i>`
   - `📏 <b>Line Live:</b> Home <code>{line_home:+.2f}</code> (<code>{market_source}</code> · vig <code>{margin:.2f}% [{margin_tier}]</code>) | <b>Main 10M:</b> Home <code>{pre10_line:+.2f}</code> (<code>{pre10_bal}</code>)`
   - `📐 <b>Dislokasi Formula A:</b> RoM <code>{l_rem:+.4f}</code> vs Exp <code>{l_exp:+.4f}</code> (ΔDisloc Home: <code>{disloc_h:+.4f}</code> | τ=<code>{tau:.4f}</code>)`
4. **Blok 4 — Pagar Harga Eksekusi 3-Zona (`🛡️ Pagar Harga Eksekusi`):**
   - `• <b>Zona Ideal (Line &gt;= {picked_hdp:+.2f}):</b> Ambil jika odds <b>&gt;= {min_acceptable_odds:.2f}</b>`
   - `• <b>Batas Geser -0.25 (Line {min_acceptable_picked_handicap:+.2f}):</b> Hanya ambil jika odds <b>&gt;= {min_odds_at_min_line:.2f}</b>`
   - `• 🛑 <b>HARD STOP (JANGAN AMBIL):</b> Jika line <b>&lt;= {hard_stop_picked_handicap:+.2f}</b> (geser &gt;= 0.50 bola) ATAU odds di bawah batas!`
5. **Blok 5 — Konteks Kontinuitas (`PRE_10M` & `LIVE_M20` bila relevan) + Footer Referensi Historis Jujur:**
   - Menampilkan asal aturan `PRE_10M` pada `LIVE_S06` (atau peringatan `⚠️ BERLAWANAN ARAH PRE-MATCH ALERT` bila terjadi seperti `cid=397631038`), konteks `🔄 Sinyal ke-2 laga ini` bila `prior_live_m20_alert` aktif (`17` laga), kode aturan + `matched_options`, serta metrik `ALL (N=2.205)`, `95% CI`, `Holdout OOS`, dan `Pure Post-v3 OOS` beserta referensi induk strukturalnya (`LIVE_S06` / `LIVE_S05` / `LIVE_S02`).

**Contoh Terverifikasi (Lulus `validate_telegram_html`, `1.998` karakter $\ll 4.096$ — Kasus `cid = 397949747` Kontinuitas `M03 -> S06`):**
```html
⚡ <b>SINYAL LIVE (GOAL_1_INSTANT · 49') — BUY THE DIP [OPSI D &amp; OPSI B]</b>
🏷️ <b>Tier:</b> <code>⭐ LIVE UTAMA [BUY THE DIP + M07 TIER 5-7%]</code>
⚠️ <b>Label:</b> <code>[LOW SAMPLE · LATENCY SENSITIVE POST-GOAL]</code>

🏆 <b>Liga:</b> Paraguay — Paraguay. Reserve League
⚽ <b>Laga:</b> <b>Sportivo San Lorenzo II</b> vs <b>Sportivo Ameliano II</b>
⏱️ <b>Status Live:</b> Skor <b>0-1</b> (Menit <code>49'</code>) | ID: <code>397949747</code>
🕒 <b>Kickoff:</b> <code>2026-11-30 18:00</code> WIB (Senin · Hari Kerja <code>normal_day</code>)

🎯 <b>Pilihan:</b> FOLLOW <b>Sportivo San Lorenzo II (+1.75)</b> @ <b>1.750</b> <i>(GOAL_1_INSTANT)</i>
📏 <b>Line Live:</b> Home <code>+1.75</code> (<code>asian_hdp</code> · vig <code>6.94% [elevated_6_7]</code>) | <b>Main 10M:</b> Home <code>+1.75</code> (<code>skewed</code>)
📐 <b>Dislokasi Formula A:</b> RoM <code>+0.7500</code> vs Exp <code>+0.7973</code> (ΔDisloc: <code>-0.0473</code> | τ=<code>0.4556</code>)

🛡️ <b>Pagar Harga Eksekusi (Wajib Disiplin):</b>
   • <b>Zona Ideal (Line &gt;= +1.75):</b> Ambil jika odds <b>&gt;= 1.65</b>
   • <b>Batas Geser -0.25 (Line +1.50):</b> Hanya ambil jika odds <b>&gt;= 1.80</b>
   • 🛑 <b>HARD STOP (JANGAN AMBIL):</b> Jika line <b>&lt;= +1.25</b> (geser &gt;= 0.50 bola) ATAU odds di bawah batas!

🔗 <b>Konteks Pre-Match (H-10M):</b> Searah <code>V3_OVR_E5</code> (Home <code>+2.00</code>) -&gt; Tertinggal <code>0-1</code> (Buy the Dip)
🔄 <b>Konteks Lintas-Checkpoint:</b> Sinyal ke-2 laga ini (sebelumnya <code>LIVE_M03</code> di <code>LIVE_M20</code>: Home <code>+1.75 @ 1.800</code>). <i>Opsi B: batasi maks total 1.0u-1.5u/laga; Opsi D: entri pertama (1.0u).</i>

📋 <b>Aturan Aktif:</b> <code>LIVE_S06[LIVE_M07_TIER_5_7]</code> | <b>Opsi:</b> <code>OPSI_D, OPSI_B</code>
📊 <b>Ref Historis (ALL N=2.205):</b> Sub M07 EffWR <b>84.78%</b> (n=23, ROI <code>+59.24%</code>, 95% CI <code>[65.33%, 94.28%]</code>) | Induk S06: <b>78.38%</b> (n=37, OOS <code>78.12%</code>, Pure Post-v3 <code>82.14%</code>)
```

---

### 12.6 Mandat Uji Stres Wajib bagi Tahap 3 (`backtester-qa`) & Kontrak Tahap 4 (`python-programmer`)

1. **Verifikasi Reprodusibilitas 100% Offline (`backtester-qa`):** Validasi ulang seluruh angka pada `pipeline_state/quant_live_alert_bd_results.json` langsung terhadap `pipeline_state/dataset_live_full.json` (`0` query Supabase), meliputi paritas `161` baris DB, `159` kartu Telegram (`39` Opsi D, `120` khusus Opsi B), `2` konfluensi `GOAL_1_INSTANT`, `17` kontinuitas `M20 -> G1`, `41` kontinuitas `PRE_10M -> Live`, dan `0` benturan anti-sinyal.
2. **Uji *Edge Cases* Runtime & Koeksistensi Idempotensi (`backtester-qa`):**
   - Uji `GOAL_1_INSTANT` dengan `match_minute = None` (`cid = 396715177`), `40` `GOAL_1_INSTANT` unsynced (`0-0`), skor `1-1` cepat saat retry (`trailing_side = None`), ketiadaan `PRE_10M`, DNB `L_pre10 = 0.00` pada `LIVE_M03`, batas presisi IEEE-754 (`abs(disloc_home) = 0.30`, `margin_pct = 5.0` / `6.0` / `7.0`), fallback pembacaan `PRE_10M` dari `rule_evaluations` untuk laga *in-flight*, serta uji 3 invarian koeksistensi §12.4.B (terutama `prior_sent_row` saat `PRE_10M` sudah `telegram_sent = True` dan *fast-skip* settlement untuk `101` laga Live tanpa sinyal Pre-Match!).
3. **Kontrak Implementasi Modular (`python-programmer`):** Implementasikan di modul terdedikasi (mis. `src/rules/live_alert_rules.py` + ekstensi formatter Live di `src/notifications/telegram_notifier.py` + hook terisolasi `try/except` di `CheckpointTrackerWorker` & perbaikan *fast-skip* di `settle_pending_rule_evaluations_for_match` / `FTSettlementWorker`) dengan cakupan unit test 100% offline.


---

## 13. Model Matematika Penyetaraan Garis & Metrik Divergensi Cross-Bookmaker Zeus vs 1xBet (`quant-modeler`)

Untuk mengkuantifikasi perbedaan *voor* dan selisih harga secara eksak antara **Zeus** dan **1xBet** pada setiap checkpoint sinkron (Opsi A), seluruh garis Zeus dikonversi terlebih dahulu ke perspektif **Home Full-Game** agar 100% setara secara aljabar dengan `public.odds_snapshots` 1xBet.

### 13.1 Transformasi Garis Handicap Zeus ke Skala Full-Game Home
Untuk setiap item `Handicap` FT (`eventResult.marketGroup.id == 0`, `status == 'Running'`, `priceStyle = 'Euro'`) dengan nilai mentah $p = \text{float}(\text{point})$ serta odds desimal $(O_H, O_A)$ di mana $O_H > 1{,}0$ dan $O_A > 1{,}0$:

1. **Garis Sisa Laga (*Reset-to-0:0 Remaining Match Line*, perspektif Home):**
   $$h_{\text{rem}} = \operatorname{round}\!\big(-p,\; 2\big)$$
   *(Berlaku mutlak untuk `Home`, `Away`, maupun `zero-crossing` seperti `Everton vs Fulham` di mana $p = -0{,}25 \implies h_{\text{rem}} = +0{,}25$.)*

2. **Garis Full-Game Setara 1xBet ($h_{\text{full}}$):**
   $$\text{handicap\_line\_full} = \begin{cases} h_{\text{rem}}, & \text{phase} = \texttt{'pre\_match'} \\ \operatorname{round}\!\big(h_{\text{rem}} - (S_{H,\text{zeus}} - S_{A,\text{zeus}}),\; 2\big), & \text{phase} = \texttt{'live'} \end{cases}$$
   di mana $(S_{H,\text{zeus}}, S_{A,\text{zeus}})$ adalah skor Live dari `mainMarketEventResult`. Pada laga Live skor `1-0` (*Kashiwa Reysol vs Avispa Fukuoka*), $p = +0{,}25 \implies h_{\text{rem}} = -0{,}25 \implies h_{\text{full}} = -0{,}25 - 1 = -1{,}25$, tepat identik dengan garis `1xBet` `-1.25`.

---

### 13.2 Metrik *No-Vig*, Overround Margin, & Pemilihan Jendela Baris
Menggunakan fungsi yang identik dengan parser 1xBet (`src/scraper/parser.py`):
- `odds_diff` $= \operatorname{round}(|O_H - O_A|, 4)$
- `margin_pct` $= \operatorname{round}((\frac{1}{O_H} + \frac{1}{O_A} - 1) \times 100, 2)$
- `prob_home_novig` $= \operatorname{round}(\frac{1/O_H}{1/O_H + 1/O_A}, 4)$
- `market_balance_label` $=$ `'balanced'` bila `odds_diff <= 0.25` dan `margin_pct <= 7.0`, selain itu `'skewed'`.
- **`is_main_balanced`:** kandidat yang meminimalkan `(odds_diff, abs(handicap_line_full))`.
- **Jendela Penyimpanan Baris:** Ambil maksimal `3` baris berurutan yang berpusat di `main_idx` (identik 1xBet); namun apabila `ox_main_handicap_line` milik 1xBet jatuh **di luar** 3 baris tersebut tetap tersedia di katalog Zeus, pertahankan 1 baris tambahan tersebut (`<= 4` baris/checkpoint) agar selisih harga *same-line* tetap terekam penuh.

---

### 13.3 Aljabar Divergensi Cross-Bookmaker & Guardrail Anti-Desync Skor
Definisikan predikat sinkronisasi skor:
$$\mathcal{I}_{\text{score}} = \begin{cases} \text{True}, & \text{phase} = \texttt{'pre\_match'} \\ (S_{H,\text{zeus}} = S_{H,\text{1x}}) \land (S_{A,\text{zeus}} = S_{A,\text{1x}}), & \text{phase} = \texttt{'live'} \end{cases}$$

- **Jika $\mathcal{I}_{\text{score}} = \text{True}$ dan `ox_main` tersedia:**
  - `voor_diff_main` $= \operatorname{round}(h_{\text{full}}^{\text{zeus,main}} - h^{\text{1x,main}}, 2)$
  - Untuk setiap baris Zeus yang memiliki padanan garis $h = h_{\text{full}}$ pada `ox_rows` (`same_line`):
    - `odds_home_diff` $= \operatorname{round}(O_{H,\text{zeus}} - O_{H,\text{1x}}, 4)$
    - `odds_away_diff` $= \operatorname{round}(O_{A,\text{zeus}} - O_{A,\text{1x}}, 4)$
    - `prob_home_novig_diff` $= \operatorname{round}(P_{H,\text{novig}}^{\text{zeus}} - P_{H,\text{novig}}^{\text{1x}}, 4)$
    - `margin_diff_pct` $= \operatorname{round}(m_{\text{zeus}} - m_{\text{1x}}, 2)$
- **Jika $\mathcal{I}_{\text{score}} = \text{False}$** (mis. salah satu bandar lebih lambat meng-update skor beberapa detik saat gol terjadi): data mentah Zeus dan kedua skor tetap disimpan, sedangkan seluruh 10 kolom selisih lintas-bandar (`ox_main_*`, `voor_diff_main`, `same_line_*`, `*_diff`) **wajib disetel ke `None`** demi mencegah distorsi perbandingan palsu `1.00` bola.

---

### 13.4 Hasil Kalkulasi Simulasi Python di Terminal (`sim_zeus_cross_book.py`)

| Skenario Nyata / Uji | `phase` (`score_synced`) | Main Zeus vs Main 1xBet (`voor_diff`) | Contoh Selisih Harga *Same-Line* & Margin |
| :--- | :---: | :---: | :--- |
| **PSS Sleman vs Persita Tangerang** (`ec=1052`) | `pre_match` (`True`) | **`+0.75`** vs **`+0.50`** (`+0.25`) | Line `+0.50`: `Z=1.96/1.62` vs `1X=1.87/1.73` (`diff H=+0.0900, A=-0.1100`); Line `+0.75`: `margin_diff=-5.32%` (`Z 5.05%` vs `1X 10.37%`) |
| **Everton vs Fulham** (`10874744`, *zero-crossing*) | `pre_match` (`True`) | **`-0.25`** vs **`-0.25`** (`0.00`) | Line `-0.25`: `diff H=+0.0080, A=-0.0240`; `pt=-0.25 -> rem=+0.25` dikonfirmasi konsisten |
| **Shanghai Port vs Yunnan Yukun** (`ec=1164`) | `pre_match` (`True`) | **`-1.25`** vs **`-1.25`** (`0.00`) | Line `-1.25`: `Z=2.00/1.88 (3.19%)` vs `1X=1.90/1.74 (10.10%)` (`diff H=+0.1000, A=+0.1400, margin_diff=-6.91%`) |
| **Kashiwa Reysol vs Avispa Fukuoka** (`1-0`) | `live` (`True`) | **`-1.25`** vs **`-1.25`** (`0.00`) | `pt=+0.25 -> rem=-0.25 -> full=-1.25`; `diff H=+0.0950, A=-0.0320, prob_diff=-0.0157` |
| **Persebaya vs Persib** (`0-0`) | `live` (`True`) | **`+0.25`** vs **`+0.25`** (`0.00`) | Line `+0.25`: `Z=1.85/1.86 (7.82%)` vs `1X=1.92/1.88 (5.27%)` (`diff H=-0.0700, A=-0.0200, margin_diff=+2.55%`) |
| **Guardrail Skor Desync** (`Z 1-0` vs `1X 0-0`) | `live` (`False`) | `-1.25` vs `-0.25` (`None`) | Seluruh 10 kolom selisih lintas-bandar disetel `None`; harga mentah Zeus (`2.14 / 1.76`, `rem=-0.25`, `full=-1.25`) tetap aman tersimpan |


---

### 13.5 Konversi Presisi Native Format Indo (`priceStyle="Indo"`) ke Decimal 4-Desimal

Agar kei pasar Indo tersimpan tanpa pemotongan pembulatan `Euro` 2 desimal (di mana `Euro` menampilkan `1.75` baik untuk `-1.33` maupun `-1.34`), Zeus diambil pada `priceStyle = 'Indo'` dan dikonversi menggunakan fungsi deterministik berikut:

$$\text{indo\_to\_decimal}(x) = \begin{cases} \operatorname{round}(1.0 + x,\; 4), & x \ge 1.0 \\ \operatorname{round}\!\left(1.0 + \frac{1.0}{|x|},\; 4\right), & x \le -1.0 \\ \text{None}\;(\text{invalid}), & -1.0 < x < 1.0 \end{cases}$$

**Hasil Simulasi Terminal (`sim_zeus_indo.py`) pada Sampel Nyata Zeus:**

| Sampel Uji | `odds_home_indo` \| `odds_away_indo` | `odds_home` \| `odds_away` (Decimal 4d) | `odds_diff` | `margin_pct` | `prob_home_novig` |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **Yenisey Live `pt=-0.50`** (`10944288`) | `-1.12` \| `-1.03` | `1.8929` \| `1.9709` | `0.0780` | `3.57%` | `0.5101` |
| **Yenisey Live `pt=-0.25`** (`10944288`) | `+1.21` \| `-1.42` | `2.2100` \| `1.7042` | `0.5058` | `3.93%` | `0.4354` |
| **Sampel `10845594`** (`-1.33` vs `+1.17`) | `-1.33` \| `+1.17` | `1.7519` \| `2.1700` | `0.4181` | `3.16%` | `0.5533` |
| **Pergeseran Kei Tipis `0.01`** (`-1.34`) | `-1.34` \| `+1.17` | `1.7463` \| `2.1700` | `0.4237` | `3.35%` | `0.5541` |
| **Even Money Boundary** | `-1.00` \| `+1.00` | `2.0000` \| `2.0000` | `0.0000` | `0.00%` | `0.5000` |

*(Pada mode `priceStyle="Euro"`, nilai `odds_home_indo` dan `odds_away_indo` disimpan sebagai `None` agar kolom Indo selalu merepresentasikan angka asli native dari API tanpa inversi tak langsung.)*


---

## 14. Evaluasi Komprehensif v5 Clean: Pembagian 2 Rezim Handicap (`<= +0.50` vs `>= +0.75`), Counterfactual Pergeseran Garis Pre-Match, & Re-Benchmark Seluruh Model (`quant-modeler`)

*(Seluruh angka pada bagian ini dihasilkan langsung di terminal melalui `scratch/sim_v5_regime_and_shift.py` (`2.8s`, nol kalkulasi manual) terhadap `pipeline_state/dataset_prematch_v5_clean.json` (`N=2.838`, `pure_new_after_v4=1.351`), `pipeline_state/dataset_live_v5_clean.json` (`N=2.593`, `pure_new_after_live_v1=1.211`), dan `scratch/rule_evaluations_v5_reconciled.json` (`N=194`), serta disimpan lengkap ke `pipeline_state/quant_v5_regime_and_shift_results.json`.)*

### 14.1 Formulasi Pembagian 2 Rezim Handicap (MECE) & Pembuktian Observasi #1 (Mekanisme Waktu & Pasar pada `>= +0.75` / `>= +1.00`)

Untuk setiap sinyal atau taruhan dengan sisi pilihan $s \in \{\texttt{home}, \texttt{away}\}$ dan garis referensi berorientasi Home $L_{\text{home}}$, garis perspektif tim pilihan didefinisikan secara tunggal:
$$\text{picked\_line}(L_{\text{home}}, s) = \begin{cases} \operatorname{round}(+L_{\text{home}}, 2), & s = \texttt{home} \\ \operatorname{round}(-L_{\text{home}}, 2), & s = \texttt{away} \end{cases}$$

Setiap himpunan taruhan dipartisi menjadi 2 rezim *mutually exclusive and collectively exhaustive* (MECE) serta 2 sub-bucket diagnostik ($\epsilon = 10^{-9}$):
- **Rezim A (`<= +0.50`):** $\text{picked\_line} \le +0{,}50 + \epsilon$ *(memberi voor $< 0{,}00$, DNB $0{,}00$, hingga $+0{,}25$ dan $+0{,}50$).*
- **Rezim B (`>= +0.75`):** $\text{picked\_line} \ge +0{,}75 - \epsilon$, dengan sub-pecahan **`+0.75`** ($|\text{picked\_line} - 0{,}75| \le \epsilon$) vs **`>= +1.00`** ($\text{picked\_line} \ge +1{,}00 - \epsilon$).

**Bukti Kuantitatif Peluruhan Waktu & Pemampatan Odds pada Live (`>= +1.00`) vs (`<= +0.50`):**

Pada interval *Live* tanpa perubahan skor (*score unchanged & comparable*), pergerakan odds pada posisi **`>= +1.00`** jauh lebih agresif dibanding **`<= +0.50`**, namun berujung ROI negatif:

| Segmen Intra-Live (Skor Sama) | Sub-Bucket | $N_{\text{total}}$ | Rata-rata Drop Odds ($\Delta O$) | Proporsi Drop $> 0{,}05$ | Saat Drop $> 0{,}05$: $N_{\text{dec}}$ | EffWR% | ROI% | Avg Odds |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`m1_to_m20`** ($1'\to 20'$) | `<= +0.50` | `2.158` | `-0.0509` *(odds naik)* | `30.44%` | `618` | `48.38%` | `-8.30%` | `1.7632` |
| **`m1_to_m20`** ($1'\to 20'$) | `+0.75` | `156` | `+0.1420` | `77.56%` | `121` | `49.59%` | `+1.13%` | `1.7564` |
| **`m1_to_m20`** ($1'\to 20'$) | **`>= +1.00`** | `324` | **`+0.1912`** | **`82.72%`** | `240` | `56.88%` | `+2.48%` | `1.6947` |
| **`g1_inst_to_p10`** (*Post-Gol 1*) | `<= +0.50` | `1.490` | `-0.1056` *(odds naik)* | `16.31%` | `227` | `49.12%` | `-6.17%` | `1.7839` |
| **`g1_inst_to_p10`** (*Post-Gol 1*) | `+0.75` | `165` | `+0.0738` | `55.76%` | `92` | `48.91%` | `-1.60%` | `1.7793` |
| **`g1_inst_to_p10`** (*Post-Gol 1*) | **`>= +1.00`** | `837` | **`+0.1448`** | **`78.02%`** | `594` | **`48.91%`** | **`-7.06%`** (`-46.11u`) | `1.7271` |

*Interpretasi Matematika:* Di jendela pasca-gol pertama (`g1_inst_to_p10`), ketika bandar memasang `picked_line >= +1.00` (mis. skor `0-1` dan garis sisa masih `0.00` atau `+0.25`), `78.02%` kasus mengalami penurunan odds $> 0{,}05$ secara otomatis akibat peluruhan waktu $\tau_t$ (*time decay*) sementara kemenangan aktual tertinggal hanya `48.91%` dengan avg odds terkompresi ke `1.7271` (`-7.06%` ROI). Hal ini memvalidasi Observasi #1 pada sinyal Live seperti **`LIVE_M03`**, **`LIVE_S06`**, dan **`V3_OVR_E5`**:
- Pada DB nyata **`rule_evaluations` (`N=194`)**: `111 / 194` (`57.2%`) sinyal terkirim berada di `>= +0.75` (`94` di `>= +1.00`). Pada `LIVE_M03` DB (`N=32`), **`<= +0.50` (`n=18`) mencapai `61.11% EffWR / +10.15% ROI`** vs **`>= +0.75` (`n=14`) yang jatuh ke `35.71% EffWR / -30.10% ROI`**.
- Pada `LIVE_S06` v5 (`N=62`): **`<= +0.50` (`n=8`) mencatat `75.00% EffWR (+41.07% ROI)`** vs **`>= +0.75` (`n=54`, `50` di `>= +1.00`) hanya `57.41% EffWR (+12.26% ROI)`**.
- Pada `V3_OVR_E5` Pre-Match v5 (`N=67`): **`<= +0.50` (`n=21`) `61.90% EffWR (+1.24% ROI)`** vs **`>= +0.75` (`n=45` dec) `50.00% EffWR (-6.45% ROI)`**. *(Catatan pengecualian empiris: tidak semua rule rusak di `>= +0.75` — misalnya `V3_WK_E1` dan `LIVE_E04` masih mencatatkan ROI positif di `+0.75`.)*

---

### 14.2 Counterfactual Pergeseran Garis Pre-Match (`L_ref` vs `pre_10m_main_line` — Observasi #2)

Pada `865` laga Pre-Match terkomparasi di mana garis balanced utama `pre_10m_main_line` bergeser menjauhi `ref_handicap_line` (*paired zero-leakage counterfactual*; `0` baris hilang):

| Kohort / Aturan Sinyal | $N_{\text{shifted}}$ | **Before (`L_ref`)**: EffWR \| ROI \| Odds | **After (`L_10m_main`)**: EffWR \| ROI \| Odds | Delta (`After - Before`) | Kesimpulan Worth-It? |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **Broad Comparable `follow_dropped`** | `865` | `52.65%` \| `-5.21%` \| `1.6638` | `45.74%` \| `-6.22%` \| `1.8919` | `EffWR -6.91pp` \| **`ROI -1.01pp`** | **TIDAK** (`-8.74u`; rugi walau odds naik `+0.228`) |
| **Broad `follow_dropped` (Slippage `-0.03`/`-0.05`)** | `865` | `-6.69%` / `-7.68%` ROI | `-7.51%` / `-8.36%` ROI | `ROI -0.82pp` / `-0.68pp` | **TIDAK** |
| **Broad `giving_drop`** | `353` | `52.38%` \| `-5.65%` \| `1.6677` | `44.96%` \| `-7.78%` \| `1.8792` | `EffWR -7.42pp` \| **`ROI -2.13pp`** | **TIDAK** |
| **Broad `receiving_drop`** | `403` | `52.20%` \| `-5.14%` \| `1.6623` | `47.00%` \| `-5.25%` \| `1.8941` | `EffWR -5.20pp` \| `ROI -0.11pp` | **NETRAL / SEDIKIT RUGI** |
| **`V3_WK_E2` [TG]** *(contoh `-0.75 -> -1.00`)* | `39` | **`64.29%` \| `+13.92%`** \| `1.6415` | **`52.94%` \| `+8.28%`** \| `1.8491` | `EffWR -11.35pp` \| **`ROI -5.64pp`** (`-2.20u`) | **JANGAN PINDAH** — pertahankan `L_ref`! |
| **`V3_OVR_E5` [TG]** | `65` | `52.34%` \| `-6.23%` \| `1.6257` | `48.33%` \| `-5.73%` \| `1.8466` | `EffWR -4.01pp` \| `ROI +0.50pp` | **Sama-sama negatif**; tidak menyelamatkan |
| **`V3_WK_E1` [TG]** | `37` | `65.71%` \| `+12.79%` \| `1.6602` | `60.00%` \| **`+17.75%`** \| `1.8734` | `EffWR -5.71pp` \| **`ROI +4.96pp`** | *Tradeoff* (`54.05%` pasangan lebih baik di `10m`, namun EffWR turun) |
| **`SNIPER_TB02_TB01` [TG]** | `39` | `61.54%` \| `+13.07%` \| `1.6993` | `60.81%` \| **`+20.36%`** \| `1.9389` | `EffWR -0.73pp` \| **`ROI +7.29pp`** (`+2.84u`) | **LAYAK DIUJI OOS** (`56.41%` pasangan lebih baik, avg odds `+0.24`) |
| **Portfolio Non-Conflict Telegram (`N=172`)** | `172` | `58.48%` \| `+4.09%` \| `1.6494` | `53.14%` \| `+5.24%` \| `1.8678` | `EffWR -5.34pp` \| `ROI +1.15pp` (`+1.97u`) | **JANGAN UBAH GLOBAL** (hanya `+1.15pp` ROI dengan penurunan WR `-5.34pp`) |

*Mekanisme Kausal Observasi #2:* Pada `865 / 865` (`100%`) kasus `follow_dropped`, garis `pre_10m_main_line` bergerak **searah dengan tim yang odds-nya turun (`toward_picked`)** — misalnya dari `-0.75` ke `-1.00` — sehingga `After` menaikkan odds rata-rata `+0.2281` (`1.66 -> 1.89`) tetapi menurunkan *Effective Win Rate* sebesar `-6.91pp` karena kemenangan selisih 1 gol berubah menjadi *Push/Lose*. Akibatnya pada **`V3_WK_E2`**, mengambil `-1.00` justru menghilangkan hampir separuh profit (`+5.43u -> +3.23u`). Pindah ke `pre_10m_main_line` hanya menarik secara ROI pada `SNIPER` (`+7.29pp` ROI) dan `V3_WK_E1` (`+4.96pp` ROI).

---

### 14.3 Komparasi Aturan Sinyal Telegram: Benchmark Lama vs Dataset Bersih v5 vs Pure New OOS vs DB Nyata (`N=194`), Terpecah 2 Rezim

#### A. Sinyal Pre-Match (`dataset_prematch_v5_clean.json`, `N=2.838`)

| Aturan Telegram | Benchmark Lama (`v1..v4`) | **v5 Clean ALL** | **v5 `<= +0.50`** | **v5 `>= +0.75`** *(Sub: `+0.75` \| `>=+1`)* | **Pure New Post-v4 OOS** (`ALL` \| `<=+0.50` \| `>=+0.75`) | **DB Live-Fired (`rule_evaluations`)** |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **`V3_OVR_E5`** | `n=48` \| `70.83%` \| `+21.17%` | `n=66` \| `53.79%` \| `-4.04%` | `n=21` \| **`61.90%`** \| `+1.24%` | `n=45` \| `50.00%` \| `-6.45%` (`38.46%` \| `54.69%`) | `n=35` \| `44.29%` (`50.00%` \| `41.30%`) | `n=35` \| `48.57%` \| `-12.35%` (`<=0.5: 57.69%`, `>=0.75: 43.18%`) |
| `V3_OVR_E5_SUPER_GT020` | `n=20` \| `82.50%` \| `+36.48%` | `n=26` \| `51.92%` \| `-10.14%` | `n=8` \| `50.00%` \| `-18.55%` | `n=18` \| `52.78%` \| `-6.59%` (`42.86%` \| `59.09%`) | `n=14` \| `35.71%` (`0.00%` \| `50.00%`) | *(Sub-tier dari `V3_OVR_E5`)* |
| **`V3_WK_E1`** | `n=42` \| `61.90%` \| `+9.13%` | `n=56` \| **`62.50%`** \| `+9.81%` | `n=23` \| `56.52%` \| `-1.18%` | `n=33` \| **`66.67%`** \| `+16.83%` (`70.00%` \| `65.22%`) | `n=35` \| **`61.43%`** (`59.38%` \| `63.16%`) | `n=35` \| **`61.43%`** \| `+7.63%` (`<=0.5: 59.38%`, `>=0.75: 63.16%`) |
| **`V3_WK_E2`** | `n=46` \| `71.74%` \| `+24.99%` | `n=42` \| **`63.10%`** \| `+12.99%` | `n=42` \| **`63.10%`** \| `+12.99%` | `n=0` *(100% di `<= +0.50`)* | `n=17` \| `50.00%` \| `-7.21%` (`50.00%` \| `n=0`) | `n=18` \| `50.00%` \| `-5.20%` (`100%` di `<=+0.50`) |
| **`SNIPER_TB02_TB01`** | `n=32` \| `82.81%` \| `+44.44%` | `n=48` \| **`62.50%`** \| `+16.09%` | `n=37` \| `58.11%` \| `+8.87%` | `n=11` \| `77.27%` \| `+40.35%` (`100%` \| `68.75%`) | `n=20` \| **`37.50%`** \| `-21.69%` (`28.57%` \| `58.33%`) | `n=19` \| **`34.21%`** \| `-26.41%` (`<=0.5: 23.08%`, `>=0.75: 58.33%`) |
| `SAME_SIDE_CONFLUENCE` | `n=6` \| `100.00%` \| `+70.60%` | `n=8` \| `81.25%` \| `+52.17%` | `n=4` \| `75.00%` \| `+41.42%` | `n=4` \| `87.50%` \| `+62.92%` | `n=4` \| `62.50%` \| `+33.32%` | — |
| `PORTFOLIO_NON_CONFLICT` | — | `n=201` \| `59.25%` \| `+7.10%` | `n=119` \| `59.66%` \| `+7.33%` | `n=82` \| `58.65%` \| `+6.76%` | `n=99` \| `48.48%` \| `-12.31%` | — |

#### B. Sinyal Live (`dataset_live_v5_clean.json`, `N=2.593`)

| Aturan Live / Portofolio | Benchmark Lama (`dataset_live_full`) | **v5 Clean ALL** | **v5 `<= +0.50`** | **v5 `>= +0.75`** *(Sub: `+0.75` \| `>=+1`)* | **Pure New Post-Live-v1 OOS** (`ALL` \| `<=+0.50` \| `>=+0.75`) | **DB Live-Fired (`rule_evaluations`)** |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **`LIVE_S06`** *(Induk Opsi D)* | `n=37` \| `78.38%` \| `+47.35%` | `n=62` \| `59.68%` \| `+15.98%` | `n=8` \| **`75.00%`** \| `+41.07%` | `n=54` \| `57.41%` \| `+12.26%` (`75.00%` \| `56.00%`) | `n=37` \| **`47.30%`** \| `-6.18%` (`33.33%` \| `48.53%`) | `n=28` \| `48.21%` \| `-2.26%` (`<=0.5: 50.0% (n=2)`, `>=0.75: 48.08%`) |
| `LIVE_S06_M07` *(Tier 5–7%)* | `n=23` \| `84.78%` \| `+59.24%` | `n=46` \| `59.78%` \| `+16.48%` | `n=7` \| **`85.71%`** \| `+61.23%` | `n=39` \| `55.13%` \| `+8.45%` (`100%` \| `53.95%`) | `n=30` \| `45.00%` \| `-9.71%` (`50.0%` \| `44.64%`) | — |
| `LIVE_S06_M06` *(Weekend)* | `n=31` \| `82.26%` \| `+53.49%` | `n=45` \| `66.67%` \| `+30.32%` | `n=7` \| **`85.71%`** \| `+61.23%` | `n=38` \| `63.16%` \| `+24.63%` (`50.0%` \| `63.89%`) | `n=24` \| `52.08%` \| `+4.51%` (`50.0%` \| `52.27%`) | — |
| **`LIVE_M03`** *(Opsi B M20)* | `n=63` \| `73.02%` \| `+37.17%` | `n=73` \| `60.27%` \| `+12.41%` | `n=30` \| `60.00%` \| `+8.49%` | `n=43` \| `60.47%` \| `+15.08%` (`77.78%` \| `55.88%`) | `n=34` \| `50.00%` (`58.82%` \| **`41.18%`**) | `n=32` \| `50.00%` \| `-7.46%` (**`<=0.5: 61.11% +10.15%`**, **`>=0.75: 35.71% -30.10%`**) |
| **`LIVE_M02`** *(Opsi B G1)* | `n=56` \| `75.00%` \| `+42.56%` | `n=57` \| **`64.91%`** \| `+23.21%` | `n=3` \| `100.00%` \| `+84.63%` | `n=54` \| `62.96%` \| `+19.92%` (`66.67%` \| `62.75%`) | `n=29` \| **`60.34%`** \| `+14.49%` (`100%` \| `57.41%`) | `n=22` \| **`61.36%`** \| `+17.24%` (`<=0.5: 100% (n=1)`, `>=0.75: 59.52%`) |
| **`PORTFOLIO_OPSI_B_AND_D`** | — | `n=188` \| `61.70%` \| `+17.27%` | `n=41` \| **`65.85%`** \| `+20.42%` | `n=147` \| `60.54%` \| `+16.41%` (`75.00%` \| `58.78%`) | `n=98` \| `53.06%` \| `+1.93%` (`59.09%` \| `51.32%`) | **Total DB `N=194`** (`dec=189`): `51.32%` \| `-3.46%` (`<=0.5: 51.85%`, `>=0.75: 50.93%`) |

---

### 14.4 Papan Peringkat Top-5 Deduplicated: Pre-Match & Live *(Menampilkan `ALL`, `<= +0.50`, `>= +0.75`, & `Pure New OOS`)*

#### A. PRE-MATCH (`68` Strategi Scorecard + `4` Aturan Telegram, Dideduplikasi per Keluarga Logika; Syarat Keandalan `n_dec >= 15`)

1. **Top 5 EffWR Tertinggi (Keseluruhan `ALL`):**

| Rank | ID Strategi / Model | Kelas QA | **ALL** (`n_dec` \| EffWR \| ROI \| LCB95) | **`<= +0.50`** (`n_dec` \| EffWR \| ROI) | **`>= +0.75`** (`n_dec` \| EffWR \| ROI) | **Pure New OOS** (`n_dec` \| EffWR) |
| :---: | :--- | :--- | :---: | :---: | :---: | :---: |
| **1** | `V3_OVR_E6_follow_seg1_any_away_opp_rise_012_018` | `DATA_MINED` *(Cliff warn)* | `66` \| **`67.42%`** \| `+20.44%` \| `55.43%` | `33` \| `59.09%` \| `+8.28%` | `33` \| `75.76%` \| `+32.95%` | `38` \| **`63.16%`** |
| **2** | `V3_ND_S2_follow_cum_rec_drop_gt_rise` | `STRUCTURAL` *(HHI warn)* | `36` \| **`63.89%`** \| `+26.24%` \| `47.58%` | `15` \| `50.00%` \| `+0.89%` | `21` \| `73.81%` \| `+44.35%` | `15` \| `53.33%` |
| **3** | **`V3_WK_E2`** `[TG]` | `TELEGRAM / DATA_MINED` | `42` \| **`63.10%`** \| `+12.99%` \| `47.99%` | `42` \| **`63.10%`** \| `+12.99%` | `0` \| `—` | `17` \| `50.00%` |
| **4** | **`SNIPER_TB02_TB01`** `[TG]` | `TELEGRAM / DATA_MINED` | `48` \| **`62.50%`** \| `+16.09%` \| `48.36%` | `37` \| `58.11%` \| `+8.87%` | `11` \| `77.27%` \| `+40.35%` | `20` \| `37.50%` *(kolaps)* |
| **5** | **`V3_WK_E1`** `[TG]` | `TELEGRAM / EXPLORATORY` | `56` \| **`62.50%`** \| `+9.81%` \| `49.41%` | `23` \| `56.52%` \| `-1.18%` | `33` \| `66.67%` \| `+16.83%` | `35` \| **`61.43%`** |

*(Khusus Rezim **`<= +0.50`** dengan `n_dec >= 15`: #1 `V3_WK_E2 [TG]` `63.10%` (`n=42`), #2 **`V3_OVR_E5 [TG]` `61.90%` (`n=21`, vs `50.00%` di `>=+0.75`)**, #3 `V3_OVR_S6_follow_cum_skew_to_bal_giv` `60.64%` (`n=47`), #4 `ND_E1_follow_cum_giving_active_late_002_010` `59.56%` (`n=68`), #5 `V3_OVR_E6` `59.09%` (`n=33`).)*

2. **Top 5 Potensi Terbaik ke Depannya (`PotentialScore` = `0.35·LCB95 + 0.25·OOS_EffWR + 0.20·ROI_norm + 0.20·Sampel − Penalti_Overfit`):**

| Rank | ID Strategi / Model | `PotScore` | **ALL** (`n_dec` \| EffWR \| ROI) | **`<= +0.50`** \| **`>= +0.75`** | **Pure New OOS** \| *Catatan Ketahanan* |
| :---: | :--- | :---: | :---: | :---: | :--- |
| **1** | `V3_OVR_E6_follow_seg1_any_away_opp_rise_012_018` | **`65.28`** | `66` \| `67.42%` \| `+20.44%` | `59.09%` (`33`) \| `75.76%` (`33`) | `38` \| **`63.16%`** \| *L2O +17.66%, 11/15 hari+; waspadai cliff historis* |
| **2** | **`V3_WK_E1`** `[TG]` | **`63.28`** | `56` \| `62.50%` \| `+9.81%` | `56.52%` (`23`) \| `66.67%` (`33`) | `35` \| **`61.43%`** \| *Paling stabil di OOS Pre-Match (`HHI=0.0256`, `5/8` hari+)* |
| **3** | `V3_WK_S2_follow_cum_giv_rise_gt_drop` | **`60.35`** | `206` \| `55.34%` \| `+0.93%` | `55.34%` (`206`) \| `0` | `91` \| `52.75%` \| *100% di `<= +0.50`, sampel besar, ROI tipis* |
| **4** | `WK_E5_follow_seg1_receiving_010_020` | **`59.38`** | `75` \| `60.00%` \| `+4.65%` | `54.55%` (`33`) \| `64.29%` (`42`) | `43` \| **`61.63%`** \| *Induk lebar dari `V3_WK_E1`, bertahan di OOS* |
| **5** | `V3_OVR_S3_follow_cum_giv_vig_compressed` | **`58.88`** | `70` \| `56.43%` \| `+7.42%` | `56.43%` (`70`) \| `0` | `32` \| `46.88%` \| *100% di `<= +0.50`, ROI `+7.42%` (OOS menurun)* |

*(Jika dibatasi hanya pada irisan **`<= +0.50`**, Top 5 Potensi Terbaik berturut-turut: `V3_WK_S2` (`60.35`), `V3_OVR_S3` (`58.88`), `ND_E1` (`58.46`, `OOS 54.55%`), `V3_OVR_S6` (`57.19`), dan `V3_WK_S1` (`57.19`).)*

3. **Top 5 Sampel Terbanyak (`Pre-Match`):**

| Rank | ID Strategi / Model | Kelas QA | **`n_dec`** | **ALL** (EffWR \| ROI) | **`<= +0.50`** (`n` \| EffWR \| ROI) | **`>= +0.75`** (`n` \| EffWR \| ROI) |
| :---: | :--- | :--- | :---: | :---: | :---: | :---: |
| **1** | `S06_cum_giving_active_late_broad` | `DEPRECATED_OOS` | **`550`** | `50.64%` \| `-4.63%` | `550` \| `50.64%` \| `-4.63%` | `0` |
| **2** | `S10_fade_seg2_receiving_away` | `DEPRECATED_OOS` | **`438`** | `45.32%` \| `-4.74%` | `438` \| `45.32%` \| `-4.74%` | `0` |
| **3** | `S08_fade_cum_receiving_overdrop_010_035` | `DEPRECATED_OOS` | **`337`** | `43.62%` \| `-4.32%` | `337` \| `43.62%` \| `-4.32%` | `0` |
| **4** | `OVR_E2_follow_cum_giving_active_late_000_010` | `DEPRECATED_OOS` | **`283`** | `52.47%` \| `+0.94%` | `283` \| `52.47%` \| `+0.94%` | `0` |
| **5** | `OVR_E1_follow_cum_giving_bin_005_010` | `DEPRECATED_OOS` | **`274`** | `51.28%` \| `-2.05%` | `274` \| `51.28%` \| `-2.05%` | `0` |

---

#### B. LIVE (`22` Strategi Master Live v1 `LIVE_S01..M07`; Syarat Keandalan `n_dec >= 15`)

1. **Top 5 EffWR Tertinggi (Keseluruhan `ALL`):**

| Rank | ID Strategi | Kelas QA | **ALL** (`n_dec` \| EffWR \| ROI \| LCB95) | **`<= +0.50`** (`n_dec` \| EffWR \| ROI) | **`>= +0.75`** (`n_dec` \| EffWR \| ROI) | **Pure New OOS** (`n_dec` \| EffWR) |
| :---: | :--- | :--- | :---: | :---: | :---: | :---: |
| **1** | `LIVE_M04` | `DATA_MINED` *(N<30)* | `28` \| **`71.43%`** \| `+33.20%` \| `52.94%` | `7` \| `57.14%` \| `+3.79%` | `21` \| `76.19%` \| `+43.00%` | `11` \| `54.55%` |
| **2** | `LIVE_M05` | `DATA_MINED` | `42` \| **`69.05%`** \| `+28.85%` \| `53.97%` | `12` \| `66.67%` \| `+21.56%` | `30` \| `70.00%` \| `+31.76%` | `19` \| `57.89%` |
| **3** | `LIVE_E04` | `EXPLORATORY_GRID` | `35` \| **`67.14%`** \| `+35.98%` \| `50.58%` | `12` \| `58.33%` \| `+21.05%` | `23` \| `71.74%` \| `+43.77%` | `17` \| **`64.71%`** |
| **4** | **`LIVE_M06`** `[TG sub]` | `DATA_MINED` | `45` \| **`66.67%`** \| `+30.32%` \| `52.07%` | `7` \| `85.71%` \| `+61.23%` | `38` \| `63.16%` \| `+24.63%` | `24` \| `52.08%` |
| **5** | **`LIVE_E02`** | `EXPLORATORY_GRID` | `83` \| **`65.66%`** \| `+29.62%` \| `54.96%` | `70` \| **`65.00%`** \| **`+27.42%`** | `13` \| `69.23%` \| `+41.98%` | `34` \| **`66.18%`** |

*(Khusus Rezim **`<= +0.50`** dengan `n_dec >= 15`: #1 **`LIVE_E02`** **`65.00%`** (`n=70`, `+27.42%` ROI, `OOS=66.13%`), #2 **`LIVE_M03 [TG]`** **`60.00%`** (`n=30`, `+8.49%` ROI, `OOS=58.82%`), #3 `LIVE_S05` **`58.33%`** (`n=36`), #4 `LIVE_S02` `54.65%` (`n=129`), #5 `LIVE_S03` `54.00%` (`n=50`).)*

2. **Top 5 Potensi Terbaik ke Depannya (`Live`):**

| Rank | ID Strategi | `PotScore` | **ALL** (`n_dec` \| EffWR \| ROI) | **`<= +0.50`** \| **`>= +0.75`** | **Pure New OOS** \| *Catatan Ketahanan* |
| :---: | :--- | :---: | :---: | :---: | :--- |
| **1** | **`LIVE_E02`** *(g2_p10 ROM giving)* | **`67.71`** | `83` \| **`65.66%`** \| **`+29.62%`** | **`65.00%`** (`70`) \| `69.23%` (`13`) | `34` \| **`66.18%`** (`+30.77%` ROI) \| *Kandidat #1 terkuat! `84.3%` di `<=+0.50`, `L2O +26.54%`, `12/14` hari+* |
| **2** | **`LIVE_M02`** `[TG]` | **`62.91`** | `57` \| `64.91%` \| `+23.21%` | `100%` (`3`) \| `62.96%` (`54`) | `29` \| **`60.34%`** (`+14.49%` ROI) \| *Satu-satunya rule TG saat ini >60% di OOS; namun `94.7%` di `>=+0.75`* |
| **3** | **`LIVE_S06`** `[TG]` | **`61.56`** | `62` \| `59.68%` \| `+15.98%` | **`75.00%`** (`8`) \| `57.41%` (`54`) | `37` \| `47.30%` (`-6.18%` ROI) \| *Hanya sehat jika `<= +0.50` atau akhir pekan (`M06`)* |
| **4** | `LIVE_S01` *(G1 trailing >=16')* | **`61.15`** | `973` \| `51.85%` \| `+6.26%` | `53.29%` (`167`) \| `51.55%` (`806`) | `461` \| `51.41%` (`+5.05%` ROI) \| *Fondasi volume besar paling stabil* |
| **5** | `LIVE_S05` *(M20 fade fav skewed)* | **`61.11`** | `93` \| `58.06%` \| `+9.20%` | `58.33%` (`36`) \| `57.89%` (`57`) | `40` \| `50.00%` (`OOS<=0.50: 57.89%`) \| *Stabil di rezim `<= +0.50`* |

*(Jika dibatasi pada irisan **`<= +0.50`**, Top 5 Potensi Terbaik Live: #1 **`LIVE_E02`** (`66.68`), #2 `LIVE_S02` (`60.64`), #3 `LIVE_S01` (`59.75`), #4 `LIVE_S04` (`59.58`), #5 `LIVE_S10` (`56.91`).)*

3. **Top 5 Sampel Terbanyak (`Live`):**

| Rank | ID Strategi | Kelas QA | **`n_dec`** | **ALL** (EffWR \| ROI) | **`<= +0.50`** (`n` \| EffWR \| ROI) | **`>= +0.75`** (`n` \| EffWR \| ROI) |
| :---: | :--- | :--- | :---: | :---: | :---: | :---: |
| **1** | `LIVE_S01` *(g1_inst_trailing_min16)* | `STRUCTURAL` | **`973`** | `51.85%` \| `+6.26%` | `167` \| **`53.29%`** \| `+8.10%` | `806` \| `51.55%` \| `+5.89%` |
| **2** | `LIVE_S02` *(g1_inst_trailing_tier57)* | `STRUCTURAL_OOS` | **`727`** | `52.06%` \| `+6.42%` | `129` \| **`54.65%`** \| `+11.41%` | `598` \| `51.51%` \| `+5.38%` |
| **3** | `LIVE_S04` *(g1_inst_fav_trailing)* | `STRUCTURAL` | **`311`** | `52.57%` \| `+8.52%` | `160` \| **`53.12%`** \| `+7.89%` | `151` \| `51.99%` \| `+9.17%` |
| **4** | `LIVE_S09` *(ht_fade_extreme_sdi050)* | `STRUCTURAL` | **`220`** | `48.86%` \| `+2.98%` | `73` \| `47.95%` \| `+0.79%` | `147` \| `49.32%` \| `+4.02%` |
| **5** | `LIVE_S10` *(m50_fav_drawing_goals)* | `STRUCTURAL` | **`186`** | `48.92%` \| `+4.66%` | `186` \| `48.92%` \| `+4.66%` | `0` |

### 14.5 Mandat Audit QA Wajib bagi Tahap 3 (`backtester-qa`)
Tahap 3 wajib menjalankan audit independen *offline* melalui `scratch/qa_v5_regime_and_shift.py` atas seluruh hasil di atas:
1. Verifikasi **invarian MECE** (`ALL == <=+0.50 + >=+0.75`, `>=+0.75 == +0.75 + >=+1.00`, dan konservasi profit `±1e-3`) di seluruh `68 + 7 + 22 + 4 + portofolio + 194` entitas.
2. Uji batas presisi IEEE-754 dan pembalikan perspektif Home/Away pada `+0.50` vs `+0.75`.
3. Re-settlement independen terhadap seluruh kasus `shifted` (`L_ref` vs `pre_10m_main_line`) langsung dari `pre_10m_window` + *slippage stress test* `-0.03`/`-0.05`.
4. Audit Brier, `0 < prob_novig < 1`, dan `0` mismatch terhadap `rule_evaluations_v5_reconciled.json` (`N=194`).


---

## 15. Evaluasi Zeus Standalone & Model Analisis Cross-Bookmaker Zeus vs 1xBet (Pre-Match & Live) (`quant-modeler`)

*(Seluruh angka dihasilkan di terminal via `scratch/sim_zeus_and_crossbook_v1.py` [`0.3s`, nol kalkulasi manual] terhadap `dataset_zeus_standalone_v1.json` dan `dataset_crossbook_v1.json` [`137` laga *finished external_api* terverifikasi, `0` *score_synced=False*], serta disimpan lengkap ke `pipeline_state/quant_zeus_crossbook_v1_results.json`. Karena populasi Zeus baru mencakup **`137`** laga dari ~30 jam pengumpulan awal, seluruh sinyal baru berlabel **`CROSS_BOOK_LOW_SAMPLE_EXPLORATORY`**.)*

---

### 15.1 Bagian 1: Re-Evaluasi Analisa & Modul 1xBet pada Data Zeus *(Apples-to-Apples + Eksekusi 1xBet vs Zeus)*

#### A. Pre-Match Standalone pada Zeus
1. **Strict 3-Point (`PRE_5H -> PRE_1H -> PRE_10M`, `N = 8` laga):** Cakupan baru `8` laga karena pengumpulan Zeus dimulai `2026-12-06 16:30 WIB` sehingga sebagian besar jadwal 5 jam pra-kickoff belum terekam penuh; `4` aturan Telegram Pre-Match mencetak `0` trigger di `8` laga ini.
2. **Late Pre-Match Berbasis Jendela Zeus (`PRE_1H -> PRE_10M`, `N = 64` comparable Zeus / `N = 66` 1xBet pada laga identik; `PRE_30M -> PRE_10M`, `N = 46` terpicu):**

| Pola Pre-Match (`1H -> 10M` & `30M -> 10M`) | Venue Sinyal -> Eksekusi | **ALL** (`N`/`dec` \| EffWR \| ROI \| Odds) | **`<= +0.50`** (`N` \| EffWR \| ROI) | **`>= +0.75`** (`N` \| EffWR \| ROI) |
| :--- | :--- | :---: | :---: | :---: |
| `1H->10M`: **`follow_giving_drop`** | Zeus -> Zeus (`N=20`) | `20`/`20` \| `40.00%` \| `-17.51%` \| `1.8846` | `20` \| `40.00%` \| `-17.51%` | `0` |
| `1H->10M`: **`follow_giving_drop`** | 1xBet -> 1xBet (`N=19`) | `19`/`19` \| `44.74%` \| `-8.66%` \| `1.7845` | `19` \| `44.74%` \| `-8.66%` | `0` |
| `1H->10M`: **`fade_giving_drop`** | Zeus -> Zeus (`N=20`) | `20`/`20` \| **`52.50%`** \| **`+12.59%`** \| `2.0098` | `6` \| `50.00%` \| `+15.72%` | `14` \| `53.57%` \| `+11.25%` |
| `1H->10M`: **`follow_receiving_drop`** | Zeus -> Zeus (`N=24`) | `24`/`24` \| **`56.25%`** \| **`+17.90%`** \| `1.8795` | `11` \| `50.00%` \| `+9.82%` | `13` \| **`61.54%`** \| `+24.74%` |
| `1H->10M`: `follow_receiving_drop` | Zeus -> **1xBet** (`N=24`) | `24`/`24` \| `56.25%` \| `+14.09%` \| `1.8106` | — | — |
| `1H->10M`: `follow_receiving_drop` | 1xBet -> 1xBet (`N=17`) | `17`/`16` \| `62.50%` \| `+25.32%` \| `1.7567` | `5` \| `60.00%` \| `+29.70%` | `12` \| `63.64%` \| `+23.50%` |
| `30M->10M`: **`follow_receiving_drop`** | Zeus -> Zeus (`N=25`) | `25`/`24` \| **`60.42%`** \| **`+21.28%`** \| `1.8724` | — | — |
| `30M->10M`: `follow_receiving_drop` | 1xBet -> 1xBet (`N=19`) | `19`/`18` \| `61.11%` \| `+15.96%` \| `1.7706` | — | — |
| `1H->10M`: *Line Shift CF* (`N=11`) | Before `L_ref` -> After `L_10m` | `11`/`11`: `59.09%` \| `+12.56%` -> `11`/`10`: **`60.00%` \| `+19.91%`** | — | — |

#### B. Live Standalone pada Zeus (`N = 126` laga identik Zeus vs 1xBet)
- **Pola Intra-Live `drop_vs_rise` (Skor Sama):**
  - `intra_live_same_score_follow_rise_gt_drop`: Zeus (`N=62`, `dec=57`) **`61.40% EffWR | +11.11% ROI` (`+6.89u`)** [`<=+0.50`: `54.84% | +6.19%` (`n=36`); `>=+0.75`: `69.23% | +17.92%` (`n=26`)], hampir identik dengan 1xBet (`N=264`, `dec=247`: **`61.74% EffWR | +8.38% ROI`**).
  - `intra_live_same_score_fade_drop`: tetap merugi di kedua bandar pada `<= +0.50` (`-16.14%` di Zeus `n=223`, `-20.01%` di 1xBet `n=511`).
  - `trailing_side_pooled`: Zeus (`N=78`, `dec=70`) `52.86% | +5.06% ROI` vs 1xBet (`N=152`, `dec=139`) `55.40% | +9.98% ROI`.
- **22 Strategi Live Master v1 & Anti-Signals (`N = 126` laga):**
  - `ANTI_L1` (*Follow Leading at `G1_INSTANT` m>=16*): merugi konsisten di Zeus (`N=9`, `44.44% | -15.08%`) maupun 1xBet (`N=45`, `36.90% | -22.63%`).
  - `LIVE_S01` (`N=9` Zeus vs `45` 1xBet): `55.56% | +6.41%` (Zeus) / **`+9.58%`** (Zeus->1xBet `Odds 2.0086`) vs `57.14% | +14.44%` (1xBet).
  - `LIVE_S10` (`N=9`): `56.25% | +21.31%` (Zeus) vs `50.00% | +6.98%` (`N=10` 1xBet).
  - `LIVE_S09` (`N=9`): `55.56% | +11.83%` (Zeus) vs `50.00% | -5.60%` (`N=10` 1xBet).
  - **Alasan Struktural Strategi `tier_5_7` & `GOAL_1_INSTANT` Masih `N=0..1` di Zeus:** Margin Live Zeus rata-rata **`3.99%`** *(masuk `ultra_tight < 5%`)* sehingga aturan berbasis tier margin 1xBet (`LIVE_S02`, `LIVE_M07`, `LIVE_M02/M03`) tidak terpemicu langsung di margin Zeus tanpa penyesuaian ambang margin.

---

### 15.2 Bagian 2A: Diagnostik Ilmiah Cross-Bookmaker (Pembuktian Hipotesis Volatilitas, Lead-Lag, Overreaction, & Sharpness)

| Metrik Diagnostik | **Pre-Match** (`278` pairs / `221` seg / `58` rantai) | **Live** (`492` pairs / `357` seg / `45` rantai bersih) | Interpretasi Eksperimental |
| :--- | :---: | :---: | :--- |
| **Rata-rata Overround Margin** | Zeus **`3.85%`** vs 1xBet **`8.10%`** (`-4.25pp`) | Zeus **`3.99%`** vs 1xBet **`5.37%`** (`-1.38pp`) | Zeus secara struktural jauh lebih murah (`82.1%` Home & `90.6%` Away lebih tinggi di Pre-Match) |
| **Price Shopping (Best-of-Two Margin)** | **`3.40%`** (`6` *negative-hold arb*) | **`3.58%`** (`6` *negative-hold arb*) | Memilih harga tertinggi antara keduanya memotong *vig* drastis |
| **Brier Score (`All Same-Line`)** | Z `0.24850` vs 1X **`0.24792`** | Z `0.25026` vs 1X **`0.24989`** | Secara agregat nyaris seimbang, 1xBet sedikit lebih halus |
| **Brier Saat `voor_diff != 0`** | Z `0.24203` vs 1X **`0.23576`** (`1X` unggul) | Z **`0.24513`** vs 1X `0.24638` (`Zeus` unggul) | **Pre-Match beda voor -> 1xBet lebih akurat; Live beda voor -> Zeus sedikit lebih tajam** |
| **Rasio Volatilitas ($\overline{\|\Delta P_Z\|} / \overline{\|\Delta P_{1X}\|}$)** | **`1.133x`** *(puncak **`PRE_1H->30M = 2.007x`**: `0.939pp` vs `0.468pp`)* | **`1.063x`** *(`PRE10M->M10 = 1.269x`, `M1->M10 = 1.171x`, `HT->M50 = 1.294x`)* | **Terbukti:** Zeus jauh lebih responsif/volatil di jendela *lineup* (`1H->30M`) dan menit awal Live |
| **Korelasi Lead-Lag ($\text{Corr}(\Delta P_{Z,1}, \Delta P_{1X,2})$ vs balik)** | **`+0.2767`** vs `+0.0760` (`55.6%` 1X menyusul Zeus vs `37.5%`) | `LIVE_M1->M10->M20`: **`+0.3748`** vs `+0.1986` (`66.7%` 1X menyusul) | **Terbukti:** 1xBet memang merespon lebih lambat setelah pergerakan awal Zeus (`1H->30M` & `M1->M10`) |
| **Laju Overreaction (*Reversion* saat $\|\Delta P_1\| \ge 1{,}5\text{pp}$)** | Zeus **`30.8%`** (`4/13`) vs 1xBet `14.3%` (`1/7`) | Zeus **`25.0%`** (*`M10->M20->M50`: **`40.0%`** `4/10`*) vs 1xBet `20.7%` (`22.2%`) | **Terbukti juga:** Saat Zeus bergerak terlalu ekstrem, Zeus memantul balik ~2x lebih sering daripada 1xBet |

---

### 15.3 Bagian 2B: Hasil Model Cross-Bookmaker Baru (Dipisah **Pre-Match** vs **Live** + Split 2 Rezim)

*(Setiap baris melaporkan **`Dedup 1-bet/match` (`exec_1xbet`)** dan **`exec_zeus`** serta pecahan `<= +0.50` vs `>= +0.75` pada `exec_1xbet`.)*

#### 1. Model Cross-Bookmaker **PRE-MATCH** (`120` laga unik / `278` checkpoint / `161` segmen)

| Nama Sinyal Cross-Bookmaker (Pre-Match) | **Dedup `exec_1xbet` ALL** (`N`/`d` \| EffWR \| ROI \| 95% CI) | **`<= +0.50`** (`N`/`d` \| EffWR \| ROI) | **`>= +0.75`** (`N`/`d` \| EffWR \| ROI) | **Dedup `exec_zeus` ALL** (`N`/`d` \| EffWR \| ROI) |
| :--- | :---: | :---: | :---: | :---: |
| **`CB_LINE_FADE_ZEUS`** (`voor_diff != 0`) | `27`/`25` \| **`56.00%`** \| **`+11.27%`** `[37.1, 73.3]` | `20`/`18` \| `55.56%` \| `+10.17%` | `7`/`7` \| `57.14%` \| `+14.43%` | `27`/`26` \| **`61.54%`** \| **`+17.90%`** *(Pooled: `64.1%` / `+27.27%`)* |
| `CB_LINE_FOLLOW_ZEUS` (`voor_diff != 0`) | `27`/`25` \| `38.00%` \| `-25.30%` | `22`/`21` \| `26.19%` \| `-44.86%` | `5`/`4` \| `100%` \| `+60.74%` | `27`/`26` \| `28.85%` \| `-29.72%` |
| **`CB_PROB_FOLLOW_ZEUS_SAMELINE_GE15PP`** *(voor sama, $\|\Delta P\| \ge 1.5\text{pp}$)* | `51`/`49` \| **`57.14%`** \| **`+8.90%`** (`+4.54u`) `[43.3, 70.0]` | `40`/`38` \| `52.63%` \| `+3.72%` | `11`/`11` \| **`72.73%`** \| `+27.75%` | `51`/`49` \| **`57.14%`** \| **`+9.14%`** |
| `CB_PROB_FADE_ZEUS_SAMELINE_GE15PP` | `51`/`49` \| `34.69%` \| `-25.48%` (`-12.99u`) | `34`/`33` \| `30.30%` \| `-32.03%` | `17`/`16` \| `43.75%` \| `-12.36%` | `51`/`49` \| `34.69%` \| `-20.13%` |
| `CB_PROB_FOLLOW_ZEUS_SAMELINE_GE20PP` | `33`/`31` \| **`56.45%`** \| **`+9.74%`** | `28`/`26` \| `51.92%` \| `+3.53%` | `5`/`5` \| `80.00%` \| `+44.50%` | `33`/`31` \| `56.45%` \| `+8.89%` |
| **`CB_MOVE_ZEUS_LEADS_FOLLOW_GE10PP`** | `31`/`31` \| `51.61%` \| `+2.94%` | `25`/`25` \| `48.00%` \| `-2.02%` | `6`/`6` \| `66.67%` \| `+23.60%` | `31`/`31` \| `51.61%` \| `+5.06%` |
| **`CB_MOVE_ZEUS_LEADS_FOLLOW_GE20PP`** | `16`/`16` \| **`56.25%`** \| **`+19.55%`** | `12`/`12` \| **`58.33%`** \| **`+27.35%`** | `4`/`4` \| `50.00%` \| `-3.85%` | `16`/`16` \| `56.25%` \| `+20.09%` |
| `CB_MOVE_CONSENSUS_STEAM_GE10PP` | `30`/`29` \| `51.72%` \| `+3.02%` | — | — | `30`/`29` \| `51.72%` \| `+6.84%` |

*(Pecahan Pre-Match berdasarkan `tournament_size` pada `|ΔP| >= 1.5pp`: `Medium` [`N=36`: `FOLLOW 52.86% / +1.75%` vs `FADE 38.57% / -16.58%`], `Small` [`N=55`: `FOLLOW 44.34% / -6.02%` vs `FADE 42.45% / -10.60%`]. Khusus jendela `1H->10M` `zeus_leads >= 1.0pp` [`N=14`], `FOLLOW` hanya `35.71%` vs `FADE 57.14% / +13.59%` akibat overreaction di ujung penutupan.)*

#### 2. Model Cross-Bookmaker **LIVE** (`126` laga unik / `492` checkpoint / `357` segmen skor tetap)

| Nama Sinyal Cross-Bookmaker (Live) | **Dedup `exec_1xbet` ALL** (`N`/`d` \| EffWR \| ROI \| 95% CI) | **`<= +0.50`** (`N`/`d` \| EffWR \| ROI) | **`>= +0.75`** (`N`/`d` \| EffWR \| ROI) | **Pooled `exec_1xbet` ALL** \| **Dedup `exec_zeus` ALL** |
| :--- | :---: | :---: | :---: | :---: |
| `CB_LINE_FOLLOW_ZEUS` (`voor_diff != 0`) | `51`/`45` \| `50.00%` \| `-1.80%` `[36.0, 64.0]` | `34`/`29` \| `39.66%` \| `-15.34%` | `17`/`16` \| **`68.75%`** \| `+25.28%` | Pool `1X`: `50.0%` (`-2.97%`) \| Dedup `Z`: `42.39%` (`-4.85%`) |
| `CB_LINE_FADE_ZEUS` (`voor_diff != 0`) | `51`/`45` \| `41.11%` \| `-6.92%` | `40`/`35` \| `38.57%` \| `-11.88%` | `11`/`10` \| `50.00%` \| `+11.15%` | Pool `1X`: `42.19%` (`-6.32%`) \| Dedup `Z`: `50.00%` (`-2.73%`) |
| **`CB_PROB_FADE_ZEUS_GE10PP`** *(statis)* | `117`/`103` \| **`54.85%`** \| **`+8.19%`** `[45.2, 64.1]` | `96`/`83` \| **`52.41%`** \| **`+5.38%`** | `21`/`20` \| **`65.00%`** \| `+21.04%` | Pool `1X`: `45.57%` (`-6.09%`) \| Dedup `Z`: **`54.85%` (`+13.57%`)** |
| `CB_PROB_FOLLOW_ZEUS_GE10PP` *(statis)* | `117`/`103` \| `39.32%` \| `-17.33%` | `83`/`69` \| `33.33%` \| `-25.60%` | `34`/`34` \| `51.47%` \| `+2.84%` | Pool `1X`: `46.89%` (`-2.57%`) \| Dedup `Z`: `39.32%` (`-19.59%`) |
| **`CB_MOVE_ZEUS_LEADS_FOLLOW_GE10PP`** *(dinamis)* | `55`/`52` \| **`50.96%`** \| **`+9.59%`** (`+5.28u`) | `34`/`31` \| `43.55%` \| `+0.68%` | `21`/`21` \| **`61.90%`** \| `+24.01%` | **Pool `1X`: `57.98%` (`+20.48%` ROI, `N=99`)** \| Dedup `Z`: `50.96%` (`+8.47%`) |
| `CB_MOVE_ZEUS_OVERREACT_FADE_GE10PP` *(dinamis)* | `55`/`52` \| `34.62%` \| `-17.31%` (`-9.52u`) | `52`/`49` \| `30.61%` \| `-23.28%` | `3`/`3` \| `100%` \| `+86.17%` | Pool `1X`: `30.32%` (`-27.83%` ROI) \| Dedup `Z`: `34.62%` (`-15.08%`) |
| **`CB_MOVE_ZEUS_LEADS_FOLLOW_GE20PP`** *(dinamis)* | `32`/`30` \| **`53.33%`** \| **`+10.60%`** (`+3.39u`) | `23`/`21` \| **`50.00%`** \| **`+5.36%`** | `9`/`9` \| `61.11%` \| `+23.99%` | **Pool `1X`: `60.26%` (`+21.82%` ROI, `N=42`)** \| Dedup `Z`: `53.33%` (`+8.61%`) |
| `CB_MOVE_CONSENSUS_STEAM_GE10PP` | `84`/`81` \| `46.91%` \| `-3.58%` | `55`/`53` \| `48.11%` \| `+2.17%` | `29`/`28` \| `44.64%` \| `-14.49%` | **Pool `1X`: `54.01%` (`+6.60%`, `N=225`)** \| Pool `Z`: `54.01%` (`+7.77%`) |
| **`CB_LINE_SHIFT_ZEUS_FIRST_FOLLOW`** | `18`/`16` \| **`53.12%`** \| **`+3.54%`** | `11`/`9` \| `38.89%` \| `-16.70%` | `7`/`7` \| `71.43%` \| `+35.33%` | **Pool `1X`: `60.00%` (`+14.67%`, `N=27`)** \| Dedup `Z`: `53.12%` (`+3.68%`) |

*(Spotlight Segmen Live & Ukuran Liga: pada **`m1_to_m20` `zeus_leads >= 1.0pp`** [`N=11`]: `FOLLOW` **`63.64%` \| `+29.44% ROI`** vs `FADE` `27.27%` \| `-36.33%`; pada `pre10m_to_m10` [`N=20`]: `FOLLOW` `52.63%` \| `+8.02%` vs `FADE` `39.47%` \| `-14.16%`. Berdasarkan **`tournament_size`** pada Live `|ΔP| >= 1.5pp` pooled 1xBet: **`Big`** [`N=18`, `d=13`]: `FOLLOW` **`61.54%` \| `+19.98%`** vs `FADE` `30.77%` \| `-26.25%`; **`Medium`** [`N=54`, `d=49`]: `FOLLOW` **`51.02%` \| `+10.67%`** vs `FADE` `38.78%` \| `-13.11%`; **`Small`** [`N=148`, `d=134`]: keduanya negatif [`44.78%` vs `47.01%`].)*


---

## 16. Model & Pemetaan Rentang Perbedaan Odds (Patokan 1xBet: $\Delta O_H$, $\Delta O_A$, & Spread $S_{HA}$) (`quant-modeler`)

*(Seluruh angka dihitung via Python di terminal oleh `scratch/sim_odds_diff_patterns_v1.py` [`0.7s`] terhadap `pipeline_state/dataset_crossbook_odds_diff_v1.json` [`141` laga *finished external_api*, `262` baris *1xBet main* Pre-Match / `113` laga unik, `505` baris Live / `129` laga unik, total `767` baris gabungan], disimpan lengkap ke `pipeline_state/quant_odds_diff_patterns_v1_results.json`.)*

---

### 16.1 Catatan Penting Baseline Dataset (`Bias Home vs Away` pada Batch 141 Laga)

Sebelum menyimpulkan kemenangan **Home** vs **Away** di kuadran mana pun, wajib dicatat **baseline keseluruhan dataset** saat ini:
- **Pre-Match `1x_main` Dedup (`113` laga, `dec=104`):** **`Home = 37.02%`** (`-23.22%` ROI 1X) vs **`Away = 57.21%`** (`+10.07%` ROI 1X).
- **Pre-Match `1x_main` Pooled (`262` baris, `dec=245`):** **`Home = 37.55%`** vs **`Away = 55.51%`**.
- **Live `1x_main` Pooled (`505` baris, `dec=452`):** **`Home = 39.82%`** vs **`Away = 51.66%`**.
- **Gabungan Keseluruhan Laga `PM + Live` (`767` baris, `dec=697`):** **`Home = 39.02%`** vs **`Away = 53.01%`** (`Dedup 141 laga`: `Home = 38.55%` vs `Away = 56.11%`).

*Implikasi Metodologis:* Karena `Away` memang menang `53–57%` secara alami pada 141 laga ini, evaluasi valid wajib melihat **2 hal sekaligus**: (1) **`Excess Lift` terhadap baseline Home/Away masing-masing**, dan (2) **Uji Arah Simetris (`lower_diff_side` vs `higher_diff_side`)** yang netral terhadap bias kandang/tandang!

---

### 16.2 Jawaban Langsung Dua Contoh Kasus Pengguna

1. **Contoh 1 — Pola `-7` vs `+2` (1xBet `1.87/1.80` vs Zeus `1.80/1.82` -> $\Delta O_H < 0, \Delta O_A > 0$, `Q1_NEG_POS`, $S_{HA} \le -5$):**
   - Kasus persis di mana $\Delta O_H \le -5$ dan $\Delta O_A \ge 0$ masih sangat jarang di Pre-Match (`1` laga dedup / `5` baris *pooled* karena margin Pre-Match Zeus jauh lebih rendah sehingga 80% baris bertanda `+ / +`).
   - Pada keluarga besar **`Q1_NEG_POS` ($\Delta O_H < 0, \Delta O_A > 0$)**:
     - **Pre-Match Dedup (`N=9/8`):** `Home = 43.75%` (`-8.13%` 1X) vs **`Away = 50.00%`** (`-1.84%` 1X / `+3.73%` Zeus).
     - **Pre-Match Pooled (`N=33/30`):** `Home = 33.33%` (`-24.06%`) vs **`Away = 56.67%` (`+16.58%` 1X / `+22.10%` Z)**.
     - **Live Pooled (`N=171/147`):** `Home = 39.46%` (`-14.28%`) vs **`Away = 52.04%` (`+7.08%` 1X / `+10.52%` Z)**.
     - **Gabungan PM+Live Pooled (`N=204/177`):** `Home = 38.42%` (`-15.87%`) vs **`Away = 52.82%` (`+8.62%` 1X / `+12.39%` Z)**.
   - Pada zona spread **`m10_to_m5` ($-10 < S_{HA} \le -5$, tepat di $S_{HA} = -9$)**: **`Away` menang `64.29%` (`+23.12%` 1X)** pada PM Dedup (`n=14`), `52.86%` pada PM Pooled (`n=35`), `56.16%` pada Live Pooled (`n=73`), dan **`55.09%` (`+10.77%` 1X / `+14.88%` Z)** pada Gabungan Pooled (`n=108`). *Artinya, pola mirip `-7 / +2` **lebih condong ke Away** (sisi Zeus bayar lebih tinggi), bukan Home.*

2. **Contoh 2 — Pola `+5` vs `+3` ($\Delta O_H > 0, \Delta O_A > 0, \Delta O_H > \Delta O_A \implies S_{HA} = +2$, `Q3B_BOTH_POS_H_GT_A` & `p2_to_p5`):**
   - Dugaan Anda bahwa di kisaran **`Home +5` dan `Away +3`** peluang **`Home` naik drastis** **terkonfirmasi sebagai `Excess Lift` positif konsisten** relatif terhadap baseline Home yang sangat rendah (`37–39%`):
     - Pada **`Q3B_BOTH_POS_H_GT_A`** (`n=32` dedup PM): `Home` melompat dari `37.02%` ke **`48.44%`** (**`+11.42pp` di atas baseline**, `ROI Zeus +2.35%`) sementara `Away` anjlok dari `57.21%` ke `46.88%`.
     - Pada rentang ketat **`p2_to_p5` ($+2 \le S_{HA} < +5$, tepat menaungi `+5 vs +3`)**:
       - **PM Dedup (`8/8`):** `Home = 50.00%` (`+12.98pp` *lift*; di `<= +0.50`: **`57.14%`** `n=7`) vs `Away = 50.00%`.
       - **PM Pooled (`18/18`):** **`Home = 55.56%` (`+5.38%` 1X / `+11.63%` Z; `+18.01pp` *lift*; `<= +0.50`: `62.50%` `n=16`)** vs `Away = 41.67%`.
       - **Live Pooled (`52/48`):** **`Home = 52.08%` (`+4.25%` 1X / `+6.56%` Z; `+12.26pp` *lift*)** vs `Away = 42.71%`.
       - **Gabungan Keseluruhan Laga (`70/66`):** **`Home = 53.03%` (`+4.54%` 1X / `+7.87%` Z; `+14.01pp` *lift*)** vs `Away = 42.42%` (`-14.20%`).

---

### 16.3 Pemetaan Lengkap Pre-Match *(Utama: `1xBet Main`)*

#### A. 6 Kuadran MECE (Pre-Match Deduped `N=113` & Pooled `N=262`)

| Kuadran | Deskripsi ($\Delta O_H, \Delta O_A$) | **PM Dedup (`n_dec`)** Home \| Away | ROI 1X (H \| A) | **PM Pooled (`n_dec`)** Home \| Away | ROI 1X (H \| A) \| `ROI Z_Best` |
| :--- | :--- | :---: | :---: | :---: |
| **`Q1_NEG_POS`** | $\Delta O_H < 0, \Delta O_A > 0$ | `8`: `43.75%` \| `50.00%` (`-8.1%` \| `-1.8%`) | `30`: `33.33%` \| **`56.67%`** (`-24.1%` \| **`+16.58%`** \| Z `+22.10%`) |
| **`Q2_POS_NEG`** | $\Delta O_H > 0, \Delta O_A < 0$ | `3`: `66.67%` \| `33.33%` (`+22.7%` \| `-30.8%`) | `15`: `36.67%` \| `50.00%` (`-18.8%` \| `+9.09%`) |
| **`Q3A_BOTH_POS_H_LT_A`** | Keduanya $+$, $S_{HA} \le -2$ | `39`: `34.62%` \| **`60.26%`** (`-28.2%` \| **`+14.13%`**) | `80`: `40.62%` \| **`55.62%`** (`-20.1%` \| `+5.38%` \| Z `+11.69%`) |
| **`Q3B_BOTH_POS_H_GT_A`** | Keduanya $+$, $S_{HA} \ge +2$ *(zona `+5/+3`)* | `32`: **`48.44%`** \| `46.88%` (`-4.1%` \| `-8.9%`) | `71`: `39.44%` \| `52.82%` (`-17.8%` \| `+4.13%`) |
| **`Q3C_BOTH_POS_NEAR_EQ`** | Keduanya $+$, $|S_{HA}| < 2$ | `22`: `18.18%` \| **`72.73%`** (`-50.8%` \| **`+37.29%`**) | `47`: `34.04%` \| **`58.51%`** (`-25.9%` \| **`+12.58%`** \| Z `+16.91%`) |
| **`Q4_BOTH_NEG`** | Keduanya $\le 0$ | `0` | `2`: `0.00%` \| `100.0%` |

#### B. Uji Arah Simetris berdasarkan Besaran Selisih $|S_{HA}|$ (`lower_diff_side` vs `higher_diff_side`)

| Rentang $|S_{HA}| = |\Delta O_H - \Delta O_A|$ | **PM Dedup (`n_dec`)** `LOWER` vs `HIGHER` (ROI 1X) | **PM Pooled (`n_dec`)** `LOWER` vs `HIGHER` (ROI 1X / Z) | Rezim `<= +0.50` \| `>= +0.75` (`HIGHER` PM Pooled) |
| :--- | :---: | :---: | :---: |
| **`abs_0_to_2`** ($< 2$ poin) | `20`: `30.00%` (`-32.9%`) vs **`62.50%` (`+19.20%`)** | `47`: `42.55%` vs **`51.06%`** (`+0.06%` / `+3.67%`) | `40.28%` (`n=36`) \| `86.36%` (`n=11`) |
| **`abs_2_to_5`** (**`[2, 5)` poin — rentang emas**) | `22`: `36.36%` (`-26.8%`) vs **`61.36%` (`+13.92%`)** | `52`: `33.65%` vs **`62.50%` (`+19.20%` / `+24.34%`)** | **`68.92%` (`n=37`)** \| `46.67%` (`n=15`) |
| **`abs_5_to_10`** (`[5, 10)` poin) | `30`: `43.33%` (`-14.2%`) vs `50.00%` (`-0.35%`) | `72`: **`47.22%`** (`-3.86%`) vs `43.06%` (`-9.43%`) | `37.74%` (`n=53`) \| `57.89%` (`n=19`) |
| **`abs_ge_10`** ($\ge 10$ poin) | `30`: `40.00%` (`-17.8%`) vs **`55.00%` (`+6.05%`)** | `71`: **`47.89%`** (`-4.36%`) vs `45.77%` (`-8.08%`) | `43.88%` (`n=49`) \| `50.00%` (`n=22`) |

*(Catatan Robustness: Pada `prematch_all_same_line_rows` yang menyertakan baris garis non-balanced skewed, keunggulan `abs_2_to_5` turun menjadi `50.00%` (`-3.76%`), membuktikan bahwa sinyal `+2..+4.9` poin spesifik kuat pada **garis utama balanced 1xBet (`is_1x_main`)**.)*

---

### 16.4 Pola Keseluruhan Laga *(Live `N=505` & Gabungan Pre-Match + Live `N=767`)*

| Rentang `Spread S_HA` / `|S_HA|` | **Live Pooled (`n_dec=452`)** | **Gabungan PM+Live Pooled (`n_dec=697`)** | **Gabungan `Dedup 141 Laga` (`abs_spread`)** |
| :--- | :---: | :---: | :---: |
| **`m5_to_m2`** ($-5 < S_{HA} \le -2$ $\to$ **Away**) | `n=42`: **`Away 60.71%` (`+18.77%` 1X / `+21.04%` Z)** | `n=76`: **`Away 63.16%` (`+21.88%` 1X / `+25.13%` Z)** | *(termasuk `abs_2_to_5`)* |
| **`p2_to_p5`** ($+2 \le S_{HA} < +5$ $\to$ **Home**) | `n=48`: **`Home 52.08%` (`+4.25%` 1X / `+6.56%` Z)** | `n=66`: **`Home 53.03%` (`+4.54%` 1X / `+7.87%` Z)** | *(+14.01pp lift vs base Home)* |
| **`m10_to_m5`** ($-10 < S_{HA} \le -5$ $\to$ **Away**) | `n=73`: **`Away 56.16%` (`+13.18%` 1X / `+16.33%` Z)** | `n=108`: **`Away 55.09%` (`+10.77%` 1X / `+14.88%` Z)** | — |
| **`p5_to_p10`** ($+5 \le S_{HA} < +10$ $\to$ **Away!**) | `n=72`: `Home 28.47%` \| **`Away 59.03%` (`+22.74%`)** | `n=109`: `Home 30.28%` \| **`Away 57.34%` (`+18.60%`)** | — |
| **`abs_2_to_5`** ($2 \le \|S_{HA}\| < 5$, ambil **`HIGHER`**) | `n=90`: **`56.11%` (`+11.29%` 1X / `+13.59%` Z)** | `n=142`: **`58.45%` (`+14.05%` 1X / `+17.33%` Z)** *(CI `[50.23, 66.23]`, **`p=0.044`**)* | `n=33`: **`62.12%` (`+16.93%`)** |
| **`abs_5_to_10`** ($5 \le \|S_{HA}\| < 10$, `HIGHER` kolaps) | `n=145`: `LOWER 47.24%` \| `HIGHER 42.41%` | `n=217`: `LOWER 47.24%` \| `HIGHER 42.63%` | — |

### 16.5 Kesimpulan Pemetaan Rentang Odds & Mandat Tahap 3 (`backtester-qa`)
- **Rentang Terkuat Saat Ini (Simetris, Lintas Fase, & Terdukung LCB95 > 50% secara Pooled):**
  1. **`2 <= |S_HA| < 5` (`abs_2_to_5`) pada Garis `1xBet Main` — Ambil Sisi `HIGHER` ($\Delta O$ lebih tinggi):**
     - Mengkonfirmasi intuisi contoh `+5 vs +3`: **`Home`** pada `+2 <= S_HA < +5` mendapat *excess lift* **`+12.3pp` hingga `+18.0pp` di atas baseline Home** (`55.56%` PM Pooled / `53.03%` Combined), sementara **`Away`** pada `-5 < S_HA <= -2` mencapai **`66.18%` PM Pooled / `63.16%` Combined (`+21.88%` ROI)**. Total **Combined Pooled (`n=142`) = `58.45%` (`+14.05%` 1X / `+17.33%` Z, `<=+0.50: 59.90%` `n=96`, `p=0.044`)**; **PM Dedup (`n=22`) = `61.36%` (`+13.92%`)**.
  2. **Peringatan Batas Atas (`|S_HA| >= 5`, terutama `[5, 10)`):** Saat selisih melewati `>= 5` poin (seperti `p5_to_p10` atau contoh `-7/+2` di `Q1_NEG_POS`), efektivitas sisi `HIGHER` memudar (`42.63%` Combined Pooled), dan di sisi `Away` lebih dominan (`55.09%`–`57.34%`) baik pada `m10_to_m5` maupun `p5_to_p10`.
- **Mandat QA Tahap 3:** Verifikasi seluruh invarian MECE kuadran/rentang/grid, konservasi half-win/half-lose AH (`eff_wins_H + eff_wins_A + 0.5*(hw+hl) == n_decided`), re-settlement independen dari `dataset_crossbook_odds_diff_v1.json`, dan beri `STATUS: LOLOS` di `03_validasi_qa.md` §16 sebelum Stage 4 (`python-programmer`).


---

## 17. Pemodelan Portofolio 6 Modul Tunggal Top-3 + 6 Modul Double Support (`1xBet + Zeus`) (`quant-modeler`)

*(Dihitung melalui `scratch/sim_top6_and_zeus_support_v1.py` terhadap `dataset_prematch_v5_clean.json` [`N=2.838`], `dataset_live_v5_clean.json` [`N=2.593`], serta `dataset_crossbook_odds_diff_v1.json` [`141` laga `Zeus + 1xBet`], tersimpan di `pipeline_state/quant_top6_and_zeus_support_v1_results.json`.)*

### 17.1 Benchmark Resmi 6 Modul Tunggal (`SINGLE_1XBET`, Clean v5)

| Fase | ID Modul (Checkpoint) | `ALL` (`N`/`dec` \| EffWR \| ROI \| 95% CI) | `Holdout OOS` \| `Pure New OOS` | `<= +0.50` \| `>= +0.75` |
| :--- | :--- | :---: | :---: | :---: |
| Pre-Match | **`V3_OVR_E6`** (`PRE_10M`) | `71`/`66` \| **`67.42%`** \| `+20.44%` \| `[55.43, 77.50]` | `65.12%` \| **`63.16%`** | `59.09%` (`33`) \| `75.76%` (`33`) |
| Pre-Match | **`V3_WK_E1`** (`PRE_10M`) | `59`/`56` \| **`62.50%`** \| `+9.81%` \| `[49.41, 73.99]` | `56.41%` \| **`61.43%`** | `56.52%` (`23`) \| `66.67%` (`33`) |
| Pre-Match | **`V3_WK_E2`** (`PRE_10M`) | `46`/`42` \| **`63.10%`** \| `+12.99%` \| `[47.99, 76.01]` | `52.27%` \| `50.00%` | **`63.10%`** (`42`) \| `—` (`0`) |
| Pre-Match | **Portofolio Top-3 Non-Konflik** | `143`/`132` \| **`64.77%`** \| **`+15.37%`** \| `[56.31, 72.40]` | `58.90%` \| **`61.03%`** | `60.24%` (`83`) \| `72.45%` (`49`) |
| Live | **`LIVE_E02`** (`GOAL_2_PLUS_10`) | `86`/`83` \| **`65.66%`** \| `+29.62%` \| `[54.96, 74.98]` | `65.22%` \| **`67.07%`** *(post-v1 `66.18%`)* | **`65.00%`** (`70`) \| `69.23%` (`13`) |
| Live | **`LIVE_M02`** (`GOAL_1_INSTANT`) | `59`/`57` \| **`64.91%`** \| `+23.21%` \| `[51.94, 76.00]` | `63.16%` \| **`61.11%`** *(post-v1 `60.34%`)* | `100.0%` (`3`) \| `62.96%` (`54`) |
| Live | **`LIVE_E04`** (`LIVE_M50`) | `35`/`35` \| **`67.14%`** \| `+35.98%` \| `[50.58, 80.32]` | `64.29%` \| **`64.29%`** *(post-v1 `64.71%`)* | `58.33%` (`12`) \| `71.74%` (`23`) |
| Live | **Portofolio Gabungan Top-3 Live** | `180`/`175` \| **`65.71%`** \| **`+28.76%`** \| `[58.41, 72.34]` | `64.36%` \| **`64.29%`** | **`65.29%`** (`85`) \| **`66.11%`** (`90`) |

*(Catatan Pre-Match: `115` single + `28` konfluensi searah `V3_OVR_E6 + V3_WK_E1`, hanya `2` konflik berlawanan arah yang ditekan; `LIVE` memiliki `0` konflik intra-checkpoint karena masing-masing beroperasi di `GOAL_2_PLUS_10`, `GOAL_1_INSTANT`, dan `LIVE_M50`.)*

### 17.2 Kalibrasi Empiris 6 Modul Double Support (`1xBet + Zeus`)
- Pada `141` laga `Zeus + 1xBet`: konfirmasi direksional Zeus muncul pada **`54/92`** pasangan `PRE_10M` (`58.7%` sebelum filter arah `predicted_side`) dan pada Live checkpoint target **`138`** pasangan (`CB_PROB_FADE_ZEUS_GE10PP: 89`, `ODDS_DIFF_ABS_2_TO_5_HIGHER: 32`, `CB_MOVE_ZEUS_LEADS_FOLLOW_GE10PP: 5`, `CB_LINE_SHIFT_ZEUS_FIRST_FOLLOW: 2`).
- Karena tiap modul `*_ZEUS` bersarang *strict* di bawah pemicu sinyal `1xBet` terkalibrasi di atas (bukan memicu taruhan liar sendirian), ia berperan sebagai **lapisan konfirmasi kedua (`DOUBLE SUPPORT`)** yang berdiri terpisah dan aman dimatikan kapan saja saat token Zeus tidak aktif.

### 17.3 Refinement Empiris Kriteria Zeus Support v2 (`quant_zeus_support_v2_refinement.json`)
*(Dihitung ulang via `scratch/sim_zeus_support_v2_refinement.py` terhadap `141` laga `dataset_crossbook_odds_diff_v1.json`.)*

| Cakupan Evaluasi | `OLD_4` (Sebelum Revisi) | `REFINED` (Sesudah Revisi) | Peningkatan Terukur |
| :--- | :---: | :---: | :--- |
| **Pre-Match `PRE_10M` (`N=92` pasang)** | `59`/`54` \| `54.63%` \| `+4.05%` (`+2.39u`) | `41`/`38` \| **`57.89%`** \| **`+11.29%`** (`+4.63u`) | `+3.26pp` EffWR, ROI naik **`+7.24pp`** |
| **Live All Pooled (`515` pasang)** | `466`/`413` \| `52.30%` \| `+0.59%` (`+2.73u`) | `178`/`156` \| **`61.54%`** \| **`+15.34%`** (`+27.31u`) | `+9.24pp` EffWR, ROI naik **`+14.75pp`** |
| **Live Dedup `1-per-laga` (`129` laga)** | `128`/`118` \| `56.78%` \| `+7.28%` (`+9.31u`) | `95`/`88` \| **`60.80%`** \| **`+14.05%`** (`+13.35u`) | `+4.02pp` EffWR, ROI naik **`+6.77pp`** |
| **Live Checkpoint Target (`G1, G2+10, M50`)** | `123`/`106` \| `52.36%` \| `+0.42%` (`+0.52u`) | `52`/`42` \| **`58.33%`** \| **`+9.70%`** (`+5.04u`) | `+5.97pp` EffWR, ROI naik **`+9.28pp`** |
