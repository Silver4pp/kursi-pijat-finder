# Kursi Pijat Finder

Aplikasi web untuk mencari lokasi kursi pijat di Jakarta. Pengguna dapat melihat gedung di peta, mencari titik kursi di dalamnya, memeriksa akses dan harga, serta memberi rating setelah menggunakan kursi.

**Data bawaan adalah data contoh, bukan data lokasi yang sudah diverifikasi.** Status “Masih Ada” menunjukkan hasil pemeriksaan terakhir, bukan apakah kursi sedang kosong.

## Fitur

- Pencarian berdasarkan lokasi atau merk, dengan filter akses dan pembayaran.
- Peta gedung dengan pengelompokan lokasi yang berdekatan, serta informasi lantai dan patokan setiap titik.
- Rating berdasarkan area pijat yang didukung oleh tipe kursi.
- Usulan data oleh petugas dan pemeriksaan oleh admin.
- Riwayat perubahan lokasi yang sudah disetujui.
- Saran pencarian muncul saat mengetik (mengambil dari `/api/v1/suggest`).
- Daftar hasil gedung dan antrean admin ditampilkan per halaman (10 item per halaman).
- Admin dapat mengubah data gedung dari halaman detail gedung, mengekspor titik kursi ke CSV (`/admin/export/spots.csv`), dan mengimpor data massal titik kursi dari CSV (`/admin/import/spots`) secara atomik.
- Petugas dapat mengusulkan penutupan atau penggantian penempatan kursi; setelah disetujui admin, `effective_to` terisi dan penempatan lama tidak lagi tampil publik. Halaman admin menampilkan daftar penempatan berakhir.

## Teknologi

Python, FastAPI, Jinja2, SQLAlchemy, SQLite, dan Leaflet. Peta menggunakan tile OpenStreetMap dan memerlukan koneksi internet.

## Struktur kode

`app/main.py` hanya pabrik aplikasi (lifespan, validasi konfigurasi, berkas statis, registrasi router). Helper web bersama (cookie, CSRF, flash, render, unggahan foto, pagination) ada di `app/web.py`; logika domain (pencarian, penerapan usulan, ringkasan rating, pembersihan berkala) ada di `app/services.py`; rute terbagi per domain di `app/routes/`: `public.py`, `ratings.py`, `auth.py`, `internal.py`, dan `admin.py`. Validasi path berkas unggahan ada di `app/uploads.py` dan dipakai oleh semua tempat yang membaca atau menghapus foto.

Gaya tampilan ada di satu berkas `app/static/css/theme.css`: design tokens (palet, radius, bayangan, transisi) di bagian akhir berkas, termasuk animasi antarmuka. Animasi otomatis dinonaktifkan bila pengguna mengaktifkan *reduced motion* di sistem operasinya. Versi query string pada tautan CSS di `base.html` perlu dinaikkan setiap kali berkas ini berubah.

## Menjalankan aplikasi

Gunakan Python 3.11 atau yang lebih baru. Instalasi dan pengujian telah dijalankan dengan Python 3.15.2 di Windows; CI menjalankan test di Linux dengan Python 3.11 dan 3.15.

Uvicorn dipasang tanpa paket tambahan `standard` karena aplikasi tidak membutuhkan PyYAML. Opsi `--reload` tetap tersedia untuk pengembangan.

Buka terminal di folder utama proyek, yaitu folder yang berisi `requirements.txt`. Nama dan lokasi folder proyek bebas; perintah di bawah menyimpan virtual environment di folder pengguna, bukan di dalam proyek. Aktivasi virtual environment tidak diperlukan karena perintah langsung memakai Python dari environment tersebut.

**Cara tercepat (setelah dependensi terpasang)**

`run.py` di folder proyek menjalankan server dengan auto-reload dan akun data contoh (`ALLOW_DEMO_ACCOUNTS=1`) untuk pengembangan lokal:

```powershell
& "$env:USERPROFILE\.virtualenvs\kursi-pijat-finder\Scripts\python.exe" run.py
```

Atau aktifkan virtual environment dulu, lalu cukup `python run.py` (atau `py run.py` bila launcher `py` menunjuk ke environment tersebut):

