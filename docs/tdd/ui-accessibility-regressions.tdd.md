# Laporan Bukti TDD — Regresi Aksesibilitas UI dan Fallback Browser

Tanggal: 2026-12-27
Baseline: `c415734`

## Sumber rencana

Temuan audit Phase 3 UI/UX (runtime browser + Lighthouse):

- **U-01** (MEDIUM): opsi autocomplete pencarian (`role="option"`) tidak
  memiliki atribut `aria-selected`; navigasi panah hanya mengubah kelas
  `is-active` dan `aria-activedescendant`.
- **U-02** (MEDIUM): macro `stars_input` memakai `<label aria-label="...">`
  tanpa role yang sah, sehingga Lighthouse melaporkan `aria-prohibited-attr`
  pada `/nilai/{placement_id}` (accessibility 0.92). Ikon bintang
  `aria-hidden`, jadi nama aksesibel radio perlu teks di dalam label.
- **U-03** (MEDIUM): tabel ringkasan rating memakai `role="table"` dan
  `role="row"` tanpa `role="columnheader"`, `role="rowheader"`, atau
  `role="cell"`, sehingga Lighthouse melaporkan `aria-required-children`.
- **U-04** (LOW): rute browser yang tidak dikenal mengembalikan JSON mentah
  `{"detail":"Not Found"}` tanpa HTML, `lang`, `title`, atau `main`
  (Lighthouse accessibility 0.50, best-practices 0.83, SEO 0.60).
- **U-05** (LOW): menutup panel venue dengan Escape atau tombol tutup tidak
  memulihkan fokus ke kontrol yang terlihat; pada viewport sempit tombol
  pemicu di daftar hasil tersembunyi (`display:none`), sehingga fokus jatuh ke
  `body`.

## User journeys

1. Sebagai pengguna pembaca layar, saya ingin mendengar opsi pencarian yang
   sedang aktif, sehingga saya tahu saran mana yang akan dipilih sebelum
   menekan Enter.
2. Sebagai pengguna pembaca layar, saya ingin setiap tombol bintang memiliki
   nama yang jelas ("5 bintang"), sehingga saya dapat memilih skor tanpa
   melihat ikon.
3. Sebagai pengguna pembaca layar, saya ingin tabel ringkasan rating
   diumumkan sebagai tabel yang lengkap dengan judul kolom dan baris.
4. Sebagai pengunjung yang salah ketik alamat, saya ingin mendapat halaman 404
   yang sesuai dengan tampilan aplikasi dan bisa kembali menjelajah; endpoint
   API tetap mengembalikan JSON.
5. Sebagai pengguna keyboard, setelah menutup panel venue saya ingin fokus
   kembali ke kontrol yang terlihat, bukan hilang ke `body`.

## Task report

| # | Ringkasan eksekusi | Validasi yang dijalankan | Bukti RED | Bukti GREEN |
|---|---|---|---|---|
| U-02 | `stars_input` mengganti `aria-label` pada `<label>` dengan `<span class="sr-only">{{ n }} bintang</span>` di dalam label (`app/templates/_macros.html:20`) | `pytest -q tests/test_ui_accessibility.py::test_rating_star_labels_keep_accessible_names_without_prohibited_aria` | regex `<label ... aria-label=` cocok dengan markup lama | 1 passed |
| U-03 | Header tabel memakai `role="columnheader"`, label area `role="rowheader"`, nilai `role="cell"` (`app/templates/rating.html:26-31`) | `pytest -q tests/test_ui_accessibility.py::test_rating_summary_table_rows_expose_required_cell_roles` | tidak ada `role="columnheader"`/`rowheader`/`cell` di halaman | 1 passed |
| U-01 | `setActive` menyetel `aria-selected` tiap opsi; `suggestLink` membuat opsi dengan `aria-selected="false"`; input event mereset semua opsi (`app/static/js/app.js:94-130`) | `pytest -q tests/test_ui_accessibility.py::test_search_autocomplete_sets_aria_selected_on_options` | regex `aria-selected` tidak ditemukan di `app.js` | 1 passed |
| U-05 | `restoreFocus` mencoba elemen pemicu lalu fallback ke tombol toggle view yang `aria-pressed="true"`; `clearActiveVenue` memanggilnya (`app/static/js/map.js:99-124`) | `pytest -q tests/test_ui_accessibility.py::test_map_panel_close_restores_focus_to_visible_control` | `restoreFocus` dan fallback `aria-pressed` tidak ada | 1 passed |
| U-04 | Exception handler `render_browser_404` merender `404.html` untuk GET browser non-API/aset, selain itu tetap JSON (`app/main.py:161-175`, `app/templates/404.html`) | `pytest -q tests/test_ui_accessibility.py::test_unknown_browser_route_renders_branded_404_but_api_stays_json` | respons 404 berupa JSON, bukan HTML | 1 passed |

