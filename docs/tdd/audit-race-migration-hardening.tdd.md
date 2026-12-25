# Laporan Bukti TDD — Hardening Race Condition, Migrasi, dan Validasi Internal

Tanggal: 2026-12-26
Baseline audit: `509865c`

## Sumber rencana

Rencana diturunkan dari audit read-only lanjutan setelah rilis validasi admin:
temuan CRITICAL race koreksi rating (C-1), lost update usulan dan penempatan
(C-2/C-3), migrasi DB lama dan boot paralel (M-1/M-2), error handling admin
(R-3), batas payload internal (R-2), dan `maxlength` formulir (R-7).

## User journeys

1. Sebagai pengguna, saya ingin koreksi rating ditolak bila admin sudah
   menyetujui versi rating saat request berjalan, agar skor yang sudah aktif
   tidak tertimpa.
2. Sebagai admin, saya ingin usulan `spot_update` ditolak bila data titik
   berubah sejak usulan dibuat, dan penempatan tidak ditutup dua kali.
3. Sebagai operator, saya ingin beberapa worker yang boot bersamaan tidak
   berlomba menjalankan migrasi.
4. Sebagai operator, saya ingin database lama tetap mendapat constraint
   `ck_photos_storage_name` setelah upgrade.
5. Sebagai admin, saya ingin kegagalan validasi usulan/rating ditampilkan
   sebagai pesan flash, sedangkan error tak terduga tidak disembunyikan.
6. Sebagai petugas, saya ingin teks catatan dan petunjuk berjalan dibatasi di
   server dan di formulir.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| C-1 | Update bersyarat versi `pending` di `correct_rating` (`app/routes/ratings.py:269-280`) | `pytest -q tests/test_app.py -k "rating_correction_rejects_version_approved_during_request"` | Test gagal saat versi sudah `approved` masih tertimpa | 1 passed |
| C-2 | Update bersyarat `Spot.version` + cek `rowcount` di `apply_spot_update` (`app/services.py:685-702`) | `pytest -q tests/test_app.py -k "apply_spot_update_rejects_concurrent_version_bump"` | Test gagal: versi baru tetap tertimpa | 1 passed |
| C-3 | Update bersyarat `Placement.effective_to IS NULL` + cek `rowcount` di `apply_placement_change` (`app/services.py:814-823`) | `pytest -q tests/test_app.py -k "apply_placement_change_rejects_concurrent_close"` | Test gagal: penempatan tertutup dua kali | 1 passed |
| M-2 | Advisory lock PostgreSQL di `run_migrations` (`app/db.py:139`, `:216-222`) | `pytest -q tests/test_app.py -k migration`; `scripts/pg_test.ps1` | Test unit gagal `AttributeError` sebelum implementasi | Test unit lulus; test serialisasi dua worker lulus di PostgreSQL |
| M-1 | Migrasi idempoten `0003_photos_storage_name_check` (`app/db.py:142-198`): `ALTER TABLE` di PostgreSQL, trigger di SQLite | `pytest -q tests/test_app.py -k "photo_storage_name or schema_migrations"` | Test DB legacy gagal karena insert nama tidak valid diterima | 5 passed |
| R-3 | Persempit `except Exception` menjadi `(ValueError, DataError, IntegrityError)` di `decide_change`/`decide_rating` (`app/routes/admin.py:287`, `:436`) | `pytest -q tests/test_app.py -k "rolls_back or reports_validation_failure"` | Test baru gagal karena `RuntimeError` ditelan menjadi flash | 3 passed |
| R-2 | Batas teks `walking_directions` 1000, `notes`/`research_notes` 2000 (`app/services.py:41`, `:49`, `:70-73`, `:450-453`) | `pytest -q tests/test_app.py -k proposal_routes_reject_oversized_text_fields` | Test baru gagal: 200 OK untuk teks berlebih | 1 passed |
| R-7 | Atribut `maxlength` pada `proposal_new.html`, `proposal_update.html`, `proposal_placement.html`, `admin_venue_edit.html` | `pytest -q tests/test_app.py -k forms_include_field_maxlengths` | Test baru ditulis bersama perubahan template | 1 passed |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Koreksi rating tidak menimpa versi yang disetujui di tengah request | `tests/test_app.py:6715` `test_rating_correction_rejects_version_approved_during_request` | integration | PASS | pytest target |
| 2 | Usulan titik ditolak saat `version` berubah bersamaan | `tests/test_app.py:6783` `test_apply_spot_update_rejects_concurrent_version_bump` | integration | PASS | pytest target |
| 3 | Penempatan tidak dapat ditutup dua kali bersamaan | `tests/test_app.py:6823` `test_apply_placement_change_rejects_concurrent_close` | integration | PASS | pytest target |
| 4 | Advisory lock hanya dipakai di PostgreSQL | `tests/test_app.py:3065` `test_migration_lock_uses_postgres_advisory_lock_only` | unit | PASS | pytest `-k migration` |
| 5 | Dua worker boot bersamaan tidak gagal migrasi | `tests/test_postgres.py:117` `test_run_migrations_serializes_concurrent_workers` | integration (PostgreSQL) | PASS | `scripts/pg_test.ps1` |
| 6 | Deteksi constraint PostgreSQL idempoten | `tests/test_app.py:3117` `test_photo_storage_name_migration_handles_postgres_constraint_detection` | unit | PASS | pytest target |
| 7 | DB SQLite legacy mendapat trigger insert/update nama foto | `tests/test_app.py:3151` `test_schema_migrations_enforce_photo_storage_name_on_legacy_sqlite_db` | integration | PASS | pytest target |
| 8 | Error tak terduga di keputusan admin di-rollback dan diteruskan | `tests/test_app.py:5137`, `:5235` | integration | PASS | pytest `-k rolls_back` |
| 9 | Error validasi rating tetap menghasilkan flash dan rollback | `tests/test_app.py:5186` | integration | PASS | pytest `-k reports_validation_failure` |
| 10 | Teks berlebih di ketiga alur usulan ditolak 400 | `tests/test_app.py:5841` `test_proposal_routes_reject_oversized_text_fields` | integration | PASS | pytest target |
| 11 | Formulir internal dan edit venue memuat `maxlength` sesuai batas | `tests/test_app.py:5916` `test_proposal_and_venue_forms_include_field_maxlengths` | integration | PASS | pytest target |

## Coverage dan gap yang diketahui

- `pytest -q --cov=app --cov-report=term-missing tests` → **257 passed, 5 skipped**,
  coverage **100%** (2339 statement, 0 miss).
- `scripts/pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'` → **262 passed**.
- `ruff check .` → bersih; `ruff format --check .` → 34 file terformat.
- Gap yang disengaja (menunggu keputusan desain): kebijakan rating pada spot
  `tidak_ada` (R-1), foto `pending` untuk `data_entry` (R-6), dan validasi enum
  `photo_intended_use` (R-2 lanjutan).

## Merge evidence

Perubahan diuji dan di-commit pada branch `silver4sh-dev` setelah persetujuan;
lihat riwayat git untuk commit terkait.
