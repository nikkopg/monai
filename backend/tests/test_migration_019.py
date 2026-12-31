"""Tests for migration 019 (external MCP servers, selections, calls) on a scratch DB.

Migration tests run against a random-named scratch DB (migration_helpers.py), created and dropped on the same
server as conftest's guarded DATABASE_URL. Never touches the live `monai`. The
model-parity tests at the bottom use conftest's `monai_test`. All values are
synthetic.
"""
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DataError, IntegrityError

from backend.tests.migration_helpers import _cfg, _counts, _has_index, _has_table, scratch_url

PRE_019 = "22645aa717c0"
REV_019 = "20116eb89bff"
NEW_TABLES = ("mcp_servers", "thread_mcp_servers", "ext_calls")

INDEXES = ("ix_ext_calls_pending", "ix_ext_calls_turn", "ix_ext_calls_thread")


def _insert_server(c, **over):
    p = dict(slug="zz-mig", transport="http", url="https://zz.example.com/mcp", command=None)
    p.update(over)
    return c.execute(
        text(
            "INSERT INTO mcp_servers (slug, transport, url, command) "
            "VALUES (:slug, :transport, :url, :command) RETURNING id"
        ),
        p,
    ).scalar()


def _insert_call(c, thread_id, server_id=None, message_id=None, **over):
    p = dict(
        t=thread_id, turn=uuid.uuid4(), m=message_id, s=server_id,
        appr="approved", via="user", receipt=None, reason=None,
    )
    p.update(over)
    return c.execute(
        text(
            "INSERT INTO ext_calls (thread_id, turn_id, message_id, server_id, server_slug, "
            "tool, args, args_sha256, destination, leaves_machine, reason, approval, "
            "decided_via, expires_at, receipt) VALUES (:t, :turn, :m, :s, 'zz-mig', 'zz_tool', "
            "CAST('{\"q\": \"zz\"}' AS jsonb), repeat('0', 64), 'zz.example.com', true, "
            ":reason, :appr, :via, now() + interval '15 minutes', :receipt) RETURNING id"
        ),
        p,
    ).scalar()


def test_019_upgrade_rerun_downgrade_preserve_rows(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, PRE_019)
    engine = create_engine(scratch_url)
    try:
        with engine.connect() as c:
            assert c.execute(text("SELECT current_database()")).scalar() == make_url(scratch_url).database
        with engine.begin() as c:
            c.execute(text("INSERT INTO threads (id, title) VALUES (:i, 'zz migration')"), {"i": uuid.uuid4()})
        before = _counts(engine)
        command.upgrade(cfg, REV_019)
        with engine.connect() as c:
            assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == REV_019
        assert all(_has_table(engine, t) for t in NEW_TABLES)
        assert all(_has_index(engine, i) for i in INDEXES)
        after = _counts(engine)
        assert all(after.pop(t) == 0 for t in NEW_TABLES)
        assert after == before

        # re-run is a no-op (entrypoint.sh runs upgrade on every boot)
        command.stamp(cfg, PRE_019)
        command.upgrade(cfg, REV_019)
        again = _counts(engine)
        assert all(again.pop(t) == 0 for t in NEW_TABLES)
        assert again == before

        command.downgrade(cfg, "-1")
        assert not any(_has_table(engine, t) for t in NEW_TABLES)
        assert not any(_has_index(engine, i) for i in INDEXES)
        assert _counts(engine) == before

        command.upgrade(cfg, "head")
        assert all(_has_table(engine, t) for t in NEW_TABLES)
    finally:
        engine.dispose()


def test_019_constraints(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, REV_019)
    engine = create_engine(scratch_url)
    try:
        with engine.begin() as c:
            thread_id = uuid.uuid4()
            c.execute(text("INSERT INTO threads (id, title) VALUES (:i, 'zz migration')"), {"i": thread_id})
            sid = _insert_server(c)
            row = c.execute(
                text(
                    "SELECT enabled, headers::text, args::text, env::text, approved_tools::text, "
                    "tool_policies::text, changed_count FROM mcp_servers WHERE id=:i"
                ),
                {"i": sid},
            ).one()
            assert row == (False, "{}", "[]", "{}", "[]", "{}", None)
            _insert_server(c, slug="zz-npx", transport="stdio", url=None, command="npx")

        def rejected(fn, *a, **kw) -> None:
            # VARCHAR(24) rejects an over-long slug as DataError before the CHECK runs
            with pytest.raises((IntegrityError, DataError)):
                with engine.begin() as c:
                    fn(c, *a, **kw)

        rejected(_insert_server, slug="zz-a", transport="stdio", url=None, command="bash")
        rejected(_insert_server, slug="zz-b", transport="stdio", url=None, command=None)
        rejected(_insert_server, slug="zz-c", transport="stdio", command="npx")  # stdio with a url
        rejected(_insert_server, slug="zz-d", transport="http", command="npx")  # http with a command
        rejected(_insert_server, slug="zz_bad")
        rejected(_insert_server, slug="z" * 25)
        rejected(_insert_server)  # duplicate slug zz-mig

        rejected(_insert_call, thread_id, sid, appr="pending", via="user")
        rejected(_insert_call, thread_id, sid, appr="approved", via=None)
        rejected(_insert_call, thread_id, sid, appr="maybe")
        rejected(_insert_call, thread_id, sid, via="admin")
        rejected(_insert_call, thread_id, sid, receipt="done")
        rejected(_insert_call, thread_id, sid, reason="other")

        with engine.begin() as c:
            _insert_call(c, thread_id, sid, appr="approved", via="policy", receipt="pending")
            _insert_call(c, thread_id, sid, appr="pending", via=None, reason="ledger_read")
    finally:
        engine.dispose()