Cache-busting aset diperbarui untuk `app.js` (`app/templates/base.html:91`)
dan `map.js` (`app/templates/index.html:184`) ke `?v=20261227-1`.

## Test specification

| # | Yang dijamin | Test file / nama | Jenis | Hasil | Bukti |
|---|---|---|---|---|---|
| 1 | Halaman rating tidak memakai `aria-label` pada `<label>` dan punya teks `N bintang` untuk opsi 5 dan 1 | `tests/test_ui_accessibility.py::test_rating_star_labels_keep_accessible_names_without_prohibited_aria` | integration | PASS | pytest target |
| 2 | Tabel ringkasan rating punya `role="table"`, header kolom, header baris, dan sel | `tests/test_ui_accessibility.py::test_rating_summary_table_rows_expose_required_cell_roles` | integration | PASS | pytest target |
| 3 | `app.js` menyetel `aria-selected="false"` saat opsi dibuat dan `aria-selected` boolean saat opsi aktif | `tests/test_ui_accessibility.py::test_search_autocomplete_sets_aria_selected_on_options` | static | PASS | pytest target |
| 4 | Penutupan panel memanggil `restoreFocus` dengan fallback tombol view ber-`aria-pressed` | `tests/test_ui_accessibility.py::test_map_panel_close_restores_focus_to_visible_control` | static | PASS | pytest target |
| 5 | GET browser ke rute tak dikenal mengembalikan 404 HTML ber-brand; `/api/...` tetap JSON `{"detail":"Not Found"}` | `tests/test_ui_accessibility.py::test_unknown_browser_route_renders_branded_404_but_api_stays_json` | integration | PASS | pytest target |

Verifikasi runtime browser pada server lokal:

- Autocomplete: sebelum ArrowDown `aria-selected` = `["false","false"]`;
  setelah ArrowDown = `["true","false"]` dan `aria-activedescendant` =
  `suggest-option-0`.
- Panel peta (viewport 484px): buka venue -> fokus `venue-panel`; Escape ->
  panel `hidden=true`, `activeElement` = tombol view `map` dengan
  `aria-pressed="true"`.
- `/nilai/e174ba38-ae38-43c7-9e63-e15b894de381`: 0 `<label aria-label>`,
  2 columnheader, 7 rowheader, 7 cell; Lighthouse accessibility/best-practices/
  SEO = **1.00/1.00/1.00** (sebelumnya accessibility 0.92).
- `/halaman-tidak-ada`: 404 HTML ber-`lang="id"`, `<h1>Halaman tidak
  ditemukan</h1>`, `main#main-content`, sidebar; Lighthouse 1.00/1.00/1.00;
  `fetch('/api/v1/tidak-ada')` -> `404 application/json`.

## Coverage dan gap yang diketahui

- RED: `pytest -q tests/test_ui_accessibility.py --no-header -p no:cacheprovider`
  menghasilkan **5 failed** (semua perilaku baru belum ada). Percobaan pertama
  sempat gagal karena bug fixture kolom `is_active` yang berupa property; fixture
  diperbaiki sebelum bukti RED diambil.
- `D:\Work\virtual\Scripts\python.exe -m pytest -q --cov=app --cov-report=term-missing tests --no-header -p no:cacheprovider`
  -> **318 passed, 7 skipped**, coverage **100%** (2508 statement, 0 miss).
- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\pg_test.ps1 -Python 'D:\Work\virtual\Scripts\python.exe'`
  -> **325 passed**.
- `ruff check .` -> bersih; `ruff format --check .` -> 44 file terformat.
- Gap: perilaku fokus panel dan `aria-selected` diverifikasi lewat test statis
  JS + pengecekan browser manual, bukan E2E Playwright otomatis (proyek belum
  memiliki runner E2E); halaman 404 hanya untuk GET dengan header
  `Accept: text/html`, klien non-browser tetap menerima JSON.

## Merge evidence

Perubahan test (`6dc1d42`) dan perbaikan kode dikomit pada branch
`silver4sh-dev`; laporan TDD ini dan laporan audit akhir dikomit terpisah.
Commit baru belum di-push.
