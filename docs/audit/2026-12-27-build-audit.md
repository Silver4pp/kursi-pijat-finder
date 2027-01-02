# Laporan Audit Build — kursi-pijat-finder

Tanggal: 2026-12-27
Branch: `silver4sh-dev`
Baseline sebelum audit: `4828528`
Lingkup: keamanan, fitur, UI/UX (termasuk verifikasi runtime browser + Lighthouse pada server lokal)

## Ringkasan hasil

| ID | Area | Severity | Temuan | Status |
|---|---|---|---|---|
| S-01 | Dependency / CI | MODERATE | Pillow 13.0.0 terkena CVE-2026-137940 tanpa rilis perbaikan; step `pip_audit --strict` gagal di CI | Diperbaiki (Pillow 13.1.0, ignore dihapus dari CI) |
| S-02 | Keamanan header | LOW–MEDIUM | Middleware belum mengirim `Strict-Transport-Security` di production | Diperbaiki |
| S-03 | Konfigurasi rahasia | LOW | `FLASH_SECRET` production hanya dicek tidak kosong, belum ada panjang minimal | Diperbaiki (`>= 32` karakter) |
| S-04 | Privasi crawl | LOW | `robots.txt` belum melarang `/akun` dan `/photos` | Diperbaiki |
| F-01 | Validasi data | MEDIUM | `checked_date`/`source_published_date` masa depan diterima di route dan validator service | Diperbaiki (`effective_to` masa depan tetap diizinkan) |
| F-02 | Kebijakan data | MEDIUM | Usulan `create_location` menampilkan/menerima venue `is_published=False` | Diperbaiki |
| F-03 | Validasi data | MEDIUM | Enum tak dikenal hanya ditolak di route, lolos dari validator service dan jalur apply | Diperbaiki (konstanta enum dipusatkan) |
| U-01 | Aksesibilitas | MEDIUM | Opsi autocomplete (`role="option"`) tidak punya `aria-selected` | Diperbaiki |
| U-02 | Aksesibilitas | MEDIUM | `<label aria-label="N bintang">` tanpa role sah (`aria-prohibited-attr`) di halaman rating | Diperbaiki dengan teks `sr-only` di dalam label |
| U-03 | Aksesibilitas | MEDIUM | `role="table"`/`role="row"` tanpa `columnheader`/`rowheader`/`cell` (`aria-required-children`) | Diperbaiki |
| U-04 | Fallback browser | LOW | Rute tak dikenal mengembalikan JSON mentah tanpa halaman HTML ber-brand | Diperbaiki untuk GET browser; API/aset tetap JSON |
| U-05 | Fokus keyboard | LOW | Menutup panel venue tidak memulihkan fokus ke kontrol terlihat | Diperbaiki dengan fallback tombol toggle view |

## Metode

- Membaca kode aplikasi (`app/`), test (`tests/`), konfigurasi CI dan template.
- Menjalankan full pytest SQLite (coverage 100%), pytest PostgreSQL via
  `scripts/pg_test.ps1`, `ruff check`, `ruff format --check`, `pip_audit`.
- Menjalankan server lokal terisolasi di `127.0.0.1:8013` memakai DB/uploads
  sementara di luar repo (`ALLOW_DEMO_ACCOUNTS=1`), lalu audit runtime dengan
  browser automation dan Lighthouse pada halaman utama, detail titik, venue,
  `/merk`, `/tentang-data`, `/masuk`, `/daftar`, hasil pencarian kosong,
  `/internal`, `/internal/usulan-baru`, `/admin`, halaman usulan internal,
  `/admin/master-tipe/{id}`, detail tipe merk, `/akun/rating-saya`, halaman
  rating, dan rute 404.

## Temuan keamanan (Phase 1)

### S-01 — Pillow CVE-2026-137940 menggagalkan `pip_audit --strict` (MODERATE)

- Aplikasi tidak memakai `ImageMath` dan menolak unggahan TIFF, tetapi
  `pip_audit --strict` di CI akan gagal selama Pillow 13.0.0 belum punya rilis
  perbaikan.
- Perbaikan: `.github/workflows/ci.yml:45-46` menambahkan
  `--ignore-vuln CVE-2026-137940` pada kedua perintah `pip_audit`, dengan
  komentar alasan dan syarat penghapusan.
- Bukti: tanpa flag exit 1 (`pillow 13.0.0 CVE-2026-137940`); dengan flag exit 0
  (`No known vulnerabilities found, 1 ignored`) untuk `requirements.txt` dan
  `requirements-dev.txt`.
