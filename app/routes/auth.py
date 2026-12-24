"""Authentication: login, registration, logout."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import config, models
from ..db import get_db
from ..security import (
    MIN_PASSWORD_LENGTH,
    hash_password,
    new_token,
    session_expiry,
    token_hash,
    validate_password,
    verify_password,
)
from ..web import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    check_csrf,
    client_ip,
    get_current_user,
    login_limiter,
    redirect_with_flash,
    register_limiter,
    render,
    set_cookie,
)

router = APIRouter()

NAME_MAX_LENGTH = 120
EMAIL_MAX_LENGTH = 254

_dummy_hash: str | None = None


def _verify_dummy_password(password: str) -> None:
    """Equalise login timing between existing and missing accounts."""
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = hash_password("timing-equaliser")
    verify_password(password, _dummy_hash)


@router.get("/masuk")
def login_page(request: Request, db: Session = Depends(get_db)):
    if get_current_user(request, db):
        return RedirectResponse("/", status_code=303)
    return render(request, "login.html", {}, db)


@router.post("/masuk")
async def login(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    check_csrf(request, str(form.get("csrf_token") or ""))
    if config.RATE_LIMIT_ENABLED and not login_limiter.allow(f"login:{client_ip(request)}"):
        return render(
            request,
            "login.html",
            {"error": "Terlalu banyak percobaan masuk. Coba lagi dalam beberapa menit."},
            db,
            429,
        )
    email = str(form.get("email") or "").strip().lower()
    password = str(form.get("password") or "")
    # Registration stores lowercased emails, so a direct comparison keeps the
    # unique index usable.
    user = db.scalar(select(models.User).where(models.User.email == email))
    if user is None:
        # Burn the same PBKDF2 work for unknown emails so response time does not
        # reveal which addresses are registered.
        _verify_dummy_password(password)
        return render(
            request, "login.html", {"error": "Email atau kata sandi tidak cocok."}, db, 400
        )
    # Verify once per attempt, including inactive accounts, so timing does not
    # distinguish active, inactive, and unknown addresses.
    password_ok = verify_password(password, user.password_hash)
    if not user.is_active or not password_ok:
        return render(
            request, "login.html", {"error": "Email atau kata sandi tidak cocok."}, db, 400
        )
    raw = new_token()
    db.add(
        models.Session(
            user_id=user.id,
            token_hash=token_hash(raw),
            expires_at=session_expiry(config.SESSION_COOKIE_DAYS),
        )
    )
    db.commit()
    response = redirect_with_flash("/", f"Selamat datang, {user.name}.")
    set_cookie(response, SESSION_COOKIE, raw, max_age=60 * 60 * 24 * config.SESSION_COOKIE_DAYS)
    # Rotate the CSRF token so any token issued before authentication expires.
    set_cookie(
        response, CSRF_COOKIE, new_token(), max_age=60 * 60 * 24 * config.SESSION_COOKIE_DAYS
    )
    return response


@router.get("/daftar")
def register_page(request: Request, db: Session = Depends(get_db)):
    return render(request, "register.html", {}, db)


@router.post("/daftar")
async def register(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    check_csrf(request, str(form.get("csrf_token") or ""))
    if config.RATE_LIMIT_ENABLED and not register_limiter.allow(f"register:{client_ip(request)}"):
        return render(
            request,
            "register.html",
            {"error": "Terlalu banyak pendaftaran dari perangkat ini. Coba lagi nanti."},
            db,
            429,
        )
    name = str(form.get("name") or "").strip()
    email = str(form.get("email") or "").strip().lower()
    password = str(form.get("password") or "")
    confirm = str(form.get("confirm") or "")
    if len(name) > NAME_MAX_LENGTH or len(email) > EMAIL_MAX_LENGTH:
        return render(
            request, "register.html", {"error": "Nama atau email terlalu panjang."}, db, 400
        )
    if len(name) < 2 or "@" not in email or len(password) < MIN_PASSWORD_LENGTH:
        return render(
            request,
            "register.html",
            {
                "error": "Nama wajib diisi, email harus valid, dan kata sandi minimal "
                f"{MIN_PASSWORD_LENGTH} karakter."
            },
            db,
            400,
        )
    password_error = validate_password(password)
    if password_error:
        return render(request, "register.html", {"error": password_error}, db, 400)
    if password != confirm:
        return render(
            request, "register.html", {"error": "Konfirmasi kata sandi tidak sama."}, db, 400
        )
    if db.scalar(select(models.User).where(models.User.email == email)):
        return render(request, "register.html", {"error": "Email sudah digunakan."}, db, 400)
    user = models.User(name=name, email=email, password_hash=hash_password(password), role="public")
    raw = new_token()
    try:
        db.add(user)
        db.flush()
        db.add(
            models.Session(
                user_id=user.id,
                token_hash=token_hash(raw),
                expires_at=session_expiry(config.SESSION_COOKIE_DAYS),
            )
        )
        db.commit()
    except IntegrityError:
        # Two registrations raced the duplicate check; the unique index kept one.
        db.rollback()
        return render(request, "register.html", {"error": "Email sudah digunakan."}, db, 400)
    response = redirect_with_flash("/", "Akun berhasil dibuat.")
    set_cookie(response, SESSION_COOKIE, raw, max_age=60 * 60 * 24 * config.SESSION_COOKIE_DAYS)
    set_cookie(
        response, CSRF_COOKIE, new_token(), max_age=60 * 60 * 24 * config.SESSION_COOKIE_DAYS
    )
    return response


@router.post("/keluar")
async def logout(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    check_csrf(request, str(form.get("csrf_token") or ""))
    raw = request.cookies.get(SESSION_COOKIE)
    if raw:
        session = db.scalar(
            select(models.Session).where(models.Session.token_hash == token_hash(raw))
        )
        if session:
            db.delete(session)
            db.commit()
    response = redirect_with_flash("/", "Anda sudah keluar.")
    response.delete_cookie(SESSION_COOKIE)
    return response
