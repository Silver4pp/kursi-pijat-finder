"""Internal workspace for data-entry staff: dashboards and change proposals."""

import json
import logging
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload, selectinload
from starlette.datastructures import FormData, UploadFile

from .. import models, services
from ..db import get_db
from ..web import (
    CATEGORIES,
    EXISTENCE_STATUSES,
    REQUEST_STATUS_LABELS,
    check_csrf,
    form_checkbox,
    page_window,
    pager_prefix,
    redirect_with_flash,
    remove_staged_photo,
    render,
    require_user,
    save_staged_photo,
)

router = APIRouter()
logger = logging.getLogger("kpf")

INTERNAL_REQUEST_PAGE_SIZE = 10
INTERNAL_SPOT_PAGE_SIZE = 12


def _validate_numeric_fields(clean) -> None:
    for numeric_field in ["quantity", "price_idr", "duration_minutes"]:
        raw_value = clean(numeric_field)
        if raw_value:
            try:
                services.parse_bounded_int(raw_value, numeric_field)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc


def _form_list(form: FormData, key: str) -> list[str]:
    values = form.getlist(key)
    if any(not isinstance(value, str) for value in values):
        raise HTTPException(400, f"Kolom {key} tidak boleh berupa berkas")
    return values


def _validate_access_groups(db: Session, codes: list[str]) -> list[str]:
    try:
        services._resolve_access_groups(db, codes)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return codes


def _validate_checked_date(value: str) -> None:
    try:
        services.validate_date_not_future(value, "Tanggal pemeriksaan")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _validate_verification_codes(check_method: str, confidence: str) -> None:
    if check_method not in services.METHOD_LABELS:
        raise HTTPException(400, "Metode pemeriksaan tidak dikenali")
    if confidence not in services.CONFIDENCE_LEVELS:
        raise HTTPException(400, "Tingkat keyakinan tidak dikenali")


def _validate_placement_codes(cost_type: str, tariff_type: str, payment_methods: list[str]):
    if cost_type not in services.COST_LABELS:
        raise HTTPException(400, "Jenis biaya tidak dikenali")
    if tariff_type and tariff_type not in services.TARIFF_TYPES:
        raise HTTPException(400, "Tipe tarif tidak dikenali")
    if any(code not in services.PAYMENT_LABELS for code in payment_methods):
        raise HTTPException(400, "Metode pembayaran tidak dikenali")


