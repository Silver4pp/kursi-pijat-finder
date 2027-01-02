"""First-boot proof on a real PostgreSQL server (analysis item T-3).

The claim under test: a deployment whose first contact with PostgreSQL is this
application comes up schema-created, migrated, seeded, and writable without
falling back to SQLite.

The module runs only when KPF_TEST_DATABASE_URL is set. The CI postgres job
sets it against an empty service database (the fresh-deployment scenario);
locally the variable is unset and every test here skips, so the default SQLite
suite is unaffected. conftest.py pins DATABASE_URL to throwaway SQLite, so the
server under test is reached only through this separate variable.
"""

import json
import os
import shutil
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, event, func, inspect, select, text
from sqlalchemy.orm import sessionmaker

from app import db as app_db
from app import models
from app.seed import ACCESS_GROUPS, BODY_AREAS, seed_database

POSTGRES_URL = os.getenv("KPF_TEST_DATABASE_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="KPF_TEST_DATABASE_URL not set; the PostgreSQL boot proof runs in the CI postgres job",
)

# Tables whose row counts prove the seed ran exactly once, whatever the
# demo-account switch happens to be set to by conftest.
COUNTED = (models.BodyArea, models.AccessGroup, models.Venue, models.Spot, models.User)


def _session_factory(engine):
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def _row_counts(db) -> dict[str, int]:
    return {
        table.__tablename__: db.scalar(select(func.count()).select_from(table)) for table in COUNTED
    }


@pytest.fixture(scope="module")
def pg_engine():
    engine = create_engine(POSTGRES_URL, pool_pre_ping=True)
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def first_boot(pg_engine):
    """Run the first boot against the server and record what happened.

    In the CI job the service database starts empty, so this is exactly the
    sequence a fresh deployment performs: create_all, then the idempotent
    migrations, then seed twice (the second run must be a no-op).
    """
    app_db.Base.metadata.create_all(pg_engine)

    # run_migrations() reads the module-level engine (app/db.py:161-163), which
    # conftest pointed at throwaway SQLite; swap in the server under test for
    # the duration of the call.
    with patch.object(app_db, "engine", pg_engine):
        app_db.run_migrations()

    session = _session_factory(pg_engine)
    with session() as db:
        seed_database(db)
        first = _row_counts(db)
        seed_database(db)
        second = _row_counts(db)

    with pg_engine.connect() as conn:
        migrations = sorted(conn.execute(text("SELECT name FROM schema_migrations")).scalars())
    tables = set(inspect(pg_engine).get_table_names())

    return {"tables": tables, "migrations": migrations, "first": first, "second": second}


def test_url_resolution_chooses_postgres_without_fallback():
    """The configured server wins over SQLite and is normalised to psycopg 3.

    DATABASE_FALLBACK_USED (app/db.py:70-74) is False exactly when resolution
    does not return the SQLite default, which is what the second assertion
    pins down for this URL.
    """
    resolved = app_db.resolve_database_url(POSTGRES_URL)

    assert resolved.startswith("postgresql+psycopg://"), (
        "a plain postgresql:// URL must be normalised to the psycopg 3 driver"
    )
    assert resolved != app_db.DEFAULT_DATABASE_URL, (
        "a reachable server must not trigger the SQLite fallback"
    )


def test_first_boot_creates_schema_migrates_and_seeds(first_boot):
    for expected in ("venues", "spots", "ratings", "rating_versions", "schema_migrations"):
        assert expected in first_boot["tables"], f"first boot did not create {expected}"

    # Migration 0001 must have applied its indexes on the fresh database.
    assert "0001_status_indexes" in first_boot["migrations"]

    # Reference data is complete: body areas and access groups back the app
    # itself, not just the demo content.
    assert first_boot["second"]["body_areas"] == len(BODY_AREAS)
    assert first_boot["second"]["access_groups"] == len(ACCESS_GROUPS)

    # Seeding twice must not duplicate anything.
    assert first_boot["first"] == first_boot["second"], "seed_database is not idempotent"


def test_chair_type_slug_unique_index_exists_on_postgres(pg_engine, first_boot):
    indexes = {index["name"]: index for index in inspect(pg_engine).get_indexes("chair_types")}
    assert indexes["ux_chair_types_slug"]["unique"]
    assert "0004_chair_type_slug_unique" in first_boot["migrations"]


def test_placement_lookup_indexes_exist_on_postgres(pg_engine, first_boot):
    indexes = {index["name"] for index in inspect(pg_engine).get_indexes("placements")}
    assert {"ix_placements_brand_id", "ix_placements_operator_id"} <= indexes
    assert "0005_placement_lookup_indexes" in first_boot["migrations"]


