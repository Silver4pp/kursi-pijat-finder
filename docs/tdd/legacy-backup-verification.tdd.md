# Laporan Bukti TDD — Pemeriksaan Struktural Backup Manifest Lama

Tanggal: 2027-01-03
Baseline: `0afc818`
Tindak lanjut: item terakhir backlog go-live — manifest lama tanpa checksum
hanya diperiksa keberadaan berkasnya
(`docs/tdd/backup-integrity.tdd.md`).

## Sumber rencana

Memperkuat `python -m app.backup verify` dan `restore` untuk backup lama yang
`manifest.json`-nya belum mencatat `database_sha256`/`uploads_sha256`. Karena
tidak ada nilai pembanding untuk verifikasi checksum, isi backup lama kini
diperiksa secara struktural sebelum diterima: snapshot SQLite dibuka read-only
dan diuji dengan `PRAGMA integrity_check`, sedangkan dump PostgreSQL diuji
dengan `pg_restore --list`. Backup baru tetap memakai pemeriksaan checksum
SHA-256 penuh.

## User journeys

1. Sebagai operator, saya ingin backup lama tanpa checksum tetap dapat
   diverifikasi dan dipulihkan selama berkas basis datanya benar-benar utuh.
2. Sebagai operator, saya ingin `verify` dan `restore` menolak snapshot SQLite
   lama yang rusak atau bukan database sebelum menimpa data target.
3. Sebagai operator, saya ingin dump PostgreSQL lama ditolak bila arsipnya
   tidak dapat dibaca oleh `pg_restore`.
4. Sebagai operator, saya ingin backup baru tetap menjalankan pemeriksaan
   checksum SHA-256 yang sudah ada tanpa memanggil alat eksternal.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| 1 | Memperbarui `test_verify_accepts_legacy_manifest_without_checksums` memakai SQLite valid dan menambah 3 test di `tests/test_backup.py`: penolakan SQLite lama yang bukan database oleh `verify` dan `restore` tanpa menimpa target, penolakan SQLite lama yang gagal `PRAGMA integrity_check`, serta pemeriksaan dump PostgreSQL lama lewat `pg_restore --list` (sukses dan gagal) | `pytest -q tests/test_backup.py -p no:cacheprovider` | Run awal: **3 failed, 36 passed** — `verify` dan `restore` tidak melempar `BackupError` untuk SQLite rusak, dan `pg_restore --list` belum dipanggil (`calls == []`) | **39 passed** setelah implementasi |
| 2 | Menambah `_verify_legacy_database` di `app/backup.py` (SQLite read-only `PRAGMA integrity_check`; PostgreSQL `pg_restore --list`) dan memanggilnya dari `_verify_backup` hanya saat `database_sha256` tidak ada di manifest | `pytest -q tests/test_backup.py` dan full pytest | Sama seperti di atas | **39 passed**; full suite SQLite dan PostgreSQL hijau |
| 3 | Memperbarui `README.md`, `docs/OPERATIONS.md`, `docs/audit/2026-12-31-production-readiness.md`, catatan gap di `docs/tdd/backup-integrity.tdd.md`, dan menulis laporan ini | Review dokumen + diff | — | Dokumentasi sesuai perilaku kode |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Manifest lama tanpa checksum dengan snapshot SQLite valid diterima `verify` | `tests/test_backup.py` `test_verify_accepts_legacy_manifest_without_checksums` | unit | PASS | pytest target |
| 2 | Snapshot SQLite lama yang bukan database ditolak `verify` dan `restore --force`, dan database target tidak berubah | `tests/test_backup.py` `test_verify_and_restore_reject_legacy_sqlite_backup_that_is_not_a_database` | unit/integrasi | PASS | pytest target |
| 3 | Snapshot SQLite lama yang dapat dibuka tetapi gagal `PRAGMA integrity_check` ditolak `verify` | `tests/test_backup.py` `test_verify_rejects_legacy_sqlite_backup_failing_integrity_check` | unit | PASS | pytest target |
| 4 | Dump PostgreSQL lama diperiksa dengan `pg_restore --list`; kegagalan alat dilaporkan sebagai `BackupError` | `tests/test_backup.py` `test_verify_checks_legacy_postgres_backup_with_pg_restore_list` | unit | PASS | pytest target |
| 5 | Backup baru tetap diverifikasi dengan checksum SHA-256 dan menolak berkas yang diubah/hilang | `tests/test_backup.py` `test_verify_rejects_tampered_database_and_uploads`, `test_verify_rejects_missing_claimed_uploads_and_unknown_database` | unit | PASS | full pytest |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest --cov=app --cov-report=term-missing -p no:cacheprovider tests`
  -> **409 passed, 10 skipped, 2 deselected** in 48.55s, coverage **100%** (3370 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  -> **419 passed, 2 deselected** in 62.20s (PostgreSQL 16.9 port 5433).
- `D:\Work\virtual\Scripts\python.exe -m pytest -q -m e2e tests/e2e -p no:cacheprovider`
  -> **2 passed** in 18.83s.
- `ruff check .` -> All checks passed; `ruff format --check .` -> 68 files already formatted.
- Gap yang disengaja:
  - Folder unggahan pada manifest lama tanpa `uploads_sha256` tetap hanya
    diperiksa keberadaannya karena tidak ada nilai pembanding; checksum penuh
    hanya tersedia untuk backup yang dibuat versi ini.
  - Pemeriksaan dump PostgreSQL lama membutuhkan `pg_restore` di `PATH`;
    `pg_restore --list` memeriksa keterbacaan arsip dan daftar isinya, bukan
    seluruh blok data seperti checksum SHA-256 pada backup baru.
  - Pemeriksaan checksum/struktural melindungi dari kerusakan atau perubahan
    berkas, bukan dari manifest yang sengaja dipalsukan bersama berkasnya;
    lindungi folder backup dengan izin akses yang sesuai.

## Merge evidence

Perubahan test di-commit pada `5bf571c`, implementasi pada `37c88af`, dan
dokumentasi/laporan TDD ini di-commit terpisah setelahnya pada branch
`silver4sh-dev`.
