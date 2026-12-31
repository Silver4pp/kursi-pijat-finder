# Laporan Bukti TDD — Guard Kesiapan Produksi CLI dan Direktori Tulis

Tanggal: 2026-12-31
Baseline: `a8f61e0`
Laporan audit: `docs/audit/2026-12-31-production-readiness.md`

## Sumber rencana

Tindak lanjut audit kesiapan produksi atas temuan P-01 dan P-02:

1. `create-admin` harus menolak konfigurasi runtime yang tidak valid dan
   fallback database yang diblokir (`ALLOW_DATABASE_FALLBACK=0`), serta
   mencetak peringatan bila fallback diizinkan.
2. Startup harus gagal cepat bila direktori unggahan atau folder database
   SQLite tidak dapat dibuat/ditulis.

## User journeys

1. Sebagai operator, saya ingin `create-admin` menolak berjalan bila
   konfigurasi produksi tidak valid atau database eksternal tidak terjangkau
   dan fallback diblokir, sehingga akun admin tidak dibuat di basis data yang
   salah.
2. Sebagai operator, saya ingin `create-admin` memberi peringatan yang jelas
   bila fallback SQLite diizinkan dan sedang dipakai.
3. Sebagai operator, saya ingin aplikasi gagal cepat saat start bila
   `UPLOAD_DIR` atau folder database tidak dapat ditulis, bukan gagal saat
   permintaan pertama.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| 1 | Menambah 3 test guard CLI dan 1 test direktori tidak dapat ditulis (`tests/test_cli.py:127,149,167`, `tests/test_runtime.py:55`) | `pytest -q tests/test_cli.py tests/test_runtime.py` | Checkpoint `b0681a1`: test CLI gagal karena `app.cli` belum punya `config`/`fallback_block_reason`/`fallback_warning`; test runtime gagal karena `ensure_data_dirs()` tidak melempar `RuntimeError` | **26 passed** setelah implementasi |
| 2 | `_cmd_create_admin` memvalidasi runtime config, menolak fallback diblokir, dan mencetak peringatan fallback sebelum prompt kata sandi (`app/cli.py:86-96`) | `pytest -q tests/test_cli.py tests/test_runtime.py` | Sama seperti di atas | **26 passed** |
| 3 | `_ensure_directory_writable()` membuat direktori dan mencoba menulis berkas sementara; `ensure_data_dirs()` memakainya untuk `UPLOAD_DIR` dan parent DB SQLite (`app/db.py:251-275`) | `pytest -q tests/test_cli.py tests/test_runtime.py` | Sama seperti di atas | **26 passed** |
| 4 | Verifikasi penuh SQLite, PostgreSQL, E2E, lint, format, audit dependensi, dan smoke test produksi | Lihat bagian Coverage | — | Semua lulus (lihat di bawah) |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | `create-admin` menolak config runtime tidak valid dengan pesan `Konfigurasi tidak valid`, memakai `REQUESTED_DATABASE_URL`, tidak meminta kata sandi, dan tidak membuat user | `tests/test_cli.py:127` `test_create_admin_refuses_invalid_runtime_config` | unit | PASS | pytest target |
| 2 | `create-admin` menolak fallback database yang diblokir, tidak meminta kata sandi, dan tidak membuat user | `tests/test_cli.py:149` `test_create_admin_refuses_blocked_database_fallback` | unit | PASS | pytest target |
| 3 | `create-admin` tetap membuat admin dan mencetak peringatan ke stderr bila fallback SQLite diizinkan | `tests/test_cli.py:167` `test_create_admin_warns_when_database_fallback_is_allowed` | unit | PASS | pytest target |
| 4 | `ensure_data_dirs()` melempar `RuntimeError` dengan pesan `tidak dapat ditulis` saat direktori unggahan tidak dapat ditulis | `tests/test_runtime.py:55` `test_ensure_data_dirs_reports_unwritable_directory` | unit | PASS | pytest target |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing tests -p no:cacheprovider`
  -> **334 passed, 8 skipped, 2 deselected**, coverage **100%** (2609 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  -> **342 passed, 2 deselected** (PostgreSQL 16.9 port 5433).
- `D:\Work\virtual\Scripts\python.exe -m pytest -q -m e2e tests/e2e`
  -> **2 passed**.
- `ruff check .` -> bersih; `ruff format --check .` -> 51 file terformat.
- Smoke test `APP_ENV=production` dengan SQLite sementara: `/health` 200,
  header HSTS/CSP/X-Frame-Options/Referrer-Policy/Permissions-Policy terkirim,
  `/admin` dan `/internal` 303 ke `/masuk`, log seed menyatakan data contoh
  tidak dibuat.
- Batasan yang disengaja: probe direktori hanya memeriksa direktori yang
  dikonfigurasi (`UPLOAD_DIR` dan parent DB SQLite); untuk PostgreSQL,
  keterjangkauan database tetap diperiksa oleh startup/fallback guard yang
  sudah ada.
