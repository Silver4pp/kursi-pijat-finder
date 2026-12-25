# Laporan Bukti TDD — Rating Titik `tidak_ada` dan Enum `photo_intended_use`

Tanggal: 2026-12-26
Baseline: `92fef99`

## Sumber rencana

Keputusan desain yang dipilih pengguna setelah audit sebelumnya:

- **R-1**: tolak rating baru dan koreksi bila spot berstatus `tidak_ada`;
  form/tautan rating disembunyikan, rating lama tetap tersimpan.
- **R-2 lanjutan**: validasi `photo_intended_use` terhadap enum yang diizinkan
  (`bukti_internal`, `bukti_internal_dan_publik`, `publik`) di route dan service.
- **R-6**: foto `pending` untuk `data_entry` pada titik yang sudah ada belum
  perlu ditambahkan.

## User journeys

1. Sebagai pengunjung/pengguna, saya tidak dapat mengirim rating baru atau
   koreksi pada titik yang sudah ditandai tidak ada, tetapi riwayat rating lama
   tidak hilang.
2. Sebagai admin/petugas, saya ingin usulan `create_location` dengan tujuan foto
   yang tidak dikenal ditolak dengan HTTP 400 sebelum disimpan atau diproses.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| R-1 | `Placement.can_rate` memeriksa `spot.existence_status == "ada"` (`app/models.py:276-284`); pesan khusus di `rating.html:13-22` dan `spot.html:67-73` | `pytest -q tests/test_app.py tests/test_services.py -k "rating_rejected_and_correction_blocked or internal_routes_require_staff or photo_intended_use"` | 4 failed: tautan rating masih tampil di halaman titik dan route menerima enum asing | 8 passed |
| R-2 | Konstanta `PHOTO_INTENDED_USES` + validasi di `validate_create_location_payload` (`app/services.py:117`, `:442-447`) dan route `create_proposal` (`app/routes/internal.py:231-233`) | command yang sama | 4 failed: `photo_intended_use` asing menghasilkan 200/`DID NOT RAISE ValueError` | 8 passed |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Spot `tidak_ada` menyembunyikan tautan/form rating, menolak submit rating dan koreksi dengan 404, serta mempertahankan rating lama | `tests/test_app.py:780` `test_rating_rejected_and_correction_blocked_when_spot_tidak_ada` | integration | PASS | pytest target |
| 2 | Route usulan baru menolak `photo_intended_use` tak dikenal dengan 400 | `tests/test_app.py:5832` di `test_internal_routes_require_staff_and_validate_proposal_inputs` | integration | PASS | pytest target |
| 3 | Service menolak `intended_use` tak dikenal atau non-string dan menerima nilai enum + default kosong | `tests/test_services.py:397`, `:405` | unit | PASS | pytest target |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing tests`
  → **264 passed, 5 skipped**, coverage **100%** (2346 statement, 0 miss).
- `scripts/pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  → **269 passed**.
- `ruff check .` → bersih; `ruff format --check .` → 35 file terformat.
- R-6 sengaja tidak diimplementasikan sesuai keputusan desain pengguna.
- Penghapusan rating milik sendiri tetap diizinkan agar pengguna dapat menarik
  rating lama; larangan hanya untuk rating/koreksi baru.

## Merge evidence

Perubahan kode dan test di-commit pada branch `silver4sh-dev` di `0f696b9`
(`fix: reject ratings for missing spots and validate photo intended use`);
laporan TDD ini di-commit terpisah setelahnya.