```powershell
& "$env:USERPROFILE\.virtualenvs\kursi-pijat-finder\Scripts\Activate.ps1"
python run.py
```

Opsi: `python run.py 8002` untuk ganti port, `--no-reload` untuk mematikan auto-reload, `--no-demo` untuk tidak mengaktifkan akun contoh. Saat `APP_ENV=production`, akun contoh tidak pernah diaktifkan oleh `run.py`. Buka `http://127.0.0.1:8001`. Database, data referensi, dan data contoh dibuat otomatis saat aplikasi pertama kali dijalankan.

**Instalasi manual dengan Uvicorn**

**Windows PowerShell (Python 3.15)**

```powershell
$venv = Join-Path $env:USERPROFILE '.virtualenvs\kursi-pijat-finder'
py -3.15 -m venv $venv
& "$venv\Scripts\python.exe" -m pip install --require-hashes -r requirements.txt
$env:ALLOW_DEMO_ACCOUNTS = "1"
& "$venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8001 --reload
```

**macOS atau Linux (Python 3.15)**

```bash
VENV_DIR="$HOME/.virtualenvs/kursi-pijat-finder"
python3.15 -m venv "$VENV_DIR"
"$VENV_DIR/bin/python" -m pip install --require-hashes -r requirements.txt
export ALLOW_DEMO_ACCOUNTS=1
"$VENV_DIR/bin/python" -m uvicorn app.main:app --host 127.0.0.1 --port 8001 --reload
```

`requirements.txt` dan `requirements-dev.txt` dikunci dengan hash SHA-256. Pasang selalu dengan `--require-hashes` agar pip menolak paket yang hash-nya tidak cocok. Untuk menaikkan versi, sunting `requirements.in` lalu jalankan `uv pip compile --generate-hashes requirements.in -o requirements.txt`.

Untuk menjalankan ulang, buka terminal di folder proyek dan gunakan kembali perintah Uvicorn di atas. Di terminal baru, tentukan kembali variabel `$venv` atau `VENV_DIR`.

Sebagai alternatif, `app/main.py` juga bisa dijalankan langsung dengan Python dari environment tersebut. Contoh di Windows PowerShell:

```powershell
& "$venv\Scripts\python.exe" .\app\main.py
```

Cara langsung menjalankan server tanpa `--reload`. Alamat dan portnya dibaca dari `HOST` dan `PORT` (bawaan `127.0.0.1:8001`), jadi `PORT=8002` cukup diatur sebagai variabel lingkungan tanpa menyunting kode. Buka `http://127.0.0.1:8001`. Database, data referensi, dan — bila `ALLOW_DEMO_ACCOUNTS=1` — data contoh dibuat otomatis saat aplikasi pertama kali dijalankan.

## Akun lokal

Akun berikut hanya dibuat bila `ALLOW_DEMO_ACCOUNTS=1` diatur saat database pertama kali diisi. Tanpa flag itu aplikasi tidak membuat akun maupun data contoh apa pun — hanya data referensi (area tubuh dan grup akses) — jadi penyebaran produksi tidak mewarisi kata sandi yang sudah diketahui umum. Flag ini hanya berlaku pada database yang masih kosong: mengaktifkannya setelah database pernah berjalan tidak menambahkan apa pun; hapus `data/app.db` untuk memulai ulang. Akun ini hanya untuk pengujian di komputer sendiri:

| Peran | Email | Kata sandi |
|---|---|---|
| Admin | `admin@example.com` | `Admin123!` |
| Petugas | `petugas@example.com` | `Petugas123!` |
| Pengguna | `user@example.com` | `User123!` |

Rating juga dapat diberikan tanpa akun. Token anonim disimpan di browser; menghapus cookie dapat menghilangkan akses ke rating anonim tersebut.

## Membuat admin pertama

Tanpa `ALLOW_DEMO_ACCOUNTS=1` (termasuk di produksi) aplikasi tidak membuat akun apa pun. Setelah database dan konfigurasi siap, buat admin pertama dari terminal interaktif:

```powershell
& "$venv\Scripts\python.exe" -m app.cli create-admin --name "Admin" --email admin@domainanda
```

