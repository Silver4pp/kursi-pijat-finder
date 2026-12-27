# Laporan Bukti TDD — Usulan Internal Hanya untuk Data Terbit

Tanggal: 2026-12-27
Baseline: `de8b034`

## Sumber rencana

Temuan audit **R-7** (otorisasi internal): route usulan internal dan penerapan
usulan admin belum memeriksa status publikasi spot, venue, dan penempatan.
Kebijakan yang dipilih: usulan dan persetujuan hanya untuk data yang sudah
dipublikasikan. R-6 tetap dilewati.

## User journeys

1. Sebagai petugas data, saya hanya melihat dan bisa mengusulkan perubahan pada
   titik dan penempatan yang sudah terbit beserta venue terbitnya, sehingga
   tidak ada usulan yang dibuat untuk data tersembunyi lewat URL langsung.
2. Sebagai admin, saya tidak bisa menerapkan usulan yang target titik atau
   penempatannya sudah tidak dipublikasikan.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| R-7 route internal | Helper `_is_published_spot` / `_is_published_placement` (`app/routes/internal.py:94-99`) dipakai pada GET/POST usulan titik (`:385`, `:405`) dan penempatan (`:474`, `:503`); dashboard menghitung dan menampilkan hanya spot/venue/penempatan terbit (`:133-139`, `:153`, `app/templates/internal.html:43`) | `pytest -q tests/test_app.py::test_internal_proposals_only_allow_published_spots_and_placements` | 1 failed: `AssertionError` karena tautan penempatan unpublished masih muncul di `/internal` | 1 passed |
| R-7 admin apply | `apply_spot_update` dan `apply_placement_change` menolak target yang tidak dipublikasikan (`app/services.py:732-733`, `:852-857`) | `pytest -q tests/test_services.py::test_apply_proposal_rejects_unpublished_target` | 1 failed: `DID NOT RAISE ValueError` | 1 passed |
| Penyesuaian test dashboard | Query ekspektasi test paginasi dashboard ikut memfilter `Venue.is_published` sesuai perilaku baru | `pytest -q tests/test_app.py::test_internal_dashboard_paginates_requests_and_spots` | gagal saat full run karena total spot dashboard belum memfilter venue terbit | passed setelah `spot_total` memfilter venue terbit |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Penempatan unpublished tidak tampil di dashboard dan GET/POST usulannya 404 | `tests/test_app.py::test_internal_proposals_only_allow_published_spots_and_placements` | integration | PASS | pytest target |
| 2 | Spot unpublished tidak tampil di dashboard dan GET/POST usulannya 404 | `tests/test_app.py::test_internal_proposals_only_allow_published_spots_and_placements` | integration | PASS | pytest target |
| 3 | Venue unpublished menyembunyikan spot dari dashboard dan GET/POST usulan titik/penempatan 404 | `tests/test_app.py::test_internal_proposals_only_allow_published_spots_and_placements` | integration | PASS | pytest target |
| 4 | Admin menolak penerapan usulan spot_update pada titik unpublished | `tests/test_services.py::test_apply_proposal_rejects_unpublished_target` | unit | PASS | pytest target |
| 5 | Admin menolak penerapan usulan penempatan pada penempatan unpublished | `tests/test_services.py::test_apply_proposal_rejects_unpublished_target` | unit | PASS | pytest target |
| 6 | Dashboard tetap memfilter spot terbit dan venue terbit untuk hitungan serta halaman | `tests/test_app.py::test_internal_dashboard_paginates_requests_and_spots` | integration | PASS | full suite |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing tests --no-header -p no:cacheprovider`
  → **290 passed, 7 skipped**, coverage **100%** (2437 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  → **297 passed**.
- `ruff check .` → bersih; `ruff format --check .` → 39 file terformat.
- Pencarian `api_suggest` dengan `LIKE '%term%'` pada R-9 tidak diubah; hanya
  index kolom penempatan yang ditambahkan.

## Merge evidence

Perubahan kode dan test di-commit pada branch `silver4sh-dev`; laporan TDD ini
di-commit terpisah setelahnya. Semua commit lokal belum di-push.