def _validate_payload(validator, payload: dict) -> None:
    try:
        validator(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _is_published_spot(spot: models.Spot) -> bool:
    return bool(spot and spot.is_published and spot.venue and spot.venue.is_published)


def _is_published_placement(placement: models.Placement) -> bool:
    return bool(placement and placement.is_published and _is_published_spot(placement.spot))


@router.get("/internal")
def internal_dashboard(request: Request, db: Session = Depends(get_db)):
    user, response = require_user(request, db, roles={"data_entry", "admin"})
    if response:
        return response
    status_filter = request.query_params.get("status") or ""
    request_filters = [models.ChangeRequest.submitter_id == user.id]
    if status_filter in REQUEST_STATUS_LABELS:
        request_filters.append(models.ChangeRequest.status == status_filter)
    request_total = (
        db.scalar(select(func.count(models.ChangeRequest.id)).where(*request_filters)) or 0
    )
    req_offset, req_pager = page_window(
        request_total, request.query_params.get("req_page"), INTERNAL_REQUEST_PAGE_SIZE
    )
    my_requests = list(
        db.scalars(
            select(models.ChangeRequest)
            .where(*request_filters)
            .order_by(models.ChangeRequest.created_at.desc(), models.ChangeRequest.id)
            .limit(INTERNAL_REQUEST_PAGE_SIZE)
            .offset(req_offset)
        ).all()
    )
    status_counts = dict(
        db.execute(
            select(models.ChangeRequest.status, func.count())
            .where(models.ChangeRequest.submitter_id == user.id)
            .group_by(models.ChangeRequest.status)
        ).all()
    )
    spot_total = (
        db.scalar(
            select(func.count(models.Spot.id))
            .join(models.Spot.venue)
            .where(
                models.Spot.is_published.is_(True),
                models.Venue.is_published.is_(True),
            )
        )
        or 0
    )
    spot_offset, spot_pager = page_window(
        spot_total, request.query_params.get("spot_page"), INTERNAL_SPOT_PAGE_SIZE
    )
    spots = list(
        db.scalars(
            select(models.Spot)
            .join(models.Spot.venue)
            .where(
                models.Spot.is_published.is_(True),
                models.Venue.is_published.is_(True),
            )
            .options(
                selectinload(models.Spot.venue),
                selectinload(models.Spot.placements).selectinload(models.Placement.brand),
                selectinload(models.Spot.placements).selectinload(models.Placement.chair_type),
            )
            .order_by(
                models.Venue.name,
                models.Spot.floor,
                models.Spot.name,
                models.Spot.id,
            )
            .limit(INTERNAL_SPOT_PAGE_SIZE)
            .offset(spot_offset)
        ).all()
    )
    return render(
        request,
        "internal.html",
        {
            "my_requests": my_requests,
            "spots": spots,
            "req_pager": req_pager,
            "spot_pager": spot_pager,
            "req_prefix": pager_prefix("/internal", request, "req_page"),
            "spot_prefix": pager_prefix("/internal", request, "spot_page"),
            "status_labels": REQUEST_STATUS_LABELS,
            "status_counts": status_counts,
            "total_requests": sum(status_counts.values()),
            "status_filter": status_filter,
        },
        db,
    )


@router.get("/internal/usulan-baru")
def new_proposal(request: Request, db: Session = Depends(get_db)):
    user, response = require_user(request, db, roles={"data_entry", "admin"})
    if response:
        return response
    return render(
        request,
        "proposal_new.html",
        {
            "venues": list(
                db.scalars(
                    select(models.Venue)
                    .where(models.Venue.is_published.is_(True))
                    .order_by(models.Venue.name)
                ).all()
            ),
            "brands": list(db.scalars(select(models.Brand).order_by(models.Brand.name)).all()),
            "chair_types": list(
                db.scalars(select(models.ChairType).order_by(models.ChairType.name)).all()
            ),
            "access_groups": list(db.scalars(select(models.AccessGroup)).all()),
            "today": date.today(),
        },
        db,
    )


@router.post("/internal/usulan-baru")
async def create_proposal(request: Request, db: Session = Depends(get_db)):
    user, response = require_user(request, db, roles={"data_entry", "admin"})
    if response:
        return response
    form = await request.form()
    check_csrf(request, str(form.get("csrf_token") or ""))
    existing_venue_id = str(form.get("existing_venue_id") or "")
    venue_name = str(form.get("venue_name") or "").strip()
    spot_name = str(form.get("spot_name") or "").strip()
    floor = str(form.get("floor") or "").strip()
    landmark = str(form.get("zone_landmark") or "").strip()
    if not spot_name or not floor or not landmark:
        raise HTTPException(400, "Nama titik, lantai, dan patokan wajib diisi")
    if not existing_venue_id and not venue_name:
        raise HTTPException(400, "Pilih venue lama atau isi venue baru")

    def clean(key):
        return str(form.get(key) or "").strip()

    if existing_venue_id:
        selected_venue = db.get(models.Venue, existing_venue_id)
        if not selected_venue or not selected_venue.is_published:
            raise HTTPException(400, "Venue lama yang dipilih tidak ditemukan")
    if not existing_venue_id:
        if (
            not clean("address")
            or not clean("admin_city")
            or not clean("latitude")
            or not clean("longitude")
        ):
            raise HTTPException(400, "Venue baru wajib mempunyai alamat, kota, lintang, dan bujur")
        try:
            latitude = float(clean("latitude").replace(",", "."))
            longitude = float(clean("longitude").replace(",", "."))
        except ValueError as exc:
            raise HTTPException(400, "Lintang dan bujur harus berupa angka") from exc
        if not -7.0 <= latitude <= -5.0 or not 105.0 <= longitude <= 108.0:
            raise HTTPException(
                400, "Koordinat venue berada di luar rentang Jakarta yang diharapkan"
            )
    _validate_numeric_fields(clean)

    existence = clean("existence_status") or "ada"
    if existence not in EXISTENCE_STATUSES:
        raise HTTPException(400, "Status keberadaan tidak dikenali")
    photo_intended_use = clean("photo_intended_use") or "bukti_internal"
    if photo_intended_use not in services.PHOTO_INTENDED_USES:
        raise HTTPException(400, "Tujuan foto tidak dikenali")
    venue_category = clean("venue_category") or "lainnya"
    if venue_category not in CATEGORIES:
        raise HTTPException(400, "Kategori venue tidak dikenali")
    try:
        services.validate_placement_selection(
            db, clean("brand_id") or None, clean("chair_type_id") or None
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    cost_type = clean("cost_type") or "belum_diketahui"
    tariff_type = clean("tariff_type")
    payment_methods = _form_list(form, "payment_methods")
    _validate_placement_codes(cost_type, tariff_type, payment_methods)
    access_groups = _validate_access_groups(db, _form_list(form, "access_groups") or ["umum"])
    checked_date = clean("checked_date") or date.today().isoformat()
    _validate_checked_date(checked_date)
    source_published_date = clean("source_published_date")
    if source_published_date:
        try:
            services.validate_date_not_future(source_published_date, "Tanggal terbit sumber")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    check_method = clean("check_method") or "riset_online"
    confidence = clean("confidence") or "sedang"
    _validate_verification_codes(check_method, confidence)

    payload = {
        "venue": {
            "existing_venue_id": existing_venue_id or None,
            "name": venue_name,
            "category": venue_category,
            "address": clean("address"),
            "admin_city": clean("admin_city"),
            "district": clean("district"),
            "latitude": clean("latitude"),
            "longitude": clean("longitude"),
            "opening_hours": clean("opening_hours"),
        },
        "spot": {
            "name": spot_name,
            "floor": floor,
            "zone_landmark": landmark,
            "recommended_entrance": clean("recommended_entrance"),
            "walking_directions": clean("walking_directions"),
            "access_notes": clean("access_notes"),
            "existence_status": existence,
            "access_groups": access_groups,
        },
        "placement": {
            "brand_id": clean("brand_id") or None,
            "brand_name": clean("brand_name"),
            "chair_type_id": clean("chair_type_id") or None,
            "chair_type_name": clean("chair_type_name"),
            "operator_name": clean("operator_name"),
            "quantity": clean("quantity"),
            "quantity_basis": clean("quantity_basis"),
            "cost_type": cost_type,
            "tariff_type": tariff_type,
            "price_idr": clean("price_idr"),
            "duration_minutes": clean("duration_minutes"),
            "price_is_starting_from": form_checkbox(form, "price_is_starting_from"),
            "payment_methods": payment_methods,
        },
        "verification": {
            "source_title": clean("source_title"),
            "source_url": clean("source_url"),
            "source_type": clean("source_type"),
            "source_published_date": source_published_date,
            "checked_date": checked_date,
            "check_method": check_method,
            "confidence": confidence,
            "fields_supported": clean("fields_supported"),
            "research_notes": clean("research_notes"),
        },
        "photo": {
            "intended_use": photo_intended_use,
            "caption": clean("photo_caption"),
            "license_note": clean("photo_license_note"),
        },
    }
    photo_upload = form.get("photo")
    # form.get() returns starlette's UploadFile (the base of fastapi.UploadFile),
    # so isinstance() must target that class to match.
    has_photo = isinstance(photo_upload, UploadFile) and bool(photo_upload.filename)
    if has_photo:
        payload["photo"]["original_name"] = photo_upload.filename
    _validate_payload(services.validate_create_location_payload, payload)
    staged_name = save_staged_photo(photo_upload) if has_photo else None

    change_request = models.ChangeRequest(
        submitter_id=user.id,
        kind="create_location",
        payload_json=json.dumps(payload, ensure_ascii=False),
        staged_photo_name=staged_name,
        status="submitted",
    )
    try:
        db.add(change_request)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        remove_staged_photo(staged_name)
        logger.exception("Gagal menyimpan usulan lokasi baru")
        return redirect_with_flash(
            "/internal/usulan-baru", "Usulan gagal disimpan. Silakan coba lagi."
        )
    return redirect_with_flash(
        "/internal", "Usulan lokasi terkirim dan menunggu pemeriksaan admin."
    )


@router.get("/internal/titik/{spot_id}/usulkan")
def propose_spot_update(spot_id: str, request: Request, db: Session = Depends(get_db)):
    user, response = require_user(request, db, roles={"data_entry", "admin"})
    if response:
        return response
    spot = (
        db.execute(
            select(models.Spot)
            .where(models.Spot.id == spot_id)
            .options(
                joinedload(models.Spot.venue),
                joinedload(models.Spot.access_groups),
            )
        )
        .unique()
        .scalar_one_or_none()
    )
    if not _is_published_spot(spot):
        raise HTTPException(404, "Titik tidak ditemukan")
    return render(
        request,
        "proposal_update.html",
        {
            "spot": spot,
            "access_groups": list(db.scalars(select(models.AccessGroup)).all()),
            "today": date.today(),
        },
        db,
    )


@router.post("/internal/titik/{spot_id}/usulkan")
async def create_spot_update(spot_id: str, request: Request, db: Session = Depends(get_db)):
    user, response = require_user(request, db, roles={"data_entry", "admin"})
    if response:
        return response
    spot = db.get(models.Spot, spot_id)
    if not _is_published_spot(spot):
        raise HTTPException(404, "Titik tidak ditemukan")
    form = await request.form()
    check_csrf(request, str(form.get("csrf_token") or ""))

    def clean(key):
        return str(form.get(key) or "").strip()

    existence = clean("existence_status") or spot.existence_status
    if existence not in EXISTENCE_STATUSES:
        raise HTTPException(400, "Status keberadaan tidak dikenali")
    access_groups = _validate_access_groups(
        db, _form_list(form, "access_groups") or spot.access_codes
    )
    checked_date = clean("checked_date") or date.today().isoformat()
    _validate_checked_date(checked_date)
    check_method = clean("check_method") or "riset_online"
    confidence = clean("confidence") or "sedang"
    _validate_verification_codes(check_method, confidence)
    photo_intended_use = clean("photo_intended_use") or "bukti_internal"
    if photo_intended_use not in services.PHOTO_INTENDED_USES:
        raise HTTPException(400, "Tujuan foto tidak dikenali")

    payload = {
        "changes": {
            "floor": clean("floor"),
            "zone_landmark": clean("zone_landmark"),
            "recommended_entrance": clean("recommended_entrance"),
            "walking_directions": clean("walking_directions"),
            "access_notes": clean("access_notes"),
            "existence_status": existence,
            "access_groups": access_groups,
        },
        "checked_date": checked_date,
        "check_method": check_method,
        "confidence": confidence,
        "source_title": clean("source_title"),
        "source_url": clean("source_url"),
        "source_type": clean("source_type"),
        "fields_supported": clean("fields_supported"),
        "notes": clean("notes"),
        "photo": {
            "intended_use": photo_intended_use,
            "caption": clean("photo_caption"),
            "license_note": clean("photo_license_note"),
        },
    }
    photo_upload = form.get("photo")
    # form.get() returns starlette's UploadFile (the base of fastapi.UploadFile),
    # so isinstance() must target that class to match.
    has_photo = isinstance(photo_upload, UploadFile) and bool(photo_upload.filename)
    if has_photo:
        payload["photo"]["original_name"] = photo_upload.filename
    _validate_payload(services.validate_spot_update_payload, payload)
    staged_name = save_staged_photo(photo_upload) if has_photo else None
    change_request = models.ChangeRequest(
        submitter_id=user.id,
        kind="spot_update",
        target_spot_id=spot.id,
        base_version=spot.version,
        payload_json=json.dumps(payload, ensure_ascii=False),
        staged_photo_name=staged_name,
        status="submitted",
    )
    try:
        db.add(change_request)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        remove_staged_photo(staged_name)
        logger.exception("Gagal menyimpan usulan perubahan titik")
        return redirect_with_flash(
            f"/internal/titik/{spot_id}/usulkan",
            "Usulan gagal disimpan. Silakan coba lagi.",
        )
    return redirect_with_flash(
        "/internal", "Usulan perubahan titik terkirim dan menunggu pemeriksaan admin."
    )


@router.get("/internal/penempatan/{placement_id}/usulkan")
def propose_placement_change(placement_id: str, request: Request, db: Session = Depends(get_db)):
    user, response = require_user(request, db, roles={"data_entry", "admin"})
    if response:
        return response
    placement = db.scalar(
        select(models.Placement)
        .where(models.Placement.id == placement_id)
        .options(
            joinedload(models.Placement.brand),
            joinedload(models.Placement.chair_type),
            joinedload(models.Placement.spot).joinedload(models.Spot.venue),
        )
    )
    if not placement or not placement.is_active or not _is_published_placement(placement):
        raise HTTPException(404, "Penempatan aktif tidak ditemukan")
    return render(
        request,
        "proposal_placement.html",
        {
            "placement": placement,
            "spot": placement.spot,
            "venue": placement.spot.venue,
            "brands": list(db.scalars(select(models.Brand).order_by(models.Brand.name)).all()),
            "chair_types": list(
                db.scalars(select(models.ChairType).order_by(models.ChairType.name)).all()
            ),
            "today": date.today(),
        },
        db,
    )


@router.post("/internal/penempatan/{placement_id}/usulkan")
async def create_placement_change(
    placement_id: str, request: Request, db: Session = Depends(get_db)
):
    user, response = require_user(request, db, roles={"data_entry", "admin"})
    if response:
        return response
    placement = db.get(models.Placement, placement_id)
    if not placement:
        raise HTTPException(404, "Penempatan tidak ditemukan")
    if not _is_published_placement(placement):
        raise HTTPException(404, "Penempatan tidak ditemukan")
    form = await request.form()
    check_csrf(request, str(form.get("csrf_token") or ""))

    def clean(key):
        return str(form.get(key) or "").strip()

    if not placement.is_active:
        if placement.effective_from and placement.effective_from > date.today():
            raise HTTPException(400, "Penempatan belum berlaku dan tidak dapat diusulkan lagi")
        raise HTTPException(400, "Penempatan sudah berakhir dan tidak dapat diusulkan lagi")
    action = clean("action")
    if action not in {"close", "replace"}:
        raise HTTPException(400, "Jenis usulan penempatan tidak dikenali")
    try:
        effective_to = date.fromisoformat(clean("effective_to"))
    except ValueError as exc:
        raise HTTPException(400, "Tanggal berakhir tidak valid") from exc
    if placement.effective_from and effective_to < placement.effective_from:
        raise HTTPException(400, "Tanggal berakhir tidak boleh sebelum tanggal mulai penempatan")
    _validate_numeric_fields(clean)
    if action == "replace":
        try:
            services.validate_placement_selection(
                db, clean("brand_id") or None, clean("chair_type_id") or None
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        cost_type = clean("cost_type") or "belum_diketahui"
        tariff_type = clean("tariff_type")
        payment_methods = _form_list(form, "payment_methods")
        _validate_placement_codes(cost_type, tariff_type, payment_methods)

    spot = placement.spot
    payload = {
        "placement_id": placement.id,
        "action": action,
        "effective_to": effective_to.isoformat(),
        "notes": clean("notes"),
        "placement": {
            "brand": placement.brand.name if placement.brand else None,
            "type": placement.chair_type.name if placement.chair_type else None,
            "operator": placement.operator.name if placement.operator else None,
            "quantity": placement.quantity,
            "venue": spot.venue.name,
            "spot": spot.name,
            "effective_from": (
                placement.effective_from.isoformat() if placement.effective_from else None
            ),
        },
    }
    if action == "replace":
        payload["replacement"] = {
            "brand_id": clean("brand_id") or None,
            "brand_name": clean("brand_name"),
            "chair_type_id": clean("chair_type_id") or None,
            "chair_type_name": clean("chair_type_name"),
            "operator_name": clean("operator_name"),
            "quantity": clean("quantity"),
            "quantity_basis": clean("quantity_basis"),
            "cost_type": cost_type,
            "tariff_type": tariff_type,
            "price_idr": clean("price_idr"),
            "duration_minutes": clean("duration_minutes"),
            "price_is_starting_from": form_checkbox(form, "price_is_starting_from"),
            "payment_methods": payment_methods,
        }
    _validate_payload(services.validate_placement_change_payload, payload)
    change_request = models.ChangeRequest(
        submitter_id=user.id,
        kind=f"placement_{action}",
        target_spot_id=spot.id,
        payload_json=json.dumps(payload, ensure_ascii=False),
        status="submitted",
    )
    db.add(change_request)
    db.commit()
    return redirect_with_flash(
        "/internal", "Usulan penempatan terkirim dan menunggu pemeriksaan admin."
    )
