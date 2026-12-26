# Laporan Bukti TDD — Penempatan Pengganti Mulai Sehari Setelah `effective_to`

Tanggal: 2026-12-26
Baseline: `0f06626`

## Sumber rencana

Keputusan pengguna untuk audit **R-4**: penempatan pengganti pada aksi `replace`
mulai berlaku di `effective_to + 1` agar tidak ada dua penempatan aktif pada
tanggal yang sama (`Placement.is_active` inklusif terhadap `effective_to`,
`app/models.py:264-284`).

## User journeys

1. Sebagai pengunjung, saya tidak melihat dua penempatan kursi aktif sekaligus
   pada tanggal pergantian; penempatan lama berakhir di `effective_to` dan
   pengganti mulai sehari setelahnya.
2. Sebagai admin, persetujuan usulan `replace` tetap mencatat tanggal berakhir
   penempatan lama dan menautkan penempatan pengganti dengan benar.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| R-4 | `apply_placement_change` memakai `replacement_start = effective_to + timedelta(days=1)` untuk `_create_placement` (`app/services.py:875-881`) | `pytest -q tests/test_app.py -k "placement_replacement_requires_approval"` | 1 failed: `assert date(2026, 11, 10) == date(2026, 11, 11)` pada `tests/test_app.py:4710` | 1 passed |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Penempatan lama berakhir di `effective_to` (10-11-2026), penempatan pengganti mulai 11-11-2026, dan hanya pengganti yang aktif | `tests/test_app.py:4619` `test_placement_replacement_requires_approval_and_retires_old_placement` | integration | PASS | pytest target |
| 2 | Event publik dan status usulan tetap tercatat pada tanggal berakhir penempatan lama | test yang sama (`tests/test_app.py:4724-4730`) | integration | PASS | pytest target |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing tests --no-header -p no:cacheprovider`
  → **285 passed, 6 skipped**, coverage **100%** (2420 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  → **291 passed**.
- `ruff check .` → bersih; `ruff format --check .` → 37 file terformat.
- `PublicChangeEvent.effective_date` tetap memakai `effective_to` karena event
  mencatat berakhirnya penempatan lama; tanggal mulai pengganti tersimpan di
  `Placement.effective_from`.

## Merge evidence

Perubahan kode dan test di-commit pada branch `silver4sh-dev` di `8dee781`
(`fix: start replacement placement after previous effective_to`);
laporan TDD ini di-commit terpisah setelahnya. Commit R-4 belum di-push.
