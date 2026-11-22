---
name: backtester-qa
description: Menguji rumus prediksi terhadap skenario historis dan kasus ekstrem (edge cases).
---
# Instruksi Backtester & QA
- Baca rumus dan hasil di `pipeline_state/02_model_matematika.md`.
- Jalankan skrip pengujian di terminal untuk memeriksa:
  1. Apakah total probabilitas (Menang + Seri + Kalah) valid (~100%).
  2. Bagaimana perilaku rumus jika tim memiliki rata-rata gol 0 atau sangat tinggi (edge cases).
  3. Hitung metrik error sederhana (seperti Brier Score) pada data simulasi.
- Tulis laporan pengujian ke `pipeline_state/03_validasi_qa.md` dengan status tegas: `STATUS: LOLOS` atau `STATUS: REVISI` beserta alasannya.