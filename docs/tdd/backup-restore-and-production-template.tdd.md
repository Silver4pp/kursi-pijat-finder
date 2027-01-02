# Laporan Bukti TDD — Backup/Restore Operator dan Template Environment Produksi

Tanggal: 2026-12-31
Baseline: `784ab43`
Tindak lanjut: bagian go-live pada `docs/audit/2026-12-31-production-readiness.md`

## Sumber rencana

Tindak lanjut yang dipilih pengguna setelah daftar backlog go-live:

1. Menyediakan template environment produksi yang daftar variabelnya sinkron
   dengan `.env.example` dan lolos validasi runtime setelah `FLASH_SECRET` diisi.
2. Menyediakan perintah backup/restore operator untuk SQLite/PostgreSQL beserta
   folder unggahan, dengan guard agar tidak menimpa data tanpa `--force` dan
   tidak membocorkan kredensial ke output atau argumen perintah.

## User journeys

1. Sebagai operator, saya ingin menyalin template environment produksi dan
   langsung tahu variabel mana yang wajib diisi, sehingga aplikasi tidak gagal
   start karena konfigurasi terlewat.
2. Sebagai operator, saya ingin membuat backup konsisten basis data dan foto
   unggahan dengan satu perintah, lalu memulihkannya dengan aman.
3. Sebagai operator, saya ingin perintah restore menolak menimpa data yang ada
   tanpa `--force` dan menolak backup yang rusak atau salah jenis database.
4. Sebagai operator, saya ingin pesan galat tidak memuat URL database atau kata
   sandi.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| 1 | Menambah `tests/test_backup.py` untuk backup/restore SQLite + uploads, parsing URL PostgreSQL, pemanggilan `pg_dump`/`pg_restore` tanpa kredensial di argumen, manifest, `--force`, dan CLI | `pytest -q tests/test_backup.py tests/test_deploy_template.py` | Collection gagal: `ImportError: cannot import name 'backup' from 'app'` | **19 passed** setelah implementasi dan penambahan test cabang |
