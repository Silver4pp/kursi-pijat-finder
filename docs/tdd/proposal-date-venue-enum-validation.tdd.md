# Laporan Bukti TDD — Validasi Tanggal Usulan, Venue Terbit, dan Enum di Service

Tanggal: 2026-12-27
Baseline: `7b8689e`

## Sumber rencana

Temuan audit Phase 2 fitur:

- **F-01** (MEDIUM): `checked_date` dan `source_published_date` masa depan
  diterima di route internal (`app/routes/internal.py`) dan validator service
  (`app/services.py`), sehingga penempatan baru tidak langsung aktif dan
  `last_verified_at`/`PublicChangeEvent.effective_date` bisa berada di masa
  depan. `effective_to` masa depan tetap diizinkan karena penjadwalan
  penutupan memang by-design.
- **F-02** (MEDIUM): usulan `create_location` menampilkan dan menerima venue
  yang belum dipublikasikan (`is_published=False`), melanggar kebijakan R-7
  bahwa usulan dan persetujuan hanya untuk data yang sudah terbit.
- **F-03** (MEDIUM): validator service hanya memeriksa panjang teks dan
  `photo.intended_use`; enum `existence_status`, `venue.category`,
  `cost_type`, `tariff_type`, `payment_methods`, `check_method`, dan
  `confidence` hanya divalidasi di route. Jalur apply admin memuat ulang
  payload JSON dari DB lalu memanggil validator service, sehingga payload
  tersimpan dengan enum tak dikenal bisa lolos sampai gagal di DB.

## User journeys

1. Sebagai petugas, saya ingin usulan dengan tanggal pemeriksaan atau tanggal
   terbit sumber di masa depan ditolak dengan pesan jelas, sehingga data
   verifikasi dan penempatan tidak mencatat waktu yang belum terjadi.
2. Sebagai petugas, saya ingin dropdown dan endpoint usulan hanya menawarkan
   venue yang sudah dipublikasikan, sehingga draf usulan tidak membocorkan
   venue tersembunyi.
3. Sebagai admin, saya ingin payload usulan yang tersimpan dengan enum tak
   dikenal ditolak oleh validator service sebelum menyentuh database, baik
   saat submit maupun saat apply.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| F-01 | `services.validate_date_not_future` (`app/services.py:474-482`) dipakai di validator service (`app/services.py:526-527`, `:548`) dan route internal (`app/routes/internal.py:62-67`, `:280-285`) | `pytest -q tests/test_app.py::test_internal_proposals_reject_future_checked_and_source_dates tests/test_services.py::test_payload_validators_reject_invalid_and_future_dates` | 2 test gagal: respons 302/200 (tidak ditolak) dan validator tidak melempar `ValueError` | 2 passed |