def test_suggest_index_exists_and_serves_queries_on_postgres(pg_engine, first_boot):
    from app.routes.public import api_suggest

    assert "suggest_index" in first_boot["tables"]
    indexes = {index["name"] for index in inspect(pg_engine).get_indexes("suggest_index")}
    assert "ix_suggest_index_entity" in indexes
    assert "0006_suggest_name_index" in first_boot["migrations"]

    session = _session_factory(pg_engine)
    slug = "pg-suggest-index-venue"
    with session() as db:
        venue = models.Venue(
            name="Sugesti Postgres Unik",
            slug=slug,
            category="mall",
            address="Jl. Suggest No. 1",
            admin_city="Jakarta Pusat",
            latitude=-6.2,
            longitude=106.8,
        )
        db.add(venue)
        db.commit()
        try:
            statements: list[tuple[str, object]] = []

            def capture(conn, cursor, statement, parameters, context, executemany):
                if statement.lstrip().upper().startswith("SELECT"):
                    statements.append((statement, parameters))

            tokens = sorted(
                db.scalars(
                    select(models.SuggestIndex.ngram).where(
                        models.SuggestIndex.entity_id == venue.id
                    )
                ).all()
            )
            event.listen(pg_engine, "before_cursor_execute", capture)
            try:
                result = api_suggest(q="SUGESTI POSTGRES", db=db)
            finally:
                event.remove(pg_engine, "before_cursor_execute", capture)
            assert "su" in tokens
            assert slug in [item["slug"] for item in result["venues"]]
            indexed = [statement for statement, _ in statements if "suggest_index" in statement]
            assert indexed, "\n---\n".join(str(item) for item in statements)
            assert all("LIKE" not in statement.upper() for statement, _ in statements)
        finally:
            db.delete(venue)
            db.commit()


def test_rate_limit_buckets_are_shared_on_postgres(pg_engine, first_boot):
    from app.security import SlidingWindowLimiter

    assert "rate_limit_buckets" in first_boot["tables"]
    assert "0007_rate_limit_buckets" in first_boot["migrations"]
    indexes = {index["name"] for index in inspect(pg_engine).get_indexes("rate_limit_buckets")}
    assert "ix_rate_limit_buckets_scope_updated" in indexes

    now = [1000.0]
    session = _session_factory(pg_engine)
    first = SlidingWindowLimiter(
        max_events=2,
        window_seconds=10,
        scope="pg-rate-limit-test",
        session_factory=session,
        clock=lambda: now[0],
    )
    second = SlidingWindowLimiter(
        max_events=2,
        window_seconds=10,
        scope="pg-rate-limit-test",
        session_factory=session,
        clock=lambda: now[0],
    )
    with pg_engine.begin() as conn:
        conn.execute(text("DELETE FROM rate_limit_buckets WHERE scope = 'pg-rate-limit-test'"))
    try:
        assert first.allow("ip") is True
        now[0] += 1
        assert first.allow("ip") is True
        now[0] += 1
        assert second.allow("ip") is False
        now[0] += 11
        assert second.allow("ip") is True
    finally:
        with pg_engine.begin() as conn:
            conn.execute(text("DELETE FROM rate_limit_buckets WHERE scope = 'pg-rate-limit-test'"))


def test_rate_limit_buckets_serialize_concurrent_worker_attempts_on_postgres(pg_engine, first_boot):
    import threading

    from app.security import SlidingWindowLimiter

    scope = "pg-rate-limit-concurrency"
    session = _session_factory(pg_engine)
    with pg_engine.begin() as conn:
        conn.execute(
            text("DELETE FROM rate_limit_buckets WHERE scope = :scope"),
            {"scope": scope},
        )
    limiters = [
        SlidingWindowLimiter(
            max_events=1,
            window_seconds=10,
            scope=scope,
            session_factory=session,
            clock=lambda: 1000.0,
        )
        for _ in range(2)
    ]
    barrier = threading.Barrier(2)
    results = []

    def attempt(limiter):
        barrier.wait(timeout=5)
        results.append(limiter.allow("ip"))

    try:
        threads = [threading.Thread(target=attempt, args=(limiter,)) for limiter in limiters]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        assert sorted(results) == [False, True]
    finally:
        with pg_engine.begin() as conn:
            conn.execute(
                text("DELETE FROM rate_limit_buckets WHERE scope = :scope"),
                {"scope": scope},
            )


