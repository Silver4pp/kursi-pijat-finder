# Laporan Bukti TDD — Retensi Backup

Tanggal: 2026-12-31
Baseline: `3a91c7b`
Tindak lanjut: gap retensi backup pada
`docs/tdd/backup-restore-and-production-template.tdd.md` bagian
"Coverage dan gap yang diketahui".

## Sumber rencana

Melanjutkan backlog go-live setelah template produksi, backup/restore, dan skrip
verifikasi pascadeploy selesai: menambahkan perintah operator
`python -m app.backup prune --keep N` untuk membersihkan backup lama tanpa
menyentuh folder atau berkas lain di direktori tujuan.

## User journeys

1. Sebagai operator, saya ingin menyimpan hanya N backup terbaru agar disk
   tidak penuh, tanpa risiko menghapus folder lain yang kebetulan berada di
   direktori backup.
2. Sebagai operator, saya ingin perintah menolak nilai `--keep` yang tidak
   masuk akal (0 atau negatif) sehingga tidak ada backup yang terhapus karena
   salah ketik.
3. Sebagai operator, saya ingin kegagalan penghapusan dilaporkan dengan jelas
   dan tidak diteruskan diam-diam.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| 1 | Menambah test `tests/test_backup.py` untuk `prune`: mempertahankan N terbaru, mengabaikan entri non-backup, menolak `keep < 1`, direktori kosong/tidak ada, kegagalan `rmtree`, dan CLI `prune` | `pytest tests/test_backup.py -q -p no:cacheprovider` | **6 failed, 17 passed**: `AttributeError: module 'app.backup' has no attribute 'prune'` dan argparse menolak pilihan `prune` | **23 passed** setelah implementasi |
| 2 | Implementasi `prune(output_dir, keep=...)` dan subperintah `prune [--output-dir] [--keep]` di `app/backup.py`; hanya folder `kpf-YYYYMMDD-HHMMSS` ber-`manifest.json` yang dihapus | `pytest tests/test_backup.py -q --cov=app.backup --cov-report=term-missing -p no:cacheprovider` | Sama seperti di atas | **23 passed**, coverage `app/backup.py` **100%** (210 statement, 0 miss) |
| 3 | Memperbarui `README.md`, `docs/OPERATIONS.md` (perintah `prune`, catatan keamanan, checklist go-live), dan risiko sisa `docs/audit/2026-12-31-production-readiness.md` | Review dokumen | — | Dokumentasi sesuai perilaku kode |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | `prune` menyimpan N backup terbaru, menghapus yang lebih lama, dan tidak menyentuh folder/berkas lain maupun folder `kpf-*` tanpa manifest | `tests/test_backup.py` `test_prune_keeps_newest_backups_and_ignores_unrelated_entries` | unit | PASS | pytest target |
| 2 | `prune` menolak `keep` 0 atau negatif tanpa menghapus backup | `tests/test_backup.py` `test_prune_rejects_non_positive_keep` (2 kasus) | unit | PASS | pytest target |
| 3 | `prune` mengembalikan daftar kosong bila direktori belum ada atau jumlah backup belum melebihi `keep` | `tests/test_backup.py` `test_prune_returns_empty_when_directory_missing_or_not_enough_backups` | unit | PASS | pytest target |
| 4 | Kegagalan `shutil.rmtree` dilaporkan sebagai `BackupError` dan backup lama tetap ada | `tests/test_backup.py` `test_prune_reports_removal_failure` | unit | PASS | pytest target |
| 5 | CLI `prune --keep 1` menghapus backup lama dan mencetak jumlahnya; `--keep 0` keluar dengan kode 1 dan pesan `Kesalahan:` | `tests/test_backup.py` `test_main_prune_cli_removes_old_backups_and_reports_errors` | unit/CLI | PASS | pytest target |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing -p no:cacheprovider tests`
  -> **377 passed, 8 skipped, 2 deselected**, coverage **100%** (2983 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  -> **385 passed, 2 deselected** (PostgreSQL 16.9 port 5433).
- `D:\Work\virtual\Scripts\python.exe -m pytest -q -m e2e tests/e2e -p no:cacheprovider`
  -> **2 passed**.
- `ruff check .` bersih; `ruff format --check .` -> 60 file terformat.
- Gap yang disengaja:
  - `prune` hanya menghapus folder bertanda waktu yang memiliki `manifest.json`;
    folder/berkas lain di direktori tujuan dibiarkan.
  - Penjadwalan `prune` (cron/Task Scheduler) tetap diatur operator.
  - Enkripsi backup dan unggah ke penyimpanan luar belum disediakan aplikasi.
