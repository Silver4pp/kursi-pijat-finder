import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.pool import NullPool

BASE_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = BASE_DIR / "data"

# Uploads live next to the database by default. Override with UPLOAD_DIR when the
# app runs from a read-only checkout or in a container with a mounted volume.
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR") or (DATA_DIR / "uploads")).resolve()

DEFAULT_DATABASE_URL = f"sqlite:///{DATA_DIR / 'app.db'}"


def _database_reachable(url: str) -> bool:
    """True when a configured database answers a trivial query.

    SQLite is the local fallback itself, so it is always considered reachable;
    only an external server (PostgreSQL/Supabase) needs probing. Failures stay
    silent: the configured URL and its credentials must never reach stdout,
    logs, or exception messages.
    """
    if url.startswith("sqlite"):
        return True
    probe = None
    try:
        probe = create_engine(url, connect_args={"connect_timeout": 5}, poolclass=NullPool)
        with probe.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
    finally:
        if probe is not None:
            probe.dispose()


def resolve_database_url(configured: str | None) -> str:
    """Pick the database using the two configured flows.

    Flow 1: DATABASE_URL unset or unreachable -> local SQLite dummy.
    Flow 2: DATABASE_URL set and reachable -> that database.
    """
    configured = (configured or "").strip()
    if not configured:
        return DEFAULT_DATABASE_URL
    # Supabase hands out plain postgresql:// URLs, but SQLAlchemy only maps
    # that scheme to psycopg2; point it at the installed psycopg 3 driver.
    if configured.startswith("postgresql://"):
        configured = "postgresql+psycopg://" + configured.removeprefix("postgresql://")
    if _database_reachable(configured):
        return configured
    return DEFAULT_DATABASE_URL


# The URL the operator asked for (before any fallback) and the URL in use.
# Keeping both lets startup judge intent and report a blocked fallback without
# ever printing either value.
REQUESTED_DATABASE_URL = (os.getenv("DATABASE_URL") or "").strip()
DATABASE_URL = resolve_database_url(REQUESTED_DATABASE_URL)
IS_SQLITE = DATABASE_URL.startswith("sqlite")
IS_MEMORY_SQLITE = IS_SQLITE and ":memory:" in DATABASE_URL

# True when an external database was configured but answered unreachable, so
# the app had to start on the local SQLite fallback instead.
DATABASE_FALLBACK_USED = (
    bool(REQUESTED_DATABASE_URL)
    and not REQUESTED_DATABASE_URL.startswith("sqlite")
    and DATABASE_URL == DEFAULT_DATABASE_URL
)


def fallback_block_reason(allow_fallback: bool) -> str | None:
    """Blocking startup message when fallback happened but is not permitted.

    The text names no host, URL, or credential, so it is safe for any console.
    """
    if not DATABASE_FALLBACK_USED or allow_fallback:
        return None
    return (
        "Database eksternal yang dikonfigurasi tidak dapat dihubungi dan "
        "ALLOW_DATABASE_FALLBACK=0, jadi aplikasi menolak berjalan dengan "
        "SQLite lokal yang kosong. Periksa koneksi database, atau set "
        "ALLOW_DATABASE_FALLBACK=1 bila memang bermaksud memakai SQLite lokal."
    )


def fallback_warning() -> str | None:
    """Warning when the local fallback is active and permitted, or None."""
    if not DATABASE_FALLBACK_USED:
        return None
    return (
        "Database eksternal yang dikonfigurasi tidak terjangkau; aplikasi "
        "memakai SQLite lokal. Set ALLOW_DATABASE_FALLBACK=0 bila ini tidak "
        "diinginkan agar aplikasi gagal start."
    )


connect_args = {"check_same_thread": False} if IS_SQLITE else {}
engine = create_engine(
    DATABASE_URL,
    connect_args=connect_args,
    pool_pre_ping=True,
)

