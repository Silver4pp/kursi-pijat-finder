import json
import logging
import math
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import and_, delete, func, literal, or_, select, update
from sqlalchemy.orm import Session, selectinload

from . import models
from .uploads import upload_path

logger = logging.getLogger("kpf")

# A rating summary (per area, local or global) is shown only once at least this
# many approved ratings back it.
RATING_VISIBILITY_MIN = 5
MAX_INTEGER_FIELD = 2_147_483_647

# Maximum lengths mirrored from the String columns in models.py. Checking them
# in the service layer keeps oversized proposal payloads from failing later on
# PostgreSQL when an admin applies the proposal.
TEXT_FIELD_LIMITS = {
    "venue": {
        "name": 200,
        "category": 50,
        "address": 400,
        "admin_city": 80,
        "district": 100,
        "opening_hours": 300,
    },
    "spot": {
        "name": 200,
        "floor": 50,
        "zone_landmark": 300,
        "recommended_entrance": 150,
        "walking_directions": 1000,
        "access_notes": 300,
        "existence_status": 20,
    },
    "spot_changes": {
        "floor": 50,
        "zone_landmark": 300,
        "recommended_entrance": 150,
        "walking_directions": 1000,
        "access_notes": 300,
        "existence_status": 20,
    },
    "placement": {
        "brand_name": 120,
        "chair_type_name": 150,
        "operator_name": 150,
        "quantity_basis": 50,
        "cost_type": 40,
        "tariff_type": 40,
        "payment_methods": 300,
    },
    "verification": {
        "source_title": 300,
        "source_url": 600,
        "source_type": 60,
        "fields_supported": 400,
        "check_method": 50,
        "confidence": 20,
        "notes": 2000,
        "research_notes": 2000,
    },
    "placement_change": {
        "notes": 2000,
    },
    "photo": {
        "original_name": 300,
        "intended_use": 40,
        "caption": 300,
        "license_note": 400,
    },
    "chair_type_body_area": {
        "mechanism": 50,
        "source_note": 300,
    },
}

MECHANISM_LABELS = {
    "roller": "Roller",
    "kantung_udara": "Kantung udara",
    "roller_dan_kantung_udara": "Roller dan kantung udara",
    "lainnya": "Lainnya",
}

PAYMENT_LABELS = {
    "uang_tunai": "Uang tunai",
    "koin": "Koin",
    "qris": "QRIS",
    "e_money": "E-money",
    "kartu_token_venue": "Kartu/token venue",
    "aplikasi_operator": "Aplikasi operator",
    "gratis": "Gratis bagi yang berhak",
}

COST_LABELS = {
    "berbayar_per_sesi": "Berbayar per sesi",
    "gratis_berhak": "Gratis bagi yang berhak mengakses",
    "termasuk_fasilitas": "Termasuk fasilitas venue",
    "belum_diketahui": "Biaya belum diketahui",
}

METHOD_LABELS = {
    "riset_online": "riset online",
    "konfirmasi_resmi": "konfirmasi resmi",
    "kunjungan": "kunjungan lapangan",
}

PHOTO_INTENDED_USES = {"bukti_internal", "bukti_internal_dan_publik", "publik"}


def slugify(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value or "")
    ascii_value = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_value).strip("-")
    return slug or "lokasi"


def unique_slug(db: Session, model, base: str, **filters) -> str:
    slug = slugify(base)[:180]
    candidate = slug
    number = 2
    while True:
        stmt = select(model).where(model.slug == candidate)
        for key, value in filters.items():
            stmt = stmt.where(getattr(model, key) == value)
        if db.scalar(stmt) is None:
            return candidate
        candidate = f"{slug}-{number}"
        number += 1


def format_rupiah(value):
    if value is None:
        return None
    return "Rp" + f"{int(value):,}".replace(",", ".")


def format_decimal_id(value):
    if value is None:
        return "-"
    return f"{value:.1f}".replace(".", ",")


def haversine_km(lat1, lon1, lat2, lon2):
    radius = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    return radius * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def parse_date(value):
    if not value:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def audit(db: Session, actor_id, entity_type, entity_id, action, details=None):
    db.add(
        models.AuditLog(
            actor_id=actor_id,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id else None,
            action=action,
            details_json=json.dumps(details or {}, ensure_ascii=False),
        )
    )


