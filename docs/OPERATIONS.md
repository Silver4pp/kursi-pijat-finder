# Panduan Operasional

Dokumen ini untuk operator yang menjalankan `kursi-pijat-finder` di server atau layanan hosting. Semua nama variabel lingkungan merujuk ke tabel konfigurasi di [README](../README.md#konfigurasi); berkas `.env` tidak dibaca otomatis oleh aplikasi.

## Ringkasan komponen

- **Proses aplikasi**: satu atau beberapa proses Uvicorn/FastAPI (`app.main:app`). Pembatas laju (`RATE_LIMIT_*`) disimpan di tabel basis data `rate_limit_buckets`, jadi semua worker yang memakai `DATABASE_URL` yang sama berbagi batas yang sama. Kunci klien disimpan sebagai hash SHA-256, bukan IP mentah.
- **Basis data**: SQLite lokal (`data/app.db` secara bawaan) atau PostgreSQL/Supabase lewat `DATABASE_URL`.
- **Berkas unggahan**: foto publik dan foto usulan yang belum diperiksa berada di `UPLOAD_DIR` (bawaan `data/uploads`). Direktori ini harus berada di penyimpanan persisten dan ikut dicadangkan bersama basis data.
- **Health check**: `GET /health` menjalankan `SELECT 1` ke basis data. Balasan sehat berupa HTTP 200 dengan JSON `{"status":"ok","database":"ok"}`. Endpoint ini tidak memerlukan autentikasi.
- **Log**: aplikasi menulis log ke handler yang sudah ada (misalnya stderr dari Uvicorn, systemd, atau container). Jika belum ada handler, `configure_logging()` memasang `logging.basicConfig` dengan level `LOG_LEVEL`.

## Konfigurasi produksi minimum

Aplikasi memvalidasi konfigurasi saat lifespan dimulai dan menolak menyala dengan pesan `Konfigurasi tidak valid` bila ada nilai yang salah. Untuk produksi, set setidaknya:

| Variabel | Nilai yang disarankan | Alasan |
|---|---|---|
| `APP_ENV` | `production` | Mengaktifkan pengaman produksi dan menolak fallback diam-diam ke SQLite |
| `COOKIE_SECURE` | `1` | Cookie sesi hanya dikirim lewat HTTPS |
| `DATABASE_URL` | URL basis data produksi | Wajib diisi di produksi |
| `ALLOW_DATABASE_FALLBACK` | `0` (bawaan di produksi) | Gagal start bila basis data tidak terjangkau, bukan melayani SQLite kosong |
| `ALLOW_DEMO_ACCOUNTS` | `0` | Mencegah akun demo dengan kata sandi yang diketahui umum |
| `RATE_LIMIT_ENABLED` | `1` | Penjaga brute-force formulir masuk, pendaftaran, dan rating |
| `TRUSTED_PROXIES` | IP reverse proxy, dipisah koma | Hanya peer langsung di daftar ini yang header `X-Forwarded-For`-nya dipakai untuk identitas klien |
| `UPLOAD_DIR` | volume/folder persisten | Foto tidak boleh hilang saat deploy ulang |
| `FLASH_SECRET` | string acak minimal 32 karakter | Menandatangani cookie flash; wajib di produksi agar tanda tangan tidak dapat ditebak dan sama antar worker |

Di produksi, aplikasi juga menolak start bila `DATABASE_URL` berupa non-SQLite tetapi `APP_ENV` tidak diset eksplisit. Nilai rahasia seperti URL basis data dan kredensial tidak pernah dicetak ke konsol atau log.

Template `.env.production.example` di akar repositori memuat daftar variabel yang sama dengan nilai aman produksi. Aplikasi tidak membaca berkas `.env`, jadi salin nilainya ke environment layanan dan isi `FLASH_SECRET` dengan string acak minimal 32 karakter, misalnya dari `python -c "import secrets; print(secrets.token_urlsafe(48))"`.

Terminasi HTTPS (TLS) dilakukan di reverse proxy atau platform hosting. Atur `TRUSTED_PROXIES` ke alamat IP peer langsung reverse proxy; jangan isi dengan alamat klien. Bila proxy meneruskan `X-Forwarded-For`, isi alamat IP proxy yang benar-benar Anda kendalikan.

## Menjalankan, memeriksa kesehatan, dan smoke test

Contoh menjalankan server tanpa reload (sesuaikan path interpreter dengan environment Anda):

```powershell
& "$venv\Scripts\python.exe" -m uvicorn app.main:app --host 0.0.0.0 --port 8001
```

Atau lewat entrypoint langsung (alamat dan port dibaca dari `HOST`/`PORT`):

```powershell
& "$venv\Scripts\python.exe" .\app\main.py
```

Periksa kesehatan setelah start dan setelah deploy:

```powershell
Invoke-RestMethod http://127.0.0.1:8001/health
```

Jika `/health` mengembalikan HTTP 500, periksa koneksi basis data dari mesin yang sama dan log aplikasi. Untuk smoke test pascadeploy yang otomatis, jalankan:

```powershell
& "$venv\Scripts\python.exe" -m app.verify_deploy https://domainanda
# Uji lokal tanpa TLS:
& "$venv\Scripts\python.exe" -m app.verify_deploy http://127.0.0.1:8001 --allow-http
```

Perintah itu memeriksa `/health` (200, JSON `status`/`database` bernilai `ok`), `/` dan `/masuk` (200 dan tidak kosong), `/robots.txt` (`Disallow` untuk `/internal`, `/admin`, `/nilai`, `/akun`, `/photos`), redirect `303` ke `/masuk` untuk `/admin` dan `/internal`, header keamanan di `/` (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`, CSP lengkap), `Cache-Control: no-store` pada `/admin`, serta HSTS bila target HTTPS. Target HTTP ditolak kecuali `--allow-http` diberikan; skrip keluar dengan kode 1 bila ada pemeriksaan gagal. HSTS hanya muncul bila `APP_ENV=production` dan target diakses lewat HTTPS.

Pemeriksaan manual seusai deploy:

1. `GET /health` mengembalikan 200.
2. `GET /` menampilkan halaman utama, `GET /masuk` menampilkan formulir masuk.
3. `GET /robots.txt` menampilkan aturan `Disallow` untuk `/internal`, `/admin`, dan `/nilai`.
4. Masuk sebagai admin dan buka `/admin`; periksa antrean usulan/rating berfungsi.

## Log dan peringatan saat startup

- Level log aplikasi diatur oleh `LOG_LEVEL` (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`).
- Log akses Uvicorn untuk aset `/static/*` disaring agar tidak memenuhi log; permintaan halaman dan API tetap tercatat.
- Saat start, aplikasi menjalankan seed data referensi, pembersihan sesi/subjek anonim kedaluwarsa, dan pembersihan foto usulan kedaluwarsa. Angka `0` pada log pembersihan adalah normal.
- Pesan `Database eksternal ... memakai SQLite lokal` berarti `DATABASE_URL` tidak terjangkau dan fallback diizinkan. Di produksi, kondisi ini tidak boleh dibiarkan tanpa disengaja.
- Pesan `TRUSTED_PROXIES kosong: ...` muncul di produksi bila daftar proxy kosong. Tanpa daftar itu, semua pengunjung di belakang reverse proxy berbagi satu bucket pembatas laju.
- Jangan menuliskan kredensial ke argumen perintah, berkas yang ikut di-commit, atau log.

## Pembersihan otomatis

Pembersihan berjalan saat **lifespan startup** (setiap aplikasi dinyalakan atau di-restart), dan dapat dipicu satu kali lewat perintah CLI tanpa restart:

```powershell
& "$venv\Scripts\python.exe" -m app.cli cleanup
```

- Sesi login yang sudah kedaluwarsa dihapus.
- Subjek anonim tanpa rating yang tidak aktif lebih dari 365 hari dihapus; subjek anonim yang masih memiliki rating dipertahankan agar riwayat moderasi tetap utuh.
- Foto usulan berstatus `submitted` yang lebih tua dari `STAGED_PHOTO_TTL_DAYS` dihapus, dan referensinya di usulan dikosongkan.

`cleanup` memakai validasi konfigurasi runtime dan guard fallback database yang sama dengan `create-admin`, menyiapkan skema/migrasi bila perlu, lalu mencetak jumlah sesi/subjek anonim dan foto usulan yang dihapus. Aplikasi tidak menyediakan penjadwal latar belakang atau cron internal; untuk deployment yang berjalan lama tanpa restart, jadwalkan `python -m app.cli cleanup` lewat cron, systemd timer, atau Windows Task Scheduler dengan environment yang sama dengan server.

## Membuat admin pertama

Aplikasi tidak membuat akun apa pun saat seed kecuali `ALLOW_DEMO_ACCOUNTS=1`. Buat admin pertama dari terminal interaktif dengan environment basis data yang sama dengan server:

```powershell
& "$venv\Scripts\python.exe" -m app.cli create-admin --name "Admin" --email admin@domainanda
```

Perintah meminta kata sandi dua kali; kata sandi tidak pernah diterima lewat argumen. Email yang sudah terdaftar ditolak tanpa mengubah kata sandinya. Di produksi, pastikan `DATABASE_URL` dan `APP_ENV` sudah benar sebelum menjalankan perintah ini.

`create-admin` memakai guard yang sama dengan startup server: perintah menolak berjalan dan mencetak `Konfigurasi tidak valid` bila konfigurasi runtime tidak memenuhi aturan produksi, dan menolak berjalan bila `DATABASE_URL` eksternal tidak terjangkau sementara `ALLOW_DATABASE_FALLBACK=0`. Bila fallback SQLite diizinkan, perintah mencetak peringatan ke stderr sebelum meminta kata sandi. Pemeriksaan ini berjalan sebelum prompt sehingga admin tidak pernah dibuat di basis data yang salah.

## Pencadangan dan pemulihan

Cadangkan **basis data dan `UPLOAD_DIR` bersama-sama** pada titik waktu yang berdekatan. Basis data menyimpan nama berkas foto; memulihkan salah satunya saja dapat menghasilkan foto 404 atau berkas yatim.

Modul `app.backup` membaca `DATABASE_URL` dan `UPLOAD_DIR` dari environment yang sama dengan aplikasi, lalu membuat folder backup bertanda waktu berisi snapshot basis data, salinan folder unggahan (bila ada), dan `manifest.json`. Kredensial basis data tidak pernah ditampilkan di output atau argumen perintah.

```powershell
# Backup (default ke folder backup/ di akar proyek)
& "$venv\Scripts\python.exe" -m app.backup backup
# Atau ke folder lain
& "$venv\Scripts\python.exe" -m app.backup backup --output-dir D:\backups\kpf

# Periksa integritas backup sebelum dipakai
& "$venv\Scripts\python.exe" -m app.backup verify backup\kpf-20260101-120000

# Restore; tanpa --force perintah menolak menimpa data yang sudah ada
& "$venv\Scripts\python.exe" -m app.backup restore backup\kpf-20260101-120000 --force

# Retensi: pertahankan 7 backup terbaru, hapus yang lebih lama
& "$venv\Scripts\python.exe" -m app.backup prune --keep 7
```

Catatan:

- **Hentikan aplikasi sebelum restore.** Snapshot SQLite diambil memakai API backup SQLite (konsisten meski aplikasi berjalan dalam mode WAL), tetapi salinan folder unggahan tidak atomik terhadap penulisan baru. Untuk jaminan penuh, hentikan aplikasi juga saat backup atau jalankan backup di jendela pemeliharaan.
- Backup SQLite menghasilkan `database.sqlite3`. Restore menyalin snapshot ke berkas sementara `*.restore-tmp`, menyimpan berkas lama sebagai `*.restore-old`, lalu mengganti berkas target secara atomik; `app.db-wal`/`app.db-shm` lama baru dihapus setelah seluruh restore berhasil. Snapshot PostgreSQL memakai `pg_dump --format=custom` menjadi `database.dump` dan dipulihkan dengan `pg_restore --clean --if-exists`; `pg_dump`/`pg_restore` harus terpasang di `PATH` dengan versi mayor yang cocok dengan server.
- Folder unggahan dipulihkan dengan salinan bertahap: restore menyalin isi backup ke `<UPLOAD_DIR>.restore-tmp`, baru menukarnya dengan folder target lewat `<UPLOAD_DIR>.restore-old` setelah penyalinan lengkap. Bila penyalinan atau penukaran folder gagal, folder target tetap utuh dan database SQLite dikembalikan dari `*.restore-old`; sisa `*.restore-tmp`/`*.restore-old` dibersihkan pada percobaan berikutnya. Untuk PostgreSQL, database sudah dipulihkan sebelum folder unggahan ditukar, jadi bila penukaran folder gagal database perlu dipulihkan ulang dari backup yang sama.
- Untuk PostgreSQL, URL `postgresql://` maupun `postgresql+psycopg://` diterima. Kredensial diteruskan ke alat PostgreSQL lewat variabel lingkungan `PG*`, bukan argumen perintah.
- Folder backup tidak boleh berada di dalam `UPLOAD_DIR`; perintah akan menolak untuk menghindari salinan rekursif.
- `prune --keep N` hanya menghapus folder `kpf-YYYYMMDD-HHMMSS` yang memiliki `manifest.json` dan lebih tua dari N backup terbaru; folder/berkas lain di folder tujuan tidak disentuh. Jalankan setelah backup (atau lewat penjadwal) dan gunakan `--output-dir` yang sama dengan saat backup. Enkripsi backup dan salinan ke penyimpanan luar tetap diatur operator.
- Backup baru menulis checksum SHA-256 `database_sha256` dan `uploads_sha256` di `manifest.json` (nama berkas foto tidak disimpan di manifest). `verify` dan `restore` memeriksa checksum, keberadaan berkas basis data, dan keberadaan folder unggahan bila `uploads_included` bernilai `true`; restore menolak backup yang rusak atau tidak lengkap sebelum menimpa data target. Manifest lama tanpa checksum tetap diterima, tetapi isinya diperiksa secara struktural: snapshot SQLite diuji dengan `PRAGMA integrity_check` (dibuka read-only) dan dump PostgreSQL diuji dengan `pg_restore --list` (sehingga `pg_restore` harus terpasang saat memeriksa backup PostgreSQL lama); checksum folder unggahan lama tidak dapat diverifikasi tanpa nilai pembanding, jadi hanya keberadaan folder yang diperiksa.
- `restore` menolak folder backup yang manifestnya rusak atau jenis basis datanya berbeda dengan `DATABASE_URL` saat ini. Setelah restore, nyalakan aplikasi dan periksa `/health`; skema dan migrasi ringan diterapkan otomatis bila perlu.
- Aplikasi tidak menyediakan migrasi balik (*down migration*); bila rollback kode membutuhkan skema lama, pulihkan backup basis data yang sesuai.
- Uji prosedur backup dan restore ini di lingkungan target sebelum go-live, termasuk memastikan folder cadangan berada di luar server atau volume yang ikut rusak.

## Impor data massal CSV

Admin dapat mengimpor data massal lewat halaman `/admin/import/spots` (wajib login admin dan token CSRF). Format mengikuti header ekspor `/admin/export/spots.csv` (21 kolom, urutan bebas), dengan tambahan kolom opsional `venue_address`, `venue_opening_hours`, `effective_to`, dan `delete_placement`. Berkas harus UTF-8 (BOM diperbolehkan), maksimal 2 MB dan 1000 baris data.

- Seluruh baris divalidasi lebih dulu; galat ditampilkan per nomor baris dan satu galat saja membatalkan seluruh impor. Penyimpanan berjalan dalam satu transaksi sehingga tidak ada data parsial yang tersimpan.
- Kolom wajib: `venue_name`, `venue_city`, `venue_category`, `venue_district`, `venue_lat`, `venue_lng`, `spot_name`, `spot_slug`, `floor`, `landmark`, `existence_status`, `access_codes`, `brand`, `chair_type`, `operator`, `quantity`, `cost_type`, `price_idr`, `duration_minutes`, `payment_methods`, dan `effective_from`. Kolom kosong yang boleh diisi bawaan: `existence_status` menjadi `ada`, `cost_type` menjadi `belum_diketahui`, dan `effective_from` menjadi tanggal impor. `access_codes` dan `payment_methods` dipisah dengan `;`.
- Gedung dicocokkan berdasarkan nama dan kota. Gedung yang sudah ada diperbarui kategori, distrik, dan koordinatnya dari kolom wajib; `venue_address` hanya menimpa alamat bila kolomnya ada dan tidak kosong, sedangkan `venue_opening_hours` yang kosong (bila kolomnya ada) mengosongkan jam buka. Kolom opsional yang tidak ada di header mempertahankan nilai lama. Gedung baru wajib menyertakan `venue_address` dan harus memakai kota/kategori yang dikenali serta koordinat dalam rentang Jakarta. Titik dicocokkan berdasarkan gedung dan `spot_slug` (atau nama titik bila slug kosong). Penempatan dicocokkan berdasarkan titik, merk, tipe kursi, operator, dan `effective_from`; merk, tipe kursi, dan operator baru dibuat otomatis.
- `effective_to` (opsional, format `YYYY-MM-DD`) tidak boleh sebelum `effective_from`. Bila kolomnya ada, isi mengatur tanggal berakhir dan sel kosong mengosongkan tanggal berakhir; bila kolomnya tidak ada, nilai lama dipertahankan. `delete_placement=ya` menghapus penempatan yang cocok hanya jika belum mempunyai riwayat (`PublicChangeEvent`, `VerificationLog`, atau `Rating`); penempatan berriwayat harus ditutup dengan `effective_to`.
- Setiap impor sukses mencatat satu entri audit `spots_csv_imported` berisi jumlah gedung/titik/penempatan yang dibuat, diperbarui, dihapus, atau tetap.

## Upgrade dan rollback

1. Cadangkan basis data dan folder unggahan terlebih dahulu.
2. Pasang dependensi dari lockfile dengan hash: `pip install --require-hashes -r requirements.txt`.
3. Jalankan test yang relevan (`python -m pytest -q tests`; lihat README untuk test PostgreSQL).
4. Deploy kode baru dan start ulang proses. Saat start, aplikasi menjalankan `create_all`, migrasi idempoten di `schema_migrations`, dan seed data referensi.
5. Periksa `/health`, log startup, dan halaman admin.

Untuk rollback: hentikan aplikasi, kembalikan kode versi sebelumnya, dan pulihkan backup basis data bila perubahan skema tidak kompatibel dengan kode lama. Jangan menyunting tabel `schema_migrations` secara manual.

## Pemecahan masalah

| Gejala | Penyebab yang perlu diperiksa | Tindakan |
|---|---|---|
| Start gagal dengan `Konfigurasi tidak valid` | Nilai variabel lingkungan tidak memenuhi aturan validasi | Baca daftar masalah pada pesan, perbaiki nilainya, start ulang |
| Start gagal dengan `Direktori ... tidak dapat ditulis` | `UPLOAD_DIR` atau folder basis data SQLite tidak dapat dibuat/ditulis oleh proses aplikasi | Periksa path, izin tulis user layanan, dan apakah volume sudah terpasang; start ulang |
| Start gagal karena fallback diblokir | `DATABASE_URL` tidak terjangkau sedangkan `ALLOW_DATABASE_FALLBACK=0` | Periksa jaringan, host, port, dan kredensial basis data; sengaja set `ALLOW_DATABASE_FALLBACK=1` hanya bila memang mau memakai SQLite lokal |
| Log memperingatkan aplikasi memakai SQLite lokal | `DATABASE_URL` eksternal tidak terjangkau dan fallback diizinkan | Perbaiki koneksi basis data; di produksi pertimbangkan `ALLOW_DATABASE_FALLBACK=0` |
| Peringatan `TRUSTED_PROXIES kosong` | Reverse proxy tidak dideklarasikan | Isi `TRUSTED_PROXIES` dengan IP peer proxy, lalu start ulang |
| Pengguna mendapat HTTP 429 | Batas laju terlampaui | Periksa `RATE_LIMIT_*`, `RATE_LIMIT_WINDOW_MINUTES`, dan `TRUSTED_PROXIES`; tunggu jendela waktu berakhir |
| Log memperingatkan `Pembatas laju tidak dapat memeriksa penyimpanan bersama` | Tabel `rate_limit_buckets` tidak dapat dibaca/ditulis atau basis data sedang bermasalah; pembatas fail-open agar form tetap bisa dipakai | Periksa koneksi basis data dan pastikan migrasi `0007_rate_limit_buckets` sudah diterapkan; perbaiki penyebabnya agar batas laju aktif kembali |
| `database is locked` pada SQLite | Ada beberapa proses/worker menulis ke berkas SQLite yang sama | Jalankan satu proses, atau pindah ke PostgreSQL |
| `/health` gagal atau HTTP 500 | Basis data tidak dapat dijangkau atau query gagal | Periksa layanan basis data, `DATABASE_URL`, dan log aplikasi |
| Foto mengembalikan 404 padahal rating/titik ada | `UPLOAD_DIR` salah, volume tidak terpasang, atau backup tidak sinkron dengan basis data | Periksa path dan izin `UPLOAD_DIR`; pulihkan basis data dan folder unggahan dari titik backup yang sama |
| Perubahan data tidak tampil setelah deploy | Proses lama masih berjalan atau cache/CDN menyimpan halaman | Pastikan proses baru sudah menggantikan proses lama dan periksa header cache halaman akun/admin (`no-store`) |
| Impor CSV ditolak dengan `Baris N: ...` | Ada baris yang tidak lolos validasi atau kolom header tidak sesuai | Perbaiki baris bernomor lalu unggah ulang; tidak ada perubahan yang tersimpan dari berkas yang ditolak |

## Daftar periksa sebelum go-live

- [ ] HTTPS aktif di reverse proxy/platform; `COOKIE_SECURE=1`.
- [ ] `APP_ENV=production`, `DATABASE_URL` benar, `ALLOW_DATABASE_FALLBACK=0`, `ALLOW_DEMO_ACCOUNTS=0`, `RATE_LIMIT_ENABLED=1`, `FLASH_SECRET` acak minimal 32 karakter (lihat `.env.production.example`).
- [ ] `python -m app.backup backup` berjalan, `python -m app.backup verify` melaporkan backup valid, `prune --keep N` diuji tidak menghapus backup terbaru, dan `restore` dari salinannya sudah diuji pada data uji.
- [ ] `python -m app.verify_deploy https://domainanda` lulus semua pemeriksaan setelah deploy.
- [ ] `TRUSTED_PROXIES` berisi IP peer proxy yang dikendalikan.
- [ ] `UPLOAD_DIR` dan folder basis data berada di volume persisten dengan izin tulis yang tepat; aplikasi gagal cepat bila direktori tidak dapat ditulis.
- [ ] Admin pertama dibuat lewat `python -m app.cli create-admin`; akun demo tidak ada.
- [ ] `python -m app.cli cleanup` berjalan (manual atau terjadwal) dengan environment yang sama dan melaporkan jumlah pembersihan.
- [ ] Pemantauan memanggil `/health` dan log dikumpulkan ke luar proses.
- [ ] Semua worker aplikasi memakai `DATABASE_URL` yang sama sehingga tabel `rate_limit_buckets` dan batas laju berlaku bersama; jangan menjalankan beberapa worker SQLite tanpa memahami bahwa penulisan tetap diserialisasi basis data.
- [ ] Data contoh sudah diganti data terverifikasi (dapat memakai impor CSV admin `/admin/import/spots` setelah format dan isinya diperiksa), dan kebijakan penyedia tile peta ditinjau.
