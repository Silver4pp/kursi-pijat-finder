# Laporan Bukti TDD — Cache Foto, Lock Seed, dan Index Penempatan

Tanggal: 2026-12-26
Baseline: `801dc3c`

## Sumber rencana

Lanjutan audit read-only untuk temuan **R-5** (cache foto internal/pending),
**R-8** (seed tidak memakai advisory lock), dan **R-9** (index `Placement.brand_id`
dan `operator_id`). R-6 tetap dilewati sesuai keputusan pengguna ("Belum perlu"),
dan R-7 tidak disentuh karena bergantung kebijakan akses data internal.

## User journeys

1. Sebagai staf internal, saya tidak ingin browser menampilkan foto internal atau
   pending yang sudah kedaluwarsa dari cache setelah status atau akses berubah;
   foto publik tetap boleh di-cache privat.
2. Sebagai operator, saya ingin dua worker yang boot bersamaan tidak berlomba
   menulis data referensi saat seed di PostgreSQL.
3. Sebagai operator, saya ingin database lama mendapat index lookup
   `placements.brand_id` dan `placements.operator_id` tanpa perlu reset data.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| R-5 | `serve_photo` memilih `private, max-age=86400` hanya untuk foto publik dan `no-store, private` untuk akses internal/pending; `/photos/` masuk `NO_STORE_PREFIXES` (`app/routes/public.py:262-269`, `app/main.py:32-34`) | `pytest -q tests/test_app.py -k "photo_serving_enforces_approval"` | 1 failed: `KeyError: 'cache-control'` pada respons 403 foto internal (`tests/test_app.py`) | 1 passed |
| R-8 | `seed_database` memanggil `_acquire_seed_lock` yang mengambil `pg_advisory_xact_lock` dengan key yang sama seperti migrasi pada PostgreSQL (`app/seed.py:36-56`) | `pytest -q tests/test_app.py -k "seed_lock_uses_postgres"` | 1 failed: `AttributeError` karena `_acquire_seed_lock` belum ada | 1 passed |
| R-9 | Kolom `Placement.brand_id` dan `Placement.operator_id` diberi `index=True` (`app/models.py:243-245`) dan migrasi `0005_placement_lookup_indexes` ditambahkan (`app/db.py:225-228`) | `pytest -q tests/test_app.py -k "placement_lookup_indexes"` | 2 failed: index belum ada pada skema baru dan setelah migrasi | 2 passed |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Foto publik tetap `Cache-Control: private, max-age=86400`; akses internal/pending staf mendapat `no-store, private`; respons 403 foto internal juga `no-store, private` | `tests/test_app.py::test_photo_serving_enforces_approval_and_internal_access` | integration | PASS | pytest target |
| 2 | Lock seed hanya memakai `pg_advisory_xact_lock` dengan key migrasi pada PostgreSQL | `tests/test_app.py::test_seed_lock_uses_postgres_advisory_lock_only` | unit | PASS | pytest target |
| 3 | Skema baru membuat index `ix_placements_brand_id` dan `ix_placements_operator_id` | `tests/test_app.py::test_placement_lookup_indexes_are_created_on_fresh_schema` | unit | PASS | pytest target |
| 4 | Migrasi `0005_placement_lookup_indexes` membuat ulang index yang hilang secara idempoten | `tests/test_app.py::test_placement_lookup_indexes_migration_adds_missing_indexes` | unit | PASS | pytest target |
| 5 | PostgreSQL hasil first boot memiliki kedua index dan mencatat migrasi `0005_placement_lookup_indexes` | `tests/test_postgres.py::test_placement_lookup_indexes_exist_on_postgres` | integration (PostgreSQL) | PASS | PG run |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing tests --no-header -p no:cacheprovider`
  → **288 passed, 7 skipped**, coverage **100%** (2427 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  → **295 passed**.
- `ruff check .` → bersih; `ruff format --check .` → 38 file terformat.
- R-6 tidak diimplementasikan karena pengguna memilih belum perlu. R-7 tidak
  diimplementasikan karena membutuhkan keputusan kebijakan akses data internal.
  Pencarian `api_suggest` dengan `LIKE '%term%'` belum diubah ke index khusus;
  temuan R-9 baru menambahkan index kolom penempatan.

## Merge evidence

Perubahan kode dan test di-commit pada branch `silver4sh-dev`; laporan TDD ini
di-commit terpisah setelahnya. Commit R-4 (`8dee781`, `801dc3c`) dan commit
lanjutan ini belum di-push.
