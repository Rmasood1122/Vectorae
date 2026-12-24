"""Migration 0146 against the models, up, down and up again (SQLite)."""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.db.models import Message, ReplyPatternRun


def _module():
    from importlib.util import module_from_spec, spec_from_file_location
    from pathlib import Path

    path = (Path(__file__).resolve().parents[1]
            / "alembic/versions/0146_spam_gate_reply_patterns.py")
    spec = spec_from_file_location("m0146", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_upgrade_matches_the_models_and_downgrade_undoes_it():
    engine = sa.create_engine("sqlite://")
    module = _module()
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE users (id CHAR(32) PRIMARY KEY)"))
        connection.execute(sa.text("CREATE TABLE messages (id CHAR(32) PRIMARY KEY)"))
        connection.execute(sa.text("INSERT INTO messages VALUES (:id)"), {"id": uuid.uuid4().hex})
        module.op = Operations(MigrationContext.configure(connection))

        module.upgrade()
        seen = sa.inspect(connection)
        added = {c["name"] for c in seen.get_columns("messages")} - {"id"}
        assert added == {c.name for c in Message.__table__.columns if c.name.startswith("spam_")}
        assert {c["name"]: c["nullable"] for c in seen.get_columns("reply_pattern_runs")} == {
            c.name: c.nullable for c in ReplyPatternRun.__table__.columns}
        assert {i["name"] for i in seen.get_indexes("reply_pattern_runs")} == {
            i.name for i in ReplyPatternRun.__table__.indexes}
        # An existing email reads "never checked", not "clean".
        assert connection.execute(sa.text("SELECT spam_verdict FROM messages")).scalar() is None

        module.downgrade()
        after = sa.inspect(connection)
        assert {c["name"] for c in after.get_columns("messages")} == {"id"}
        assert "reply_pattern_runs" not in after.get_table_names()
        module.upgrade()