if IS_SQLITE and not IS_MEMORY_SQLITE:

    @event.listens_for(engine, "connect")
    def _apply_sqlite_pragmas(dbapi_connection, _connection_record):
        """Make SQLite usable behind a multi-request ASGI server.

        WAL lets readers proceed while a writer holds the lock, busy_timeout
        turns immediate "database is locked" errors into a short wait, and
        foreign_keys makes the schema's references real instead of decorative.
        """
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA synchronous=NORMAL")
        finally:
            cursor.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


# Arbitrary constant key for pg_advisory_xact_lock so concurrent workers booting
# at the same time apply schema migrations one at a time.
MIGRATION_LOCK_KEY = 0x4B50465F


def _ensure_photo_storage_name_constraint(conn) -> None:
    """Add the staged-name guard to photos tables created before the constraint existed."""
    if conn.dialect.name == "postgresql":
        exists = conn.execute(
            text(
                "SELECT 1 FROM pg_constraint "
                "WHERE conname = 'ck_photos_storage_name' "
                "AND conrelid = 'photos'::regclass"
            )
        ).first()
        if exists is None:
            conn.execute(
                text(
                    "ALTER TABLE photos ADD CONSTRAINT ck_photos_storage_name "
                    "CHECK (substr(storage_name, 1, 7) = 'staged-')"
                )
            )
        return
    # SQLite cannot add a table constraint in place; triggers enforce the same
    # prefix rule for new writes while upload_path() still guards reads.
    conn.execute(
        text(
            "CREATE TRIGGER IF NOT EXISTS trg_photos_storage_name_insert "
            "BEFORE INSERT ON photos FOR EACH ROW "
            "WHEN substr(NEW.storage_name, 1, 7) != 'staged-' "
            "BEGIN SELECT RAISE(ABORT, 'ck_photos_storage_name'); END"
        )
    )
    conn.execute(
        text(
            "CREATE TRIGGER IF NOT EXISTS trg_photos_storage_name_update "
            "BEFORE UPDATE ON photos FOR EACH ROW "
            "WHEN substr(NEW.storage_name, 1, 7) != 'staged-' "
            "BEGIN SELECT RAISE(ABORT, 'ck_photos_storage_name'); END"
        )
    )


def _ensure_chair_type_slug_unique(conn) -> None:
    """Deduplicate legacy chair type slugs before adding the unique index."""
    rows = conn.execute(text("SELECT id, slug FROM chair_types ORDER BY slug, id")).all()
    taken = {row[1] for row in rows}
    seen = set()
    for row_id, slug in rows:
        if slug not in seen:
            seen.add(slug)
            continue
        base = (slug or "")[:160].rstrip("-") or "tipe"
        number = 2
        candidate = f"{base}-{number}"
        while candidate in taken:
            number += 1
            candidate = f"{base}-{number}"
        taken.add(candidate)
        conn.execute(
            text("UPDATE chair_types SET slug = :slug WHERE id = :id"),
            {"slug": candidate, "id": row_id},
        )
    conn.execute(
        text("CREATE UNIQUE INDEX IF NOT EXISTS ux_chair_types_slug ON chair_types (slug)")
    )


def _backfill_suggest_index(conn) -> None:
    """Create and repopulate the autocomplete bigram index from current names."""
    from . import models

    models.SuggestIndex.__table__.create(conn, checkfirst=True)
    conn.execute(text("DELETE FROM suggest_index"))
    rows = []
    for kind, table in (("venue", "venues"), ("spot", "spots"), ("brand", "brands")):
        for entity_id, name in conn.execute(text(f"SELECT id, name FROM {table}")):
            rows.extend(
                {"kind": kind, "ngram": gram, "entity_id": entity_id}
                for gram in models.suggest_ngrams(name)
            )
    if rows:
        conn.execute(models.SuggestIndex.__table__.insert(), rows)