Perintah ini menyiapkan skema, menjalankan migrasi, mengisi data referensi, lalu meminta kata sandi dua kali tanpa menampilkannya. Kata sandi tidak pernah diterima lewat argumen sehingga tidak masuk riwayat shell; aturannya sama dengan pendaftaran (minimal 8 karakter, berisi huruf dan angka). Email yang sudah terdaftar ditolak tanpa mengubah kata sandinya. Sebelum meminta kata sandi, perintah memvalidasi konfigurasi runtime yang sama dengan startup server dan menolak berjalan bila konfigurasi tidak valid atau `DATABASE_URL` eksternal tidak terjangkau dengan `ALLOW_DATABASE_FALLBACK=0`; bila fallback SQLite diizinkan, perintah mencetak peringatan ke stderr.

## Database dan berkas unggahan

Database berada di `data/app.db` dan foto tersimpan di `data/uploads/`. Keduanya tidak disertakan dalam repositori. Untuk mengulang data contoh, hentikan aplikasi lalu hapus `data/app.db`. Data yang sudah ditambahkan akan ikut terhapus.

Lokasi database dapat diatur melalui variabel lingkungan `DATABASE_URL`, dan folder unggahan melalui `UPLOAD_DIR`. Path SQLite relatif dihitung dari direktori tempat perintah dijalankan. Jika variabel tidak diatur, lokasi database mengikuti folder proyek. Bila `DATABASE_URL` diisi tetapi servernya tidak dapat dihubungi, aplikasi kembali ke SQLite lokal dan mencatat satu peringatan yang tidak memuat host, URL, maupun kredensial. Di produksi aplikasi justru menolak menyala kecuali `ALLOW_DATABASE_FALLBACK=1` diatur secara eksplisit; nilai konfigurasinya tidak pernah dicetak ke konsol atau log.

SQLite dijalankan dengan `journal_mode=WAL`, `busy_timeout=5000`, `foreign_keys=ON`, dan `synchronous=NORMAL`. WAL membuat pembaca tidak tertahan penulis, `busy_timeout` mengubah error "database is locked" menjadi penantian singkat, dan `foreign_keys` membuat referensi antartabel benar-benar ditegakkan.

Perubahan skema pada tabel yang sudah ada diterapkan lewat migrasi ringan yang idempoten, dicatat di tabel `schema_migrations`, dan dijalankan otomatis saat aplikasi dimulai setelah `create_all`. Foto yang diunggah dipecah ulang (re-encode) untuk membuang metadata termasuk EXIF, diperkecil bila sisi terpanjangnya melebihi 2560 piksel, dan disajikan dengan header `X-Content-Type-Options: nosniff`.

## Konfigurasi

Variabel lingkungan yang dikenali aplikasi:

