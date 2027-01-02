# Laporan Bukti TDD — Impor Data Massal CSV Admin

Tanggal: 2027-01-03
Baseline: `35f1307`
Tindak lanjut: backlog go-live — impor data massal CSV untuk mengganti data
contoh (`docs/audit/2026-12-31-production-readiness.md`).

## Sumber rencana

Menambahkan jalur impor data massal khusus admin lewat
`GET/POST /admin/import/spots` dengan format CSV mengikuti header ekspor admin
(21 kolom, urutan bebas) ditambah kolom opsional `venue_address` dan
`venue_opening_hours`. Impor divalidasi seluruhnya lebih dulu, dibatasi 2 MB
dan 1000 baris data, disimpan dalam satu transaksi atomik, melakukan upsert
idempoten untuk gedung/titik/penempatan, dan mencatat satu entri audit
`spots_csv_imported`.

## User journeys

1. Sebagai admin, saya ingin mengunggah CSV berformat sama dengan hasil ekspor
   untuk menambah atau memperbarui gedung, titik, dan penempatan sekaligus.
2. Sebagai admin, saya ingin mendapat daftar galat per nomor baris dan tahu
   tidak ada perubahan tersimpan bila satu baris saja tidak valid.
3. Sebagai admin, saya ingin mengunggah ulang berkas yang sama tanpa membuat
   data duplikat, sementara `effective_from` berbeda membuat penempatan baru.
4. Sebagai admin, saya ingin membuat gedung baru lewat kolom opsional
   `venue_address`/`venue_opening_hours`, sedangkan gedung lama dicocokkan
   berdasarkan nama dan kota tanpa datanya diubah.
5. Sebagai operator, saya ingin setiap impor sukses tercatat di audit log dan
   berkas raksasa atau rusak ditolak sebelum diproses.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| 1 | Menulis `tests/test_csv_import.py` untuk otorisasi admin/anon/user, CSRF, validasi header/encoding/ukuran/baris, galat bernomor baris, atomisitas, upsert idempoten, kecocokan titik berdasarkan nama, round-trip ekspor, dan rollback commit gagal | `pytest -q tests/test_csv_import.py -p no:cacheprovider` | Run awal: **7 failed** — route `/admin/import/spots` mengembalikan 404 dan `services.CsvImportError` belum ada | **8 passed** setelah implementasi |
