"""Migration 0109 (shared business dataset): two tables matching the model,
names that fit PostgreSQL, a clean downgrade, and a single alembic head."""

from __future__ import annotations

import importlib.util
import os
import re

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.db import models as m  # noqa: F401
from app.db.base import Base

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION = "0109_business_datasets.py"
TABLES = ("business_datasets", "business_records")


def _load():
    spec = importlib.util.spec_from_file_location(
        MIGRATION[:-3], os.path.join(ROOT, "alembic", "versions", MIGRATION))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(engine, *steps):
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            for step in steps:
                step()


def _engine_before(tmp_path, name="before.db"):
    engine = sa.create_engine(f"sqlite:///{tmp_path / name}")
    meta = sa.MetaData(naming_convention=Base.metadata.naming_convention)
    for table in Base.metadata.sorted_tables:
        table.to_metadata(meta)
    meta.create_all(engine, tables=[t for t in meta.sorted_tables if t.name not in TABLES])
    return engine


def _describe(inspector, table):
    return {
        "columns": {c["name"]: {"type": str(c["type"]), "nullable": bool(c["nullable"])}
                    for c in inspector.get_columns(table)},
        "indexes": {i["name"]: list(i["column_names"]) for i in inspector.get_indexes(table)},
        "unique": {u["name"]: list(u["column_names"])
                   for u in inspector.get_unique_constraints(table)},
        "fks": {(tuple(f["constrained_columns"]), f["referred_table"],
                 f["options"].get("ondelete"), f["name"])
                for f in inspector.get_foreign_keys(table)},
    }


def test_the_revision_follows_0108():
    module = _load()
    assert module.revision == "0109_business_datasets"
    assert module.down_revision == "0108_client_invoices"


def test_the_chain_has_one_head_built_on_it():
    """Was `test_it_is_the_only_head` while 0109 was the head. 0110
    (tests/test_doctor.py) now pins the head; this keeps the single-head
    check and that 0109 is a parent in the chain, not a dangling branch."""
    versions = os.path.join(ROOT, "alembic", "versions")
    revisions, parents = set(), set()
    for name in os.listdir(versions):
        if not name.endswith(".py"):
            continue
        source = open(os.path.join(versions, name), encoding="utf-8").read()
        rev = re.search(r'^revision\s*=\s*"([^"]+)"', source, re.M)
        down = re.search(r'^down_revision\s*=\s*(.+)$', source, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            parents.update(re.findall(r'"([^"]+)"', down.group(1)))
    assert len(revisions - parents) == 1
    assert "0109_business_datasets" in parents


def test_upgrade_matches_the_model(tmp_path):
    engine = _engine_before(tmp_path)
    _run(engine, _load().upgrade)
    reference = sa.create_engine(f"sqlite:///{tmp_path / 'model.db'}")
    Base.metadata.create_all(reference)
    for table in TABLES:
        assert _describe(sa.inspect(engine), table) == _describe(sa.inspect(reference), table)
    engine.dispose()
    reference.dispose()


def test_constraint_names_fit_postgres():
    source = open(os.path.join(ROOT, "alembic", "versions", MIGRATION), encoding="utf-8").read()
    names = re.findall(r'name="([^"]+)"', source)
    assert names and all(len(n) <= 63 for n in names), names
    assert "postgresql." not in source and "JSONB" not in source


def test_downgrade_round_trips(tmp_path):
    engine = _engine_before(tmp_path)
    module = _load()
    _run(engine, module.upgrade, module.downgrade)
    names = sa.inspect(engine).get_table_names()
    assert not set(TABLES) & set(names)
    engine.dispose()
