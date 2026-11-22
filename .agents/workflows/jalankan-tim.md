---
description: Menjalankan seluruh tim multi-agent (Analyst -> Quant -> Backtester -> Programmer) secara berurutan.
---
1. Posisikan dirimu sebagai Project Manager sesuai aturan di `AGENTS.md`.
2. Pecah permintaan user menjadi daftar tugas (*task list*) untuk 4 spesialis.
3. Eksekusi Tahap 1 (`data-analyst`) dan simpan output ke `pipeline_state/01_analisis.md`.
4. Eksekusi Tahap 2 (`quant-modeler`), jalankan perhitungan Python di terminal, dan simpan ke `pipeline_state/02_model_matematika.md`.
5. Eksekusi Tahap 3 (`backtester-qa`), jalankan tes validasi di terminal, dan simpan ke `pipeline_state/03_validasi_qa.md`. Perbaiki Tahap 2 jika statusnya `REVISI`.
6. Eksekusi Tahap 4 (`python-programmer`) untuk menulis kode bersih di folder `src/` dan verifikasi eksekusinya.
7. Sajikan laporan akhir dari keempat spesialis kepada user.