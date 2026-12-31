"""Checks on the scratch database guard, and on the migration files themselves."""
import ast

import pytest
from sqlalchemy.engine import make_url

from backend.tests.migration_helpers import REPO_ROOT, _create_database, _drop_database, _scalar, scratch_database


@pytest.mark.parametrize("ddl", [_create_database, _drop_database])
@pytest.mark.parametrize("name", [
    "monai", "monai_test", "postgres", "monai_test_scratch_mig015", "monai_test_scratch_mig015_0123456",
    'monai_test_scratch_mig015_01234567"; DROP DATABASE "monai', "monai_test_scratch_mig015_01234567\n",
])
def test_scratch_ddl_refuses_other_databases(ddl, name):
    with pytest.raises(ValueError, match="refusing"):
        ddl(None, name)  # no engine: even a broken guard could not reach a server


def test_scratch_database_is_dropped_when_the_test_fails():
    from backend.db import engine

    exists = "SELECT count(*) FROM pg_database WHERE datname = :n"
    with pytest.raises(RuntimeError, match="zz"):
        with scratch_database("helpers") as url:
            name = make_url(url).database
            assert _scalar(engine, exists, n=name) == 1
            raise RuntimeError("zz")
    assert _scalar(engine, exists, n=name) == 0


@pytest.mark.parametrize("filename,previous,revision", [
    ("015_proposals_approval.py", "e7f3b1a9c204", "f5c8a2d7e319"),
    ("016_portfolio_event_cash_leg.py", "f5c8a2d7e319", "b6e2d9f4a170"),
    ("017_chat_threads_messages.py", "b6e2d9f4a170", "edebc52384d8"),
    ("018_attachments.py", "edebc52384d8", "22645aa717c0"),
    ("019_external_mcp.py", "22645aa717c0", "20116eb89bff"),
    ("020_currency_model.py", "20116eb89bff", "c4f2a8e61d93"),
    ("025_users_and_sessions.py", "e3a9c14b7d52", "5b1f8d3a6c92"),
    ("026_ownership_backfill.py", "5b1f8d3a6c92", "a78c8bde2f26"),
])
def test_imports_nothing_from_backend(filename, previous, revision):
    src = (REPO_ROOT / "alembic" / "versions" / filename).read_text()
    modules = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            modules += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            modules.append(node.module or "")
    assert modules and not [m for m in modules if m.split(".")[0] == "backend"]
    assert f'"{previous}"' in src and f'"{revision}"' in src
