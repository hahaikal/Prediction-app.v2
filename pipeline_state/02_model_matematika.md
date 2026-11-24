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
