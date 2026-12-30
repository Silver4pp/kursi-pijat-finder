# Laporan Bukti TDD — Index Bigram untuk `api_suggest`

Tanggal: 2026-12-30
Baseline: `34cffb5`

## Sumber rencana

Lanjutan temuan **R-9** dari audit read-only
(`docs/audit/2026-12-27-build-audit.md`): `api_suggest` (`GET /api/v1/suggest`)
masih memakai `LIKE '%term%'` lewat `contains(term, autoescape=True)` pada
`Venue.name`, `Spot.name`, dan `Brand.name`, sehingga tidak dapat memakai index.
Implementasi sebelumnya baru menambahkan index kolom penempatan
(`0005_placement_lookup_indexes`).

Rancangan yang dipilih: tabel index bigram `suggest_index` (`kind`, `ngram`,
`entity_id`) yang diisi dari `name.lower()` dengan bigram 2 karakter. Query
mengambil kandidat lewat join ke index pada bigram pertama term (memakai PK
covering index), lalu memverifikasi substring exact case-insensitive dengan
`instr(lower(...), ...)` (SQLite) atau `strpos(lower(...), ...)` (PostgreSQL),
tanpa `LIKE`/`ILIKE` dan tanpa ekstensi database.

## User journeys

1. Sebagai pengguna publik, saya ingin saran pencarian tetap menemukan venue,
   titik, dan merek dengan term 2 karakter atau lebih, termasuk karakter
   wildcard `%`/`_` yang harus dicocokkan literal, tanpa respons berubah bentuk.
2. Sebagai operator, saya ingin pencarian saran memakai index bigram, bukan
   `LIKE '%term%'`, sehingga nama yang berubah/dihapus langsung tercermin dan
   data lama ter-backfill tanpa reset database.
3. Sebagai pengguna publik, saya ingin spot yang hanya untuk grup privat tetap
   tidak mengisi kuota limit saran dan tidak menutupi spot publik.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| 1 | Test baru untuk lookup ber-index, wildcard/2 karakter, sinkronisasi nama, skema baru, migrasi backfill idempoten, dan padanan PostgreSQL | `pytest tests/test_app.py -k suggest` | Test baru RED: `test_suggest_api_uses_indexed_lookup_without_like_wildcards` gagal karena query belum menyentuh `suggest_index`; test skema/migrasi gagal karena `suggest_index` belum ada | **7 passed** |
| 2 | Model `SuggestIndex` (PK `(kind, ngram, entity_id)`, index `ix_suggest_index_entity`), `suggest_ngrams`, dan sinkronisasi via mapper event ORM `after_insert`/`after_update`/`after_delete` untuk `Venue`/`Spot`/`Brand` (`app/models.py:35`, `:186`, `:481-522`) | `pytest tests/test_app.py -k suggest` | — | **7 passed** |
| 3 | Migrasi idempoten `0006_suggest_name_index` membuat tabel bila belum ada dan mem-backfill semua nama lama (`app/db.py:205-219`, `:246`) | `pytest tests/test_app.py -k suggest` | — | **7 passed**; migrasi dijalankan dua kali tetap menghasilkan jumlah baris sama |
| 4 | `api_suggest` memakai join `suggest_index` + verifikasi substring `strpos`/`instr` sesuai dialek (`app/routes/public.py:112-192`) | `pytest tests/test_app.py -k suggest`; `rg "LIKE"` pada SQL test | — | **7 passed**; EXPLAIN SQLite memakai `SEARCH suggest_index USING COVERING INDEX` |
| 5 | Test integrasi PostgreSQL untuk tabel, index, migrasi `0006_suggest_name_index`, dan query saran tanpa `LIKE` (`tests/test_postgres.py:129`) | `scripts/pg_test.ps1 -TestPath tests/test_postgres.py` | Test awal gagal karena salah ketik data test (`SUGGESTI` dua `g` vs `Sugesti`), bukan bug query | PostgreSQL penuh **338 passed, 2 deselected** |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Ekspresi substring memakai `strpos` di PostgreSQL dan `instr` di SQLite, tanpa `LIKE` | `tests/test_app.py:3363` `test_suggest_contains_expression_uses_dialect_specific_substring_function` | unit | PASS | pytest target |
| 2 | `api_suggest` menjalankan 3 query yang join `suggest_index` (venue, spot, brand), tanpa `LIKE`, dan tetap mengembalikan hasil yang benar | `tests/test_app.py:3384` `test_suggest_api_uses_indexed_lookup_without_like_wildcards` | integration | PASS | pytest target |
| 3 | Term 2 karakter cocok; `%` dan `_` diperlakukan literal; `5_` dan `%%` tidak cocok | `tests/test_app.py:3442` `test_suggest_keeps_literal_wildcards_and_two_character_terms` | integration | PASS | pytest target |
| 4 | Perubahan nama venue/spot/brand menghapus saran lama dan menambah saran baru; penghapusan menghapus saran | `tests/test_app.py:3504` `test_suggest_index_tracks_name_updates_and_deletes` | integration | PASS | pytest target |
| 5 | Skema baru membuat tabel `suggest_index` dengan PK `(kind, ngram, entity_id)` dan index `ix_suggest_index_entity` | `tests/test_app.py:3859` `test_suggest_index_is_created_on_fresh_schema` | unit | PASS | pytest target |
| 6 | Migrasi `0006_suggest_name_index` mem-backfill nama venue/spot/brand lama dan idempoten saat dijalankan ulang | `tests/test_app.py:3873` `test_suggest_index_migration_backfills_existing_names_idempotently` | unit | PASS | pytest target |
| 7 | PostgreSQL first boot membuat `suggest_index`, index, mencatat migrasi `0006_suggest_name_index`, dan query saran ber-index tanpa `LIKE` | `tests/test_postgres.py:129` `test_suggest_index_exists_and_serves_queries_on_postgres` | integration (PostgreSQL) | PASS | `pg_test.ps1` |
| 8 | Semantik lama `api_suggest` tetap utuh: filter published, spot publik berstatus `ada` dan akses non-private, urutan, limit 5/5/3, bentuk respons | `tests/test_app.py` (`test_suggest_api`, `test_suggest_does_not_let_private_spots_crowd_out_public_results`) | integration | PASS | pytest target |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing tests -p no:cacheprovider`
  -> **330 passed, 8 skipped, 2 deselected**, coverage **100%** (2590 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  -> **338 passed, 2 deselected** (PostgreSQL 16.9 port 5433).
- `ruff check .` -> bersih; `ruff format --check .` -> 51 file terformat.
- EXPLAIN SQLite untuk query venue: `SEARCH suggest_index USING COVERING INDEX sqlite_autoindex_suggest_index_1 (kind=? AND ngram=?)` lalu lookup `venues` via PK; verifikasi substring `instr` tetap dijalankan pada kandidat.
- Batasan yang disengaja: index bigram hanya memakai bigram pertama term sebagai kandidat; verifikasi substring exact di SQL tetap diperlukan dan berjalan pada kandidat dari index. Case folding mengikuti `lower()` database masing-masing (SQLite ASCII, PostgreSQL sesuai locale) dan konsisten dengan perilaku `contains` sebelumnya; nama dengan karakter non-ASCII non-lowercase di SQLite dapat berperilaku sama seperti `LIKE` lama.
- Jalur tulis nama di aplikasi semuanya lewat ORM (`admin.py:391`, `seed.py`, usulan perubahan titik), sehingga mapper event menyinkronkan index; bulk update yang ada (`apply_spot_update`) hanya mengubah `version`, bukan nama.
