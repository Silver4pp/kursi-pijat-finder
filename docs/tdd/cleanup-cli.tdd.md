# Laporan Bukti TDD — Perintah CLI `cleanup`

Tanggal: 2026-12-31
Baseline: `6e3dce6`
Tindak lanjut: catatan operasional di `docs/OPERATIONS.md` bahwa
pembersihan hanya berjalan saat lifespan startup dan tidak dapat dipicu untuk
penjadwal eksternal.

## Sumber rencana

Menambahkan subperintah `python -m app.cli cleanup` yang menjalankan
pembersihan yang sama dengan startup server (sesi kedaluwarsa, subjek anonim
tanpa rating yang idle lebih dari 365 hari, dan foto usulan kedaluwarsa) tanpa
menambah penjadwal latar belakang atau cron internal ke aplikasi.

## User journeys

1. Sebagai operator, saya ingin memicu pembersihan data kedaluwarsa satu kali
   lewat CLI dengan environment yang sama dengan server, agar bisa
   menjadwalkannya lewat cron, systemd timer, atau Task Scheduler.
2. Sebagai operator, saya ingin `cleanup` menolak berjalan bila konfigurasi
   runtime tidak valid atau fallback database diblokir, sama seperti
   `create-admin`, sehingga pembersihan tidak dijalankan pada basis data yang
   salah.
3. Sebagai operator, saya ingin melihat jumlah sesi/subjek anonim dan foto
   usulan yang dihapus.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| 1 | Menambah test di `tests/test_cli.py` untuk `cleanup`: urutan persiapan + pembersihan dan laporan jumlah, penolakan config tidak valid, penolakan fallback database diblokir | `pytest tests/test_cli.py -q -p no:cacheprovider` | Gagal: argparse menolak pilihan `cleanup` (`invalid choice: 'cleanup' (choose from 'create-admin')`) | **23 passed** setelah implementasi |
| 2 | Menambahkan `_check_runtime()`, `_cmd_cleanup()`, dan subperintah `cleanup` di `app/cli.py`; `create-admin` memakai guard runtime yang sama | `pytest tests/test_cli.py -q --cov=app.cli --cov-report=term-missing -p no:cacheprovider` | Sama seperti di atas | **23 passed**, coverage `app/cli.py` **100%** (92 statement, 0 miss) |
| 3 | Memperbarui `README.md`, `docs/OPERATIONS.md` (perintah `cleanup`, catatan penjadwalan eksternal, checklist go-live), dan risiko sisa `docs/audit/2026-12-31-production-readiness.md` | Review dokumen | — | Dokumentasi sesuai perilaku kode |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | `cleanup` menyiapkan direktori, skema, dan migrasi, memanggil kedua fungsi purge dengan TTL dari config, lalu melaporkan jumlah yang dihapus | `tests/test_cli.py` `test_cleanup_runs_purges_and_reports_counts` | unit/CLI | PASS | pytest target |
| 2 | `cleanup` menolak konfigurasi runtime tidak valid dan tidak menyentuh database | `tests/test_cli.py` `test_cleanup_refuses_invalid_runtime_config` | unit/CLI | PASS | pytest target |
| 3 | `cleanup` menolak saat fallback database eksternal diblokir dan tidak menyentuh database | `tests/test_cli.py` `test_cleanup_refuses_blocked_database_fallback` | unit/CLI | PASS | pytest target |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing -p no:cacheprovider tests`
  -> **380 passed, 8 skipped, 2 deselected**, coverage **100%** (3000 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  -> **388 passed, 2 deselected** (PostgreSQL 16.9 port 5433).
- `D:\Work\virtual\Scripts\python.exe -m pytest -q -m e2e tests/e2e -p no:cacheprovider`
  -> **2 passed**.
- `ruff check .` bersih; `ruff format --check .` -> 61 file terformat.
- Gap yang disengaja:
  - Aplikasi tidak memiliki cron/penjadwal latar belakang; operator harus
    menjadwalkan `python -m app.cli cleanup` dan
    `python -m app.backup prune` di luar aplikasi.
  - `cleanup` menjalankan `create_all`/migrasi yang sama dengan startup;
    tidak ada mode khusus untuk database yang sedang melayani trafik.
