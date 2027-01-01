# Laporan Bukti TDD — Pembatas Laju Multi-Worker dengan Penyimpanan Bersama

Tanggal: 2027-01-01
Baseline: `1892331`
Tindak lanjut: backlog go-live — mengganti rate limiter in-process agar batas
berlaku lintas worker (`docs/audit/2026-12-31-production-readiness.md`).

## Sumber rencana

Membuat pembatas laju (`RATE_LIMIT_LOGIN`, `RATE_LIMIT_REGISTER`,
`RATE_LIMIT_RATING`) tetap akurat saat aplikasi dijalankan lebih dari satu
worker atau proses. Sebelumnya `SlidingWindowLimiter` di `app/security.py`
menyimpan event di `OrderedDict` memori proses, sehingga tiap worker punya
hitungan sendiri dan total batas efektif berlipat jumlah worker. Solusi
memindahkan penyimpanan event ke tabel basis data bersama `rate_limit_buckets`
dengan migrasi idempoten `0007_rate_limit_buckets`, kunci klien di-hash SHA-256,
dan operasi baca-tulis per bucket diserialisasi.

## User journeys

1. Sebagai operator, saya ingin batas laju login, pendaftaran, dan rating
   berlaku sama untuk semua worker yang memakai `DATABASE_URL` yang sama.
2. Sebagai operator, saya ingin dua worker yang menerima percobaan bersamaan
   pada saat yang sama tidak bisa sama-sama lolos melewati batas.
3. Sebagai operator, saya ingin basis data lama otomatis mendapat tabel
   `rate_limit_buckets` beserta indeksnya tanpa langkah manual.
4. Sebagai operator, saya ingin jumlah bucket yang dilacak tetap terbatas dan
   event/bucket kedaluwarsa dibersihkan.
