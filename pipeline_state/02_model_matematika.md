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