| F-02 | `new_proposal` memfilter `Venue.is_published.is_(True)` (`app/routes/internal.py:196-201`); `create_proposal` menolak venue unpublished (`app/routes/internal.py:234-237`); `apply_create_location` menolak venue unpublished dengan `ValueError` (`app/services.py:713-715`) | `pytest -q tests/test_app.py::test_new_proposal_only_lists_and_accepts_published_existing_venues tests/test_services.py::test_apply_create_location_rejects_unpublished_existing_venue` | 2 test gagal: opsi venue masih muncul / respons bukan 400 / apply tidak melempar `ValueError` | 2 passed |
| F-03 | Konstanta enum dipusatkan di `app/services.py:117-132` (`CATEGORY_LABELS`, `EXISTENCE_STATUSES`, `TARIFF_TYPES`, `CONFIDENCE_LEVELS`); `app/web.py:34,47` mendelegasikan; validator service memeriksa seluruh enum lewat `_validate_choice`, `_validate_payment_methods`, `_validate_placement_codes` (`app/services.py:467-570`); route internal memakai konstanta yang sama (`app/routes/internal.py:69-80`) | `pytest -q tests/test_services.py::test_payload_validators_reject_unknown_enums tests/test_services.py::test_apply_proposal_rejects_invalid_stored_enum tests/test_services.py::test_payload_validators_reject_malformed_sections` | 16 test (15 parameter enum + 1 apply) gagal: validator tidak melempar `ValueError` | 17 passed |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Usulan baru dan usulan update menolak `checked_date` masa depan dengan HTTP 400 dan pesan jelas | `tests/test_app.py::test_internal_proposals_reject_future_checked_and_source_dates` | integration | PASS | pytest target |
| 2 | Usulan baru menolak `source_published_date` masa depan dengan HTTP 400 | `tests/test_app.py::test_internal_proposals_reject_future_checked_and_source_dates` | integration | PASS | pytest target |
| 3 | Penolakan tanggal masa depan tidak membuat `ChangeRequest` baru | `tests/test_app.py::test_internal_proposals_reject_future_checked_and_source_dates` | integration | PASS | pytest target |
| 4 | Validator service menolak tanggal tidak valid dan tanggal masa depan (`checked_date`, `source_published_date`) | `tests/test_services.py::test_payload_validators_reject_invalid_and_future_dates` | unit | PASS | pytest target |
| 5 | `effective_to` masa depan tetap diterima; hanya format tidak valid yang ditolak | `tests/test_services.py::test_payload_validators_reject_invalid_and_future_dates`, `tests/test_app.py` penempatan existing | unit/integration | PASS | pytest target + full suite |
| 6 | Daftar venue di form usulan baru tidak menampilkan venue unpublished | `tests/test_app.py::test_new_proposal_only_lists_and_accepts_published_existing_venues` | integration | PASS | pytest target |
| 7 | POST usulan baru dengan `existing_venue_id` unpublished ditolak 400 dan tidak membuat `ChangeRequest` | `tests/test_app.py::test_new_proposal_only_lists_and_accepts_published_existing_venues` | integration | PASS | pytest target |
| 8 | Apply `create_location` menolak venue lama yang sudah tidak dipublikasikan | `tests/test_services.py::test_apply_create_location_rejects_unpublished_existing_venue` | unit | PASS | pytest target |
| 9 | Validator `create_location` menolak `venue.category`, `spot.existence_status`, `cost_type`, `tariff_type`, `payment_methods` (nilai asing dan tipe salah), `check_method`, `confidence` tak dikenal | `tests/test_services.py::test_payload_validators_reject_unknown_enums` | unit | PASS | pytest target |
| 10 | Validator `spot_update` menolak `existence_status`, `check_method`, `confidence` tak dikenal | `tests/test_services.py::test_payload_validators_reject_unknown_enums` | unit | PASS | pytest target |
| 11 | Validator `placement_change` menolak `cost_type`, `tariff_type`, `payment_methods` tak dikenal pada `replacement` | `tests/test_services.py::test_payload_validators_reject_unknown_enums` | unit | PASS | pytest target |
| 12 | Apply `spot_update` menolak payload tersimpan dengan enum tak dikenal | `tests/test_services.py::test_apply_proposal_rejects_invalid_stored_enum` | unit | PASS | pytest target |
| 13 | Validator tetap menolak payload dengan format section salah dan menerima `photo.intended_use` yang didukung | `tests/test_services.py::test_payload_validators_reject_malformed_sections`, `tests/test_services.py::test_validate_create_location_payload_accepts_supported_photo_intended_use` | unit | PASS | full suite |

## Coverage dan gap yang diketahui

- Target RED dijalankan sebelum implementasi:
  `pytest -q ...` menghasilkan 20 failed (seluruh test baru gagal karena
  perilaku lama belum ada).
- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing tests --no-header -p no:cacheprovider`
  → **313 passed, 7 skipped**, coverage **100%**.
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  → **320 passed**.
- `ruff check .` → bersih; `ruff format --check .` → 42 file terformat.
- Gap: validasi service memakai konstanta string yang sama dengan route, tetapi
  belum ada test property/DB constraint untuk enum; `effective_to` sengaja tidak
  dibatasi tanggal masa depan karena penjadwalan penutupan by-design.

## Merge evidence

Perubahan test dan kode dikomit pada branch `silver4sh-dev`; laporan TDD ini
dikomit terpisah setelahnya. Commit baru belum di-push.
