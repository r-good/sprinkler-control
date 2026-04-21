"""
Database initialisation and session management.
Call init_db() once at startup. Use get_session() everywhere else.

get_session() returns a thread-local scoped session — each thread
automatically gets its own session, making APScheduler background
threads safe to use without any other changes.
"""

from contextlib import contextmanager
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, scoped_session, Session

import config
from models import Base

_engine = None
_SessionFactory = None
_ScopedSession = None


def init_db(url: str | None = None) -> None:
    """Create engine, apply schema, prepare session factory."""
    global _engine, _SessionFactory, _ScopedSession
    db_url = url or config.DATABASE_URL
    _engine = create_engine(
        db_url,
        connect_args={"check_same_thread": False} if "sqlite" in db_url else {},
    )
    # Enable WAL mode and foreign keys for SQLite
    if "sqlite" in db_url:

        @event.listens_for(_engine, "connect")
        def set_sqlite_pragma(conn, _):
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(_engine)
    _SessionFactory = sessionmaker(bind=_engine, expire_on_commit=False)
    _ScopedSession = scoped_session(_SessionFactory)


def get_session() -> Session:
    if _ScopedSession is None:
        raise RuntimeError("Database not initialised — call init_db() first.")
    return _ScopedSession()


@contextmanager
def session_scope():
    """Transactional context manager: commits on success, rolls back on error."""
    session = get_session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