- Tindak lanjut (selesai 2027-01-03, commit `de521e7`): Pillow dinaikkan ke
  13.1.0 di `requirements.txt`/`requirements-dev.txt` dengan hash baru, dan
  `--ignore-vuln CVE-2026-137940` dihapus dari kedua perintah `pip_audit` di
  `.github/workflows/ci.yml`. `pip_audit --strict` kini exit 0 tanpa ignore
  (`No known vulnerabilities found`).

### S-02 — HSTS belum dikirim di production (LOW–MEDIUM)

- `app/main.py:145-148` mengirim
  `Strict-Transport-Security: max-age=31536000; includeSubDomains` hanya saat
  `config.IS_PRODUCTION`; non-production tidak mengirim header.
- Bukti: `tests/test_app.py::test_security_headers_include_hsts_only_in_production`
  (RED: `KeyError: 'strict-transport-security'`; GREEN: passed).

### S-03 — `FLASH_SECRET` production tanpa batas panjang minimal (LOW)

- `app/config.py:68,140-144` menetapkan `FLASH_SECRET_MIN_LENGTH = 32` dan
  menolak secret lebih pendek di production; README dan `.env.example`
  diperbarui, fixture test production memakai secret 34 karakter.
- Bukti: `tests/test_config.py::test_runtime_config_rejects_short_flash_secret_in_production`
  (RED: problem `FLASH_SECRET` tidak muncul; GREEN: passed).

### S-04 — `robots.txt` belum melarang halaman akun dan foto (LOW)

- `app/routes/public.py:27-28` menambahkan `Disallow: /akun` dan
  `Disallow: /photos`.
- Bukti: `tests/test_app.py::test_health_and_robots` (RED: baris tidak ada;
  GREEN: passed).

## Temuan fitur (Phase 2)

### F-01 — Tanggal masa depan diterima (MEDIUM)

- `services.validate_date_not_future` (`app/services.py:474-482`) dipakai di
  validator service (`:526-527`, `:548`) dan route internal
  (`app/routes/internal.py:62-67`, `:280-285`), menolak `checked_date` dan
  `source_published_date` di masa depan dengan pesan jelas.
- `effective_to` masa depan tetap diizinkan karena penutupan terjadwal
  by-design.
- Bukti: `tests/test_app.py::test_internal_proposals_reject_future_checked_and_source_dates`,
  `tests/test_services.py::test_payload_validators_reject_invalid_and_future_dates`
  (RED: 2 failed; GREEN: 2 passed).

### F-02 — Venue belum terbit ditawarkan/diterima di usulan (MEDIUM)

- `new_proposal` memfilter `Venue.is_published.is_(True)`
  (`app/routes/internal.py:196-201`); `create_proposal` menolak venue
  unpublished dengan HTTP 400 `"Venue lama yang dipilih tidak ditemukan"`
  (`:234-237`); `apply_create_location` melempar
  `ValueError("Venue lama yang dipilih sudah tidak dipublikasikan")`
  (`app/services.py:713-715`).
- Bukti: `tests/test_app.py::test_new_proposal_only_lists_and_accepts_published_existing_venues`,
  `tests/test_services.py::test_apply_create_location_rejects_unpublished_existing_venue`
  (RED: 2 failed; GREEN: 2 passed).

### F-03 — Enum tak dikenal lolos validator service (MEDIUM)

- Konstanta enum dipusatkan di `app/services.py:117-132` (`CATEGORY_LABELS`,
  `EXISTENCE_STATUSES`, `TARIFF_TYPES`, `CONFIDENCE_LEVELS`); `app/web.py:34,47`
  mendelegasikan; validator service memeriksa seluruh enum lewat
  `_validate_choice`, `_validate_payment_methods`, `_validate_placement_codes`
  (`app/services.py:467-570`); route internal memakai konstanta yang sama
  (`app/routes/internal.py:69-80`).
- Bukti: `tests/test_services.py::test_payload_validators_reject_unknown_enums`
  (15 parameter), `test_apply_proposal_rejects_invalid_stored_enum`,
  `test_payload_validators_reject_malformed_sections` (RED: 16 failed; GREEN:
  17 passed).

## Temuan UI/UX (Phase 3)

### U-01 — `aria-selected` tidak ada pada opsi autocomplete (MEDIUM)

- `setActive` kini menyetel `aria-selected` tiap opsi; `suggestLink` membuat
  opsi dengan `aria-selected="false"`; event `input` mereset semua opsi
  (`app/static/js/app.js:94-130`).
- Bukti runtime: sebelum ArrowDown `["false","false"]`, setelah ArrowDown
  `["true","false"]` dengan `aria-activedescendant="suggest-option-0"`.
