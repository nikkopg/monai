"""Tests for migration 015 (FOUND-04, D-01, D-03) on a throwaway scratch database.

Runs against a random-named scratch DB (migration_helpers.py), created and dropped on the same server as
conftest's guarded DATABASE_URL. Never touches the live `monai`, and never
downgrades `monai_test` itself. All seed values are synthetic.
"""
import secrets

import pytest
import sqlalchemy.exc
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from backend.tests.migration_helpers import _cfg, _columns, _counts, scratch_url

PRE_015 = "e7f3b1a9c204"
REV_015 = "f5c8a2d7e319"
NEW_COLUMNS = {"channel", "supersedes_id", "code", "failed_attempts", "status_changed_at"}


def _has_objects(engine) -> tuple[bool, set[str]]:
    with engine.connect() as c:
        ck = c.execute(
            text(
                "SELECT count(*) FROM pg_constraint WHERE conname = 'ck_proposals_channel' "
                "AND conrelid = 'proposals'::regclass"
            )
        ).scalar()
        idx = {
            r[0]
            for r in c.execute(
                text(
                    "SELECT indexname FROM pg_indexes WHERE tablename = 'proposals' "
                    "AND indexname IN ('ix_proposals_status_changed_at', 'ix_proposals_pending_expires')"
                )
            )
        }
    return bool(ck), idx


_INSERT = text(
    "INSERT INTO proposals (id, token, operation, payload, status, expires_at, created_at, confirmed_at) "
    "VALUES (gen_random_uuid(), :tok, 'add_transaction', "
    "CAST('{\"operation\": \"add_transaction\", \"rows\": []}' AS jsonb), :st, "
    "'2020-01-01 00:15:00+00', '2020-01-01 00:00:00+00', :conf)"
)


def test_015_upgrade_rerun_downgrade_preserve_rows(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_015)
    engine = create_engine(scratch_url)
    try:
        with engine.connect() as c:
            assert c.execute(text("SELECT current_database()")).scalar() == make_url(scratch_url).database

        seeds = [
            ("confirmed", "2020-01-01 00:01:00+00"),
            ("rejected", None),
            ("pending", None),
        ]
        with engine.begin() as c:
            for st, conf in seeds:
                c.execute(_INSERT, {"tok": secrets.token_urlsafe(32), "st": st, "conf": conf})

        before = _counts(engine)
        command.upgrade(cfg, REV_015)
        with engine.connect() as c:
            assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == REV_015
        assert _counts(engine) == before

        with engine.connect() as c:
            bad = c.execute(
                text(
                    "SELECT count(*) FROM proposals WHERE channel <> 'chat' OR failed_attempts <> 0 "
                    "OR code IS NOT NULL OR supersedes_id IS NOT NULL "
                    "OR status_changed_at IS DISTINCT FROM COALESCE(confirmed_at, created_at)"
                )
            ).scalar()
        assert bad == 0

        ck, idx = _has_objects(engine)
        assert ck and idx == {"ix_proposals_status_changed_at", "ix_proposals_pending_expires"}

        with pytest.raises(sqlalchemy.exc.IntegrityError):
            with engine.begin() as c:
                c.execute(
                    text(
                        "INSERT INTO proposals (id, token, operation, payload, status, expires_at, channel) "
                        "VALUES (gen_random_uuid(), :tok, 'add_transaction', CAST('{}' AS jsonb), "
                        "'pending', '2020-01-01 00:15:00+00', 'bogus')"
                    ),
                    {"tok": secrets.token_urlsafe(32)},
                )
        assert _counts(engine) == before

        cols = set(_columns(engine, "proposals"))
        command.stamp(cfg, PRE_015)
        command.upgrade(cfg, REV_015)
        assert _counts(engine) == before
        assert set(_columns(engine, "proposals")) == cols

        command.downgrade(cfg, PRE_015)
        assert not (set(_columns(engine, "proposals")) & NEW_COLUMNS)
        ck, idx = _has_objects(engine)
        assert not ck and not idx
        assert _counts(engine) == before
    finally:
        engine.dispose()
