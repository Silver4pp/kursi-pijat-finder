# Laporan Bukti TDD — Restore Atomik Database + Unggahan

Tanggal: 2027-01-01
Baseline: `e4aeceb`
Tindak lanjut: gap restore atomik setelah verifikasi integritas backup
(`docs/tdd/backup-integrity.tdd.md`).

## Sumber rencana

Menjadikan `restore` tidak merusak data target ketika penyalinan atau penukaran
berkas gagal di tengah jalan. Sebelumnya `restore` menghapus folder unggahan
target lalu menyalin ulang, dan mengganti database lebih dulu; kegagalan di
tengah proses meninggalkan target dalam keadaan separuh terpulihkan.

## User journeys

1. Sebagai operator, saya ingin folder unggahan backup disalin ke folder
   sementara lebih dulu sehingga folder target tetap utuh bila penyalinan gagal.
2. Sebagai operator, saya ingin database SQLite lama dikembalikan bila penukaran
   folder unggahan atau penggantian database gagal.
3. Sebagai operator, saya ingin sisa berkas sementara/berkas lama
   (`*.restore-tmp`, `*.restore-old`) dibersihkan setelah restore sukses.
4. Sebagai operator, saya ingin restore tetap berhasil saat folder unggahan
   target belum ada, dan kegagalan `pg_restore` tidak meninggalkan staging.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| 1 | Menambah 6 test di `tests/test_backup.py`: pembersihan artefak staging/old, restore saat target unggahan hilang, kegagalan PostgreSQL membersihkan staging, kegagalan salin unggahan tidak menyentuh target, rollback SQLite saat penukaran unggahan gagal, rollback SQLite saat penggantian database gagal | `pytest tests/test_backup.py -q -p no:cacheprovider` | Test ditulis sebelum implementasi; keluaran RED tidak tersimpan di log sesi | **36 passed** setelah implementasi |
| 2 | Menambahkan `_remove_dir`, `_restore_sqlite`, `_rollback_sqlite`, `_finalize_sqlite`, `_stage_uploads`, `_commit_uploads`, dan alur `restore()` bertahap dengan rollback di `app/backup.py` | `pytest tests/test_backup.py -q --cov=app.backup --cov-report=term-missing -p no:cacheprovider` | Sama seperti di atas | **36 passed**, coverage `app/backup.py` **100%** (309 statement, 0 miss) |
| 3 | Memperbarui `README.md`, `docs/OPERATIONS.md` (catatan staging/rollback dan limitasi PostgreSQL), dan tautan laporan di `docs/audit/2026-12-31-production-readiness.md` | Review dokumen | — | Dokumentasi sesuai perilaku kode |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Restore sukses membersihkan `*.restore-tmp` dan `*.restore-old` lama pada database maupun folder unggahan | `tests/test_backup.py` `test_restore_removes_stale_staging_and_old_artifacts_after_swap` | unit | PASS | pytest target |
| 2 | Restore memulihkan unggahan ketika folder target belum ada, tanpa meninggalkan staging | `tests/test_backup.py` `test_restore_restores_uploads_when_target_directory_is_missing` | unit | PASS | pytest target |
| 3 | Kegagalan `pg_restore` tidak mengubah folder unggahan target dan membersihkan staging | `tests/test_backup.py` `test_restore_postgres_failure_cleans_staged_uploads` | unit | PASS | pytest target |
| 4 | Kegagalan penyalinan unggahan ke staging meninggalkan database dan folder unggahan target utuh | `tests/test_backup.py` `test_restore_upload_copy_failure_leaves_database_and_uploads_untouched` | unit | PASS | pytest target |
| 5 | Kegagalan penukaran folder unggahan mengembalikan database SQLite lama dan tidak meninggalkan artefak sementara | `tests/test_backup.py` `test_restore_rolls_back_sqlite_when_upload_swap_fails` | unit | PASS | pytest target |
| 6 | Kegagalan `os.replace` berkas database mengembalikan database SQLite lama dan folder unggahan tetap utuh | `tests/test_backup.py` `test_restore_rolls_back_sqlite_when_database_replace_fails` | unit | PASS | pytest target |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing -p no:cacheprovider tests`
  -> **393 passed, 8 skipped, 2 deselected**, coverage **100%** (3099 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  -> **401 passed, 2 deselected** in 71.02s (PostgreSQL 16.9 port 5433).
- `D:\Work\virtual\Scripts\python.exe -m pytest -q -m e2e tests/e2e -p no:cacheprovider`
  -> **2 passed** in 18.67s.
- `ruff check .` -> All checks passed; `ruff format --check .` -> 63 files already formatted.
- Gap yang disengaja:
  - Restore PostgreSQL belum atomik terhadap folder unggahan: `pg_restore`
    berjalan lebih dulu, jadi bila penukaran folder gagal database perlu
    dipulihkan ulang dari backup yang sama.
  - Proses tetap harus dihentikan sebelum restore; penukaran folder tidak
    atomik terhadap penulisan baru dari aplikasi.
  - Salinan database/unggahan tetap harus berada di filesystem yang sama agar
    `os.replace` atomik; ini sesuai layout default `DATABASE_URL` + `UPLOAD_DIR`.
