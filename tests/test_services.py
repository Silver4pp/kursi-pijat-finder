"""Service-layer branches: slugs, helpers, proposal apply paths, and search filters."""

import json
import logging
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app import models, services
from app.db import SessionLocal


def _admin(db):
    return db.scalar(select(models.User).where(models.User.email == "admin@example.com"))


def _published_spot(db):
    return db.scalar(
        select(models.Spot)
        .join(models.Spot.access_groups)
        .where(
            models.Spot.is_published.is_(True),
            models.Spot.existence_status == "ada",
            models.AccessGroup.code == "umum",
        )
        .limit(1)
    )


def test_unique_slug_appends_incrementing_suffix_on_collision():
    with SessionLocal() as db:
        seed = db.scalar(select(models.Venue).where(models.Venue.slug == "mall-demo-selatan"))
        extra = models.Venue(
            name="Venue Slug Bentrok",
            slug="mall-demo-selatan-2",
            category="mall",
            address="Jl. Uji Slug 2",
            admin_city="Jakarta Pusat",
            latitude=-6.2,
            longitude=106.8,
        )
        db.add(extra)
        db.flush()

        assert services.unique_slug(db, models.Venue, seed.slug) == "mall-demo-selatan-3"
        db.rollback()


def test_format_and_parse_helpers_cover_empty_and_date_inputs():
    assert services.format_decimal_id(None) == "-"
    assert services.format_decimal_id(4.5) == "4,5"
    assert services.parse_date(date(2026, 1, 2)) == date(2026, 1, 2)
    assert services.parse_date("2026-01-02") == date(2026, 1, 2)


def test_coordinate_accepts_decimal_comma_and_rejects_text():
    assert services._coordinate("-6,2", "lintang") == -6.2
    with pytest.raises(ValueError, match="Koordinat lintang tidak valid"):
        services._coordinate("bukan-angka", "lintang")
    with pytest.raises(ValueError, match="Koordinat bujur tidak valid"):
        services._coordinate(None, "bujur")


def test_summary_helpers_handle_empty_inputs_and_missing_chair_type():
    with SessionLocal() as db:
        assert services._approved_scores(db, []) == []
        assert services._public_placements_for_types(db, []) == []
        assert services.rating_summaries_for_types(db, []) == {}
        assert services.rating_summary_for_placement(db, SimpleNamespace(chair_type=None)) == []


def test_purge_stale_staged_photos_warns_when_file_cannot_be_removed(monkeypatch, caplog):
    class BrokenPath:
        def unlink(self, missing_ok=False):
            raise OSError("disk locked")

    monkeypatch.setattr(services, "upload_path", lambda name: BrokenPath())

    with SessionLocal() as db:
        admin = _admin(db)
        change = models.ChangeRequest(
            submitter_id=admin.id,
            kind="create_location",
            payload_json="{}",
            status="submitted",
            staged_photo_name="staged-layanan-uji-hapus.jpg",
            created_at=datetime(2020, 1, 1, tzinfo=UTC),
        )
        db.add(change)
        db.commit()

        try:
            with caplog.at_level(logging.WARNING, logger="kpf"):
                removed = services.purge_stale_staged_photos(db, 30)

            assert removed >= 1
            db.refresh(change)
            assert change.staged_photo_name is None
            assert "Gagal menghapus foto usulan kedaluwarsa" in caplog.text
        finally:
            db.delete(change)
            db.commit()


def test_purge_stale_staged_photos_drops_unsafe_name_without_crashing():
    with SessionLocal() as db:
        admin = _admin(db)
        change = models.ChangeRequest(
            submitter_id=admin.id,
            kind="create_location",
            payload_json="{}",
            status="submitted",
            staged_photo_name="../tidak-aman.jpg",
            created_at=datetime(2020, 1, 1, tzinfo=UTC),
        )
        db.add(change)
        db.commit()
        change_id = change.id

        try:
            removed = services.purge_stale_staged_photos(db, 30)

            assert removed >= 1
            assert db.get(models.ChangeRequest, change_id).staged_photo_name is None
        finally:
            leftover = db.get(models.ChangeRequest, change_id)
            if leftover is not None:
                db.delete(leftover)
                db.commit()


