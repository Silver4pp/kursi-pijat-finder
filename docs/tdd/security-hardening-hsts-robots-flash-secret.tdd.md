# Laporan Bukti TDD — Hardening HSTS, FLASH_SECRET, robots.txt, dan Audit CI

Tanggal: 2026-12-27
Baseline: `4828528`

## Sumber rencana

Temuan audit Phase 1 keamanan:

- **S-01** (dependency, MODERATE): Pillow 13.0.0 terkena CVE-2026-137940 tanpa
  rilis perbaikan; aplikasi tidak memakai `ImageMath` dan menolak unggahan TIFF,
  tetapi step `pip_audit --strict` di CI akan gagal.
- **S-02** (LOW–MEDIUM): middleware keamanan belum mengirim
  `Strict-Transport-Security` di production.
- **S-03** (LOW): `FLASH_SECRET` di production hanya dicek tidak kosong, belum
  ada batas panjang minimal.
- **S-04** (LOW): `robots.txt` belum melarang `/akun` dan `/photos`.

## User journeys

1. Sebagai operator, saya ingin browser selalu memaksa HTTPS setelah kunjungan
   pertama di production, sehingga kunjungan berikutnya tidak bisa
   di-downgrade ke HTTP.
2. Sebagai operator, saya ingin aplikasi menolak menyala di production bila
   `FLASH_SECRET` terlalu pendek, sehingga tanda tangan cookie flash tidak mudah
   ditebak.
3. Sebagai operator, saya ingin halaman akun dan URL foto tidak dirayapi mesin
   pencari.
4. Sebagai maintainer, saya ingin CI tetap hijau selama CVE Pillow belum punya
   rilis perbaikan, dengan pengecualian yang terdokumentasi dan mudah dihapus.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| S-02 | Middleware menambahkan `Strict-Transport-Security: max-age=31536000; includeSubDomains` saat `config.IS_PRODUCTION` (`app/main.py:143-146`) | `pytest -q tests/test_config.py tests/test_app.py -k 'robots or hsts or flash_secret or insecure_production or rate_limit_disabled'` | `test_security_headers_include_hsts_only_in_production`: `KeyError: 'strict-transport-security'` | 1 passed |
| S-03 | `config.py` menambahkan `FLASH_SECRET_MIN_LENGTH = 32` dan menolak secret lebih pendek di production (`app/config.py:68`, `app/config.py:140-144`); dokumentasi README dan `.env.example` diperbarui; fixture test production memakai secret 34 karakter | sama | `test_runtime_config_rejects_short_flash_secret_in_production`: tidak ada problem `FLASH_SECRET` dengan angka `32` | 1 passed |
| S-04 | `robots.txt` menambahkan `Disallow: /akun` dan `Disallow: /photos` (`app/routes/public.py:26-29`) | sama | `test_health_and_robots`: `'Disallow: /akun'` tidak ada di respons | 1 passed |
| S-01 | CI menambahkan `--ignore-vuln CVE-2026-137940` pada kedua perintah `pip_audit` dengan komentar alasan dan syarat penghapusan (`.github/workflows/ci.yml:38-47`) | `pip_audit -r requirements.txt --strict --ignore-vuln CVE-2026-137940` dan versi `requirements-dev.txt` | `pip_audit` tanpa flag: exit 1, `pillow 13.0.0 CVE-2026-137940` | kedua perintah exit 0, `No known vulnerabilities found, 1 ignored` |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Respons non-production tidak mengirim HSTS | `tests/test_app.py::test_security_headers_include_hsts_only_in_production` | integration | PASS | pytest target |
| 2 | Respons production mengirim HSTS dengan nilai yang diharapkan | `tests/test_app.py::test_security_headers_include_hsts_only_in_production` | integration | PASS | pytest target |
| 3 | Production menolak `FLASH_SECRET` lebih pendek dari 32 karakter | `tests/test_config.py::test_runtime_config_rejects_short_flash_secret_in_production` | unit | PASS | pytest target |
| 4 | Production menerima `FLASH_SECRET` 32+ karakter | `tests/test_config.py::test_runtime_config_rejects_short_flash_secret_in_production`, `tests/test_config.py::test_runtime_config_requires_flash_secret_in_production` | unit | PASS | pytest target |
| 5 | `robots.txt` melarang `/admin`, `/akun`, dan `/photos` | `tests/test_app.py::test_health_and_robots` | integration | PASS | pytest target |
| 6 | Validasi production lain tetap berjalan | `tests/test_config.py::test_runtime_config_rejects_rate_limit_disabled_in_production`, `tests/test_app.py::test_runtime_config_blocks_insecure_production` | unit/integration | PASS | pytest target |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing tests --no-header -p no:cacheprovider`
  → **293 passed, 7 skipped**, coverage **100%** (2442 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  → **300 passed**.
- `ruff check .` → bersih; `ruff format --check .` → 41 file terformat.
- `pip_audit` dengan `--ignore-vuln CVE-2026-137940` → exit 0 pada
  `requirements.txt` dan `requirements-dev.txt`; Pillow masih 13.0.0 dan belum
  ada rilis perbaikan di PyPI saat audit. Tindak lanjut 2027-01-03: Pillow
  dinaikkan ke 13.1.0 dan `--ignore-vuln` dihapus dari CI (commit `de521e7`);
  `pip_audit --strict` kini exit 0 tanpa ignore.
- Gap: HSTS hanya digerakkan flag `IS_PRODUCTION`, belum diuji lewat HTTPS
  sungguhan di reverse proxy; `robots.txt` hanya panduan crawl, bukan kontrol
  akses.

## Merge evidence

Perubahan kode, test, workflow CI, dan dokumentasi dikomit pada branch
`silver4sh-dev`; laporan TDD ini dikomit terpisah setelahnya. Commit baru belum
di-push.
