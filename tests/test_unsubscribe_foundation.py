"""The shared foundation of human-confirmed unsubscribe: migration 0148, the
two settings, the erasure / export decisions and `unsubscribe_events.record`.

What matters: recording can never break an opt-out, nothing identifying is ever
stored, a scanner cannot fill the table, and one account's rows never reach
another. The migration is replayed ALONE on a scratch SQLite database (the
technique of tests/test_auto_dialler_migration.py); this suite never needs
PostgreSQL (R-G6).
"""

from __future__ import annotations

import importlib.util
import logging
import os
import uuid
from datetime import timedelta

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from structlog.testing import capture_logs

from app.db import models as m
from app.db.base import Base
from app.services import account_erasure, account_export, system_settings
from app.services import unsubscribe_events as events

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATION = "0148_unsubscribe_and_notices.py"
TABLES = ("unsubscribe_events", "delivery_notices", "delivery_notice_messages",
          "link_domains")
PARENTS = ("users", "leads", "messages")


# --------------------------------------------------------------------------
# Migration
# --------------------------------------------------------------------------

def _load():
    spec = importlib.util.spec_from_file_location(
        MIGRATION[:-3], os.path.join(ROOT, "alembic", "versions", MIGRATION))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(engine, direction: str) -> None:
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            getattr(_load(), direction)()


def _shape(engine, name: str) -> dict:
    inspector = sa.inspect(engine)
    return {
        "columns": {c["name"]: (str(c["type"]), bool(c["nullable"]))
                    for c in inspector.get_columns(name)},
        "indexes": {(i["name"], tuple(i["column_names"]), bool(i["unique"]))
                    for i in inspector.get_indexes(name)},
        "uniques": {(u["name"], tuple(u["column_names"]))
                    for u in inspector.get_unique_constraints(name)},
        "fks": {(tuple(f["constrained_columns"]), f["referred_table"],
                 (f.get("options") or {}).get("ondelete"))
                for f in inspector.get_foreign_keys(name)},
    }


def _scratch(path):
    engine = sa.create_engine(f"sqlite:///{path}")
    meta = sa.MetaData()
    for name in PARENTS:
        sa.Table(name, meta, sa.Column("id", sa.Uuid(), primary_key=True))
    meta.create_all(engine)
    return engine


class TestMigration:
    @pytest.fixture()
    def scratch(self, tmp_path):
        engine = _scratch(tmp_path / "mig.db")
        yield engine
        engine.dispose()

    def test_it_follows_0147_alone_and_the_activation_script_names_the_head(self):
        from scripts import activate_with_keys as act  # noqa: PLC0415

        module = _load()
        assert module.down_revision == "0147_product_updates"
        # alembic_version.version_num is VARCHAR(32), which SQLite never checks.
        assert len(module.revision) <= 32
        config = Config(os.path.join(ROOT, "alembic.ini"))
        config.set_main_option("script_location", os.path.join(ROOT, "alembic"))
        script = ScriptDirectory.from_config(config)
        assert script.get_heads() == [act.TARGET_REVISION]
        assert [r.revision for r in script.walk_revisions()
                if r.down_revision == module.down_revision] == [module.revision]

    def test_upgrade_builds_exactly_the_models(self, scratch, tmp_path):
        _run(scratch, "upgrade")
        modelled = _scratch(tmp_path / "models.db")
        Base.metadata.create_all(modelled, tables=[Base.metadata.tables[t] for t in TABLES])
        for name in TABLES:
            assert _shape(scratch, name) == _shape(modelled, name), name
        modelled.dispose()

    def test_the_foreign_keys_and_unique_rules_of_the_contract(self, scratch):
        _run(scratch, "upgrade")
        assert _shape(scratch, "unsubscribe_events")["fks"] == {
            (("user_id",), "users", "SET NULL"), (("lead_id",), "leads", "SET NULL"),
            (("message_id",), "messages", "SET NULL")}
        links = _shape(scratch, "delivery_notice_messages")
        assert links["fks"] == {(("notice_id",), "delivery_notices", "CASCADE"),
                                (("message_id",), "messages", "CASCADE")}
        assert {cols for _name, cols in links["uniques"]} == {("message_id",)}
        assert {cols for _name, cols in _shape(scratch, "link_domains")["uniques"]} == {
            ("user_id", "sending_domain")}

    def test_events_have_no_column_for_an_address_ip_or_user_agent(self, scratch):
        _run(scratch, "upgrade")
        assert set(_shape(scratch, "unsubscribe_events")["columns"]) == {
            "id", "user_id", "lead_id", "message_id", "verdict", "method",
            "reasons_json", "agent_family", "created_at"}

    def test_up_down_up(self, scratch):
        _run(scratch, "upgrade")
        _run(scratch, "downgrade")
        assert set(sa.inspect(scratch).get_table_names()) == set(PARENTS)
        _run(scratch, "upgrade")
        assert set(TABLES) <= set(sa.inspect(scratch).get_table_names())


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------