def purge_expired_auth_records(db: Session) -> int:
    """Delete expired login sessions and anonymous subjects idle for a year.

    Anonymous subjects that still own ratings are kept so moderation history
    stays intact. Returns the number of removed records.
    """
    now = datetime.now(UTC)
    cutoff = now - timedelta(days=365)
    expired_sessions = db.execute(delete(models.Session).where(models.Session.expires_at < now))
    has_ratings = (
        select(models.Rating.id)
        .where(models.Rating.anonymous_subject_id == models.AnonymousSubject.id)
        .exists()
    )
    idle_subjects = db.execute(
        delete(models.AnonymousSubject).where(
            models.AnonymousSubject.last_seen_at < cutoff,
            ~has_ratings,
        )
    )
    db.commit()
    return (expired_sessions.rowcount or 0) + (idle_subjects.rowcount or 0)


def purge_stale_staged_photos(db: Session, ttl_days: int) -> int:
    """Delete staged photos of proposals that were never reviewed.

    Files are only removed once the proposal is older than ttl_days, so an admin
    still has a window to apply a proposal that carries a photo.
    """
    cutoff = datetime.now(UTC) - timedelta(days=ttl_days)
    stale = db.scalars(
        select(models.ChangeRequest).where(
            models.ChangeRequest.staged_photo_name.is_not(None),
            models.ChangeRequest.status == "submitted",
            models.ChangeRequest.created_at < cutoff,
        )
    ).all()
    removed = 0
    for item in stale:
        name = item.staged_photo_name
        if name:
            try:
                upload_path(name).unlink(missing_ok=True)
            except HTTPException:
                # An unsafe name never pointed at a real upload; drop the reference.
                pass
            except OSError:
                logger.warning("Gagal menghapus foto usulan kedaluwarsa %s", name, exc_info=True)
        item.staged_photo_name = None
        removed += 1
    db.commit()
    return removed


def _approved_scores(db: Session, placements):
    placement_ids = [p.id for p in placements]
    if not placement_ids:
        return []
    stmt = (
        select(models.RatingAreaScore, models.Rating)
        .join(
            models.RatingVersion,
            models.RatingVersion.id == models.RatingAreaScore.rating_version_id,
        )
        .join(models.Rating, models.Rating.id == models.RatingVersion.rating_id)
        .where(
            models.Rating.placement_id.in_(placement_ids),
            models.RatingVersion.status == "approved",
            models.RatingVersion.id == models.Rating.active_version_id,
        )
    )
    return list(db.execute(stmt).all())


def summarize_scores(rows):
    grouped = defaultdict(list)
    composition = {}
    for score, rating in rows:
        grouped[score.body_area_id].append(score)
        data = composition.setdefault(
            score.body_area_id, {"account": 0, "anonymous": 0, "raters": set()}
        )
        key = (rating.id,)
        if key not in data["raters"]:
            data["raters"].add(key)
            if rating.user_id:
                data["account"] += 1
            else:
                data["anonymous"] += 1
    result = {}
    for area_id, scores in grouped.items():
        count = len(scores)
        result[area_id] = {
            "count": count,
            "average": (sum(s.stars for s in scores) / count) if count else None,
            "account_count": composition[area_id]["account"],
            "anonymous_count": composition[area_id]["anonymous"],
        }
    return result


def is_publicly_visible(spot: models.Spot, *, include_private: bool = False) -> bool:
    """Whether a spot may appear on a public page or public JSON endpoint.

    Private-only facilities (staff rooms, resident lounges) stay out of every
    public surface unless a caller explicitly opts in. Keep this as the single
    source of truth so search, detail pages, and autocomplete cannot disagree.
    """
    return bool(spot) and (include_private or not spot.is_private_only)


def _active_placement_predicates() -> list:
    """SQL predicates for published placements that are effective today."""
    today = date.today()
    return [
        models.Placement.is_published.is_(True),
        models.Placement.effective_from.is_(None) | (models.Placement.effective_from <= today),
        models.Placement.effective_to.is_(None) | (models.Placement.effective_to >= today),
    ]


