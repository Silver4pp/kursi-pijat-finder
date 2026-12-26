# Laporan Bukti TDD — Validasi Payload, Cleanup Foto Staged, Pushdown Pencarian, dan Uniqueness Slug Tipe Kursi

Tanggal: 2026-12-26
Baseline: `3c1c8d2`

## Sumber rencana

Tindak lanjut audit read-only `kursi-pijat-finder` yang disetujui pengguna dengan "lanjut":

- **R-2**: validasi tipe payload, section, action/replacement, `access_groups`,
  `payment_methods`, dan field wajib `create_location` di service; route admin
  menangkap error validasi/commit dan rollback.
- **R-3**: kegagalan commit `create_proposal` melakukan rollback, menghapus foto
  staged, mencatat exception, dan mengembalikan pesan gagal ke pengguna.
- **P-1**: filter `q`, brand, pembayaran, akses, private-only, dan `min_qty`
  dipindahkan ke SQL; jarak haversine dan urutan jarak tetap di Python.
- **R-1 uniqueness**: `chair_types.slug` unik lewat index `ux_chair_types_slug`
  dan migrasi idempoten `0004_chair_type_slug_unique` yang menduplikasi slug
  lama dengan suffix `-2`, `-3`, dst.
- **R-4** belum diputuskan dan tidak disentuh.

## User journeys

1. Sebagai admin, saya ingin usulan dengan payload rusak ditolak dengan pesan
   validasi dan tidak meninggalkan perubahan sebagian di database.
2. Sebagai petugas, jika penyimpanan usulan gagal, saya mendapatkan pesan gagal
   dan file foto staged tidak tertinggal di disk.
3. Sebagai pengunjung, pencarian dan filter tetap mengembalikan titik yang sama
   tanpa memuat seluruh titik ke memori sebelum filter SQL.
4. Sebagai operator, tipe kursi dengan slug yang sama tidak dapat dibuat dua
   kali, sementara data lama dengan slug duplikat tetap dimigrasikan tanpa
   kehilangan baris.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| R-2 | Validator payload (`app/services.py:452-495`) menolak bentuk salah; `apply_create_location` memeriksa field wajib venue/titik (`app/services.py:613-654`); `_create_placement` menolak `payment_methods` non-list (`app/services.py:540`); `decide_change`/`decide_rating` menangkap error validasi + rollback (`app/routes/admin.py:208`, `:392`) | `pytest -q tests/test_services.py` (target validasi payload) lalu full suite | 12 failed: validator menerima payload/section salah atau `DID NOT RAISE ValueError` | 13 passed pada target; full suite hijau |
