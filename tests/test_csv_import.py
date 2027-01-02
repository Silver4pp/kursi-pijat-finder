"""Admin CSV import: auth, validation, atomicity, and idempotent upsert."""

import csv
import io
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import models, services
from app.db import SessionLocal
from app.main import app

EXPORT_COLUMNS = [
    "venue_name",
    "venue_city",
    "venue_category",
    "venue_district",
    "venue_lat",
    "venue_lng",
    "spot_name",
    "spot_slug",
    "floor",
    "landmark",
    "existence_status",
    "access_codes",
    "brand",
    "chair_type",
    "operator",
    "quantity",
    "cost_type",
    "price_idr",
    "duration_minutes",
    "payment_methods",
    "effective_from",
]
OPTIONAL_COLUMNS = ["venue_address", "venue_opening_hours"]


def _csrf(client: TestClient) -> str:
    return client.cookies.get("kpf_csrf") or ""


def _login(client: TestClient, email: str, password: str) -> None:
    client.get("/masuk")
    response = client.post(
        "/masuk",
        data={"csrf_token": _csrf(client), "email": email, "password": password},
        follow_redirects=False,
    )
    assert response.status_code == 303


def _prefix() -> str:
    return uuid.uuid4().hex[:8]


def _row(prefix: str, **overrides) -> dict:
    data = {
        "venue_name": f"Venue Impor {prefix}",
        "venue_city": "Jakarta Pusat",
        "venue_category": "mall",
        "venue_district": "Tanah Abang",
        "venue_lat": "-6.200000",
        "venue_lng": "106.800000",
        "spot_name": f"Titik Impor {prefix}",
        "spot_slug": f"titik-impor-{prefix}",
        "floor": "2",
        "landmark": "Dekat eskalator uji",
        "existence_status": "ada",
        "access_codes": "umum",
        "brand": f"Merk Impor {prefix}",
        "chair_type": f"Tipe Impor {prefix}",
        "operator": f"Operator Impor {prefix}",
        "quantity": "2",
        "cost_type": "berbayar_per_sesi",
        "price_idr": "10000",
        "duration_minutes": "15",
        "payment_methods": "qris",
        "effective_from": "2026-12-01",
    }
    data.update(overrides)
    return data


def _csv_bytes(rows: list[dict], columns: list[str] | None = None) -> bytes:
    columns = columns or EXPORT_COLUMNS
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(columns)
    for row in rows:
        writer.writerow([row.get(column, "") for column in columns])
    return buffer.getvalue().encode("utf-8-sig")


def _post_import(client: TestClient, content: bytes, follow_redirects: bool = False):
    return client.post(
        "/admin/import/spots",
        data={"csrf_token": _csrf(client)},
        files={"file": ("spots.csv", content, "text/csv")},
        follow_redirects=follow_redirects,
    )


def _cleanup(
    prefixes=(),
    venue_names=(),
    spot_slugs=(),
):
    with SessionLocal() as db:
        for slug in spot_slugs:
            spot = db.scalar(select(models.Spot).where(models.Spot.slug == slug))
            if spot is not None:
                db.delete(spot)
                db.flush()
        for name in venue_names:
            for venue in db.scalars(select(models.Venue).where(models.Venue.name == name)).all():
                db.delete(venue)
                db.flush()
        for prefix in prefixes:
            for model, name in (
                (models.Operator, f"Operator Impor {prefix}"),
                (models.Brand, f"Merk Impor {prefix}"),
            ):
                entity = db.scalar(select(model).where(model.name == name))
                if entity is not None:
                    db.delete(entity)
                    db.flush()
        db.commit()


def _prefix_cleanup_names(prefix: str) -> None:
    _cleanup(
        prefixes=(prefix,),
        venue_names=(f"Venue Impor {prefix}",),
        spot_slugs=(f"titik-impor-{prefix}",),
    )