def test_019_cascades(scratch_url):
    cfg, command = _cfg(scratch_url)
    command.upgrade(cfg, REV_019)
    engine = create_engine(scratch_url)
    try:
        thread_id, msg_id = uuid.uuid4(), uuid.uuid4()
        with engine.begin() as c:
            c.execute(text("INSERT INTO threads (id, title) VALUES (:i, 'zz migration')"), {"i": thread_id})
            c.execute(
                text("INSERT INTO messages (id, thread_id, seq, role) VALUES (:m, :t, 1, 'user')"),
                {"m": msg_id, "t": thread_id},
            )
            sid = _insert_server(c)
            c.execute(
                text("INSERT INTO thread_mcp_servers (thread_id, server_id) VALUES (:t, :s)"),
                {"t": thread_id, "s": sid},
            )
            call = _insert_call(c, thread_id, sid, message_id=msg_id)

        def scalar(sql, **p):
            with engine.connect() as c:
                return c.execute(text(sql), p).scalar()

        # deleting a message nulls ext_calls.message_id
        with engine.begin() as c:
            c.execute(text("DELETE FROM messages WHERE id=:m"), {"m": msg_id})
        assert scalar("SELECT message_id FROM ext_calls WHERE id=:i", i=call) is None

        # deleting the server drops its links, nulls server_id, keeps server_slug
        with engine.begin() as c:
            c.execute(text("DELETE FROM mcp_servers WHERE id=:s"), {"s": sid})
        assert scalar("SELECT count(*) FROM thread_mcp_servers") == 0
        with engine.connect() as c:
            assert c.execute(
                text("SELECT server_id, server_slug FROM ext_calls WHERE id=:i"), {"i": call}
            ).one() == (None, "zz-mig")

        # deleting the thread removes its ext_calls and links
        with engine.begin() as c:
            sid2 = _insert_server(c, slug="zz-two")
            c.execute(
                text("INSERT INTO thread_mcp_servers (thread_id, server_id) VALUES (:t, :s)"),
                {"t": thread_id, "s": sid2},
            )
            c.execute(text("DELETE FROM threads WHERE id=:t"), {"t": thread_id})
        assert scalar("SELECT count(*) FROM ext_calls") == 0
        assert scalar("SELECT count(*) FROM thread_mcp_servers") == 0
        assert scalar("SELECT count(*) FROM mcp_servers") == 1  # the server itself survives
    finally:
        engine.dispose()


# --- model parity (conftest's monai_test, already migrated to head) ---------


def test_models_match_019_columns():
    from backend.db import engine
    from backend.models import ExtCall, McpServer, ThreadMcpServer

    for model in (McpServer, ThreadMcpServer, ExtCall):
        with engine.connect() as c:
            db_cols = {
                r[0]: r[1]
                for r in c.execute(
                    text(
                        "SELECT column_name, is_nullable FROM information_schema.columns "
                        "WHERE table_name=:t"
                    ),
                    {"t": model.__tablename__},
                )
            }
        model_cols = {c.name: ("YES" if c.nullable else "NO") for c in model.__table__.columns}
        assert model_cols == db_cols, model.__tablename__


def test_mcp_server_orm_defaults():
    from backend.db import SessionLocal
    from backend.models import McpServer

    db = SessionLocal()
    try:
        row = McpServer(slug="zz-orm", transport="http", url="https://zz.example.com/mcp")
        db.add(row)
        db.commit()
        db.refresh(row)
        assert row.enabled is False
        assert (row.headers, row.args, row.env) == ({}, [], {})
        assert (row.approved_tools, row.tool_policies, row.changed_count) == ([], {}, None)
    finally:
        db.rollback()
        db.execute(text("DELETE FROM mcp_servers WHERE slug = 'zz-orm'"))
        db.commit()
        db.close()
