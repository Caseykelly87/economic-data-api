from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings
from app.core.errors import ServiceUnavailableError


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Process-wide engine, built on first use so that importing the app
    never needs database settings. create_engine does not connect; the
    first query does, and gives up after DB_CONNECT_TIMEOUT seconds."""
    settings = get_settings()
    if not settings.database_configured:
        raise ServiceUnavailableError(settings.database_not_configured_reason)
    return create_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=settings.DB_POOL_SIZE,
        max_overflow=settings.DB_MAX_OVERFLOW,
        pool_recycle=settings.DB_POOL_RECYCLE_SECONDS,
        pool_timeout=settings.DB_CONNECT_TIMEOUT,
        connect_args={"connect_timeout": settings.DB_CONNECT_TIMEOUT},
    )


@lru_cache(maxsize=1)
def get_sessionmaker() -> sessionmaker:
    return sessionmaker(bind=get_engine(), autocommit=False, autoflush=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Iterator[Session]:
    """FastAPI dependency for the macro routes. Raises
    ServiceUnavailableError (HTTP 503) when no database is configured."""
    settings = get_settings()
    if not settings.database_configured:
        raise ServiceUnavailableError(settings.database_not_configured_reason)
    db = get_sessionmaker()()
    try:
        yield db
    finally:
        db.close()


def get_optional_db() -> Iterator[Session | None]:
    """Like get_db, but yields None when no database is configured. Used
    by /health, which reports that state instead of failing."""
    if not get_settings().database_configured:
        yield None
        return
    yield from get_db()
