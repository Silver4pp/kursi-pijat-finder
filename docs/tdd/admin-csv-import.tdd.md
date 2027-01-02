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
    terbit; tidak mendukung unggah foto atau perubahan status dukungan area
    tubuh.
  - Gedung lama dicocokkan berdasarkan nama dan kota; bila ada lebih dari satu
    gedung dengan nama dan kota sama, yang pertama dipilih. Gedung baru wajib
    mengisi `venue_address`; alamat kosong pada gedung lama mempertahankan
    alamat lama.
  - Penempatan dicocokkan berdasarkan titik, merk, tipe kursi, operator, dan
    `effective_from`; impor tidak menghapus penempatan yang tidak ada di berkas
    kecuali barisnya memakai `delete_placement=ya`.
  - Nomor baris pada pesan galat dihitung dari baris CSV tidak kosong (baris
    kosong dilewati).

## Merge evidence

Perubahan test di-commit pada `0306d62`, implementasi pada `adf5f20`, dan
dokumentasi/laporan TDD ini di-commit terpisah setelahnya pada branch
`silver4sh-dev`.

## Tindak lanjut: pembaruan gedung, `effective_to`, dan penghapusan penempatan

Tanggal: 2027-01-03. Baseline: `b705704`. Test di-commit pada `1b86eb7`,
implementasi pada `dca4c7f`.

User journeys tambahan:

1. Sebagai admin, saya ingin impor massal memperbarui kategori, distrik, dan
   koordinat gedung lama, sementara `venue_address` dan `venue_opening_hours`
   hanya berubah bila kolom opsionalnya ada.
2. Sebagai admin, saya ingin mengatur atau mengosongkan `effective_to`
   penempatan lewat CSV tanpa menimpa nilai lama saat kolom itu tidak ada.
3. Sebagai admin, saya ingin menghapus penempatan yang keliru lewat
   `delete_placement=ya`, tetapi penempatan berriwayat ditolak dan harus
   ditutup dengan `effective_to`.

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| 1 | Menambah test pembaruan gedung lama, `effective_to` (atur/pertahankan/kosongkan), `delete_placement` (tolak berriwayat, hapus tanpa riwayat), validasi baris baru, dan hitungan pesan route | `pytest -q tests/test_csv_import.py -p no:cacheprovider` | **5 failed, 6 passed**: kolom `effective_to`/`delete_placement` ditolak, gedung lama tidak diperbarui, pesan route belum memuat `gedung diperbarui`/`penempatan dihapus` | **11 passed** setelah implementasi |
| 2 | Memperluas `_import_venue` dan `_import_placement` di `app/services.py`, menambah hitungan `venues_updated`/`placements_deleted`, memperbarui pesan route `app/routes/admin.py`, dan teks `app/templates/admin_import.html` | full pytest + coverage, `scripts/pg_test.ps1`, E2E | Sama seperti di atas | **412 passed, 11 skipped, 2 deselected**, coverage **100%** (3404 statement); PostgreSQL **423 passed, 2 deselected**; E2E **2 passed** |
| 3 | Memperbarui `README.md`, `docs/OPERATIONS.md`, `docs/audit/2026-12-31-production-readiness.md`, dan laporan ini | Review dokumen + `ruff check .` + `ruff format --check .` | — | All checks passed; 68 files already formatted |

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 9 | Impor memperbarui gedung lama (kategori, distrik, koordinat, alamat/jam buka bila kolom opsional ada), mempertahankan nilai saat kolom opsional tidak ada, menghitung `gedung diperbarui` idempoten | `tests/test_csv_import.py::test_admin_csv_import_updates_existing_venue_and_preserves_missing_optional_columns` | integration | PASS | pytest target |
| 10 | `effective_to` dapat diisi, dipertahankan saat kolom tidak ada, diubah, dan dikosongkan tanpa menambah penempatan baru | `tests/test_csv_import.py::test_admin_csv_import_sets_and_clears_effective_to_without_dropping_when_column_absent` | integration | PASS | pytest target |
| 11 | `delete_placement=ya` menghapus penempatan tanpa riwayat, menolak penempatan berriwayat dengan arahan `effective_to`, dan validasi nilai/tanggal terpenuhi | `tests/test_csv_import.py::test_admin_csv_import_deletes_placement_without_history_and_rejects_historical_one`, `::test_admin_csv_import_rejects_invalid_row_values` | integration/unit | PASS | pytest target |
| 12 | Round-trip ekspor mempertahankan penempatan dan pesan ringkasan menampilkan seluruh hitungan termasuk dihapus | `tests/test_csv_import.py::test_admin_csv_import_round_trips_admin_export` | integration | PASS | pytest target |
