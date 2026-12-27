"""UI accessibility and browser-fallback regression guards."""

import re
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import models
from app.db import SessionLocal
from app.main import app

ROOT = Path(__file__).resolve().parent.parent


def _rating_page(client: TestClient) -> str:
    with SessionLocal() as db:
        placement_id = db.scalar(
            select(models.Placement.id)
            .join(models.Spot)
            .where(
                models.Spot.slug == "dekat-eskalator-timur",
                models.Placement.is_published.is_(True),
            )
        )
    assert placement_id is not None
    response = client.get(f"/nilai/{placement_id}")
    assert response.status_code == 200
    return response.text


def test_rating_star_labels_keep_accessible_names_without_prohibited_aria():
    with TestClient(app) as client:
        page = _rating_page(client)
    assert not re.search(r"<label[^>]*\baria-label=", page)
    assert re.search(
        r'<label[^>]*for="new-[^"]+-5"[^>]*>\s*<span class="sr-only">5 bintang</span>',
        page,
    )
    assert re.search(
        r'<label[^>]*for="new-[^"]+-1"[^>]*>\s*<span class="sr-only">1 bintang</span>',
        page,
    )


def test_rating_summary_table_rows_expose_required_cell_roles():
    with TestClient(app) as client:
        page = _rating_page(client)
    assert 'role="table"' in page
    assert 'role="columnheader">Area</span>' in page
    assert 'role="columnheader">Hasil</span>' in page
    assert '<strong role="rowheader">' in page
    assert 'role="cell"' in page


def test_search_autocomplete_sets_aria_selected_on_options():
    js = (ROOT / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert re.search(
        r"setAttribute\(\s*['\"]aria-selected['\"]\s*,\s*['\"]false['\"]\s*\)",
        js,
    )
    assert re.search(
        r"setAttribute\(\s*['\"]aria-selected['\"]\s*,\s*String\(isActive\)\s*\)",
        js,
    )


def test_map_panel_close_restores_focus_to_visible_control():
    js = (ROOT / "app" / "static" / "js" / "map.js").read_text(encoding="utf-8")
    clear = re.search(r"function clearActiveVenue\(.*?\n  \}", js, re.S)
    assert clear and "restoreFocus()" in clear.group(0)
    restore = re.search(r"function restoreFocus\(\) \{.*?\n  \}", js, re.S)
    assert restore
    body = restore.group(0)
    assert "aria-pressed" in body
    assert "document.activeElement === target" in body


def test_unknown_browser_route_renders_branded_404_but_api_stays_json():
    with TestClient(app) as client:
        page = client.get("/halaman-tidak-ada", headers={"accept": "text/html"})
        assert page.status_code == 404
        assert "text/html" in page.headers["content-type"]
        assert "Halaman tidak ditemukan" in page.text
        assert 'class="social-sidebar"' in page.text
        assert 'href="/"' in page.text

        api = client.get("/api/v1/tidak-ada", headers={"accept": "text/html"})
        assert api.status_code == 404
        assert api.json() == {"detail": "Not Found"}
