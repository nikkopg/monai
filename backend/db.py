"""SQLAlchemy engine, session factory, and FastAPI dependency.

Schema is fully Alembic-managed after Phase 1. The former init_db() function
and the _DATE_HELPERS_VIEW SQL string have been removed — schema bootstrap now
happens via `alembic upgrade head` in the Docker entrypoint (D-04, D-02).
"""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.config import DATABASE_URL

# hide_parameters: a DBAPIError string would otherwise carry bound values (the
# user's question and answer text) into any log line that prints it (WR-04).
engine = create_engine(DATABASE_URL, pool_pre_ping=True, hide_parameters=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


# `with get_session_sync() as db:` for code outside a FastAPI dependency; closes, never commits.
get_session_sync = SessionLocal


def get_session():
    """FastAPI dependency — yields a session, always closes it."""
    with SessionLocal() as db:
        yield db