def test_the_page_is_off_and_the_live_check_is_on_until_an_admin_says_otherwise(db_session):
    # OFF: two sealed suites require a GET to unsubscribe (MEMORY M-81).
    assert system_settings.get(db_session, "unsubscribe_confirm_page_enabled") is False
    assert system_settings.get(db_session, "unsubscribe_live_check_enabled") is True
    system_settings.set(db_session, "unsubscribe_confirm_page_enabled", True)
    assert system_settings.get(db_session, "unsubscribe_confirm_page_enabled") is True


# --------------------------------------------------------------------------
# record()
# --------------------------------------------------------------------------

@pytest.fixture()
def lead(verified_leads):
    return verified_leads[0]


def _rows(db):
    return list(db.execute(sa.select(m.UnsubscribeEvent)
                           .order_by(m.UnsubscribeEvent.created_at)).scalars())


class TestRecord:
    @staticmethod
    def _open_transaction(db):
        # sqlite3 opens a transaction at the first write, not at a SAVEPOINT, so
        # without one the savepoint's release would commit. PostgreSQL always
        # has the outer transaction; this gives SQLite the same shape.
        db.add(m.SuppressionEntry(email="open@example.com", reason="test"))
        db.flush()

    def test_it_stores_the_verdict_and_finds_the_owner_itself(self, db_session, lead, test_user):
        row = events.record(db_session, lead=lead, verdict=events.HUMAN, method=events.PAGE,
                            reasons=["short_hold"], agent_family="HeadlessChrome", commit=True)
        db_session.rollback()
        assert [r.id for r in _rows(db_session)] == [row.id]
        assert (row.user_id, row.lead_id, row.verdict, row.method) == (
            test_user.id, lead.id, "human", "page")
        assert row.reasons_json == ["short_hold"] and row.agent_family == "HeadlessChrome"
        assert row.created_at is not None

    def test_it_does_not_commit_unless_asked(self, db_session, lead):
        self._open_transaction(db_session)
        assert events.record(db_session, lead=lead, verdict=events.HUMAN, method=events.PAGE)
        db_session.rollback()
        assert _rows(db_session) == []

    def test_a_lead_that_is_gone_is_still_recorded(self, db_session):
        row = events.record(db_session, lead=None, verdict=events.MAIL_APP,
                            method=events.ONE_CLICK, commit=True)
        assert row.lead_id is None and row.user_id is None

    def test_a_failed_insert_keeps_the_callers_opt_out(self, db_session, lead):
        db_session.execute(sa.text("DROP TABLE unsubscribe_events"))
        db_session.commit()
        db_session.add(m.SuppressionEntry(email="keep@example.com", reason="unsubscribed_link"))
        assert events.record(db_session, lead=lead, verdict=events.HUMAN,
                             method=events.PAGE) is None
        db_session.commit()
        assert db_session.execute(sa.select(m.SuppressionEntry.email)).scalars().all() == [
            "keep@example.com"]

    def test_a_failed_commit_does_not_raise(self, db_session, lead, monkeypatch):
        def refuse():
            raise RuntimeError("connection lost")

        self._open_transaction(db_session)
        monkeypatch.setattr(db_session, "commit", refuse)
        assert events.record(db_session, lead=lead, verdict=events.HUMAN,
                             method=events.PAGE, commit=True) is None
        monkeypatch.undo()
        assert _rows(db_session) == []      # usable again, nothing half written

    @pytest.mark.parametrize("wrong", [{"verdict": "robot"}, {"method": "fax"}])
    def test_an_unknown_verdict_or_method_is_refused_without_raising(
            self, db_session, lead, wrong):
        values = {"verdict": events.HUMAN, "method": events.PAGE, **wrong}
        assert events.record(db_session, lead=lead, **values) is None
        assert _rows(db_session) == []

    def test_every_constant_fits_its_column(self):
        # SQLite does not enforce a length; PostgreSQL does (MEMORY M-100).
        table = Base.metadata.tables["unsubscribe_events"]
        assert max(map(len, events.VERDICTS)) <= table.c.verdict.type.length
        assert max(map(len, events.METHODS)) <= table.c.method.type.length
        assert events.AGENT_FAMILY_MAX <= table.c.agent_family.type.length