| R-3 | `remove_staged_photo` dipakai bersama `discard_staged_photo` (`app/web.py:282-297`); `create_proposal` rollback + hapus file + log saat `SQLAlchemyError` (`app/routes/internal.py:331-343`) | `pytest -q tests/test_app.py tests/test_web.py -k "staged_photo or failed_proposal_commit"` | `test_failed_proposal_commit_removes_staged_photo` RED: `IntegrityError` bocor dari `db.commit()` | 8 passed |
| P-1 | `_searchable_expression` dialect-aware `group_concat`/`string_agg` (`app/services.py:961-1002`); semua filter di `filter_spots` menjadi kondisi SQL (`app/services.py:1005-1134`) | `pytest -q tests/test_app.py tests/test_services.py -k "filter_spots or payment_filter or pushed_down or combined_placement or private_facility or suggest_does_not or home_pagination or query_count or venue_spots_api or placement_effective_dates or search_access"` | Test baru `test_search_q_and_min_qty_filters_are_pushed_down_to_sql` RED terhadap `HEAD` `services.py`: SQL `WHERE` hanya berisi status publikasi/eksistensi, tanpa `LIKE`/`lower()`/`sum(placements.quantity)` | 30 passed; full suite dan PostgreSQL hijau |
| R-1 uniqueness | Model `ChairType` diberi `Index("ux_chair_types_slug", "slug", unique=True)` (`app/models.py:201`); migrasi dedupe + index idempoten `0004_chair_type_slug_unique` (`app/db.py:180-203`, `:224`) | `pytest -q tests/test_app.py -k "chair_type_slug or schema_migrations"` | `test_chair_type_slug_unique_index_is_created_on_fresh_schema` dan migrasi lama RED karena index belum dibuat (`DROP INDEX ux_chair_types_slug` gagal) | 4 passed (SQLite); test PostgreSQL ditambahkan |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Validator menolak payload non-dict, section salah, `action`/`replacement` salah, dan tujuan foto asing | `tests/test_services.py:410-428` `test_payload_validators_reject_malformed_sections`, `test_text_field_limits_accept_boundary_values_and_reject_overflow` | unit | PASS | pytest target |
| 2 | `access_groups` non-list dan `payment_methods` non-list ditolak | `tests/test_services.py:434`, `:495` | unit | PASS | pytest target |
| 3 | `create_location` menolak field venue/titik kosong dan field teks melebihi batas | `tests/test_services.py:439`, `:453`, `:469` | unit | PASS | pytest target |
| 4 | Commit usulan gagal menghapus foto staged dan mengembalikan pesan gagal | `tests/test_app.py:1635` `test_failed_proposal_commit_removes_staged_photo` | integration | PASS | pytest target |
| 5 | Pencarian `q` dan `min_qty` dijalankan di SQL dalam satu query spot | `tests/test_app.py:2091` `test_search_q_and_min_qty_filters_are_pushed_down_to_sql` | integration | PASS | pytest target |
| 6 | Ekspresi pencarian memakai `group_concat` di SQLite dan `string_agg` di PostgreSQL | `tests/test_services.py:481` `test_searchable_expression_uses_dialect_appropriate_string_aggregate` | unit | PASS | pytest target |
| 7 | `q` mencocokkan nama brand/tipe/operator dari penempatan aktif dan mengabaikan penempatan masa depan | `tests/test_services.py:839` `test_filter_spots_q_matches_active_placement_names_and_skips_future` | unit | PASS | pytest target |
| 8 | Index unik slug dibuat pada schema baru dan migrasi menduplikasi slug lama dengan suffix berikutnya secara idempoten | `tests/test_app.py:3251`, `:3263` | unit/integration | PASS | pytest target |
| 9 | PostgreSQL memiliki index unik `ux_chair_types_slug` dan mencatat migrasi `0004_chair_type_slug_unique` | `tests/test_postgres.py:117` `test_chair_type_slug_unique_index_exists_on_postgres` | integration | PASS | `scripts/pg_test.ps1` |
| 10 | Filter lama (akses, brand, pembayaran, private-only, urutan venue, pagination, tanggal efektif) tetap berperilaku sama | test filter existing di `tests/test_app.py:126`, `:543`, `:1812`, `:1848`, `:2060-2090`, `:3810` dan `tests/test_services.py:704-930` | integration/unit | PASS | pytest target + full suite |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing tests --no-header -p no:cacheprovider`
  → **285 passed, 6 skipped**, coverage **100%** (2419 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  → **291 passed** (PostgreSQL 16.9 portable, port 5433).
- `ruff check .` → bersih; `ruff format --check .` → 36 file terformat.
- Test tambahan untuk cabang non-dict dan field titik kosong ditulis setelah implementasi
  untuk menutup coverage 100%, bukan diklaim sebagai RED.
- P-1 mempertahankan pemakaian `like` ter-escape dengan `ESCAPE '\'` di SQLite dan
  PostgreSQL; perbedaan kecil `lower()` non-ASCII mengikuti fungsi bawaan masing-masing
  database.
- R-4 (penempatan pengganti yang mulai di tanggal `effective_to` yang sama) masih
  menunggu keputusan pengguna dan tidak diubah.

## Merge evidence

Perubahan kode dan test di-commit pada branch `silver4sh-dev` di `459dc07`
(`fix: harden proposal validation, staged photo cleanup, search pushdown, and chair slug uniqueness`);
laporan TDD ini di-commit terpisah setelahnya. Belum di-push.