5. Sebagai operator, saya ingin IP klien tidak tersimpan mentah di tabel dan
   gangguan basis data tidak membuat form login/rating gagal total (fail-open
   dengan log peringatan).

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| 1 | Menulis ulang `tests/test_security.py` untuk limiter berbasis penyimpanan bersama (blokir/jendela waktu, batas bucket + pembersihan, state lintas engine SQLite, serialisasi thread konkuren, `clear()` per scope, fail-open, batas kunci bawaan 4096) | `pytest -q tests/test_security.py -p no:cacheprovider` | Run awal: `........EEFEF.` dengan `AttributeError: module 'app.models' has no attribute 'RateLimitBucket'` pada fixture tabel dan limiter baru | **15 passed** setelah implementasi |
| 2 | Menambah `test_rate_limit_buckets_migration_creates_missing_table` di `tests/test_app.py` dan dua test PostgreSQL di `tests/test_postgres.py` (tabel/indeks/migrasi + batas bersama; serialisasi dua worker konkuren) | `pytest -q tests/test_app.py -k "rate_limit or migrations"`, `scripts/pg_test.ps1` | Test ditulis sebelum implementasi tabel/migrasi | Test lulus di SQLite dan PostgreSQL |
| 3 | Menambah model `RateLimitBucket` (`scope`, `key_hash`, `events`, `updated_at`) dan indeks `ix_rate_limit_buckets_scope_updated` di `app/models.py`; migrasi `0007_rate_limit_buckets` idempoten di `app/db.py` | Full pytest SQLite + PostgreSQL | Sama seperti di atas | Migrasi membuat tabel/indeks pada skema lama dan fresh boot |
| 4 | Mengganti `SlidingWindowLimiter` di `app/security.py` menjadi backend basis data: hash SHA-256 key, lock bucket lewat UPDATE no-op + `INSERT ... ON CONFLICT DO NOTHING` (dialect SQLite/PostgreSQL), purge event/bucket kedaluwarsa, eviction LRU saat melebihi `max_keys`, fail-open dengan log `Peringatan`, `clear()` per scope | Full pytest SQLite + PostgreSQL + E2E | Sama seperti di atas | **398 passed, 10 skipped, 2 deselected**, coverage **100%**; PostgreSQL **408 passed, 2 deselected** |
| 5 | Memasang scope `login`/`register`/`rating` pada limiter di `app/web.py` dan mengubah reset fixture `tests/conftest.py` ke `limiter.clear()`; memperbarui `README.md`, `docs/OPERATIONS.md`, dan tautan laporan di `docs/audit/2026-12-31-production-readiness.md` | Review dokumen + full suite | — | Dokumentasi sesuai perilaku kode |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Limiter memblokir setelah `max_events` dan kembali mengizinkan setelah jendela waktu lewat | `tests/test_security.py` `test_limiter_blocks_after_limit_and_releases_after_window` | unit | PASS | pytest target |
| 2 | Jumlah bucket dibatasi `max_keys`, bucket terpakai paling lama dievict, percobaan yang diblokir memperbarui recency, dan bucket kedaluwarsa dipangkas | `tests/test_security.py` `test_limiter_bounds_tracked_buckets_and_prunes_expired_ones` | unit | PASS | pytest target |
| 3 | State limiter dipakai bersama dua engine SQLite terpisah dan kunci disimpan sebagai hash SHA-256, bukan teks mentah | `tests/test_security.py` `test_limiter_state_is_shared_across_worker_engines` | unit | PASS | pytest target |
| 4 | Dua worker yang mencoba bersamaan tidak bisa sama-sama lolos saat `max_events=1` (SQLite) | `tests/test_security.py` `test_limiter_serializes_concurrent_worker_attempts` | unit (thread) | PASS | pytest target, diulang 5x lulus |
| 5 | `clear()` hanya menghapus bucket milik scope-nya | `tests/test_security.py` `test_limiter_clear_only_removes_its_scope` | unit | PASS | pytest target |
| 6 | Kegagalan penyimpanan bersama membuat limiter fail-open dan menulis `WARNING` berisi nama exception tanpa data sensitif | `tests/test_security.py` `test_limiter_fails_open_when_shared_store_is_unavailable` | unit | PASS | pytest target |
| 7 | Batas bawaan jumlah kunci terlacak adalah 4096 | `tests/test_security.py` `test_limiter_has_a_default_key_cap` | unit | PASS | pytest target |
| 8 | Migrasi `0007_rate_limit_buckets` membuat tabel dan indeks yang hilang secara idempoten dan tercatat di `schema_migrations` | `tests/test_app.py` `test_rate_limit_buckets_migration_creates_missing_table` | unit/migrasi | PASS | pytest target |
| 9 | PostgreSQL fresh boot membuat `rate_limit_buckets` + indeksnya, menjalankan migrasi `0007`, dan dua limiter berbagi batas | `tests/test_postgres.py` `test_rate_limit_buckets_are_shared_on_postgres` | integration (PostgreSQL) | PASS | `scripts/pg_test.ps1` |
| 10 | Dua worker konkuren pada PostgreSQL tidak bisa sama-sama lolos saat `max_events=1` | `tests/test_postgres.py` `test_rate_limit_buckets_serialize_concurrent_worker_attempts_on_postgres` | integration (PostgreSQL) | PASS | `scripts/pg_test.ps1` |
| 11 | Route login, pendaftaran, dan rating tetap mengembalikan HTTP 429 saat batas terlampaui melalui limiter bersama | `tests/test_app.py` `test_rating_rate_limit_blocks_submission`, `test_rating_correction_rate_limit_blocks_submission`, `test_login_rate_limit_blocks_repeated_attempts`, `test_register_rate_limit_blocks_repeated_attempts` | integration | PASS | full pytest |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest --cov=app --cov-report=term-missing -p no:cacheprovider tests`
  -> **398 passed, 10 skipped, 2 deselected** in 73.85s, coverage **100%** (3142 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  -> **408 passed, 2 deselected** in 75.78s (PostgreSQL 16.9 port 5433).
- `D:\Work\virtual\Scripts\python.exe -m pytest -q -m e2e tests/e2e -p no:cacheprovider`
  -> **2 passed** in 17.30s.
- `ruff check .` -> All checks passed; `ruff format --check .` -> 65 files already formatted.
- Gap yang disengaja:
  - Pembatas fail-open saat basis data tidak tersedia (dengan log peringatan)
    agar gangguan penyimpanan tidak memblokir seluruh form; konsekuensinya batas
    laju tidak aktif sementara basis data bermasalah. Operator dapat memantau
    log peringatan `Pembatas laju tidak dapat memeriksa penyimpanan bersama`.
  - Batas `max_keys` bersifat perkiraan di bawah tulis konkuren karena hitungan
    baris dilakukan per transaksi tanpa lock tabel global; purge event/bucket
    kedaluwarsa tetap berjalan pada setiap pemeriksaan.
  - Konsistensi `clear()` hanya dipakai fixture test; aplikasi tidak
    menyediakan endpoint admin untuk menghapus bucket pembatas laju.
  - Semua worker tetap harus memakai basis data yang sama; limiter tidak
    menyinkronkan state antar basis data berbeda.