def test_run_migrations_serializes_concurrent_workers(pg_engine, first_boot, monkeypatch):
    """Two workers booting together must not race schema_migrations inserts."""
    import threading

    probe_name = "9999_concurrent_boot_probe"
    with pg_engine.begin() as conn:
        conn.execute(
            text("DELETE FROM schema_migrations WHERE name = :name"),
            {"name": probe_name},
        )
    monkeypatch.setitem(app_db.SCHEMA_MIGRATIONS, probe_name, ("SELECT pg_sleep(0.5)",))

    errors = []
    barrier = threading.Barrier(2)

    def worker():
        try:
            barrier.wait(timeout=5)
            app_db.run_migrations()
        except Exception as exc:  # pragma: no cover - surfaced through the assertion
            errors.append(exc)

    try:
        with patch.object(app_db, "engine", pg_engine):
            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)

        assert errors == []
        with pg_engine.connect() as conn:
            count = conn.execute(
                text("SELECT COUNT(*) FROM schema_migrations WHERE name = :name"),
                {"name": probe_name},
            ).scalar()
        assert count == 1
    finally:
        with pg_engine.begin() as conn:
            conn.execute(
                text("DELETE FROM schema_migrations WHERE name = :name"),
                {"name": probe_name},
            )


def test_write_read_roundtrip(pg_engine, first_boot):
    """Insert and read back one row; an existing schema alone proves nothing."""
    assert "venues" in first_boot["tables"]

    slug = "pg-roundtrip-venue"
    session = _session_factory(pg_engine)
    with session() as db:
        # Remove any row an earlier local run may have left behind.
        stale = db.scalar(select(models.Venue).where(models.Venue.slug == slug))
        if stale is not None:
            db.delete(stale)
            db.commit()

        venue = models.Venue(
            name="Venue Roundtrip Postgres",
            slug=slug,
            category="mall",
            address="Jl. Roundtrip No. 1",
            admin_city="Jakarta Pusat",
            district="Tanah Abang",
            latitude=-6.2,
            longitude=106.8,
            opening_hours="Setiap hari (uji)",
        )
        db.add(venue)
        db.commit()
        db.refresh(venue)

        found = db.scalar(select(models.Venue).where(models.Venue.slug == slug))
        assert found is not None, "row inserted but not readable"
        assert found.id == venue.id
        assert found.latitude == pytest.approx(-6.2)
        assert found.created_at.tzinfo is not None, "timezone-aware timestamp lost in transit"

        db.delete(found)
        db.commit()


def test_admin_type_save_rejects_overflowing_text_on_postgres(pg_engine, first_boot):
    """Admin feature-map validation must prevent PostgreSQL varchar overflow.

    SQLite stores oversized strings silently; PostgreSQL raises DataError once
    a value exceeds the declared varchar length. This exercises the real route
    against the server so the boundary is proven on the engine CI deploys.
    """
    from fastapi.testclient import TestClient

    from app.db import get_db
    from app.main import app

    brand_slug = "merk-uji-batas-pg"
    type_slug = "tipe-uji-batas-pg"
    session = _session_factory(pg_engine)

    with session() as db:
        stale_type = db.scalar(select(models.ChairType).where(models.ChairType.slug == type_slug))
        if stale_type is not None:
            for mapping in list(stale_type.body_areas):
                db.delete(mapping)
            db.flush()
            stale_brand = stale_type.brand
            db.delete(stale_type)
            db.flush()
            if stale_brand is not None:
                db.delete(stale_brand)
            db.commit()

    with session() as db:
        brand = models.Brand(name="Merk Uji Batas PG", slug=brand_slug)
        chair_type = models.ChairType(brand=brand, name="Tipe Uji Batas PG", slug=type_slug)
        db.add_all([brand, chair_type])
        db.flush()
        areas = {
            area.code: area
            for area in db.scalars(
                select(models.BodyArea).where(models.BodyArea.code.in_(["punggung", "leher_bahu"]))
            ).all()
        }
        mapping = models.ChairTypeBodyArea(
            chair_type_id=chair_type.id,
            body_area_id=areas["punggung"].id,
            support_status="belum_dikonfirmasi",
        )
        db.add(mapping)
        db.commit()
        brand_id, chair_type_id, mapping_id = brand.id, chair_type.id, mapping.id

    def _pg_db():
        db = session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _pg_db
    try:
        with TestClient(app) as admin:
            admin.get("/masuk")
            login_response = admin.post(
                "/masuk",
                data={
                    "csrf_token": admin.cookies.get("kpf_csrf") or "",
                    "email": "admin@example.com",
                    "password": "Admin123!",
                },
                follow_redirects=False,
            )
            assert login_response.status_code == 303
            token = admin.cookies.get("kpf_csrf") or ""

            overflow = admin.post(
                f"/admin/master-tipe/{chair_type_id}",
                data={
                    "csrf_token": token,
                    f"status_{mapping_id}": "didukung",
                    f"mechanism_{mapping_id}": "roller",
                    f"source_{mapping_id}": "s" * 301,
                },
                follow_redirects=False,
            )
            assert overflow.status_code == 400
            assert "Kolom source_note maksimal 300 karakter" in overflow.text
            with session() as db:
                mapping = db.get(models.ChairTypeBodyArea, mapping_id)
                db.refresh(mapping)
                assert mapping.support_status == "belum_dikonfirmasi"
                assert mapping.source_note is None

            boundary = admin.post(
                f"/admin/master-tipe/{chair_type_id}",
                data={
                    "csrf_token": token,
                    f"status_{mapping_id}": "didukung",
                    f"mechanism_{mapping_id}": "roller",
                    f"source_{mapping_id}": "s" * 300,
                },
                follow_redirects=False,
            )
            assert boundary.status_code == 303
            with session() as db:
                mapping = db.get(models.ChairTypeBodyArea, mapping_id)
                db.refresh(mapping)
                assert mapping.support_status == "didukung"
                assert mapping.mechanism == "roller"
                assert mapping.source_note == "s" * 300
    finally:
        app.dependency_overrides.pop(get_db, None)
        with session() as db:
            mapping = db.get(models.ChairTypeBodyArea, mapping_id)
            if mapping is not None:
                db.delete(mapping)
            chair_type = db.get(models.ChairType, chair_type_id)
            if chair_type is not None:
                db.delete(chair_type)
            brand = db.get(models.Brand, brand_id)
            if brand is not None:
                db.delete(brand)
            db.commit()


