# Laporan Bukti TDD — Verifikasi Integritas Backup

Tanggal: 2026-12-31
Baseline: `a75a09b`
Tindak lanjut: gap verifikasi integritas backup setelah retensi backup
(`docs/tdd/backup-retention.tdd.md`) dan perintah cleanup
(`docs/tdd/cleanup-cli.tdd.md`).

## Sumber rencana

Menambahkan checksum SHA-256 pada manifest backup, perintah
`python -m app.backup verify <backup-dir>`, dan pemeriksaan integritas sebelum
`restore` menimpa data target. Sebelumnya `restore` tidak mendeteksi berkas
database/folder unggahan yang berubah atau hilang, dan diam-diam melewati
folder unggahan bila `manifest.json` mengklaim `uploads_included: true` tetapi
foldernya tidak ada.

## User journeys

1. Sebagai operator, saya ingin backup mencatat checksum database dan folder
   unggahan tanpa membocorkan nama berkas foto di manifest.
2. Sebagai operator, saya ingin memeriksa integritas backup kapan saja lewat
   `python -m app.backup verify <backup-dir>` sebelum memakainya.
3. Sebagai operator, saya ingin `restore` menolak backup yang rusak atau tidak
   lengkap **sebelum** menimpa database/folder unggahan target.
4. Sebagai operator, saya ingin backup lama yang manifestnya belum memiliki
   checksum tetap dapat diverifikasi dan dipulihkan.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| 1 | Menambah 7 test di `tests/test_backup.py`: checksum manifest tanpa nama foto, kompatibilitas manifest lama, penolakan database/uploads berubah, penolakan folder unggahan hilang dan jenis database asing, restore tidak menimpa target saat backup rusak, serta CLI `verify` | `pytest tests/test_backup.py -q -p no:cacheprovider` | **7 failed, 23 passed**: `verify` belum ada (`AttributeError`) dan argparse menolak pilihan `verify` (`invalid choice: 'verify'`) | **30 passed** setelah implementasi |
| 2 | Menambahkan `_sha256_file`, `_uploads_digest`, `_database_backup_name`, `_verify_backup`, `verify()`, checksum di manifest, panggilan verifikasi di `restore`, dan subperintah `verify` di `app/backup.py` | `pytest tests/test_backup.py -q --cov=app.backup --cov-report=term-missing -p no:cacheprovider` | Sama seperti di atas | **30 passed**, coverage `app/backup.py` **100%** (253 statement, 0 miss) |
| 3 | Memperbarui `README.md`, `docs/OPERATIONS.md` (perintah `verify`, catatan checksum dan kompatibilitas manifest lama, checklist go-live), dan risiko sisa `docs/audit/2026-12-31-production-readiness.md` | Review dokumen | — | Dokumentasi sesuai perilaku kode |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Backup menulis `database_sha256` dan `uploads_sha256` (64 hex) dan tidak menulis nama berkas unggahan ke manifest; `verify` menerima backup baru | `tests/test_backup.py` `test_backup_manifest_includes_integrity_checksums_without_upload_names` | unit | PASS | pytest target |
| 2 | Manifest lama tanpa checksum tetap lolos `verify` selama berkas database ada | `tests/test_backup.py` `test_verify_accepts_legacy_manifest_without_checksums` | unit | PASS | pytest target |
| 3 | `verify` menolak isi folder unggahan atau berkas database yang berubah | `tests/test_backup.py` `test_verify_rejects_tampered_database_and_uploads` | unit | PASS | pytest target |
| 4 | `verify` menolak folder unggahan yang diklaim manifest tetapi hilang dan jenis database yang tidak dikenali | `tests/test_backup.py` `test_verify_rejects_missing_claimed_uploads_and_unknown_database` | unit | PASS | pytest target |
| 5 | `restore --force` menolak backup dengan checksum database salah dan tidak mengubah database/folder unggahan target | `tests/test_backup.py` `test_restore_rejects_corrupt_backup_before_overwriting_target` | unit | PASS | pytest target |
| 6 | `restore --force` menolak backup yang mengklaim menyertakan unggahan tetapi foldernya hilang, tanpa menimpa database target | `tests/test_backup.py` `test_restore_rejects_backup_with_missing_upload_directory` | unit | PASS | pytest target |
| 7 | CLI `verify` keluar 0 dengan pesan `Backup valid:` untuk backup utuh dan keluar 1 dengan `Kesalahan:` untuk backup rusak | `tests/test_backup.py` `test_main_verify_cli_reports_valid_and_corrupt_backups` | unit/CLI | PASS | pytest target |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing -p no:cacheprovider tests`
  -> **387 passed, 8 skipped, 2 deselected**, coverage **100%** (3043 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  -> **395 passed, 2 deselected** (PostgreSQL 16.9 port 5433).
- `D:\Work\virtual\Scripts\python.exe -m pytest -q -m e2e tests/e2e -p no:cacheprovider`
  -> **2 passed**.
- `ruff check .` bersih; `ruff format --check .` -> 62 file terformat.
- Gap yang disengaja:
  - Manifest format 1 lama tanpa checksum awalnya hanya diverifikasi keberadaan
    berkasnya; pemeriksaan struktural (integritas SQLite / `pg_restore --list`)
    ditambahkan kemudian di `docs/tdd/legacy-backup-verification.tdd.md`.
  - Checksum melindungi dari kerusakan/perubahan berkas, bukan dari manifest
    yang sengaja dipalsukan bersama berkasnya; lindungi folder backup dengan
    izin akses yang sesuai.
  - Enkripsi backup, salinan ke penyimpanan luar, dan restore atomik database +
    unggahan tetap di luar lingkup.
