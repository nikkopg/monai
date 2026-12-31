"""Admin context and database session for the hand-run live audit tests.

These tests run by hand against the live database, never through backend/tests/conftest.py.
After migration 026 the ORM owner default needs a user in context, and a hand-run audit acts
as the admin (Phase 47 owner ruling O1). The fixture reads the admin id and writes nothing.
"""
import pytest


@pytest.fixture(autouse=True)
def _audit_acts_as_admin():
    from backend import scope, users

    principal = users.principal_for(None)
    assert principal is not None, "no active admin to act as"
    token = scope.CURRENT_USER_ID.set(principal.user_id)
    yield
    scope.CURRENT_USER_ID.reset(token)


@pytest.fixture()
def db_session():
    """A session that is always rolled back: a live audit must never persist anything."""
    from backend.db import SessionLocal

    db = SessionLocal()
    try:
        yield db
    finally:
        db.rollback()
        db.close()