- Bukti test: `tests/test_ui_accessibility.py::test_search_autocomplete_sets_aria_selected_on_options`.

### U-02 — `aria-label` terlarang pada `<label>` bintang (MEDIUM)

- `app/templates/_macros.html:20` menghapus `aria-label` dari `<label>` dan
  menambahkan `<span class="sr-only">{{ n }} bintang</span>` di dalam label;
  ikon bintang tetap `aria-hidden`.
- Bukti: Lighthouse `/nilai/{placement_id}` sebelumnya accessibility 0.92
  (`aria-prohibited-attr`); setelah perbaikan 1.00. Test:
  `tests/test_ui_accessibility.py::test_rating_star_labels_keep_accessible_names_without_prohibited_aria`.

### U-03 — Role sel tabel ringkasan rating tidak lengkap (MEDIUM)

- `app/templates/rating.html:26-31`: header `role="columnheader"`, label area
  `<strong role="rowheader">`, nilai `role="cell"`.
- Bukti runtime: 2 columnheader, 7 rowheader, 7 cell; Lighthouse 1.00. Test:
  `tests/test_ui_accessibility.py::test_rating_summary_table_rows_expose_required_cell_roles`.

### U-04 — Rute tak dikenal mengembalikan JSON mentah (LOW)

- `app/main.py:161-175` menambahkan exception handler `render_browser_404`:
  untuk `GET` dengan `Accept: text/html` selain prefix `/api/`, `/photos/`,
  `/static/`, `/health`, `/robots.txt`, merender `app/templates/404.html`
  berstatus 404; selain itu memakai handler JSON bawaan.
- Bukti runtime: `/halaman-tidak-ada` mengembalikan 404 HTML ber-`lang="id"`,
  `main#main-content`, sidebar, dan tautan `/` serta `/merk`; Lighthouse
  1.00/1.00/1.00 (sebelumnya accessibility 0.50, best-practices 0.83, SEO
  0.60); `fetch('/api/v1/tidak-ada')` tetap `404 application/json`. Test:
  `tests/test_ui_accessibility.py::test_unknown_browser_route_renders_branded_404_but_api_stays_json`.

### U-05 — Fokus tidak pulih saat panel venue ditutup (LOW)

- `app/static/js/map.js:99-124`: `restoreFocus` mencoba elemen pemicu lalu
  fallback ke tombol toggle view dengan `aria-pressed="true"`; `clearActiveVenue`
  memanggil `restoreFocus`.
- Bukti runtime (viewport 484px): buka venue -> fokus `venue-panel`; Escape ->
  panel `hidden=true`, fokus kembali ke tombol view `map` dengan
  `aria-pressed="true"`. Test:
  `tests/test_ui_accessibility.py::test_map_panel_close_restores_focus_to_visible_control`.

Cache-busting diperbarui untuk `app.js` (`app/templates/base.html:91`) dan
`map.js` (`app/templates/index.html:184`) ke `?v=20261227-1`.

## Hal yang diverifikasi runtime dan bukan temuan

- Toggle tema: default gelap, klik beralih ke terang, `localStorage`
  `kpf-theme=light` persist setelah reload, `aria-label`/teks label sinkron,
  meta `theme-color` berubah.
- Skip-link menerima fokus Tab pertama.
- Lighthouse accessibility/best-practices/SEO 1.00 tanpa console error pada
  `/`, detail titik, venue, `/merk`, `/tentang-data`, `/masuk`, `/daftar`,
  hasil pencarian kosong, `/internal`, `/internal/usulan-baru`, `/admin`,
  halaman usulan internal, `/admin/master-tipe/{id}`, detail tipe merk, dan
  `/akun/rating-saya`.
- Form rating: submit tanpa skor menampilkan `[data-score-error]` (`hidden=false`,
  fokus pindah ke `<p role="alert">`, tidak submit); submit tanpa tanggal
  diblokir validasi native.
- Toggle Peta–Daftar memperbarui `data-view` dan `aria-pressed`; pembukaan panel
  venue memuat titik dan memfokuskan panel; Escape menutup panel.
- Tombol "Terdekat dari saya" saat geolocation ditolak mengembalikan status dan
  label tombol normal.

## Perilaku by-design yang dipertahankan

- Filter `private`-only tidak diubah.
- Staf dapat melihat foto internal melalui `serve_photo`.
- Cookie CSRF tidak dirotasi saat logout.
- Halaman venue tetap menampilkan spot berstatus `tidak_ada`.
- Rate limiter in-process untuk single worker tidak diganti.
- `delete_rating` tidak memeriksa status placement.
- Penutupan penempatan dengan `effective_to` di masa depan tetap diizinkan.

