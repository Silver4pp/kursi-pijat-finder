# Laporan Bukti TDD — Foto `pending` untuk `data_entry` pada Titik Existing

Tanggal: 2026-12-29
Baseline: `facfdd2`

## Sumber rencana

Permintaan pengguna "lanjut r6" membalik keputusan desain sebelumnya pada
`docs/tdd/rating-existence-and-photo-intended-use.tdd.md` yang menunda R-6
(foto `pending` untuk `data_entry`).

Ruang lingkup yang dipilih:

- Petugas `data_entry` dapat mengunggah satu foto opsional pada usulan
  perubahan titik existing (`spot_update`), memakai alur staged yang sama dengan
  `create_location`.
- Foto disimpan di `UPLOAD_DIR` dengan nama `staged-<hex>.<ext>` dan direferensikan
  oleh `ChangeRequest.staged_photo_name`; belum ada baris `Photo` sebelum admin
  menyetujui usulan.
- Saat admin menyetujui `spot_update`, foto staged menjadi `Photo` berstatus
  `approved` dengan `intended_use`, `caption`, `license_note`, `original_name`,
  dan `uploaded_by_id` dari payload/usulan. Foto publik tetap hanya tampil bila
  `status == "approved"` dan `intended_use` publik.
- Admin mendapat pratinjau foto staged lewat rute internal
  `GET /admin/usulan/{id}/foto` dengan `Cache-Control: no-store, private` dan
  `X-Content-Type-Options: nosniff`; pengguna non-admin ditolak.
- Usulan yang dikembalikan/ditolak tetap membuang berkas staged, dan kegagalan
  commit menghapus berkas staged yang sudah tersimpan.

## User journeys

1. Sebagai petugas `data_entry`, saya dapat melampirkan foto patokan pada usulan
   perubahan titik existing tanpa langsung mengubah data publik.
2. Sebagai admin, saya dapat melihat pratinjau foto usulan sebelum memutuskan,
   lalu foto tersebut diterbitkan hanya jika usulan disetujui.
3. Sebagai petugas, saya mendapat HTTP 400 untuk tujuan foto asing atau teks foto
   yang terlalu panjang, dan tidak meninggalkan berkas staged saat usulan gagal
   disimpan.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| 1 | `validate_spot_update_payload` memvalidasi mapping `photo` opsional, batas teks `photo`, dan enum `PHOTO_INTENDED_USES` (`app/services.py:533-550`) | `pytest -q tests/test_services.py -k photo` | 2 failed: foto staged belum membuat `Photo`, validator belum menolak enum asing (`DID NOT RAISE ValueError`) | 24 passed (bersama test foto di `tests/test_app.py`) |
| 2 | Form usulan titik (`app/templates/proposal_update.html:8,34-41`) memakai `multipart/form-data` dan field `photo`, `photo_intended_use`, `photo_caption`, `photo_license_note`; route `create_spot_update` menyimpan staged + rollback (`app/routes/internal.py:406-489`) | `pytest -q tests/test_app.py -k "spot_update_proposal_with_photo or spot_update_rejects_invalid_photo or admin_staged_photo_preview"` | 3 failed: enum asing mengembalikan 200, rute pratinjau 404 | 24 passed |
| 3 | `apply_spot_update` membuat `Photo(status="approved")` dari `staged_photo_name` + payload foto (`app/services.py:896-909`) | pytest target yang sama | `Photo` tidak dibuat saat persetujuan | 24 passed |
| 4 | Rute pratinjau admin `GET /admin/usulan/{id}/foto` (`app/routes/admin.py:208-226`) dan tampilan pratinjau di `app/templates/admin_change.html:15` | pytest target yang sama | rute belum ada (404), template masih teks "belum dibuka" | 24 passed |

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Validator menerima `photo` opsional dengan enum yang didukung dan menolak enum asing, `caption` >300, serta `photo` non-mapping | `tests/test_services.py:453` `test_validate_spot_update_payload_accepts_optional_photo_and_rejects_invalid_values`, `test_payload_validators_reject_malformed_sections` | unit | PASS | pytest target |
| 2 | `apply_spot_update` membuat `Photo` approved dari upload staged dengan metadata lengkap dan `uploaded_by_id` pengusul | `tests/test_services.py:335` `test_apply_spot_update_creates_approved_photo_from_staged_upload` | unit | PASS | pytest target |
| 3 | Form titik memuat input foto multipart; unggahan menjadi staged tanpa baris `Photo`; pratinjau hanya admin; persetujuan menerbitkan foto ke halaman publik | `tests/test_app.py:258` `test_spot_update_proposal_with_photo_is_staged_then_published` | integration | PASS | pytest target |
| 4 | Tujuan foto asing/caption kepanjangan ditolak 400 tanpa menyisakan berkas staged; kegagalan commit me-rollback usulan dan menghapus berkas staged | `tests/test_app.py:387` `test_spot_update_rejects_invalid_photo_and_cleans_up_on_commit_failure` | integration | PASS | pytest target |
| 5 | Rute pratinjau admin mengembalikan 303 ke `/masuk` untuk anonim, 404 untuk usulan/berkas tidak ada, dan header keamanan pada berkas valid | `tests/test_app.py:459` `test_admin_staged_photo_preview_handles_missing_requests_and_files` | integration | PASS | pytest target |
| 6 | Form usulan titik memuat `maxlength` untuk `photo_caption` (300) dan `photo_license_note` (400) | `tests/test_app.py` `test_proposal_and_venue_forms_include_field_maxlengths` | integration | PASS | pytest target |

## Coverage dan gap yang diketahui

- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing tests`
  → **324 passed, 7 skipped**, coverage **100%** (2543 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  → **331 passed** (PostgreSQL 16.9 port 5433).
- `ruff check .` → bersih; `ruff format --check .` → 46 file terformat.
- Tidak ada rute moderasi `Photo.status="pending"` terpisah: mengikuti alur
  `create_location` yang ada, persetujuan admin atas usulan langsung menjadi
  `Photo.status="approved"`; tujuan foto non-publik tetap tidak tampil di halaman
  publik.
- Pratinjau foto staged hanya untuk admin; `serve_photo` tetap memberi akses foto
  internal kepada staf `can_input` sesuai perilaku by-design yang tercatat.

## Merge evidence

Perubahan kode dan test di-commit pada branch `silver4sh-dev` di `3a81ee5`
(`feat: allow staged photos on existing-spot proposals`); laporan TDD dan
pembaruan audit di-commit terpisah setelahnya. Belum di-push ke remote.
