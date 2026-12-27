# Laporan Bukti TDD — Ekspor CSV Admin Hanya Data Terbit dan Ada

Tanggal: 2026-12-27
Baseline: `c9fbd78`

## Sumber rencana

Temuan audit **R-6** (konsistensi): ekspor CSV admin memuat spot/venue yang
`is_published=False` dan spot `tidak_ada`, padahal publik menyembunyikannya.
Kebijakan yang dipilih: ekspor hanya memuat spot terbit, venue terbit, dan spot
dengan `existence_status == "ada"`.

## User journeys

1. Sebagai admin, saya ingin ekspor CSV berisi data yang sama dengan yang
   tampil di permukaan publik (spot dan venue terbit, spot masih ada), sehingga
   laporan tidak tercampur data draf atau spot yang sudah tidak ada.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| R-6 | Query ekspor CSV menambahkan filter `Spot.is_published`, `Venue.is_published`, dan `Spot.existence_status == "ada"` (`app/routes/admin.py:464-468`) | `pytest -q tests/test_app.py::test_admin_csv_export_only_includes_published_available_spots` | 1 failed: `Titik Uji csv-spot-draf` masih muncul di CSV | 1 passed |
| Penyesuaian fixture CSV injection | Fixture `test_csv_export_neutralises_formula_cells` memakai venue terbit karena venue unpublished kini memang tidak diekspor (`tests/test_app.py:3864-3873`) | `pytest -q tests/test_app.py::test_csv_export_neutralises_formula_cells` | - | passed |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | CSV memuat spot terbit di venue terbit dengan status `ada` | `tests/test_app.py::test_admin_csv_export_only_includes_published_available_spots` | integration | PASS | pytest target |
| 2 | CSV tidak memuat spot unpublished | `tests/test_app.py::test_admin_csv_export_only_includes_published_available_spots` | integration | PASS | pytest target |
| 3 | CSV tidak memuat spot `tidak_ada` | `tests/test_app.py::test_admin_csv_export_only_includes_published_available_spots` | integration | PASS | pytest target |
| 4 | CSV tidak memuat spot dari venue unpublished | `tests/test_app.py::test_admin_csv_export_only_includes_published_available_spots` | integration | PASS | pytest target |
| 5 | Netralisasi formula CSV tetap berjalan untuk data yang diekspor | `tests/test_app.py::test_csv_export_neutralises_formula_cells` | integration | PASS | pytest target |
| 6 | Pengecualian penempatan berakhir/masa depan tetap berlaku | `tests/test_app.py::test_admin_lists_ended_placements_and_csv_export_omits_them`, `tests/test_app.py::test_effective_window_applies_to_type_page_csv_and_internal_dashboard` | integration | PASS | pytest target |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing tests --no-header -p no:cacheprovider`
  → **291 passed, 7 skipped**, coverage **100%** (2437 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  → **298 passed**.
- `ruff check .` → bersih; `ruff format --check .` → 40 file terformat.

## Merge evidence

Perubahan kode dan test di-commit pada branch `silver4sh-dev`; laporan TDD ini
di-commit terpisah setelahnya. Commit baru belum di-push.
