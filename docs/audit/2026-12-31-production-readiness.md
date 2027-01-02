# Laporan Audit Kesiapan Produksi — kursi-pijat-finder

Tanggal: 2026-12-31
Branch: `silver4sh-dev`
Baseline: `a8f61e0`
Lingkup: kesiapan produksi (konfigurasi, startup, keamanan, operasional, CI, dependensi)

## Ringkasan hasil

Kode aplikasi sudah memiliki pengaman produksi inti: validasi konfigurasi saat
startup (`app/main.py:75-95`, `app/config.py:80-170`), header keamanan
(HSTS hanya di produksi, CSP, `X-Frame-Options`, `X-Content-Type-Options`,
`Referrer-Policy`, `Permissions-Policy` di `app/main.py:130-150`), cookie
sesi `HttpOnly`/`Secure`/`SameSite`, CSRF, rate limit, validasi path unggahan,
dan dokumentasi operasional (`docs/OPERATIONS.md`). Dua celah kesiapan
produksi ditemukan dan diperbaiki dengan TDD; tidak ada blocker keamanan
autentikasi/rahasia yang terbuka.

| ID | Area | Severity | Temuan | Status |
|---|---|---|---|---|
| P-01 | CLI operasional | MEDIUM | `create-admin` tidak memvalidasi konfigurasi runtime dan tetap berjalan saat fallback database diblokir, sehingga admin bisa dibuat di basis data yang salah atau dengan konfigurasi tidak valid | Diperbaiki |
| P-02 | Startup / filesystem | MEDIUM | `ensure_data_dirs()` hanya membuat direktori; direktori yang ada tetapi tidak dapat ditulis baru gagal saat unggahan atau tulis database pertama | Diperbaiki |

## Metode

- Membaca kode `app/`, test `tests/`, workflow `.github/workflows/ci.yml`,
  `.env.example`, `README.md`, dan `docs/OPERATIONS.md`.
- Menjalankan verifikasi lokal: `ruff check .`, `ruff format --check .`,
  full pytest SQLite dengan coverage, pytest PostgreSQL via
  `scripts/pg_test.ps1`, pytest E2E Playwright, `pip_audit`, serta smoke test
  server dengan environment produksi sementara.
- Memeriksa status tracked files dan artefak lokal yang tidak ikut repositori.

## Temuan yang diperbaiki

### P-01 — `create-admin` bisa berjalan dengan konfigurasi tidak valid atau fallback diblokir (MEDIUM)

- Sebelum perbaikan `app/cli.py::_cmd_create_admin` langsung menyiapkan skema
  dan meminta kata sandi tanpa memanggil `config.validate_runtime_config()`
  maupun `fallback_block_reason()`. Jika `DATABASE_URL` produksi salah dan
  fallback diizinkan, perintah dapat membuat admin di SQLite lokal padahal
  server produksi memakai basis data lain.
- Perbaikan: `app/cli.py:86-96` memvalidasi `config.validate_runtime_config(REQUESTED_DATABASE_URL)`,
  menolak jika `fallback_block_reason(config.ALLOW_DATABASE_FALLBACK)` berisi
  alasan, dan mencetak `fallback_warning()` ke stderr bila fallback diizinkan.
  Semua pemeriksaan berjalan sebelum prompt kata sandi.
- Bukti RED/GREEN ada di
  `docs/tdd/cli-production-readiness-guards.tdd.md`.

### P-02 — Direktori unggahan/database tidak dapat ditulis tidak terdeteksi saat startup (MEDIUM)

- `ensure_data_dirs()` sebelumnya hanya memanggil `mkdir(parents=True, exist_ok=True)`.
  Direktori yang sudah ada dengan izin baca saja dianggap sukses, lalu gagal
  pada unggahan pertama atau penulisan SQLite (WAL).
- Perbaikan: `app/db.py:251-275` menambah `_ensure_directory_writable(path)`
  yang membuat direktori lalu mencoba menulis berkas sementara di dalamnya;
  kegagalan `OSError` diubah menjadi `RuntimeError("Direktori ... tidak dapat ditulis: ...")`.
  Fungsi ini dipakai untuk `UPLOAD_DIR` dan folder induk database SQLite.
- Bukti: `tests/test_runtime.py:55`
  `test_ensure_data_dirs_reports_unwritable_directory`.

## Verifikasi yang dijalankan

| Pemeriksaan | Hasil (diperbarui 2027-01-03) |
|---|---|
| `pytest -q --cov=app --cov-report=term-missing tests` (SQLite) | **412 passed, 11 skipped, 2 deselected**, coverage **100%** (3404 statement, 0 miss) |
| `scripts/pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'` | **423 passed, 2 deselected** (PostgreSQL 16.9 port 5433; termasuk round-trip backup/restore nyata) |
| `pytest -q -m e2e tests/e2e` (Playwright Chromium) | **2 passed** |
| `ruff check .` | bersih |
| `ruff format --check .` | 68 file terformat |
| `pip_audit -r requirements.txt -r requirements-dev.txt --strict` | exit 0 (`No known vulnerabilities found`) |
| Smoke test `APP_ENV=production` sementara | `/health` 200 `{"status":"ok","database":"ok"}`; `/admin` dan `/internal` 303 ke `/masuk`; `/`, `/masuk`, `/robots.txt` 200; log seed menyatakan data contoh tidak dibuat |
| Header keamanan smoke test | `Strict-Transport-Security: max-age=31536000; includeSubDomains`; CSP `default-src 'self'`; `X-Frame-Options: DENY`; `X-Content-Type-Options: nosniff`; `Referrer-Policy: same-origin`; `Permissions-Policy: geolocation=(self), camera=(), microphone=()` |