def test_apply_create_location_creates_named_brand_type_operator_and_photo():
    with SessionLocal() as db:
        admin = _admin(db)
        payload = {
            "venue": {
                "name": "Venue Layanan Uji",
                "category": "mall",
                "address": "Jl. Layanan 1",
                "admin_city": "Jakarta Pusat",
                "latitude": "-6.2",
                "longitude": "106.8",
            },
            "spot": {
                "name": "Titik Layanan Uji",
                "floor": "2",
                "zone_landmark": "Dekat lift",
                "existence_status": "ada",
                "access_groups": ["umum"],
            },
            "placement": {
                "brand_name": "Merek Layanan Uji",
                "chair_type_name": "Tipe Layanan Uji",
                "operator_name": "Operator Layanan Uji",
                "quantity": "2",
                "payment_methods": ["qris"],
            },
            "verification": {"checked_date": "2026-11-01"},
            "photo": {"caption": "Foto uji"},
        }
        change = models.ChangeRequest(
            submitter_id=admin.id,
            kind="create_location",
            payload_json=json.dumps(payload),
            status="submitted",
            staged_photo_name="staged-layanan-uji.jpg",
        )
        db.add(change)
        db.flush()

        spot, placement = services.apply_create_location(db, change, admin)
        db.flush()

        assert placement.brand.name == "Merek Layanan Uji"
        assert placement.brand.slug == "merek-layanan-uji"
        assert placement.chair_type.name == "Tipe Layanan Uji"
        assert placement.chair_type.brand_id == placement.brand.id
        assert len(placement.chair_type.body_areas) == db.scalar(
            select(func.count()).select_from(models.BodyArea)
        )
        assert placement.operator.name == "Operator Layanan Uji"
        photo = db.scalar(
            select(models.Photo).where(models.Photo.storage_name == "staged-layanan-uji.jpg")
        )
        assert photo is not None
        assert photo.status == "approved"
        assert photo.caption == "Foto uji"

        # A second placement with the same names reuses the existing brand/type.
        reused = services._create_placement(
            db,
            spot.id,
            {"brand_name": "Merek Layanan Uji", "chair_type_name": "Tipe Layanan Uji"},
            date(2026, 11, 1),
        )
        db.flush()
        assert reused.brand.id == placement.brand.id
        assert reused.chair_type.id == placement.chair_type.id
        db.rollback()


def test_apply_create_location_rejects_missing_existing_venue():
    with SessionLocal() as db:
        admin = _admin(db)
        payload = {
            "venue": {"existing_venue_id": "venue-tidak-ada"},
            "spot": {
                "name": "Titik Venue Lama Hilang",
                "floor": "1",
                "zone_landmark": "Dekat pintu",
            },
            "placement": {},
            "verification": {"checked_date": "2026-11-01"},
        }
        change = models.ChangeRequest(
            submitter_id=admin.id,
            kind="create_location",
            payload_json=json.dumps(payload),
            status="submitted",
        )
        db.add(change)
        db.flush()

        with pytest.raises(ValueError, match="Venue lama yang dipilih tidak ditemukan"):
            services.apply_create_location(db, change, admin)
        db.rollback()


