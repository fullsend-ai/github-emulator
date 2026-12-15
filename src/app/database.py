from sqlalchemy import event, make_url, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings
from app.database_diag import instrument_sqlite_engine


class Base(DeclarativeBase):
    pass


def _pool_args(url: str) -> dict:
    """Pool sizing for a file-backed SQLite database.

    An in-memory database (``:memory:``, a ``mode=memory`` URI, or no
    database name at all) uses a single shared connection (StaticPool),
    which takes no size.
    """
    parsed = make_url(url)
    database = parsed.database or ""
    in_memory = (
        database in ("", ":memory:")
        or "mode=memory" in database
        or parsed.query.get("mode") == "memory"
    )
    if parsed.get_backend_name() == "sqlite" and not in_memory:
        return {
            "pool_size": settings.SQLITE_POOL_SIZE,
            "max_overflow": settings.SQLITE_MAX_OVERFLOW,
        }
    return {}


def sqlite_connect_args() -> dict:
    """Driver arguments for the emulator's SQLite connections."""
    return {
        "check_same_thread": False,
        "timeout": settings.SQLITE_BUSY_TIMEOUT_MS / 1000,
    }


def _configure_sqlite_connection(dbapi_connection, connection_record):
    """Apply SQLite pragmas to every pooled connection."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute(f"PRAGMA busy_timeout={settings.SQLITE_BUSY_TIMEOUT_MS}")
    finally:
        cursor.close()


def apply_sqlite_connection_policy(engine) -> None:
    """Give every connection of a SQLite engine WAL and the busy timeout.

    The test suite applies this to its own engine too, so tests meet SQLite
    writer contention as the server does: without it they ran in rollback-
    journal mode, where a commit also blocks readers.
    """
    if engine.sync_engine.dialect.name == "sqlite":
        event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)


engine = create_async_engine(
    settings.DATABASE_URL,
    echo=False,
    # Errors and logs leave out bound values: a rendered job step can hold
    # a secret, and a failed statement's error is logged.
    hide_parameters=True,
    connect_args=sqlite_connect_args(),
    **_pool_args(settings.DATABASE_URL),
)
apply_sqlite_connection_policy(engine)
instrument_sqlite_engine(engine)

async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_db():
    async with async_session() as session:
        try:
            yield session
        finally:
            await session.close()


async def init_db():
    """Upgrade the schema and configure the SQLite connection policy."""
    from app.migrations import upgrade_database

    await upgrade_database(settings.DATABASE_URL)
    async with engine.begin() as conn:
        if settings.DATABASE_URL.startswith("sqlite"):
            await conn.execute(text("PRAGMA journal_mode=WAL"))
            await conn.execute(text(f"PRAGMA busy_timeout={settings.SQLITE_BUSY_TIMEOUT_MS}"))