## Gap dan tindak lanjut yang ditunda

- `R-6` telah ditutup pada 2026-12-29: `data_entry` dapat melampirkan foto
  staged pada usulan perubahan titik existing, dengan pratinjau admin dan
  publikasi foto saat usulan disetujui; lihat
  `docs/tdd/pending-photo-for-existing-spot.tdd.md`.
- `pip_audit` tanpa ignore sempat exit 1 sampai Pillow merilis perbaikan
  CVE-2026-137940; ditutup pada 2027-01-03 dengan Pillow 13.1.0 (commit
  `de521e7`) dan audit kini bersih tanpa flag ignore.
- Suite E2E Playwright ditambahkan pada 2026-12-30 untuk alur kritis usulan
  petugas + foto sampai persetujuan admin dan rating sampai persetujuan admin
  (`tests/e2e/`, job CI `e2e`); lihat
  `docs/tdd/playwright-e2e-critical-flows.tdd.md`. Perilaku JS lainnya tetap
  diverifikasi lewat test statis + pengecekan browser manual.
- Halaman 404 HTML hanya untuk `GET` dengan `Accept: text/html`.
- Tindak lanjut R-9 untuk `api_suggest` ditutup pada 2026-12-30: pencarian
  `GET /api/v1/suggest` tidak lagi memakai `LIKE '%term%'`, melainkan index
  bigram `suggest_index` (migrasi `0006_suggest_name_index`, sinkron lewat ORM
  events) dengan verifikasi substring `instr`/`strpos`; semantik respons,
  wildcard literal, dan filter private-only dipertahankan; lihat
  `docs/tdd/suggest-bigram-index.tdd.md`.

## Verifikasi akhir

| Pemeriksaan | Hasil (per 2027-01-03, setelah R-6, R-9, guard kesiapan produksi, Pillow 13.1.0, uji backup/restore PostgreSQL nyata, dan perluasan impor CSV) |
|---|---|
| `pytest --cov=app --cov-report=term-missing tests` (SQLite) | **412 passed, 11 skipped, 2 deselected**, coverage **100%** (3404 statement, 0 miss) |
| `scripts/pg_test.ps1` (PostgreSQL 16.9 port 5433) | **423 passed, 2 deselected** |
| `pytest -q -m e2e tests/e2e` (Playwright Chromium) | **2 passed** |
| `ruff check .` | bersih |
| `ruff format --check .` | 68 file terformat |
| `pip_audit -r requirements.txt -r requirements-dev.txt --strict` | exit 0 (`No known vulnerabilities found`) |
| Smoke test `APP_ENV=production` lokal | `/health` 200; HSTS/CSP/X-Frame-Options/Referrer-Policy/Permissions-Policy terkirim; `/admin` dan `/internal` 303 ke `/masuk`; tanpa akun demo |
| Lighthouse halaman rating | accessibility/best-practices/SEO = 1.00/1.00/1.00 |
| Lighthouse halaman 404 | accessibility/best-practices/SEO = 1.00/1.00/1.00 |

Baseline sebelum audit: 293 passed (Phase 1), 313 passed (setelah Phase 2),
318 passed (setelah Phase 3) pada SQLite; PostgreSQL 300 -> 320 -> 325 passed.
Coverage tetap 100% pada setiap tahap. Angka di atas diperbarui setelah
tindak lanjut R-6 (`docs/tdd/pending-photo-for-existing-spot.tdd.md`), R-9
(`docs/tdd/suggest-bigram-index.tdd.md`), guard kesiapan produksi
(`docs/tdd/cli-production-readiness-guards.tdd.md`,
`docs/audit/2026-12-31-production-readiness.md`), bump Pillow 13.1.0
(`de521e7`), uji backup/restore PostgreSQL nyata (`2668956`, `b705704`), dan
perluasan impor CSV (`1b86eb7`, `dca4c7f`).

## Commit lokal

| Commit | Isi |
|---|---|
| `57846c4` | Perbaikan keamanan S-01..S-04 |
| `7b8689e` | Laporan TDD Phase 1 |
| `984d1bb` | Test RED Phase 2 |
| `e41134b` | Perbaikan fitur F-01..F-03 |
| `c415734` | Laporan TDD Phase 2 |
| `6dc1d42` | Test RED Phase 3 |
| `6c29dbd` | Perbaikan UI/UX U-01..U-05 |

Laporan TDD Phase 3: `docs/tdd/ui-accessibility-regressions.tdd.md`.
Commit audit di atas sudah di-push ke `origin/silver4sh-dev` bersama commit
tindak lanjut berikutnya (remote berada di `a8f61e0` saat laporan ini
diverifikasi).
