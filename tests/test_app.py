import json
import os
import re
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from math import ceil
from pathlib import Path
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.orm import Session

from app import config, models, services
from app import db as app_db
from app.db import SessionLocal, engine
from app.main import app
from app.security import verify_password


def test_main_can_be_run_as_a_script_from_another_directory(tmp_path):
    script = Path(__file__).resolve().parents[1] / "app" / "main.py"
    code = (
        "import runpy, sys; from unittest.mock import patch; "
        'exec(\'with patch(\\"uvicorn.run\\") as run:\\n'
        ' runpy.run_path(sys.argv[1], run_name=\\"__main__\\")\\n'
        " assert run.call_count == 1')"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code, str(script)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "DATABASE_URL": f"sqlite:///{tmp_path / 'direct.db'}"},
    )
    assert result.returncode == 0, result.stderr


def csrf(client: TestClient) -> str:
    return client.cookies.get("kpf_csrf") or ""


def login(client: TestClient, email: str, password: str):
    client.get("/masuk")
    response = client.post(
        "/masuk",
        data={"csrf_token": csrf(client), "email": email, "password": password},
        follow_redirects=False,
    )
    assert response.status_code == 303
    return response


def placement_id_by_spot(spot_slug: str):
    with SessionLocal() as db:
        return db.scalar(
            select(models.Placement.id).join(models.Spot).where(models.Spot.slug == spot_slug)
        )


def body_area_id(code: str):
    with SessionLocal() as db:
        return db.scalar(select(models.BodyArea.id).where(models.BodyArea.code == code))


def test_home_includes_polished_explorer_controls():
    with TestClient(app) as client:
        page = client.get("/").text
        assert 'class="hero home-hero"' in page
        assert 'class="filter-details"' in page
        assert 'class="search-line"' in page
        assert 'data-view-target="map"' in page
        assert 'data-view-target="list"' in page
        assert 'id="map-loading"' in page
        assert "Leaflet.markercluster/leaflet.markercluster.js" in page
        assert "Lingkaran: jumlah gedung" in page
        assert 'id="search-status"' in page
        assert 'class="social-sidebar"' in page
        assert 'id="explorer" data-view="list"' in page
        assert "Terapkan filter" in page
        assert "bukan kursi yang sedang kosong" in page
        assert 'data-view-target="list" aria-pressed="true"' in page


def test_shared_navigation_on_public_and_admin_pages():
    with TestClient(app) as client:
        for path in (
            "/",
            "/merk",
            "/tentang-data",
            "/masuk",
            "/daftar",
            "/venue/stasiun-demo-jakarta",
        ):
            page = client.get(path)
            assert page.status_code == 200
            assert 'class="social-sidebar"' in page.text
            assert 'href="/#cari"' not in page.text
            assert 'href="/#explorer"' not in page.text
            assert 'href="/merk"' in page.text
            assert 'href="/tentang-data"' in page.text
        assert 'href="/merk" aria-current="page"' in client.get("/merk").text

        login(client, "admin@example.com", "Admin123!")
        admin_page = client.get("/admin")
        assert admin_page.status_code == 200
        assert 'href="/admin" aria-current="page"' in admin_page.text
        assert 'action="/keluar"' in admin_page.text


def test_brand_directory_keeps_rating_counts_and_links():
    with TestClient(app) as client:
        page = client.get("/merk")
        assert page.status_code == 200
        assert "type-rating-list" in page.text
        assert "4,5" in page.text
        assert "6 penilai" in page.text
        assert "penilai minimum" in page.text
        assert "/merk/merk-aruna-contoh/tipe-punggung-satu" in page.text
        assert "5 penilai yang disetujui" in page.text


def test_private_facility_hidden_until_direct_search_or_access_filter():
    with TestClient(app) as client:
        default_names = [v["name"] for v in client.get("/api/v1/venues").json()["venues"]]
        assert "Gedung Kantor Demo" not in default_names

        direct_names = [
            v["name"]
            for v in client.get("/api/v1/venues", params={"q": "Gedung Kantor Demo"}).json()[
                "venues"
            ]
        ]
        assert "Gedung Kantor Demo" in direct_names

        access_names = [
            v["name"]
            for v in client.get("/api/v1/venues", params={"access": "karyawan"}).json()["venues"]
        ]
        assert "Gedung Kantor Demo" in access_names


def test_rating_threshold_and_unsupported_areas():
    with TestClient(app) as client:
        back_only = client.get(f"/nilai/{placement_id_by_spot('area-tunggu-utara')}").text
        assert "4,5" in back_only
        assert "berdasarkan 6 penilai" in back_only
        assert back_only.count("Tidak ada fitur") == 6
        assert (
            len(re.findall(r'name="score_', back_only)) == 6
        )  # five stars plus an explicit unrated choice

        full_body = client.get(f"/nilai/{placement_id_by_spot('area-makan-selatan')}").text
        assert "Lokasi ini mempunyai 3 penilai" in full_body


def test_anonymous_rating_moderation_and_duplicate_prevention():
    placement_id = placement_id_by_spot("area-makan-selatan")
    with TestClient(app) as anonymous:
        page = anonymous.get(f"/nilai/{placement_id}")
        assert "score_" in page.text
        payload = {
            "csrf_token": csrf(anonymous),
            "usage_date": "2026-11-02",
            f"score_{body_area_id('punggung')}": "5",
        }
        submitted = anonymous.post(f"/nilai/{placement_id}", data=payload, follow_redirects=True)
        assert "menunggu pemeriksaan admin" in submitted.text
        assert "Lokasi ini mempunyai 3 penilai" in anonymous.get(f"/nilai/{placement_id}").text

        duplicate = anonymous.post(f"/nilai/{placement_id}", data=payload, follow_redirects=True)
        assert "sudah mempunyai rating" in duplicate.text

    with TestClient(app) as admin:
        login(admin, "admin@example.com", "Admin123!")
        queue = admin.get("/admin").text
        version_id = re.search(r"/admin/rating/([^/]+)/keputusan", queue).group(1)
        approved = admin.post(
            f"/admin/rating/{version_id}/keputusan",
            data={"csrf_token": csrf(admin), "action": "approve", "review_note": "Lolos uji"},
            follow_redirects=True,
        )
        assert "mulai dihitung" in approved.text

    with TestClient(app) as public:
        page = public.get(f"/nilai/{placement_id}").text
        assert "Lokasi ini mempunyai 4 penilai" in page


def test_spot_update_requires_admin_approval_before_public_change():
    with SessionLocal() as db:
        spot = db.scalar(select(models.Spot).where(models.Spot.slug == "area-tunggu-utara"))
        spot_id = spot.id
        original_landmark = spot.zone_landmark

    new_landmark = "Di dekat papan informasi keberangkatan contoh"
    with TestClient(app) as petugas:
        login(petugas, "petugas@example.com", "Petugas123!")
        form_page = petugas.get(f"/internal/titik/{spot_id}/usulkan")
        assert form_page.status_code == 200
        response = petugas.post(
            f"/internal/titik/{spot_id}/usulkan",
            data={
                "csrf_token": csrf(petugas),
                "floor": "1",
                "zone_landmark": new_landmark,
                "recommended_entrance": "Pintu Utara",
                "walking_directions": "Masuk dari Pintu Utara dan menuju papan informasi.",
                "access_notes": "Memerlukan tiket perjalanan.",
                "existence_status": "ada",
                "access_groups": ["penumpang_bertiket"],
                "checked_date": "2026-11-03",
                "check_method": "kunjungan",
                "confidence": "kuat",
                "source_title": "Kunjungan pengujian lokal",
                "source_url": "",
                "source_type": "kunjungan",
                "fields_supported": "patokan;keberadaan",
                "notes": "Perubahan patokan pada pengujian.",
            },
            follow_redirects=True,
        )
        assert "menunggu pemeriksaan admin" in response.text

    with SessionLocal() as db:
        assert db.get(models.Spot, spot_id).zone_landmark == original_landmark
        change_id = db.scalar(
            select(models.ChangeRequest)
            .where(models.ChangeRequest.kind == "spot_update")
            .order_by(models.ChangeRequest.created_at.desc())
        ).id

    with TestClient(app) as admin:
        login(admin, "admin@example.com", "Admin123!")
        detail = admin.get(f"/admin/usulan/{change_id}")
        assert new_landmark in detail.text
        response = admin.post(
            f"/admin/usulan/{change_id}/keputusan",
            data={
                "csrf_token": csrf(admin),
                "action": "approve",
                "change_kind": "lapangan",
                "review_note": "Sesuai bukti pengujian.",
            },
            follow_redirects=True,
        )
        assert "data publik diperbarui" in response.text

    with SessionLocal() as db:
        spot = db.get(models.Spot, spot_id)
        assert spot.zone_landmark == new_landmark
        assert spot.public_events


def test_spot_update_proposal_with_photo_is_staged_then_published():
    from io import BytesIO

    from PIL import Image as PILImage

    from app.db import UPLOAD_DIR

    info = _create_spot_with_placement("foto-usulan")
    buffer = BytesIO()
    PILImage.new("RGB", (4, 4), "blue").save(buffer, format="PNG")
    photo_bytes = buffer.getvalue()
    staged_name = None
    photo_id = None
    change_id = None
    try:
        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            form_page = petugas.get(f"/internal/titik/{info['spot_id']}/usulkan")
            assert form_page.status_code == 200
            assert 'enctype="multipart/form-data"' in form_page.text
            assert 'name="photo"' in form_page.text
            posted = petugas.post(
                f"/internal/titik/{info['spot_id']}/usulkan",
                data={
                    "csrf_token": csrf(petugas),
                    "floor": "3",
                    "zone_landmark": info["spot_name"] + " patokan",
                    "existence_status": "ada",
                    "access_groups": ["umum"],
                    "photo_intended_use": "publik",
                    "photo_caption": "Patokan lift",
                    "photo_license_note": "Foto sendiri",
                },
                files={"photo": ("patokan.png", photo_bytes, "image/png")},
                follow_redirects=True,
            )
            assert "menunggu pemeriksaan admin" in posted.text

        with SessionLocal() as db:
            change = db.scalar(
                select(models.ChangeRequest)
                .where(
                    models.ChangeRequest.kind == "spot_update",
                    models.ChangeRequest.target_spot_id == info["spot_id"],
                )
                .order_by(models.ChangeRequest.created_at.desc())
            )
            change_id = change.id
            staged_name = change.staged_photo_name
            assert staged_name and staged_name.startswith("staged-")
            assert (UPLOAD_DIR / staged_name).exists()
            payload = json.loads(change.payload_json)
            assert payload["photo"] == {
                "intended_use": "publik",
                "caption": "Patokan lift",
                "license_note": "Foto sendiri",
                "original_name": "patokan.png",
            }
            assert (
                db.scalar(select(models.Photo.id).where(models.Photo.spot_id == info["spot_id"]))
                is None
            )

        preview_url = f"/admin/usulan/{change_id}/foto"
        with TestClient(app) as anonymous:
            unauthorized = anonymous.get(preview_url, follow_redirects=False)
            assert unauthorized.status_code == 303
            assert unauthorized.headers["location"].startswith("/masuk")
        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            forbidden = petugas.get(preview_url, follow_redirects=False)
            assert forbidden.status_code == 303
            assert forbidden.headers["location"] == "/"

        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            detail = admin.get(f"/admin/usulan/{change_id}")
            assert f'src="/admin/usulan/{change_id}/foto"' in detail.text
            assert "belum dibuka" not in detail.text
            preview = admin.get(preview_url)
            assert preview.status_code == 200
            assert preview.headers["x-content-type-options"] == "nosniff"
            assert preview.headers["cache-control"] == "no-store, private"
            assert preview.content.startswith(b"\x89PNG")
            approved = admin.post(
                f"/admin/usulan/{change_id}/keputusan",
                data={
                    "csrf_token": csrf(admin),
                    "action": "approve",
                    "change_kind": "lapangan",
                    "review_note": "Foto jelas.",
                },
                follow_redirects=True,
            )
            assert "data publik diperbarui" in approved.text

        with SessionLocal() as db:
            photo = db.scalar(select(models.Photo).where(models.Photo.storage_name == staged_name))
            assert photo is not None
            photo_id = photo.id
            submitter = db.scalar(
                select(models.User).where(models.User.email == "petugas@example.com")
            )
            assert photo.spot_id == info["spot_id"]
            assert photo.status == "approved"
            assert photo.intended_use == "publik"
            assert photo.caption == "Patokan lift"
            assert photo.license_note == "Foto sendiri"
            assert photo.original_name == "patokan.png"
            assert photo.uploaded_by_id == submitter.id

        with TestClient(app) as public:
            spot_page = public.get(f"/venue/{info['venue_slug']}/titik/{info['spot_slug']}")
            assert f"/photos/{photo_id}" in spot_page.text
            served = public.get(f"/photos/{photo_id}")
            assert served.status_code == 200
            assert served.content.startswith(b"\x89PNG")
    finally:
        _delete_test_spot(info["spot_id"])
        with SessionLocal() as db:
            if change_id:
                item = db.get(models.ChangeRequest, change_id)
                if item is not None:
                    db.delete(item)
            db.commit()
        if staged_name:
            (UPLOAD_DIR / staged_name).unlink(missing_ok=True)


def test_spot_update_rejects_invalid_photo_and_cleans_up_on_commit_failure(monkeypatch):
    from io import BytesIO

    from PIL import Image as PILImage
    from sqlalchemy.exc import IntegrityError

    from app.db import UPLOAD_DIR

    info = _create_spot_with_placement("foto-gagal")
    buffer = BytesIO()
    PILImage.new("RGB", (4, 4), "red").save(buffer, format="PNG")
    photo_bytes = buffer.getvalue()
    before_files = {path.name for path in UPLOAD_DIR.glob("staged-*")}
    with SessionLocal() as db:
        before_requests = len(
            db.scalars(
                select(models.ChangeRequest.id).where(
                    models.ChangeRequest.target_spot_id == info["spot_id"]
                )
            ).all()
        )

    def fail_commit(self):
        raise IntegrityError("INSERT INTO change_requests", {}, Exception("boom"))

    try:
        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            token = csrf(petugas)
            base = {
                "csrf_token": token,
                "floor": "3",
                "zone_landmark": "Patokan uji foto gagal",
                "existence_status": "ada",
                "access_groups": ["umum"],
            }
            for extra, message in (
                ({"photo_intended_use": "sembarang"}, "Tujuan foto tidak dikenali"),
                ({"photo_caption": "x" * 301}, "Kolom caption maksimal 300 karakter"),
            ):
                response = petugas.post(
                    f"/internal/titik/{info['spot_id']}/usulkan",
                    data={**base, **extra},
                    files={"photo": ("patokan.png", photo_bytes, "image/png")},
                )
                assert response.status_code == 400, extra
                assert message in response.text, extra
                assert {path.name for path in UPLOAD_DIR.glob("staged-*")} == before_files
            with monkeypatch.context() as patch:
                patch.setattr(Session, "commit", fail_commit)
                response = petugas.post(
                    f"/internal/titik/{info['spot_id']}/usulkan",
                    data={**base, "photo_intended_use": "publik"},
                    files={"photo": ("patokan.png", photo_bytes, "image/png")},
                    follow_redirects=True,
                )
            assert response.status_code == 200
            assert "Usulan gagal disimpan" in response.text
        assert {path.name for path in UPLOAD_DIR.glob("staged-*")} == before_files
        with SessionLocal() as db:
            after = len(
                db.scalars(
                    select(models.ChangeRequest.id).where(
                        models.ChangeRequest.target_spot_id == info["spot_id"]
                    )
                ).all()
            )
        assert after == before_requests
    finally:
        _delete_test_spot(info["spot_id"])


def test_admin_staged_photo_preview_handles_missing_requests_and_files():
    with SessionLocal() as db:
        submitter = db.scalar(select(models.User).where(models.User.role == "data_entry"))
        no_photo = models.ChangeRequest(
            submitter_id=submitter.id,
            kind="spot_update",
            payload_json="{}",
            status="submitted",
        )
        missing_file = models.ChangeRequest(
            submitter_id=submitter.id,
            kind="spot_update",
            payload_json="{}",
            staged_photo_name="staged-" + "e" * 32 + ".jpg",
            status="submitted",
        )
        db.add_all([no_photo, missing_file])
        db.commit()
        no_photo_id, missing_file_id = no_photo.id, missing_file.id
    try:
        with TestClient(app) as anonymous:
            unauthorized = anonymous.get(
                f"/admin/usulan/{no_photo_id}/foto", follow_redirects=False
            )
            assert unauthorized.status_code == 303
            assert unauthorized.headers["location"].startswith("/masuk")
        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            assert admin.get("/admin/usulan/tidak-ada/foto").status_code == 404
            assert admin.get(f"/admin/usulan/{no_photo_id}/foto").status_code == 404
            assert admin.get(f"/admin/usulan/{missing_file_id}/foto").status_code == 404
    finally:
        with SessionLocal() as db:
            for item_id in (no_photo_id, missing_file_id):
                item = db.get(models.ChangeRequest, item_id)
                if item is not None:
                    db.delete(item)
            db.commit()


def test_create_location_proposal_and_admin_publication():
    with SessionLocal() as db:
        chair_type = db.scalar(
            select(models.ChairType).where(models.ChairType.name == "Tipe Punggung Satu")
        )
        brand_id = chair_type.brand_id
        chair_type_id = chair_type.id

    with TestClient(app) as petugas:
        login(petugas, "petugas@example.com", "Petugas123!")
        petugas.get("/internal/usulan-baru")
        response = petugas.post(
            "/internal/usulan-baru",
            data={
                "csrf_token": csrf(petugas),
                "existing_venue_id": "",
                "venue_name": "Terminal Demo Timur",
                "venue_category": "lainnya",
                "address": "Jl. Contoh Timur No. 9",
                "admin_city": "Jakarta Timur",
                "district": "Cakung (Contoh)",
                "latitude": "-6.2100",
                "longitude": "106.9000",
                "opening_hours": "Setiap hari 05.00-22.00 (contoh)",
                "spot_name": "Ruang tunggu utama",
                "floor": "1",
                "zone_landmark": "Di dekat loket contoh",
                "recommended_entrance": "Pintu Utama",
                "walking_directions": "Masuk dan berjalan ke ruang tunggu.",
                "access_notes": "",
                "existence_status": "ada",
                "access_groups": ["umum"],
                "brand_id": brand_id,
                "brand_name": "",
                "chair_type_id": chair_type_id,
                "chair_type_name": "",
                "operator_name": "Relaks Demo",
                "quantity": "2",
                "quantity_basis": "kunjungan",
                "cost_type": "berbayar_per_sesi",
                "tariff_type": "paket_tetap",
                "price_idr": "12000",
                "duration_minutes": "10",
                "payment_methods": ["qris"],
                "source_title": "Pengujian lokal",
                "source_type": "kunjungan",
                "source_url": "",
                "source_published_date": "",
                "checked_date": "2026-11-03",
                "check_method": "kunjungan",
                "confidence": "kuat",
                "fields_supported": "keberadaan;lantai;patokan",
                "research_notes": "Data pengujian.",
                "photo_intended_use": "bukti_internal",
                "photo_caption": "",
                "photo_license_note": "",
            },
            follow_redirects=True,
        )
        assert "menunggu pemeriksaan admin" in response.text

    with TestClient(app) as public:
        names = [v["name"] for v in public.get("/api/v1/venues").json()["venues"]]
        assert "Terminal Demo Timur" not in names

    with SessionLocal() as db:
        change_id = db.scalar(
            select(models.ChangeRequest)
            .where(models.ChangeRequest.kind == "create_location")
            .order_by(models.ChangeRequest.created_at.desc())
        ).id

    with TestClient(app) as admin:
        login(admin, "admin@example.com", "Admin123!")
        response = admin.post(
            f"/admin/usulan/{change_id}/keputusan",
            data={
                "csrf_token": csrf(admin),
                "action": "approve",
                "review_note": "Disetujui untuk pengujian lokal.",
            },
            follow_redirects=True,
        )
        assert "data publik diperbarui" in response.text

    with TestClient(app) as public:
        names = [v["name"] for v in public.get("/api/v1/venues").json()["venues"]]
        assert "Terminal Demo Timur" in names


def approve_latest_rating_for_user(admin: TestClient, email: str):
    with SessionLocal() as db:
        version_id = db.scalar(
            select(models.RatingVersion.id)
            .join(models.Rating)
            .join(models.User, models.User.id == models.Rating.user_id)
            .where(models.User.email == email, models.RatingVersion.status == "pending")
            .order_by(models.RatingVersion.created_at.desc())
        )
    response = admin.post(
        f"/admin/rating/{version_id}/keputusan",
        data={"csrf_token": csrf(admin), "action": "approve", "review_note": "Lolos uji"},
        follow_redirects=True,
    )
    assert "mulai dihitung" in response.text


def test_rating_correction_replaces_score_without_adding_a_rater():
    placement_id = placement_id_by_spot("area-tunggu-utara")
    punggung_id = body_area_id("punggung")

    with TestClient(app) as user:
        login(user, "user@example.com", "User123!")
        user.get(f"/nilai/{placement_id}")
        submitted = user.post(
            f"/nilai/{placement_id}",
            data={
                "csrf_token": csrf(user),
                "usage_date": "2026-11-02",
                f"score_{punggung_id}": "3",
            },
            follow_redirects=True,
        )
        assert "menunggu pemeriksaan admin" in submitted.text

    with TestClient(app) as admin:
        login(admin, "admin@example.com", "Admin123!")
        approve_latest_rating_for_user(admin, "user@example.com")

    with TestClient(app) as public:
        page = public.get(f"/nilai/{placement_id}").text
        assert "4,3" in page
        assert "berdasarkan 7 penilai" in page

    with TestClient(app) as user:
        login(user, "user@example.com", "User123!")
        page = user.get(f"/nilai/{placement_id}").text
        rating_id = re.search(r"/ratings/([^/]+)/koreksi", page).group(1)
        corrected = user.post(
            f"/ratings/{rating_id}/koreksi",
            data={
                "csrf_token": csrf(user),
                "usage_date": "2026-11-02",
                f"score_{punggung_id}": "5",
            },
            follow_redirects=True,
        )
        assert "Rating lama tetap dihitung" in corrected.text

    with TestClient(app) as public:
        assert "4,3" in public.get(f"/nilai/{placement_id}").text

    with TestClient(app) as admin:
        login(admin, "admin@example.com", "Admin123!")
        approve_latest_rating_for_user(admin, "user@example.com")

    with TestClient(app) as public:
        page = public.get(f"/nilai/{placement_id}").text
        assert "4,6" in page
        assert "berdasarkan 7 penilai" in page


def test_rating_correction_requires_rateable_placement():
    info = _create_spot_with_placement("koreksi-can-rate")
    placement_id = info["placement_id"]
    area_id = body_area_id("punggung")
    try:
        with TestClient(app) as user:
            login(user, "user@example.com", "User123!")
            user.get(f"/nilai/{placement_id}")
            submitted = user.post(
                f"/nilai/{placement_id}",
                data={
                    "csrf_token": csrf(user),
                    "usage_date": "2026-11-02",
                    f"score_{area_id}": "2",
                },
                follow_redirects=True,
            )
            assert "menunggu pemeriksaan admin" in submitted.text
            rating_id = re.search(r"/ratings/([^/]+)/koreksi", submitted.text).group(1)

            with SessionLocal() as db:
                db.get(models.Placement, placement_id).brand_id = None
                db.commit()

            correction = user.post(
                f"/ratings/{rating_id}/koreksi",
                data={
                    "csrf_token": csrf(user),
                    "usage_date": "2026-11-03",
                    f"score_{area_id}": "4",
                },
            )
            assert correction.status_code == 404
            assert "Rating untuk penempatan ini belum dibuka" in correction.text

        with SessionLocal() as db:
            rating = db.get(models.Rating, rating_id)
            assert len(rating.versions) == 1
            assert [(s.body_area_id, s.stars) for s in rating.versions[0].scores] == [(area_id, 2)]
    finally:
        _delete_test_spot(info["spot_id"])


