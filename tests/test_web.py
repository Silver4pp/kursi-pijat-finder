"""Web-layer helper branches: staged photos, upload paths, and model properties."""

import logging
from datetime import date, timedelta
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from PIL import Image
from starlette.datastructures import UploadFile

from app import models, uploads, web
from app.db import UPLOAD_DIR


def _upload(data: bytes, filename: str | None = "foto.png", size: int | None = None):
    return UploadFile(file=BytesIO(data), filename=filename, size=size)


def _encoded_image(fmt: str = "PNG", size: tuple[int, int] = (8, 8)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", size, "red").save(buffer, format=fmt)
    return buffer.getvalue()


def test_save_staged_photo_returns_none_without_upload_or_filename():
    assert web.save_staged_photo(None) is None
    assert web.save_staged_photo(_upload(b"data", filename="")) is None
    assert web.save_staged_photo(_upload(b"data", filename=None)) is None


def test_save_staged_photo_rejects_oversized_stream_when_size_is_unknown():
    oversized = _upload(b"0" * (web.MAX_PHOTO_BYTES + 1), filename="besar.png", size=None)

    with pytest.raises(HTTPException) as excinfo:
        web.save_staged_photo(oversized)

    assert excinfo.value.status_code == 400
    assert "5 MB" in excinfo.value.detail


def test_save_staged_photo_reencodes_jpeg_and_downscales_large_images():
    jpeg_name = web.save_staged_photo(_upload(_encoded_image("JPEG"), filename="foto.jpg"))
    large_name = web.save_staged_photo(
        _upload(_encoded_image("PNG", (3000, 4)), filename="lebar.png")
    )
    try:
        assert jpeg_name is not None and jpeg_name.endswith(".jpg")
        assert (UPLOAD_DIR / jpeg_name).exists()

        assert large_name is not None and large_name.endswith(".png")
        with Image.open(UPLOAD_DIR / large_name) as stored:
            assert max(stored.size) <= web.MAX_PHOTO_EDGE
    finally:
        for name in (jpeg_name, large_name):
            if name:
                (UPLOAD_DIR / name).unlink(missing_ok=True)


def test_save_staged_photo_reports_encode_failure(monkeypatch):
    payload = _encoded_image("PNG")

    def fail_save(self, fp, format=None, **kwargs):
        raise OSError("encoder failed")

    monkeypatch.setattr(Image.Image, "save", fail_save)

    with pytest.raises(HTTPException) as excinfo:
        web.save_staged_photo(_upload(payload))

    assert excinfo.value.status_code == 400
    assert "tidak dapat diproses" in excinfo.value.detail


def test_discard_staged_photo_handles_unsafe_and_stuck_names(monkeypatch, caplog):
    unsafe = SimpleNamespace(staged_photo_name="../tidak-aman.jpg")
    web.discard_staged_photo(unsafe)
    assert unsafe.staged_photo_name is None

    class StuckPath:
        def unlink(self, missing_ok=False):
            raise OSError("file locked")

    monkeypatch.setattr(web, "upload_path", lambda name: StuckPath())
    stuck = SimpleNamespace(staged_photo_name="staged-abc.jpg")
    with caplog.at_level(logging.WARNING, logger="kpf"):
        web.discard_staged_photo(stuck)

    assert stuck.staged_photo_name is None
    assert "Gagal menghapus foto staged" in caplog.text


def test_upload_path_rejects_resolved_path_outside_upload_dir(monkeypatch):
    class FakeUploadDir:
        def __truediv__(self, name):
            return SimpleNamespace(resolve=lambda: SimpleNamespace(parent="outside"))

        def resolve(self):
            return "uploads"

    monkeypatch.setattr(uploads, "UPLOAD_DIR", FakeUploadDir())

    with pytest.raises(HTTPException) as excinfo:
        uploads.upload_path("staged-abc.jpg")

    assert excinfo.value.status_code == 404


def test_form_checkbox_accepts_only_explicit_truthy_values():
    class Form:
        def __init__(self, values):
            self.values = values

        def get(self, key):
            return self.values.get(key)

    assert web.form_checkbox(Form({"flag": "1"}), "flag") is True
    assert web.form_checkbox(Form({"flag": "true"}), "flag") is True
    assert web.form_checkbox(Form({"flag": " on "}), "flag") is True
    assert web.form_checkbox(Form({"flag": "yes"}), "flag") is True
    assert web.form_checkbox(Form({"flag": "0"}), "flag") is False
    assert web.form_checkbox(Form({"flag": "false"}), "flag") is False
    assert web.form_checkbox(Form({"flag": "off"}), "flag") is False
    assert web.form_checkbox(Form({"flag": ""}), "flag") is False
    assert web.form_checkbox(Form({}), "flag") is False
    assert web.form_checkbox(Form({"flag": object()}), "flag") is False


def test_placement_is_active_reflects_effective_dates():
    today = date.today()
    assert models.Placement(effective_to=None).is_active is True
    assert models.Placement(effective_to=date(2026, 1, 1)).is_active is False
    assert models.Placement(effective_to=today).is_active is True
    assert models.Placement(effective_to=today - timedelta(days=1)).is_active is False
    assert models.Placement(effective_from=today).is_active is True
    assert models.Placement(effective_from=today + timedelta(days=1)).is_active is False


def test_flash_cookie_round_trip_and_rejects_forged_values():
    message = "Pesan uji, dengan koma & spasi."
    signed = web.encode_flash(message)
    assert web.decode_flash(signed) == message
    assert web.decode_flash(None) is None
    assert web.decode_flash("") is None
    assert web.decode_flash("Pesan tanpa tanda tangan") is None
    replacement = "0" if signed[-1] != "0" else "1"
    assert web.decode_flash(signed[:-1] + replacement) is None
    assert web.decode_flash(signed.replace("Pesan", "Palsu")) is None
