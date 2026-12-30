# Laporan Bukti TDD — Suite E2E Playwright untuk Alur Kritis

Tanggal: 2026-12-30
Baseline: `709f6e5`

## Sumber rencana

Permintaan pengguna untuk menambahkan suite E2E Playwright guna menguji alur
kritis aplikasi: login staf, usulan perubahan titik dengan foto, persetujuan
admin, rating pengguna, dan persetujuan rating admin. Tidak ada perubahan kode
produksi pada pekerjaan ini; yang ditambahkan adalah harness test, marker
pytest, job CI, dan dokumentasi.

Ruang lingkup:

- `tests/e2e/conftest.py` menjalankan Uvicorn sungguhan lewat subprocess pada
  database SQLite, folder unggahan, dan port bebas sementara; menunggu
  `GET /health`; lalu menutup proses dan menghapus folder setelah sesi.
- Chromium Playwright dijalankan headless; dialog `confirm` otomatis diterima.
- Marker `e2e` didaftarkan di `tests/pytest.ini` dan dikecualikan dari
  `addopts` default (`-m "not e2e"`), sehingga `pytest tests` tidak memerlukan
  Playwright/Chromium.
- Job CI baru `e2e` memasang dependensi terkunci, Chromium `--with-deps`, lalu
  menjalankan `python -m pytest -q -m e2e tests/e2e`.

## User journeys

1. Sebagai petugas `data_entry`, saya masuk, membuka `/internal`, mengirim
   usulan perubahan titik existing lengkap dengan foto publik, dan melihat
   flash bahwa usulan menunggu pemeriksaan admin.
2. Sebagai admin, saya melihat pratinjau foto usulan di halaman pemeriksaan,
   memilih perubahan nyata di lapangan, dan menyetujui usulan hingga data serta
   foto tampil di halaman publik titik.
3. Sebagai pengguna publik yang masuk, saya mengirim rating pada titik yang
   dapat dinilai dan melihat status menunggu pemeriksaan.
4. Sebagai admin, saya menyetujui rating di antrean `/admin`, lalu pengguna
   melihat ratingnya sudah disetujui dan dihitung.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| 1 | Tambah fixture server subprocess + Playwright dan dua test alur kritis di `tests/e2e/` | `python -m pytest -m e2e tests/e2e -q` | Test alur rating gagal karena locator `.notice` ambigu (2 elemen, 1 tersembunyi); alur usulan+foto lulus | Setelah locator dipersempit ke `p.notice` yang berisi status menunggu, **2 passed** |
| 2 | Kecualikan marker `e2e` dari default suite lewat `tests/pytest.ini` | `python -m pytest -q tests` | — | **324 passed, 7 skipped, 2 deselected**; coverage tetap **100%** |
| 3 | Tambah job CI `e2e` di `.github/workflows/ci.yml` | `python -m ruff check .` + `ruff format --check .` | — | bersih, 49 file terformat |
| 4 | Dokumentasikan cara menjalankan E2E di README dan perbarui gap audit | pemeriksaan manual diff | — | pembaca dapat memasang Chromium dan menjalankan `pytest -m e2e tests/e2e` |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Petugas dapat login, mengirim usulan perubahan titik dengan foto publik, admin melihat pratinjau foto, menyetujui sebagai perubahan lapangan, lalu halaman publik menampilkan patokan baru, peristiwa riwayat, dan foto yang benar-benar termuat | `tests/e2e/test_critical_flows.py:28` `test_staff_proposal_with_photo_is_approved_and_published` | E2E browser | PASS | `pytest -m e2e tests/e2e -q` |
| 2 | Pengguna dapat login, mengirim rating dengan tanggal valid dan bintang satu area, melihat status menunggu, admin menyetujui dari antrean, lalu halaman rating menampilkan status sudah disetujui dan dihitung | `tests/e2e/test_critical_flows.py:82` `test_user_rating_is_approved_by_admin_and_counted` | E2E browser | PASS | `pytest -m e2e tests/e2e -q` |
| 3 | `pytest tests` default tidak memilih test `e2e` sehingga tidak memerlukan Playwright | `tests/pytest.ini` (`addopts` dan `markers`) | konfigurasi | PASS | `pytest -q tests` menampilkan `2 deselected` |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing tests`
  -> **324 passed, 7 skipped, 2 deselected**, coverage **100%** (2543 statement, 0 miss).
- `D:\Work\virtual\Scripts\python.exe -m pytest -m e2e tests/e2e -q`
  -> **2 passed** (Chromium headless; server Uvicorn subprocess).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  -> **331 passed, 2 deselected** (PostgreSQL 16.9 port 5433).
- `ruff check .` -> bersih; `ruff format --check .` -> 49 file terformat.
- `requirements-dev.in` / `requirements-dev.txt` menambahkan `playwright>=1.66,<2.0`
  dengan lock `playwright==1.66.1` dan `greenlet==3.5.6` (hash dari PyPI).
- Gap yang disengaja: suite E2E hanya mencakup dua alur kritis di atas, bukan
  seluruh halaman; job CI `e2e` belum dijalankan di GitHub pada sesi ini
  (verifikasi CI remote menunggu push).