def test_admin_csv_import_page_requires_admin_and_csrf():
    with TestClient(app) as client:
        response = client.get("/admin/import/spots", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/masuk"
        posted = client.post(
            "/admin/import/spots",
            files={"file": ("spots.csv", _csv_bytes([]), "text/csv")},
            follow_redirects=False,
        )
        assert posted.status_code == 303
        assert posted.headers["location"] == "/masuk"

    with TestClient(app) as client:
        _login(client, "user@example.com", "User123!")
        response = client.get("/admin/import/spots", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/"
        posted = client.post(
            "/admin/import/spots",
            files={"file": ("spots.csv", _csv_bytes([]), "text/csv")},
            follow_redirects=False,
        )
        assert posted.status_code == 303
        assert posted.headers["location"] == "/"

    with TestClient(app) as client:
        _login(client, "admin@example.com", "Admin123!")
        dashboard = client.get("/admin")
        assert dashboard.status_code == 200
        assert 'href="/admin/import/spots"' in dashboard.text

        page = client.get("/admin/import/spots")
        assert page.status_code == 200
        assert 'action="/admin/import/spots"' in page.text
        assert 'enctype="multipart/form-data"' in page.text
        assert "venue_address" in page.text

        no_csrf = client.post(
            "/admin/import/spots",
            files={"file": ("spots.csv", _csv_bytes([]), "text/csv")},
        )
        assert no_csrf.status_code == 403

        no_file = client.post(
            "/admin/import/spots",
            data={"csrf_token": _csrf(client)},
        )
        assert no_file.status_code == 400
        assert "Pilih berkas CSV" in no_file.text


def test_admin_csv_import_creates_venue_spot_and_placement():
    prefix = _prefix()
    columns = EXPORT_COLUMNS + OPTIONAL_COLUMNS
    row = _row(
        prefix,
        venue_lat="-6,200000",
        access_codes="umum;member",
        payment_methods="qris;uang_tunai",
        venue_address="Jl. Impor Uji No. 1",
        venue_opening_hours="09:00-21:00",
    )
    content = _csv_bytes([row], columns)

    try:
        with TestClient(app) as client:
            _login(client, "admin@example.com", "Admin123!")
            response = _post_import(client, content, follow_redirects=True)
            assert response.status_code == 200
            assert "Impor selesai" in response.text
            assert "1 gedung baru" in response.text
            assert "1 titik baru" in response.text
            assert "1 penempatan baru" in response.text

        with SessionLocal() as db:
            venue = db.scalar(
                select(models.Venue).where(models.Venue.name == f"Venue Impor {prefix}")
            )
            assert venue is not None
            assert venue.address == "Jl. Impor Uji No. 1"
            assert venue.opening_hours == "09:00-21:00"
            assert venue.admin_city == "Jakarta Pusat"
            assert venue.district == "Tanah Abang"
            assert venue.category == "mall"
            assert venue.latitude == pytest.approx(-6.2)
            assert venue.longitude == pytest.approx(106.8)
            assert venue.is_published is True
            assert venue.slug.startswith("venue-impor-")

            spot = db.scalar(
                select(models.Spot).where(
                    models.Spot.venue_id == venue.id,
                    models.Spot.slug == f"titik-impor-{prefix}",
                )
            )
            assert spot is not None
            assert spot.name == f"Titik Impor {prefix}"
            assert spot.floor == "2"
            assert spot.zone_landmark == "Dekat eskalator uji"
            assert spot.existence_status == "ada"
            assert spot.is_published is True
            assert sorted(spot.access_codes) == ["member", "umum"]

            placements = list(
                db.scalars(
                    select(models.Placement).where(models.Placement.spot_id == spot.id)
                ).all()
            )
            assert len(placements) == 1
            placement = placements[0]
            assert placement.brand.name == f"Merk Impor {prefix}"
            assert placement.chair_type.name == f"Tipe Impor {prefix}"
            assert placement.chair_type.brand_id == placement.brand_id
            assert placement.operator.name == f"Operator Impor {prefix}"
            assert placement.quantity == 2
            assert placement.cost_type == "berbayar_per_sesi"
            assert placement.price_idr == 10000
            assert placement.duration_minutes == 15
            assert sorted(placement.payment_codes) == ["qris", "uang_tunai"]
            assert placement.effective_from == date(2026, 12, 1)
            assert placement.is_published is True
            assert len(placement.chair_type.body_areas) == len(
                db.scalars(select(models.BodyArea)).all()
            )

            audit = db.scalar(
                select(models.AuditLog).where(models.AuditLog.action == "spots_csv_imported")
            )
            assert audit is not None
            assert audit.entity_type == "import"
            assert audit.actor_id == db.scalar(
                select(models.User.id).where(models.User.email == "admin@example.com")
            )
            assert '"spots_created": 1' in audit.details_json
    finally:
        _prefix_cleanup_names(prefix)


def test_admin_csv_import_updates_existing_rows_and_is_idempotent():
    prefix = _prefix()
    columns = EXPORT_COLUMNS + OPTIONAL_COLUMNS
    create_row = _row(prefix, venue_address="Jl. Impor Idempoten No. 1")
    updated_row = _row(
        prefix,
        spot_name=f"Titik Impor {prefix} Baru",
        floor="3",
        landmark="Dekat lift uji",
        access_codes="umum;pasien_pendamping",
        quantity="5",
        price_idr="15000",
        payment_methods="qris;koin",
    )

    try:
        with TestClient(app) as client:
            _login(client, "admin@example.com", "Admin123!")
            first = _post_import(client, _csv_bytes([create_row], columns))
            assert first.status_code == 303

            # Sponsor format without optional columns: existing venue is reused.
            second = _post_import(client, _csv_bytes([updated_row]), follow_redirects=True)
            assert second.status_code == 200
            assert "0 gedung baru" in second.text
            assert "1 titik diperbarui" in second.text
            assert "1 penempatan diperbarui" in second.text

            third = _post_import(client, _csv_bytes([updated_row]), follow_redirects=True)
            assert third.status_code == 200
            assert "0 gedung baru" in third.text
            assert "0 titik baru" in third.text
            assert "0 titik diperbarui" in third.text
            assert "0 penempatan baru" in third.text
            assert "0 penempatan diperbarui" in third.text
            assert "1 penempatan tetap" in third.text

            # A different effective_from is a new placement for the same spot.
            future_row = _row(
                prefix,
                spot_name=f"Titik Impor {prefix} Baru",
                floor="3",
                landmark="Dekat lift uji",
                access_codes="umum;pasien_pendamping",
                effective_from="2027-01-01",
            )
            fourth = _post_import(client, _csv_bytes([future_row]), follow_redirects=True)
            assert fourth.status_code == 200
            assert "0 gedung baru" in fourth.text
            assert "1 penempatan baru" in fourth.text

        with SessionLocal() as db:
            venues = list(
                db.scalars(
                    select(models.Venue).where(models.Venue.name == f"Venue Impor {prefix}")
                ).all()
            )
            assert len(venues) == 1
            venue = venues[0]
            assert venue.address == "Jl. Impor Idempoten No. 1"

            spots = list(
                db.scalars(select(models.Spot).where(models.Spot.venue_id == venue.id)).all()
            )
            assert len(spots) == 1
            spot = spots[0]
            assert spot.name == f"Titik Impor {prefix} Baru"
            assert spot.floor == "3"
            assert spot.zone_landmark == "Dekat lift uji"
            assert sorted(spot.access_codes) == ["pasien_pendamping", "umum"]
            assert spot.version == 2

            placements = list(
                db.scalars(
                    select(models.Placement).where(models.Placement.spot_id == spot.id)
                ).all()
            )
            assert len(placements) == 2
            by_date = {placement.effective_from: placement for placement in placements}
            current = by_date[date(2026, 12, 1)]
            assert current.quantity == 5
            assert current.price_idr == 15000
            assert sorted(current.payment_codes) == ["koin", "qris"]
            future = by_date[date(2027, 1, 1)]
            assert future.price_idr == 10000
            assert future.effective_from == date(2027, 1, 1)
    finally:
        _prefix_cleanup_names(prefix)


def test_admin_csv_import_updates_spot_matched_by_name_without_slug():
    prefix = _prefix()
    columns = EXPORT_COLUMNS + OPTIONAL_COLUMNS
    first_row = _row(
        prefix,
        spot_slug="",
        effective_from="",
        venue_address="Jl. Impor Nama No. 1",
    )
    second_row = _row(prefix, spot_slug="", floor="9", effective_from="")

    try:
        with TestClient(app) as client:
            _login(client, "admin@example.com", "Admin123!")
            first = _post_import(client, _csv_bytes([first_row], columns))
            assert first.status_code == 303
            second = _post_import(client, _csv_bytes([second_row]), follow_redirects=True)
            assert second.status_code == 200
            assert "0 gedung baru" in second.text
            assert "1 titik diperbarui" in second.text

        with SessionLocal() as db:
            venue = db.scalar(
                select(models.Venue).where(models.Venue.name == f"Venue Impor {prefix}")
            )
            assert venue is not None
            spots = list(db.scalars(select(models.Spot).where(models.Spot.venue_id == venue.id)))
            assert len(spots) == 1
            spot = spots[0]
            assert spot.slug.startswith("titik-impor-")
            assert spot.floor == "9"
            placement = db.scalar(
                select(models.Placement).where(models.Placement.spot_id == spot.id)
            )
            assert placement.effective_from == date.today()
    finally:
        with SessionLocal() as db:
            venue = db.scalar(
                select(models.Venue).where(models.Venue.name == f"Venue Impor {prefix}")
            )
            slugs = []
            if venue is not None:
                slugs = [
                    spot.slug
                    for spot in db.scalars(
                        select(models.Spot).where(models.Spot.venue_id == venue.id)
                    ).all()
                ]
        _cleanup(
            prefixes=(prefix,),
            venue_names=(f"Venue Impor {prefix}",),
            spot_slugs=slugs,
        )


def test_admin_csv_import_rejects_bad_files_without_changes():
    prefix = _prefix()
    valid_row = _row(prefix, venue_address="Jl. Impor Gagal No. 1")

    with TestClient(app) as client:
        _login(client, "admin@example.com", "Admin123!")

        bad_encoding = _post_import(client, b"\xff\xfe\x00\x01")
        assert bad_encoding.status_code == 400
        assert "UTF-8" in bad_encoding.text

        empty = _post_import(client, b"")
        assert empty.status_code == 400
        assert "kosong" in empty.text

        header_only = _post_import(client, _csv_bytes([]))
        assert header_only.status_code == 400
        assert "tidak berisi baris data" in header_only.text

        missing_column = _post_import(
            client,
            _csv_bytes([valid_row], [column for column in EXPORT_COLUMNS if column != "floor"]),
        )
        assert missing_column.status_code == 400
        assert "Kolom wajib tidak ditemukan" in missing_column.text
        assert "floor" in missing_column.text

        unknown_column = _post_import(
            client, _csv_bytes([valid_row], EXPORT_COLUMNS + ["kolom_aneh"])
        )
        assert unknown_column.status_code == 400
        assert "Kolom tidak dikenali" in unknown_column.text
        assert "kolom_aneh" in unknown_column.text

        duplicate_column = _post_import(client, _csv_bytes([valid_row], EXPORT_COLUMNS + ["floor"]))
        assert duplicate_column.status_code == 400
        assert "duplikat" in duplicate_column.text

        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer)
        writer.writerow(EXPORT_COLUMNS)
        writer.writerow(["only", "two"])
        bad_shape = _post_import(client, buffer.getvalue().encode("utf-8"))
        assert bad_shape.status_code == 400
        assert "jumlah kolom tidak sesuai header" in bad_shape.text

        oversized = _post_import(client, b"a" * (services.MAX_CSV_IMPORT_BYTES + 1))
        assert oversized.status_code == 400
        assert "terlalu besar" in oversized.text

        # A valid first row must not persist when a later row fails validation.
        invalid_row = _row(
            prefix,
            venue_name=f"Venue Impor {prefix} Kedua",
            venue_address="Jl. Impor Gagal No. 2",
            access_codes="",
        )
        atomic_failure = _post_import(
            client, _csv_bytes([valid_row, invalid_row], EXPORT_COLUMNS + OPTIONAL_COLUMNS)
        )
        assert atomic_failure.status_code == 400
        assert "Baris 3" in atomic_failure.text
        assert "Kelompok akses wajib diisi" in atomic_failure.text

        with SessionLocal() as db:
            assert (
                db.scalar(select(models.Venue).where(models.Venue.name == f"Venue Impor {prefix}"))
                is None
            )
            assert (
                db.scalar(
                    select(models.Venue).where(models.Venue.name == f"Venue Impor {prefix} Kedua")
                )
                is None
            )

    with TestClient(app) as client:
        _login(client, "admin@example.com", "Admin123!")
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(services, "MAX_CSV_IMPORT_ROWS", 1)
            too_many = _post_import(
                client,
                _csv_bytes(
                    [
                        valid_row,
                        _row(prefix, venue_name=f"Venue Impor {prefix} Lain"),
                    ],
                    EXPORT_COLUMNS + OPTIONAL_COLUMNS,
                ),
            )
        assert too_many.status_code == 400
        assert "maksimal 1 baris data" in too_many.text


def test_admin_csv_import_rejects_invalid_row_values():
    prefix = _prefix()
    admin_id = None
    with SessionLocal() as db:
        admin_id = db.scalar(select(models.User.id).where(models.User.email == "admin@example.com"))
    columns = EXPORT_COLUMNS + OPTIONAL_COLUMNS + ["effective_to", "delete_placement"]
    base = _row(prefix, venue_address="Jl. Impor Validasi No. 1")
    cases = [
        ({"venue_name": ""}, "Data wajib diisi: venue_name"),
        ({"venue_category": "tidak_dikenali"}, "Kategori venue tidak dikenali"),
        ({"venue_city": "Bandung"}, "Kota venue tidak dikenali"),
        ({"venue_lat": "abc"}, "Koordinat lintang tidak valid"),
        ({"venue_lng": ""}, "Data wajib diisi: venue_lng"),
        ({"venue_lat": "-3.0"}, "di luar rentang Jakarta"),
        ({"venue_address": ""}, "Alamat venue wajib diisi"),
        ({"spot_name": "x" * 201}, "maksimal 200 karakter"),
        ({"spot_slug": "y" * 221}, "spot_slug maksimal 220 karakter"),
        ({"existence_status": "mungkin"}, "Status keberadaan tidak dikenali"),
        ({"access_codes": ""}, "Kelompok akses wajib diisi"),
        ({"access_codes": "tidak_ada"}, "Kelompok akses tidak dikenali: tidak_ada"),
        ({"chair_type": "Tipe Tanpa Merk", "brand": ""}, "Brand wajib diisi bila tipe kursi"),
        ({"quantity": "abc"}, "Kolom quantity harus berupa bilangan bulat"),
        ({"price_idr": "-5"}, "Kolom price_idr harus berupa bilangan bulat"),
        ({"duration_minutes": "1.5"}, "Kolom duration_minutes harus berupa bilangan bulat"),
        ({"cost_type": "gratisan"}, "Jenis biaya tidak dikenali"),
        ({"payment_methods": "bitcoin"}, "Metode pembayaran tidak dikenali"),
        ({"effective_from": "besok"}, "Tanggal berlaku (effective_from) tidak valid"),
        ({"effective_to": "besok"}, "Tanggal berakhir (effective_to) tidak valid"),
        (
            {"effective_to": "2026-11-30"},
            "Tanggal berakhir tidak boleh sebelum tanggal mulai penempatan",
        ),
        ({"delete_placement": "mungkin"}, "Kolom delete_placement hanya boleh kosong atau ya"),
        ({"delete_placement": "ya"}, "Penempatan yang akan dihapus tidak ditemukan"),
    ]
    try:
        for overrides, expected in cases:
            row = dict(base)
            row.update(overrides)
            content = _csv_bytes([row], columns)
            with SessionLocal() as db:
                with pytest.raises(services.CsvImportError) as excinfo:
                    services.import_spots_csv(db, content, admin_id)
                assert expected in str(excinfo.value), (overrides, str(excinfo.value))
                assert excinfo.value.errors
            with SessionLocal() as db:
                assert (
                    db.scalar(
                        select(models.Venue).where(models.Venue.name == f"Venue Impor {prefix}")
                    )
                    is None
                )
    finally:
        _prefix_cleanup_names(prefix)


def test_admin_csv_import_updates_existing_venue_and_preserves_missing_optional_columns():
    prefix = _prefix()
    venue_name = f"Venue Impor {prefix}"
    columns = EXPORT_COLUMNS + OPTIONAL_COLUMNS
    create_row = _row(
        prefix,
        venue_address="Jl. Alamat Lama No. 1",
        venue_opening_hours="08:00-20:00",
    )
    update_row = _row(
        prefix,
        venue_category="perkantoran",
        venue_district="Menteng",
        venue_lat="-6,210000",
        venue_lng="106,820000",
        venue_address="Jl. Alamat Baru No. 2",
        venue_opening_hours="10:00-22:00",
    )
    no_optional_row = _row(
        prefix,
        venue_category="hotel",
        venue_district="Gambir",
        venue_lat="-6.220000",
        venue_lng="106.830000",
    )
    clear_row = _row(
        prefix,
        venue_category="hotel",
        venue_district="Gambir",
        venue_lat="-6.220000",
        venue_lng="106.830000",
        venue_address="",
        venue_opening_hours="",
    )

    try:
        with TestClient(app) as client:
            _login(client, "admin@example.com", "Admin123!")
            assert _post_import(client, _csv_bytes([create_row], columns)).status_code == 303

            updated = _post_import(client, _csv_bytes([update_row], columns), follow_redirects=True)
            assert updated.status_code == 200
            assert "0 gedung baru" in updated.text
            assert "1 gedung diperbarui" in updated.text

            # The export header has no venue_address/venue_opening_hours; those
            # fields keep their stored values while the rest of the venue updates.
            sparse = _post_import(client, _csv_bytes([no_optional_row]), follow_redirects=True)
            assert sparse.status_code == 200
            assert "1 gedung diperbarui" in sparse.text
            repeated = _post_import(client, _csv_bytes([no_optional_row]), follow_redirects=True)
            assert repeated.status_code == 200
            assert "0 gedung diperbarui" in repeated.text

            cleared = _post_import(client, _csv_bytes([clear_row], columns), follow_redirects=True)
            assert cleared.status_code == 200
            assert "1 gedung diperbarui" in cleared.text

        with SessionLocal() as db:
            venue = db.scalar(select(models.Venue).where(models.Venue.name == venue_name))
            assert venue is not None
            assert venue.category == "hotel"
            assert venue.district == "Gambir"
            assert venue.latitude == pytest.approx(-6.22)
            assert venue.longitude == pytest.approx(106.83)
            assert venue.address == "Jl. Alamat Baru No. 2"
            assert venue.opening_hours is None
    finally:
        _prefix_cleanup_names(prefix)


def test_admin_csv_import_sets_and_clears_effective_to_without_dropping_when_column_absent():
    prefix = _prefix()
    columns = EXPORT_COLUMNS + OPTIONAL_COLUMNS
    base_row = _row(prefix, venue_address="Jl. Impor Tutup No. 1")
    first_row = dict(base_row, effective_to="2027-06-30")
    later_row = dict(base_row, effective_to="2027-07-01")
    cleared_row = dict(base_row, effective_to="")

    try:
        with TestClient(app) as client:
            _login(client, "admin@example.com", "Admin123!")
            assert (
                _post_import(
                    client, _csv_bytes([first_row], columns + ["effective_to"])
                ).status_code
                == 303
            )

            def stored_effective_to() -> date | None:
                with SessionLocal() as db:
                    spot = db.scalar(
                        select(models.Spot).where(models.Spot.slug == f"titik-impor-{prefix}")
                    )
                    placement = db.scalar(
                        select(models.Placement).where(models.Placement.spot_id == spot.id)
                    )
                    return placement.effective_to

            assert stored_effective_to() == date(2027, 6, 30)

            kept = _post_import(client, _csv_bytes([base_row], columns), follow_redirects=True)
            assert kept.status_code == 200
            assert "1 penempatan tetap" in kept.text
            assert stored_effective_to() == date(2027, 6, 30)

            changed = _post_import(
                client,
                _csv_bytes([later_row], columns + ["effective_to"]),
                follow_redirects=True,
            )
            assert changed.status_code == 200
            assert "1 penempatan diperbarui" in changed.text
            assert stored_effective_to() == date(2027, 7, 1)

            cleared = _post_import(
                client,
                _csv_bytes([cleared_row], columns + ["effective_to"]),
                follow_redirects=True,
            )
            assert cleared.status_code == 200
            assert "1 penempatan diperbarui" in cleared.text
            assert stored_effective_to() is None

            repeated = _post_import(
                client,
                _csv_bytes([cleared_row], columns + ["effective_to"]),
                follow_redirects=True,
            )
            assert repeated.status_code == 200
            assert "1 penempatan tetap" in repeated.text
    finally:
        _prefix_cleanup_names(prefix)


def test_admin_csv_import_deletes_placement_without_history_and_rejects_historical_one():
    prefix = _prefix()
    columns = EXPORT_COLUMNS + OPTIONAL_COLUMNS
    base_row = _row(prefix, venue_address="Jl. Impor Hapus No. 1")
    delete_columns = columns + ["delete_placement"]
    delete_row = dict(base_row, delete_placement="ya")

    try:
        with TestClient(app) as client:
            _login(client, "admin@example.com", "Admin123!")
            assert _post_import(client, _csv_bytes([base_row], columns)).status_code == 303

            with SessionLocal() as db:
                spot = db.scalar(
                    select(models.Spot).where(models.Spot.slug == f"titik-impor-{prefix}")
                )
                placement = db.scalar(
                    select(models.Placement).where(models.Placement.spot_id == spot.id)
                )
                placement_id = placement.id
                db.add(
                    models.PublicChangeEvent(
                        spot_id=spot.id,
                        placement_id=placement.id,
                        event_type="placement_closed",
                        summary="Uji riwayat penempatan",
                    )
                )
                db.commit()

            blocked = _post_import(client, _csv_bytes([delete_row], delete_columns))
            assert blocked.status_code == 400
            assert "tidak dapat dihapus" in blocked.text
            assert "effective_to" in blocked.text
            with SessionLocal() as db:
                assert db.get(models.Placement, placement_id) is not None
                event = db.scalar(
                    select(models.PublicChangeEvent).where(
                        models.PublicChangeEvent.placement_id == placement_id
                    )
                )
                db.delete(event)
                db.commit()

            deleted = _post_import(
                client, _csv_bytes([delete_row], delete_columns), follow_redirects=True
            )
            assert deleted.status_code == 200
            assert "1 penempatan dihapus" in deleted.text

        with SessionLocal() as db:
            assert db.get(models.Placement, placement_id) is None
            assert (
                db.scalar(select(models.Venue).where(models.Venue.name == f"Venue Impor {prefix}"))
                is not None
            )
    finally:
        _prefix_cleanup_names(prefix)


def test_admin_csv_import_round_trips_admin_export():
    prefix = _prefix()
    columns = EXPORT_COLUMNS + OPTIONAL_COLUMNS
    row = _row(prefix, venue_address="Jl. Impor Ekspor No. 1")
    try:
        with TestClient(app) as client:
            _login(client, "admin@example.com", "Admin123!")
            created = _post_import(client, _csv_bytes([row], columns))
            assert created.status_code == 303

            exported = client.get("/admin/export/spots.csv")
            assert exported.status_code == 200
            rows = list(csv.reader(io.StringIO(exported.content.decode("utf-8-sig"))))
            header = rows[0]
            venue_index = header.index("venue_name")
            matching = [line for line in rows[1:] if line[venue_index] == row["venue_name"]]
            assert len(matching) == 1

            buffer = io.StringIO(newline="")
            writer = csv.writer(buffer)
            writer.writerow(header)
            writer.writerows(matching)
            round_trip = buffer.getvalue().encode("utf-8-sig")

            response = _post_import(client, round_trip, follow_redirects=True)
            assert response.status_code == 200
            assert "Impor selesai" in response.text
            assert (
                "0 gedung baru, 0 gedung diperbarui, 0 titik baru, 0 titik diperbarui, "
                in response.text
            )
            assert (
                "0 penempatan baru, 0 penempatan diperbarui, 0 penempatan dihapus, "
                "1 penempatan tetap" in response.text
            )
    finally:
        _prefix_cleanup_names(prefix)


def test_admin_csv_import_rolls_back_when_commit_fails(monkeypatch):
    prefix = _prefix()
    columns = EXPORT_COLUMNS + OPTIONAL_COLUMNS
    row = _row(prefix, venue_address="Jl. Impor Rollback No. 1")

    def fail_commit(self):
        raise IntegrityError("INSERT INTO venues", {}, Exception("boom"))

    with TestClient(app) as client:
        _login(client, "admin@example.com", "Admin123!")
        with monkeypatch.context() as patch:
            patch.setattr(Session, "commit", fail_commit)
            response = _post_import(client, _csv_bytes([row], columns))
        assert response.status_code == 400
        assert "Tidak ada perubahan yang tersimpan" in response.text

    with SessionLocal() as db:
        assert (
            db.scalar(select(models.Venue).where(models.Venue.name == f"Venue Impor {prefix}"))
            is None
        )
    _prefix_cleanup_names(prefix)