def _public_placements_for_types(db: Session, chair_type_ids) -> list[models.Placement]:
    """Placements of the given chair types that public pages are allowed to show."""
    if not chair_type_ids:
        return []
    return list(
        db.scalars(
            select(models.Placement)
            .join(models.Spot)
            .join(models.Venue)
            .where(
                models.Placement.chair_type_id.in_(chair_type_ids),
                *_active_placement_predicates(),
                models.Spot.is_published.is_(True),
                models.Spot.existence_status == "ada",
                models.Venue.is_published.is_(True),
                # Private-only spots stay out of public rating summaries too.
                or_(
                    ~models.Spot.access_groups.any(),
                    models.Spot.access_groups.any(models.AccessGroup.is_private.is_(False)),
                ),
            )
        ).all()
    )


def _public_type_placements(db: Session, chair_type_id) -> list[models.Placement]:
    """Placements of one chair type that public pages are allowed to show."""
    return _public_placements_for_types(db, [chair_type_id])


def rating_summary_for_placement(db: Session, placement: models.Placement):
    """Return per-area location and same-type summaries following the 5-rater rule."""
    if not placement.chair_type:
        return []
    local = summarize_scores(_approved_scores(db, [placement]))
    type_placements = _public_type_placements(db, placement.chair_type_id)
    global_summary = summarize_scores(_approved_scores(db, type_placements))
    all_areas = {mapping.body_area_id: mapping for mapping in placement.chair_type.body_areas}
    ordered = sorted(all_areas.values(), key=lambda m: m.body_area.sort_order if m.body_area else 0)
    output = []
    empty = {"count": 0, "average": None, "account_count": 0, "anonymous_count": 0}
    for mapping in ordered:
        area_id = mapping.body_area_id
        local_data = local.get(area_id, empty)
        global_data = global_summary.get(area_id, empty)
        output.append(
            {
                "mapping": mapping,
                "area": mapping.body_area,
                "support_status": mapping.support_status,
                "local": local_data,
                "global": global_data,
                "show_local": local_data["count"] >= RATING_VISIBILITY_MIN,
                "show_global": global_data["count"] >= RATING_VISIBILITY_MIN,
            }
        )
    return output


def _type_summary_output(chair_type: models.ChairType, summary) -> list[dict]:
    """Shape a per-area summary map into the rows public templates expect."""
    empty = {"count": 0, "average": None, "account_count": 0, "anonymous_count": 0}
    output = []
    for mapping in sorted(
        chair_type.body_areas, key=lambda m: m.body_area.sort_order if m.body_area else 0
    ):
        data = summary.get(mapping.body_area_id, empty)
        output.append(
            {
                "mapping": mapping,
                "area": mapping.body_area,
                "support_status": mapping.support_status,
                "summary": data,
                "show": data["count"] >= RATING_VISIBILITY_MIN,
            }
        )
    return output


def rating_summary_for_type(db: Session, chair_type: models.ChairType):
    placements = _public_type_placements(db, chair_type.id)
    summary = summarize_scores(_approved_scores(db, placements))
    return _type_summary_output(chair_type, summary)


def rating_summaries_for_types(db: Session, chair_types) -> dict[str, list[dict]]:
    """Batch rating_summary_for_type for many types using constant query count."""
    types = list(chair_types)
    if not types:
        return {}
    placements = _public_placements_for_types(db, [item.id for item in types])
    placement_types = {placement.id: placement.chair_type_id for placement in placements}
    rows_by_type = defaultdict(list)
    for score, rating in _approved_scores(db, placements):
        type_id = placement_types.get(rating.placement_id)
        if type_id is not None:
            rows_by_type[type_id].append((score, rating))
    return {
        item.id: _type_summary_output(item, summarize_scores(rows_by_type.get(item.id, [])))
        for item in types
    }


def _coordinate(value, field: str) -> float:
    """Parse a coordinate that may use a decimal comma."""
    try:
        return float(str(value).replace(",", "."))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Koordinat {field} tidak valid") from exc


def parse_bounded_int(value, field_name: str) -> int:
    """Parse a non-negative integer that fits a 32-bit signed database column."""
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Kolom {field_name} harus berupa bilangan bulat yang valid") from exc
    if not 0 <= parsed <= MAX_INTEGER_FIELD:
        raise ValueError(f"Kolom {field_name} harus berupa bilangan bulat yang valid")
    return parsed


def validate_text_fields(values: dict, group: str) -> None:
    """Reject text values longer than the matching database column allows."""
    for field_name, max_length in TEXT_FIELD_LIMITS[group].items():
        value = values.get(field_name)
        if value is None:
            continue
        text = (
            ";".join(str(item) for item in value)
            if isinstance(value, (list, tuple))
            else str(value)
        )
        if len(text) > max_length:
            raise ValueError(f"Kolom {field_name} maksimal {max_length} karakter")


