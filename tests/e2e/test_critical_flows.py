"""Critical browser flows: staff proposal with photo, and rating moderation."""

from __future__ import annotations

import base64
from datetime import date

import pytest
from playwright.sync_api import expect

# Valid 1x1 red PNG; Pillow re-encodes it during upload.
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)

SPOT_PATH = "/venue/stasiun-demo-jakarta/titik/area-makan-selatan"


def _login(page, email: str, password: str) -> None:
    page.goto("/masuk")
    page.fill('input[name="email"]', email)
    page.fill('input[name="password"]', password)
    page.click('form[action="/masuk"] button[type="submit"]')
    expect(page.locator(".flash")).to_contain_text("Selamat datang")


@pytest.mark.e2e
def test_staff_proposal_with_photo_is_approved_and_published(page) -> None:
    new_landmark = "Dekat papan menu area makan selatan (E2E)"
    caption = "Patokan area makan selatan"

    _login(page, "petugas@example.com", "Petugas123!")
    page.goto("/internal")
    spot_card = page.locator("article", has_text="Area makan selatan")
    spot_card.get_by_role("link", name="Usulkan perubahan").click()

    page.fill('input[name="zone_landmark"]', new_landmark)
    page.select_option('select[name="photo_intended_use"]', "publik")
    page.fill('input[name="photo_caption"]', caption)
    page.fill('input[name="photo_license_note"]', "Foto sendiri")
    page.set_input_files(
        'input[name="photo"]',
        files=[{"name": "patokan.png", "mimeType": "image/png", "buffer": PNG_BYTES}],
    )
    page.click('form[action$="/usulkan"] button[type="submit"]')

    expect(page).to_have_url("/internal")
    expect(page.locator(".flash")).to_contain_text(
        "Usulan perubahan titik terkirim dan menunggu pemeriksaan admin."
    )

    page.context.clear_cookies()
    _login(page, "admin@example.com", "Admin123!")
    page.goto("/admin")
    review_row = page.locator(".table-row", has_text="Area makan selatan")
    review_row.get_by_role("link", name="Periksa").click()

    preview = page.locator('img[src^="/admin/usulan/"][src$="/foto"]')
    expect(preview).to_be_visible()
    expect(preview).to_have_js_property("naturalWidth", 1)

    page.locator("label.check-card", has_text="Perubahan nyata di lapangan").click()
    expect(page.locator('input[name="change_kind"][value="lapangan"]')).to_be_checked()
    page.click('button[name="action"][value="approve"]')

    expect(page).to_have_url("/admin")
    expect(page.locator(".flash")).to_contain_text("Usulan disetujui dan data publik diperbarui.")

    page.context.clear_cookies()
    page.goto(SPOT_PATH)
    expect(page.locator(".lead")).to_have_text(new_landmark)
    expect(page.locator(".timeline")).to_contain_text("masih ada pada titik ini")

    photo = page.locator(f'img[alt="{caption}"]')
    expect(photo).to_be_visible()
    expect(photo).to_have_js_property("naturalWidth", 1)
    photo_src = photo.get_attribute("src")
    assert photo_src and photo_src.startswith("/photos/")


@pytest.mark.e2e
def test_user_rating_is_approved_by_admin_and_counted(page) -> None:
    _login(page, "user@example.com", "User123!")
    page.goto(SPOT_PATH)
    page.get_by_role("link", name="Lihat ringkasan dan beri rating").click()

    rating_form = page.locator('form[action^="/nilai/"]')
    rating_url = rating_form.get_attribute("action")
    assert rating_url
    rating_form.locator('input[name="usage_date"]').fill(date.today().isoformat())

    star_label = page.locator('label[title="4 bintang"]').first
    star_radio_id = star_label.get_attribute("for")
    assert star_radio_id
    star_label.click()
    expect(page.locator(f"#{star_radio_id}")).to_be_checked()

    rating_form.locator('button[type="submit"]').click()
    expect(page).to_have_url(rating_url)
    expect(page.locator(".flash")).to_contain_text(
        "Rating terkirim dan menunggu pemeriksaan admin sebelum dihitung."
    )
    expect(
        page.locator("p.notice", has_text="Rating Anda masih menunggu pemeriksaan admin.")
    ).to_be_visible()

    page.context.clear_cookies()
    _login(page, "admin@example.com", "Admin123!")
    page.goto("/admin")
    queue_card = page.locator(".queue-card", has_text="Akun Pengguna Demo")
    queue_card.locator('button[name="action"][value="approve"]').click()

    expect(page).to_have_url("/admin")
    expect(page.locator(".flash")).to_contain_text("Rating disetujui dan mulai dihitung.")

    page.context.clear_cookies()
    _login(page, "user@example.com", "User123!")
    page.goto(rating_url)
    expect(page.locator(".notice.success")).to_contain_text(
        "Rating Anda sudah disetujui dan dihitung."
    )
