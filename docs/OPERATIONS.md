# Panduan Operasional

Dokumen ini untuk operator yang menjalankan `kursi-pijat-finder` di server atau layanan hosting. Semua nama variabel lingkungan merujuk ke tabel konfigurasi di [README](../README.md#konfigurasi); berkas `.env` tidak dibaca otomatis oleh aplikasi.

## Ringkasan komponen

- **Proses aplikasi**: satu proses Uvicorn/FastAPI (`app.main:app`). Aplikasi menyimpan pembatas laju (`RATE_LIMIT_*`) di memori proses, jadi jalankan satu worker kecuali Anda mengganti penyimpanan pembatas laju atau menerima bahwa batas berlaku per worker.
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

Jika `/health` mengembalikan HTTP 500, periksa koneksi basis data dari mesin yang sama dan log aplikasi. Pemeriksaan ringan seusai deploy:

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

Pembersihan berjalan **hanya saat lifespan startup** (setiap aplikasi dinyalakan atau di-restart), bukan lewat penjadwal latar belakang:

- Sesi login yang sudah kedaluwarsa dihapus.
- Subjek anonim tanpa rating yang tidak aktif lebih dari 365 hari dihapus; subjek anonim yang masih memiliki rating dipertahankan agar riwayat moderasi tetap utuh.
- Foto usulan berstatus `submitted` yang lebih tua dari `STAGED_PHOTO_TTL_DAYS` dihapus, dan referensinya di usulan dikosongkan.

Untuk deployment yang berjalan lama tanpa restart, jadwalkan restart berkala (misalnya saat jendela pemeliharaan) atau jalankan proses setara di luar aplikasi bila pembersihan rutin dibutuhkan. Aplikasi tidak menyediakan cron internal.

## Membuat admin pertama

Aplikasi tidak membuat akun apa pun saat seed kecuali `ALLOW_DEMO_ACCOUNTS=1`. Buat admin pertama dari terminal interaktif dengan environment basis data yang sama dengan server:

```powershell
& "$venv\Scripts\python.exe" -m app.cli create-admin --name "Admin" --email admin@domainanda
```

Perintah meminta kata sandi dua kali; kata sandi tidak pernah diterima lewat argumen. Email yang sudah terdaftar ditolak tanpa mengubah kata sandinya. Di produksi, pastikan `DATABASE_URL` dan `APP_ENV` sudah benar sebelum menjalankan perintah ini.

`create-admin` memakai guard yang sama dengan startup server: perintah menolak berjalan dan mencetak `Konfigurasi tidak valid` bila konfigurasi runtime tidak memenuhi aturan produksi, dan menolak berjalan bila `DATABASE_URL` eksternal tidak terjangkau sementara `ALLOW_DATABASE_FALLBACK=0`. Bila fallback SQLite diizinkan, perintah mencetak peringatan ke stderr sebelum meminta kata sandi. Pemeriksaan ini berjalan sebelum prompt sehingga admin tidak pernah dibuat di basis data yang salah.

## Pencadangan dan pemulihan

Cadangkan **basis data dan `UPLOAD_DIR` bersama-sama** pada titik waktu yang berdekatan. Basis data menyimpan nama berkas foto; memulihkan salah satunya saja dapat menghasilkan foto 404 atau berkas yatim.

### SQLite

Basis data SQLite berjalan dalam mode WAL, sehingga saat aplikasi aktif ada berkas `app.db`, `app.db-wal`, dan `app.db-shm`. Pilihan aman:

- Hentikan aplikasi, lalu salin berkas basis data (`app.db`, dan `app.db-wal` bila masih ada) serta folder unggahan.
- Atau saat aplikasi berjalan, gunakan API backup SQLite agar snapshot konsisten:

```powershell
& "$venv\Scripts\python.exe" -c "import sqlite3; src=sqlite3.connect('data/app.db'); dst=sqlite3.connect('backup/app-20260101.db'); src.backup(dst); dst.close(); src.close()"
```

Buat folder tujuan lebih dulu karena SQLite tidak membuat folder induk secara otomatis, misalnya `New-Item -ItemType Directory -Force backup`, lalu jalankan perintah di atas. Salin juga `UPLOAD_DIR` (misalnya dengan `robocopy` atau alat backup volume) pada waktu yang berdekatan.

Untuk memulihkan: hentikan aplikasi, letakkan kembali berkas basis data hasil backup, hapus berkas `app.db-wal` dan `app.db-shm` lama agar tidak tercampur dengan snapshot, pulihkan folder unggahan, lalu nyalakan aplikasi dan periksa `/health`. Skema dan migrasi ringan akan diterapkan otomatis bila perlu.

### PostgreSQL/Supabase

Gunakan `pg_dump` dengan connection string biasa (`postgresql://...`), bukan skema SQLAlchemy `postgresql+psycopg://`:

```powershell
pg_dump --format=custom --file=backup/kpf-20260101.dump "postgresql://USER:PASSWORD@HOST:5432/DATABASE"
```

Untuk memulihkan, hentikan aplikasi, pulihkan dump ke basis data target dengan `pg_restore`, pulihkan juga folder unggahan, lalu jalankan aplikasi dan periksa `/health`. Aplikasi tidak menyediakan migrasi balik (*down migration*); bila rollback kode membutuhkan skema lama, pulihkan backup basis data yang sesuai.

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
| `database is locked` pada SQLite | Ada beberapa proses/worker menulis ke berkas SQLite yang sama | Jalankan satu proses, atau pindah ke PostgreSQL |
| `/health` gagal atau HTTP 500 | Basis data tidak dapat dijangkau atau query gagal | Periksa layanan basis data, `DATABASE_URL`, dan log aplikasi |
| Foto mengembalikan 404 padahal rating/titik ada | `UPLOAD_DIR` salah, volume tidak terpasang, atau backup tidak sinkron dengan basis data | Periksa path dan izin `UPLOAD_DIR`; pulihkan basis data dan folder unggahan dari titik backup yang sama |
| Perubahan data tidak tampil setelah deploy | Proses lama masih berjalan atau cache/CDN menyimpan halaman | Pastikan proses baru sudah menggantikan proses lama dan periksa header cache halaman akun/admin (`no-store`) |

## Daftar periksa sebelum go-live

- [ ] HTTPS aktif di reverse proxy/platform; `COOKIE_SECURE=1`.
- [ ] `APP_ENV=production`, `DATABASE_URL` benar, `ALLOW_DATABASE_FALLBACK=0`, `ALLOW_DEMO_ACCOUNTS=0`, `RATE_LIMIT_ENABLED=1`, `FLASH_SECRET` acak minimal 32 karakter.
- [ ] `TRUSTED_PROXIES` berisi IP peer proxy yang dikendalikan.
- [ ] `UPLOAD_DIR` dan folder basis data berada di volume persisten dengan izin tulis yang tepat; aplikasi gagal cepat bila direktori tidak dapat ditulis.
- [ ] Admin pertama dibuat lewat `python -m app.cli create-admin`; akun demo tidak ada.
- [ ] Backup basis data dan folder unggahan berjalan, dan prosedur pemulihan sudah pernah diuji.
- [ ] Pemantauan memanggil `/health` dan log dikumpulkan ke luar proses.
- [ ] Hanya satu worker aplikasi yang berjalan (pembatas laju masih in-memory).
- [ ] Data contoh sudah diganti data terverifikasi, dan kebijakan penyedia tile peta ditinjau.