def validate_create_location_payload(payload: dict) -> None:
    for group in ("venue", "spot", "placement", "verification", "photo"):
        validate_text_fields(payload.get(group) or {}, group)
    intended_use = (payload.get("photo") or {}).get("intended_use") or "bukti_internal"
    if not isinstance(intended_use, str) or intended_use not in PHOTO_INTENDED_USES:
        raise ValueError("Tujuan foto tidak dikenali")


def validate_spot_update_payload(payload: dict) -> None:
    validate_text_fields(payload.get("changes") or {}, "spot_changes")
    validate_text_fields(payload, "verification")


def validate_placement_change_payload(payload: dict) -> None:
    validate_text_fields(payload, "placement_change")
    if payload.get("action") == "replace":
        validate_text_fields(payload.get("replacement") or {}, "placement")


def _resolve_access_groups(db: Session, codes) -> list[models.AccessGroup]:
    """Map access codes to groups and reject codes that no longer exist."""
    wanted = []
    for code in codes:
        cleaned = str(code).strip()
        if cleaned and cleaned not in wanted:
            wanted.append(cleaned)
    if not wanted:
        raise ValueError("Kelompok akses wajib diisi")
    groups = list(
        db.scalars(select(models.AccessGroup).where(models.AccessGroup.code.in_(wanted))).all()
    )
    found = {group.code for group in groups}
    missing = [code for code in wanted if code not in found]
    if missing:
        raise ValueError("Kelompok akses tidak dikenali: " + ", ".join(missing))
    return groups


def get_or_create_named(db: Session, model, name, **extra):
    if not name or not str(name).strip():
        return None
    name = str(name).strip()
    existing = db.scalar(select(model).where(model.name == name))
    if existing:
        return existing
    values = {"name": name, **extra}
    if hasattr(model, "slug"):
        values["slug"] = unique_slug(db, model, name)
    obj = model(**values)
    db.add(obj)
    db.flush()
    return obj


def validate_placement_selection(
    db: Session, brand_id: str | None, chair_type_id: str | None
) -> tuple[models.Brand | None, models.ChairType | None]:
    """Resolve optional brand/type IDs and reject unknown or mismatched pairs."""
    brand = None
    chair_type = None
    if brand_id:
        brand = db.get(models.Brand, brand_id)
        if brand is None:
            raise ValueError("Brand yang dipilih tidak ditemukan")
    if chair_type_id:
        chair_type = db.get(models.ChairType, chair_type_id)
        if chair_type is None:
            raise ValueError("Tipe kursi yang dipilih tidak ditemukan")
        if brand is not None and chair_type.brand_id != brand.id:
            raise ValueError("Tipe kursi tidak sesuai dengan brand yang dipilih")
    return brand, chair_type


def _create_placement(
    db: Session, spot_id: str, placement_data: dict, effective_from: date
) -> models.Placement:
    """Create one published placement row from a proposal payload block."""
    validate_text_fields(placement_data, "placement")
    brand, chair_type = validate_placement_selection(
        db, placement_data.get("brand_id"), placement_data.get("chair_type_id")
    )
    if brand is None and placement_data.get("brand_name"):
        brand = get_or_create_named(db, models.Brand, placement_data["brand_name"])
    if chair_type is not None:
        brand = brand or chair_type.brand
    elif brand and placement_data.get("chair_type_name"):
        type_name = str(placement_data["chair_type_name"]).strip()
        chair_type = db.scalar(
            select(models.ChairType).where(
                models.ChairType.brand_id == brand.id, models.ChairType.name == type_name
            )
        )
        if chair_type is None:
            chair_type = models.ChairType(
                brand_id=brand.id,
                name=type_name,
                slug=unique_slug(db, models.ChairType, type_name),
            )
            db.add(chair_type)
            db.flush()
            for area in db.scalars(select(models.BodyArea)).all():
                db.add(
                    models.ChairTypeBodyArea(
                        chair_type_id=chair_type.id,
                        body_area_id=area.id,
                        support_status="belum_dikonfirmasi",
                    )
                )
    operator = get_or_create_named(db, models.Operator, placement_data.get("operator_name"))

    placement = models.Placement(
        spot_id=spot_id,
        brand_id=brand.id if brand else None,
        chair_type_id=chair_type.id if chair_type else None,
        operator_id=operator.id if operator else None,
        quantity=(
            parse_bounded_int(placement_data["quantity"], "quantity")
            if placement_data.get("quantity")
            else None
        ),
        quantity_basis=placement_data.get("quantity_basis") or None,
        cost_type=placement_data.get("cost_type") or "belum_diketahui",
        tariff_type=placement_data.get("tariff_type") or None,
        price_idr=(
            parse_bounded_int(placement_data["price_idr"], "price_idr")
            if placement_data.get("price_idr")
            else None
        ),
        duration_minutes=(
            parse_bounded_int(placement_data["duration_minutes"], "duration_minutes")
            if placement_data.get("duration_minutes")
            else None
        ),
        price_is_starting_from=bool(placement_data.get("price_is_starting_from")),
        payment_methods=";".join(placement_data.get("payment_methods") or []),
        effective_from=effective_from,
        is_published=True,
    )
    db.add(placement)
    db.flush()
    return placement