@pytest.mark.skipif(
    shutil.which("pg_dump") is None or shutil.which("pg_restore") is None,
    reason="PostgreSQL client tools (pg_dump/pg_restore) are not on PATH",
)
def test_backup_verify_and_restore_roundtrip_on_postgres(pg_engine, first_boot, tmp_path):
    """Real pg_dump/pg_restore roundtrip, including legacy manifest verification."""
    from app import backup as kpf_backup

    session = _session_factory(pg_engine)
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    (uploads / "staged-abc123.jpg").write_bytes(b"photo-bytes")
    env = {"DATABASE_URL": POSTGRES_URL, "UPLOAD_DIR": str(uploads)}

    slug = "pg-backup-roundtrip-venue"
    with session() as db:
        old = db.scalar(select(models.Venue).where(models.Venue.slug == slug))
        if old is not None:
            db.delete(old)
            db.commit()
        venue = models.Venue(
            name="Gedung Backup PostgreSQL",
            slug=slug,
            category="mall",
            address="Jl. Backup No. 1",
            admin_city="Jakarta Pusat",
            latitude=-6.2,
            longitude=106.8,
        )
        db.add(venue)
        db.commit()
        venue_id = venue.id

    try:
        backup_dir = kpf_backup.backup(tmp_path / "backups", env)
        manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["database"] == "postgresql"
        assert (backup_dir / "database.dump").is_file()
        assert manifest["database_sha256"]
        assert manifest["uploads_sha256"]
        kpf_backup.verify(backup_dir)

        with session() as db:
            venue = db.get(models.Venue, venue_id)
            venue.name = "Diubah Setelah Backup"
            db.commit()
        (uploads / "staged-abc123.jpg").write_bytes(b"changed")

        with pytest.raises(kpf_backup.BackupError, match="--force"):
            kpf_backup.restore(backup_dir, env, force=False)

        kpf_backup.restore(backup_dir, env, force=True)

        with session() as db:
            venue = db.get(models.Venue, venue_id)
            assert venue is not None
            assert venue.name == "Gedung Backup PostgreSQL"
        assert (uploads / "staged-abc123.jpg").read_bytes() == b"photo-bytes"

        legacy = tmp_path / "legacy"
        shutil.copytree(backup_dir, legacy)
        legacy_manifest = dict(manifest)
        legacy_manifest.pop("database_sha256")
        legacy_manifest.pop("uploads_sha256")
        (legacy / "manifest.json").write_text(json.dumps(legacy_manifest), encoding="utf-8")
        kpf_backup.verify(legacy)
        (legacy / "database.dump").write_bytes(b"not a valid postgres dump")
        with pytest.raises(kpf_backup.BackupError, match="pg_restore gagal"):
            kpf_backup.verify(legacy)
    finally:
        with session() as db:
            venue = db.get(models.Venue, venue_id)
            if venue is not None:
                db.delete(venue)
                db.commit()
