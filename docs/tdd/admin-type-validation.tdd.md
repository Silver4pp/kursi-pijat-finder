# Laporan Bukti TDD — Validasi Data Admin

Tanggal: 2026-12-24
Baseline audit: `8d411d5`

## Sumber rencana

Rencana diturunkan dari audit read-only codebase (temuan MEDIUM `admin_type_save`
dan temuan LOW `review_note`), lalu dilanjutkan dengan follow-up single source of
truth opsi mekanisme dan cakupan PostgreSQL di CI.

## User journeys

1. Sebagai admin, saya ingin nilai fitur tipe kursi (`mechanism`, `source_note`)
   yang tidak valid ditolak sebelum tersimpan, agar database tidak menyimpan data
   di luar batas kolom atau kode yang tidak dikenal.
2. Sebagai admin, saya ingin catatan pemeriksaan (`review_note`) dibatasi
   panjangnya, agar baris antrean dan log audit tidak membengkak tanpa batas.
3. Sebagai admin, saya ingin opsi mekanisme di halaman edit berasal dari satu
   sumber yang sama dengan whitelist server, agar UI dan validasi tidak berbeda.
4. Sebagai pengguna baru, saya ingin pesan error pendaftaran konsisten ketika
   nama/email terlalu panjang sekaligus kata sandi pendek.
5. Sebagai operator, saya ingin regresi batas panjang teks tertangkap saat suite
   berjalan di PostgreSQL, bukan hanya di SQLite.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| 1 | Validasi panjang + whitelist `mechanism` di `admin_type_save` | `pytest -q tests/test_app.py -k "admin_type_save or review_note_length or fields_longer_than_schema_limits"` | Commit `4186e9d` berisi test baru; sebelum implementasi test gagal (nilai `"rol"` diterima, panjang 51/301 diterima, `review_note` 2001 diterima) | Commit `0417f0a`; test target lulus |
| 2 | Batas `review_note` 2000 karakter di `decide_change`/`decide_rating` | sama dengan #1 | sama dengan #1 | Commit `0417f0a`; `test_admin_review_note_length_is_bounded` lulus |
| 3 | Opsi mekanisme dari `services.MECHANISM_LABELS` ke template | `pytest -q tests/test_services.py::test_mechanism_labels_define_supported_mechanism_codes tests/test_app.py::test_admin_type_edit_renders_mechanism_options_from_service_constant` | Commit `97cf794`; gagal dengan `AttributeError: module 'app.services' has no attribute 'MECHANISM_LABELS'` | Commit `ee7a737`; 2 passed |
| 4 | Urutan validasi registrasi (panjang nama/email lebih dulu) | `pytest -q tests/test_app.py -k fields_longer_than_schema_limits` | Commit `4186e9d`; test `both_invalid` gagal sebelum `auth.py` diubah | Commit `0417f0a`; test lulus |
| 5 | Test batas teks admin terhadap PostgreSQL | `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'` | Test baru ditambahkan pada `678426c` (regresi kode sebelumnya akan memunculkan `DataError` 500 di PostgreSQL) | Full suite + PostgreSQL: 252 passed |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | `mechanism` di luar 4 kode ditolak 400 dan data tidak berubah | `tests/test_app.py:5214` `test_admin_type_save_rejects_invalid_mechanism_and_oversized_text` | integration | PASS | `pytest -q tests/test_app.py -k admin_type_save` |
| 2 | `mechanism` > 50 dan `source_note` > 300 ditolak 400, termasuk atomicity multi-mapping | `tests/test_app.py:5214` | integration | PASS | sama |
| 3 | Nilai batas `source_note` 300 tersimpan di PostgreSQL tanpa `DataError` | `tests/test_postgres.py:155` `test_admin_type_save_rejects_overflowing_text_on_postgres` | integration (PostgreSQL) | PASS | `scripts/pg_test.ps1` |
| 4 | `review_note` 2001 ditolak, 2000 diterima di kedua route keputusan admin | `tests/test_app.py:5353` `test_admin_review_note_length_is_bounded` | integration | PASS | `pytest -q tests/test_app.py -k review_note_length` |
| 5 | Daftar `MECHANISM_LABELS` tepat 4 kode dan template memakainya | `tests/test_services.py:732`, `tests/test_app.py:2217` | unit + integration | PASS | 2 passed |
| 6 | Nama/email terlalu panjang dilaporkan sebelum error password | `tests/test_app.py:1174` | integration | PASS | `pytest -q tests/test_app.py -k fields_longer_than_schema_limits` |
| 7 | Test master-tipe lama tetap lolos dengan kode mekanisme valid `"roller"` | `tests/test_app.py:5139` | integration | PASS | full suite |

## Coverage dan gap yang diketahui

- `pytest -q --cov=app --cov-report=term-missing tests` → **248 passed, 4 skipped**, coverage **100%** (2308 statement, 0 miss).
- `scripts/pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'` → **252 passed**.
- `ruff check app tests` → bersih; `ruff format --check app tests` → 28 file terformat.
- Gap yang disengaja: rate limiter tetap in-process per worker (terdokumentasi di
  `docs/OPERATIONS.md`); perubahan ke shared store berada di luar cakupan perbaikan ini.

## Merge evidence

Checkpoint commit pada branch `silver4sh-dev`:

- `4186e9d` `test: cover admin type validation and review note limits` (RED)
- `0417f0a` `fix: validate chair type mechanism fields and admin review notes` (GREEN)
- `97cf794` `test: cover shared mechanism option labels` (RED follow-up)
- `ee7a737` `refactor: share mechanism option labels between admin route and template` (GREEN follow-up)
- `678426c` `test: cover admin text limits against PostgreSQL` (cakupan CI PostgreSQL)