| 2 | Menambah `tests/test_deploy_template.py` yang membandingkan kunci `.env.production.example` dengan `.env.example` dan memvalidasi lewat `app.config.validate_runtime_config` | sama seperti di atas | Template belum ada saat test ditulis (run awal terhenti oleh collection `test_backup.py`) | **19 passed** gabungan |
| 3 | Membuat `.env.production.example` dan mengecualikannya dari aturan `.gitignore` | `pytest -q tests/test_deploy_template.py` | Sama seperti di atas | **2 passed** |
| 4 | Implementasi `app/backup.py`: snapshot SQLite via API backup, `pg_dump --format=custom`, salin `UPLOAD_DIR`, manifest JSON, restore SQLite dengan pembersihan `-wal`/`-shm`, restore PostgreSQL via `pg_restore --clean --if-exists --exit-on-error`, kredensial lewat env `PG*`, guard output backup di dalam `UPLOAD_DIR` | `pytest -q tests/test_backup.py tests/test_deploy_template.py --cov=app.backup --cov-report=term-missing` | Sama seperti di atas | **19 passed**, coverage `app/backup.py` **100%** (184 statement, 0 miss) |
| 5 | Memperbarui `README.md` dan `docs/OPERATIONS.md` dengan perintah backup/restore dan template produksi | Review dokumen | — | Dokumentasi sesuai perilaku kode |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Backup SQLite + uploads menghasilkan snapshot dan manifest tanpa path/kredensial sensitif; restore menolak tanpa `--force`, lalu memulihkan data dan menghapus unggahan baru serta `-wal`/`-shm` lama dengan `--force` | `tests/test_backup.py` `test_sqlite_backup_and_restore_roundtrip_with_uploads` | integration | PASS | pytest target |
| 2 | Backup tanpa folder unggahan tidak membuat folder `uploads` di backup dan mencatat `uploads_included=false` | `tests/test_backup.py` `test_backup_includes_no_uploads_directory_when_missing` | unit | PASS | pytest target |
| 3 | Kegagalan backup SQLite menghapus direktori backup parsial dan tidak mencetak `DATABASE_URL` | `tests/test_backup.py` `test_backup_removes_partial_directory_and_never_prints_database_url` | unit | PASS | pytest target |
| 4 | Nilai bawaan `DATABASE_URL` dan `UPLOAD_DIR` dibaca dari environment | `tests/test_backup.py` `test_database_url_and_upload_dir_defaults` | unit | PASS | pytest target |
| 5 | SQLite in-memory dan skema database tak dikenal ditolak | `tests/test_backup.py` `test_backup_rejects_memory_sqlite_and_unknown_schemes` | unit | PASS | pytest target |
| 6 | URL PostgreSQL dipetakan ke `PG*`, password di-decode, `sslmode` diteruskan, host/nama database wajib ada | `tests/test_backup.py` `test_postgres_url_parsing_maps_credentials_to_libpq_env_and_hides_password` | unit | PASS | pytest target |
| 7 | `pg_dump`/`pg_restore` dipanggil tanpa URL atau password di argumen; restore PostgreSQL menolak tanpa `--force` | `tests/test_backup.py` `test_postgres_backup_and_restore_use_tools_without_url_in_argv` | unit (subprocess dimock) | PASS | pytest target |
| 8 | Alat PostgreSQL yang hilang atau gagal dilaporkan sebagai `BackupError` tanpa crash | `tests/test_backup.py` `test_tool_failures_are_reported_without_crashing` | unit | PASS | pytest target |
| 9 | Manifest rusak, format tak dikenal, jenis database berbeda, atau berkas database hilang ditolak saat restore | `tests/test_backup.py` `test_restore_rejects_mismatched_backup_and_bad_manifest` | unit | PASS | pytest target |
| 10 | CLI `main` mengembalikan kode 0 untuk backup/restore sukses dan 1 untuk galat | `tests/test_backup.py` `test_main_cli_reports_backup_restore_and_errors` | integration | PASS | pytest target |
| 11 | Bentuk URL SQLite/PostgreSQL yang tidak didukung ditolak | `tests/test_backup.py` `test_url_parsers_reject_unsupported_forms` | unit | PASS | pytest target |
| 12 | Berkas SQLite rusak dibungkus sebagai `BackupError` dan backup parsial dibersihkan | `tests/test_backup.py` `test_corrupt_sqlite_file_is_reported_and_partial_backup_removed` | unit | PASS | pytest target |
| 13 | Backup menolak direktori tujuan yang sudah ada | `tests/test_backup.py` `test_backup_refuses_a_destination_that_already_exists` | unit | PASS | pytest target |
| 14 | Kegagalan `os.replace` saat restore membersihkan berkas sementara dan melaporkan galat | `tests/test_backup.py` `test_restore_cleans_temp_file_and_reports_replace_failure` | unit | PASS | pytest target |
| 15 | Backup menolak folder output di dalam `UPLOAD_DIR` (mencegah salinan rekursif) | `tests/test_backup.py` `test_backup_refuses_output_directory_inside_uploads` | unit | PASS | pytest target |
| 16 | `python -m app.backup` keluar dengan status 0 | `tests/test_backup.py` `test_backup_module_entrypoint_exits_with_status` | unit | PASS | pytest target |
| 17 | `.env.production.example` memuat kunci yang sama dengan `.env.example` dan nilai aman produksi | `tests/test_deploy_template.py` `test_production_template_lists_every_documented_variable_and_safe_values` | unit | PASS | pytest target |
| 18 | Konfigurasi template produksi hanya gagal karena `FLASH_SECRET` kosong, lalu lolos setelah diisi | `tests/test_deploy_template.py` `test_production_template_passes_validation_once_secret_is_filled` | integration | PASS | pytest target |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing -p no:cacheprovider tests`
  -> **353 passed, 8 skipped, 2 deselected**, coverage **100%** (2793 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  -> **361 passed, 2 deselected** (PostgreSQL 16.9 port 5433).
- `D:\Work\virtual\Scripts\python.exe -m pytest -q -m e2e tests/e2e -p no:cacheprovider`
  -> **2 passed**.
- `ruff check .` bersih; `ruff format --check .` -> 56 file terformat.
- Gap yang disengaja:
  - Pemanggilan `pg_dump`/`pg_restore` awalnya diuji dengan mock; round-trip
    nyata terhadap PostgreSQL 16.9 kini ditambahkan di
    `tests/test_postgres.py::test_backup_verify_and_restore_roundtrip_on_postgres`
    (commit `2668956` dan perbaikan `--dbname` pada `pg_restore` di `b705704`).
    Uji backup/restore pada server target tetap item checklist go-live.
  - Restore tidak atomik antara basis data dan folder unggahan; operator harus
    menghentikan aplikasi sebelum restore (didokumentasikan di
    `docs/OPERATIONS.md`).
  - Belum ada enkripsi backup atau unggah otomatis ke penyimpanan luar;
    operator mengatur itu di luar aplikasi (retensi sudah tersedia lewat
    `python -m app.backup prune`).

## Tindak lanjut: uji round-trip PostgreSQL nyata

Tanggal: 2027-01-03. Baseline: `de521e7`.

- Test `tests/test_postgres.py::test_backup_verify_and_restore_roundtrip_on_postgres`
  menjalankan backup, verifikasi manifest/checksum, penolakan restore tanpa
  `--force`, restore dengan `--force`, verifikasi manifest lama lewat
  `pg_restore --list`, dan penolakan dump korup terhadap PostgreSQL sungguhan.
  Test di-skip bila `pg_dump`/`pg_restore` tidak ada di `PATH`; job CI
  `postgres` di-pin ke `ubuntu-24.04` dan memasang `postgresql-client-16`
  agar sesuai dengan service `postgres:16` (`ubuntu-latest`/26.04 tidak lagi
  menyediakan paket tersebut); `scripts/pg_test.ps1` menambahkan direktori
  alat PostgreSQL portable ke `PATH`.
- RED: setelah `--dbname` pada `pg_restore` di-revert, test gagal dengan
  `pg_restore: error: one of -d/--dbname and -f/--file must be specified`
  meski `PGDATABASE` ada di environment. Implementasi `app/backup.py` kini
  meneruskan `--dbname pg_env["PGDATABASE"]` sebelum path dump (tanpa URL atau
  kata sandi di argumen); `tests/test_backup.py` mengunci argumen tersebut.
- GREEN: test PostgreSQL targeted **1 passed**; suite PostgreSQL penuh
  **423 passed, 2 deselected** (PostgreSQL 16.9 port 5433);
  `pip_audit -r requirements.txt -r requirements-dev.txt --strict` ->
  `No known vulnerabilities found` setelah Pillow 13.1.0.