| Variabel | Bawaan | Keterangan |
|---|---|---|
| `APP_ENV` | `development` | Set `production` untuk mengaktifkan pengaman produksi |
| `ALLOW_DEMO_ACCOUNTS` | `0` | Set `1` untuk membuat akun contoh dengan kata sandi yang diketahui |
| `ALLOW_DATABASE_FALLBACK` | `1` di non-produksi, `0` di produksi | Izinkan memakai SQLite lokal bila `DATABASE_URL` tidak terjangkau |
| `DATABASE_URL` | `sqlite:///data/app.db` | Lokasi database; boleh SQLite atau PostgreSQL/Supabase (lihat catatan di bawah) |
| `UPLOAD_DIR` | `data/uploads` | Folder penyimpanan foto unggahan |
| `COOKIE_SECURE` | `0` | Wajib `1` di produksi agar cookie hanya dikirim lewat HTTPS |
| `COOKIE_SAMESITE` | `lax` | Kebijakan SameSite cookie (`lax`, `strict`, `none`) |
| `SESSION_COOKIE_DAYS` | `14` | Umur cookie dan sesi login (hari) |
| `FLASH_SECRET` | kosong | Kunci HMAC untuk menandatangani cookie flash; wajib di produksi dengan panjang minimal 32 karakter (kosong = kunci acak per proses) |
| `RATE_LIMIT_ENABLED` | `1` | Pembatas laju per-IP untuk form masuk, daftar, dan rating |
| `RATE_LIMIT_LOGIN` | `10` | Percobaan masuk maksimum per jendela waktu |
| `RATE_LIMIT_REGISTER` | `5` | Pendaftaran maksimum per jendela waktu |
| `RATE_LIMIT_RATING` | `20` | Pengiriman rating maksimum per jendela waktu |
| `RATE_LIMIT_WINDOW_MINUTES` | `15` | Panjang jendela waktu pembatas laju (menit) |
| `TRUSTED_PROXIES` | kosong | Daftar IP proxy (dipisah koma) yang `X-Forwarded-For`-nya dipercaya |
| `STAGED_PHOTO_TTL_DAYS` | `30` | Usia foto usulan yang belum diperiksa sebelum dihapus otomatis |
| `LOG_LEVEL` | `INFO` | Level log aplikasi (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`) |
| `HOST` | `127.0.0.1` | Alamat ikat saat dijalankan lewat `python app/main.py` |
| `PORT` | `8001` | Port ikat saat dijalankan lewat `python app/main.py` |

Tabel di atas adalah daftar lengkap variabel yang dikenali aplikasi. Ekspor variabelnya di shell atau di environment layanan; berkas `.env` diabaikan oleh `.gitignore` dan aplikasi tidak memuatnya sendiri. `.env.example` menyediakan daftar variabel yang sama dengan nilai contoh yang aman untuk dijadikan acuan. Untuk produksi, `.env.production.example` berisi daftar yang sama dengan nilai aman produksi dan penanda `FLASH_SECRET` yang wajib diisi.

Pembatas laju disimpan di basis data bersama (tabel `rate_limit_buckets`, dibuat otomatis oleh migrasi `0007_rate_limit_buckets`), jadi batas yang sama berlaku untuk semua worker yang memakai `DATABASE_URL` yang sama. Kunci klien di-hash SHA-256 sebelum disimpan, event kedaluwarsa dibersihkan saat pembatas diperiksa, dan bila basis data tidak dapat diakses pembatas fail-open dengan log peringatan. Log akses Uvicorn menyaring permintaan aset di `/static/*` supaya konsol hanya menampilkan permintaan halaman dan API. Sesi login kedaluwarsa dan subjek anonim yang tidak aktif lebih dari setahun dibersihkan otomatis saat aplikasi dimulai, begitu juga foto usulan yang melewati `STAGED_PHOTO_TTL_DAYS`.

Saat `APP_ENV=production`, aplikasi **menolak menyala** bila `COOKIE_SECURE` tidak `1`, `DATABASE_URL` kosong, `RATE_LIMIT_ENABLED=0`, `FLASH_SECRET` kosong atau kurang dari 32 karakter, atau `ALLOW_DEMO_ACCOUNTS=1`. `DATABASE_URL` yang menunjuk ke database non-SQLite juga dianggap kesalahan bila `APP_ENV` tidak diset sama sekali, karena itu pertanda deploy sungguhan yang lupa mendeklarasikan mode-nya. `APP_ENV` yang diset secara eksplisit (`development` atau `production`) diperbolehkan memakai database eksternal seperti Supabase. Di produksi, `DATABASE_URL` yang tidak terjangkau juga menggagalkan start kecuali `ALLOW_DATABASE_FALLBACK=1` — aplikasi menolak menyajikan database lokal yang kosong seolah-olah data produksi ada di sana.

## Pendaftaran dan kata sandi

Pendaftaran akun meminta konfirmasi kata sandi dan menerima kata sandi minimal 8 karakter yang mengandung huruf dan angka. Token CSRF diperbarui setiap kali pengguna berhasil masuk. Pengguna dapat menghapus rating miliknya sendiri dari halaman rating atau “Rating saya”; penghapusan meminta konfirmasi terlebih dahulu dan dicatat di `audit_logs`.

## Pengujian

Jalankan dari folder utama proyek setelah environment disiapkan:

Pasang alat pengujian dari lockfile terpisah:

```powershell
& "$venv\Scripts\python.exe" -m pip install --require-hashes -r requirements-dev.txt
& "$venv\Scripts\python.exe" -m pytest -q tests
```

```bash
"$VENV_DIR/bin/python" -m pip install --require-hashes -r requirements-dev.txt
"$VENV_DIR/bin/python" -m pytest -q tests
```

Konfigurasi pytest ada di `tests/pytest.ini`, jadi perintahnya memakai `tests` sebagai argumen. `pytest` tanpa argumen tetap jalan, tetapi berkas konfigurasi di subfolder hanya dibaca saat folder itu disebut.

Dependensi diuji terhadap basis data advisory lewat `pip-audit` di CI, dan Dependabot membuka pull request mingguan untuk `requirements.txt`, `requirements-dev.txt`, dan action GitHub.

`tests/conftest.py` mengarahkan database dan folder unggahan ke direktori sementara, mengatur ulang bucket pembatas laju sebelum dan sesudah setiap test, lalu mengisi data contoh sekali per sesi. Test tidak menyentuh `data/` milik aplikasi.

### Menjalankan test PostgreSQL

Delapan test di `tests/test_postgres.py` membuktikan boot pertama, migrasi, index, validasi, dan roundtrip pada PostgreSQL sungguhan, dan otomatis dilewati bila `KPF_TEST_DATABASE_URL` kosong. Untuk menjalankannya tanpa instalasi permanen di Windows:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python "D:\Work\virtual\Scripts\python.exe"
```

Skrip mengunduh PostgreSQL 16.9 portable, memeriksa SHA-256 arsip, membuat cluster sementara di folder temp, menjalankan seluruh suite dengan `KPF_TEST_DATABASE_URL` menunjuk ke database `kpf` yang masih kosong, lalu menghentikan server dan menghapus foldernya. Port bawaan `5433`; ganti dengan `-Port` bila bentrok. Di Linux/macOS jalankan PostgreSQL sendiri lalu set `KPF_TEST_DATABASE_URL` sebelum `pytest`.

### Menjalankan test E2E browser

Test E2E Playwright ada di `tests/e2e/` dan ditandai marker `e2e`. `pytest tests` biasa melewatinya, jadi browser tidak diperlukan untuk unit/integration test. Pasang Chromium sekali, lalu jalankan:

```powershell
& "$venv\Scripts\python.exe" -m playwright install chromium
& "$venv\Scripts\python.exe" -m pytest -q -m e2e tests/e2e
```

```bash
"$VENV_DIR/bin/python" -m playwright install chromium
"$VENV_DIR/bin/python" -m pytest -q -m e2e tests/e2e
```

Fixture `tests/e2e/conftest.py` menjalankan Uvicorn sungguhan di subprocess dengan SQLite, folder unggahan, dan port bebas sementara, lalu mengisi data contoh lewat lifespan. Setiap test membuka browser Chromium baru; alur yang diuji adalah usulan petugas dengan foto sampai disetujui admin dan tampil publik, serta rating pengguna sampai disetujui admin dan mulai dihitung. Di CI, job `e2e` memasang Chromium beserta dependensi sistemnya dengan `--with-deps`.

## Operasional

Panduan untuk operator tersedia di [docs/OPERATIONS.md](docs/OPERATIONS.md): konfigurasi produksi minimum, health check (`GET /health`), log startup, pembersihan otomatis, pencadangan dan pemulihan SQLite/PostgreSQL, upgrade/rollback, serta pemecahan masalah.

Pencadangan basis data dan folder unggahan dapat dilakukan dengan perintah bawaan:

```powershell
& "$venv\Scripts\python.exe" -m app.backup backup
& "$venv\Scripts\python.exe" -m app.backup verify backup\kpf-20260101-120000
& "$venv\Scripts\python.exe" -m app.backup restore backup\kpf-20260101-120000 --force
& "$venv\Scripts\python.exe" -m app.backup prune --keep 7
```

Perintah `backup` membaca `DATABASE_URL` dan `UPLOAD_DIR` dari environment, membuat snapshot konsisten (SQLite memakai API backup, PostgreSQL memakai `pg_dump`), menyalin folder unggahan bila ada, dan menulis `manifest.json` beserta checksum SHA-256 database dan folder unggahan. `verify` memeriksa manifest, keberadaan berkas, dan checksum (manifest lama tanpa checksum diperiksa secara struktural: integritas SQLite atau `pg_restore --list` untuk PostgreSQL); `restore` menjalankan pemeriksaan yang sama sebelum menimpa data, menolak menimpa tanpa `--force`, menyalin folder unggahan ke folder sementara sebelum menukarnya secara atomik, dan mengembalikan database SQLite bila penukaran folder gagal; hentikan aplikasi sebelum memulihkan. `prune --keep N` menghapus backup lama yang bertanda waktu dan ber-manifest, tanpa menyentuh entri lain di folder tujuan.

Pembersihan sesi/subjek anonim kedaluwarsa dan foto usulan kedaluwarsa berjalan saat startup; untuk deployment jangka panjang, jadwalkan `python -m app.cli cleanup` lewat penjadwal eksternal (cron, systemd timer, atau Task Scheduler) dengan environment yang sama.

Smoke test pascadeploy tersedia lewat `python -m app.verify_deploy https://domainanda` (memeriksa `/health`, halaman publik, redirect halaman privat, `robots.txt`, header keamanan, dan HSTS; tambahkan `--allow-http` hanya untuk uji lokal).

## Batasan

Aplikasi ini ditujukan untuk pengujian lokal, **belum siap dibuka ke publik**. Akun contoh hanya dibuat dengan `ALLOW_DEMO_ACCOUNTS=1`; tanpa flag itu aplikasi berjalan tanpa akun sama sekali (buat admin pertama lewat `python -m app.cli create-admin`, lihat bagian Membuat admin pertama). Sebelum menerapkan aplikasi secara daring, siapkan autentikasi dan konfigurasi produksi, HTTPS dan cookie aman (`COOKIE_SECURE=1`), pencadangan, penyimpanan foto, serta tinjau keamanan dan kebijakan penyedia tile peta. Pembatas laju disimpan di basis data bersama sehingga berlaku lintas worker; bila basis data tidak dapat diakses, pembatas fail-open dengan log peringatan.

Fasilitas dengan akses terbatas (karyawan, penghuni, tamu undangan) tidak ditampilkan di halaman gedung, halaman detail titik, maupun saran pencarian. Fasilitas itu hanya muncul di hasil pencarian bila pengguna memilih filter akses yang sesuai atau mencari nama gedungnya secara langsung.

Formulir penutupan dan penggantian penempatan kursi tersedia di ruang petugas. Impor data massal tersedia di halaman admin (`/admin/import/spots`) dengan kolom yang sama seperti hasil ekspor ditambah kolom opsional `venue_address`, `venue_opening_hours`, `effective_to`, dan `delete_placement`; berkas dibatasi 2 MB dan 1000 baris data, seluruh baris divalidasi lebih dulu, dan impor disimpan atomik (bila satu baris gagal, tidak ada perubahan yang tersimpan). Gedung lama dicocokkan berdasarkan nama dan kota lalu diperbarui dari kolom wajib; `venue_address` dan `venue_opening_hours` hanya diubah bila kolomnya ada (alamat kosong mempertahankan alamat lama, jam buka kosong mengosongkan jam buka), sedangkan gedung baru wajib mengisi `venue_address`. Penempatan dapat diatur atau dikosongkan `effective_to`-nya, atau dihapus dengan `delete_placement=ya` bila belum berriwayat. Data contoh perlu diganti dengan data yang telah diperiksa sebelum digunakan sebagai informasi publik.

## Komponen pihak ketiga

Leaflet dan ikon Lucide disertakan bersama lisensinya. Lihat [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Lisensi

Kode proyek ini dilisensikan di bawah [Lisensi MIT](LICENSE). Lisensi MIT hanya berlaku untuk kode dan aset buatan proyek ini; Leaflet, Leaflet.markercluster, dan ikon Lucide tetap mengikuti lisensi masing-masing. Data contoh yang disertakan belum diverifikasi dan tidak boleh dianggap sebagai informasi publik.