| 2 | Menambah domain impor di `app/services.py`: `CsvImportError`, `CSV_IMPORT_COLUMNS`, `CSV_IMPORT_OPTIONAL_COLUMNS`, `MAX_CSV_IMPORT_BYTES`, `MAX_CSV_IMPORT_ROWS`, `_parse_import_csv`, `_import_venue`, `_import_spot`, `_import_placement`, `_import_row`, `import_spots_csv`; memindahkan `CITIES` ke services dan mengekstrak `_get_or_create_chair_type` | `pytest -q tests/test_csv_import.py` | Sama seperti di atas | **8 passed** |
| 3 | Menambah route `GET/POST /admin/import/spots` di `app/routes/admin.py`, template `app/templates/admin_import.html`, dan tautan impor di `app/templates/admin.html` | `pytest -q tests/test_csv_import.py` | Route belum ada (404) | **8 passed** |
| 4 | Verifikasi penuh SQLite, PostgreSQL, E2E, dan lint | full pytest + coverage, `scripts/pg_test.ps1`, pytest E2E, `ruff check .`, `ruff format --check .` | — | **406 passed, 10 skipped, 2 deselected**, coverage **100%** (3356 statement); PostgreSQL **416 passed, 2 deselected**; E2E **2 passed** |
| 5 | Memperbarui `README.md`, `docs/OPERATIONS.md`, `docs/audit/2026-12-31-production-readiness.md`, dan menulis laporan ini | Review dokumen + diff | — | Dokumentasi sesuai perilaku kode |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Halaman dan POST impor menolak tamu dan pengguna biasa dengan redirect; halaman admin menautkan form impor; POST tanpa CSRF ditolak 403; POST tanpa berkas menampilkan galat | `tests/test_csv_import.py::test_admin_csv_import_page_requires_admin_and_csrf` | integration | PASS | pytest target |
| 2 | Impor membuat gedung, titik, dan penempatan baru lengkap dengan kode akses, metode pembayaran, koordinat koma desimal, tipe kursi ber-body-area, dan audit log | `tests/test_csv_import.py::test_admin_csv_import_creates_venue_spot_and_placement` | integration | PASS | pytest target |
| 3 | Impor ulang memperbarui titik dan penempatan yang cocok; impor identik menghasilkan hitungan tetap; `effective_from` berbeda menambah penempatan baru | `tests/test_csv_import.py::test_admin_csv_import_updates_existing_rows_and_is_idempotent` | integration | PASS | pytest target |
| 4 | Titik tanpa `spot_slug` dicocokkan berdasarkan nama dan `effective_from` kosong memakai hari ini | `tests/test_csv_import.py::test_admin_csv_import_updates_spot_matched_by_name_without_slug` | integration | PASS | pytest target |
| 5 | Berkas non-UTF-8, kosong, tanpa baris data, header kurang/asing/duplikat, jumlah kolom tidak cocok, terlalu besar, dan melebihi batas baris ditolak tanpa menyimpan data; kegagalan baris kedua membatalkan baris pertama | `tests/test_csv_import.py::test_admin_csv_import_rejects_bad_files_without_changes` | integration | PASS | pytest target |
| 6 | Nilai tidak valid per baris (kategori/kota/koordinat, alamat gedung baru, panjang teks, status keberadaan, kelompok akses, tipe tanpa merek, bilangan bulat, jenis biaya, pembayaran, tanggal) menghasilkan galat spesifik dan nomor baris | `tests/test_csv_import.py::test_admin_csv_import_rejects_invalid_row_values` | unit/integration | PASS | pytest target |
| 7 | CSV hasil `GET /admin/export/spots.csv` untuk satu gedung dapat diimpor ulang tanpa perubahan (round-trip) | `tests/test_csv_import.py::test_admin_csv_import_round_trips_admin_export` | integration | PASS | pytest target |
| 8 | Kegagalan commit basis data di-rollback dan pengguna menerima pesan bahwa tidak ada perubahan tersimpan | `tests/test_csv_import.py::test_admin_csv_import_rolls_back_when_commit_fails` | integration | PASS | pytest target |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest --cov=app --cov-report=term-missing -p no:cacheprovider tests`
  -> **406 passed, 10 skipped, 2 deselected** in 64.20s, coverage **100%** (3356 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  -> **416 passed, 2 deselected** in 71.81s (PostgreSQL 16.9 port 5433); termasuk seluruh test impor CSV.
- `D:\Work\virtual\Scripts\python.exe -m pytest -q -m e2e tests/e2e -p no:cacheprovider`
  -> **2 passed** in 16.18s.
- `ruff check .` -> All checks passed; `ruff format --check .` -> 66 files already formatted.
- Gap yang disengaja:
  - Impor hanya membuat/memperbarui gedung terbit, titik terbit, dan penempatan
    terbit; tidak mendukung unggah foto, penutupan `effective_to`, perubahan
    status dukungan area tubuh, atau pengubahan data gedung yang sudah ada.
  - Gedung lama dicocokkan berdasarkan nama dan kota; bila ada lebih dari satu
    gedung dengan nama dan kota sama, yang pertama dipilih. Gedung baru wajib
    mengisi `venue_address`.
  - Penempatan dicocokkan berdasarkan titik, merk, tipe kursi, operator, dan
    `effective_from`; impor tidak menghapus penempatan yang tidak ada di berkas.
  - Nomor baris pada pesan galat dihitung dari baris CSV tidak kosong (baris
    kosong dilewati).

## Merge evidence

Perubahan test di-commit pada `0306d62`, implementasi pada `adf5f20`, dan
dokumentasi/laporan TDD ini di-commit terpisah setelahnya pada branch
`silver4sh-dev`.