def test_apply_create_location_attaches_spot_to_existing_venue():
    with SessionLocal() as db:
        admin = _admin(db)
        venue = db.scalar(select(models.Venue).where(models.Venue.slug == "mall-demo-selatan"))
        payload = {
            "venue": {"existing_venue_id": venue.id},
            "spot": {
                "name": "Titik Venue Lama Uji",
                "floor": "4",
                "zone_landmark": "Dekat tangga",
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
        db.flush()

        spot, _ = services.apply_create_location(db, change, admin)
        assert spot.venue_id == venue.id
        db.rollback()


def test_apply_spot_update_rejects_missing_target_and_stale_version():
    with SessionLocal() as db:
        admin = _admin(db)
        missing = SimpleNamespace(
            payload_json="{}", target_spot=None, base_version=None, target_spot_id=None
        )
        with pytest.raises(ValueError, match="Target titik tidak ditemukan"):
            services.apply_spot_update(db, missing, admin, "lapangan")

        spot = _published_spot(db)
        stale = SimpleNamespace(
            payload_json=json.dumps({"changes": {}}),
            target_spot=spot,
            target_spot_id=spot.id,
            base_version=spot.version + 1,
            id="stale-request",
            submitter_id=admin.id,
        )
        with pytest.raises(ValueError, match="sudah berubah"):
            services.apply_spot_update(db, stale, admin, "lapangan")
        db.rollback()


def test_apply_spot_update_records_field_public_change_events():
    with SessionLocal() as db:
        admin = _admin(db)
        spot = _published_spot(db)
        change = models.ChangeRequest(
            submitter_id=admin.id,
            kind="spot_update",
            target_spot_id=spot.id,
            payload_json=json.dumps({"changes": {"existence_status": "tidak_ada"}}),
            status="submitted",
            change_kind="lapangan",
        )
        db.add(change)
        db.flush()
        services.apply_spot_update(db, change, admin, "lapangan")
        db.flush()
        event = db.scalar(
            select(models.PublicChangeEvent).where(
                models.PublicChangeEvent.change_request_id == change.id
            )
        )
        assert event is not None
        assert "sudah tidak ada" in event.summary
        db.rollback()

    with SessionLocal() as db:
        admin = _admin(db)
        spot = _published_spot(db)
        change = models.ChangeRequest(
            submitter_id=admin.id,
            kind="spot_update",
            target_spot_id=spot.id,
            payload_json=json.dumps({"changes": {"access_notes": "Catatan uji"}}),
            status="submitted",
            change_kind="lapangan",
        )
        db.add(change)
        db.flush()
        services.apply_spot_update(db, change, admin, "lapangan")
        db.flush()
        event = db.scalar(
            select(models.PublicChangeEvent).where(
                models.PublicChangeEvent.change_request_id == change.id
            )
        )
        assert event is not None
        assert "catatan akses" in event.summary
        db.rollback()


def test_apply_spot_update_creates_approved_photo_from_staged_upload():
    with SessionLocal() as db:
        admin = _admin(db)
        spot = _published_spot(db)
        submitter = db.scalar(select(models.User).where(models.User.role == "data_entry"))
        change = models.ChangeRequest(
            submitter_id=submitter.id,
            kind="spot_update",
            target_spot_id=spot.id,
            payload_json=json.dumps(
                {
                    "changes": {"access_notes": "Catatan dengan foto"},
                    "photo": {
                        "original_name": "patokan.png",
                        "intended_use": "publik",
                        "caption": "Foto patokan baru",
                        "license_note": "Foto sendiri",
                    },
                }
            ),
            status="submitted",
            staged_photo_name="staged-spot-update-photo.png",
        )
        db.add(change)
        db.flush()

        services.apply_spot_update(db, change, admin, "koreksi")
        db.flush()

        photo = db.scalar(
            select(models.Photo).where(models.Photo.storage_name == "staged-spot-update-photo.png")
        )
        assert photo is not None
        assert photo.spot_id == spot.id
        assert photo.status == "approved"
        assert photo.intended_use == "publik"
        assert photo.caption == "Foto patokan baru"
        assert photo.license_note == "Foto sendiri"
        assert photo.original_name == "patokan.png"
        assert photo.uploaded_by_id == submitter.id
        db.rollback()


def test_create_placement_rejects_unknown_and_mismatched_brand_links():
    with SessionLocal() as db:
        spot = _published_spot(db)
        chair_type = db.scalar(
            select(models.ChairType).where(models.ChairType.name == "Tipe Punggung Satu")
        )
        other_brand = db.scalar(
            select(models.Brand).where(models.Brand.name == "Merk Nusantara (Contoh)")
        )
        with pytest.raises(ValueError, match="Brand yang dipilih tidak ditemukan"):
            services._create_placement(
                db,
                spot.id,
                {"brand_id": "brand-tidak-ada"},
                date(2026, 11, 1),
            )
        with pytest.raises(ValueError, match="Tipe kursi yang dipilih tidak ditemukan"):
            services._create_placement(
                db,
                spot.id,
                {"chair_type_id": "tipe-tidak-ada"},
                date(2026, 11, 1),
            )
        with pytest.raises(ValueError, match="Tipe kursi tidak sesuai dengan brand"):
            services._create_placement(
                db,
                spot.id,
                {"brand_id": other_brand.id, "chair_type_id": chair_type.id},
                date(2026, 11, 1),
            )

        type_only = services._create_placement(
            db, spot.id, {"chair_type_id": chair_type.id}, date(2026, 11, 1)
        )
        assert type_only.brand_id == chair_type.brand_id
        assert type_only.chair_type_id == chair_type.id
        db.rollback()


def test_create_placement_rejects_invalid_bounded_numeric_fields():
    with SessionLocal() as db:
        spot = _published_spot(db)
        cases = (
            ("quantity", "2147483648"),
            ("price_idr", "-1"),
            ("duration_minutes", "bukan-angka"),
        )
        for field_name, raw_value in cases:
            with pytest.raises(
                ValueError, match=f"Kolom {field_name} harus berupa bilangan bulat yang valid"
            ):
                services._create_placement(db, spot.id, {field_name: raw_value}, date(2026, 11, 1))
        db.rollback()


def test_text_field_limits_accept_boundary_values_and_reject_overflow():
    assert services.validate_text_fields({"name": "x" * 200, "district": None}, "venue") is None
    with pytest.raises(ValueError, match="Kolom name maksimal 200 karakter"):
        services.validate_text_fields({"name": "x" * 201}, "venue")


@pytest.mark.parametrize("intended_use", ["nilai-asing", ["publik"]])
def test_validate_create_location_payload_rejects_unknown_photo_intended_use(intended_use):
    with pytest.raises(ValueError, match="Tujuan foto tidak dikenali"):
        services.validate_create_location_payload({"photo": {"intended_use": intended_use}})


@pytest.mark.parametrize(
    "intended_use", ["", "bukti_internal", "bukti_internal_dan_publik", "publik"]
)
def test_validate_create_location_payload_accepts_supported_photo_intended_use(intended_use):
    payload = {"photo": {"intended_use": intended_use}}
    assert services.validate_create_location_payload(payload) is None


def test_validate_spot_update_payload_accepts_optional_photo_and_rejects_invalid_values():
    assert services.validate_spot_update_payload({"changes": {}}) is None
    for intended_use in ("", "bukti_internal", "bukti_internal_dan_publik", "publik"):
        assert (
            services.validate_spot_update_payload(
                {"changes": {}, "photo": {"intended_use": intended_use, "caption": "Foto"}}
            )
            is None
        )
    for intended_use in ("nilai-asing", ["publik"]):
        with pytest.raises(ValueError, match="Tujuan foto tidak dikenali"):
            services.validate_spot_update_payload(
                {"changes": {}, "photo": {"intended_use": intended_use}}
            )
    with pytest.raises(ValueError, match="Kolom caption maksimal 300 karakter"):
        services.validate_spot_update_payload({"changes": {}, "photo": {"caption": "x" * 301}})


@pytest.mark.parametrize(
    ("validator", "payload"),
    [
        (services.validate_create_location_payload, []),
        (services.validate_create_location_payload, {"venue": ["bukan"]}),
        (services.validate_create_location_payload, {"photo": "publik"}),
        (services.validate_spot_update_payload, []),
        (services.validate_spot_update_payload, {"changes": "bukan"}),
        (services.validate_spot_update_payload, {"changes": {}, "photo": "publik"}),
        (services.validate_placement_change_payload, []),
        (services.validate_placement_change_payload, {"action": "replace", "replacement": ["x"]}),
        (services.validate_placement_change_payload, {"action": ["close"]}),
    ],
)
def test_payload_validators_reject_malformed_sections(validator, payload):
    with pytest.raises(ValueError, match="Format data usulan tidak valid|tidak dikenali"):
        validator(payload)


@pytest.mark.parametrize(
    ("validator", "payload", "message"),
    [
        (
            services.validate_create_location_payload,
            {"venue": {"category": "kategori_asing"}},
            "Kategori venue tidak dikenali",
        ),
        (
            services.validate_create_location_payload,
            {"spot": {"existence_status": "mungkin"}},
            "Status keberadaan tidak dikenali",
        ),
        (
            services.validate_create_location_payload,
            {"placement": {"cost_type": "bonus"}},
            "Jenis biaya tidak dikenali",
        ),
        (
            services.validate_create_location_payload,
            {"placement": {"tariff_type": "jam"}},
            "Tipe tarif tidak dikenali",
        ),
        (
            services.validate_create_location_payload,
            {"placement": {"payment_methods": ["qris", "kode_asing"]}},
            "Metode pembayaran tidak dikenali",
        ),
        (
            services.validate_create_location_payload,
            {"placement": {"payment_methods": "qris"}},
            "Format metode pembayaran tidak valid",
        ),
        (
            services.validate_create_location_payload,
            {"verification": {"check_method": "ngawur"}},
            "Metode pemeriksaan tidak dikenali",
        ),
        (
            services.validate_create_location_payload,
            {"verification": {"confidence": "ngawur"}},
            "Tingkat keyakinan tidak dikenali",
        ),
        (
            services.validate_spot_update_payload,
            {"changes": {"existence_status": "mungkin"}},
            "Status keberadaan tidak dikenali",
        ),
        (
            services.validate_spot_update_payload,
            {"check_method": "ngawur"},
            "Metode pemeriksaan tidak dikenali",
        ),
        (
            services.validate_spot_update_payload,
            {"confidence": "ngawur"},
            "Tingkat keyakinan tidak dikenali",
        ),
        (
            services.validate_placement_change_payload,
            {"action": "replace", "replacement": {"cost_type": "bonus"}},
            "Jenis biaya tidak dikenali",
        ),
        (
            services.validate_placement_change_payload,
            {"action": "replace", "replacement": {"tariff_type": "jam"}},
            "Tipe tarif tidak dikenali",
        ),
        (
            services.validate_placement_change_payload,
            {"action": "replace", "replacement": {"payment_methods": ["kode_asing"]}},
            "Metode pembayaran tidak dikenali",
        ),
        (
            services.validate_placement_change_payload,
            {"action": "replace", "replacement": {"payment_methods": "qris"}},
            "Format metode pembayaran tidak valid",
        ),
    ],
)
def test_payload_validators_reject_unknown_enums(validator, payload, message):
    with pytest.raises(ValueError, match=message):
        validator(payload)


def test_payload_validators_reject_invalid_and_future_dates():
    future = (date.today() + timedelta(days=1)).isoformat()
    date_cases = [
        (
            services.validate_create_location_payload,
            {"verification": {"checked_date": "bukan-tanggal"}},
            "Tanggal pemeriksaan tidak valid",
        ),
        (
            services.validate_create_location_payload,
            {"verification": {"source_published_date": "bukan-tanggal"}},
            "Tanggal terbit sumber tidak valid",
        ),
        (
            services.validate_create_location_payload,
            {"verification": {"checked_date": future}},
            "Tanggal pemeriksaan tidak boleh berada di masa depan",
        ),
        (
            services.validate_create_location_payload,
            {"verification": {"source_published_date": future}},
            "Tanggal terbit sumber tidak boleh berada di masa depan",
        ),
        (
            services.validate_spot_update_payload,
            {"checked_date": "bukan-tanggal"},
            "Tanggal pemeriksaan tidak valid",
        ),
        (
            services.validate_spot_update_payload,
            {"checked_date": future},
            "Tanggal pemeriksaan tidak boleh berada di masa depan",
        ),
        (
            services.validate_placement_change_payload,
            {"action": "close", "effective_to": "bukan-tanggal"},
            "Tanggal berakhir tidak valid",
        ),
    ]
    for validator, payload, message in date_cases:
        with pytest.raises(ValueError, match=message):
            validator(payload)


def test_apply_proposal_rejects_invalid_stored_enum():
    with SessionLocal() as db:
        admin = _admin(db)
        spot = _published_spot(db)
        change = SimpleNamespace(
            payload_json=json.dumps({"changes": {"existence_status": "mungkin"}}),
            target_spot=spot,
            base_version=None,
            id="req-enum",
            submitter_id=admin.id,
        )
        with pytest.raises(ValueError, match="Status keberadaan tidak dikenali"):
            services.apply_spot_update(db, change, admin, "lapangan")
        db.rollback()


def test_apply_create_location_rejects_unpublished_existing_venue():
    with SessionLocal() as db:
        admin = _admin(db)
        venue = db.scalar(select(models.Venue).where(models.Venue.slug == "mall-demo-selatan"))
        venue.is_published = False
        db.flush()
        payload = {
            "venue": {"existing_venue_id": venue.id},
            "spot": {
                "name": "Titik Venue Tersembunyi",
                "floor": "1",
                "zone_landmark": "Dekat pintu",
                "existence_status": "ada",
                "access_groups": ["umum"],
            },
            "placement": {},
            "verification": {"checked_date": "2026-11-01"},
        }
        change = models.ChangeRequest(
            submitter_id=admin.id,
            kind="create_location",
            payload_json=json.dumps(payload),
            status="submitted",
        )
        db.add(change)
        db.flush()
        with pytest.raises(ValueError, match="Venue lama yang dipilih sudah tidak dipublikasikan"):
            services.apply_create_location(db, change, admin)
        db.rollback()


def test_validate_text_fields_rejects_non_mapping():
    with pytest.raises(ValueError, match="Format data usulan tidak valid"):
        services.validate_text_fields(["bukan"], "venue")


@pytest.mark.parametrize("codes", ["umum", {"umum": True}, 3])
def test_resolve_access_groups_rejects_non_list(codes):
    with SessionLocal() as db, pytest.raises(ValueError, match="wajib berupa daftar"):
        services._resolve_access_groups(db, codes)


def test_apply_create_location_rejects_missing_required_fields():
    with SessionLocal() as db:
        admin = _admin(db)
        change = SimpleNamespace(
            payload_json=json.dumps({"venue": {}, "spot": {}}),
            id="req-kurang",
            submitter_id=admin.id,
            staged_photo_name=None,
        )
        with pytest.raises(ValueError, match="wajib dilengkapi"):
            services.apply_create_location(db, change, admin)
        db.rollback()


def test_apply_create_location_rejects_blank_spot_fields():
    with SessionLocal() as db:
        admin = _admin(db)
        change = SimpleNamespace(
            payload_json=json.dumps(
                {
                    "venue": {
                        "name": "Venue Titik Uji",
                        "category": "mall",
                        "address": "Jl. Titik Uji",
                        "admin_city": "Jakarta Pusat",
                        "latitude": "-6.2",
                        "longitude": "106.8",
                    },
                    "spot": {"name": "", "floor": " ", "zone_landmark": None},
                }
            ),
            id="req-titik",
            submitter_id=admin.id,
            staged_photo_name=None,
        )
        with pytest.raises(
            ValueError, match="Data titik wajib dilengkapi: name, floor, zone_landmark"
        ):
            services.apply_create_location(db, change, admin)
        db.rollback()


def test_searchable_expression_uses_dialect_appropriate_string_aggregate():
    from sqlalchemy import select
    from sqlalchemy.dialects import postgresql, sqlite

    sqlite_sql = str(
        select(services._searchable_expression("sqlite")).compile(dialect=sqlite.dialect())
    )
    postgres_sql = str(
        select(services._searchable_expression("postgresql")).compile(dialect=postgresql.dialect())
    )
    assert "group_concat(" in sqlite_sql
    assert "string_agg(" in postgres_sql


def test_create_placement_rejects_non_list_payment_methods():
    with SessionLocal() as db:
        spot = _published_spot(db)
        with pytest.raises(ValueError, match="metode pembayaran"):
            services._create_placement(db, spot.id, {"payment_methods": "qris"}, date(2026, 11, 1))
        db.rollback()


@pytest.mark.parametrize(
    ("section", "field_name", "max_length"),
    [
        ("venue", "name", 200),
        ("spot", "floor", 50),
        ("placement", "quantity_basis", 50),
        ("verification", "source_url", 600),
        ("photo", "license_note", 400),
    ],
)
def test_apply_create_location_rejects_oversized_text_fields(section, field_name, max_length):
    with SessionLocal() as db:
        admin = _admin(db)
        payload = {
            "venue": {
                "name": "Venue Teks Uji",
                "category": "mall",
                "address": "Jl. Teks Uji",
                "admin_city": "Jakarta Pusat",
                "latitude": "-6.2",
                "longitude": "106.8",
            },
            "spot": {
                "name": "Titik Teks Uji",
                "floor": "1",
                "zone_landmark": "Dekat teks",
                "existence_status": "ada",
                "access_groups": ["umum"],
            },
            "placement": {},
            "verification": {"checked_date": "2026-11-01"},
            "photo": {},
        }
        payload[section][field_name] = "x" * (max_length + 1)
        change = models.ChangeRequest(
            submitter_id=admin.id,
            kind="create_location",
            payload_json=json.dumps(payload),
            status="submitted",
        )
        db.add(change)
        db.flush()

        with pytest.raises(ValueError, match=f"Kolom {field_name} maksimal {max_length} karakter"):
            services.apply_create_location(db, change, admin)
        db.rollback()


@pytest.mark.parametrize(
    ("payload_key", "field_name", "max_length"),
    [
        ("changes", "zone_landmark", 300),
        ("payload", "source_title", 300),
    ],
)
def test_apply_spot_update_rejects_oversized_text_fields(payload_key, field_name, max_length):
    with SessionLocal() as db:
        admin = _admin(db)
        spot = _published_spot(db)
        payload = {"changes": {}}
        if payload_key == "changes":
            payload["changes"][field_name] = "x" * (max_length + 1)
        else:
            payload[field_name] = "x" * (max_length + 1)
        change = models.ChangeRequest(
            submitter_id=admin.id,
            kind="spot_update",
            target_spot_id=spot.id,
            payload_json=json.dumps(payload),
            status="submitted",
        )
        db.add(change)
        db.flush()

        with pytest.raises(ValueError, match=f"Kolom {field_name} maksimal {max_length} karakter"):
            services.apply_spot_update(db, change, admin, "lapangan")
        db.rollback()


def test_every_proposal_apply_path_rejects_oversized_text_fields():
    with SessionLocal() as db:
        admin = _admin(db)
        spot = _published_spot(db)
        placement = db.scalar(
            select(models.Placement)
            .where(models.Placement.effective_to.is_(None), models.Placement.is_published.is_(True))
            .limit(1)
        )
        placement_request = SimpleNamespace(
            payload_json=json.dumps(
                {
                    "placement_id": placement.id,
                    "action": "replace",
                    "effective_to": "2026-12-31",
                    "replacement": {"brand_name": "x" * 121},
                }
            ),
            target_spot_id=None,
            id="req-teks",
        )
        with pytest.raises(ValueError, match="Kolom brand_name maksimal 120 karakter"):
            services.apply_placement_change(db, placement_request, admin)
        db.rollback()

        spot = _published_spot(db)
        with pytest.raises(ValueError, match="Kolom operator_name maksimal 150 karakter"):
            services._create_placement(db, spot.id, {"operator_name": "x" * 151}, date(2026, 11, 1))
        db.rollback()

        spot = _published_spot(db)
        with pytest.raises(ValueError, match="Kolom payment_methods maksimal 300 karakter"):
            services._create_placement(
                db, spot.id, {"payment_methods": ["qris"] * 76}, date(2026, 11, 1)
            )
        db.rollback()


def test_apply_placement_change_rejects_invalid_payloads():
    with SessionLocal() as db:
        admin = _admin(db)
        placement = db.scalar(
            select(models.Placement)
            .where(models.Placement.effective_to.is_(None), models.Placement.is_published.is_(True))
            .limit(1)
        )

        def request(payload: dict, target_spot_id=None):
            return SimpleNamespace(
                payload_json=json.dumps(payload), target_spot_id=target_spot_id, id="req-uji"
            )

        with pytest.raises(ValueError, match="Penempatan tidak ditemukan"):
            services.apply_placement_change(
                db, request({"placement_id": "tidak-ada", "action": "close"}), admin
            )

        other_spot = db.scalar(select(models.Spot).where(models.Spot.id != placement.spot_id))
        with pytest.raises(ValueError, match="tidak sesuai dengan titik target"):
            services.apply_placement_change(
                db,
                request(
                    {
                        "placement_id": placement.id,
                        "action": "close",
                        "effective_to": "2026-12-31",
                    },
                    target_spot_id=other_spot.id,
                ),
                admin,
            )

        with pytest.raises(ValueError, match="tidak dikenali"):
            services.apply_placement_change(
                db,
                request(
                    {
                        "placement_id": placement.id,
                        "action": "rename",
                        "effective_to": "2026-12-31",
                    }
                ),
                admin,
            )

        with pytest.raises(ValueError, match="Tanggal berakhir tidak valid"):
            services.apply_placement_change(
                db, request({"placement_id": placement.id, "action": "close"}), admin
            )

        with pytest.raises(ValueError, match="Brand yang dipilih tidak ditemukan"):
            services.apply_placement_change(
                db,
                request(
                    {
                        "placement_id": placement.id,
                        "action": "replace",
                        "effective_to": "2026-12-31",
                        "replacement": {"brand_id": "brand-tidak-ada"},
                    }
                ),
                admin,
            )
        db.rollback()
        placement = db.get(models.Placement, placement.id)

        placement.effective_to = date(2026, 1, 1)
        with pytest.raises(ValueError, match="sudah berakhir"):
            services.apply_placement_change(
                db,
                request(
                    {
                        "placement_id": placement.id,
                        "action": "close",
                        "effective_to": "2026-12-31",
                    }
                ),
                admin,
            )
        db.rollback()


def test_apply_proposal_rejects_unpublished_target():
    with SessionLocal() as db:
        admin = _admin(db)
        spot = _published_spot(db)
        spot.is_published = False
        db.flush()
        change = SimpleNamespace(
            payload_json=json.dumps({"changes": {}}),
            target_spot=spot,
            base_version=None,
            id="req-titik-unpublished",
            submitter_id=admin.id,
        )
        with pytest.raises(ValueError, match="tidak dipublikasikan"):
            services.apply_spot_update(db, change, admin, "lapangan")
        db.rollback()

    with SessionLocal() as db:
        admin = _admin(db)
        placement = db.scalar(
            select(models.Placement)
            .where(models.Placement.effective_to.is_(None), models.Placement.is_published.is_(True))
            .limit(1)
        )
        placement.is_published = False
        db.flush()
        request = SimpleNamespace(
            payload_json=json.dumps(
                {
                    "placement_id": placement.id,
                    "action": "close",
                    "effective_to": "2026-12-31",
                }
            ),
            target_spot_id=placement.spot_id,
            id="req-penempatan-unpublished",
        )
        with pytest.raises(ValueError, match="tidak dipublikasikan"):
            services.apply_placement_change(db, request, admin)
        db.rollback()


def test_placement_effective_dates_govern_activity_and_public_queries():
    today = date.today()
    with SessionLocal() as db:
        venue = db.scalar(select(models.Venue).where(models.Venue.slug == "mall-demo-selatan"))
        chair_type = db.scalar(
            select(models.ChairType).where(models.ChairType.name == "Tipe Punggung Satu")
        )
        group = db.scalar(select(models.AccessGroup).where(models.AccessGroup.code == "umum"))
        spot = models.Spot(
            venue_id=venue.id,
            name="Titik Masa Berlaku Uji",
            slug="titik-masa-berlaku-uji",
            floor="8",
            zone_landmark="Dekat uji tanggal",
            access_groups=[group],
            is_published=True,
        )
        future_only_spot = models.Spot(
            venue_id=venue.id,
            name="Titik Masa Depan Uji",
            slug="titik-masa-depan-uji",
            floor="8",
            zone_landmark="Dekat uji tanggal depan",
            access_groups=[group],
            is_published=True,
        )
        db.add_all([spot, future_only_spot])
        db.flush()
        future = models.Placement(
            spot_id=spot.id,
            brand_id=chair_type.brand_id,
            chair_type_id=chair_type.id,
            effective_from=today + timedelta(days=1),
            is_published=True,
        )
        current = models.Placement(
            spot_id=spot.id,
            brand_id=chair_type.brand_id,
            chair_type_id=chair_type.id,
            effective_from=today,
            is_published=True,
        )
        ended = models.Placement(
            spot_id=spot.id,
            brand_id=chair_type.brand_id,
            chair_type_id=chair_type.id,
            effective_to=today - timedelta(days=1),
            is_published=True,
        )
        future_only = models.Placement(
            spot_id=future_only_spot.id,
            brand_id=chair_type.brand_id,
            chair_type_id=chair_type.id,
            effective_from=today + timedelta(days=1),
            is_published=True,
        )
        db.add_all([future, current, ended, future_only])
        db.flush()

        assert services.active_placements(spot) == [current]
        public_ids = [p.id for p in services._public_placements_for_types(db, [chair_type.id])]
        assert current.id in public_ids
        assert future.id not in public_ids
        assert ended.id not in public_ids
        by_brand = services.filter_spots(
            db, {"q": "Titik Masa Depan Uji", "brand_id": chair_type.brand_id}
        )
        assert future_only_spot.id not in [item.id for item in by_brand.spots]
        db.rollback()


def test_filter_spots_filters_city_and_category():
    with SessionLocal() as db:
        spot = _published_spot(db)
        city = spot.venue.admin_city
        category = spot.venue.category

        by_city = services.filter_spots(db, {"city": city})
        assert spot.id in [item.id for item in by_city.spots]
        assert all(item.venue.admin_city == city for item in by_city.spots)

        by_category = services.filter_spots(db, {"category": category})
        assert spot.id in [item.id for item in by_category.spots]
        assert all(item.venue.category == category for item in by_category.spots)

        none_match = services.filter_spots(db, {"city": "Kota Fiktif 999"})
        assert none_match.spots == []


def test_filter_spots_ignores_unparsable_min_qty_and_invalid_coordinates():
    with SessionLocal() as db:
        baseline = services.filter_spots(db, {})
        assert baseline.spots

        invalid_qty = services.filter_spots(db, {"min_qty": "banyak"})
        assert [item.id for item in invalid_qty.spots] == [item.id for item in baseline.spots]
        assert invalid_qty.hidden_unknown_qty == 0

        bad_coords = services.filter_spots(db, {"lat": "utara", "lng": "timur"})
        assert [item.id for item in bad_coords.spots] == [item.id for item in baseline.spots]
        assert bad_coords.distances == {}


def test_filter_spots_counts_spots_hidden_by_unknown_quantity():
    with SessionLocal() as db:
        venue = db.scalar(select(models.Venue).where(models.Venue.slug == "mall-demo-selatan"))
        group = db.scalar(select(models.AccessGroup).where(models.AccessGroup.code == "umum"))
        spot = models.Spot(
            venue_id=venue.id,
            name="Titik Kuantitas Kosong Uji",
            slug="titik-kuantitas-kosong-uji",
            floor="9",
            zone_landmark="Dekat patokan kuantitas",
            access_groups=[group],
            is_published=True,
        )
        db.add(spot)
        db.flush()
        db.add(
            models.Placement(
                spot_id=spot.id,
                quantity=None,
                effective_from=date(2026, 11, 1),
                is_published=True,
            )
        )
        db.flush()

        result = services.filter_spots(db, {"q": "kuantitas kosong uji", "min_qty": "5"})

        assert result.spots == []
        assert result.hidden_unknown_qty == 1
        db.rollback()


def test_filter_spots_q_matches_active_placement_names_and_skips_future():
    with SessionLocal() as db:
        group = db.scalar(select(models.AccessGroup).where(models.AccessGroup.code == "umum"))
        venue = models.Venue(
            name="Venue Pencarian SQL",
            slug="venue-pencarian-sql",
            category="mall",
            address="Jl. Pencarian 1",
            admin_city="Jakarta Pusat",
            latitude=-6.2,
            longitude=106.8,
            is_published=True,
        )
        brand = models.Brand(name="Merek Pencarian Unik", slug="merek-pencarian-unik")
        chair_type = models.ChairType(
            brand=brand, name="Tipe Pencarian Unik", slug="tipe-pencarian-unik"
        )
        operator = models.Operator(name="Operator Pencarian Unik")
        future_brand = models.Brand(name="Merek Masa Depan Unik", slug="merek-masa-depan-unik")
        future_type = models.ChairType(
            brand=future_brand, name="Tipe Masa Depan Unik", slug="tipe-masa-depan-unik"
        )
        db.add_all([venue, brand, chair_type, operator, future_brand, future_type])
        db.flush()
        spot = models.Spot(
            venue_id=venue.id,
            name="Titik Pencarian Penempatan",
            slug="titik-pencarian-penempatan",
            floor="12",
            zone_landmark="Dekat patokan pencarian",
            access_groups=[group],
            is_published=True,
        )
        future_spot = models.Spot(
            venue_id=venue.id,
            name="Titik Masa Depan Penempatan",
            slug="titik-masa-depan-penempatan",
            floor="13",
            zone_landmark="Dekat patokan masa depan",
            access_groups=[group],
            is_published=True,
        )
        db.add_all([spot, future_spot])
        db.flush()
        db.add(
            models.Placement(
                spot_id=spot.id,
                brand_id=brand.id,
                chair_type_id=chair_type.id,
                operator_id=operator.id,
                effective_from=date.today(),
                is_published=True,
            )
        )
        db.add(
            models.Placement(
                spot_id=future_spot.id,
                brand_id=future_brand.id,
                chair_type_id=future_type.id,
                effective_from=date.today() + timedelta(days=1),
                is_published=True,
            )
        )
        db.flush()
        for term in (
            "merek pencarian unik",
            "tipe pencarian unik",
            "operator pencarian unik",
            "jakarta pusat titik pencarian",
        ):
            result = services.filter_spots(db, {"q": term})
            assert spot.id in [item.id for item in result.spots], term
        future_result = services.filter_spots(db, {"q": "merek masa depan unik"})
        assert future_spot.id not in [item.id for item in future_result.spots]
        db.rollback()


def test_mechanism_labels_define_supported_mechanism_codes():
    assert services.MECHANISM_LABELS == {
        "roller": "Roller",
        "kantung_udara": "Kantung udara",
        "roller_dan_kantung_udara": "Roller dan kantung udara",
        "lainnya": "Lainnya",
    }