def test_rating_rejects_duplicate_area_scores():
    placement_id = placement_id_by_spot("area-tunggu-utara")
    area_id = body_area_id("punggung")
    with SessionLocal() as db:
        before = len(
            db.scalars(
                select(models.Rating).where(models.Rating.placement_id == placement_id)
            ).all()
        )
    with TestClient(app) as client:
        client.get(f"/nilai/{placement_id}")
        body = urlencode(
            [
                ("csrf_token", csrf(client)),
                ("usage_date", "2026-11-02"),
                (f"score_{area_id}", "4"),
                (f"score_{area_id}", "5"),
            ]
        )
        response = client.post(
            f"/nilai/{placement_id}",
            content=body,
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
        assert response.status_code == 400
        assert "hanya boleh dinilai sekali" in response.text

    with SessionLocal() as db:
        after = len(
            db.scalars(
                select(models.Rating).where(models.Rating.placement_id == placement_id)
            ).all()
        )
        assert after == before


def test_pending_rating_correction_rejects_duplicate_area_scores():
    info = _create_spot_with_placement("koreksi-duplikat")
    placement_id = info["placement_id"]
    area_id = body_area_id("punggung")
    try:
        with TestClient(app) as user:
            login(user, "user@example.com", "User123!")
            user.get(f"/nilai/{placement_id}")
            submitted = user.post(
                f"/nilai/{placement_id}",
                data={
                    "csrf_token": csrf(user),
                    "usage_date": "2026-11-02",
                    f"score_{area_id}": "2",
                },
                follow_redirects=True,
            )
            assert "menunggu pemeriksaan admin" in submitted.text
            rating_id = re.search(r"/ratings/([^/]+)/koreksi", submitted.text).group(1)

            body = urlencode(
                [
                    ("csrf_token", csrf(user)),
                    ("usage_date", "2026-11-03"),
                    (f"score_{area_id}", "4"),
                    (f"score_{area_id}", "5"),
                ]
            )
            correction = user.post(
                f"/ratings/{rating_id}/koreksi",
                content=body,
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
            assert correction.status_code == 400
            assert "hanya boleh dinilai sekali" in correction.text

        with SessionLocal() as db:
            rating = db.get(models.Rating, rating_id)
            assert len(rating.versions) == 1
            assert [(s.body_area_id, s.stars) for s in rating.versions[0].scores] == [(area_id, 2)]
    finally:
        _delete_test_spot(info["spot_id"])


def test_search_keeps_nearby_coordinates_when_filters_are_submitted():
    with TestClient(app) as client:
        page = client.get("/", params={"lat": "-6.200000", "lng": "106.820000", "q": "mall"})
        assert page.status_code == 200
        assert 'name="lat" value="-6.200000"' in page.text
        assert 'name="lng" value="106.820000"' in page.text
        assert "Diurutkan dari lokasi terdekat" in page.text
        assert "1 aktif" in page.text


def test_invalid_rating_and_correction_return_to_form_and_preserve_values():
    placement_id = placement_id_by_spot("area-tunggu-utara")
    area_id = body_area_id("punggung")
    with TestClient(app) as client:
        client.get(f"/nilai/{placement_id}")
        payload = {"csrf_token": csrf(client), "usage_date": "2026-11-02"}
        invalid = client.post(f"/nilai/{placement_id}", data=payload)
        assert invalid.status_code == 400
        assert "Beri bintang untuk sedikitnya satu area" in invalid.text
        assert 'value="2026-11-02"' in invalid.text
        assert "rating-form" in invalid.text
        assert "application/json" not in invalid.headers["content-type"]

        invalid_date = client.post(
            f"/nilai/{placement_id}",
            data={**payload, "usage_date": "2026-10-01", f"score_{area_id}": "4"},
        )
        assert invalid_date.status_code == 400
        assert "sebelum penempatan ini" in invalid_date.text
        assert re.search(rf'id="new-{area_id}-4"[^>]*checked', invalid_date.text)

        submitted = client.post(
            f"/nilai/{placement_id}",
            data={**payload, f"score_{area_id}": "4"},
            follow_redirects=True,
        )
        rating_id = re.search(r"/ratings/([^/]+)/koreksi", submitted.text).group(1)
        correction = client.post(f"/ratings/{rating_id}/koreksi", data=payload)
        assert correction.status_code == 400
        assert "Beri bintang untuk sedikitnya satu area" in correction.text
        assert 'value="2026-11-02"' in correction.text
        assert re.search(rf'id="correct-{area_id}-0"[^>]*checked', correction.text)

        rejected_csrf = client.post(
            f"/nilai/{placement_id}", data={**payload, "csrf_token": "wrong"}
        )
        assert rejected_csrf.status_code == 403


def test_rating_score_file_upload_is_rejected_as_invalid_star_value():
    placement_id = placement_id_by_spot("area-tunggu-utara")
    area_id = body_area_id("punggung")
    with SessionLocal() as db:
        before = len(
            db.scalars(
                select(models.Rating).where(models.Rating.placement_id == placement_id)
            ).all()
        )
    with TestClient(app) as client:
        client.get(f"/nilai/{placement_id}")
        response = client.post(
            f"/nilai/{placement_id}",
            data={"csrf_token": csrf(client), "usage_date": "2026-11-02"},
            files={f"score_{area_id}": ("bintang.txt", b"5", "text/plain")},
        )
        assert response.status_code == 400
        assert "Bintang harus berupa angka 1 sampai 5" in response.text

    with SessionLocal() as db:
        after = len(
            db.scalars(
                select(models.Rating).where(models.Rating.placement_id == placement_id)
            ).all()
        )
        assert after == before


def test_rating_rejects_invalid_dates_stars_and_unsupported_area():
    placement_id = placement_id_by_spot("area-tunggu-utara")
    area_id = body_area_id("punggung")
    with SessionLocal() as db:
        original_effective_to = db.get(models.Placement, placement_id).effective_to
    try:
        with TestClient(app) as client:
            client.get(f"/nilai/{placement_id}")
            base = {"csrf_token": csrf(client), "usage_date": "2026-11-02"}

            invalid_date = client.post(
                f"/nilai/{placement_id}",
                data={**base, "usage_date": "bukan-tanggal", f"score_{area_id}": "4"},
            )
            assert invalid_date.status_code == 400
            assert "Tanggal pemakaian wajib diisi dengan benar" in invalid_date.text

            future_date = date.today() + timedelta(days=1)
            future = client.post(
                f"/nilai/{placement_id}",
                data={**base, "usage_date": future_date.isoformat(), f"score_{area_id}": "4"},
            )
            assert future.status_code == 400
            assert "Tanggal pemakaian tidak boleh berada di masa depan" in future.text

            unsupported = client.post(
                f"/nilai/{placement_id}", data={**base, "score_area-tidak-ada": "4"}
            )
            assert unsupported.status_code == 400
            assert "Area yang dinilai tidak didukung" in unsupported.text

            non_numeric = client.post(
                f"/nilai/{placement_id}", data={**base, f"score_{area_id}": "abc"}
            )
            assert non_numeric.status_code == 400
            assert "Bintang harus berupa angka 1 sampai 5" in non_numeric.text

            out_of_range = client.post(
                f"/nilai/{placement_id}", data={**base, f"score_{area_id}": "6"}
            )
            assert out_of_range.status_code == 400
            assert "Bintang harus berada antara 1 dan 5" in out_of_range.text

            with SessionLocal() as db:
                db.get(models.Placement, placement_id).effective_to = date(2026, 11, 1)
                db.commit()
            closed = client.post(f"/nilai/{placement_id}", data={**base, f"score_{area_id}": "4"})
            assert closed.status_code == 400
            assert "Tanggal pemakaian berada setelah penempatan ini ditutup" in closed.text
    finally:
        with SessionLocal() as db:
            db.get(models.Placement, placement_id).effective_to = original_effective_to
            db.commit()


def test_rating_rate_limit_blocks_submission(monkeypatch):
    monkeypatch.setattr("app.config.RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr("app.web.rating_limiter.max_events", 0)
    placement_id = placement_id_by_spot("area-tunggu-utara")
    area_id = body_area_id("punggung")
    with TestClient(app) as client:
        client.get(f"/nilai/{placement_id}")
        blocked = client.post(
            f"/nilai/{placement_id}",
            data={
                "csrf_token": csrf(client),
                "usage_date": "2026-11-02",
                f"score_{area_id}": "4",
            },
        )
        assert blocked.status_code == 429
        assert "Terlalu banyak pengiriman rating" in blocked.text


def test_rating_correction_rate_limit_blocks_submission(monkeypatch):
    monkeypatch.setattr("app.config.RATE_LIMIT_ENABLED", True)
    info = _create_spot_with_placement("rating-limit-koreksi")
    area_id = body_area_id("punggung")
    try:
        with SessionLocal() as db:
            user = db.scalar(select(models.User).where(models.User.email == "user@example.com"))
            rating = models.Rating(placement_id=info["placement_id"], user_id=user.id)
            db.add(rating)
            db.flush()
            version = models.RatingVersion(
                rating_id=rating.id,
                version_no=1,
                usage_date=date(2026, 11, 1),
                status="approved",
            )
            db.add(version)
            db.flush()
            db.add(
                models.RatingAreaScore(rating_version_id=version.id, body_area_id=area_id, stars=5)
            )
            rating.active_version_id = version.id
            db.commit()
            rating_id = rating.id

        with TestClient(app) as user_client:
            login(user_client, "user@example.com", "User123!")
            user_client.get(f"/nilai/{info['placement_id']}")
            monkeypatch.setattr("app.web.rating_limiter.max_events", 0)
            blocked = user_client.post(
                f"/ratings/{rating_id}/koreksi",
                data={
                    "csrf_token": csrf(user_client),
                    "usage_date": "2026-11-02",
                    f"score_{area_id}": "3",
                },
            )
            assert blocked.status_code == 429
            assert "Terlalu banyak pengiriman rating" in blocked.text

        with SessionLocal() as db:
            assert db.get(models.Rating, rating_id).pending_version_id is None
    finally:
        _delete_test_spot(info["spot_id"])


def test_csrf_rejects_non_ascii_token_with_403():
    with TestClient(app) as client:
        client.get("/masuk")
        rejected = client.post(
            "/masuk",
            data={
                "csrf_token": "salah-é",
                "email": "user@example.com",
                "password": "User123!",
            },
        )
        assert rejected.status_code == 403


def test_rating_page_reports_unavailable_placement_without_supported_areas():
    info = _create_spot_with_placement("rating-tutup")
    try:
        with SessionLocal() as db:
            db.get(models.Placement, info["placement_id"]).brand_id = None
            db.commit()

        with TestClient(app) as client:
            page = client.get(f"/nilai/{info['placement_id']}")
            assert page.status_code == 200
            assert "Rating belum dibuka" in page.text

            posted = client.post(
                f"/nilai/{info['placement_id']}",
                data={
                    "csrf_token": csrf(client),
                    "usage_date": "2026-11-02",
                    f"score_{body_area_id('punggung')}": "4",
                },
            )
            assert posted.status_code == 404
            assert "belum dibuka" in posted.text
    finally:
        _delete_test_spot(info["spot_id"])


def test_rating_rejected_and_correction_blocked_when_spot_tidak_ada():
    info = _create_spot_with_placement("rating-tidak-ada")
    placement_id = info["placement_id"]
    area_id = body_area_id("punggung")
    try:
        with TestClient(app) as user:
            login(user, "user@example.com", "User123!")
            user.get(f"/nilai/{placement_id}")
            submitted = user.post(
                f"/nilai/{placement_id}",
                data={
                    "csrf_token": csrf(user),
                    "usage_date": "2026-11-02",
                    f"score_{area_id}": "2",
                },
                follow_redirects=True,
            )
            assert "menunggu pemeriksaan admin" in submitted.text
            rating_id = re.search(r"/ratings/([^/]+)/koreksi", submitted.text).group(1)

            with SessionLocal() as db:
                db.get(models.Spot, info["spot_id"]).existence_status = "tidak_ada"
                db.commit()

            detail = user.get(f"/venue/{info['venue_slug']}/titik/{info['spot_slug']}")
            assert detail.status_code == 200
            assert f'href="/nilai/{placement_id}"' not in detail.text
            assert "titik ini sudah ditandai tidak ada" in detail.text

            page = user.get(f"/nilai/{placement_id}")
            assert page.status_code == 200
            assert "Rating belum dibuka" in page.text
            assert "Titik ini sudah ditandai tidak ada" in page.text
            assert "rating-form" not in page.text

            posted = user.post(
                f"/nilai/{placement_id}",
                data={
                    "csrf_token": csrf(user),
                    "usage_date": "2026-11-02",
                    f"score_{area_id}": "4",
                },
            )
            assert posted.status_code == 404
            assert "belum dibuka" in posted.text

            corrected = user.post(
                f"/ratings/{rating_id}/koreksi",
                data={
                    "csrf_token": csrf(user),
                    "usage_date": "2026-11-03",
                    f"score_{area_id}": "4",
                },
            )
            assert corrected.status_code == 404
            assert "belum dibuka" in corrected.text

        with SessionLocal() as db:
            ratings = db.scalars(
                select(models.Rating).where(models.Rating.placement_id == placement_id)
            ).all()
            assert len(ratings) == 1
            assert len(ratings[0].versions) == 1
            assert [(s.body_area_id, s.stars) for s in ratings[0].versions[0].scores] == [
                (area_id, 2)
            ]
    finally:
        _delete_test_spot(info["spot_id"])


def test_rating_mutations_require_ownership_and_missing_rating_returns_404():
    info = _create_spot_with_placement("rating-akses")
    area_id = body_area_id("punggung")
    try:
        with SessionLocal() as db:
            user = db.scalar(select(models.User).where(models.User.email == "user@example.com"))
            rating = models.Rating(placement_id=info["placement_id"], user_id=user.id)
            db.add(rating)
            db.commit()
            rating_id = rating.id

        with TestClient(app) as owner:
            login(owner, "user@example.com", "User123!")
            with SessionLocal() as db:
                db.get(models.Placement, info["placement_id"]).is_published = False
                db.commit()
            hidden = owner.post(
                f"/ratings/{rating_id}/koreksi",
                data={
                    "csrf_token": csrf(owner),
                    "usage_date": "2026-11-02",
                    f"score_{area_id}": "4",
                },
            )
            assert hidden.status_code == 404

        with TestClient(app) as other:
            login(other, "petugas@example.com", "Petugas123!")
            forbidden_correction = other.post(
                f"/ratings/{rating_id}/koreksi",
                data={
                    "csrf_token": csrf(other),
                    "usage_date": "2026-11-02",
                    f"score_{area_id}": "4",
                },
            )
            assert forbidden_correction.status_code == 403
            forbidden_delete = other.post(
                f"/ratings/{rating_id}/hapus",
                data={"csrf_token": csrf(other)},
            )
            assert forbidden_delete.status_code == 403

        with TestClient(app) as public:
            public.get("/")
            missing_delete = public.post(
                "/ratings/tidak-ada/hapus", data={"csrf_token": csrf(public)}
            )
            assert missing_delete.status_code == 404
            missing_correction = public.post(
                "/ratings/tidak-ada/koreksi", data={"csrf_token": csrf(public)}
            )
            assert missing_correction.status_code == 404
    finally:
        _delete_test_spot(info["spot_id"])


def test_hidden_placements_cannot_receive_public_ratings():
    placement_id = placement_id_by_spot("area-tunggu-utara")
    with SessionLocal() as db:
        placement = db.get(models.Placement, placement_id)
        placement.is_published = False
        db.commit()
    try:
        with TestClient(app) as client:
            client.get("/")
            assert client.get(f"/nilai/{placement_id}").status_code == 404
            response = client.post(
                f"/nilai/{placement_id}",
                data={
                    "csrf_token": csrf(client),
                    "usage_date": "2026-11-02",
                    f"score_{body_area_id('punggung')}": "5",
                },
            )
            assert response.status_code == 404
    finally:
        with SessionLocal() as db:
            db.get(models.Placement, placement_id).is_published = True
            db.commit()


def test_combined_placement_filters_match_the_same_chairs():
    with SessionLocal() as db:
        spot = db.scalar(select(models.Spot).where(models.Spot.slug == "area-tunggu-utara"))
        other_type = db.scalar(
            select(models.ChairType).where(models.ChairType.name == "Tipe Punggung dan Kaki")
        )
        first_placement = spot.placements[0]
        venue_id = spot.venue_id
        original_brand_id = first_placement.brand_id
        other_brand_id = other_type.brand_id
        extra = models.Placement(
            spot_id=spot.id,
            brand_id=other_type.brand_id,
            chair_type_id=other_type.id,
            quantity=5,
            payment_methods="e_money",
            cost_type="berbayar_per_sesi",
        )
        db.add(extra)
        db.commit()
        extra_id = extra.id
    try:
        with TestClient(app) as client:

            def slugs(**params):
                result = client.get(f"/api/v1/venues/{venue_id}/spots", params=params).json()
                return [spot["slug"] for spot in result["spots"]]

            assert "area-tunggu-utara" not in slugs(brand_id=other_brand_id, payment="qris")
            assert "area-tunggu-utara" not in slugs(
                brand_id=original_brand_id, payment="qris", min_qty="4"
            )
            assert "area-tunggu-utara" in slugs(
                brand_id=other_brand_id, payment="e_money", min_qty="5"
            )
    finally:
        with SessionLocal() as db:
            db.delete(db.get(models.Placement, extra_id))
            db.commit()


def test_payment_filter_is_pushed_down_and_respects_token_boundaries():
    info = _create_spot_with_placement("pembayaran")
    try:
        path = f"/api/v1/venues/{info['venue_id']}/spots?payment=qris"
        with TestClient(app) as client:
            statements = _capture_selects_for_path(client, path)
            spot_selects = [stmt for stmt in statements if "FROM spots" in stmt]
            assert spot_selects, "\n---\n".join(statements)
            assert any(
                "payment_methods" in stmt and "LIKE" in stmt.upper() for stmt in spot_selects
            ), "\n---\n".join(spot_selects)

            result = client.get(path).json()
            assert info["spot_slug"] in [spot["slug"] for spot in result["spots"]]

            with SessionLocal() as db:
                db.get(models.Placement, info["placement_id"]).payment_methods = "bukanqris"
                db.commit()
            result = client.get(path).json()
            assert info["spot_slug"] not in [spot["slug"] for spot in result["spots"]]

            with SessionLocal() as db:
                db.get(models.Placement, info["placement_id"]).payment_methods = "e_money;qris"
                db.commit()
            result = client.get(path).json()
            assert info["spot_slug"] in [spot["slug"] for spot in result["spots"]]

            unknown = client.get(f"/api/v1/venues/{info['venue_id']}/spots?payment=ngawur").json()
            assert unknown["spots"] == []
    finally:
        _delete_test_spot(info["spot_id"])


def test_health_and_robots():
    with TestClient(app) as client:
        assert client.get("/health").json()["database"] == "ok"
        robots = client.get("/robots.txt")
        assert robots.status_code == 200
        assert "Disallow: /admin" in robots.text
        assert "Disallow: /akun" in robots.text
        assert "Disallow: /photos" in robots.text


def test_security_headers_include_hsts_only_in_production(monkeypatch):
    with TestClient(app) as client:
        assert "strict-transport-security" not in client.get("/").headers

        monkeypatch.setattr(config, "IS_PRODUCTION", True)
        headers = client.get("/").headers
        assert headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"


def test_login_rate_limit_blocks_repeated_attempts(monkeypatch):
    monkeypatch.setattr("app.config.RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr("app.web.login_limiter.max_events", 0)
    with TestClient(app) as client:
        client.get("/masuk")
        blocked = client.post(
            "/masuk",
            data={
                "csrf_token": csrf(client),
                "email": "admin@example.com",
                "password": "Admin123!",
            },
        )
        assert blocked.status_code == 429
        assert "Terlalu banyak percobaan masuk" in blocked.text


def test_login_rejects_unknown_email_and_inactive_user_with_same_message():
    email = "nonaktif-uji@example.com"
    with SessionLocal() as db:
        from app.security import hash_password

        user = models.User(
            name="Akun Nonaktif",
            email=email,
            password_hash=hash_password("Sandal99"),
            role="public",
            is_active=False,
        )
        db.add(user)
        db.commit()
    try:
        with TestClient(app) as client:
            client.get("/masuk")
            unknown = client.post(
                "/masuk",
                data={
                    "csrf_token": csrf(client),
                    "email": "tidak-terdaftar@example.com",
                    "password": "Sandal99",
                },
            )
            assert unknown.status_code == 400
            assert "Email atau kata sandi tidak cocok." in unknown.text

            client.get("/masuk")
            inactive = client.post(
                "/masuk",
                data={"csrf_token": csrf(client), "email": email, "password": "Sandal99"},
            )
            assert inactive.status_code == 400
            assert "Email atau kata sandi tidak cocok." in inactive.text
    finally:
        with SessionLocal() as db:
            user = db.scalar(select(models.User).where(models.User.email == email))
            if user is not None:
                db.delete(user)
                db.commit()


def test_login_runs_exactly_one_password_verification_per_attempt(monkeypatch):
    from app.routes import auth

    inactive_email = "nonaktif-timing@example.com"
    with SessionLocal() as db:
        from app.security import hash_password

        db.add(
            models.User(
                name="Akun Nonaktif Timing",
                email=inactive_email,
                password_hash=hash_password("Sandal99"),
                role="public",
                is_active=False,
            )
        )
        db.commit()

    calls: list[str] = []
    original_verify = auth.verify_password

    def counting_verify(password, stored_hash):
        calls.append(password)
        return original_verify(password, stored_hash)

    monkeypatch.setattr(auth, "verify_password", counting_verify)
    attempts = [
        ("tidak-terdaftar@example.com", "Sandal99"),
        (inactive_email, "Sandal99"),
        ("user@example.com", "Salah123"),
        ("user@example.com", "User123!"),
    ]
    try:
        with TestClient(app) as client:
            for email, password in attempts:
                client.get("/masuk")
                before = len(calls)
                response = client.post(
                    "/masuk",
                    data={"csrf_token": csrf(client), "email": email, "password": password},
                    follow_redirects=False,
                )
                assert response.status_code in {303, 400}
                assert len(calls) - before == 1, email
    finally:
        with SessionLocal() as db:
            user = db.scalar(select(models.User).where(models.User.email == inactive_email))
            if user is not None:
                db.delete(user)
                db.commit()


def test_logout_invalidates_session_and_clears_cookie():
    with TestClient(app) as client:
        login(client, "user@example.com", "User123!")
        assert client.get("/masuk", follow_redirects=False).headers["location"] == "/"
        raw_cookie = client.cookies.get("kpf_session")
        assert raw_cookie

        from app.security import token_hash

        with SessionLocal() as db:
            session = db.scalar(
                select(models.Session).where(models.Session.token_hash == token_hash(raw_cookie))
            )
            assert session is not None
            session_id = session.id

        response = client.post(
            "/keluar",
            data={"csrf_token": csrf(client)},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/"
        assert "kpf_session" in response.headers.get("set-cookie", "")

        with SessionLocal() as db:
            assert db.get(models.Session, session_id) is None

        protected = client.get("/akun/rating-saya", follow_redirects=False)
        assert protected.status_code == 303
        assert protected.headers["location"].startswith("/masuk")


def test_register_rejects_invalid_input_and_duplicate_email():
    with TestClient(app) as client:
        client.get("/daftar")
        base = {"csrf_token": csrf(client), "password": "Sandal99", "confirm": "Sandal99"}
        invalid = client.post(
            "/daftar",
            data={**base, "name": "A", "email": "valid-uji@example.com"},
        )
        assert invalid.status_code == 400
        assert "minimal" in invalid.text

        client.get("/daftar")
        duplicate = client.post(
            "/daftar",
            data={
                **base,
                "csrf_token": csrf(client),
                "name": "Pengguna Duplikat",
                "email": "user@example.com",
            },
        )
        assert duplicate.status_code == 400
        assert "Email sudah digunakan." in duplicate.text


def test_register_rate_limit_blocks_repeated_attempts(monkeypatch):
    monkeypatch.setattr("app.config.RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr("app.web.register_limiter.max_events", 0)
    with TestClient(app) as client:
        client.get("/daftar")
        blocked = client.post(
            "/daftar",
            data={
                "csrf_token": csrf(client),
                "name": "Dibatasi",
                "email": "dibatasi@example.com",
                "password": "Sandal99",
                "confirm": "Sandal99",
            },
        )
        assert blocked.status_code == 429
        assert "Terlalu banyak pendaftaran" in blocked.text


def test_register_rejects_mismatched_or_weak_password():
    email = "penguji@example.com"
    try:
        with TestClient(app) as client:
            client.get("/daftar")
            base = {
                "csrf_token": csrf(client),
                "name": "Penguji Daftar",
                "email": email,
            }
            mismatch = client.post(
                "/daftar", data={**base, "password": "Sandal99", "confirm": "Sandal98"}
            )
            assert mismatch.status_code == 400
            assert "Konfirmasi kata sandi tidak sama" in mismatch.text

            weak = client.post(
                "/daftar",
                data={**base, "password": "sandalyangpanjang", "confirm": "sandalyangpanjang"},
            )
            assert weak.status_code == 400
            assert "huruf dan angka" in weak.text

            ok = client.post(
                "/daftar",
                data={**base, "password": "Sandal99", "confirm": "Sandal99"},
                follow_redirects=False,
            )
            assert ok.status_code == 303
    finally:
        with SessionLocal() as db:
            user = db.scalar(select(models.User).where(models.User.email == email))
            if user is not None:
                for session in db.scalars(
                    select(models.Session).where(models.Session.user_id == user.id)
                ).all():
                    db.delete(session)
                db.delete(user)
                db.commit()


def test_register_rejects_fields_longer_than_schema_limits():
    long_name_email = "uji-nama-panjang@example.com"
    long_email = "a" * 250 + "@example.com"
    try:
        with TestClient(app) as client:
            client.get("/daftar")
            base = {
                "csrf_token": csrf(client),
                "password": "Sandal99",
                "confirm": "Sandal99",
            }
            long_name = client.post(
                "/daftar",
                data={**base, "name": "A" * 121, "email": long_name_email},
                follow_redirects=False,
            )
            assert long_name.status_code == 400
            assert "terlalu panjang" in long_name.text

            oversized_email = client.post(
                "/daftar",
                data={**base, "name": "Penguji Email", "email": long_email},
                follow_redirects=False,
            )
            assert oversized_email.status_code == 400
            assert "terlalu panjang" in oversized_email.text

            both_invalid = client.post(
                "/daftar",
                data={
                    **base,
                    "name": "A" * 121,
                    "email": long_name_email,
                    "password": "pendek",
                    "confirm": "pendek",
                },
                follow_redirects=False,
            )
            assert both_invalid.status_code == 400
            assert "terlalu panjang" in both_invalid.text

        with SessionLocal() as db:
            assert (
                db.scalar(select(models.User).where(models.User.email == long_name_email)) is None
            )
            assert db.scalar(select(models.User).where(models.User.email == long_email)) is None
    finally:
        with SessionLocal() as db:
            for email in (long_name_email, long_email):
                user = db.scalar(select(models.User).where(models.User.email == email))
                if user is not None:
                    db.delete(user)
            db.commit()


def test_register_accepts_non_ascii_letters_with_digit():
    email = "penguji-unicode@example.com"
    try:
        with TestClient(app) as client:
            client.get("/daftar")
            response = client.post(
                "/daftar",
                data={
                    "csrf_token": csrf(client),
                    "name": "Penguji Unicode",
                    "email": email,
                    "password": "ñúñú1234",
                    "confirm": "ñúñú1234",
                },
                follow_redirects=False,
            )
            assert response.status_code == 303
            with SessionLocal() as db:
                user = db.scalar(select(models.User).where(models.User.email == email))
                assert user is not None
                assert verify_password("ñúñú1234", user.password_hash)
    finally:
        with SessionLocal() as db:
            user = db.scalar(select(models.User).where(models.User.email == email))
            if user is not None:
                db.delete(user)
                db.commit()


def test_unpublished_venue_hides_spot_detail_and_type_listing():
    with SessionLocal() as db:
        venue = db.scalar(select(models.Venue).where(models.Venue.slug == "mall-demo-selatan"))
        venue.is_published = False
        db.commit()
    try:
        with TestClient(app) as client:
            assert client.get("/venue/mall-demo-selatan").status_code == 404
            assert (
                client.get("/venue/mall-demo-selatan/titik/dekat-eskalator-timur").status_code
                == 404
            )
            names = [v["name"] for v in client.get("/api/v1/venues").json()["venues"]]
            assert "Mall Demo Selatan" not in names
            type_page = client.get("/merk/merk-aruna-contoh/tipe-seluruh-badan-dua")
            assert type_page.status_code == 200
            assert "Mall Demo Selatan" not in type_page.text
    finally:
        with SessionLocal() as db:
            venue = db.scalar(select(models.Venue).where(models.Venue.slug == "mall-demo-selatan"))
            venue.is_published = True
            db.commit()


def test_create_proposal_rejects_unknown_existence_status():
    with SessionLocal() as db:
        venue_id = db.scalar(
            select(models.Venue.id).where(models.Venue.slug == "mall-demo-selatan")
        )
    with TestClient(app) as petugas:
        login(petugas, "petugas@example.com", "Petugas123!")
        petugas.get("/internal/usulan-baru")
        response = petugas.post(
            "/internal/usulan-baru",
            data={
                "csrf_token": csrf(petugas),
                "existing_venue_id": venue_id,
                "venue_name": "",
                "spot_name": "Titik uji status",
                "floor": "1",
                "zone_landmark": "Di dekat uji status",
                "existence_status": "entahlah",
            },
        )
        assert response.status_code == 400
        assert "Status keberadaan tidak dikenali" in response.text


def test_create_proposal_rejects_unknown_placement_codes():
    with SessionLocal() as db:
        venue_id = db.scalar(
            select(models.Venue.id).where(models.Venue.slug == "mall-demo-selatan")
        )
    cases = [
        ({"cost_type": "ngawur"}, "Jenis biaya tidak dikenali"),
        ({"tariff_type": "ngawur"}, "Tipe tarif tidak dikenali"),
        ({"payment_methods": ["ngawur"]}, "Metode pembayaran tidak dikenali"),
    ]
    with SessionLocal() as db:
        before = len(
            db.scalars(
                select(models.ChangeRequest.id).where(
                    models.ChangeRequest.kind == "create_location"
                )
            ).all()
        )
    with TestClient(app) as petugas:
        login(petugas, "petugas@example.com", "Petugas123!")
        petugas.get("/internal/usulan-baru")
        for extra, message in cases:
            response = petugas.post(
                "/internal/usulan-baru",
                data={
                    "csrf_token": csrf(petugas),
                    "existing_venue_id": venue_id,
                    "venue_name": "",
                    "spot_name": "Titik uji kode penempatan",
                    "floor": "1",
                    "zone_landmark": "Di dekat uji kode penempatan",
                    "existence_status": "ada",
                    **extra,
                },
            )
            assert response.status_code == 400
            assert message in response.text
        with SessionLocal() as db:
            after = len(
                db.scalars(
                    select(models.ChangeRequest.id).where(
                        models.ChangeRequest.kind == "create_location"
                    )
                ).all()
            )
        assert after == before


def test_placement_change_rejects_unknown_placement_codes():
    info = _create_spot_with_placement("kode-penempatan")
    try:
        cases = [
            ({"cost_type": "ngawur", "payment_methods": []}, "Jenis biaya tidak dikenali"),
            (
                {"cost_type": "berbayar_per_sesi", "tariff_type": "ngawur"},
                "Tipe tarif tidak dikenali",
            ),
            (
                {"cost_type": "berbayar_per_sesi", "payment_methods": ["ngawur"]},
                "Metode pembayaran tidak dikenali",
            ),
        ]
        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            url = f"/internal/penempatan/{info['placement_id']}/usulkan"
            petugas.get(url)
            for extra, message in cases:
                response = petugas.post(
                    url,
                    data={
                        "csrf_token": csrf(petugas),
                        "action": "replace",
                        "effective_to": "2026-11-10",
                        "brand_id": "",
                        "chair_type_id": "",
                        "payment_methods": [],
                        **extra,
                    },
                )
                assert response.status_code == 400
                assert message in response.text
        with SessionLocal() as db:
            assert (
                db.scalar(
                    select(models.ChangeRequest.id).where(
                        models.ChangeRequest.target_spot_id == info["spot_id"]
                    )
                )
                is None
            )
    finally:
        _delete_test_spot(info["spot_id"])


def test_internal_proposals_reject_file_uploads_in_multiselect_fields():
    with SessionLocal() as db:
        venue_id = db.scalar(
            select(models.Venue.id).where(models.Venue.slug == "mall-demo-selatan")
        )
        spot_id = db.scalar(select(models.Spot.id).where(models.Spot.slug == "area-tunggu-utara"))

    with TestClient(app) as petugas:
        login(petugas, "petugas@example.com", "Petugas123!")
        petugas.get("/internal/usulan-baru")
        base = {
            "csrf_token": csrf(petugas),
            "existing_venue_id": venue_id,
            "venue_name": "",
            "spot_name": "Titik uji unggah berkas",
            "floor": "1",
            "zone_landmark": "Di dekat uji unggah berkas",
            "existence_status": "ada",
        }
        for field in ("access_groups", "payment_methods"):
            with SessionLocal() as db:
                before = len(
                    db.scalars(
                        select(models.ChangeRequest).where(
                            models.ChangeRequest.kind == "create_location"
                        )
                    ).all()
                )
            response = petugas.post(
                "/internal/usulan-baru",
                data=base,
                files={field: ("pilihan.txt", b"umum", "text/plain")},
            )
            assert response.status_code == 400
            assert field in response.text
            with SessionLocal() as db:
                after = len(
                    db.scalars(
                        select(models.ChangeRequest).where(
                            models.ChangeRequest.kind == "create_location"
                        )
                    ).all()
                )
            assert after == before

        petugas.get(f"/internal/titik/{spot_id}/usulkan")
        with SessionLocal() as db:
            before = len(
                db.scalars(
                    select(models.ChangeRequest).where(
                        models.ChangeRequest.target_spot_id == spot_id,
                        models.ChangeRequest.kind == "spot_update",
                    )
                ).all()
            )
        response = petugas.post(
            f"/internal/titik/{spot_id}/usulkan",
            data={"csrf_token": csrf(petugas)},
            files={"access_groups": ("pilihan.txt", b"umum", "text/plain")},
        )
        assert response.status_code == 400
        assert "access_groups" in response.text
        with SessionLocal() as db:
            after = len(
                db.scalars(
                    select(models.ChangeRequest).where(
                        models.ChangeRequest.target_spot_id == spot_id,
                        models.ChangeRequest.kind == "spot_update",
                    )
                ).all()
            )
        assert after == before

    info = _create_spot_with_placement("unggah-berkas")
    try:
        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            petugas.get(f"/internal/penempatan/{info['placement_id']}/usulkan")
            response = petugas.post(
                f"/internal/penempatan/{info['placement_id']}/usulkan",
                data={
                    "csrf_token": csrf(petugas),
                    "action": "replace",
                    "effective_to": "2026-11-10",
                },
                files={"payment_methods": ("pilihan.txt", b"qris", "text/plain")},
            )
            assert response.status_code == 400
            assert "payment_methods" in response.text
        with SessionLocal() as db:
            assert (
                db.scalar(
                    select(models.ChangeRequest.id).where(
                        models.ChangeRequest.target_spot_id == info["spot_id"]
                    )
                )
                is None
            )
    finally:
        _delete_test_spot(info["spot_id"])


def test_rejected_proposal_discards_staged_photo():
    from io import BytesIO

    from PIL import Image as PILImage

    from app.db import UPLOAD_DIR

    buffer = BytesIO()
    PILImage.new("RGB", (4, 4), "red").save(buffer, format="PNG")
    photo_bytes = buffer.getvalue()

    with TestClient(app) as petugas:
        login(petugas, "petugas@example.com", "Petugas123!")
        petugas.get("/internal/usulan-baru")
        response = petugas.post(
            "/internal/usulan-baru",
            data={
                "csrf_token": csrf(petugas),
                "existing_venue_id": "",
                "venue_name": "Venue Uji Foto",
                "venue_category": "lainnya",
                "address": "Jl. Uji Foto No. 1",
                "admin_city": "Jakarta Pusat",
                "latitude": "-6.1900",
                "longitude": "106.8300",
                "spot_name": "Titik Uji Foto",
                "floor": "1",
                "zone_landmark": "Di dekat loket uji",
                "photo_intended_use": "bukti_internal",
            },
            files={"photo": ("contoh.png", photo_bytes, "image/png")},
            follow_redirects=True,
        )
        assert "menunggu pemeriksaan admin" in response.text

    with SessionLocal() as db:
        change_id = db.scalar(
            select(models.ChangeRequest)
            .where(models.ChangeRequest.kind == "create_location")
            .order_by(models.ChangeRequest.created_at.desc())
        ).id
        staged_name = db.get(models.ChangeRequest, change_id).staged_photo_name
        assert staged_name and (UPLOAD_DIR / staged_name).exists()

    with TestClient(app) as admin:
        login(admin, "admin@example.com", "Admin123!")
        rejected = admin.post(
            f"/admin/usulan/{change_id}/keputusan",
            data={
                "csrf_token": csrf(admin),
                "action": "reject",
                "review_note": "Data kurang jelas.",
            },
            follow_redirects=True,
        )
        assert "ditolak" in rejected.text

    with SessionLocal() as db:
        item = db.get(models.ChangeRequest, change_id)
        assert item.staged_photo_name is None
        assert not (UPLOAD_DIR / staged_name).exists()


def test_failed_proposal_commit_removes_staged_photo(monkeypatch):
    from io import BytesIO

    from PIL import Image as PILImage
    from sqlalchemy import func
    from sqlalchemy.exc import IntegrityError

    from app.db import UPLOAD_DIR

    buffer = BytesIO()
    PILImage.new("RGB", (4, 4), "red").save(buffer, format="PNG")
    photo_bytes = buffer.getvalue()
    before_files = {path.name for path in UPLOAD_DIR.glob("staged-*")}
    with SessionLocal() as db:
        before_requests = db.scalar(select(func.count()).select_from(models.ChangeRequest))

    def fail_commit(self):
        raise IntegrityError("INSERT INTO change_requests", {}, Exception("boom"))

    with TestClient(app) as petugas:
        login(petugas, "petugas@example.com", "Petugas123!")
        petugas.get("/internal/usulan-baru")
        with monkeypatch.context() as patch:
            patch.setattr(Session, "commit", fail_commit)
            response = petugas.post(
                "/internal/usulan-baru",
                data={
                    "csrf_token": csrf(petugas),
                    "existing_venue_id": "",
                    "venue_name": "Venue Uji Gagal Simpan",
                    "venue_category": "lainnya",
                    "address": "Jl. Uji Gagal No. 1",
                    "admin_city": "Jakarta Pusat",
                    "latitude": "-6.1900",
                    "longitude": "106.8300",
                    "spot_name": "Titik Uji Gagal Simpan",
                    "floor": "1",
                    "zone_landmark": "Di dekat loket uji gagal",
                    "photo_intended_use": "bukti_internal",
                },
                files={"photo": ("contoh.png", photo_bytes, "image/png")},
                follow_redirects=True,
            )
        assert response.status_code == 200
        assert "Usulan gagal disimpan" in response.text

    assert {path.name for path in UPLOAD_DIR.glob("staged-*")} == before_files
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(models.ChangeRequest)) == before_requests


def test_photo_upload_rejects_invalid_format_size_and_dimensions():
    from io import BytesIO

    from PIL import Image as PILImage

    gif_buffer = BytesIO()
    PILImage.new("RGB", (4, 4), "red").save(gif_buffer, format="GIF")
    bomb_buffer = BytesIO()
    PILImage.new("1", (7100, 7100)).save(bomb_buffer, format="PNG")
    cases = [
        ("rusak.png", b"bukan-gambar", "Berkas yang diunggah harus berupa gambar"),
        (
            "animasi.gif",
            gif_buffer.getvalue(),
            "Format foto yang diterima adalah JPG, PNG, atau WebP",
        ),
        ("besar.png", b"0" * (5 * 1024 * 1024 + 1), "Foto tidak boleh lebih dari 5 MB"),
        ("raksasa.png", bomb_buffer.getvalue(), "Dimensi foto terlalu besar"),
    ]

    with TestClient(app) as petugas:
        login(petugas, "petugas@example.com", "Petugas123!")
        petugas.get("/internal/usulan-baru")
        for filename, payload, expected_message in cases:
            with SessionLocal() as db:
                before = len(
                    db.scalars(
                        select(models.ChangeRequest).where(
                            models.ChangeRequest.kind == "create_location"
                        )
                    ).all()
                )
            response = petugas.post(
                "/internal/usulan-baru",
                data={
                    "csrf_token": csrf(petugas),
                    "existing_venue_id": "",
                    "venue_name": "Venue Uji Unggahan",
                    "venue_category": "lainnya",
                    "address": "Jl. Uji Unggahan No. 1",
                    "admin_city": "Jakarta Pusat",
                    "latitude": "-6.1900",
                    "longitude": "106.8300",
                    "spot_name": "Titik Uji Unggahan",
                    "floor": "1",
                    "zone_landmark": "Di dekat loket unggahan",
                },
                files={"photo": (filename, payload, "image/png")},
            )
            assert response.status_code == 400
            assert expected_message in response.text
            with SessionLocal() as db:
                after = len(
                    db.scalars(
                        select(models.ChangeRequest).where(
                            models.ChangeRequest.kind == "create_location"
                        )
                    ).all()
                )
            assert after == before


def test_owner_can_delete_their_own_rating():
    placement_id = placement_id_by_spot("area-makan-selatan")
    punggung_id = body_area_id("punggung")
    with TestClient(app) as user:
        login(user, "user@example.com", "User123!")
        user.get(f"/nilai/{placement_id}")
        submitted = user.post(
            f"/nilai/{placement_id}",
            data={
                "csrf_token": csrf(user),
                "usage_date": "2026-11-02",
                f"score_{punggung_id}": "4",
            },
            follow_redirects=True,
        )
        assert "menunggu pemeriksaan admin" in submitted.text
        rating_id = re.search(r"/ratings/([^/]+)/hapus", submitted.text).group(1)

        with SessionLocal() as db:
            assert db.get(models.Rating, rating_id) is not None

        deleted = user.post(
            f"/ratings/{rating_id}/hapus",
            data={"csrf_token": csrf(user)},
            follow_redirects=True,
        )
        assert "Rating Anda dihapus" in deleted.text

    with SessionLocal() as db:
        assert db.get(models.Rating, rating_id) is None


def _create_venue_with_spot(db, index: int):
    """Seed one pagination venue/spot; safe to call from several tests."""
    venue = db.scalar(
        select(models.Venue).where(models.Venue.slug == f"paginasi-test-mall-{index}")
    )
    if venue is None:
        venue = models.Venue(
            name=f"Paginasi Test Mall {index}",
            slug=f"paginasi-test-mall-{index}",
            category="mall",
            address="Jl. Uji Paginasi 1",
            admin_city="Jakarta Pusat",
            latitude=-6.2,
            longitude=106.8,
            is_published=True,
        )
        db.add(venue)
        db.flush()
    if db.scalar(select(models.Spot).where(models.Spot.slug == f"paginasi-spot-{index}")) is None:
        db.add(
            models.Spot(
                venue_id=venue.id,
                name=f"Lantai 1 dekat pintu {index}",
                slug=f"paginasi-spot-{index}",
                floor="1",
                zone_landmark="Dekat pintu utara",
                existence_status="ada",
                is_published=True,
            )
        )


def test_home_pagination_spans_two_pages():
    with SessionLocal() as db:
        for number in range(11):
            _create_venue_with_spot(db, number)
        db.commit()

    with TestClient(app) as client:
        page1 = client.get("/").text
        assert 'class="pager"' in page1
        assert "Berikutnya" in page1
        heading = re.search(r"Halaman 1 dari (\d+)", page1)
        assert heading is not None
        total_pages = int(heading.group(1))
        assert total_pages >= 2

        paginasi_pattern = re.compile(r"/venue/paginasi-test-mall-(\d+)")
        page_sets = []
        pages = [page1] + [
            client.get(f"/?page={number}").text for number in range(2, total_pages + 1)
        ]
        for page_number, html in enumerate(pages, start=1):
            assert 'class="pager"' in html
            if page_number > 1:
                assert "Sebelumnya" in html
            found = set(paginasi_pattern.findall(html))
            assert found, f"page {page_number} listed no pagination venues"
            page_sets.append(found)
        # Every venue must appear on exactly one page: none repeated, none dropped.
        assert set().union(*page_sets) == {str(number) for number in range(11)}
        assert sum(len(found) for found in page_sets) == 11

        # Out-of-range and non-numeric page values fall back safely.
        assert "Sebelumnya" in client.get("/?page=99").text
        assert f"Halaman 1 dari {total_pages}" in client.get("/?page=abc").text


def test_filter_spots_orders_venues_by_name_not_insertion_order():
    """Pagination slices the filtered list, so SQL order must be deterministic.

    Inserting Z before A proves the order comes from an explicit ORDER BY, not
    from row insertion order (which is not guaranteed to match across SQLite
    and PostgreSQL, and can change after UPDATE).
    """
    venues = (
        ("urutan-uji-zeta", "Urutan Uji Zeta"),
        ("urutan-uji-alfa", "Urutan Uji Alfa"),
    )
    with SessionLocal() as db:
        for slug, name in venues:
            venue = db.scalar(select(models.Venue).where(models.Venue.slug == slug))
            if venue is None:
                venue = models.Venue(
                    name=name,
                    slug=slug,
                    category="mall",
                    address="Jl. Uji Urutan 1",
                    admin_city="Jakarta Pusat",
                    latitude=-6.2,
                    longitude=106.8,
                    is_published=True,
                )
                db.add(venue)
                db.flush()
            if db.scalar(select(models.Spot).where(models.Spot.slug == f"{slug}-spot")) is None:
                db.add(
                    models.Spot(
                        venue_id=venue.id,
                        name="Lantai 1 urutan",
                        slug=f"{slug}-spot",
                        floor="1",
                        zone_landmark="Dekat pintu",
                        existence_status="ada",
                        is_published=True,
                    )
                )
        db.commit()

        slugs = [spot.venue.slug for spot in services.filter_spots(db, {}).spots]
        assert slugs.index("urutan-uji-alfa") < slugs.index("urutan-uji-zeta")

        # Renaming through UPDATE must re-order too, not just append in place.
        zeta = db.scalar(select(models.Venue).where(models.Venue.slug == "urutan-uji-zeta"))
        zeta.name = "Urutan Uji Aaa"
        db.commit()
        slugs = [spot.venue.slug for spot in services.filter_spots(db, {}).spots]
        assert slugs.index("urutan-uji-zeta") < slugs.index("urutan-uji-alfa")
        zeta.name = "Urutan Uji Zeta"
        db.commit()


def _add_pending_admin_queue_rows(count: int, tag: str):
    """Insert pending requests/ratings dated 2000 so they land on admin page 1."""
    request_ids: list[str] = []
    version_ids: list[str] = []
    old = datetime(2000, 1, 1, tzinfo=UTC)
    with SessionLocal() as db:
        admin = db.scalar(select(models.User).where(models.User.email == "admin@example.com"))
        spot = db.scalar(select(models.Spot).order_by(models.Spot.id))
        placement = db.scalar(
            select(models.Placement)
            .where(
                models.Placement.is_published.is_(True),
                models.Placement.brand_id.is_not(None),
                models.Placement.chair_type_id.is_not(None),
            )
            .order_by(models.Placement.id)
        )
        area = db.scalar(select(models.BodyArea).order_by(models.BodyArea.id))
        for index in range(count):
            request_row = models.ChangeRequest(
                submitter_id=admin.id,
                kind="spot_update",
                target_spot_id=spot.id,
                payload_json="{}",
                status="submitted",
                created_at=old,
            )
            subject = models.AnonymousSubject(token_hash=f"qcount-{tag}-{index}")
            db.add_all([request_row, subject])
            db.flush()
            rating = models.Rating(placement_id=placement.id, anonymous_subject_id=subject.id)
            db.add(rating)
            db.flush()
            version = models.RatingVersion(
                rating_id=rating.id,
                version_no=1,
                usage_date=date(2026, 11, 1),
                status="pending",
                created_at=old,
            )
            db.add(version)
            db.flush()
            db.add(
                models.RatingAreaScore(rating_version_id=version.id, body_area_id=area.id, stars=4)
            )
            request_ids.append(request_row.id)
            version_ids.append(version.id)
        db.commit()
    return request_ids, version_ids


def _delete_admin_queue_rows(request_ids: list[str], version_ids: list[str]):
    with SessionLocal() as db:
        for request_id in request_ids:
            item = db.get(models.ChangeRequest, request_id)
            if item:
                db.delete(item)
        for version_id in version_ids:
            version = db.get(models.RatingVersion, version_id)
            if version:
                rating = version.rating
                subject = rating.anonymous_subject if rating else None
                db.delete(version)
                db.flush()
                if rating:
                    db.delete(rating)
                if subject:
                    db.delete(subject)
        db.commit()


def _capture_admin_dashboard_selects(client: TestClient) -> list[str]:
    statements: list[str] = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        response = client.get("/admin")
        assert response.status_code == 200
        return statements
    finally:
        event.remove(engine, "before_cursor_execute", capture)


def _count_admin_dashboard_selects(client: TestClient) -> int:
    return len(_capture_admin_dashboard_selects(client))


def _capture_selects_for_path(client: TestClient, path: str) -> list[str]:
    statements: list[str] = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        response = client.get(path)
        assert response.status_code == 200
        return statements
    finally:
        event.remove(engine, "before_cursor_execute", capture)


def _count_selects_for_path(client: TestClient, path: str) -> int:
    return len(_capture_selects_for_path(client, path))


def test_home_page_query_count_does_not_grow_per_placement():
    placement_ids: list[str] = []
    brand_id = chair_type_id = operator_id = None
    with TestClient(app) as client:
        baseline = _count_selects_for_path(client, "/")
        with SessionLocal() as db:
            spot = db.scalar(select(models.Spot).where(models.Spot.slug == "dekat-eskalator-timur"))
            brand = models.Brand(name="Merk Uji Home", slug="merk-uji-home")
            chair_type = models.ChairType(brand=brand, name="Tipe Uji Home", slug="tipe-uji-home")
            operator = models.Operator(name="Operator Uji Home")
            db.add_all([brand, chair_type, operator])
            db.flush()
            brand_id, chair_type_id, operator_id = brand.id, chair_type.id, operator.id
            for _ in range(3):
                placement = models.Placement(
                    spot_id=spot.id,
                    brand_id=brand.id,
                    chair_type_id=chair_type.id,
                    operator_id=operator.id,
                    is_published=True,
                )
                db.add(placement)
                db.flush()
                placement_ids.append(placement.id)
            db.commit()
        try:
            expanded = _count_selects_for_path(client, "/")
            assert expanded == baseline
        finally:
            with SessionLocal() as db:
                for placement_id in placement_ids:
                    placement = db.get(models.Placement, placement_id)
                    if placement:
                        db.delete(placement)
                db.flush()
                chair_type = db.get(models.ChairType, chair_type_id)
                if chair_type:
                    db.delete(chair_type)
                brand = db.get(models.Brand, brand_id)
                if brand:
                    db.delete(brand)
                operator = db.get(models.Operator, operator_id)
                if operator:
                    db.delete(operator)
                db.commit()


def test_venue_spots_api_filters_venue_in_sql():
    with SessionLocal() as db:
        spot = db.scalar(select(models.Spot).where(models.Spot.slug == "dekat-eskalator-timur"))
        venue_id = spot.venue_id
    with TestClient(app) as client:
        statements = _capture_selects_for_path(client, f"/api/v1/venues/{venue_id}/spots")
    spot_queries = [s for s in statements if "FROM spots" in s and "JOIN venues" in s]
    assert len(spot_queries) == 1, "\n---\n".join(statements)
    assert "spots.venue_id =" in spot_queries[0], spot_queries[0]


def test_search_access_filter_is_pushed_down_to_sql():
    with TestClient(app) as client:
        statements = _capture_selects_for_path(client, "/api/v1/venues?access=karyawan")
    spot_queries = [s for s in statements if "FROM spots" in s and "JOIN venues" in s]
    assert len(spot_queries) == 1, "\n---\n".join(statements)
    assert "EXISTS" in spot_queries[0] and "spot_access_groups" in spot_queries[0], spot_queries[0]


def test_search_brand_filter_is_pushed_down_to_sql():
    with SessionLocal() as db:
        brand_id = db.scalar(
            select(models.Placement.brand_id).where(models.Placement.brand_id.is_not(None))
        )
    with TestClient(app) as client:
        statements = _capture_selects_for_path(client, f"/api/v1/venues?brand_id={brand_id}")
    spot_queries = [s for s in statements if "FROM spots" in s and "JOIN venues" in s]
    assert len(spot_queries) == 1, "\n---\n".join(statements)
    assert "EXISTS" in spot_queries[0] and "placements" in spot_queries[0], spot_queries[0]


def test_search_q_and_min_qty_filters_are_pushed_down_to_sql():
    with TestClient(app) as client:
        statements = _capture_selects_for_path(
            client, "/api/v1/venues?q=mall&min_qty=5&include_unknown_qty=1"
        )
    spot_queries = [s for s in statements if "FROM spots" in s and "JOIN venues" in s]
    assert len(spot_queries) == 1, "\n---\n".join(statements)
    sql = spot_queries[0]
    assert "LIKE" in sql and "lower(" in sql, sql
    assert "sum(placements.quantity)" in sql, sql
    assert "EXISTS" in sql and "placements" in sql, sql


def test_venue_spots_api_query_count_does_not_grow_per_body_area():
    placement_id = mapping_id = brand_id = chair_type_id = None
    with TestClient(app) as client:
        with SessionLocal() as db:
            spot = db.scalar(select(models.Spot).where(models.Spot.slug == "dekat-eskalator-timur"))
            venue_id = spot.venue_id
            spot_id = spot.id
            body_area_id = db.scalar(
                select(models.BodyArea.id).order_by(models.BodyArea.sort_order)
            )
        path = f"/api/v1/venues/{venue_id}/spots"
        baseline = _count_selects_for_path(client, path)
        with SessionLocal() as db:
            brand = models.Brand(name="Merk Uji API", slug="merk-uji-api")
            chair_type = models.ChairType(brand=brand, name="Tipe Uji API", slug="tipe-uji-api")
            db.add_all([brand, chair_type])
            db.flush()
            mapping = models.ChairTypeBodyArea(
                chair_type_id=chair_type.id,
                body_area_id=body_area_id,
                support_status="didukung",
            )
            placement = models.Placement(
                spot_id=spot_id,
                brand_id=brand.id,
                chair_type_id=chair_type.id,
                is_published=True,
            )
            db.add_all([mapping, placement])
            db.commit()
            brand_id, chair_type_id = brand.id, chair_type.id
            mapping_id, placement_id = mapping.id, placement.id
        try:
            expanded = _count_selects_for_path(client, path)
            assert expanded == baseline
        finally:
            with SessionLocal() as db:
                placement = db.get(models.Placement, placement_id)
                if placement:
                    db.delete(placement)
                db.flush()
                mapping = db.get(models.ChairTypeBodyArea, mapping_id)
                if mapping:
                    db.delete(mapping)
                db.flush()
                chair_type = db.get(models.ChairType, chair_type_id)
                if chair_type:
                    db.delete(chair_type)
                brand = db.get(models.Brand, brand_id)
                if brand:
                    db.delete(brand)
                db.commit()


def test_admin_csv_export_query_count_does_not_grow_per_placement():
    placement_ids: list[str] = []
    brand_id = chair_type_id = operator_id = None
    with TestClient(app) as admin:
        login(admin, "admin@example.com", "Admin123!")
        baseline = _count_selects_for_path(admin, "/admin/export/spots.csv")
        with SessionLocal() as db:
            spot = db.scalar(select(models.Spot).where(models.Spot.slug == "dekat-eskalator-timur"))
            brand = models.Brand(name="Merk Uji CSV", slug="merk-uji-csv")
            chair_type = models.ChairType(brand=brand, name="Tipe Uji CSV", slug="tipe-uji-csv")
            operator = models.Operator(name="Operator Uji CSV")
            db.add_all([brand, chair_type, operator])
            db.flush()
            brand_id, chair_type_id, operator_id = brand.id, chair_type.id, operator.id
            for _ in range(3):
                placement = models.Placement(
                    spot_id=spot.id,
                    brand_id=brand.id,
                    chair_type_id=chair_type.id,
                    operator_id=operator.id,
                    is_published=True,
                )
                db.add(placement)
                db.flush()
                placement_ids.append(placement.id)
            db.commit()
        try:
            expanded = _count_selects_for_path(admin, "/admin/export/spots.csv")
            assert expanded == baseline
        finally:
            with SessionLocal() as db:
                for placement_id in placement_ids:
                    placement = db.get(models.Placement, placement_id)
                    if placement:
                        db.delete(placement)
                db.flush()
                chair_type = db.get(models.ChairType, chair_type_id)
                if chair_type:
                    db.delete(chair_type)
                brand = db.get(models.Brand, brand_id)
                if brand:
                    db.delete(brand)
                operator = db.get(models.Operator, operator_id)
                if operator:
                    db.delete(operator)
                db.commit()


def test_my_ratings_query_count_does_not_grow_per_rating():
    placement_ids: list[str] = []
    rating_ids: list[str] = []
    brand_id = chair_type_id = None

    def add_rating(db, user_id, spot_id, brand_id, chair_type_id):
        placement = models.Placement(
            spot_id=spot_id,
            brand_id=brand_id,
            chair_type_id=chair_type_id,
            is_published=True,
        )
        db.add(placement)
        db.flush()
        placement_ids.append(placement.id)
        rating = models.Rating(placement_id=placement.id, user_id=user_id)
        version = models.RatingVersion(version_no=1, usage_date=date.today(), status="approved")
        rating.versions.append(version)
        db.add(rating)
        db.flush()
        rating.active_version_id = version.id
        rating_ids.append(rating.id)

    with TestClient(app) as client:
        login(client, "user@example.com", "User123!")
        with SessionLocal() as db:
            user = db.scalar(select(models.User).where(models.User.email == "user@example.com"))
            spot = db.scalar(select(models.Spot).where(models.Spot.slug == "dekat-eskalator-timur"))
            brand = models.Brand(name="Merk Uji Rating", slug="merk-uji-rating")
            chair_type = models.ChairType(
                brand=brand, name="Tipe Uji Rating", slug="tipe-uji-rating"
            )
            db.add_all([brand, chair_type])
            db.flush()
            brand_id, chair_type_id = brand.id, chair_type.id
            add_rating(db, user.id, spot.id, brand.id, chair_type.id)
            db.commit()
        baseline = _count_selects_for_path(client, "/akun/rating-saya")
        with SessionLocal() as db:
            user = db.scalar(select(models.User).where(models.User.email == "user@example.com"))
            spot = db.scalar(select(models.Spot).where(models.Spot.slug == "dekat-eskalator-timur"))
            for _ in range(2):
                add_rating(db, user.id, spot.id, brand_id, chair_type_id)
            db.commit()
        try:
            expanded_statements = _capture_selects_for_path(client, "/akun/rating-saya")
            assert len(expanded_statements) == baseline, "\n---\n".join(expanded_statements)
        finally:
            with SessionLocal() as db:
                for rating_id in rating_ids:
                    rating = db.get(models.Rating, rating_id)
                    if rating:
                        db.delete(rating)
                db.flush()
                for placement_id in placement_ids:
                    placement = db.get(models.Placement, placement_id)
                    if placement:
                        db.delete(placement)
                db.flush()
                chair_type = db.get(models.ChairType, chair_type_id)
                if chair_type:
                    db.delete(chair_type)
                brand = db.get(models.Brand, brand_id)
                if brand:
                    db.delete(brand)
                db.commit()


def test_admin_types_query_count_does_not_grow_per_type():
    brand_id = chair_type_id = None
    with TestClient(app) as admin:
        login(admin, "admin@example.com", "Admin123!")
        baseline = _count_selects_for_path(admin, "/admin/master-tipe")
        with SessionLocal() as db:
            brand = models.Brand(name="Merk Uji Tipe", slug="merk-uji-tipe")
            chair_type = models.ChairType(
                brand=brand, name="Tipe Uji Daftar", slug="tipe-uji-daftar"
            )
            area = db.scalar(select(models.BodyArea).order_by(models.BodyArea.sort_order))
            db.add_all([brand, chair_type])
            db.flush()
            db.add(
                models.ChairTypeBodyArea(
                    chair_type_id=chair_type.id,
                    body_area_id=area.id,
                    support_status="didukung",
                )
            )
            db.commit()
            brand_id, chair_type_id = brand.id, chair_type.id
        try:
            expanded = _count_selects_for_path(admin, "/admin/master-tipe")
            assert expanded == baseline
        finally:
            with SessionLocal() as db:
                chair_type = db.get(models.ChairType, chair_type_id)
                if chair_type:
                    db.delete(chair_type)
                brand = db.get(models.Brand, brand_id)
                if brand:
                    db.delete(brand)
                db.commit()


def test_admin_type_edit_query_count_does_not_grow_per_body_area():
    chair_type_id = mapping_id = area_id = None
    with TestClient(app) as admin:
        login(admin, "admin@example.com", "Admin123!")
        with SessionLocal() as db:
            brand = db.scalar(select(models.Brand).where(models.Brand.slug == "merk-aruna-contoh"))
            chair_type = db.scalar(
                select(models.ChairType).where(
                    models.ChairType.brand_id == brand.id,
                    models.ChairType.slug == "tipe-punggung-satu",
                )
            )
            chair_type_id = chair_type.id
        path = f"/admin/master-tipe/{chair_type_id}"
        baseline = _count_selects_for_path(admin, path)
        with SessionLocal() as db:
            area = models.BodyArea(code="area_uji_edit", label="Area Uji Edit", sort_order=99)
            db.add(area)
            db.flush()
            mapping = models.ChairTypeBodyArea(
                chair_type_id=chair_type_id,
                body_area_id=area.id,
                support_status="didukung",
            )
            db.add(mapping)
            db.commit()
            mapping_id, area_id = mapping.id, area.id
        try:
            expanded = _count_selects_for_path(admin, path)
            assert expanded == baseline
        finally:
            with SessionLocal() as db:
                mapping = db.get(models.ChairTypeBodyArea, mapping_id)
                if mapping:
                    db.delete(mapping)
                area = db.get(models.BodyArea, area_id)
                if area:
                    db.delete(area)
                db.commit()


def test_admin_type_edit_renders_mechanism_options_from_service_constant(monkeypatch):
    monkeypatch.setattr(services, "MECHANISM_LABELS", {"roller": "Roller"})
    with TestClient(app) as admin:
        login(admin, "admin@example.com", "Admin123!")
        with SessionLocal() as db:
            brand = db.scalar(select(models.Brand).where(models.Brand.slug == "merk-aruna-contoh"))
            chair_type = db.scalar(
                select(models.ChairType).where(
                    models.ChairType.brand_id == brand.id,
                    models.ChairType.slug == "tipe-punggung-satu",
                )
            )
            chair_type_id = chair_type.id
        page = admin.get(f"/admin/master-tipe/{chair_type_id}")
        assert page.status_code == 200
        assert 'value="roller"' in page.text
        assert ">Roller<" in page.text
        assert 'value="kantung_udara"' not in page.text


def test_internal_new_proposal_query_count_does_not_grow_per_chair_type():
    brand_id = chair_type_id = None
    with TestClient(app) as staff:
        login(staff, "petugas@example.com", "Petugas123!")
        baseline = _count_selects_for_path(staff, "/internal/usulan-baru")
        with SessionLocal() as db:
            brand = models.Brand(name="Merk Uji Usulan", slug="merk-uji-usulan")
            chair_type = models.ChairType(
                brand=brand, name="Tipe Uji Usulan", slug="tipe-uji-usulan-baru"
            )
            db.add_all([brand, chair_type])
            db.commit()
            brand_id, chair_type_id = brand.id, chair_type.id
        try:
            expanded = _count_selects_for_path(staff, "/internal/usulan-baru")
            assert expanded == baseline
        finally:
            with SessionLocal() as db:
                chair_type = db.get(models.ChairType, chair_type_id)
                if chair_type:
                    db.delete(chair_type)
                brand = db.get(models.Brand, brand_id)
                if brand:
                    db.delete(brand)
                db.commit()


def test_internal_placement_proposal_query_count_does_not_grow_per_chair_type():
    brand_id = chair_type_id = None
    with TestClient(app) as staff:
        login(staff, "petugas@example.com", "Petugas123!")
        with SessionLocal() as db:
            placement_id = db.scalar(
                select(models.Placement.id).where(models.Placement.effective_to.is_(None))
            )
        path = f"/internal/penempatan/{placement_id}/usulkan"
        baseline = _count_selects_for_path(staff, path)
        with SessionLocal() as db:
            brand = models.Brand(name="Merk Uji Ganti", slug="merk-uji-ganti")
            chair_type = models.ChairType(brand=brand, name="Tipe Uji Ganti", slug="tipe-uji-ganti")
            db.add_all([brand, chair_type])
            db.commit()
            brand_id, chair_type_id = brand.id, chair_type.id
        try:
            expanded = _count_selects_for_path(staff, path)
            assert expanded == baseline
        finally:
            with SessionLocal() as db:
                chair_type = db.get(models.ChairType, chair_type_id)
                if chair_type:
                    db.delete(chair_type)
                brand = db.get(models.Brand, brand_id)
                if brand:
                    db.delete(brand)
                db.commit()


def test_internal_spot_proposal_page_avoids_lazy_relation_queries():
    with SessionLocal() as db:
        spot_id = db.scalar(
            select(models.Spot.id).where(models.Spot.slug == "dekat-eskalator-timur")
        )
    with TestClient(app) as staff:
        login(staff, "petugas@example.com", "Petugas123!")
        statements = _capture_selects_for_path(staff, f"/internal/titik/{spot_id}/usulkan")
        assert len(statements) <= 3, "\n---\n".join(statements)


def test_internal_placement_proposal_page_avoids_lazy_relation_queries():
    with SessionLocal() as db:
        placement_id = db.scalar(
            select(models.Placement.id).where(models.Placement.effective_to.is_(None))
        )
    with TestClient(app) as staff:
        login(staff, "petugas@example.com", "Petugas123!")
        path = f"/internal/penempatan/{placement_id}/usulkan"
        statements = _capture_selects_for_path(staff, path)
        assert len(statements) <= 4, "\n---\n".join(statements)


def test_admin_change_detail_avoids_lazy_submitter_query():
    request_ids, version_ids = _add_pending_admin_queue_rows(1, "detail")
    try:
        with SessionLocal() as db:
            request_row = db.get(models.ChangeRequest, request_ids[0])
            staff = db.scalar(select(models.User).where(models.User.email == "petugas@example.com"))
            request_row.submitter_id = staff.id
            db.commit()
        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            statements = _capture_selects_for_path(admin, f"/admin/usulan/{request_ids[0]}")
            assert len(statements) <= 2, "\n---\n".join(statements)
    finally:
        _delete_admin_queue_rows(request_ids, version_ids)


def test_rating_page_query_count_does_not_grow_per_body_area():
    mapping_id = area_id = None
    placement_id = placement_id_by_spot("area-tunggu-utara")
    with TestClient(app) as client:
        path = f"/nilai/{placement_id}"
        baseline = _count_selects_for_path(client, path)
        with SessionLocal() as db:
            placement = db.get(models.Placement, placement_id)
            chair_type_id = placement.chair_type_id
            area = models.BodyArea(code="area_uji_nilai", label="Area Uji Nilai", sort_order=99)
            db.add(area)
            db.flush()
            mapping = models.ChairTypeBodyArea(
                chair_type_id=chair_type_id,
                body_area_id=area.id,
                support_status="didukung",
            )
            db.add(mapping)
            db.commit()
            mapping_id, area_id = mapping.id, area.id
        try:
            expanded = _count_selects_for_path(client, path)
            assert expanded == baseline
        finally:
            with SessionLocal() as db:
                mapping = db.get(models.ChairTypeBodyArea, mapping_id)
                if mapping:
                    db.delete(mapping)
                area = db.get(models.BodyArea, area_id)
                if area:
                    db.delete(area)
                db.commit()


def test_type_page_query_count_does_not_grow_per_placement():
    path = "/merk/merk-aruna-contoh/tipe-punggung-satu"
    placement_ids: list[str] = []
    with TestClient(app) as client:
        baseline_statements = _capture_selects_for_path(client, path)
        with SessionLocal() as db:
            brand = db.scalar(select(models.Brand).where(models.Brand.slug == "merk-aruna-contoh"))
            chair_type = db.scalar(
                select(models.ChairType).where(
                    models.ChairType.brand_id == brand.id,
                    models.ChairType.slug == "tipe-punggung-satu",
                )
            )
            spot = db.scalar(select(models.Spot).order_by(models.Spot.id))
            for _ in range(3):
                placement = models.Placement(
                    spot_id=spot.id,
                    brand_id=brand.id,
                    chair_type_id=chair_type.id,
                    is_published=True,
                )
                db.add(placement)
                db.flush()
                placement_ids.append(placement.id)
            db.commit()
        try:
            expanded_statements = _capture_selects_for_path(client, path)
            assert len(expanded_statements) == len(baseline_statements), "\n---\n".join(
                expanded_statements
            )
        finally:
            with SessionLocal() as db:
                for placement_id in placement_ids:
                    placement = db.get(models.Placement, placement_id)
                    if placement:
                        db.delete(placement)
                db.commit()


def test_venue_page_query_count_does_not_grow_per_spot():
    path = "/venue/gedung-kantor-demo"
    spot_ids: list[str] = []
    with TestClient(app) as client:
        baseline = _count_selects_for_path(client, path)
        with SessionLocal() as db:
            venue = db.scalar(select(models.Venue).where(models.Venue.slug == "gedung-kantor-demo"))
            public_group = db.scalar(
                select(models.AccessGroup).where(models.AccessGroup.code == "umum")
            )
            for index in range(3):
                spot = models.Spot(
                    venue_id=venue.id,
                    name=f"Titik Uji Venue {index}",
                    slug=f"titik-uji-venue-{index}",
                    floor="1",
                    zone_landmark="Dekat pintu",
                    existence_status="ada",
                    is_published=True,
                    access_groups=[public_group],
                )
                db.add(spot)
                db.flush()
                spot_ids.append(spot.id)
            db.commit()
        try:
            expanded = _count_selects_for_path(client, path)
            assert expanded == baseline
        finally:
            with SessionLocal() as db:
                for spot_id in spot_ids:
                    spot = db.get(models.Spot, spot_id)
                    if spot:
                        db.delete(spot)
                db.commit()


def test_spot_page_query_count_does_not_grow_per_placement():
    path = "/venue/mall-demo-selatan/titik/dekat-eskalator-timur"
    placement_ids: list[str] = []
    with TestClient(app) as client:
        baseline = _count_selects_for_path(client, path)
        with SessionLocal() as db:
            spot = db.scalar(select(models.Spot).where(models.Spot.slug == "dekat-eskalator-timur"))
            brand = db.scalar(select(models.Brand).where(models.Brand.slug == "merk-aruna-contoh"))
            chair_type = db.scalar(
                select(models.ChairType).where(
                    models.ChairType.brand_id == brand.id,
                    models.ChairType.slug == "tipe-punggung-satu",
                )
            )
            for _ in range(3):
                placement = models.Placement(
                    spot_id=spot.id,
                    brand_id=brand.id,
                    chair_type_id=chair_type.id,
                    is_published=True,
                )
                db.add(placement)
                db.flush()
                placement_ids.append(placement.id)
            db.commit()
        try:
            expanded = _count_selects_for_path(client, path)
            assert expanded == baseline
        finally:
            with SessionLocal() as db:
                for placement_id in placement_ids:
                    placement = db.get(models.Placement, placement_id)
                    if placement:
                        db.delete(placement)
                db.commit()


def test_brands_page_query_count_does_not_grow_per_brand_or_type():
    brand_id = None
    with TestClient(app) as client:
        baseline = _count_selects_for_path(client, "/merk")
        with SessionLocal() as db:
            brand = models.Brand(name="Merk Uji Batch", slug="merk-uji-batch")
            db.add(brand)
            db.flush()
            chair_type = models.ChairType(
                brand_id=brand.id, name="Tipe Uji Batch", slug="tipe-uji-batch"
            )
            db.add(chair_type)
            db.flush()
            area = db.scalar(select(models.BodyArea).order_by(models.BodyArea.sort_order))
            db.add(
                models.ChairTypeBodyArea(
                    chair_type_id=chair_type.id,
                    body_area_id=area.id,
                    support_status="didukung",
                )
            )
            db.commit()
            brand_id = brand.id

        try:
            expanded = _count_selects_for_path(client, "/merk")
            assert expanded == baseline
        finally:
            with SessionLocal() as db:
                brand = db.get(models.Brand, brand_id)
                if brand:
                    db.delete(brand)
                db.commit()


def test_admin_queues_use_sql_pagination():
    with TestClient(app) as admin:
        login(admin, "admin@example.com", "Admin123!")
        statements = _capture_admin_dashboard_selects(admin)

    for table in ("change_requests", "rating_versions"):
        matching = [stmt for stmt in statements if f"FROM {table}" in stmt]
        assert matching, f"no SELECT captured for {table}"
        assert any("LIMIT" in stmt.upper() for stmt in matching), (
            f"{table} queue must be limited in SQL, not sliced in memory"
        )


def test_admin_queue_page_clamps_out_of_range_and_invalid_params():
    request_ids: list[str] = []
    version_ids: list[str] = []
    try:
        request_ids, version_ids = _add_pending_admin_queue_rows(11, "clamp")
        with SessionLocal() as db:
            loc_total = len(
                db.scalars(
                    select(models.ChangeRequest.id).where(
                        models.ChangeRequest.status == "submitted"
                    )
                ).all()
            )
            rat_total = len(
                db.scalars(
                    select(models.RatingVersion.id).where(models.RatingVersion.status == "pending")
                ).all()
            )
        loc_pages = max(1, ceil(loc_total / 10))
        rat_pages = max(1, ceil(rat_total / 10))

        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            last_page = admin.get("/admin?loc_page=999&rat_page=999")
            assert last_page.status_code == 200
            assert f"Halaman {loc_pages} dari {loc_pages}" in last_page.text
            assert f"Halaman {rat_pages} dari {rat_pages}" in last_page.text
            assert last_page.text.count("/admin/usulan/") == loc_total - (loc_pages - 1) * 10

            invalid_page = admin.get("/admin?loc_page=abc&rat_page=xyz")
            assert invalid_page.status_code == 200
            assert f"Halaman 1 dari {loc_pages}" in invalid_page.text
            assert f"Halaman 1 dari {rat_pages}" in invalid_page.text
    finally:
        _delete_admin_queue_rows(request_ids, version_ids)


def test_admin_dashboard_query_count_does_not_grow_per_queue_row():
    request_ids: list[str] = []
    version_ids: list[str] = []
    try:
        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            new_requests, new_versions = _add_pending_admin_queue_rows(2, "base")
            request_ids += new_requests
            version_ids += new_versions
            rows_with_two = _count_admin_dashboard_selects(admin)

            new_requests, new_versions = _add_pending_admin_queue_rows(2, "extra")
            request_ids += new_requests
            version_ids += new_versions
            rows_with_four = _count_admin_dashboard_selects(admin)

            assert rows_with_four == rows_with_two
    finally:
        _delete_admin_queue_rows(request_ids, version_ids)


def test_authenticated_page_uses_one_joined_session_lookup():
    with TestClient(app) as admin:
        login(admin, "admin@example.com", "Admin123!")
        statements = _capture_selects_for_path(admin, "/admin/master-tipe")
        session_lookups = [s for s in statements if "sessions.token_hash" in s]
        user_lookups = [s for s in statements if "\nFROM users" in s]
        assert len(session_lookups) == 1, "\n---\n".join(statements)
        assert not user_lookups, "\n---\n".join(statements)


def test_admin_queue_pagination():
    with TestClient(app) as client:
        login(client, "admin@example.com", "Admin123!")

    with SessionLocal() as db:
        admin = db.scalar(select(models.User).where(models.User.email == "admin@example.com"))
        for _ in range(11):
            db.add(
                models.ChangeRequest(
                    submitter_id=admin.id,
                    kind="create_location",
                    payload_json="{}",
                    status="submitted",
                )
            )
        placement = db.scalar(
            select(models.Placement)
            .where(
                models.Placement.is_published.is_(True),
                models.Placement.brand_id.is_not(None),
                models.Placement.chair_type_id.is_not(None),
            )
            .order_by(models.Placement.id)
        )
        pending = len(
            db.scalars(
                select(models.RatingVersion).where(models.RatingVersion.status == "pending")
            ).all()
        )
        for i in range(max(0, 11 - pending)):
            subject = models.AnonymousSubject(token_hash=f"pager-subject-{i}")
            db.add(subject)
            db.flush()
            rating = models.Rating(placement_id=placement.id, anonymous_subject_id=subject.id)
            db.add(rating)
            db.flush()
            db.add(
                models.RatingVersion(
                    rating_id=rating.id,
                    version_no=1,
                    usage_date=models.utcnow().date(),
                    status="pending",
                )
            )
        db.commit()

    with TestClient(app) as client:
        login(client, "admin@example.com", "Admin123!")
        page1 = client.get("/admin").text
        assert "Halaman 1 dari 2" in page1
        assert "/admin?loc_page=2" in page1

        page2 = client.get("/admin?loc_page=2").text
        assert "Sebelumnya" in page2
        assert "/admin?loc_page=1" in page2

        # Moving one queue must not reset the other queue's page.
        both = client.get("/admin?loc_page=1&rat_page=2").text
        loc_next = re.search(r'href="([^"]*loc_page=2[^"]*)"', both)
        assert loc_next and "rat_page=2" in loc_next.group(1)
        rat_prev = re.search(r'href="([^"]*rat_page=1[^"]*)"', both)
        assert rat_prev and "loc_page=1" in rat_prev.group(1)


def test_admin_can_edit_venue_and_others_cannot():
    with SessionLocal() as db:
        for number in range(11):
            _create_venue_with_spot(db, number)
        db.commit()

    with SessionLocal() as db:
        venue = db.scalar(select(models.Venue).where(models.Venue.slug == "paginasi-test-mall-0"))
        venue_id = venue.id

    # Anonymous visitors are sent to the login page.
    with TestClient(app) as client:
        resp = client.get(f"/admin/venue/{venue_id}/edit", follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/masuk"

    # Public accounts lack the admin role.
    with TestClient(app) as client:
        login(client, "user@example.com", "User123!")
        resp = client.get(f"/admin/venue/{venue_id}/edit", follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/"

    with TestClient(app) as client:
        login(client, "admin@example.com", "Admin123!")
        page = client.get(f"/admin/venue/{venue_id}/edit")
        assert "Edit gedung" in page.text

        saved = client.post(
            f"/admin/venue/{venue_id}/edit",
            data={
                "csrf_token": csrf(client),
                "name": "Paginasi Mall Renamed",
                "category": "mall",
                "admin_city": "Jakarta Pusat",
                "address": "Jl. Uji Paginasi 1",
                "district": "Tanah Abang",
                "latitude": "-6.22",
                "longitude": "106,81",
                "opening_hours": "10:00-21:00",
                "is_published": "1",
            },
            follow_redirects=True,
        )
        assert "Data gedung diperbarui" in saved.text

        with SessionLocal() as db:
            venue = db.get(models.Venue, venue_id)
            assert venue.name == "Paginasi Mall Renamed"
            assert venue.district == "Tanah Abang"
            assert venue.longitude == 106.81
            assert venue.is_published

        # Invalid coordinates keep the old values and show the flash message.
        invalid = client.post(
            f"/admin/venue/{venue_id}/edit",
            data={
                "csrf_token": csrf(client),
                "name": "Paginasi Mall Renamed",
                "category": "mall",
                "admin_city": "Jakarta Pusat",
                "address": "Jl. Uji Paginasi 1",
                "latitude": "abc",
                "longitude": "106.81",
            },
            follow_redirects=True,
        )
        assert "harus berupa angka" in invalid.text


def test_admin_venue_edit_treats_untruthy_checkbox_values_as_unpublished():
    with SessionLocal() as db:
        venue = models.Venue(
            name="Venue Checkbox Uji",
            slug="venue-checkbox-uji",
            category="mall",
            address="Jl. Uji Checkbox 1",
            admin_city="Jakarta Pusat",
            latitude=-6.2,
            longitude=106.8,
            is_published=True,
        )
        db.add(venue)
        db.flush()
        venue_id = venue.id
        venue_fields = {
            "name": venue.name,
            "category": venue.category,
            "admin_city": venue.admin_city,
            "address": venue.address,
            "latitude": str(venue.latitude),
            "longitude": str(venue.longitude),
        }
        db.commit()
    try:
        with TestClient(app) as client:
            login(client, "admin@example.com", "Admin123!")
            saved = client.post(
                f"/admin/venue/{venue_id}/edit",
                data={"csrf_token": csrf(client), **venue_fields, "is_published": "0"},
                follow_redirects=True,
            )
            assert "Data gedung diperbarui" in saved.text

        with SessionLocal() as db:
            assert db.get(models.Venue, venue_id).is_published is False
    finally:
        with SessionLocal() as db:
            venue = db.get(models.Venue, venue_id)
            if venue:
                db.delete(venue)
                db.commit()


def test_internal_proposals_treat_untruthy_price_checkbox_as_false():
    with SessionLocal() as db:
        chair_type = db.scalar(
            select(models.ChairType).where(models.ChairType.name == "Tipe Punggung Satu")
        )
        brand_id = chair_type.brand_id
        chair_type_id = chair_type.id
    info = _create_spot_with_placement("checkbox-proposal")
    try:
        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            new_proposal = petugas.post(
                "/internal/usulan-baru",
                data={
                    "csrf_token": csrf(petugas),
                    "venue_name": "Terminal Checkbox Uji",
                    "venue_category": "lainnya",
                    "address": "Jl. Checkbox 1",
                    "admin_city": "Jakarta Timur",
                    "latitude": "-6.21",
                    "longitude": "106.90",
                    "spot_name": "Ruang tunggu checkbox",
                    "floor": "1",
                    "zone_landmark": "Dekat loket",
                    "brand_id": brand_id,
                    "chair_type_id": chair_type_id,
                    "operator_name": "Relaks Demo",
                    "cost_type": "berbayar_per_sesi",
                    "tariff_type": "paket_tetap",
                    "price_idr": "12000",
                    "price_is_starting_from": "0",
                    "payment_methods": ["qris"],
                    "checked_date": "2026-11-03",
                    "check_method": "kunjungan",
                    "confidence": "kuat",
                },
                follow_redirects=True,
            )
            assert "menunggu pemeriksaan admin" in new_proposal.text
            replace_proposal = petugas.post(
                f"/internal/penempatan/{info['placement_id']}/usulkan",
                data={
                    "csrf_token": csrf(petugas),
                    "action": "replace",
                    "effective_to": "2026-11-10",
                    "brand_id": brand_id,
                    "chair_type_id": chair_type_id,
                    "operator_name": "Relaks Demo",
                    "cost_type": "berbayar_per_sesi",
                    "tariff_type": "paket_tetap",
                    "price_idr": "15000",
                    "price_is_starting_from": "0",
                    "payment_methods": ["qris"],
                },
                follow_redirects=True,
            )
            assert "menunggu pemeriksaan admin" in replace_proposal.text

        with SessionLocal() as db:
            created = list(
                db.scalars(
                    select(models.ChangeRequest).where(
                        models.ChangeRequest.kind == "create_location"
                    )
                ).all()
            )
            created = [
                item
                for item in created
                if json.loads(item.payload_json).get("venue", {}).get("name")
                == "Terminal Checkbox Uji"
            ]
            assert len(created) == 1
            created_payload = json.loads(created[0].payload_json)
            assert created_payload["placement"]["price_is_starting_from"] is False
            replaced = db.scalar(
                select(models.ChangeRequest).where(
                    models.ChangeRequest.kind == "placement_replace",
                    models.ChangeRequest.target_spot_id == info["spot_id"],
                )
            )
            replaced_payload = json.loads(replaced.payload_json)
            assert replaced_payload["replacement"]["price_is_starting_from"] is False
            db.delete(created[0])
            db.delete(replaced)
            db.commit()
    finally:
        _delete_test_spot(info["spot_id"])


def test_admin_csv_export():
    with TestClient(app) as client:
        resp = client.get("/admin/export/spots.csv", follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/masuk"

    with TestClient(app) as client:
        login(client, "user@example.com", "User123!")
        resp = client.get("/admin/export/spots.csv", follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/"

    with TestClient(app) as client:
        login(client, "admin@example.com", "Admin123!")
        resp = client.get("/admin/export/spots.csv")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/csv")
        assert "attachment" in resp.headers["content-disposition"]
        body = resp.content.decode("utf-8-sig")
        header = body.splitlines()[0]
        for column in ["venue_name", "spot_name", "brand", "quantity", "price_idr"]:
            assert column in header
        # At least one placement row beyond the header.
        assert len(body.strip().splitlines()) > 1


def test_admin_csv_export_only_includes_published_available_spots():
    info = _create_spot_with_placement("csv-terbit")
    hidden_spot = _create_spot_with_placement("csv-spot-draf")
    missing = _create_spot_with_placement("csv-tidak-ada")
    hidden_venue_id = None
    hidden_venue_name = "Venue Draf CSV Uji"
    try:
        with SessionLocal() as db:
            db.get(models.Spot, hidden_spot["spot_id"]).is_published = False
            db.get(models.Spot, missing["spot_id"]).existence_status = "tidak_ada"
            venue = models.Venue(
                name=hidden_venue_name,
                slug="venue-draf-csv-uji",
                category="mall",
                address="Jl. Uji CSV",
                admin_city="Jakarta Pusat",
                latitude=-6.2,
                longitude=106.8,
                is_published=False,
            )
            db.add(venue)
            db.flush()
            hidden_venue_id = venue.id
            spot = models.Spot(
                venue_id=venue.id,
                name="Titik Venue Draf CSV",
                slug="titik-venue-draf-csv",
                floor="1",
                zone_landmark="x",
                existence_status="ada",
                is_published=True,
            )
            db.add(spot)
            db.flush()
            db.add(
                models.Placement(
                    spot_id=spot.id,
                    is_published=True,
                    effective_from=date(2026, 11, 1),
                    cost_type="berbayar_per_sesi",
                )
            )
            db.commit()

        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            body = admin.get("/admin/export/spots.csv").content.decode("utf-8-sig")
            assert info["spot_name"] in body
            assert hidden_spot["spot_name"] not in body
            assert missing["spot_name"] not in body
            assert hidden_venue_name not in body
    finally:
        if hidden_venue_id:
            with SessionLocal() as db:
                venue = db.get(models.Venue, hidden_venue_id)
                if venue is not None:
                    db.delete(venue)
                    db.commit()
        for spot_id in (info["spot_id"], hidden_spot["spot_id"], missing["spot_id"]):
            _delete_test_spot(spot_id)


def test_suggest_api():
    with SessionLocal() as db:
        for number in range(11):
            _create_venue_with_spot(db, number)
        db.commit()

    with TestClient(app) as client:
        # Too short queries return empty buckets.
        empty = client.get("/api/v1/suggest", params={"q": "a"})
        assert empty.status_code == 200
        assert empty.json() == {"venues": [], "spots": [], "brands": []}

        data = client.get("/api/v1/suggest", params={"q": "Paginasi"}).json()
        assert any(v["name"].startswith("Paginasi") for v in data["venues"])
        assert all("slug" in v and "city" in v for v in data["venues"])

        spots = client.get("/api/v1/suggest", params={"q": "pintu"}).json()
        assert any(s["name"].startswith("Lantai 1 dekat pintu") for s in spots["spots"])
        assert all("venue_slug" in s and "spot_slug" in s for s in spots["spots"])

        # Wildcard characters in the term are matched literally.
        wildcard = client.get("/api/v1/suggest", params={"q": "%"}).json()
        assert wildcard["venues"] == []


def test_suggest_contains_expression_uses_dialect_specific_substring_function():
    from sqlalchemy.dialects import postgresql, sqlite

    from app.routes.public import _suggest_contains

    postgres_sql = str(
        select(models.Venue.id)
        .where(_suggest_contains(models.Venue.name, "kopi", "postgresql"))
        .compile(dialect=postgresql.dialect())
    )
    sqlite_sql = str(
        select(models.Venue.id)
        .where(_suggest_contains(models.Venue.name, "kopi", "sqlite"))
        .compile(dialect=sqlite.dialect())
    )
    assert "strpos(lower(venues.name)" in postgres_sql
    assert "instr(lower(venues.name)" in sqlite_sql
    assert "LIKE" not in postgres_sql.upper()
    assert "LIKE" not in sqlite_sql.upper()


def test_suggest_api_uses_indexed_lookup_without_like_wildcards():
    venue_id = None
    with SessionLocal() as db:
        venue = models.Venue(
            name="Kopi Uji Indeks Suggest",
            slug="kopi-uji-indeks-suggest",
            category="mall",
            address="Jl. Uji Indeks 1",
            admin_city="Jakarta Pusat",
            latitude=-6.2,
            longitude=106.8,
            is_published=True,
        )
        db.add(venue)
        db.flush()
        venue_id = venue.id
        db.add(
            models.Spot(
                venue_id=venue.id,
                name="Pojok Uji Indeks Suggest",
                slug="pojok-uji-indeks-suggest",
                floor="2",
                zone_landmark="Dekat lift",
                existence_status="ada",
                is_published=True,
            )
        )
        db.add(models.Brand(name="Merk Uji Indeks Suggest", slug="merk-uji-indeks-suggest"))
        db.commit()
    try:
        with TestClient(app) as client:
            statements = _capture_selects_for_path(client, "/api/v1/suggest?q=indeks")
            indexed_queries = [
                statement for statement in statements if "suggest_index" in statement
            ]
            assert len(indexed_queries) == 3, "\n---\n".join(statements)
            for statement in statements:
                assert "LIKE" not in statement.upper(), statement
            for statement in indexed_queries:
                assert "NGRAM" in statement.upper(), statement
                assert "JOIN" in statement.upper(), statement
            data = client.get("/api/v1/suggest", params={"q": "indeks"}).json()
            assert "Kopi Uji Indeks Suggest" in [v["name"] for v in data["venues"]]
            assert "Pojok Uji Indeks Suggest" in [s["name"] for s in data["spots"]]
            assert "Merk Uji Indeks Suggest" in [b["name"] for b in data["brands"]]
    finally:
        with SessionLocal() as db:
            venue = db.get(models.Venue, venue_id)
            if venue:
                db.delete(venue)
            brand = db.scalar(
                select(models.Brand).where(models.Brand.slug == "merk-uji-indeks-suggest")
            )
            if brand:
                db.delete(brand)
            db.commit()


def test_suggest_keeps_literal_wildcards_and_two_character_terms():
    venue_ids: list[str] = []
    brand_ids: list[str] = []
    with SessionLocal() as db:
        for name, slug in (
            ("Promo 50% Diskon", "promo-50-diskon"),
            ("Kopi Dua Huruf", "kopi-dua-huruf"),
        ):
            venue = models.Venue(
                name=name,
                slug=slug,
                category="mall",
                address="Jl. Uji Wildcard 1",
                admin_city="Jakarta Pusat",
                latitude=-6.2,
                longitude=106.8,
                is_published=True,
            )
            db.add(venue)
            db.flush()
            venue_ids.append(venue.id)
        for name, slug in (
            ("Merk A_B Uji", "merk-a-b-uji"),
            ("Merk AXB Uji", "merk-axb-uji"),
        ):
            brand = models.Brand(name=name, slug=slug)
            db.add(brand)
            db.flush()
            brand_ids.append(brand.id)
        db.commit()
    try:
        with TestClient(app) as client:
            short = client.get("/api/v1/suggest", params={"q": "Ko"}).json()
            assert "Kopi Dua Huruf" in [venue["name"] for venue in short["venues"]]

            percent = client.get("/api/v1/suggest", params={"q": "50%"}).json()
            assert "Promo 50% Diskon" in [venue["name"] for venue in percent["venues"]]

            underscore = client.get("/api/v1/suggest", params={"q": "a_b"}).json()
            brand_names = [brand["name"] for brand in underscore["brands"]]
            assert "Merk A_B Uji" in brand_names
            assert "Merk AXB Uji" not in brand_names

            half_wildcard = client.get("/api/v1/suggest", params={"q": "5_"}).json()
            assert half_wildcard["venues"] == []

            double_percent = client.get("/api/v1/suggest", params={"q": "%%"}).json()
            assert double_percent["venues"] == []
            assert double_percent["brands"] == []
    finally:
        with SessionLocal() as db:
            for venue_id in venue_ids:
                venue = db.get(models.Venue, venue_id)
                if venue:
                    db.delete(venue)
            for brand_id in brand_ids:
                brand = db.get(models.Brand, brand_id)
                if brand:
                    db.delete(brand)
            db.commit()


def test_suggest_index_tracks_name_updates_and_deletes():
    venue_id = brand_id = None
    with SessionLocal() as db:
        venue = models.Venue(
            name="Kopi Fajar Suggest",
            slug="kopi-fajar-suggest",
            category="mall",
            address="Jl. Uji Sinkron 1",
            admin_city="Jakarta Pusat",
            latitude=-6.2,
            longitude=106.8,
            is_published=True,
        )
        db.add(venue)
        db.flush()
        venue_id = venue.id
        db.add(
            models.Spot(
                venue_id=venue.id,
                name="Titik Fajar Suggest",
                slug="titik-fajar-suggest",
                floor="1",
                zone_landmark="Dekat pintu",
                existence_status="ada",
                is_published=True,
            )
        )
        brand = models.Brand(name="Merk Fajar Suggest", slug="merk-fajar-suggest")
        db.add(brand)
        db.flush()
        brand_id = brand.id
        db.commit()
    try:
        with TestClient(app) as client:
            before = client.get("/api/v1/suggest", params={"q": "fajar"}).json()
            assert "Kopi Fajar Suggest" in [v["name"] for v in before["venues"]]
            assert "Titik Fajar Suggest" in [s["name"] for s in before["spots"]]
            assert "Merk Fajar Suggest" in [b["name"] for b in before["brands"]]

            with SessionLocal() as db:
                venue = db.get(models.Venue, venue_id)
                venue.name = "Kopi Senja Suggest"
                spot = db.scalar(
                    select(models.Spot).where(models.Spot.slug == "titik-fajar-suggest")
                )
                spot.name = "Titik Senja Suggest"
                brand = db.get(models.Brand, brand_id)
                brand.name = "Merk Senja Suggest"
                db.commit()

            stale = client.get("/api/v1/suggest", params={"q": "fajar"}).json()
            assert "Kopi Fajar Suggest" not in [v["name"] for v in stale["venues"]]
            assert "Titik Fajar Suggest" not in [s["name"] for s in stale["spots"]]
            assert "Merk Fajar Suggest" not in [b["name"] for b in stale["brands"]]

            fresh = client.get("/api/v1/suggest", params={"q": "senja"}).json()
            assert "Kopi Senja Suggest" in [v["name"] for v in fresh["venues"]]
            assert "Titik Senja Suggest" in [s["name"] for s in fresh["spots"]]
            assert "Merk Senja Suggest" in [b["name"] for b in fresh["brands"]]

            with SessionLocal() as db:
                venue = db.get(models.Venue, venue_id)
                if venue:
                    db.delete(venue)
                brand = db.get(models.Brand, brand_id)
                if brand:
                    db.delete(brand)
                db.commit()
                venue_id = brand_id = None

            deleted = client.get("/api/v1/suggest", params={"q": "senja"}).json()
            assert deleted == {"venues": [], "spots": [], "brands": []}
    finally:
        with SessionLocal() as db:
            venue = db.get(models.Venue, venue_id) if venue_id else None
            if venue:
                db.delete(venue)
            brand = db.get(models.Brand, brand_id) if brand_id else None
            if brand:
                db.delete(brand)
            db.commit()


def test_create_location_normalises_comma_coordinates():
    with SessionLocal() as db:
        admin = db.scalar(select(models.User).where(models.User.email == "admin@example.com"))
        payload = {
            "venue": {
                "name": "Venue Koordinat Koma",
                "category": "mall",
                "address": "Jl. Uji Koma 1",
                "admin_city": "Jakarta Pusat",
                "latitude": "-6,21",
                "longitude": "106,83",
            },
            "spot": {
                "name": "Titik Koordinat Koma",
                "floor": "1",
                "zone_landmark": "Dekat eskalator",
                "existence_status": "ada",
                "access_groups": ["umum"],
            },
            "placement": {},
            "verification": {"checked_date": "2026-11-01"},
            "photo": {},
        }
        change = models.ChangeRequest(
            submitter_id=admin.id,
            kind="create_location",
            payload_json=json.dumps(payload),
            status="submitted",
        )
        db.add(change)
        db.commit()

        spot, _ = services.apply_create_location(db, change, admin)
        db.commit()

        assert spot.venue.latitude == -6.21
        assert spot.venue.longitude == 106.83
        assert spot.access_codes == ["umum"]


def test_create_location_rejects_unknown_access_groups():
    with SessionLocal() as db:
        admin = db.scalar(select(models.User).where(models.User.email == "admin@example.com"))
        payload = {
            "venue": {
                "name": "Venue Kode Akses Palsu",
                "category": "mall",
                "address": "Jl. Uji Kode 1",
                "admin_city": "Jakarta Pusat",
                "latitude": "-6.2",
                "longitude": "106.8",
            },
            "spot": {
                "name": "Titik Kode Akses Palsu",
                "floor": "1",
                "zone_landmark": "Dekat pintu",
                "existence_status": "ada",
                "access_groups": ["kode_palsu"],
            },
            "placement": {},
            "verification": {"checked_date": "2026-11-01"},
            "photo": {},
        }
        change = models.ChangeRequest(
            submitter_id=admin.id,
            kind="create_location",
            payload_json=json.dumps(payload),
            status="submitted",
        )
        db.add(change)
        db.commit()

        try:
            services.apply_create_location(db, change, admin)
        except ValueError as exc:
            db.rollback()
            assert "Kelompok akses tidak dikenali" in str(exc)
        else:
            raise AssertionError("unknown access groups must be rejected")


def _access_group_payload(name: str, access_groups: list[str]) -> dict:
    return {
        "venue": {
            "name": f"Venue {name}",
            "category": "mall",
            "address": "Jl. Uji Kode 2",
            "admin_city": "Jakarta Pusat",
            "latitude": "-6.2",
            "longitude": "106.8",
        },
        "spot": {
            "name": name,
            "floor": "1",
            "zone_landmark": "Dekat pintu",
            "existence_status": "ada",
            "access_groups": access_groups,
        },
        "placement": {},
        "verification": {"checked_date": "2026-11-01"},
        "photo": {},
    }


def test_create_location_rejects_partially_unknown_access_groups():
    with SessionLocal() as db:
        admin = db.scalar(select(models.User).where(models.User.email == "admin@example.com"))
        payload = _access_group_payload("Titik Kode Akses Sebagian", ["umum", "kode_palsu"])
        change = models.ChangeRequest(
            submitter_id=admin.id,
            kind="create_location",
            payload_json=json.dumps(payload),
            status="submitted",
        )
        db.add(change)
        db.commit()

        try:
            services.apply_create_location(db, change, admin)
        except ValueError as exc:
            db.rollback()
            assert "kode_palsu" in str(exc)
        else:
            raise AssertionError("partially unknown access groups must be rejected")


def test_create_location_normalizes_duplicate_access_codes():
    with SessionLocal() as db:
        admin = db.scalar(select(models.User).where(models.User.email == "admin@example.com"))
        payload = _access_group_payload("Titik Kode Akses Ganda", [" umum ", "umum  "])
        change = models.ChangeRequest(
            submitter_id=admin.id,
            kind="create_location",
            payload_json=json.dumps(payload),
            status="submitted",
        )
        db.add(change)
        db.commit()

        spot, _ = services.apply_create_location(db, change, admin)
        db.commit()

        assert spot.access_codes == ["umum"]


def test_resolve_access_groups_rejects_empty_selection():
    with SessionLocal() as db, pytest.raises(ValueError, match="Kelompok akses"):
        services._resolve_access_groups(db, [])


def test_migration_lock_uses_postgres_advisory_lock_only():
    calls = []

    class PostgresConnection:
        class dialect:
            name = "postgresql"

        def execute(self, statement, params=None):
            calls.append((str(statement), params))

    class SqliteConnection:
        class dialect:
            name = "sqlite"

        def execute(self, statement, params=None):
            raise AssertionError("SQLite migrations are serialized by the database write lock")

    app_db._acquire_migration_lock(PostgresConnection())
    assert len(calls) == 1
    assert "pg_advisory_xact_lock" in calls[0][0]
    assert calls[0][1] == {"key": app_db.MIGRATION_LOCK_KEY}
    assert app_db._acquire_migration_lock(SqliteConnection()) is None


def test_seed_lock_uses_postgres_advisory_lock_only():
    from app import seed as app_seed

    calls = []

    class PostgresSession:
        def get_bind(self):
            class Bind:
                class dialect:
                    name = "postgresql"

            return Bind()

        def execute(self, statement, params=None):
            calls.append((str(statement), params))

    class SqliteSession:
        def get_bind(self):
            class Bind:
                class dialect:
                    name = "sqlite"

            return Bind()

        def execute(self, statement, params=None):
            raise AssertionError("SQLite seeds are serialized by the database write lock")

    app_seed._acquire_seed_lock(PostgresSession())
    assert len(calls) == 1
    assert "pg_advisory_xact_lock" in calls[0][0]
    assert calls[0][1] == {"key": app_db.MIGRATION_LOCK_KEY}
    assert app_seed._acquire_seed_lock(SqliteSession()) is None


def test_schema_migrations_add_query_indexes_idempotently(tmp_path):
    from unittest.mock import patch

    migrate_engine = create_engine(f"sqlite:///{tmp_path / 'migrations.db'}")
    app_db.Base.metadata.create_all(migrate_engine)
    try:
        with patch.object(app_db, "engine", migrate_engine):
            app_db.run_migrations()
            app_db.run_migrations()

        expected = {
            "placements": "ix_placements_publication",
            "change_requests": "ix_change_requests_status_created",
            "rating_versions": "ix_rating_versions_status_created",
            "sessions": "ix_sessions_expires_at",
            "anonymous_subjects": "ix_anonymous_subjects_last_seen",
        }
        inspector = inspect(migrate_engine)
        for table, index_name in expected.items():
            found = {index["name"] for index in inspector.get_indexes(table)}
            assert index_name in found, f"missing index {index_name} on {table}"
        with migrate_engine.connect() as conn:
            applied = set(conn.execute(text("SELECT name FROM schema_migrations")).scalars())
        assert {"0001_status_indexes", "0002_query_indexes"} <= applied
    finally:
        migrate_engine.dispose()


def test_placement_lookup_indexes_are_created_on_fresh_schema(tmp_path):
    fresh_engine = create_engine(f"sqlite:///{tmp_path / 'fresh-placement-indexes.db'}")
    app_db.Base.metadata.create_all(fresh_engine)
    try:
        indexes = {index["name"] for index in inspect(fresh_engine).get_indexes("placements")}
        assert {"ix_placements_brand_id", "ix_placements_operator_id"} <= indexes
    finally:
        fresh_engine.dispose()


def test_placement_lookup_indexes_migration_adds_missing_indexes(tmp_path):
    from unittest.mock import patch

    legacy_engine = create_engine(f"sqlite:///{tmp_path / 'legacy-placement-indexes.db'}")
    app_db.Base.metadata.create_all(legacy_engine)
    try:
        with patch.object(app_db, "engine", legacy_engine):
            app_db.run_migrations()
        with legacy_engine.begin() as conn:
            conn.execute(text("DROP INDEX IF EXISTS ix_placements_brand_id"))
            conn.execute(text("DROP INDEX IF EXISTS ix_placements_operator_id"))
            conn.execute(
                text("DELETE FROM schema_migrations WHERE name = '0005_placement_lookup_indexes'")
            )
        with patch.object(app_db, "engine", legacy_engine):
            app_db.run_migrations()
            app_db.run_migrations()
        with legacy_engine.connect() as conn:
            applied = set(conn.execute(text("SELECT name FROM schema_migrations")).scalars())
        indexes = {index["name"] for index in inspect(legacy_engine).get_indexes("placements")}
        assert {"ix_placements_brand_id", "ix_placements_operator_id"} <= indexes
        assert "0005_placement_lookup_indexes" in applied
    finally:
        legacy_engine.dispose()


def test_suggest_index_is_created_on_fresh_schema(tmp_path):
    fresh_engine = create_engine(f"sqlite:///{tmp_path / 'fresh-suggest-index.db'}")
    app_db.Base.metadata.create_all(fresh_engine)
    try:
        inspector = inspect(fresh_engine)
        assert "suggest_index" in inspector.get_table_names()
        indexes = {index["name"] for index in inspector.get_indexes("suggest_index")}
        assert "ix_suggest_index_entity" in indexes
        primary_key = inspector.get_pk_constraint("suggest_index")
        assert primary_key["constrained_columns"] == ["kind", "ngram", "entity_id"]
    finally:
        fresh_engine.dispose()


def test_suggest_index_migration_backfills_existing_names_idempotently(tmp_path):
    from unittest.mock import patch

    legacy_engine = create_engine(f"sqlite:///{tmp_path / 'legacy-suggest-index.db'}")
    app_db.Base.metadata.create_all(legacy_engine)
    try:
        with legacy_engine.begin() as conn:
            conn.execute(text("DROP TABLE suggest_index"))
            conn.execute(
                text(
                    "INSERT INTO venues (id, name, slug, category, address, admin_city, latitude, "
                    "longitude, is_published, version, created_at, updated_at) VALUES "
                    "('v1', 'Kopi Lama', 'kopi-lama', 'mall', 'Jl. Lama', 'Jakarta Pusat', "
                    "-6.2, 106.8, 1, 1, '2026-01-01', '2026-01-01')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO spots (id, venue_id, name, slug, floor, zone_landmark, "
                    "existence_status, is_published, version, created_at, updated_at) VALUES "
                    "('s1', 'v1', 'Titik Lama', 'titik-lama', '1', 'Dekat pintu', 'ada', 1, 1, "
                    "'2026-01-01', '2026-01-01')"
                )
            )
            conn.execute(
                text("INSERT INTO brands (id, name, slug) VALUES ('b1', 'Merk Lama', 'merk-lama')")
            )
        with patch.object(app_db, "engine", legacy_engine):
            app_db.run_migrations()
            app_db.run_migrations()
        with legacy_engine.connect() as conn:
            applied = set(conn.execute(text("SELECT name FROM schema_migrations")).scalars())
            rows = set(conn.execute(text("SELECT kind, ngram, entity_id FROM suggest_index")).all())
        assert "0006_suggest_name_index" in applied
        assert {gram for kind, gram, entity in rows if (kind, entity) == ("venue", "v1")} == set(
            models.suggest_ngrams("Kopi Lama")
        )
        assert {gram for kind, gram, entity in rows if (kind, entity) == ("spot", "s1")} == set(
            models.suggest_ngrams("Titik Lama")
        )
        assert {gram for kind, gram, entity in rows if (kind, entity) == ("brand", "b1")} == set(
            models.suggest_ngrams("Merk Lama")
        )

        with legacy_engine.begin() as conn:
            conn.execute(
                text("DELETE FROM schema_migrations WHERE name = '0006_suggest_name_index'")
            )
        with patch.object(app_db, "engine", legacy_engine):
            app_db.run_migrations()
        with legacy_engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM suggest_index")).scalar() == len(rows)
    finally:
        legacy_engine.dispose()


def test_rate_limit_buckets_migration_creates_missing_table(tmp_path):
    from unittest.mock import patch

    legacy_engine = create_engine(f"sqlite:///{tmp_path / 'legacy-rate-limit.db'}")
    app_db.Base.metadata.create_all(legacy_engine)
    try:
        with legacy_engine.begin() as conn:
            conn.execute(text("DROP TABLE rate_limit_buckets"))
        with patch.object(app_db, "engine", legacy_engine):
            app_db.run_migrations()
            app_db.run_migrations()
        with legacy_engine.connect() as conn:
            applied = set(conn.execute(text("SELECT name FROM schema_migrations")).scalars())
        inspector = inspect(legacy_engine)
        assert "rate_limit_buckets" in inspector.get_table_names()
        indexes = {index["name"] for index in inspector.get_indexes("rate_limit_buckets")}
        assert "ix_rate_limit_buckets_scope_updated" in indexes
        assert "0007_rate_limit_buckets" in applied
    finally:
        legacy_engine.dispose()


def test_chair_type_slug_unique_index_is_created_on_fresh_schema(tmp_path):
    fresh_engine = create_engine(f"sqlite:///{tmp_path / 'fresh-chair-types.db'}")
    app_db.Base.metadata.create_all(fresh_engine)
    try:
        indexes = {
            index["name"]: index for index in inspect(fresh_engine).get_indexes("chair_types")
        }
        assert indexes["ux_chair_types_slug"]["unique"]
    finally:
        fresh_engine.dispose()


def test_chair_type_slug_migration_deduplicates_legacy_rows(tmp_path):
    from unittest.mock import patch

    from sqlalchemy.exc import IntegrityError

    legacy_engine = create_engine(f"sqlite:///{tmp_path / 'chair-type-slugs.db'}")
    app_db.Base.metadata.create_all(legacy_engine)
    try:
        with legacy_engine.begin() as conn:
            conn.execute(text("DROP INDEX ux_chair_types_slug"))
            conn.execute(
                text(
                    "INSERT INTO brands (id, name, slug) VALUES "
                    "('b1', 'Merek A', 'merek-a'), ('b2', 'Merek B', 'merek-b')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO chair_types (id, brand_id, name, slug) VALUES "
                    "('t1', 'b1', 'Tipe Satu', 'tipe-sama'), "
                    "('t2', 'b2', 'Tipe Dua', 'tipe-sama'), "
                    "('t3', 'b1', 'Tipe Tiga', 'tipe-sama-2'), "
                    "('t4', 'b2', 'Tipe Empat', 'tipe-sama')"
                )
            )

        with patch.object(app_db, "engine", legacy_engine):
            app_db.run_migrations()
            app_db.run_migrations()

        with legacy_engine.connect() as conn:
            slugs = dict(conn.execute(text("SELECT id, slug FROM chair_types")).all())
            applied = set(conn.execute(text("SELECT name FROM schema_migrations")).scalars())
        assert slugs == {
            "t1": "tipe-sama",
            "t2": "tipe-sama-3",
            "t3": "tipe-sama-2",
            "t4": "tipe-sama-4",
        }
        assert "0004_chair_type_slug_unique" in applied
        indexes = {
            index["name"]: index for index in inspect(legacy_engine).get_indexes("chair_types")
        }
        assert indexes["ux_chair_types_slug"]["unique"]
        with legacy_engine.begin() as conn, pytest.raises(IntegrityError):
            conn.execute(
                text(
                    "INSERT INTO chair_types (id, brand_id, name, slug) "
                    "VALUES ('t5', 'b1', 'Tipe Lima', 'tipe-sama')"
                )
            )
    finally:
        legacy_engine.dispose()


def test_photo_storage_name_migration_handles_postgres_constraint_detection():
    statements = []

    class Result:
        def __init__(self, row):
            self.row = row

        def first(self):
            return self.row

    class PostgresConnection:
        class dialect:
            name = "postgresql"

        def __init__(self, existing):
            self.existing = existing

        def execute(self, statement, params=None):
            statements.append(str(statement))
            if "pg_constraint" in str(statement):
                return Result(("x",) if self.existing else None)
            return Result(None)

    app_db._ensure_photo_storage_name_constraint(PostgresConnection(False))
    assert any(
        "ALTER TABLE photos ADD CONSTRAINT ck_photos_storage_name" in statement
        for statement in statements
    )

    statements.clear()
    app_db._ensure_photo_storage_name_constraint(PostgresConnection(True))
    assert not any("ALTER TABLE" in statement for statement in statements)


def test_schema_migrations_enforce_photo_storage_name_on_legacy_sqlite_db(tmp_path):
    from sqlalchemy.exc import IntegrityError

    legacy_engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    app_db.Base.metadata.create_all(legacy_engine)
    try:
        with legacy_engine.begin() as conn:
            conn.execute(text("DROP TABLE photos"))
            conn.execute(
                text(
                    "CREATE TABLE photos ("
                    "id VARCHAR NOT NULL PRIMARY KEY, "
                    "spot_id VARCHAR NOT NULL REFERENCES spots (id), "
                    "storage_name VARCHAR(300) NOT NULL, "
                    "original_name VARCHAR(300), "
                    "intended_use VARCHAR(40) NOT NULL, "
                    "caption VARCHAR(300), "
                    "license_note VARCHAR(400), "
                    "status VARCHAR(30) NOT NULL, "
                    "uploaded_by_id VARCHAR REFERENCES users (id), "
                    "created_at DATETIME NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO photos "
                    "(id, spot_id, storage_name, intended_use, status, created_at) "
                    "VALUES ('legacy-bad', 'spot-1', 'evil.png', 'publik', 'approved', '2026-01-01')"
                )
            )
            conn.execute(text("DELETE FROM photos WHERE id = 'legacy-bad'"))

        from unittest.mock import patch

        with patch.object(app_db, "engine", legacy_engine):
            app_db.run_migrations()
            app_db.run_migrations()

        with pytest.raises(IntegrityError), legacy_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO photos "
                    "(id, spot_id, storage_name, intended_use, status, created_at) "
                    "VALUES ('legacy-invalid', 'spot-1', 'evil.png', 'publik', "
                    "'approved', '2026-01-01')"
                )
            )

        with legacy_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO photos "
                    "(id, spot_id, storage_name, intended_use, status, created_at) "
                    "VALUES ('legacy-valid', 'spot-1', 'staged-abc.jpg', 'publik', "
                    "'approved', '2026-01-01')"
                )
            )
        with pytest.raises(IntegrityError), legacy_engine.begin() as conn:
            conn.execute(
                text("UPDATE photos SET storage_name = 'evil.png' WHERE id = 'legacy-valid'")
            )

        with legacy_engine.connect() as conn:
            applied = set(conn.execute(text("SELECT name FROM schema_migrations")).scalars())
        assert "0003_photos_storage_name_check" in applied
    finally:
        legacy_engine.dispose()


def test_purge_expired_auth_records_removes_expired_rows_in_bulk():
    purge_engine = create_engine("sqlite://")
    app_db.Base.metadata.create_all(purge_engine)
    now = datetime.now(UTC)
    try:
        with Session(purge_engine) as db:
            user = models.User(
                id="purge-user",
                name="Purge User",
                email="purge@example.com",
                password_hash="x",
                role="public",
            )
            expired_hash = "expired" + "0" * 57
            fresh_hash = "fresh" + "0" * 59
            idle_hash = "idle" + "0" * 60
            rated_hash = "rated" + "0" * 59
            recent_hash = "recent" + "0" * 58
            rated = models.AnonymousSubject(
                token_hash=rated_hash, last_seen_at=now - timedelta(days=400)
            )
            db.add_all(
                [
                    user,
                    models.Session(
                        user_id=user.id,
                        token_hash=expired_hash,
                        expires_at=now - timedelta(days=1),
                    ),
                    models.Session(
                        user_id=user.id,
                        token_hash=fresh_hash,
                        expires_at=now + timedelta(days=1),
                    ),
                    models.AnonymousSubject(
                        token_hash=idle_hash, last_seen_at=now - timedelta(days=400)
                    ),
                    rated,
                    models.AnonymousSubject(
                        token_hash=recent_hash, last_seen_at=now - timedelta(days=10)
                    ),
                ]
            )
            db.flush()
            db.add(models.Rating(placement_id="placement-1", anonymous_subject_id=rated.id))
            db.commit()

            removed = services.purge_expired_auth_records(db)

            assert removed == 2
            assert set(db.scalars(select(models.Session.token_hash)).all()) == {fresh_hash}
            assert set(db.scalars(select(models.AnonymousSubject.token_hash)).all()) == {
                rated_hash,
                recent_hash,
            }
    finally:
        purge_engine.dispose()


def test_purge_expired_auth_records_does_not_query_per_subject():
    purge_engine = create_engine("sqlite://")
    app_db.Base.metadata.create_all(purge_engine)
    now = datetime.now(UTC)
    statements: list[str] = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    try:
        with Session(purge_engine) as db:
            db.add_all(
                [
                    models.AnonymousSubject(
                        token_hash=f"bulk-idle-{index}",
                        last_seen_at=now - timedelta(days=400),
                    )
                    for index in range(5)
                ]
            )
            db.commit()
            event.listen(purge_engine, "before_cursor_execute", capture)
            try:
                removed = services.purge_expired_auth_records(db)
            finally:
                event.remove(purge_engine, "before_cursor_execute", capture)
            assert removed == 5
            assert len(statements) <= 2
    finally:
        purge_engine.dispose()


def test_type_rating_summary_ignores_placements_in_hidden_venues():
    with SessionLocal() as db:
        chair_type = db.scalar(
            select(models.ChairType).where(models.ChairType.slug == "tipe-punggung-satu")
        )
        area = db.scalar(select(models.BodyArea).where(models.BodyArea.code == "punggung"))
        before = {
            row["area"].code: row["summary"]["count"]
            for row in services.rating_summary_for_type(db, chair_type)
        }

        venue = models.Venue(
            name="Venue Tersembunyi Rating",
            slug="venue-tersembunyi-rating",
            category="mall",
            address="Jl. Tersembunyi",
            admin_city="Jakarta Pusat",
            latitude=-6.21,
            longitude=106.82,
            is_published=False,
        )
        db.add(venue)
        db.flush()
        spot = models.Spot(
            venue_id=venue.id,
            name="Titik Tersembunyi",
            slug="titik-tersembunyi-rating",
            floor="2",
            zone_landmark="x",
            existence_status="ada",
            is_published=True,
        )
        db.add(spot)
        db.flush()
        placement = models.Placement(
            spot_id=spot.id,
            brand_id=chair_type.brand_id,
            chair_type_id=chair_type.id,
            is_published=True,
            effective_from=models.utcnow().date(),
            cost_type="berbayar_per_sesi",
        )
        db.add(placement)
        db.flush()
        subject = models.AnonymousSubject(token_hash="hidden-summary-subject")
        db.add(subject)
        db.flush()
        rating = models.Rating(placement_id=placement.id, anonymous_subject_id=subject.id)
        db.add(rating)
        db.flush()
        version = models.RatingVersion(
            rating_id=rating.id,
            version_no=1,
            usage_date=models.utcnow().date(),
            status="approved",
        )
        db.add(version)
        db.flush()
        rating.active_version_id = version.id
        db.add(models.RatingAreaScore(rating_version_id=version.id, body_area_id=area.id, stars=5))
        db.commit()

        after = {
            row["area"].code: row["summary"]["count"]
            for row in services.rating_summary_for_type(db, chair_type)
        }
        assert after == before


def test_type_rating_summary_ignores_private_only_spots():
    venue_id = None
    try:
        with SessionLocal() as db:
            chair_type = db.scalar(
                select(models.ChairType).where(models.ChairType.slug == "tipe-punggung-satu")
            )
            area = db.scalar(select(models.BodyArea).where(models.BodyArea.code == "punggung"))
            private_group = db.scalar(
                select(models.AccessGroup).where(models.AccessGroup.code == "karyawan")
            )
            before = {
                row["area"].code: row["summary"]["count"]
                for row in services.rating_summary_for_type(db, chair_type)
            }

            venue = models.Venue(
                name="Venue Privat Rating",
                slug="venue-privat-rating",
                category="perkantoran",
                address="Jl. Privat",
                admin_city="Jakarta Pusat",
                latitude=-6.21,
                longitude=106.82,
                is_published=True,
            )
            db.add(venue)
            db.flush()
            venue_id = venue.id
            spot = models.Spot(
                venue_id=venue.id,
                name="Titik Privat Rating",
                slug="titik-privat-rating",
                floor="2",
                zone_landmark="x",
                existence_status="ada",
                is_published=True,
                access_groups=[private_group],
            )
            db.add(spot)
            db.flush()
            placement = models.Placement(
                spot_id=spot.id,
                brand_id=chair_type.brand_id,
                chair_type_id=chair_type.id,
                is_published=True,
                effective_from=models.utcnow().date(),
                cost_type="berbayar_per_sesi",
            )
            db.add(placement)
            db.flush()
            subject = models.AnonymousSubject(token_hash="private-summary-subject")
            db.add(subject)
            db.flush()
            rating = models.Rating(placement_id=placement.id, anonymous_subject_id=subject.id)
            db.add(rating)
            db.flush()
            version = models.RatingVersion(
                rating_id=rating.id,
                version_no=1,
                usage_date=models.utcnow().date(),
                status="approved",
            )
            db.add(version)
            db.flush()
            rating.active_version_id = version.id
            db.add(
                models.RatingAreaScore(rating_version_id=version.id, body_area_id=area.id, stars=5)
            )
            db.commit()

            after = {
                row["area"].code: row["summary"]["count"]
                for row in services.rating_summary_for_type(db, chair_type)
            }
            assert after == before
    finally:
        if venue_id:
            with SessionLocal() as db:
                venue = db.get(models.Venue, venue_id)
                if venue:
                    db.delete(venue)
                    db.commit()


def test_venue_spots_api_hides_unpublished_venue():
    with SessionLocal() as db:
        venue = db.scalar(select(models.Venue).where(models.Venue.slug == "venue-tersembunyi-api"))
        if venue is None:
            venue = models.Venue(
                name="Venue Tersembunyi API",
                slug="venue-tersembunyi-api",
                category="mall",
                address="Jl. Tersembunyi API",
                admin_city="Jakarta Pusat",
                latitude=-6.2,
                longitude=106.8,
                is_published=False,
            )
            db.add(venue)
            db.commit()
        venue_id = venue.id

    with TestClient(app) as client:
        response = client.get(f"/api/v1/venues/{venue_id}/spots")
        assert response.status_code == 404


def test_delete_rating_requires_csrf_token():
    with SessionLocal() as db:
        user = db.scalar(select(models.User).where(models.User.email == "user@example.com"))
        rated = set(
            db.scalars(
                select(models.Rating.placement_id).where(models.Rating.user_id == user.id)
            ).all()
        )
        placement = next(
            p
            for p in db.scalars(
                select(models.Placement).where(models.Placement.is_published.is_(True))
            ).all()
            if p.id not in rated
        )
        rating = models.Rating(placement_id=placement.id, user_id=user.id)
        db.add(rating)
        db.commit()
        rating_id = rating.id

    with TestClient(app) as client:
        login(client, "user@example.com", "User123!")

        rejected = client.post(f"/ratings/{rating_id}/hapus", data={}, follow_redirects=False)
        assert rejected.status_code == 403
        with SessionLocal() as db:
            assert db.get(models.Rating, rating_id) is not None

        deleted = client.post(
            f"/ratings/{rating_id}/hapus",
            data={"csrf_token": csrf(client)},
            follow_redirects=False,
        )
        assert deleted.status_code == 303
        with SessionLocal() as db:
            assert db.get(models.Rating, rating_id) is None


def test_csv_export_neutralises_formula_cells():
    with SessionLocal() as db:
        brand = db.scalar(select(models.Brand))
        chair_type = db.scalar(select(models.ChairType))
        venue = models.Venue(
            name='=HYPERLINK("http://example.invalid/x","klik")',
            slug="csv-formula-venue",
            category="mall",
            address="Jl. Uji CSV",
            admin_city="Jakarta Pusat",
            latitude=-6.2,
            longitude=106.8,
            is_published=True,
        )
        db.add(venue)
        db.flush()
        spot = models.Spot(
            venue_id=venue.id,
            name="+1+1",
            slug="csv-formula-spot",
            floor="1",
            zone_landmark="x",
            existence_status="ada",
            is_published=True,
        )
        db.add(spot)
        db.flush()
        db.add(
            models.Placement(
                spot_id=spot.id,
                brand_id=brand.id,
                chair_type_id=chair_type.id,
                is_published=True,
                effective_from=models.utcnow().date(),
                cost_type="berbayar_per_sesi",
                quantity=2,
            )
        )
        db.commit()

    with TestClient(app) as client:
        login(client, "admin@example.com", "Admin123!")
        body = client.get("/admin/export/spots.csv").content.decode("utf-8-sig")

    formula_rows = [line for line in body.splitlines() if "HYPERLINK" in line]
    prefix = '"' + "'" + "=HYPERLINK"
    assert formula_rows and formula_rows[0].startswith(prefix)
    assert any("'+1+1" in line for line in body.splitlines())


def test_forwarded_header_is_ignored_unless_peer_is_trusted(monkeypatch):
    from starlette.requests import Request

    from app import web

    def make_request(host: str, forwarded: str) -> Request:
        return Request(
            {
                "type": "http",
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": "/",
                "raw_path": b"/",
                "query_string": b"",
                "headers": [(b"x-forwarded-for", forwarded.encode())],
                "client": (host, 12345),
                "server": ("testserver", 80),
            }
        )

    monkeypatch.setattr(config, "TRUSTED_PROXIES", set())
    request = make_request("198.51.100.9", "203.0.113.1, 203.0.113.2")
    assert web.client_ip(request) == "198.51.100.9"

    monkeypatch.setattr(config, "TRUSTED_PROXIES", {"198.51.100.9"})
    assert web.client_ip(request) == "203.0.113.2"

    monkeypatch.setattr(config, "TRUSTED_PROXIES", {"198.51.100.9", "203.0.113.2"})
    assert web.client_ip(request) == "203.0.113.1"

    monkeypatch.setattr(config, "TRUSTED_PROXIES", {"198.51.100.9", "203.0.113.1", "203.0.113.2"})
    assert web.client_ip(request) == "203.0.113.1"


def test_home_pagination_handles_zero_and_negative_pages():
    with SessionLocal() as db:
        for number in range(11):
            _create_venue_with_spot(db, number)
        db.commit()

    with TestClient(app) as client:
        for page in ("0", "-1"):
            response = client.get("/", params={"page": page})
            assert response.status_code == 200
            assert "Halaman 1 dari" in response.text


def test_suggest_does_not_let_private_spots_crowd_out_public_results():
    venue_ids: list[str] = []
    with SessionLocal() as db:
        private_group = db.scalar(
            select(models.AccessGroup).where(models.AccessGroup.is_private.is_(True))
        )
        private_venue = models.Venue(
            name="AAA Privat Suggest Uji",
            slug="aaa-privat-suggest-uji",
            category="kantor",
            address="Jl. Uji Privat 1",
            admin_city="Jakarta Pusat",
            latitude=-6.2,
            longitude=106.8,
            is_published=True,
        )
        public_venue = models.Venue(
            name="ZZZ Publik Suggest Uji",
            slug="zzz-publik-suggest-uji",
            category="mall",
            address="Jl. Uji Publik 1",
            admin_city="Jakarta Pusat",
            latitude=-6.2,
            longitude=106.8,
            is_published=True,
        )
        db.add_all([private_venue, public_venue])
        db.flush()
        venue_ids = [private_venue.id, public_venue.id]
        for index in range(21):
            spot = models.Spot(
                venue_id=private_venue.id,
                name=f"Istirahat privat {index:02d}",
                slug=f"istirahat-privat-{index:02d}",
                floor="1",
                zone_landmark="Dekat area privat",
                existence_status="ada",
                is_published=True,
                access_groups=[private_group],
            )
            db.add(spot)
        db.add(
            models.Spot(
                venue_id=public_venue.id,
                name="Istirahat publik uji",
                slug="istirahat-publik-uji",
                floor="1",
                zone_landmark="Dekat lobi",
                existence_status="ada",
                is_published=True,
            )
        )
        db.commit()
    try:
        with TestClient(app) as client:
            data = client.get("/api/v1/suggest", params={"q": "istirahat"}).json()
        names = [spot["name"] for spot in data["spots"]]
        assert "Istirahat publik uji" in names
        assert all(not name.startswith("Istirahat privat") for name in names)
    finally:
        with SessionLocal() as db:
            for venue_id in venue_ids:
                venue = db.get(models.Venue, venue_id)
                if venue:
                    db.delete(venue)
            db.commit()


def test_private_spot_is_not_exposed_on_public_pages():
    with TestClient(app) as client:
        detail = client.get("/venue/gedung-kantor-demo/titik/ruang-istirahat-karyawan")
        assert detail.status_code == 404

        venue_page = client.get("/venue/gedung-kantor-demo")
        assert venue_page.status_code == 200
        assert "Ruang istirahat karyawan" not in venue_page.text

        suggest = client.get("/api/v1/suggest", params={"q": "istirahat"}).json()
        assert suggest["spots"] == []


def test_ratings_on_private_only_spot_are_not_exposed():
    info = _create_spot_with_placement("nilai-privat")
    placement_id = info["placement_id"]
    area_id = body_area_id("punggung")
    try:
        with TestClient(app) as user:
            login(user, "user@example.com", "User123!")
            user.get(f"/nilai/{placement_id}")
            submitted = user.post(
                f"/nilai/{placement_id}",
                data={
                    "csrf_token": csrf(user),
                    "usage_date": "2026-11-02",
                    f"score_{area_id}": "2",
                },
                follow_redirects=True,
            )
            assert "menunggu pemeriksaan admin" in submitted.text
            rating_id = re.search(r"/ratings/([^/]+)/koreksi", submitted.text).group(1)

            with SessionLocal() as db:
                spot = db.get(models.Spot, info["spot_id"])
                private_group = db.scalar(
                    select(models.AccessGroup).where(models.AccessGroup.code == "karyawan")
                )
                spot.access_groups = [private_group]
                db.commit()

            assert user.get(f"/nilai/{placement_id}").status_code == 404
            correction = user.post(
                f"/ratings/{rating_id}/koreksi",
                data={
                    "csrf_token": csrf(user),
                    "usage_date": "2026-11-03",
                    f"score_{area_id}": "4",
                },
            )
            assert correction.status_code == 404
            assert "Rating untuk penempatan ini belum dibuka" in correction.text

        with TestClient(app) as client:
            assert client.get(f"/nilai/{placement_id}").status_code == 404
            response = client.post(
                f"/nilai/{placement_id}",
                data={
                    "csrf_token": csrf(client),
                    "usage_date": "2026-11-02",
                    f"score_{area_id}": "4",
                },
            )
            assert response.status_code == 404
    finally:
        _delete_test_spot(info["spot_id"])


def test_runtime_config_blocks_insecure_production(monkeypatch):
    monkeypatch.setattr(config, "IS_PRODUCTION", True)
    monkeypatch.setattr(config, "COOKIE_SECURE", False)
    monkeypatch.setattr(config, "ALLOW_DEMO_ACCOUNTS", True)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    problems = config.validate_runtime_config()
    assert any("COOKIE_SECURE" in problem for problem in problems)
    assert any("DATABASE_URL" in problem for problem in problems)
    assert any("ALLOW_DEMO_ACCOUNTS" in problem for problem in problems)

    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    monkeypatch.setattr(config, "ALLOW_DEMO_ACCOUNTS", False)
    monkeypatch.setattr(config, "FLASH_SECRET", "test-flash-secret-0123456789abcdef")
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/app")
    assert config.validate_runtime_config() == []


def test_forged_flash_cookie_is_not_rendered_and_is_cleared():
    with TestClient(app) as client:
        for forged in ("Pesan palsu tanpa tanda tangan", "Pesan palsu.tanda-tangan-salah"):
            client.cookies.set("kpf_flash", forged)
            response = client.get("/")
            assert response.status_code == 200
            assert "Pesan palsu" not in response.text
            set_cookie_headers = [
                value
                for key, value in response.headers.multi_items()
                if key.lower() == "set-cookie" and value.startswith("kpf_flash=")
            ]
            assert any("Max-Age=0" in value for value in set_cookie_headers)


def test_runtime_config_rejects_sameSite_none_without_secure_cookie(monkeypatch):
    monkeypatch.setattr(config, "COOKIE_SAMESITE", "none")
    monkeypatch.setattr(config, "COOKIE_SECURE", False)
    assert any(
        "SameSite=none" in problem or "COOKIE_SAMESITE=none" in problem
        for problem in config.validate_runtime_config()
    )


def test_runtime_config_rejects_external_database_without_explicit_app_env(monkeypatch):
    # APP_ENV never declared + a real database = a deploy that forgot to declare
    # its environment, so the production guardrails would never apply.
    monkeypatch.setattr(config, "IS_PRODUCTION", False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/app")
    problems = config.validate_runtime_config()
    assert any("APP_ENV" in problem for problem in problems)


def test_runtime_config_allows_external_database_with_explicit_app_env(monkeypatch):
    # APP_ENV set on purpose (development or production) makes an external
    # database such as Supabase an intentional choice, not a defaulted deploy.
    monkeypatch.setattr(config, "IS_PRODUCTION", False)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://example.invalid/app")
    assert config.validate_runtime_config() == []


def test_static_asset_access_log_lines_are_dropped_but_real_requests_kept():
    import logging

    from app.main import _install_static_access_filter, _StaticAssetLogFilter

    _install_static_access_filter()
    access_logger = logging.getLogger("uvicorn.access")
    assert any(isinstance(f, _StaticAssetLogFilter) for f in access_logger.filters)
    # Installing twice must not stack duplicate filters.
    _install_static_access_filter()
    assert sum(isinstance(f, _StaticAssetLogFilter) for f in access_logger.filters) == 1

    def record(message: str) -> logging.LogRecord:
        return logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, message, (), None)

    flt = _StaticAssetLogFilter()
    static_line = '127.0.0.1:54765 - "GET /static/js/app.js?v=1 HTTP/1.1" 304 Not Modified'
    page_line = '127.0.0.1:54765 - "GET /peta?lokasi=jakarta HTTP/1.1" 200 OK'
    api_line = '127.0.0.1:54765 - "GET /api/v1/suggest?q=pijat HTTP/1.1" 200 OK'
    assert flt.filter(record(static_line)) is False
    assert flt.filter(record(page_line)) is True
    assert flt.filter(record(api_line)) is True


def test_database_fallback_guard_blocks_or_announces_without_details(monkeypatch):
    from app import db as app_db

    monkeypatch.setattr(app_db, "DATABASE_FALLBACK_USED", True)

    # Fallback not permitted: a blocking message with no host, URL, or cred.
    blocked = app_db.fallback_block_reason(False)
    assert blocked is not None
    assert "://" not in blocked and "@" not in blocked
    # Fallback permitted: a warning, again without connection details.
    assert app_db.fallback_block_reason(True) is None
    notice = app_db.fallback_warning()
    assert notice is not None
    assert "://" not in notice and "@" not in notice

    # No fallback (normal startup): neither message.
    monkeypatch.setattr(app_db, "DATABASE_FALLBACK_USED", False)
    assert app_db.fallback_block_reason(False) is None
    assert app_db.fallback_warning() is None


def test_startup_fails_when_the_database_fallback_is_blocked(monkeypatch):
    from app import db as app_db

    monkeypatch.setattr(app_db, "DATABASE_FALLBACK_USED", True)
    monkeypatch.setattr(config, "ALLOW_DATABASE_FALLBACK", False)
    with pytest.raises(RuntimeError, match="ALLOW_DATABASE_FALLBACK"), TestClient(app):
        pass


def test_runtime_config_judges_the_requested_database_url(monkeypatch):
    # After a fallback the active URL is SQLite, but the operator's intent was
    # an external database: the APP_ENV guard must still see the request.
    monkeypatch.setattr(config, "IS_PRODUCTION", False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("DATABASE_URL", "sqlite:///data/app.db")
    problems = config.validate_runtime_config("postgresql://example.invalid/app")
    assert any("APP_ENV" in problem for problem in problems)
    # A plain SQLite request on its own must not trigger the guard.
    assert not any(
        "APP_ENV" in problem for problem in config.validate_runtime_config("sqlite:///data/app.db")
    )


def test_demo_content_is_never_seeded_after_an_off_run(tmp_path, monkeypatch):
    """Documented behavior: a database first seeded with demo off stays demo-free.

    The empty-database guard keys off the reference data, so turning
    ALLOW_DEMO_ACCOUNTS on later never adds demo records to a live database.
    """
    from sqlalchemy import create_engine, func
    from sqlalchemy.orm import Session

    from app import config as app_config
    from app.db import Base
    from app.seed import seed_database

    engine = create_engine(f"sqlite:///{tmp_path / 'seed-off-then-on.db'}")
    Base.metadata.create_all(bind=engine)
    try:
        monkeypatch.setattr(app_config, "ALLOW_DEMO_ACCOUNTS", False)
        with Session(engine) as db:
            seed_database(db)
        monkeypatch.setattr(app_config, "ALLOW_DEMO_ACCOUNTS", True)
        with Session(engine) as db:
            seed_database(db)
            venues = db.scalar(select(func.count()).select_from(models.Venue))
            users = db.scalar(select(func.count()).select_from(models.User))
            assert venues == 0
            assert users == 0
            # Reference data stays complete either way.
            areas = db.scalar(select(func.count()).select_from(models.BodyArea))
            assert areas > 0
    finally:
        engine.dispose()


def test_upload_path_rejects_unsafe_names():
    from fastapi import HTTPException

    from app.uploads import is_safe_storage_name, upload_path

    assert is_safe_storage_name("staged-" + "a" * 32 + ".jpg")
    assert not is_safe_storage_name("../etc/passwd")
    assert not is_safe_storage_name("staged-../../etc/passwd")
    assert not is_safe_storage_name("")
    assert not is_safe_storage_name(None)

    with pytest.raises(HTTPException) as excinfo:
        upload_path("../../etc/passwd")
    assert excinfo.value.status_code == 404


def test_photo_storage_name_constraint_rejects_non_staged_rows():
    from sqlalchemy.exc import IntegrityError

    with SessionLocal() as db:
        spot_id = db.scalar(select(models.Spot.id).where(models.Spot.slug == "area-tunggu-utara"))
        db.add(models.Photo(spot_id=spot_id, storage_name="evil.png"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_sensitive_pages_are_not_cached():
    placement_id = placement_id_by_spot("area-tunggu-utara")
    with TestClient(app) as client:
        login(client, "admin@example.com", "Admin123!")
        assert client.get("/admin").headers["cache-control"] == "no-store, private"
        assert client.get("/akun/rating-saya").headers["cache-control"] == "no-store, private"
        assert client.get(f"/nilai/{placement_id}").headers["cache-control"] == "no-store, private"


def test_photo_serving_enforces_approval_and_internal_access():
    from app.db import UPLOAD_DIR

    storage_name = "staged-" + "c" * 32 + ".png"
    stored_path = UPLOAD_DIR / storage_name
    stored_path.write_bytes(b"photo-bytes")
    photo_ids = {}
    with SessionLocal() as db:
        spot_id = db.scalar(select(models.Spot.id).where(models.Spot.slug == "area-tunggu-utara"))
        for key, intended_use, status, storage in (
            ("public", "publik", "approved", storage_name),
            ("internal", "bukti_internal", "approved", storage_name),
            ("pending", "publik", "pending", storage_name),
            ("traversal", "publik", "approved", "staged-../../etc/passwd"),
        ):
            photo = models.Photo(
                spot_id=spot_id,
                storage_name=storage,
                intended_use=intended_use,
                status=status,
            )
            db.add(photo)
            db.flush()
            photo_ids[key] = photo.id
        db.commit()
    try:
        with TestClient(app) as public:
            served = public.get(f"/photos/{photo_ids['public']}")
            assert served.status_code == 200
            assert served.content == b"photo-bytes"
            assert served.headers["x-content-type-options"] == "nosniff"
            assert served.headers["cache-control"] == "private, max-age=86400"
            denied = public.get(f"/photos/{photo_ids['internal']}")
            assert denied.status_code == 403
            assert denied.headers["cache-control"] == "no-store, private"
            assert public.get(f"/photos/{photo_ids['pending']}").status_code == 403
            assert public.get(f"/photos/{photo_ids['traversal']}").status_code == 404
            assert public.get("/photos/tidak-ada").status_code == 404

        with TestClient(app) as staff:
            login(staff, "petugas@example.com", "Petugas123!")
            internal_served = staff.get(f"/photos/{photo_ids['internal']}")
            assert internal_served.status_code == 200
            assert internal_served.headers["cache-control"] == "no-store, private"
            pending_served = staff.get(f"/photos/{photo_ids['pending']}")
            assert pending_served.status_code == 200
            assert pending_served.headers["cache-control"] == "no-store, private"

        with TestClient(app) as regular:
            login(regular, "user@example.com", "User123!")
            assert regular.get(f"/photos/{photo_ids['internal']}").status_code == 403

        stored_path.unlink()
        with TestClient(app) as public:
            assert public.get(f"/photos/{photo_ids['public']}").status_code == 404
    finally:
        stored_path.unlink(missing_ok=True)
        with SessionLocal() as db:
            for photo_id in photo_ids.values():
                photo = db.get(models.Photo, photo_id)
                if photo is not None:
                    db.delete(photo)
            db.commit()


def test_expired_unknown_and_inactive_session_cookies_are_rejected():
    from app.security import new_token, token_hash

    with SessionLocal() as db:
        user = db.scalar(select(models.User).where(models.User.email == "user@example.com"))
        user_id = user.id
        original_active = user.is_active
    expired_id = inactive_id = None
    try:
        # Create the sessions after app startup so the startup cleanup cannot be
        # what removes the expired row; the request path itself must delete it.
        with TestClient(app) as client:
            expired_token = new_token()
            inactive_token = new_token()
            with SessionLocal() as db:
                expired = models.Session(
                    user_id=user_id,
                    token_hash=token_hash(expired_token),
                    expires_at=datetime.now(UTC) - timedelta(minutes=1),
                )
                inactive = models.Session(
                    user_id=user_id,
                    token_hash=token_hash(inactive_token),
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                )
                db.add_all([expired, inactive])
                db.commit()
                expired_id = expired.id
                inactive_id = inactive.id

            client.cookies.set("kpf_session", expired_token)
            response = client.get("/akun/rating-saya", follow_redirects=False)
            assert response.status_code == 303
            assert response.headers["location"].startswith("/masuk")
            with SessionLocal() as db:
                assert db.get(models.Session, expired_id) is None

            with SessionLocal() as db:
                db.get(models.User, user_id).is_active = False
                db.commit()
            client.cookies.set("kpf_session", inactive_token)
            response = client.get("/akun/rating-saya", follow_redirects=False)
            assert response.status_code == 303
            assert response.headers["location"].startswith("/masuk")
            with SessionLocal() as db:
                assert db.get(models.Session, inactive_id) is not None

            client.cookies.set("kpf_session", new_token())
            response = client.get("/akun/rating-saya", follow_redirects=False)
            assert response.status_code == 303
            assert response.headers["location"].startswith("/masuk")
    finally:
        with SessionLocal() as db:
            db.get(models.User, user_id).is_active = original_active
            for session_id in (expired_id, inactive_id):
                if session_id is None:
                    continue
                session = db.get(models.Session, session_id)
                if session is not None:
                    db.delete(session)
            db.commit()


def test_stale_staged_photos_are_purged():
    from datetime import timedelta

    from app.db import UPLOAD_DIR

    with SessionLocal() as db:
        submitter = db.scalar(select(models.User).where(models.User.role == "data_entry"))
        item = models.ChangeRequest(
            submitter_id=submitter.id,
            kind="create_location",
            payload_json="{}",
            staged_photo_name="staged-" + "b" * 32 + ".jpg",
            status="submitted",
        )
        item.created_at = datetime.now(UTC) - timedelta(days=60)
        db.add(item)
        db.commit()
        item_id = item.id
    (UPLOAD_DIR / ("staged-" + "b" * 32 + ".jpg")).write_bytes(b"demo")

    with SessionLocal() as db:
        assert services.purge_stale_staged_photos(db, 30) == 1
        assert db.get(models.ChangeRequest, item_id).staged_photo_name is None
    assert not (UPLOAD_DIR / ("staged-" + "b" * 32 + ".jpg")).exists()


def test_database_url_flows(tmp_path, monkeypatch):
    from app import db as app_db

    # Flow 1: unset -> local dummy SQLite.
    assert app_db.resolve_database_url(None) == app_db.DEFAULT_DATABASE_URL
    assert app_db.resolve_database_url("   ") == app_db.DEFAULT_DATABASE_URL

    # Flow 2: set and reachable -> the configured database is used as-is,
    # with Supabase's plain postgresql:// scheme mapped to psycopg 3.
    local = f"sqlite:///{tmp_path / 'configured.db'}"
    assert app_db.resolve_database_url(local) == local
    monkeypatch.setattr(app_db, "_database_reachable", lambda url: True)
    external = "postgresql://app:secret@127.0.0.1:5432/app"
    normalized = "postgresql+psycopg://app:secret@127.0.0.1:5432/app"
    assert app_db.resolve_database_url(external) == normalized


def test_unreachable_database_falls_back_without_leaking_the_url(capsys):
    from app import db as app_db

    # A real probe failure must stay silent: no URL or credential in output.
    unreachable = "postgresql://app:secret@127.0.0.1:9/app"
    assert app_db.resolve_database_url(unreachable) == app_db.DEFAULT_DATABASE_URL
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_seed_reference_data_is_created_without_demo_content(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, func
    from sqlalchemy.orm import Session

    from app import config as app_config
    from app.db import Base
    from app.seed import ACCESS_GROUPS, BODY_AREAS, seed_database

    engine = create_engine(f"sqlite:///{tmp_path / 'seed-off.db'}")
    Base.metadata.create_all(bind=engine)
    try:
        monkeypatch.setattr(app_config, "ALLOW_DEMO_ACCOUNTS", False)
        with Session(engine) as db:
            seed_database(db)
            areas = db.scalar(select(func.count()).select_from(models.BodyArea))
            groups = db.scalar(select(func.count()).select_from(models.AccessGroup))
            assert areas == len(BODY_AREAS)
            assert groups == len(ACCESS_GROUPS)
            venues = db.scalar(select(func.count()).select_from(models.Venue))
            users = db.scalar(select(func.count()).select_from(models.User))
            assert venues == 0
            assert users == 0
        # A second run must not duplicate the reference data.
        with Session(engine) as db:
            seed_database(db)
            areas = db.scalar(select(func.count()).select_from(models.BodyArea))
            assert areas == len(BODY_AREAS)
    finally:
        engine.dispose()


def test_seed_demo_content_requires_opt_in(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, func
    from sqlalchemy.orm import Session

    from app import config as app_config
    from app.db import Base
    from app.seed import seed_database

    engine = create_engine(f"sqlite:///{tmp_path / 'seed-on.db'}")
    Base.metadata.create_all(bind=engine)
    try:
        monkeypatch.setattr(app_config, "ALLOW_DEMO_ACCOUNTS", True)
        with Session(engine) as db:
            seed_database(db)
            venues = db.scalar(select(func.count()).select_from(models.Venue))
            assert venues > 0
            admin = db.scalar(select(models.User).where(models.User.email == "admin@example.com"))
            assert admin is not None
    finally:
        engine.dispose()


def _create_spot_with_placement(suffix: str):
    with SessionLocal() as db:
        venue = db.scalar(select(models.Venue).where(models.Venue.slug == "mall-demo-selatan"))
        chair_type = db.scalar(
            select(models.ChairType).where(models.ChairType.name == "Tipe Punggung Satu")
        )
        operator = db.scalar(select(models.Operator).where(models.Operator.name == "Relaks Demo"))
        group = db.scalar(select(models.AccessGroup).where(models.AccessGroup.code == "umum"))
        spot = models.Spot(
            venue_id=venue.id,
            name=f"Titik Uji {suffix}",
            slug=f"titik-uji-{suffix}",
            floor="3",
            zone_landmark=f"Dekat patokan uji {suffix}",
            access_groups=[group],
            is_published=True,
        )
        db.add(spot)
        db.flush()
        placement = models.Placement(
            spot_id=spot.id,
            brand_id=chair_type.brand_id,
            chair_type_id=chair_type.id,
            operator_id=operator.id,
            quantity=2,
            quantity_basis="kunjungan",
            cost_type="berbayar_per_sesi",
            tariff_type="paket_tetap",
            price_idr=15000,
            duration_minutes=15,
            payment_methods="qris",
            effective_from=date(2026, 11, 1),
            is_published=True,
        )
        db.add(placement)
        db.commit()
        return {
            "venue_id": venue.id,
            "venue_slug": venue.slug,
            "venue_name": venue.name,
            "spot_id": spot.id,
            "spot_slug": spot.slug,
            "spot_name": spot.name,
            "placement_id": placement.id,
        }


def _delete_test_spot(spot_id: str):
    with SessionLocal() as db:
        for event in db.scalars(
            select(models.PublicChangeEvent).where(models.PublicChangeEvent.spot_id == spot_id)
        ).all():
            db.delete(event)
        db.flush()
        for item in db.scalars(
            select(models.ChangeRequest).where(models.ChangeRequest.target_spot_id == spot_id)
        ).all():
            db.delete(item)
        db.flush()
        spot = db.get(models.Spot, spot_id)
        if spot:
            db.delete(spot)
        db.commit()


def test_internal_proposals_only_allow_published_spots_and_placements():
    info = _create_spot_with_placement("usulan-terbit")
    spot_url = f"/internal/titik/{info['spot_id']}/usulkan"
    placement_url = f"/internal/penempatan/{info['placement_id']}/usulkan"
    try:
        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            token = csrf(petugas)
            assert petugas.get(spot_url).status_code == 200
            assert petugas.get(placement_url).status_code == 200

            with SessionLocal() as db:
                db.get(models.Placement, info["placement_id"]).is_published = False
                db.commit()
            page = petugas.get("/internal")
            assert placement_url not in page.text
            assert petugas.get(placement_url).status_code == 404
            assert (
                petugas.post(
                    placement_url,
                    data={
                        "csrf_token": token,
                        "action": "close",
                        "effective_to": "2026-12-31",
                    },
                ).status_code
                == 404
            )

            with SessionLocal() as db:
                db.get(models.Placement, info["placement_id"]).is_published = True
                db.get(models.Spot, info["spot_id"]).is_published = False
                db.commit()
            page = petugas.get("/internal")
            assert info["spot_name"] not in page.text
            assert petugas.get(spot_url).status_code == 404
            assert (
                petugas.post(
                    spot_url,
                    data={
                        "csrf_token": token,
                        "floor": "3",
                        "zone_landmark": "Patokan",
                        "existence_status": "ada",
                    },
                ).status_code
                == 404
            )
            assert petugas.get(placement_url).status_code == 404
            assert (
                petugas.post(
                    placement_url,
                    data={
                        "csrf_token": token,
                        "action": "close",
                        "effective_to": "2026-12-31",
                    },
                ).status_code
                == 404
            )

            with SessionLocal() as db:
                spot = db.get(models.Spot, info["spot_id"])
                spot.is_published = True
                spot.venue.is_published = False
                db.commit()
            page = petugas.get("/internal")
            assert info["spot_name"] not in page.text
            assert petugas.get(spot_url).status_code == 404
            assert (
                petugas.post(
                    spot_url,
                    data={
                        "csrf_token": token,
                        "floor": "3",
                        "zone_landmark": "Patokan",
                        "existence_status": "ada",
                    },
                ).status_code
                == 404
            )
            assert petugas.get(placement_url).status_code == 404
            assert (
                petugas.post(
                    placement_url,
                    data={
                        "csrf_token": token,
                        "action": "close",
                        "effective_to": "2026-12-31",
                    },
                ).status_code
                == 404
            )
    finally:
        with SessionLocal() as db:
            venue = db.get(models.Venue, info["venue_id"])
            venue.is_published = True
            db.commit()
        _delete_test_spot(info["spot_id"])


def test_internal_dashboard_links_active_placements_to_change_form():
    info = _create_spot_with_placement("dashboard-internal")
    try:
        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            page = petugas.get("/internal")
            assert page.status_code == 200
            assert info["spot_name"] in page.text
            assert f'href="/internal/penempatan/{info["placement_id"]}/usulkan"' in page.text
            assert "Usulkan tutup/ganti" in page.text
    finally:
        _delete_test_spot(info["spot_id"])


def test_internal_dashboard_orders_spots_by_venue_floor_and_name():
    with SessionLocal() as db:
        venue = db.scalar(select(models.Venue).where(models.Venue.slug == "mall-demo-selatan"))
        created: list[str] = []
        # Insert in reverse alphabetical order so insertion order cannot pass by accident.
        for suffix in ("Zulu", "Alfa"):
            spot = models.Spot(
                venue_id=venue.id,
                name=f"Titik Urut {suffix}",
                slug=f"titik-urut-{suffix.lower()}",
                floor="9",
                zone_landmark=f"Dekat patokan urut {suffix}",
                is_published=True,
            )
            db.add(spot)
            db.flush()
            created.append(spot.id)
        db.commit()

    try:
        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            page = petugas.get("/internal")
            assert page.status_code == 200
            alfa = page.text.index("Titik Urut Alfa")
            zulu = page.text.index("Titik Urut Zulu")
            assert alfa < zulu
    finally:
        for spot_id in created:
            _delete_test_spot(spot_id)


def test_internal_dashboard_uses_sql_pagination():
    with TestClient(app) as petugas:
        login(petugas, "petugas@example.com", "Petugas123!")
        statements = _capture_selects_for_path(petugas, "/internal")

    for table in ("change_requests", "spots"):
        matching = [stmt for stmt in statements if f"FROM {table}" in stmt]
        assert matching, f"no SELECT captured for {table}"
        assert any("LIMIT" in stmt.upper() for stmt in matching), (
            f"{table} on /internal must be limited in SQL, not sliced in memory"
        )


def test_internal_dashboard_paginates_requests_and_spots(monkeypatch):
    monkeypatch.setattr("app.routes.internal.INTERNAL_REQUEST_PAGE_SIZE", 1)
    monkeypatch.setattr("app.routes.internal.INTERNAL_SPOT_PAGE_SIZE", 1)
    request_ids: list[str] = []
    now = datetime.now(UTC)
    with SessionLocal() as db:
        petugas = db.scalar(select(models.User).where(models.User.email == "petugas@example.com"))
        for index, note in enumerate(("Catatan pager lama", "Catatan pager baru")):
            row = models.ChangeRequest(
                submitter_id=petugas.id,
                kind="update_location",
                payload_json="{}",
                status="submitted",
                review_note=note,
                created_at=now + timedelta(days=1, minutes=index),
            )
            db.add(row)
            db.flush()
            request_ids.append(row.id)
        expected_spots = list(
            db.scalars(
                select(models.Spot.name)
                .join(models.Spot.venue)
                .where(
                    models.Spot.is_published.is_(True),
                    models.Venue.is_published.is_(True),
                )
                .order_by(
                    models.Venue.name,
                    models.Spot.floor,
                    models.Spot.name,
                    models.Spot.id,
                )
            ).all()
        )
        db.commit()
    assert len(expected_spots) >= 2

    try:
        expected_spot_total = len(expected_spots)
        with SessionLocal() as db:
            expected_req_total = len(
                db.scalars(
                    select(models.ChangeRequest.id).where(
                        models.ChangeRequest.submitter_id == petugas.id,
                        models.ChangeRequest.status == "submitted",
                    )
                ).all()
            )
            expected_all_req_total = len(
                db.scalars(
                    select(models.ChangeRequest.id).where(
                        models.ChangeRequest.submitter_id == petugas.id
                    )
                ).all()
            )
        assert expected_req_total >= 2

        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            first = petugas.get("/internal?status=submitted")
            assert first.status_code == 200
            assert "Catatan pager baru" in first.text
            assert "Catatan pager lama" not in first.text
            assert expected_spots[0] in first.text
            assert expected_spots[1] not in first.text
            assert (
                f"Halaman 1 dari {expected_req_total} · {expected_req_total} usulan" in first.text
            )
            assert (
                f"Halaman 1 dari {expected_spot_total} · {expected_spot_total} titik" in first.text
            )
            spot_next = re.search(r'href="([^"]*spot_page=2[^"]*)"', first.text)
            assert spot_next and "status=submitted" in spot_next.group(1)
            req_next = re.search(r'href="([^"]*req_page=2[^"]*)"', first.text)
            assert req_next and "status=submitted" in req_next.group(1)

            second = petugas.get("/internal?status=submitted&req_page=2&spot_page=2")
            assert second.status_code == 200
            assert "Catatan pager lama" in second.text
            assert "Catatan pager baru" not in second.text
            assert expected_spots[1] in second.text
            assert expected_spots[0] not in second.text
            req_prev = re.search(r'href="([^"]*req_page=1[^"]*)"', second.text)
            assert req_prev and "status=submitted" in req_prev.group(1)
            assert "spot_page=2" in req_prev.group(1)
            spot_prev = re.search(r'href="([^"]*spot_page=1[^"]*)"', second.text)
            assert spot_prev and "status=submitted" in spot_prev.group(1)
            assert "req_page=2" in spot_prev.group(1)

            clamped = petugas.get("/internal?req_page=999&spot_page=abc")
            assert clamped.status_code == 200
            assert (
                f"Halaman {expected_all_req_total} dari {expected_all_req_total} · "
                f"{expected_all_req_total} usulan" in clamped.text
            )
            assert (
                f"Halaman 1 dari {expected_spot_total} · {expected_spot_total} titik"
                in clamped.text
            )
            assert expected_spots[0] in clamped.text
    finally:
        with SessionLocal() as db:
            for request_id in request_ids:
                item = db.get(models.ChangeRequest, request_id)
                if item:
                    db.delete(item)
            db.commit()


def test_placement_replacement_requires_approval_and_retires_old_placement():
    info = _create_spot_with_placement("ganti-penempatan")
    try:
        with SessionLocal() as db:
            replacement_type = db.scalar(
                select(models.ChairType).where(models.ChairType.name == "Tipe Punggung dan Kaki")
            )
            replacement_brand_id = replacement_type.brand_id
            replacement_type_id = replacement_type.id

        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            form_page = petugas.get(f"/internal/penempatan/{info['placement_id']}/usulkan")
            assert form_page.status_code == 200
            assert "Tanggal berakhir" in form_page.text
            response = petugas.post(
                f"/internal/penempatan/{info['placement_id']}/usulkan",
                data={
                    "csrf_token": csrf(petugas),
                    "action": "replace",
                    "effective_to": "2026-11-10",
                    "notes": "Kursi lama rusak dan diganti.",
                    "brand_id": replacement_brand_id,
                    "brand_name": "",
                    "chair_type_id": replacement_type_id,
                    "chair_type_name": "",
                    "operator_name": "Operator Pengganti Uji",
                    "quantity": "3",
                    "quantity_basis": "kunjungan",
                    "cost_type": "berbayar_per_sesi",
                    "tariff_type": "paket_tetap",
                    "price_idr": "20000",
                    "duration_minutes": "20",
                    "payment_methods": ["qris", "uang_tunai"],
                },
                follow_redirects=True,
            )
            assert "menunggu pemeriksaan admin" in response.text

        with SessionLocal() as db:
            placement = db.get(models.Placement, info["placement_id"])
            assert placement.effective_from == date(2026, 11, 1)
            assert placement.effective_to is None
            changes = list(
                db.scalars(
                    select(models.ChangeRequest).where(
                        models.ChangeRequest.target_spot_id == info["spot_id"]
                    )
                ).all()
            )
            assert len(changes) == 1
            assert changes[0].kind == "placement_replace"
            change_id = changes[0].id
            spot = db.get(models.Spot, info["spot_id"])
            assert [p.id for p in services.active_placements(spot)] == [info["placement_id"]]

        with TestClient(app) as public:
            before_page = public.get(f"/venue/{info['venue_slug']}/titik/{info['spot_slug']}").text
            assert "Tipe Punggung Satu" in before_page
            assert "Tipe Punggung dan Kaki" not in before_page
            before_api = public.get(f"/api/v1/venues/{info['venue_id']}/spots").json()
            spot_payload = next(s for s in before_api["spots"] if s["slug"] == info["spot_slug"])
            assert [p["id"] for p in spot_payload["placements"]] == [info["placement_id"]]

        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            detail = admin.get(f"/admin/usulan/{change_id}")
            assert detail.status_code == 200
            assert "Tipe Punggung Satu" in detail.text
            assert "2026-11-10" in detail.text
            response = admin.post(
                f"/admin/usulan/{change_id}/keputusan",
                data={
                    "csrf_token": csrf(admin),
                    "action": "approve",
                    "review_note": "Penggantian sesuai laporan lapangan.",
                },
                follow_redirects=True,
            )
            assert "data publik diperbarui" in response.text

        with SessionLocal() as db:
            old_placement = db.get(models.Placement, info["placement_id"])
            assert old_placement.effective_to == date(2026, 11, 10)
            spot = db.get(models.Spot, info["spot_id"])
            active = services.active_placements(spot)
            assert len(active) == 1
            new_placement = active[0]
            assert new_placement.id != old_placement.id
            assert new_placement.brand_id == replacement_brand_id
            assert new_placement.chair_type_id == replacement_type_id
            assert new_placement.effective_from == date(2026, 11, 11)
            assert new_placement.quantity == 3
            assert new_placement.price_idr == 20000
            assert new_placement.duration_minutes == 20
            assert set(new_placement.payment_codes) == {"qris", "uang_tunai"}
            assert new_placement.operator.name == "Operator Pengganti Uji"
            events = list(
                db.scalars(
                    select(models.PublicChangeEvent).where(
                        models.PublicChangeEvent.spot_id == info["spot_id"]
                    )
                ).all()
            )
            assert len(events) == 1
            assert events[0].effective_date == date(2026, 11, 10)
            assert events[0].change_request_id == change_id
            new_placement_id = new_placement.id
            change = db.get(models.ChangeRequest, change_id)
            assert change.status == "approved"
            assert change.applied_spot_id == info["spot_id"]

        with TestClient(app) as public:
            after_page = public.get(f"/venue/{info['venue_slug']}/titik/{info['spot_slug']}").text
            assert "Tipe Punggung Satu" not in after_page
            assert "Tipe Punggung dan Kaki" in after_page
            after_api = public.get(f"/api/v1/venues/{info['venue_id']}/spots").json()
            spot_payload = next(s for s in after_api["spots"] if s["slug"] == info["spot_slug"])
            assert [p["id"] for p in spot_payload["placements"]] == [new_placement_id]
    finally:
        _delete_test_spot(info["spot_id"])


def test_placement_close_requires_approval_before_public_hides_it():
    info = _create_spot_with_placement("tutup-penempatan")
    try:
        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            response = petugas.post(
                f"/internal/penempatan/{info['placement_id']}/usulkan",
                data={
                    "csrf_token": csrf(petugas),
                    "action": "close",
                    "effective_to": "2026-11-15",
                    "notes": "Kursi sudah tidak ada di lokasi.",
                },
                follow_redirects=True,
            )
            assert "menunggu pemeriksaan admin" in response.text

        with SessionLocal() as db:
            assert db.get(models.Placement, info["placement_id"]).effective_to is None
            change = db.scalar(
                select(models.ChangeRequest).where(
                    models.ChangeRequest.target_spot_id == info["spot_id"]
                )
            )
            assert change.kind == "placement_close"
            change_id = change.id

        with TestClient(app) as public:
            page = public.get(f"/venue/{info['venue_slug']}/titik/{info['spot_slug']}").text
            assert "Tipe Punggung Satu" in page

        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            response = admin.post(
                f"/admin/usulan/{change_id}/keputusan",
                data={
                    "csrf_token": csrf(admin),
                    "action": "approve",
                    "review_note": "Sesuai laporan petugas.",
                },
                follow_redirects=True,
            )
            assert "data publik diperbarui" in response.text

        with SessionLocal() as db:
            placement = db.get(models.Placement, info["placement_id"])
            assert placement.effective_to == date(2026, 11, 15)
            spot = db.get(models.Spot, info["spot_id"])
            assert services.active_placements(spot) == []
            event = db.scalar(
                select(models.PublicChangeEvent).where(
                    models.PublicChangeEvent.spot_id == info["spot_id"]
                )
            )
            assert event is not None
            assert event.event_type == "placement_closed"
            assert event.effective_date == date(2026, 11, 15)

        with TestClient(app) as public:
            page = public.get(f"/venue/{info['venue_slug']}/titik/{info['spot_slug']}").text
            assert "Belum ada penempatan kursi yang berlaku" in page
            assert "Tipe Punggung Satu" not in page
            api = public.get(f"/api/v1/venues/{info['venue_id']}/spots").json()
            spot_payload = next(s for s in api["spots"] if s["slug"] == info["spot_slug"])
            assert spot_payload["placements"] == []
    finally:
        _delete_test_spot(info["spot_id"])


def test_placement_proposal_rejects_invalid_dates_and_ended_placements():
    info = _create_spot_with_placement("validasi-penempatan")
    try:
        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            url = f"/internal/penempatan/{info['placement_id']}/usulkan"
            form = petugas.get(url)
            assert form.status_code == 200

            invalid_date = petugas.post(
                url,
                data={
                    "csrf_token": csrf(petugas),
                    "action": "close",
                    "effective_to": "bukan-tanggal",
                },
            )
            assert invalid_date.status_code == 400
            assert "Tanggal berakhir" in invalid_date.text

            before_start = petugas.post(
                url,
                data={
                    "csrf_token": csrf(petugas),
                    "action": "close",
                    "effective_to": "2026-10-31",
                },
            )
            assert before_start.status_code == 400
            assert "sebelum tanggal mulai" in before_start.text

            invalid_action = petugas.post(
                url,
                data={
                    "csrf_token": csrf(petugas),
                    "action": "hapus",
                    "effective_to": "2026-11-20",
                },
            )
            assert invalid_action.status_code == 400
            assert "tidak dikenali" in invalid_action.text

            with SessionLocal() as db:
                assert (
                    db.scalars(
                        select(models.ChangeRequest).where(
                            models.ChangeRequest.target_spot_id == info["spot_id"]
                        )
                    ).all()
                    == []
                )
                placement = db.get(models.Placement, info["placement_id"])
                placement.effective_to = date(2026, 11, 5)
                db.commit()

            ended = petugas.post(
                url,
                data={
                    "csrf_token": csrf(petugas),
                    "action": "close",
                    "effective_to": "2026-11-20",
                },
            )
            assert ended.status_code == 400
            assert "sudah berakhir" in ended.text
            assert petugas.get(url).status_code == 404
    finally:
        _delete_test_spot(info["spot_id"])


def test_admin_cannot_approve_invalid_or_own_placement_proposal():
    info = _create_spot_with_placement("admin-tolak-penempatan")
    try:
        with SessionLocal() as db:
            admin = db.scalar(select(models.User).where(models.User.email == "admin@example.com"))
            petugas = db.scalar(
                select(models.User).where(models.User.email == "petugas@example.com")
            )
            invalid = models.ChangeRequest(
                submitter_id=petugas.id,
                kind="placement_close",
                target_spot_id=info["spot_id"],
                payload_json=json.dumps(
                    {
                        "placement_id": info["placement_id"],
                        "action": "close",
                        "effective_to": "2026-10-31",
                    }
                ),
                status="submitted",
            )
            own = models.ChangeRequest(
                submitter_id=admin.id,
                kind="placement_close",
                target_spot_id=info["spot_id"],
                payload_json=json.dumps(
                    {
                        "placement_id": info["placement_id"],
                        "action": "close",
                        "effective_to": "2026-11-20",
                    }
                ),
                status="submitted",
            )
            db.add_all([invalid, own])
            db.commit()
            invalid_id, own_id = invalid.id, own.id

        with TestClient(app) as admin_client:
            login(admin_client, "admin@example.com", "Admin123!")
            rejected = admin_client.post(
                f"/admin/usulan/{invalid_id}/keputusan",
                data={
                    "csrf_token": csrf(admin_client),
                    "action": "approve",
                    "review_note": "Coba setujui data tidak valid.",
                },
                follow_redirects=True,
            )
            assert "belum dapat diterapkan" in rejected.text

            self_review = admin_client.post(
                f"/admin/usulan/{own_id}/keputusan",
                data={
                    "csrf_token": csrf(admin_client),
                    "action": "approve",
                    "review_note": "Coba periksa sendiri.",
                },
                follow_redirects=True,
            )
            assert "tidak dapat memeriksa usulannya sendiri" in self_review.text

        with SessionLocal() as db:
            placement = db.get(models.Placement, info["placement_id"])
            assert placement.effective_to is None
            assert db.get(models.ChangeRequest, invalid_id).status == "submitted"
            assert db.get(models.ChangeRequest, own_id).status == "submitted"
    finally:
        _delete_test_spot(info["spot_id"])


def test_admin_lists_ended_placements_and_csv_export_omits_them():
    info = _create_spot_with_placement("daftar-berakhir")
    try:
        with SessionLocal() as db:
            placement = db.get(models.Placement, info["placement_id"])
            placement.effective_to = date(2026, 11, 20)
            db.commit()

        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            page = admin.get("/admin")
            assert page.status_code == 200
            assert "Penempatan berakhir" in page.text
            assert info["spot_name"] in page.text
            assert info["venue_name"] in page.text
            assert "20-11-2026" in page.text

            csv_body = admin.get("/admin/export/spots.csv").content.decode("utf-8-sig")
            assert info["spot_name"] not in csv_body
            assert info["spot_slug"] not in csv_body
    finally:
        _delete_test_spot(info["spot_id"])


def test_admin_change_detail_renders_corrupt_payload_without_crashing():
    with SessionLocal() as db:
        petugas = db.scalar(select(models.User).where(models.User.email == "petugas@example.com"))
        item = models.ChangeRequest(
            submitter_id=petugas.id,
            kind="spot_update",
            payload_json="{bukan json",
            status="submitted",
        )
        db.add(item)
        db.commit()
        request_id = item.id
    try:
        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            detail = admin.get(f"/admin/usulan/{request_id}")
            assert detail.status_code == 200
            assert "{bukan json" in detail.text
            assert "bukan JSON yang valid" in detail.text
    finally:
        with SessionLocal() as db:
            item = db.get(models.ChangeRequest, request_id)
            if item is not None:
                db.delete(item)
                db.commit()


def test_admin_change_decision_validates_note_action_and_kind():
    old = datetime(2000, 1, 1, tzinfo=UTC)
    request_ids: list[str] = []
    with SessionLocal() as db:
        petugas = db.scalar(select(models.User).where(models.User.email == "petugas@example.com"))
        for kind in ("spot_update", "spot_update", "spot_update", "belum_didukung"):
            item = models.ChangeRequest(
                submitter_id=petugas.id,
                kind=kind,
                payload_json="{}",
                status="submitted",
                created_at=old,
            )
            db.add(item)
            db.flush()
            request_ids.append(item.id)
        db.commit()
    try:
        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            assert admin.get("/admin/usulan/tidak-ada").status_code == 404

            missing_note = admin.post(
                f"/admin/usulan/{request_ids[0]}/keputusan",
                data={"csrf_token": csrf(admin), "action": "reject", "review_note": "   "},
                follow_redirects=True,
            )
            assert "Catatan pemeriksaan wajib diisi" in missing_note.text

            unknown_action = admin.post(
                f"/admin/usulan/{request_ids[0]}/keputusan",
                data={"csrf_token": csrf(admin), "action": "ngawur", "review_note": "Catatan"},
                follow_redirects=False,
            )
            assert unknown_action.status_code == 400

            returned = admin.post(
                f"/admin/usulan/{request_ids[0]}/keputusan",
                data={
                    "csrf_token": csrf(admin),
                    "action": "return",
                    "review_note": "Lengkapi bukti foto.",
                },
                follow_redirects=True,
            )
            assert "dikembalikan" in returned.text

            revisited = admin.post(
                f"/admin/usulan/{request_ids[0]}/keputusan",
                data={
                    "csrf_token": csrf(admin),
                    "action": "reject",
                    "review_note": "Sudah diproses.",
                },
                follow_redirects=False,
            )
            assert revisited.status_code == 404

            rejected = admin.post(
                f"/admin/usulan/{request_ids[1]}/keputusan",
                data={
                    "csrf_token": csrf(admin),
                    "action": "reject",
                    "review_note": "Data tidak valid.",
                },
                follow_redirects=True,
            )
            assert "ditolak" in rejected.text

            missing_kind = admin.post(
                f"/admin/usulan/{request_ids[2]}/keputusan",
                data={"csrf_token": csrf(admin), "action": "approve", "change_kind": "ngawur"},
                follow_redirects=True,
            )
            assert "belum dapat diterapkan" in missing_kind.text

            unsupported = admin.post(
                f"/admin/usulan/{request_ids[3]}/keputusan",
                data={"csrf_token": csrf(admin), "action": "approve", "review_note": "Coba"},
                follow_redirects=True,
            )
            assert "belum dapat diterapkan" in unsupported.text

            missing_decision = admin.post(
                "/admin/usulan/tidak-ada/keputusan",
                data={"csrf_token": csrf(admin), "action": "approve"},
                follow_redirects=False,
            )
            assert missing_decision.status_code == 404

        with SessionLocal() as db:
            assert db.get(models.ChangeRequest, request_ids[0]).status == "returned"
            assert db.get(models.ChangeRequest, request_ids[1]).status == "rejected"
            for request_id in request_ids[2:]:
                assert db.get(models.ChangeRequest, request_id).status == "submitted"
    finally:
        _delete_admin_queue_rows(request_ids, [])
        with SessionLocal() as db:
            for log in db.scalars(
                select(models.AuditLog).where(models.AuditLog.entity_id.in_(request_ids))
            ).all():
                db.delete(log)
            db.commit()


def test_admin_rating_decision_validates_note_action_and_supersedes():
    placement_id = placement_id_by_spot("area-tunggu-utara")
    area_id = body_area_id("punggung")
    rating_ids: list[str] = []
    subject_ids: list[str] = []
    try:
        with SessionLocal() as db:
            subject_a = models.AnonymousSubject(token_hash="admin-rating-reject-subject")
            subject_b = models.AnonymousSubject(token_hash="admin-rating-supersede-subject")
            db.add_all([subject_a, subject_b])
            db.flush()
            rating_a = models.Rating(placement_id=placement_id, anonymous_subject_id=subject_a.id)
            rating_b = models.Rating(placement_id=placement_id, anonymous_subject_id=subject_b.id)
            db.add_all([rating_a, rating_b])
            db.flush()
            version_a = models.RatingVersion(
                rating_id=rating_a.id,
                version_no=1,
                usage_date=date(2026, 11, 1),
                status="pending",
            )
            old_version = models.RatingVersion(
                rating_id=rating_b.id,
                version_no=1,
                usage_date=date(2026, 11, 1),
                status="approved",
            )
            new_version = models.RatingVersion(
                rating_id=rating_b.id,
                version_no=2,
                usage_date=date(2026, 11, 2),
                status="pending",
            )
            db.add_all([version_a, old_version, new_version])
            db.flush()
            for version in (version_a, old_version, new_version):
                db.add(
                    models.RatingAreaScore(
                        rating_version_id=version.id, body_area_id=area_id, stars=5
                    )
                )
            rating_a.pending_version_id = version_a.id
            rating_b.active_version_id = old_version.id
            rating_b.pending_version_id = new_version.id
            db.commit()
            version_a_id, old_version_id, new_version_id = (
                version_a.id,
                old_version.id,
                new_version.id,
            )
            rating_a_id, rating_b_id = rating_a.id, rating_b.id
            rating_ids = [rating_a_id, rating_b_id]
            subject_ids = [subject_a.id, subject_b.id]

        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            assert admin.get(
                "/admin/rating/tidak-ada/keputusan", follow_redirects=False
            ).status_code in {
                404,
                405,
            }
            missing = admin.post(
                "/admin/rating/tidak-ada/keputusan",
                data={"csrf_token": csrf(admin), "action": "approve"},
                follow_redirects=False,
            )
            assert missing.status_code == 404

            unknown_action = admin.post(
                f"/admin/rating/{version_a_id}/keputusan",
                data={"csrf_token": csrf(admin), "action": "ngawur"},
                follow_redirects=False,
            )
            assert unknown_action.status_code == 400

            missing_note = admin.post(
                f"/admin/rating/{version_a_id}/keputusan",
                data={"csrf_token": csrf(admin), "action": "reject", "review_note": "  "},
                follow_redirects=True,
            )
            assert "Catatan pemeriksaan wajib diisi bila rating ditolak" in missing_note.text

            rejected = admin.post(
                f"/admin/rating/{version_a_id}/keputusan",
                data={
                    "csrf_token": csrf(admin),
                    "action": "reject",
                    "review_note": "Skor tidak konsisten.",
                },
                follow_redirects=True,
            )
            assert "Rating ditolak dan tidak dihitung" in rejected.text

            revisited = admin.post(
                f"/admin/rating/{version_a_id}/keputusan",
                data={"csrf_token": csrf(admin), "action": "approve", "review_note": "Ulang."},
                follow_redirects=False,
            )
            assert revisited.status_code == 404

            approved = admin.post(
                f"/admin/rating/{new_version_id}/keputusan",
                data={"csrf_token": csrf(admin), "action": "approve", "review_note": "Lolos."},
                follow_redirects=True,
            )
            assert "mulai dihitung" in approved.text

        with SessionLocal() as db:
            assert db.get(models.RatingVersion, version_a_id).status == "rejected"
            assert db.get(models.RatingVersion, old_version_id).status == "superseded"
            new_version = db.get(models.RatingVersion, new_version_id)
            assert new_version.status == "approved"
            rating_a = db.get(models.Rating, rating_a_id)
            assert rating_a.pending_version_id is None
            rating_b = db.get(models.Rating, rating_b_id)
            assert rating_b.active_version_id == new_version_id
            assert rating_b.pending_version_id is None
    finally:
        with SessionLocal() as db:
            for rating_id in rating_ids:
                rating = db.get(models.Rating, rating_id)
                if rating:
                    db.delete(rating)
            db.flush()
            for subject_id in subject_ids:
                subject = db.get(models.AnonymousSubject, subject_id)
                if subject:
                    db.delete(subject)
            db.commit()


def test_moderation_claim_only_transitions_a_pending_row_once():
    from app.routes.admin import _claim_pending

    old = datetime(2000, 1, 1, tzinfo=UTC)
    request_id = None
    try:
        with SessionLocal() as db:
            petugas = db.scalar(
                select(models.User).where(models.User.email == "petugas@example.com")
            )
            item = models.ChangeRequest(
                submitter_id=petugas.id,
                kind="spot_update",
                payload_json="{}",
                status="submitted",
                created_at=old,
            )
            db.add(item)
            db.flush()
            request_id = item.id
            assert _claim_pending(db, models.ChangeRequest, request_id, "submitted", "processing")
            assert not _claim_pending(
                db, models.ChangeRequest, request_id, "submitted", "processing"
            )
            db.commit()
    finally:
        with SessionLocal() as db:
            item = db.get(models.ChangeRequest, request_id)
            if item is not None:
                db.delete(item)
                db.commit()


def test_moderation_decisions_return_404_when_atomic_claim_fails(monkeypatch):
    from app.routes import admin as admin_routes

    old = datetime(2000, 1, 1, tzinfo=UTC)
    placement_id = placement_id_by_spot("area-tunggu-utara")
    request_id = None
    version_id = None
    try:
        with SessionLocal() as db:
            petugas = db.scalar(
                select(models.User).where(models.User.email == "petugas@example.com")
            )
            item = models.ChangeRequest(
                submitter_id=petugas.id,
                kind="spot_update",
                payload_json="{}",
                status="submitted",
                created_at=old,
            )
            subject = models.AnonymousSubject(token_hash="admin-race-subject")
            rating = models.Rating(placement_id=placement_id, anonymous_subject_id=subject.id)
            db.add_all([item, subject, rating])
            db.flush()
            request_id = item.id
            version = models.RatingVersion(
                rating_id=rating.id,
                version_no=1,
                usage_date=date(2026, 11, 1),
                status="pending",
            )
            db.add(version)
            db.flush()
            rating.pending_version_id = version.id
            version_id = version.id
            db.commit()

        monkeypatch.setattr(admin_routes, "_claim_pending", lambda *args, **kwargs: False)
        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            change_response = admin.post(
                f"/admin/usulan/{request_id}/keputusan",
                data={
                    "csrf_token": csrf(admin),
                    "action": "return",
                    "review_note": "Sudah diambil admin lain.",
                },
                follow_redirects=False,
            )
            assert change_response.status_code == 404
            rating_response = admin.post(
                f"/admin/rating/{version_id}/keputusan",
                data={"csrf_token": csrf(admin), "action": "approve"},
                follow_redirects=False,
            )
            assert rating_response.status_code == 404

        with SessionLocal() as db:
            assert db.get(models.ChangeRequest, request_id).status == "submitted"
            assert db.get(models.RatingVersion, version_id).status == "pending"
    finally:
        _delete_admin_queue_rows(
            [request_id] if request_id else [], [version_id] if version_id else []
        )


def test_admin_rating_decision_rolls_back_when_processing_raises(monkeypatch):
    placement_id = placement_id_by_spot("area-tunggu-utara")
    version_id = None
    try:
        with SessionLocal() as db:
            subject = models.AnonymousSubject(token_hash="admin-rating-rollback-subject")
            rating = models.Rating(placement_id=placement_id, anonymous_subject_id=subject.id)
            db.add_all([subject, rating])
            db.flush()
            version = models.RatingVersion(
                rating_id=rating.id,
                version_no=1,
                usage_date=date(2026, 11, 1),
                status="pending",
            )
            db.add(version)
            db.flush()
            rating.pending_version_id = version.id
            version_id = version.id
            db.commit()

        def failing_audit(*args, **kwargs):
            raise RuntimeError("audit failure")

        monkeypatch.setattr(services, "audit", failing_audit)
        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            with pytest.raises(RuntimeError, match="audit failure"):
                admin.post(
                    f"/admin/rating/{version_id}/keputusan",
                    data={
                        "csrf_token": csrf(admin),
                        "action": "approve",
                        "review_note": "Lolos.",
                    },
                    follow_redirects=True,
                )

        with SessionLocal() as db:
            version = db.get(models.RatingVersion, version_id)
            assert version.status == "pending"
            assert version.reviewed_by_id is None
            rating = db.get(models.Rating, version.rating_id)
            assert rating.pending_version_id == version_id
            assert rating.active_version_id is None
    finally:
        _delete_admin_queue_rows([], [version_id] if version_id else [])


def test_admin_rating_decision_reports_validation_failure_and_rolls_back(monkeypatch):
    placement_id = placement_id_by_spot("area-tunggu-utara")
    version_id = None
    try:
        with SessionLocal() as db:
            subject = models.AnonymousSubject(token_hash="admin-rating-invalid-subject")
            rating = models.Rating(placement_id=placement_id, anonymous_subject_id=subject.id)
            db.add_all([subject, rating])
            db.flush()
            version = models.RatingVersion(
                rating_id=rating.id,
                version_no=1,
                usage_date=date(2026, 11, 1),
                status="pending",
            )
            db.add(version)
            db.flush()
            rating.pending_version_id = version.id
            version_id = version.id
            db.commit()

        def failing_audit(*args, **kwargs):
            raise ValueError("invalid rating payload")

        monkeypatch.setattr(services, "audit", failing_audit)
        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            response = admin.post(
                f"/admin/rating/{version_id}/keputusan",
                data={
                    "csrf_token": csrf(admin),
                    "action": "approve",
                    "review_note": "Lolos.",
                },
                follow_redirects=True,
            )
            assert "belum dapat diproses" in response.text

        with SessionLocal() as db:
            version = db.get(models.RatingVersion, version_id)
            assert version.status == "pending"
            assert version.reviewed_by_id is None
            rating = db.get(models.Rating, version.rating_id)
            assert rating.pending_version_id == version_id
            assert rating.active_version_id is None
    finally:
        _delete_admin_queue_rows([], [version_id] if version_id else [])


def test_admin_change_decision_rolls_back_and_propagates_unexpected_errors(monkeypatch):
    info = _create_spot_with_placement("rollback-usulan")
    try:
        with SessionLocal() as db:
            petugas = db.scalar(
                select(models.User).where(models.User.email == "petugas@example.com")
            )
            change = models.ChangeRequest(
                submitter_id=petugas.id,
                kind="placement_close",
                target_spot_id=info["spot_id"],
                payload_json=json.dumps(
                    {
                        "placement_id": info["placement_id"],
                        "action": "close",
                        "effective_to": "2026-11-20",
                    }
                ),
                status="submitted",
            )
            db.add(change)
            db.commit()
            change_id = change.id

        def failing_apply(*args, **kwargs):
            raise RuntimeError("apply failure")

        monkeypatch.setattr(services, "apply_placement_change", failing_apply)
        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            with pytest.raises(RuntimeError, match="apply failure"):
                admin.post(
                    f"/admin/usulan/{change_id}/keputusan",
                    data={
                        "csrf_token": csrf(admin),
                        "action": "approve",
                        "review_note": "Coba setujui.",
                    },
                    follow_redirects=True,
                )

        with SessionLocal() as db:
            item = db.get(models.ChangeRequest, change_id)
            assert item.status == "submitted"
            assert item.reviewer_id is None
            assert db.get(models.Placement, info["placement_id"]).effective_to is None
    finally:
        _delete_test_spot(info["spot_id"])


def test_admin_venue_edit_validates_fields_and_handles_missing_venue():
    with SessionLocal() as db:
        venue = db.scalar(select(models.Venue).where(models.Venue.slug == "mall-demo-selatan"))
        venue_id = venue.id
        original = (
            venue.name,
            venue.category,
            venue.address,
            venue.admin_city,
            venue.latitude,
            venue.longitude,
        )
    with TestClient(app) as admin:
        login(admin, "admin@example.com", "Admin123!")
        assert admin.get("/admin/venue/tidak-ada/edit").status_code == 404
        missing_save = admin.post(
            "/admin/venue/tidak-ada/edit",
            data={"csrf_token": csrf(admin), "name": "X"},
            follow_redirects=False,
        )
        assert missing_save.status_code == 404

        base = {
            "csrf_token": csrf(admin),
            "name": "Nama Baru",
            "category": "mall",
            "admin_city": "Jakarta Pusat",
            "address": "Jl. Uji 1",
            "latitude": "-6.2",
            "longitude": "106.8",
        }
        empty_name = admin.post(
            f"/admin/venue/{venue_id}/edit",
            data={**base, "name": "  "},
            follow_redirects=True,
        )
        assert "wajib diisi" in empty_name.text
        bad_category = admin.post(
            f"/admin/venue/{venue_id}/edit",
            data={**base, "category": "kategori-aneh"},
            follow_redirects=True,
        )
        assert "Kategori tidak dikenali" in bad_category.text
        bad_city = admin.post(
            f"/admin/venue/{venue_id}/edit",
            data={**base, "admin_city": "Bandung"},
            follow_redirects=True,
        )
        assert "Kota tidak dikenali" in bad_city.text
        bad_coords = admin.post(
            f"/admin/venue/{venue_id}/edit",
            data={**base, "latitude": "utara"},
            follow_redirects=True,
        )
        assert "harus berupa angka" in bad_coords.text
        out_of_range = admin.post(
            f"/admin/venue/{venue_id}/edit",
            data={**base, "latitude": "-7.5"},
            follow_redirects=True,
        )
        assert "di luar rentang Jakarta" in out_of_range.text
        too_long = admin.post(
            f"/admin/venue/{venue_id}/edit",
            data={**base, "name": "N" * 201},
            follow_redirects=True,
        )
        assert "Kolom name maksimal 200 karakter" in too_long.text

    with SessionLocal() as db:
        venue = db.get(models.Venue, venue_id)
        assert (
            venue.name,
            venue.category,
            venue.address,
            venue.admin_city,
            venue.latitude,
            venue.longitude,
        ) == original


def test_admin_type_save_validates_status_and_handles_missing_type():
    with SessionLocal() as db:
        brand = models.Brand(name="Merk Uji Tipe Admin", slug="merk-uji-tipe-admin")
        chair_type = models.ChairType(brand=brand, name="Tipe Uji Admin", slug="tipe-uji-admin")
        db.add_all([brand, chair_type])
        db.flush()
        area = db.scalar(select(models.BodyArea).where(models.BodyArea.code == "punggung"))
        mapping = models.ChairTypeBodyArea(
            chair_type_id=chair_type.id,
            body_area_id=area.id,
            support_status="belum_dikonfirmasi",
        )
        db.add(mapping)
        db.commit()
        chair_type_id = chair_type.id
        brand_id = brand.id
        mapping_id = mapping.id
    try:
        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            assert admin.get("/admin/master-tipe/tidak-ada").status_code == 404
            missing_save = admin.post(
                "/admin/master-tipe/tidak-ada",
                data={"csrf_token": csrf(admin)},
                follow_redirects=False,
            )
            assert missing_save.status_code == 404

            invalid = admin.post(
                f"/admin/master-tipe/{chair_type_id}",
                data={"csrf_token": csrf(admin), f"status_{mapping_id}": "mungkin"},
                follow_redirects=False,
            )
            assert invalid.status_code == 400
            with SessionLocal() as db:
                assert db.get(models.ChairTypeBodyArea, mapping_id).support_status == (
                    "belum_dikonfirmasi"
                )

            saved = admin.post(
                f"/admin/master-tipe/{chair_type_id}",
                data={
                    "csrf_token": csrf(admin),
                    f"status_{mapping_id}": "didukung",
                    f"mechanism_{mapping_id}": "roller",
                    f"source_{mapping_id}": "Brosur resmi",
                },
                follow_redirects=True,
            )
            assert "Peta fitur tipe kursi diperbarui" in saved.text

        with SessionLocal() as db:
            mapping = db.get(models.ChairTypeBodyArea, mapping_id)
            assert mapping.support_status == "didukung"
            assert mapping.mechanism == "roller"
            assert mapping.source_note == "Brosur resmi"
            assert mapping.confirmed_at == date.today()
    finally:
        with SessionLocal() as db:
            mapping = db.get(models.ChairTypeBodyArea, mapping_id)
            if mapping:
                db.delete(mapping)
            chair_type = db.get(models.ChairType, chair_type_id)
            if chair_type:
                db.delete(chair_type)
            brand = db.get(models.Brand, brand_id)
            if brand:
                db.delete(brand)
            for log in db.scalars(
                select(models.AuditLog).where(models.AuditLog.entity_id == chair_type_id)
            ).all():
                db.delete(log)
            db.commit()


def test_admin_type_save_rejects_invalid_mechanism_and_oversized_text():
    with SessionLocal() as db:
        brand = models.Brand(name="Merk Uji Mekanisme", slug="merk-uji-mekanisme")
        chair_type = models.ChairType(
            brand=brand, name="Tipe Uji Mekanisme", slug="tipe-uji-mekanisme"
        )
        db.add_all([brand, chair_type])
        db.flush()
        areas = {
            area.code: area
            for area in db.scalars(
                select(models.BodyArea).where(models.BodyArea.code.in_(["punggung", "leher_bahu"]))
            ).all()
        }
        first = models.ChairTypeBodyArea(
            chair_type_id=chair_type.id,
            body_area_id=areas["punggung"].id,
            support_status="belum_dikonfirmasi",
        )
        second = models.ChairTypeBodyArea(
            chair_type_id=chair_type.id,
            body_area_id=areas["leher_bahu"].id,
            support_status="belum_dikonfirmasi",
        )
        db.add_all([first, second])
        db.commit()
        chair_type_id = chair_type.id
        brand_id = brand.id
        first_id, second_id = first.id, second.id

    def assert_untouched():
        with SessionLocal() as db:
            for mapping_id in (first_id, second_id):
                mapping = db.get(models.ChairTypeBodyArea, mapping_id)
                assert mapping.support_status == "belum_dikonfirmasi"
                assert mapping.mechanism is None
                assert mapping.source_note is None

    try:
        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            unknown = admin.post(
                f"/admin/master-tipe/{chair_type_id}",
                data={
                    "csrf_token": csrf(admin),
                    f"status_{first_id}": "didukung",
                    f"mechanism_{first_id}": "rol",
                    f"source_{first_id}": "Brosur resmi",
                },
                follow_redirects=False,
            )
            assert unknown.status_code == 400
            assert "Mekanisme area tidak valid" in unknown.text
            assert_untouched()

            long_mechanism = admin.post(
                f"/admin/master-tipe/{chair_type_id}",
                data={
                    "csrf_token": csrf(admin),
                    f"status_{first_id}": "didukung",
                    f"mechanism_{first_id}": "m" * 51,
                },
                follow_redirects=False,
            )
            assert long_mechanism.status_code == 400
            assert "Kolom mechanism maksimal 50 karakter" in long_mechanism.text
            assert_untouched()

            long_source = admin.post(
                f"/admin/master-tipe/{chair_type_id}",
                data={
                    "csrf_token": csrf(admin),
                    f"status_{first_id}": "didukung",
                    f"mechanism_{first_id}": "roller",
                    f"source_{first_id}": "s" * 301,
                },
                follow_redirects=False,
            )
            assert long_source.status_code == 400
            assert "Kolom source_note maksimal 300 karakter" in long_source.text
            assert_untouched()

            atomic = admin.post(
                f"/admin/master-tipe/{chair_type_id}",
                data={
                    "csrf_token": csrf(admin),
                    f"status_{first_id}": "didukung",
                    f"mechanism_{first_id}": "roller",
                    f"source_{first_id}": "s" * 300,
                    f"status_{second_id}": "didukung",
                    f"mechanism_{second_id}": "tidak-dikenal",
                },
                follow_redirects=False,
            )
            assert atomic.status_code == 400
            assert_untouched()

            saved = admin.post(
                f"/admin/master-tipe/{chair_type_id}",
                data={
                    "csrf_token": csrf(admin),
                    f"status_{first_id}": "didukung",
                    f"mechanism_{first_id}": "roller",
                    f"source_{first_id}": "s" * 300,
                    f"status_{second_id}": "tidak_didukung",
                    f"mechanism_{second_id}": "kantung_udara",
                    f"source_{second_id}": "Brosur",
                },
                follow_redirects=True,
            )
            assert "Peta fitur tipe kursi diperbarui" in saved.text

        with SessionLocal() as db:
            first = db.get(models.ChairTypeBodyArea, first_id)
            assert first.mechanism == "roller"
            assert first.source_note == "s" * 300
            second = db.get(models.ChairTypeBodyArea, second_id)
            assert second.support_status == "tidak_didukung"
            assert second.mechanism == "kantung_udara"
            assert second.source_note == "Brosur"
    finally:
        with SessionLocal() as db:
            for mapping_id in (first_id, second_id):
                mapping = db.get(models.ChairTypeBodyArea, mapping_id)
                if mapping:
                    db.delete(mapping)
            chair_type = db.get(models.ChairType, chair_type_id)
            if chair_type:
                db.delete(chair_type)
            brand = db.get(models.Brand, brand_id)
            if brand:
                db.delete(brand)
            for log in db.scalars(
                select(models.AuditLog).where(models.AuditLog.entity_id == chair_type_id)
            ).all():
                db.delete(log)
            db.commit()


def test_admin_review_note_length_is_bounded():
    old = datetime(2000, 1, 1, tzinfo=UTC)
    placement_id = placement_id_by_spot("area-tunggu-utara")
    request_id = None
    version_id = None
    try:
        with SessionLocal() as db:
            petugas = db.scalar(
                select(models.User).where(models.User.email == "petugas@example.com")
            )
            item = models.ChangeRequest(
                submitter_id=petugas.id,
                kind="spot_update",
                payload_json="{}",
                status="submitted",
                created_at=old,
            )
            subject = models.AnonymousSubject(token_hash="admin-note-limit-subject")
            rating = models.Rating(placement_id=placement_id, anonymous_subject_id=subject.id)
            db.add_all([item, subject, rating])
            db.flush()
            version = models.RatingVersion(
                rating_id=rating.id,
                version_no=1,
                usage_date=date(2026, 11, 1),
                status="pending",
            )
            db.add(version)
            db.flush()
            rating.pending_version_id = version.id
            db.commit()
            request_id, version_id = item.id, version.id

        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            too_long_change = admin.post(
                f"/admin/usulan/{request_id}/keputusan",
                data={
                    "csrf_token": csrf(admin),
                    "action": "approve",
                    "review_note": "n" * 2001,
                },
                follow_redirects=True,
            )
            assert "Catatan pemeriksaan maksimal 2000 karakter" in too_long_change.text
            with SessionLocal() as db:
                item = db.get(models.ChangeRequest, request_id)
                assert item.status == "submitted"
                assert item.review_note is None

            too_long_rating = admin.post(
                f"/admin/rating/{version_id}/keputusan",
                data={
                    "csrf_token": csrf(admin),
                    "action": "approve",
                    "review_note": "n" * 2001,
                },
                follow_redirects=True,
            )
            assert "Catatan pemeriksaan maksimal 2000 karakter" in too_long_rating.text
            with SessionLocal() as db:
                version = db.get(models.RatingVersion, version_id)
                assert version.status == "pending"
                assert version.review_note is None

            returned = admin.post(
                f"/admin/usulan/{request_id}/keputusan",
                data={
                    "csrf_token": csrf(admin),
                    "action": "return",
                    "review_note": "n" * 2000,
                },
                follow_redirects=True,
            )
            assert "dikembalikan" in returned.text

            approved = admin.post(
                f"/admin/rating/{version_id}/keputusan",
                data={
                    "csrf_token": csrf(admin),
                    "action": "approve",
                    "review_note": "n" * 2000,
                },
                follow_redirects=True,
            )
            assert "mulai dihitung" in approved.text

        with SessionLocal() as db:
            assert len(db.get(models.ChangeRequest, request_id).review_note) == 2000
            assert len(db.get(models.RatingVersion, version_id).review_note) == 2000
    finally:
        _delete_admin_queue_rows(
            [request_id] if request_id else [], [version_id] if version_id else []
        )


def test_internal_routes_require_staff_and_validate_proposal_inputs():
    with SessionLocal() as db:
        spot_id = db.scalar(select(models.Spot.id).where(models.Spot.slug == "area-tunggu-utara"))
        chair_type = db.scalar(
            select(models.ChairType).where(models.ChairType.name == "Tipe Punggung Satu")
        )
        other_brand = db.scalar(
            select(models.Brand).where(models.Brand.name == "Merk Nusantara (Contoh)")
        )
        chair_type_id = chair_type.id
        other_brand_id = other_brand.id

    with TestClient(app) as anonymous:
        for path in (
            "/internal",
            "/internal/usulan-baru",
            f"/internal/titik/{spot_id}/usulkan",
            "/internal/penempatan/tidak-ada/usulkan",
        ):
            assert anonymous.get(path, follow_redirects=False).status_code == 303
        for path in (
            "/internal/usulan-baru",
            f"/internal/titik/{spot_id}/usulkan",
            "/internal/penempatan/tidak-ada/usulkan",
        ):
            assert anonymous.post(path, follow_redirects=False).status_code == 303

    with TestClient(app) as regular:
        login(regular, "user@example.com", "User123!")
        assert regular.get("/internal", follow_redirects=False).status_code == 303
        assert regular.post("/internal/usulan-baru", follow_redirects=False).status_code == 303

    info = _create_spot_with_placement("validasi-internal")
    try:
        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            petugas.get("/internal/usulan-baru")
            token = csrf(petugas)
            base = {
                "csrf_token": token,
                "existing_venue_id": "",
                "venue_name": "Venue Uji Validasi",
                "venue_category": "lainnya",
                "address": "Jl. Uji Validasi",
                "admin_city": "Jakarta Pusat",
                "latitude": "-6.1900",
                "longitude": "106.8300",
                "spot_name": "Titik Uji Validasi",
                "floor": "1",
                "zone_landmark": "Dekat loket validasi",
                "existence_status": "ada",
            }
            cases = [
                ({"spot_name": ""}, "wajib diisi"),
                ({"venue_name": ""}, "Pilih venue lama atau isi venue baru"),
                (
                    {"existing_venue_id": "venue-tidak-ada"},
                    "Venue lama yang dipilih tidak ditemukan",
                ),
                ({"venue_category": "kategori-asing"}, "Kategori venue tidak dikenali"),
                ({"brand_id": "brand-tidak-ada"}, "Brand yang dipilih tidak ditemukan"),
                (
                    {"chair_type_id": "tipe-tidak-ada"},
                    "Tipe kursi yang dipilih tidak ditemukan",
                ),
                (
                    {"brand_id": other_brand_id, "chair_type_id": chair_type_id},
                    "Tipe kursi tidak sesuai dengan brand yang dipilih",
                ),
                ({"address": ""}, "Venue baru wajib mempunyai alamat"),
                ({"latitude": "bukan-angka"}, "Lintang dan bujur harus berupa angka"),
                ({"latitude": "-1.0"}, "di luar rentang Jakarta"),
                ({"quantity": "-1"}, "Kolom quantity harus berupa bilangan bulat"),
                ({"price_idr": "12.5"}, "Kolom price_idr harus berupa bilangan bulat"),
                (
                    {"quantity": "2147483648"},
                    "Kolom quantity harus berupa bilangan bulat",
                ),
                (
                    {"price_idr": "9999999999"},
                    "Kolom price_idr harus berupa bilangan bulat",
                ),
                (
                    {"duration_minutes": "2147483648"},
                    "Kolom duration_minutes harus berupa bilangan bulat",
                ),
                ({"existence_status": "hilang"}, "Status keberadaan tidak dikenali"),
                ({"photo_intended_use": "sembarang"}, "Tujuan foto tidak dikenali"),
            ]
            for overrides, message in cases:
                response = petugas.post("/internal/usulan-baru", data={**base, **overrides})
                assert response.status_code == 400, overrides
                assert message in response.text, overrides

            assert petugas.get("/internal/titik/tidak-ada/usulkan").status_code == 404
            assert (
                petugas.post(
                    "/internal/titik/tidak-ada/usulkan", data={"csrf_token": token}
                ).status_code
                == 404
            )
            bad_existence = petugas.post(
                f"/internal/titik/{spot_id}/usulkan",
                data={"csrf_token": token, "existence_status": "hilang"},
            )
            assert bad_existence.status_code == 400
            assert "Status keberadaan tidak dikenali" in bad_existence.text

            placement_url = f"/internal/penempatan/{info['placement_id']}/usulkan"
            assert petugas.get(placement_url).status_code == 200
            assert (
                petugas.post(
                    "/internal/penempatan/tidak-ada/usulkan", data={"csrf_token": token}
                ).status_code
                == 404
            )
            negative_quantity = petugas.post(
                placement_url,
                data={
                    "csrf_token": token,
                    "action": "replace",
                    "effective_to": "2026-11-20",
                    "quantity": "-2",
                },
            )
            assert negative_quantity.status_code == 400
            assert "Kolom quantity harus berupa bilangan bulat" in negative_quantity.text
            oversized_price = petugas.post(
                placement_url,
                data={
                    "csrf_token": token,
                    "action": "replace",
                    "effective_to": "2026-11-20",
                    "price_idr": "2147483648",
                },
            )
            assert oversized_price.status_code == 400
            assert "Kolom price_idr harus berupa bilangan bulat" in oversized_price.text

            for overrides, message in (
                ({"brand_id": "brand-tidak-ada"}, "Brand yang dipilih tidak ditemukan"),
                (
                    {"chair_type_id": "tipe-tidak-ada"},
                    "Tipe kursi yang dipilih tidak ditemukan",
                ),
                (
                    {"brand_id": other_brand_id, "chair_type_id": chair_type_id},
                    "Tipe kursi tidak sesuai dengan brand yang dipilih",
                ),
            ):
                response = petugas.post(
                    placement_url,
                    data={
                        "csrf_token": token,
                        "action": "replace",
                        "effective_to": "2026-11-20",
                        **overrides,
                    },
                )
                assert response.status_code == 400, overrides
                assert message in response.text, overrides
    finally:
        _delete_test_spot(info["spot_id"])


def test_proposal_routes_reject_oversized_text_fields():
    with SessionLocal() as db:
        venue_id = db.scalar(
            select(models.Venue.id).where(models.Venue.slug == "mall-demo-selatan")
        )
        spot_id = db.scalar(select(models.Spot.id).where(models.Spot.slug == "area-tunggu-utara"))
    info = _create_spot_with_placement("teks-panjang")
    try:
        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            petugas.get("/internal/usulan-baru")
            token = csrf(petugas)
            base = {
                "csrf_token": token,
                "existing_venue_id": venue_id,
                "venue_name": "",
                "spot_name": "Titik uji teks",
                "floor": "1",
                "zone_landmark": "Dekat uji teks",
                "existence_status": "ada",
            }
            for overrides, message in (
                ({"spot_name": "x" * 201}, "Kolom name maksimal 200 karakter"),
                ({"venue_name": "x" * 201}, "Kolom name maksimal 200 karakter"),
                ({"floor": "x" * 51}, "Kolom floor maksimal 50 karakter"),
                ({"source_title": "x" * 301}, "Kolom source_title maksimal 300 karakter"),
                ({"photo_caption": "x" * 301}, "Kolom caption maksimal 300 karakter"),
                (
                    {"walking_directions": "x" * 1001},
                    "Kolom walking_directions maksimal 1000 karakter",
                ),
                (
                    {"research_notes": "x" * 2001},
                    "Kolom research_notes maksimal 2000 karakter",
                ),
            ):
                response = petugas.post("/internal/usulan-baru", data={**base, **overrides})
                assert response.status_code == 400, overrides
                assert message in response.text, overrides

            for overrides, message in (
                ({"zone_landmark": "x" * 301}, "Kolom zone_landmark maksimal 300 karakter"),
                (
                    {"walking_directions": "x" * 1001},
                    "Kolom walking_directions maksimal 1000 karakter",
                ),
                ({"notes": "x" * 2001}, "Kolom notes maksimal 2000 karakter"),
            ):
                response = petugas.post(
                    f"/internal/titik/{spot_id}/usulkan",
                    data={"csrf_token": token, "existence_status": "ada", **overrides},
                )
                assert response.status_code == 400, overrides
                assert message in response.text, overrides

            for overrides, message in (
                (
                    {"operator_name": "x" * 151},
                    "Kolom operator_name maksimal 150 karakter",
                ),
                ({"notes": "x" * 2001}, "Kolom notes maksimal 2000 karakter"),
            ):
                response = petugas.post(
                    f"/internal/penempatan/{info['placement_id']}/usulkan",
                    data={
                        "csrf_token": token,
                        "action": "replace",
                        "effective_to": date.today().isoformat(),
                        **overrides,
                    },
                )
                assert response.status_code == 400, overrides
                assert message in response.text, overrides
    finally:
        _delete_test_spot(info["spot_id"])


def test_proposal_and_venue_forms_include_field_maxlengths():
    with SessionLocal() as db:
        venue = db.scalar(select(models.Venue).where(models.Venue.slug == "mall-demo-selatan"))
        spot_id = db.scalar(select(models.Spot.id).where(models.Spot.slug == "area-tunggu-utara"))
        venue_id = venue.id
    info = _create_spot_with_placement("batas-form")
    try:
        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            pages = {
                "/internal/usulan-baru": [
                    ("spot_name", 200),
                    ("walking_directions", 1000),
                    ("research_notes", 2000),
                    ("photo_caption", 300),
                    ("source_url", 600),
                ],
                f"/internal/titik/{spot_id}/usulkan": [
                    ("floor", 50),
                    ("walking_directions", 1000),
                    ("notes", 2000),
                    ("source_url", 600),
                    ("photo_caption", 300),
                    ("photo_license_note", 400),
                ],
                f"/internal/penempatan/{info['placement_id']}/usulkan": [
                    ("notes", 2000),
                    ("operator_name", 150),
                ],
            }
            for path, fields in pages.items():
                html = petugas.get(path).text
                for field_name, max_length in fields:
                    assert re.search(rf'name="{field_name}"[^>]*maxlength="{max_length}"', html), (
                        path,
                        field_name,
                    )

        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            html = admin.get(f"/admin/venue/{venue_id}/edit").text
            for field_name, max_length in (("name", 200), ("address", 400), ("opening_hours", 300)):
                assert re.search(rf'name="{field_name}"[^>]*maxlength="{max_length}"', html), (
                    field_name
                )
    finally:
        _delete_test_spot(info["spot_id"])


def test_pending_rating_correction_updates_in_place_and_blocks_second_correction():
    info = _create_spot_with_placement("koreksi-pending")
    placement_id = info["placement_id"]
    area_id = body_area_id("punggung")
    try:
        with TestClient(app) as user:
            login(user, "user@example.com", "User123!")
            user.get(f"/nilai/{placement_id}")
            submitted = user.post(
                f"/nilai/{placement_id}",
                data={
                    "csrf_token": csrf(user),
                    "usage_date": "2026-11-02",
                    f"score_{area_id}": "2",
                },
                follow_redirects=True,
            )
            assert "menunggu pemeriksaan admin" in submitted.text
            rating_id = re.search(r"/ratings/([^/]+)/koreksi", submitted.text).group(1)

            updated = user.post(
                f"/ratings/{rating_id}/koreksi",
                data={
                    "csrf_token": csrf(user),
                    "usage_date": "2026-11-03",
                    f"score_{area_id}": "4",
                },
                follow_redirects=True,
            )
            assert "masih menunggu pemeriksaan telah diperbarui" in updated.text

        with SessionLocal() as db:
            rating = db.get(models.Rating, rating_id)
            versions = list(rating.versions)
            assert len(versions) == 1
            assert versions[0].version_no == 1
            assert versions[0].usage_date == date(2026, 11, 3)
            assert [(s.body_area_id, s.stars) for s in versions[0].scores] == [(area_id, 4)]
            version_id = versions[0].id

        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            approved = admin.post(
                f"/admin/rating/{version_id}/keputusan",
                data={"csrf_token": csrf(admin), "action": "approve", "review_note": "Lolos uji"},
                follow_redirects=True,
            )
            assert "mulai dihitung" in approved.text

        with TestClient(app) as user:
            login(user, "user@example.com", "User123!")
            user.get(f"/nilai/{placement_id}")
            correction = user.post(
                f"/ratings/{rating_id}/koreksi",
                data={
                    "csrf_token": csrf(user),
                    "usage_date": "2026-11-04",
                    f"score_{area_id}": "5",
                },
                follow_redirects=True,
            )
            assert "Rating lama tetap dihitung" in correction.text

            blocked = user.post(
                f"/ratings/{rating_id}/koreksi",
                data={
                    "csrf_token": csrf(user),
                    "usage_date": "2026-11-05",
                    f"score_{area_id}": "3",
                },
                follow_redirects=True,
            )
            assert "Koreksi sebelumnya masih menunggu pemeriksaan" in blocked.text

            rejected_csrf = user.post(
                f"/ratings/{rating_id}/koreksi",
                data={
                    "csrf_token": "salah",
                    "usage_date": "2026-11-05",
                    f"score_{area_id}": "3",
                },
            )
            assert rejected_csrf.status_code == 403
    finally:
        _delete_test_spot(info["spot_id"])


def test_admin_endpoints_redirect_anonymous_and_non_admin():
    paths = [
        ("GET", "/admin"),
        ("GET", "/admin/usulan/tidak-ada"),
        ("POST", "/admin/usulan/tidak-ada/keputusan"),
        ("POST", "/admin/venue/tidak-ada/edit"),
        ("POST", "/admin/rating/tidak-ada/keputusan"),
        ("GET", "/admin/master-tipe"),
        ("GET", "/admin/master-tipe/tidak-ada"),
        ("POST", "/admin/master-tipe/tidak-ada"),
    ]
    with TestClient(app) as anonymous:
        for method, path in paths:
            response = anonymous.request(method, path, follow_redirects=False)
            assert response.status_code == 303, (method, path)
            assert response.headers["location"] == "/masuk", (method, path)

    with TestClient(app) as public:
        login(public, "user@example.com", "User123!")
        for method, path in paths:
            response = public.request(method, path, follow_redirects=False)
            assert response.status_code == 303, (method, path)
            assert response.headers["location"] == "/", (method, path)


def test_admin_cannot_review_own_rating():
    info = _create_spot_with_placement("admin-rating-sendiri")
    try:
        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            admin.get(f"/nilai/{info['placement_id']}")
            submitted = admin.post(
                f"/nilai/{info['placement_id']}",
                data={
                    "csrf_token": csrf(admin),
                    "usage_date": "2026-11-02",
                    f"score_{body_area_id('punggung')}": "5",
                },
                follow_redirects=True,
            )
            assert "menunggu pemeriksaan admin" in submitted.text
            with SessionLocal() as db:
                version_id = db.scalar(
                    select(models.RatingVersion.id)
                    .join(models.Rating)
                    .join(models.User, models.User.id == models.Rating.user_id)
                    .where(
                        models.Rating.placement_id == info["placement_id"],
                        models.User.email == "admin@example.com",
                        models.RatingVersion.status == "pending",
                    )
                )
            self_review = admin.post(
                f"/admin/rating/{version_id}/keputusan",
                data={"csrf_token": csrf(admin), "action": "approve"},
                follow_redirects=True,
            )
            assert "Admin tidak dapat memeriksa ratingnya sendiri" in self_review.text
            with SessionLocal() as db:
                version = db.get(models.RatingVersion, version_id)
                assert version.status == "pending"
                assert version.reviewed_by_id is None
    finally:
        _delete_test_spot(info["spot_id"])


def test_type_page_returns_not_found_for_unknown_brand_or_type():
    with TestClient(app) as client:
        missing_brand = client.get("/merk/merk-tidak-ada/tipe-tidak-ada")
        assert missing_brand.status_code == 404
        assert "Tipe kursi tidak ditemukan" in missing_brand.text

        missing_type = client.get("/merk/merk-aruna-contoh/tipe-tidak-ada")
        assert missing_type.status_code == 404
        assert "Tipe kursi tidak ditemukan" in missing_type.text


def test_register_commit_race_returns_duplicate_email(monkeypatch):
    from sqlalchemy.exc import IntegrityError

    email = "race-register@example.com"

    def fail_commit(self):
        raise IntegrityError("INSERT INTO users", {}, Exception("duplicate"))

    with TestClient(app) as client:
        client.get("/daftar")
        data = {
            "csrf_token": csrf(client),
            "name": "Pendaftar Balap",
            "email": email,
            "password": "Sandal99",
            "confirm": "Sandal99",
        }
        with monkeypatch.context() as patch:
            patch.setattr(Session, "commit", fail_commit)
            response = client.post("/daftar", data=data)
        assert response.status_code == 400
        assert "Email sudah digunakan." in response.text

    with SessionLocal() as db:
        assert db.scalar(select(models.User).where(models.User.email == email)) is None


def test_submit_rating_commit_race_returns_duplicate(monkeypatch):
    from sqlalchemy.exc import IntegrityError

    info = _create_spot_with_placement("rating-race-kirim")
    area_id = body_area_id("punggung")

    def fail_commit(self):
        raise IntegrityError("INSERT INTO ratings", {}, Exception("duplicate"))

    try:
        with TestClient(app) as anonymous:
            assert anonymous.get(f"/nilai/{info['placement_id']}").status_code == 200
            data = {
                "csrf_token": csrf(anonymous),
                "usage_date": "2026-11-02",
                f"score_{area_id}": "4",
            }
            with monkeypatch.context() as patch:
                patch.setattr(Session, "commit", fail_commit)
                response = anonymous.post(
                    f"/nilai/{info['placement_id']}", data=data, follow_redirects=True
                )
            assert response.status_code == 200
            assert "Anda sudah mempunyai rating" in response.text

        with SessionLocal() as db:
            ratings = db.scalars(
                select(models.Rating).where(models.Rating.placement_id == info["placement_id"])
            ).all()
            assert ratings == []
    finally:
        _delete_test_spot(info["spot_id"])


def test_rating_correction_commit_race_without_pending_reports_conflict(monkeypatch):
    from sqlalchemy.exc import IntegrityError

    info = _create_spot_with_placement("rating-race-koreksi")
    area_id = body_area_id("punggung")

    def fail_commit(self):
        raise IntegrityError("INSERT INTO rating_versions", {}, Exception("duplicate"))

    try:
        with SessionLocal() as db:
            user = db.scalar(select(models.User).where(models.User.email == "user@example.com"))
            rating = models.Rating(placement_id=info["placement_id"], user_id=user.id)
            db.add(rating)
            db.flush()
            version = models.RatingVersion(
                rating_id=rating.id,
                version_no=1,
                usage_date=date(2026, 11, 1),
                status="approved",
            )
            db.add(version)
            db.flush()
            db.add(
                models.RatingAreaScore(rating_version_id=version.id, body_area_id=area_id, stars=5)
            )
            rating.active_version_id = version.id
            db.commit()
            rating_id = rating.id

        with TestClient(app) as user_client:
            login(user_client, "user@example.com", "User123!")
            user_client.get(f"/nilai/{info['placement_id']}")
            data = {
                "csrf_token": csrf(user_client),
                "usage_date": "2026-11-02",
                f"score_{area_id}": "3",
            }
            with monkeypatch.context() as patch:
                patch.setattr(Session, "commit", fail_commit)
                response = user_client.post(
                    f"/ratings/{rating_id}/koreksi", data=data, follow_redirects=True
                )
            assert response.status_code == 200
            assert "Koreksi gagal disimpan karena bentrok dengan pengiriman lain" in response.text

        with SessionLocal() as db:
            versions = db.scalars(
                select(models.RatingVersion).where(models.RatingVersion.rating_id == rating_id)
            ).all()
            assert len(versions) == 1
            assert db.get(models.Rating, rating_id).pending_version_id is None
    finally:
        _delete_test_spot(info["spot_id"])


def test_effective_window_applies_to_type_page_csv_and_internal_dashboard():
    today = date.today()
    infos = {
        name: _create_spot_with_placement(f"jendela-{name}")
        for name in ("aktif", "berakhir-hari-ini", "selesai", "masa-depan")
    }
    try:
        with SessionLocal() as db:
            active = db.get(models.Placement, infos["aktif"]["placement_id"])
            active.effective_from = today
            ends_today = db.get(models.Placement, infos["berakhir-hari-ini"]["placement_id"])
            ends_today.effective_from = today
            ends_today.effective_to = today
            ended = db.get(models.Placement, infos["selesai"]["placement_id"])
            ended.effective_to = today - timedelta(days=1)
            future = db.get(models.Placement, infos["masa-depan"]["placement_id"])
            future.effective_from = today + timedelta(days=1)
            db.commit()

        with TestClient(app) as public:
            type_html = public.get("/merk/merk-aruna-contoh/tipe-punggung-satu").text
            assert infos["aktif"]["spot_name"] in type_html
            assert infos["berakhir-hari-ini"]["spot_name"] in type_html
            assert infos["selesai"]["spot_name"] not in type_html
            assert infos["masa-depan"]["spot_name"] not in type_html

        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            internal_html = petugas.get("/internal").text
            for name in ("aktif", "berakhir-hari-ini"):
                assert (
                    f'href="/internal/penempatan/{infos[name]["placement_id"]}/usulkan"'
                    in internal_html
                )
            for name in ("selesai", "masa-depan"):
                assert (
                    f'href="/internal/penempatan/{infos[name]["placement_id"]}/usulkan"'
                    not in internal_html
                )
            future_url = f"/internal/penempatan/{infos['masa-depan']['placement_id']}/usulkan"
            assert petugas.get(future_url).status_code == 404
            future_post = petugas.post(
                future_url,
                data={
                    "csrf_token": csrf(petugas),
                    "action": "close",
                    "effective_to": (today + timedelta(days=5)).isoformat(),
                },
            )
            assert future_post.status_code == 400
            assert "belum berlaku" in future_post.text

        with TestClient(app) as admin:
            login(admin, "admin@example.com", "Admin123!")
            csv_body = admin.get("/admin/export/spots.csv").content.decode("utf-8-sig")
            assert infos["aktif"]["spot_name"] in csv_body
            assert infos["berakhir-hari-ini"]["spot_name"] in csv_body
            assert infos["selesai"]["spot_name"] not in csv_body
            assert infos["masa-depan"]["spot_name"] not in csv_body
    finally:
        for info in infos.values():
            _delete_test_spot(info["spot_id"])


def test_public_photo_requires_publicly_visible_spot_and_venue():
    from app.db import UPLOAD_DIR

    info = _create_spot_with_placement("foto-visibilitas")
    storage_name = "staged-" + "d" * 32 + ".png"
    stored_path = UPLOAD_DIR / storage_name
    stored_path.write_bytes(b"photo-visibility")
    photo_id = None
    try:
        with SessionLocal() as db:
            photo = models.Photo(
                spot_id=info["spot_id"],
                storage_name=storage_name,
                intended_use="publik",
                status="approved",
            )
            db.add(photo)
            db.commit()
            photo_id = photo.id

        with TestClient(app) as public:
            assert public.get(f"/photos/{photo_id}").status_code == 200

            with SessionLocal() as db:
                spot = db.get(models.Spot, info["spot_id"])
                spot.is_published = False
                db.commit()
            assert public.get(f"/photos/{photo_id}").status_code == 403

            with SessionLocal() as db:
                spot = db.get(models.Spot, info["spot_id"])
                spot.is_published = True
                spot.venue.is_published = False
                db.commit()
            assert public.get(f"/photos/{photo_id}").status_code == 403

            with SessionLocal() as db:
                spot = db.get(models.Spot, info["spot_id"])
                spot.venue.is_published = True
                private_group = db.scalar(
                    select(models.AccessGroup).where(models.AccessGroup.code == "karyawan")
                )
                spot.access_groups = [private_group]
                db.commit()
            assert public.get(f"/photos/{photo_id}").status_code == 403

        with TestClient(app) as staff:
            login(staff, "petugas@example.com", "Petugas123!")
            assert staff.get(f"/photos/{photo_id}").status_code == 200
    finally:
        stored_path.unlink(missing_ok=True)
        if photo_id:
            with SessionLocal() as db:
                photo = db.get(models.Photo, photo_id)
                if photo is not None:
                    db.delete(photo)
                venue = db.scalar(
                    select(models.Venue).where(models.Venue.slug == info["venue_slug"])
                )
                if venue is not None:
                    venue.is_published = True
                db.commit()
        _delete_test_spot(info["spot_id"])


def test_register_flush_race_returns_duplicate_email(monkeypatch):
    from sqlalchemy.exc import IntegrityError

    email = "race-register-flush@example.com"
    original_flush = Session.flush

    def fail_user_flush(self, *args, **kwargs):
        if any(isinstance(obj, models.User) for obj in self.new):
            raise IntegrityError("INSERT INTO users", {}, Exception("duplicate"))
        return original_flush(self, *args, **kwargs)

    with TestClient(app) as client:
        client.get("/daftar")
        data = {
            "csrf_token": csrf(client),
            "name": "Pendaftar Balap Flush",
            "email": email,
            "password": "Sandal99",
            "confirm": "Sandal99",
        }
        with monkeypatch.context() as patch:
            patch.setattr(Session, "flush", fail_user_flush)
            response = client.post("/daftar", data=data)
        assert response.status_code == 400
        assert "Email sudah digunakan." in response.text

    with SessionLocal() as db:
        assert db.scalar(select(models.User).where(models.User.email == email)) is None


def test_submit_rating_flush_race_returns_duplicate(monkeypatch):
    from sqlalchemy.exc import IntegrityError

    info = _create_spot_with_placement("rating-race-flush")
    area_id = body_area_id("punggung")
    original_flush = Session.flush

    def fail_rating_flush(self, *args, **kwargs):
        if any(isinstance(obj, models.Rating) for obj in self.new):
            raise IntegrityError("INSERT INTO ratings", {}, Exception("duplicate"))
        return original_flush(self, *args, **kwargs)

    try:
        with TestClient(app) as anonymous:
            assert anonymous.get(f"/nilai/{info['placement_id']}").status_code == 200
            data = {
                "csrf_token": csrf(anonymous),
                "usage_date": "2026-11-02",
                f"score_{area_id}": "4",
            }
            with monkeypatch.context() as patch:
                patch.setattr(Session, "flush", fail_rating_flush)
                response = anonymous.post(
                    f"/nilai/{info['placement_id']}", data=data, follow_redirects=True
                )
            assert response.status_code == 200
            assert "Anda sudah mempunyai rating" in response.text

        with SessionLocal() as db:
            ratings = db.scalars(
                select(models.Rating).where(models.Rating.placement_id == info["placement_id"])
            ).all()
            assert ratings == []
    finally:
        _delete_test_spot(info["spot_id"])


def test_rating_correction_flush_race_without_pending_reports_conflict(monkeypatch):
    from sqlalchemy.exc import IntegrityError

    info = _create_spot_with_placement("rating-race-koreksi-flush")
    area_id = body_area_id("punggung")
    original_flush = Session.flush

    def fail_version_flush(self, *args, **kwargs):
        if any(isinstance(obj, models.RatingVersion) for obj in self.new):
            raise IntegrityError("INSERT INTO rating_versions", {}, Exception("duplicate"))
        return original_flush(self, *args, **kwargs)

    try:
        with SessionLocal() as db:
            user = db.scalar(select(models.User).where(models.User.email == "user@example.com"))
            rating = models.Rating(placement_id=info["placement_id"], user_id=user.id)
            db.add(rating)
            db.flush()
            version = models.RatingVersion(
                rating_id=rating.id,
                version_no=1,
                usage_date=date(2026, 11, 1),
                status="approved",
            )
            db.add(version)
            db.flush()
            db.add(
                models.RatingAreaScore(rating_version_id=version.id, body_area_id=area_id, stars=5)
            )
            rating.active_version_id = version.id
            db.commit()
            rating_id = rating.id

        with TestClient(app) as user_client:
            login(user_client, "user@example.com", "User123!")
            user_client.get(f"/nilai/{info['placement_id']}")
            data = {
                "csrf_token": csrf(user_client),
                "usage_date": "2026-11-02",
                f"score_{area_id}": "3",
            }
            with monkeypatch.context() as patch:
                patch.setattr(Session, "flush", fail_version_flush)
                response = user_client.post(
                    f"/ratings/{rating_id}/koreksi", data=data, follow_redirects=True
                )
            assert response.status_code == 200
            assert "Koreksi gagal disimpan karena bentrok dengan pengiriman lain" in response.text

        with SessionLocal() as db:
            versions = db.scalars(
                select(models.RatingVersion).where(models.RatingVersion.rating_id == rating_id)
            ).all()
            assert len(versions) == 1
            assert db.get(models.Rating, rating_id).pending_version_id is None
    finally:
        _delete_test_spot(info["spot_id"])


def test_rating_correction_flush_race_with_concurrent_pending_reports_pending(monkeypatch):
    from sqlalchemy.exc import IntegrityError

    info = _create_spot_with_placement("rating-race-koreksi-pending")
    area_id = body_area_id("punggung")
    original_flush = Session.flush
    triggered = False

    try:
        with SessionLocal() as db:
            user = db.scalar(select(models.User).where(models.User.email == "user@example.com"))
            rating = models.Rating(placement_id=info["placement_id"], user_id=user.id)
            db.add(rating)
            db.flush()
            version = models.RatingVersion(
                rating_id=rating.id,
                version_no=1,
                usage_date=date(2026, 11, 1),
                status="approved",
            )
            db.add(version)
            db.flush()
            db.add(
                models.RatingAreaScore(rating_version_id=version.id, body_area_id=area_id, stars=5)
            )
            rating.active_version_id = version.id
            db.commit()
            rating_id = rating.id

        def concurrent_pending_flush(self, *args, **kwargs):
            nonlocal triggered
            if not triggered and any(isinstance(obj, models.RatingVersion) for obj in self.new):
                triggered = True
                with SessionLocal() as other:
                    pending = models.RatingVersion(
                        rating_id=rating_id,
                        version_no=2,
                        usage_date=date(2026, 11, 3),
                        status="pending",
                    )
                    other.add(pending)
                    other.flush()
                    other.get(models.Rating, rating_id).pending_version_id = pending.id
                    other.add(
                        models.RatingAreaScore(
                            rating_version_id=pending.id, body_area_id=area_id, stars=4
                        )
                    )
                    other.commit()
                raise IntegrityError("INSERT INTO rating_versions", {}, Exception("duplicate"))
            return original_flush(self, *args, **kwargs)

        with TestClient(app) as user_client:
            login(user_client, "user@example.com", "User123!")
            user_client.get(f"/nilai/{info['placement_id']}")
            data = {
                "csrf_token": csrf(user_client),
                "usage_date": "2026-11-02",
                f"score_{area_id}": "3",
            }
            with monkeypatch.context() as patch:
                patch.setattr(Session, "flush", concurrent_pending_flush)
                response = user_client.post(
                    f"/ratings/{rating_id}/koreksi", data=data, follow_redirects=True
                )
            assert response.status_code == 200
            assert "Koreksi sebelumnya masih menunggu pemeriksaan" in response.text

        with SessionLocal() as db:
            rating = db.get(models.Rating, rating_id)
            assert rating.pending_version is not None
            assert rating.pending_version.version_no == 2
            assert rating.pending_version.usage_date == date(2026, 11, 3)
    finally:
        _delete_test_spot(info["spot_id"])


def test_pending_rating_correction_update_race_reports_pending(monkeypatch):
    from sqlalchemy.exc import IntegrityError

    info = _create_spot_with_placement("koreksi-race-update")
    placement_id = info["placement_id"]
    area_id = body_area_id("punggung")

    def fail_commit(self):
        raise IntegrityError("UPDATE rating_versions", {}, Exception("duplicate"))

    try:
        with TestClient(app) as user:
            login(user, "user@example.com", "User123!")
            user.get(f"/nilai/{placement_id}")
            submitted = user.post(
                f"/nilai/{placement_id}",
                data={
                    "csrf_token": csrf(user),
                    "usage_date": "2026-11-02",
                    f"score_{area_id}": "2",
                },
                follow_redirects=True,
            )
            assert "menunggu pemeriksaan admin" in submitted.text
            rating_id = re.search(r"/ratings/([^/]+)/koreksi", submitted.text).group(1)

            with monkeypatch.context() as patch:
                patch.setattr(Session, "commit", fail_commit)
                response = user.post(
                    f"/ratings/{rating_id}/koreksi",
                    data={
                        "csrf_token": csrf(user),
                        "usage_date": "2026-11-03",
                        f"score_{area_id}": "4",
                    },
                    follow_redirects=True,
                )
            assert response.status_code == 200
            assert "Koreksi sebelumnya masih menunggu pemeriksaan" in response.text

        with SessionLocal() as db:
            rating = db.get(models.Rating, rating_id)
            versions = list(rating.versions)
            assert len(versions) == 1
            assert versions[0].usage_date == date(2026, 11, 2)
            assert [(s.body_area_id, s.stars) for s in versions[0].scores] == [(area_id, 2)]
    finally:
        _delete_test_spot(info["spot_id"])


def test_create_proposal_rejects_invalid_access_groups_dates_method_and_confidence():
    with SessionLocal() as db:
        venue_id = db.scalar(
            select(models.Venue.id).where(models.Venue.slug == "mall-demo-selatan")
        )
        before = len(
            db.scalars(
                select(models.ChangeRequest.id).where(
                    models.ChangeRequest.kind == "create_location"
                )
            ).all()
        )
    cases = [
        ({"access_groups": ["kode_palsu"]}, "Kelompok akses tidak dikenali"),
        ({"checked_date": "bukan-tanggal"}, "Tanggal pemeriksaan tidak valid"),
        ({"source_published_date": "bukan-tanggal"}, "Tanggal terbit sumber tidak valid"),
        ({"check_method": "ngawur"}, "Metode pemeriksaan tidak dikenali"),
        ({"confidence": "ngawur"}, "Tingkat keyakinan tidak dikenali"),
    ]
    with TestClient(app) as petugas:
        login(petugas, "petugas@example.com", "Petugas123!")
        petugas.get("/internal/usulan-baru")
        token = csrf(petugas)
        for extra, message in cases:
            response = petugas.post(
                "/internal/usulan-baru",
                data={
                    "csrf_token": token,
                    "existing_venue_id": venue_id,
                    "venue_name": "",
                    "spot_name": "Titik uji verifikasi",
                    "floor": "1",
                    "zone_landmark": "Di dekat uji verifikasi",
                    "existence_status": "ada",
                    **extra,
                },
            )
            assert response.status_code == 400, extra
            assert message in response.text, extra
    with SessionLocal() as db:
        after = len(
            db.scalars(
                select(models.ChangeRequest.id).where(
                    models.ChangeRequest.kind == "create_location"
                )
            ).all()
        )
        assert after == before


def test_spot_update_rejects_invalid_access_groups_dates_method_and_confidence():
    with SessionLocal() as db:
        spot_id = db.scalar(select(models.Spot.id).where(models.Spot.slug == "area-tunggu-utara"))
        before = len(
            db.scalars(
                select(models.ChangeRequest.id).where(
                    models.ChangeRequest.kind == "spot_update",
                    models.ChangeRequest.target_spot_id == spot_id,
                )
            ).all()
        )
    cases = [
        ({"access_groups": ["kode_palsu"]}, "Kelompok akses tidak dikenali"),
        ({"checked_date": "bukan-tanggal"}, "Tanggal pemeriksaan tidak valid"),
        ({"check_method": "ngawur"}, "Metode pemeriksaan tidak dikenali"),
        ({"confidence": "ngawur"}, "Tingkat keyakinan tidak dikenali"),
    ]
    with TestClient(app) as petugas:
        login(petugas, "petugas@example.com", "Petugas123!")
        token = csrf(petugas)
        for extra, message in cases:
            response = petugas.post(
                f"/internal/titik/{spot_id}/usulkan",
                data={"csrf_token": token, "existence_status": "ada", **extra},
            )
            assert response.status_code == 400, extra
            assert message in response.text, extra
    with SessionLocal() as db:
        after = len(
            db.scalars(
                select(models.ChangeRequest.id).where(
                    models.ChangeRequest.kind == "spot_update",
                    models.ChangeRequest.target_spot_id == spot_id,
                )
            ).all()
        )
        assert after == before


def test_internal_proposals_reject_future_checked_and_source_dates():
    future = (date.today() + timedelta(days=1)).isoformat()
    with SessionLocal() as db:
        venue_id = db.scalar(
            select(models.Venue.id).where(models.Venue.slug == "mall-demo-selatan")
        )
        spot_id = db.scalar(select(models.Spot.id).where(models.Spot.slug == "area-tunggu-utara"))
        kinds = ("create_location", "spot_update")
        before = len(
            db.scalars(
                select(models.ChangeRequest.id).where(models.ChangeRequest.kind.in_(kinds))
            ).all()
        )
    new_proposal_base = {
        "existing_venue_id": venue_id,
        "spot_name": "Titik uji tanggal masa depan",
        "floor": "1",
        "zone_landmark": "Dekat uji tanggal",
        "existence_status": "ada",
    }
    cases = [
        (
            "/internal/usulan-baru",
            new_proposal_base,
            {"checked_date": future},
            "Tanggal pemeriksaan tidak boleh berada di masa depan",
        ),
        (
            "/internal/usulan-baru",
            new_proposal_base,
            {"source_published_date": future},
            "Tanggal terbit sumber tidak boleh berada di masa depan",
        ),
        (
            f"/internal/titik/{spot_id}/usulkan",
            {"existence_status": "ada"},
            {"checked_date": future},
            "Tanggal pemeriksaan tidak boleh berada di masa depan",
        ),
    ]
    with TestClient(app) as petugas:
        login(petugas, "petugas@example.com", "Petugas123!")
        token = csrf(petugas)
        for path, base, extra, message in cases:
            response = petugas.post(path, data={"csrf_token": token, **base, **extra})
            assert response.status_code == 400, extra
            assert message in response.text, extra
    with SessionLocal() as db:
        after = len(
            db.scalars(
                select(models.ChangeRequest.id).where(models.ChangeRequest.kind.in_(kinds))
            ).all()
        )
        assert after == before


def test_new_proposal_only_lists_and_accepts_published_existing_venues():
    with SessionLocal() as db:
        venue = db.scalar(select(models.Venue).where(models.Venue.slug == "mall-demo-selatan"))
        venue_id = venue.id
        before = len(
            db.scalars(
                select(models.ChangeRequest.id).where(
                    models.ChangeRequest.kind == "create_location"
                )
            ).all()
        )
    try:
        with SessionLocal() as db:
            db.get(models.Venue, venue_id).is_published = False
            db.commit()
        with TestClient(app) as petugas:
            login(petugas, "petugas@example.com", "Petugas123!")
            page = petugas.get("/internal/usulan-baru")
            assert page.status_code == 200
            assert f'<option value="{venue_id}">' not in page.text
            response = petugas.post(
                "/internal/usulan-baru",
                data={
                    "csrf_token": csrf(petugas),
                    "existing_venue_id": venue_id,
                    "venue_name": "",
                    "spot_name": "Titik venue tersembunyi",
                    "floor": "1",
                    "zone_landmark": "Dekat uji",
                    "existence_status": "ada",
                },
            )
            assert response.status_code == 400
            assert "Venue lama yang dipilih tidak ditemukan" in response.text
    finally:
        with SessionLocal() as db:
            db.get(models.Venue, venue_id).is_published = True
            db.commit()
    with SessionLocal() as db:
        after = len(
            db.scalars(
                select(models.ChangeRequest.id).where(
                    models.ChangeRequest.kind == "create_location"
                )
            ).all()
        )
        assert after == before


def test_rating_correction_rejects_version_approved_during_request(monkeypatch):
    from app.routes import ratings as ratings_routes

    info = _create_spot_with_placement("koreksi-race-approve")
    placement_id = info["placement_id"]
    area_id = body_area_id("punggung")
    original_parse = ratings_routes.parse_rating_scores

    async def approve_pending_during_request(request, placement):
        scores = await original_parse(request, placement)
        with SessionLocal() as other:
            rating = other.scalar(
                select(models.Rating).where(
                    models.Rating.placement_id == placement_id,
                    models.Rating.user_id.is_not(None),
                )
            )
            if rating is not None and rating.pending_version_id:
                pending = other.get(models.RatingVersion, rating.pending_version_id)
                pending.status = "approved"
                rating.active_version_id = pending.id
                rating.pending_version_id = None
                other.commit()
        return scores

    try:
        with TestClient(app) as user:
            login(user, "user@example.com", "User123!")
            user.get(f"/nilai/{placement_id}")
            submitted = user.post(
                f"/nilai/{placement_id}",
                data={
                    "csrf_token": csrf(user),
                    "usage_date": "2026-11-02",
                    f"score_{area_id}": "2",
                },
                follow_redirects=True,
            )
            assert "menunggu pemeriksaan admin" in submitted.text
            rating_id = re.search(r"/ratings/([^/]+)/koreksi", submitted.text).group(1)

            with monkeypatch.context() as patch:
                patch.setattr(ratings_routes, "parse_rating_scores", approve_pending_during_request)
                response = user.post(
                    f"/ratings/{rating_id}/koreksi",
                    data={
                        "csrf_token": csrf(user),
                        "usage_date": "2026-11-03",
                        f"score_{area_id}": "4",
                    },
                    follow_redirects=True,
                )
            assert response.status_code == 200
            assert "Status rating sudah berubah" in response.text

        with SessionLocal() as db:
            rating = db.get(models.Rating, rating_id)
            versions = list(rating.versions)
            assert len(versions) == 1
            assert versions[0].status == "approved"
            assert rating.active_version_id == versions[0].id
            assert rating.pending_version_id is None
            assert versions[0].usage_date == date(2026, 11, 2)
            assert [(s.body_area_id, s.stars) for s in versions[0].scores] == [(area_id, 2)]
    finally:
        _delete_test_spot(info["spot_id"])


def test_apply_spot_update_rejects_concurrent_version_bump():
    info = _create_spot_with_placement("spot-update-race")
    try:
        with SessionLocal() as db:
            admin = db.scalar(select(models.User).where(models.User.email == "admin@example.com"))
            change = models.ChangeRequest(
                submitter_id=admin.id,
                kind="spot_update",
                target_spot_id=info["spot_id"],
                base_version=1,
                payload_json=json.dumps({"changes": {"zone_landmark": "Zona usulan balap"}}),
                status="submitted",
            )
            db.add(change)
            db.commit()
            change_id = change.id

        with SessionLocal() as db:
            admin = db.scalar(select(models.User).where(models.User.email == "admin@example.com"))
            change = db.get(models.ChangeRequest, change_id)
            spot = change.target_spot
            assert spot.version == 1
            with SessionLocal() as other:
                other_spot = other.get(models.Spot, info["spot_id"])
                other_spot.version = 2
                other_spot.zone_landmark = "Zona pemenang lain"
                other.commit()

            with pytest.raises(ValueError, match="sudah berubah"):
                services.apply_spot_update(db, change, admin, "lapangan")
            db.rollback()

        with SessionLocal() as db:
            spot = db.get(models.Spot, info["spot_id"])
            assert spot.version == 2
            assert spot.zone_landmark == "Zona pemenang lain"
    finally:
        _delete_test_spot(info["spot_id"])


def test_apply_placement_change_rejects_concurrent_close():
    info = _create_spot_with_placement("placement-race")
    try:
        with SessionLocal() as db:
            admin = db.scalar(select(models.User).where(models.User.email == "admin@example.com"))
            change = models.ChangeRequest(
                submitter_id=admin.id,
                kind="placement_replace",
                target_spot_id=info["spot_id"],
                payload_json=json.dumps(
                    {
                        "placement_id": info["placement_id"],
                        "action": "replace",
                        "effective_to": "2026-11-20",
                        "replacement": {"quantity": 1},
                    }
                ),
                status="submitted",
            )
            db.add(change)
            db.commit()
            change_id = change.id

        with SessionLocal() as db:
            admin = db.scalar(select(models.User).where(models.User.email == "admin@example.com"))
            change = db.get(models.ChangeRequest, change_id)
            placement = db.get(models.Placement, info["placement_id"])
            assert placement.effective_to is None
            with SessionLocal() as other:
                other_placement = other.get(models.Placement, info["placement_id"])
                other_placement.effective_to = date(2026, 11, 10)
                other.commit()

            with pytest.raises(ValueError, match="sudah berakhir"):
                services.apply_placement_change(db, change, admin)
            db.rollback()

        with SessionLocal() as db:
            placement = db.get(models.Placement, info["placement_id"])
            assert placement.effective_to == date(2026, 11, 10)
            replacements = db.scalars(
                select(models.Placement).where(
                    models.Placement.spot_id == info["spot_id"],
                    models.Placement.id != info["placement_id"],
                )
            ).all()
            assert replacements == []
    finally:
        _delete_test_spot(info["spot_id"])