Perubahan dokumentasi pada laporan ini: `docs/OPERATIONS.md` (baris
`FLASH_SECRET` di tabel konfigurasi minimum, guard `create-admin`, catatan
folder `backup/`, baris pemecahan masalah direktori tidak dapat ditulis,
checklist go-live), `README.md` (jumlah test PostgreSQL, platform pengujian,
guard `create-admin`), dan angka verifikasi di
`docs/audit/2026-12-27-build-audit.md`.

## Risiko sisa dan tindak lanjut

- **Pillow CVE-2026-137940** sudah ditutup: Pillow dinaikkan dari 13.0.0 ke
  13.1.0 (perpindahan pertama dari `last_affected: 13.0.0` pada OSV) di
  `requirements.txt`/`requirements-dev.txt`, dan
  `.github/workflows/ci.yml` kini menjalankan `pip_audit --strict` tanpa
  `--ignore-vuln`.
- **Rate limiter multi-worker**: pembatas laju kini memakai penyimpanan
  bersama di basis data (`rate_limit_buckets`, migrasi
  `0007_rate_limit_buckets`), meng-hash kunci klien, membersihkan event
  kedaluwarsa, dan fail-open dengan log peringatan bila basis data bermasalah.
  Bukti TDD ada di `docs/tdd/rate-limiter-shared-store.tdd.md`.
- **Impor data massal CSV**: admin dapat mengimpor gedung/titik/penempatan
  lewat `/admin/import/spots` dengan validasi baris bernomor, transaksi
  atomik, upsert idempoten, batas 2 MB/1000 baris, pembaruan gedung lama,
  pengaturan/penghapusan `effective_to`, penghapusan penempatan tanpa riwayat
  lewat `delete_placement`, dan entri audit `spots_csv_imported`. Bukti TDD
  ada di `docs/tdd/admin-csv-import.tdd.md`.
- **Kebijakan tile OpenStreetMap** dan penggantian data contoh dengan data
  terverifikasi tetap tugas operator sebelum go-live; tercantum di checklist.
- **Verifikasi lingkungan target** (TLS/reverse proxy nyata, backup/restore
  yang diuji operator) belum dilakukan di sini; langkahnya ada di
  `docs/OPERATIONS.md`. Perintah `python -m app.backup`, template
  `.env.production.example`
  (`docs/tdd/backup-restore-and-production-template.tdd.md`), retensi
  `python -m app.backup prune --keep N`
  (`docs/tdd/backup-retention.tdd.md`), verifikasi checksum
  `python -m app.backup verify` (`docs/tdd/backup-integrity.tdd.md`),
  pemeriksaan struktural manifest lama tanpa checksum
  (`docs/tdd/legacy-backup-verification.tdd.md`), restore bertahap dengan
  rollback SQLite (`docs/tdd/atomic-restore.tdd.md`),
  pembersihan terjadwal
  `python -m app.cli cleanup` (`docs/tdd/cleanup-cli.tdd.md`), dan smoke test
  `python -m app.verify_deploy`
  (`docs/tdd/deploy-verification-script.tdd.md`) sudah tersedia dan teruji.
  Round-trip nyata `pg_dump`/`pg_restore` (backup, verifikasi, penolakan
  restore tanpa `--force`, restore, manifest lama lewat `pg_restore --list`,
  dan dump korup) kini diuji terhadap PostgreSQL 16.9 di
  `tests/test_postgres.py::test_backup_verify_and_restore_roundtrip_on_postgres`
  melalui job CI `postgres` dan `scripts/pg_test.ps1`; uji ini menemukan dan
  memperbaiki `pg_restore` yang sebelumnya tidak menerima `--dbname`.
  `verify_deploy` terhadap URL HTTPS target tetap perlu dijalankan operator di
  server target. Enkripsi backup, salinan ke penyimpanan luar, dan penjadwalan
  `python -m app.cli cleanup` maupun `python -m app.backup prune` tetap diatur
  operator karena aplikasi tidak menyediakan cron internal.
- **By-design dipertahankan**: filter private-only, staf melihat foto internal
  lewat `serve_photo`, cookie CSRF tidak dirotasi saat logout, venue tetap
  menampilkan spot `tidak_ada`, `delete_rating` tanpa cek placement, penutupan
  penempatan dengan `effective_to` masa depan, dan 404 HTML hanya untuk `GET`
  dengan `Accept: text/html`.

## Commit

| Commit | Isi |
|---|---|
| `b0681a1` | Test RED guard CLI dan direktori tidak dapat ditulis |
| `a7f6dac` | Implementasi guard `create-admin` dan probe direktori tulis |
