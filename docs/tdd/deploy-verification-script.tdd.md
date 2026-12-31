# Laporan Bukti TDD — Skrip Verifikasi Pascadeploy

Tanggal: 2026-12-31
Baseline: `894c983`
Tindak lanjut: bagian go-live pada `docs/audit/2026-12-31-production-readiness.md`

## Sumber rencana

Tindak lanjut pilihan pengguna setelah backup/restore dan template produksi:
menyediakan skrip operator `python -m app.verify_deploy <base-url>` agar smoke
test pascadeploy (health, halaman publik, redirect halaman privat, robots.txt,
header keamanan, HSTS, cache-control admin) dapat dijalankan berulang dan
memberi kode keluar non-nol saat ada pemeriksaan gagal.

## User journeys

1. Sebagai operator, saya ingin menjalankan satu perintah terhadap URL target
   dan langsung mendapat daftar pemeriksaan yang lulus/gagal, sehingga tahu
   apakah deploy sehat tanpa menebak-nebak lewat browser.
2. Sebagai operator, saya ingin target HTTP ditolak secara bawaan agar tidak
   tanpa sengaja menganggap deployment tanpa TLS sebagai lolos verifikasi.
3. Sebagai operator, saya ingin pesan kegagalan menyebut pemeriksaan mana yang
   salah (status HTTP, jalur robots yang belum diblokir, header yang hilang,
   HSTS, atau cache-control) agar bisa langsung diperbaiki.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| 1 | Menulis `tests/test_verify_deploy.py` untuk urutan pemeriksaan, penolakan URL, kegagalan koneksi, validasi health/robots/redirect/header/CSP/no-store/HSTS, koneksi HTTP/HTTPS nyata ke server lokal, serta CLI dan entrypoint modul | `pytest -q tests/test_verify_deploy.py` | Collection gagal: `ImportError: cannot import name 'verify_deploy' from 'app'` | **18 passed** setelah implementasi dan penambahan test cabang |
| 2 | Implementasi `app/verify_deploy.py`: parsing & validasi URL, `_get` via `http.client`, pemeriksaan `/health`, `/`, `/masuk`, `/robots.txt`, `/admin`, `/internal`, header keamanan + CSP, HSTS untuk HTTPS, `Cache-Control` admin, output `[OK]`/`[GAGAL]` dan kode keluar | `pytest -q tests/test_verify_deploy.py --cov=app.verify_deploy --cov-report=term-missing -p no:cacheprovider` | Sama seperti di atas | **18 passed**, coverage `app/verify_deploy.py` **100%** (164 statement, 0 miss) |
| 3 | Memperbarui `README.md`, `docs/OPERATIONS.md` (bagian smoke test + checklist go-live), dan risiko sisa di `docs/audit/2026-12-31-production-readiness.md` | Review dokumen | — | Dokumentasi sesuai perilaku kode |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Target HTTP lolos dengan `--allow-http`, memeriksa urutan dan kumpulan jalur yang benar, lalu semua pemeriksaan lulus | `tests/test_verify_deploy.py` `test_verify_passes_http_when_explicitly_allowed` | unit (HTTP dimock) | PASS | pytest target |
| 2 | Target HTTP ditolak secara bawaan; hanya pemeriksaan `https` yang gagal | `tests/test_verify_deploy.py` `test_verify_requires_https_by_default` | unit | PASS | pytest target |
| 3 | Target HTTPS menghasilkan pemeriksaan `hsts`; header HSTS yang hilang menggagalkan `hsts` | `tests/test_verify_deploy.py` `test_verify_https_requires_hsts_header` | unit | PASS | pytest target |
| 4 | Kegagalan health (500), login (404), robots tidak lengkap, redirect salah, header keamanan hilang, health body kosong, dan robots 500 dilaporkan dengan detail yang dapat ditindaklanjuti | `tests/test_verify_deploy.py` `test_verify_reports_actionable_failures` | unit | PASS | pytest target |
| 5 | CSP tanpa direktif lengkap dan `/admin` tanpa `Cache-Control: no-store` masing-masing menggagalkan pemeriksaan terkait | `tests/test_verify_deploy.py` `test_verify_reports_missing_csp_directive_and_cache_control` | unit | PASS | pytest target |
| 6 | `/health` non-JSON, field `database` hilang, dan `status` bukan `ok` ditolak dengan detail yang menyebut masalahnya | `tests/test_verify_deploy.py` `test_verify_reports_invalid_health_json` | unit | PASS | pytest target |
| 7 | Response `/` non-200 menggagalkan `security_headers` dan HSTS ikut gagal karena header tidak tersedia | `tests/test_verify_deploy.py` `test_verify_reports_non_200_home_as_security_header_failure` | unit | PASS | pytest target |
| 8 | URL kosong, skema bukan http/https, host kosong, kredensial di URL, path, dan query ditolak dengan pesan yang sesuai | `tests/test_verify_deploy.py` `test_verify_rejects_unsupported_base_urls` (6 kasus) | unit | PASS | pytest target |
| 9 | Kegagalan koneksi dilaporkan sebagai satu pemeriksaan `koneksi` yang gagal | `tests/test_verify_deploy.py` `test_verify_reports_connection_errors_as_single_failure` | unit | PASS | pytest target |
| 10 | `_connect` membuat koneksi HTTPS/HTTP sesuai skema dan menolak skema lain | `tests/test_verify_deploy.py` `test_connect_builds_http_and_https_connections_and_rejects_other_schemes` | unit | PASS | pytest target |
| 11 | `_get` benar-benar melakukan HTTP GET ke server lokal sungguhan dan menormalkan nama header ke huruf kecil | `tests/test_verify_deploy.py` `test_get_fetches_real_http_target_with_lowercased_headers` | integration (server lokal) | PASS | pytest target |
| 12 | CLI mencetak `[OK]`/`[GAGAL]`, ringkasan kegagalan ke stderr, kode keluar 1/0, dan kode 1 untuk URL tidak valid | `tests/test_verify_deploy.py` `test_main_prints_checks_and_exit_codes` | unit | PASS | pytest target |
| 13 | Menjalankan modul lewat `python -m app.verify_deploy` mengembalikan kode keluar dari `main()` | `tests/test_verify_deploy.py` `test_verify_module_entrypoint_exits_with_status` | unit | PASS | pytest target |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing -p no:cacheprovider tests`
  -> **371 passed, 8 skipped, 2 deselected**, coverage **100%** (2957 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  -> **379 passed, 2 deselected** (PostgreSQL 16.9 port 5433).
- `D:\Work\virtual\Scripts\python.exe -m pytest -q -m e2e tests/e2e -p no:cacheprovider`
  -> **2 passed**.
- `ruff check .` bersih; `ruff format --check .` -> 59 file terformat.
- Gap yang disengaja:
  - Verifikasi HTTPS dengan sertifikat nyata dan reverse proxy target belum
    dijalankan di sini; test HTTPS hanya memeriksa konstruksi koneksi dan
    pemeriksaan header dengan response yang dimock. Operator tetap menjalankan
    `python -m app.verify_deploy https://domainanda` di server target.
  - Skrip tidak login sebagai admin dan tidak memeriksa alur terautentikasi;
    pemeriksaan itu tetap langkah manual di `docs/OPERATIONS.md`.
  - Skrip tidak mengikuti redirect dan memeriksa respons awal apa adanya
    (redirect `/admin` dan `/internal` diharapkan `303` ke `/masuk`).