class TestNothingIdentifyingIsStored:
    @pytest.mark.parametrize("value", [
        "Mozilla/5.0 (X11; Linux x86_64) HeadlessChrome/120.0", "203.0.113.7", "fe80::1",
        "jane@example.com", "A" * 61])
    def test_a_raw_user_agent_ip_or_address_is_dropped_and_not_logged(
            self, db_session, lead, value, caplog):
        with caplog.at_level(logging.DEBUG), capture_logs() as logs:
            row = events.record(db_session, lead=lead, verdict=events.AUTOMATION_BLOCKED,
                                method=events.PAGE, reasons=[value, "webdriver"],
                                agent_family=value)
        # The event itself is kept: only the unsafe value goes.
        assert row.agent_family is None and row.reasons_json == ["webdriver"]
        assert value not in caplog.text and value not in str(logs)


class TestPageViewsAreDeduplicated:
    def _view(self, db, lead):
        return events.record(db, lead=lead, verdict=events.PAGE_VIEWED, method=events.PAGE)

    def test_one_row_per_lead_per_hour(self, db_session, verified_leads):
        first, second = verified_leads[:2]
        assert self._view(db_session, first) is not None
        assert self._view(db_session, first) is None
        assert self._view(db_session, second) is not None
        assert len(_rows(db_session)) == 2

    def test_a_view_after_the_hour_is_recorded_again(self, db_session, lead):
        row = self._view(db_session, lead)
        row.created_at -= events.PAGE_VIEW_WINDOW + timedelta(minutes=1)
        db_session.flush()
        assert self._view(db_session, lead) is not None

    def test_a_view_never_hides_a_decision(self, db_session, lead):
        self._view(db_session, lead)
        for _ in range(2):
            assert events.record(db_session, lead=lead, verdict=events.HUMAN,
                                 method=events.PAGE) is not None

    def test_a_view_with_no_lead_is_not_stored(self, db_session):
        assert self._view(db_session, None) is None
        assert _rows(db_session) == []


# --------------------------------------------------------------------------
# Export and erasure
# --------------------------------------------------------------------------

def _account(db, email):
    user = m.User(email=email, email_verified=True, password_hash="x")
    db.add(user)
    db.flush()
    product = m.Product(user_id=user.id, name="P", description="d", type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db.add(strategy)
    db.flush()
    lead = m.Lead(strategy_id=strategy.id, source="apollo", external_id=uuid.uuid4().hex,
                  full_name="Pat Poe", email=f"lead.{email}")
    sequence = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL, name="S")
    db.add_all([lead, sequence])
    db.flush()
    message = m.Message(sequence_id=sequence.id, lead_id=lead.id, step_no=1,
                        channel=m.ChannelType.EMAIL, template="t")
    notice = m.DeliveryNotice(user_id=user.id, title="T", note="N", cause="sender_blocked")
    db.add_all([message, notice])
    db.flush()
    db.add_all([
        m.DeliveryNoticeMessage(notice_id=notice.id, message_id=message.id),
        m.LinkDomain(user_id=user.id, sending_domain="example.com",
                     link_host="links.example.com")])
    events.record(db, lead=lead, message_id=message.id, verdict=events.HUMAN,
                  method=events.PAGE)
    # A lead that is gone, with the account still known.
    events.record(db, lead=None, user_id=user.id, verdict=events.MAIL_APP,
                  method=events.ONE_CLICK)
    db.commit()
    return user


class TestExportAndErasure:
    def test_an_export_holds_this_accounts_rows_only(self, db_session):
        mine, other = (_account(db_session, e) for e in ("a@example.com", "b@example.com"))
        out = account_export.build(db_session, mine.id)
        assert {name: out["row_counts"][name] for name in TABLES} == {
            "unsubscribe_events": 2, "delivery_notices": 1,
            "delivery_notice_messages": 1, "link_domains": 1}
        assert str(other.id) not in str({name: out["tables"][name] for name in TABLES})

    def test_erasing_an_account_leaves_nothing_of_it_and_all_of_the_others(self, db_session):
        gone, kept = (_account(db_session, e) for e in ("a@example.com", "b@example.com"))
        account_erasure.erase_account(db_session, gone)
        db_session.commit()
        left = account_export.build(db_session, kept.id)["row_counts"]
        for name in TABLES:
            total = db_session.execute(sa.select(sa.func.count()).select_from(
                Base.metadata.tables[name])).scalar_one()
            assert total == left[name] > 0, name