def apply_create_location(db: Session, change_request: models.ChangeRequest, admin: models.User):
    payload = json.loads(change_request.payload_json)
    validate_create_location_payload(payload)
    venue_data = payload.get("venue") or {}
    venue = None
    if venue_data.get("existing_venue_id"):
        venue = db.get(models.Venue, venue_data["existing_venue_id"])
        if venue is None:
            raise ValueError("Venue lama yang dipilih tidak ditemukan")
    if venue is None:
        venue = models.Venue(
            name=venue_data["name"],
            slug=unique_slug(db, models.Venue, venue_data["name"]),
            category=venue_data["category"],
            address=venue_data["address"],
            admin_city=venue_data["admin_city"],
            district=venue_data.get("district") or None,
            latitude=_coordinate(venue_data["latitude"], "lintang"),
            longitude=_coordinate(venue_data["longitude"], "bujur"),
            opening_hours=venue_data.get("opening_hours") or None,
            is_published=True,
        )
        db.add(venue)
        db.flush()

    spot_data = payload.get("spot") or {}
    spot = models.Spot(
        venue_id=venue.id,
        name=spot_data["name"],
        slug=unique_slug(db, models.Spot, spot_data["name"], venue_id=venue.id),
        floor=spot_data["floor"],
        zone_landmark=spot_data["zone_landmark"],
        recommended_entrance=spot_data.get("recommended_entrance") or None,
        walking_directions=spot_data.get("walking_directions") or None,
        access_notes=spot_data.get("access_notes") or None,
        existence_status=spot_data.get("existence_status") or "ada",
        is_published=True,
        last_verified_at=parse_date(payload.get("verification", {}).get("checked_date")),
        verification_method=payload.get("verification", {}).get("check_method"),
    )
    access_codes = spot_data.get("access_groups") or ["umum"]
    spot.access_groups = _resolve_access_groups(db, access_codes)
    db.add(spot)
    db.flush()

    placement_data = payload.get("placement") or {}
    placement = _create_placement(
        db,
        spot.id,
        placement_data,
        parse_date(payload.get("verification", {}).get("checked_date")) or date.today(),
    )

    verification = payload.get("verification") or {}
    db.add(
        models.VerificationLog(
            spot_id=spot.id,
            placement_id=placement.id,
            checked_by_id=change_request.submitter_id,
            source_title=verification.get("source_title") or None,
            source_url=verification.get("source_url") or None,
            source_type=verification.get("source_type") or None,
            source_published_date=parse_date(verification.get("source_published_date")),
            checked_date=parse_date(verification.get("checked_date")) or date.today(),
            check_method=verification.get("check_method") or "riset_online",
            confidence=verification.get("confidence") or "sedang",
            fields_supported=verification.get("fields_supported") or None,
            notes=verification.get("research_notes") or None,
        )
    )

    photo_data = payload.get("photo") or {}
    if change_request.staged_photo_name:
        db.add(
            models.Photo(
                spot_id=spot.id,
                storage_name=change_request.staged_photo_name,
                original_name=photo_data.get("original_name"),
                intended_use=photo_data.get("intended_use") or "bukti_internal",
                caption=photo_data.get("caption") or None,
                license_note=photo_data.get("license_note") or None,
                status="approved",
                uploaded_by_id=change_request.submitter_id,
            )
        )

    audit(
        db,
        admin.id,
        "spot",
        spot.id,
        "change_request_applied",
        {"change_request_id": change_request.id},
    )
    return spot, placement