def _ensure_rate_limit_buckets(conn) -> None:
    """Create the shared rate-limit table for databases migrated before it existed."""
    from . import models

    models.RateLimitBucket.__table__.create(conn, checkfirst=True)
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_rate_limit_buckets_scope_updated"
            " ON rate_limit_buckets (scope, updated_at)"
        )
    )


# create_all only creates missing tables, so schema changes to existing tables
# are applied here as idempotent migrations tracked in schema_migrations.
SCHEMA_MIGRATIONS = {
    "0001_status_indexes": (
        "CREATE INDEX IF NOT EXISTS ix_change_requests_status ON change_requests (status)",
        "CREATE INDEX IF NOT EXISTS ix_rating_versions_status ON rating_versions (status)",
    ),
    "0002_query_indexes": (
        "CREATE INDEX IF NOT EXISTS ix_placements_publication"
        " ON placements (chair_type_id, is_published, effective_to)",
        "CREATE INDEX IF NOT EXISTS ix_change_requests_status_created"
        " ON change_requests (status, created_at, id)",
        "CREATE INDEX IF NOT EXISTS ix_rating_versions_status_created"
        " ON rating_versions (status, created_at, id)",
        "CREATE INDEX IF NOT EXISTS ix_sessions_expires_at ON sessions (expires_at)",
        "CREATE INDEX IF NOT EXISTS ix_anonymous_subjects_last_seen"
        " ON anonymous_subjects (last_seen_at)",
    ),
    "0003_photos_storage_name_check": (_ensure_photo_storage_name_constraint,),
    "0004_chair_type_slug_unique": (_ensure_chair_type_slug_unique,),
    "0005_placement_lookup_indexes": (
        "CREATE INDEX IF NOT EXISTS ix_placements_brand_id ON placements (brand_id)",
        "CREATE INDEX IF NOT EXISTS ix_placements_operator_id ON placements (operator_id)",
    ),
    "0006_suggest_name_index": (_backfill_suggest_index,),
    "0007_rate_limit_buckets": (_ensure_rate_limit_buckets,),
}


def _ensure_directory_writable(path: Path) -> None:
    """Create a directory and prove it accepts writes before serving traffic."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path, prefix=".kpf-write-test-", delete=True):
            pass
    except OSError as exc:
        raise RuntimeError(f"Direktori {path} tidak dapat ditulis: {exc.strerror or exc}") from exc


def ensure_data_dirs() -> None:
    """Create the database and upload directories on demand, not at import time.

    Importing app.db must stay side-effect free so tooling (tests, migrations,
    static analysis) can import the models without touching the filesystem.
    """
    _ensure_directory_writable(UPLOAD_DIR)
    if IS_SQLITE and not IS_MEMORY_SQLITE:
        # Only create the directory that actually holds the configured database,
        # so a test run pointed at a temp path never leaves data/ behind.
        db_parent = Path(DATABASE_URL.split("///", 1)[-1]).resolve().parent
        _ensure_directory_writable(db_parent)


def _acquire_migration_lock(conn) -> None:
    """Serialize migrations on PostgreSQL; SQLite already locks writers."""
    if conn.dialect.name != "postgresql":
        return
    conn.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": MIGRATION_LOCK_KEY},
    )


def run_migrations() -> None:
    """Apply pending schema migrations and record them in schema_migrations."""
    with engine.begin() as conn:
        _acquire_migration_lock(conn)
        conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "name VARCHAR(100) PRIMARY KEY, applied_at VARCHAR(40) NOT NULL)"
            )
        )
        applied = {row[0] for row in conn.execute(text("SELECT name FROM schema_migrations"))}
        for name, statements in SCHEMA_MIGRATIONS.items():
            if name in applied:
                continue
            for statement in statements:
                if callable(statement):
                    statement(conn)
                else:
                    conn.execute(text(statement))
            conn.execute(
                text(
                    "INSERT INTO schema_migrations (name, applied_at) VALUES (:name, :applied_at)"
                ),
                {"name": name, "applied_at": datetime.now(UTC).isoformat()},
            )


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