def apply_spot_update(
    db: Session, change_request: models.ChangeRequest, admin: models.User, change_kind: str
):
    payload = json.loads(change_request.payload_json)
    validate_spot_update_payload(payload)
    spot = change_request.target_spot
    if spot is None:
        raise ValueError("Target titik tidak ditemukan")
    expected_version = change_request.base_version
    if expected_version:
        if spot.version != expected_version:
            raise ValueError(
                "Data titik sudah berubah sejak usulan dibuat. Minta petugas mengajukan ulang."
            )
        result = db.execute(
            update(models.Spot)
            .where(
                models.Spot.id == spot.id,
                models.Spot.version == expected_version,
            )
            .values(version=expected_version + 1)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            raise ValueError(
                "Data titik sudah berubah sejak usulan dibuat. Minta petugas mengajukan ulang."
            )
    changes = payload.get("changes") or {}
    old = {
        "floor": spot.floor,
        "zone_landmark": spot.zone_landmark,
        "recommended_entrance": spot.recommended_entrance,
        "walking_directions": spot.walking_directions,
        "access_notes": spot.access_notes,
        "existence_status": spot.existence_status,
        "access_groups": sorted(spot.access_codes),
    }
    for name in [
        "floor",
        "zone_landmark",
        "recommended_entrance",
        "walking_directions",
        "access_notes",
        "existence_status",
    ]:
        if name in changes:
            keep_current = name in {"floor", "zone_landmark", "existence_status"}
            setattr(spot, name, changes[name] or (getattr(spot, name) if keep_current else None))
    if "access_groups" in changes:
        codes = changes["access_groups"] or ["umum"]
        spot.access_groups = _resolve_access_groups(db, codes)
    if payload.get("checked_date"):
        spot.last_verified_at = parse_date(payload["checked_date"])
    if payload.get("check_method"):
        spot.verification_method = payload["check_method"]
    if expected_version:
        spot.version = expected_version + 1
    else:
        spot.version += 1

    db.add(
        models.VerificationLog(
            spot_id=spot.id,
            checked_by_id=change_request.submitter_id,
            source_title=payload.get("source_title") or None,
            source_url=payload.get("source_url") or None,
            source_type=payload.get("source_type") or None,
            checked_date=parse_date(payload.get("checked_date")) or date.today(),
            check_method=payload.get("check_method") or "riset_online",
            confidence=payload.get("confidence") or "sedang",
            fields_supported=payload.get("fields_supported") or None,
            notes=payload.get("notes") or None,
        )
    )
    if change_kind == "lapangan":
        changed_fields = [key for key in changes if str(old.get(key)) != str(changes.get(key))]
        label_map = {
            "floor": "lantai",
            "zone_landmark": "patokan",
            "recommended_entrance": "pintu masuk yang disarankan",
            "walking_directions": "petunjuk berjalan",
            "access_notes": "catatan akses",
            "existence_status": "status keberadaan",
            "access_groups": "kelompok akses",
        }
        changed_labels = ", ".join(label_map.get(x, x) for x in changed_fields) or "data titik"
        if changes.get("existence_status") == "tidak_ada":
            summary = "Kursi terakhir terkonfirmasi sudah tidak ada pada titik ini."
        elif changes.get("existence_status") == "ada":
            summary = "Kursi terkonfirmasi masih ada pada titik ini."
        else:
            summary = f"Perubahan nyata tercatat pada {changed_labels}."
        db.add(
            models.PublicChangeEvent(
                spot_id=spot.id,
                event_type="spot_update",
                summary=summary,
                effective_date=parse_date(payload.get("checked_date")) or date.today(),
                change_request_id=change_request.id,
            )
        )
    audit(
        db,
        admin.id,
        "spot",
        spot.id,
        "change_request_applied",
        {
            "change_request_id": change_request.id,
            "change_kind": change_kind,
            "before": old,
            "after": changes,
        },
    )
    return spot


def apply_placement_change(db: Session, change_request: models.ChangeRequest, admin: models.User):
    """Close a placement or retire it in favour of a replacement placement."""
    payload = json.loads(change_request.payload_json)
    validate_placement_change_payload(payload)
    placement = db.get(models.Placement, payload.get("placement_id"))
    if placement is None:
        raise ValueError("Penempatan tidak ditemukan")
    if change_request.target_spot_id and placement.spot_id != change_request.target_spot_id:
        raise ValueError("Penempatan tidak sesuai dengan titik target")
    action = payload.get("action")
    if action not in {"close", "replace"}:
        raise ValueError("Jenis perubahan penempatan tidak dikenali")
    effective_to = parse_date(payload.get("effective_to"))
    if effective_to is None:
        raise ValueError("Tanggal berakhir tidak valid")
    if placement.effective_to is not None:
        raise ValueError("Penempatan sudah berakhir")
    if placement.effective_from and effective_to < placement.effective_from:
        raise ValueError("Tanggal berakhir tidak boleh sebelum tanggal mulai penempatan")

    result = db.execute(
        update(models.Placement)
        .where(
            models.Placement.id == placement.id,
            models.Placement.effective_to.is_(None),
        )
        .values(effective_to=effective_to)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        raise ValueError("Penempatan sudah berakhir")
    placement.effective_to = effective_to
    spot = placement.spot
    new_placement = None
    if action == "replace":
        new_placement = _create_placement(
            db, spot.id, payload.get("replacement") or {}, effective_to
        )
        event_type = "placement_replaced"
        event_placement_id = new_placement.id
        summary = (
            "Penempatan kursi diganti; penempatan sebelumnya berakhir "
            f"{effective_to.strftime('%d-%m-%Y')}."
        )
    else:
        event_type = "placement_closed"
        event_placement_id = placement.id
        summary = f"Penempatan kursi berakhir {effective_to.strftime('%d-%m-%Y')}."
    db.add(
        models.PublicChangeEvent(
            spot_id=spot.id,
            placement_id=event_placement_id,
            event_type=event_type,
            summary=summary,
            effective_date=effective_to,
            change_request_id=change_request.id,
        )
    )
    audit(
        db,
        admin.id,
        "spot",
        spot.id,
        "change_request_applied",
        {
            "change_request_id": change_request.id,
            "placement_id": placement.id,
            "action": action,
            "effective_to": effective_to.isoformat(),
            "replacement_placement_id": new_placement.id if new_placement else None,
        },
    )
    return spot


def active_placements(spot: models.Spot):
    return [p for p in spot.placements if p.is_published and p.is_active]


def serialize_placement(placement: models.Placement):
    return {
        "id": placement.id,
        "brand": placement.brand.name if placement.brand else "Merk belum terkonfirmasi",
        "type": placement.chair_type.name if placement.chair_type else "Tipe belum terkonfirmasi",
        "operator": placement.operator.name if placement.operator else None,
        "quantity": placement.quantity,
        "price": format_rupiah(placement.price_idr),
        "duration": placement.duration_minutes,
        "payments": [PAYMENT_LABELS.get(x, x) for x in placement.payment_codes],
        "can_rate": placement.can_rate,
        "cost_label": COST_LABELS.get(placement.cost_type, placement.cost_type),
    }


def serialize_spot(spot: models.Spot):
    return {
        "id": spot.id,
        "name": spot.name,
        "slug": spot.slug,
        "venue_slug": spot.venue.slug,
        "floor": spot.floor,
        "landmark": spot.zone_landmark,
        "status": spot.existence_status,
        "status_label": "Masih Ada" if spot.existence_status == "ada" else "Sudah Tidak Ada",
        "access": spot.access_labels,
        "last_verified": spot.last_verified_at.isoformat() if spot.last_verified_at else None,
        "placements": [serialize_placement(p) for p in active_placements(spot)],
    }


@dataclass
class SearchResult:
    spots: list[models.Spot]
    distances: dict[str, float] = field(default_factory=dict)
    hidden_unknown_qty: int = 0

    def distance_for(self, spot: models.Spot):
        return self.distances.get(spot.venue_id)


def filter_spots(db: Session, params: dict, *, venue_id: str | None = None) -> SearchResult:
    # City, category, venue, access, brand, payment, and existence filters run in
    # SQL; the remaining filters operate on placement payloads and stay in Python
    # for exact semantics.
    access_filter = params.get("access") or ""
    brand_filter = params.get("brand_id") or ""
    payment_filter = params.get("payment") or ""
    stmt = (
        select(models.Spot)
        .join(models.Venue)
        .where(
            models.Spot.is_published.is_(True),
            models.Venue.is_published.is_(True),
            models.Spot.existence_status == "ada",
        )
        .options(
            selectinload(models.Spot.venue),
            selectinload(models.Spot.placements).selectinload(models.Placement.brand),
            selectinload(models.Spot.placements)
            .selectinload(models.Placement.chair_type)
            .selectinload(models.ChairType.body_areas)
            .selectinload(models.ChairTypeBodyArea.body_area),
            selectinload(models.Spot.placements).selectinload(models.Placement.operator),
            selectinload(models.Spot.access_groups),
        )
        # Deterministic order: pagination slices this list, and neither SQLite
        # nor PostgreSQL guarantees row order without ORDER BY.
        .order_by(
            models.Venue.name,
            models.Venue.id,
            models.Spot.floor,
            models.Spot.id,
        )
    )
    if venue_id:
        stmt = stmt.where(models.Spot.venue_id == venue_id)
    if params.get("city"):
        stmt = stmt.where(models.Venue.admin_city == params["city"])
    if params.get("category"):
        stmt = stmt.where(models.Venue.category == params["category"])
    if access_filter:
        stmt = stmt.where(models.Spot.access_groups.any(models.AccessGroup.code == access_filter))
    placement_predicates = _active_placement_predicates()
    if brand_filter:
        placement_predicates.append(models.Placement.brand_id == brand_filter)
    # Only known codes are pushed down; unknown codes keep the Python fallback
    # that rejects every placement.
    payment_pushed_down = payment_filter in PAYMENT_LABELS
    if payment_pushed_down:
        escaped = payment_filter.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        payment_tokens = (
            literal(";") + func.coalesce(models.Placement.payment_methods, "") + literal(";")
        )
        placement_predicates.append(payment_tokens.like(f"%;{escaped};%", escape="\\"))
    if brand_filter or payment_pushed_down:
        stmt = stmt.where(models.Spot.placements.any(and_(*placement_predicates)))
    spots = list(db.scalars(stmt).unique().all())

    q = (params.get("q") or "").strip().lower()
    include_unknown_qty = params.get("include_unknown_qty") in {"1", "on", "true", True}
    min_qty_raw = params.get("min_qty")
    try:
        min_qty = int(min_qty_raw) if min_qty_raw not in (None, "") else None
    except ValueError:
        min_qty = None

    matched = []
    hidden_unknown_qty = 0
    for spot in spots:
        placements = active_placements(spot)
        searchable = " ".join(
            filter(
                None,
                [
                    spot.venue.name,
                    spot.venue.address,
                    spot.venue.admin_city,
                    spot.venue.district or "",
                    spot.name,
                    spot.floor,
                    spot.zone_landmark,
                    " ".join((p.brand.name if p.brand else "") for p in placements),
                    " ".join((p.chair_type.name if p.chair_type else "") for p in placements),
                    " ".join((p.operator.name if p.operator else "") for p in placements),
                ],
            )
        ).lower()
        if q and q not in searchable:
            continue
        matching_placements = [
            p
            for p in placements
            if (not brand_filter or p.brand_id == brand_filter)
            and (not payment_filter or payment_filter in p.payment_codes)
        ]
        if (brand_filter or payment_filter) and not matching_placements:
            continue
        searched_venue_directly = bool(q and q in spot.venue.name.lower())
        if spot.is_private_only and not access_filter and not searched_venue_directly:
            continue
        if min_qty is not None:
            known = [p.quantity for p in matching_placements if p.quantity is not None]
            enough = (bool(known) and sum(known) >= min_qty) or (not known and include_unknown_qty)
            if not enough:
                if not known:
                    hidden_unknown_qty += 1
                continue
        matched.append(spot)

    lat = params.get("lat")
    lng = params.get("lng")
    distances = {}
    if lat not in (None, "") and lng not in (None, ""):
        try:
            user_lat, user_lng = float(lat), float(lng)
            for spot in matched:
                distances[spot.venue_id] = haversine_km(
                    user_lat, user_lng, spot.venue.latitude, spot.venue.longitude
                )
            matched.sort(key=lambda s: distances.get(s.venue_id, 9999))
        except ValueError:
            distances = {}
    return SearchResult(spots=matched, distances=distances, hidden_unknown_qty=hidden_unknown_qty)
