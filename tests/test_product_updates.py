"""Product updates and the one-month feedback email
(docs/features/product-updates.md). What matters is who is NOT mailed, that
nobody is mailed twice, and that an unproven comparison cannot be sent."""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

import pytest
import sqlalchemy as sa

from app.db import models as m
from app.services import account_mail, feedback_email, product_updates as svc, system_settings
from app.services.email_sender import EmailSendError
from app.workers import notification_tasks
from app.workers.celery_app import celery_app
from tests.conftest import auth_headers

NOW = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
BODY = {"title": "Faster lead checks", "changed_on": "2026-12-20",
        "what_changed": "Leads are checked in batches.", "affects": "The Leads page",
        "better": "Checks finish sooner.", "weaker": "Nothing we know of."}


def _user(db, email, **fields):
    values = {"password_hash": "x", "email_verified": True,
              "created_at": NOW - timedelta(days=90),
              "email_verified_at": NOW - timedelta(days=90)}
    user = m.User(email=email, **{**values, **fields})
    db.add(user)
    db.commit()
    return user


@pytest.fixture()
def admin(db_session):
    return _user(db_session, "admin@example.com", is_admin=True)


@pytest.fixture()
def update_row(db_session):
    row = m.ProductUpdate(**{**BODY, "changed_on": date(2026, 12, 20)},
                          published_at=NOW - timedelta(hours=1))
    db_session.add(row)
    db_session.commit()
    return row


def _to(mailbox):
    return sorted(mail["to"] for mail in mailbox)


class TestAdminRoutes:
    def test_only_an_admin_may_use_them(self, client, admin):
        assert client.get("/admin/product-updates").status_code == 403
        assert client.post("/admin/product-updates", json=BODY).status_code == 403

    def test_draft_preview_publish_once(self, client, admin, queued_jobs):
        h = auth_headers(admin)
        made = client.post("/admin/product-updates", json=BODY, headers=h)
        assert made.status_code == 201, made.text
        assert "Weaker than the last version\n- Nothing we know of." in made.json()["preview"]
        assert queued_jobs["mail"] == []            # a draft mails nobody
        url = f"/admin/product-updates/{made.json()['id']}"
        assert client.post(url + "/publish", headers=h).json()["changed"] is True
        assert client.post(url + "/publish", headers=h).json()["changed"] is False
        assert [n for n, _ in queued_jobs["mail"]] == ["product_update_mail"]
        assert client.delete(url, headers=h).status_code == 404     # published stays

    def test_a_draft_can_be_deleted(self, client, admin):
        h = auth_headers(admin)
        url = "/admin/product-updates/" + client.post(
            "/admin/product-updates", json=BODY, headers=h).json()["id"]
        assert client.delete(url, headers=h).status_code == 204
        assert client.post(url + "/publish", headers=h).status_code == 404

    def test_a_comparison_needs_its_source(self, client, admin):
        h = auth_headers(admin)
        claim = {**BODY, "vs_competitors": "Tool X has no do-not-call check."}
        assert client.post("/admin/product-updates", json=claim, headers=h).status_code == 422
        claim["competitor_source_url"] = "https://example.com/docs"
        made = client.post("/admin/product-updates", json=claim, headers=h)
        assert "Source: https://example.com/docs" in made.json()["preview"]

    @pytest.mark.parametrize("field", ["weaker", "better", "affects", "what_changed"])
    def test_every_section_is_required(self, client, admin, field):
        r = client.post("/admin/product-updates", json={**BODY, field: "  "},
                        headers=auth_headers(admin))
        assert r.status_code == 422


class TestDelivery:
    def test_every_user_and_admin_once(self, db_session, admin, update_row, mailbox):
        _user(db_session, "a@example.com")
        svc.deliver(db_session, now=NOW)
        svc.deliver(db_session, now=NOW + timedelta(hours=2))
        assert {"a@example.com", "admin@example.com"} <= set(_to(mailbox))
        assert len(_to(mailbox)) == len(set(_to(mailbox)))

    def test_who_is_never_mailed(self, db_session, update_row, mailbox):
        _user(db_session, "unverified@example.com", email_verified=False)
        _user(db_session, "suspended@example.com", is_suspended=True)
        _user(db_session, "unclaimed@example.com", password_hash=None)
        _user(db_session, "out@example.com", product_mail_opt_out_at=NOW)
        _user(db_session, "later@example.com", created_at=NOW)
        svc.deliver(db_session, now=NOW)
        assert not {"unverified@example.com", "suspended@example.com", "unclaimed@example.com",
                    "out@example.com", "later@example.com"} & set(_to(mailbox))

    def test_a_draft_is_not_delivered(self, db_session, update_row, mailbox):
        update_row.published_at = None
        db_session.commit()
        assert svc.deliver(db_session, now=NOW)["sent"] == 0

    def test_batches_say_there_is_more(self, db_session, update_row, mailbox):
        for i in range(3):
            _user(db_session, f"u{i}@example.com")
        first = svc.deliver(db_session, now=NOW, limit=2)
        assert first["sent"] == 2 and first["more"]
        while svc.deliver(db_session, now=NOW, limit=2)["more"]:
            pass
        assert {f"u{i}@example.com" for i in range(3)} <= set(_to(mailbox))

    def test_a_dead_address_is_retried_three_times_and_blocks_nobody(
            self, db_session, update_row, mailbox, monkeypatch):
        _user(db_session, "dead@example.com", created_at=NOW - timedelta(days=99))
        _user(db_session, "ok@example.com")
        real, tries = svc.send_email, []

        def flaky(*, to, **kw):
            if to == "dead@example.com":
                tries.append(to)
                raise EmailSendError("refused")
            return real(to=to, **kw)

        monkeypatch.setattr(svc, "send_email", flaky)
        for hour in range(6):
            svc.deliver(db_session, now=NOW + timedelta(hours=hour))
        assert len(tries) == svc.MAX_ATTEMPTS and "ok@example.com" in _to(mailbox)

    def test_the_email_has_an_opt_out_and_a_postal_address(
            self, db_session, update_row, mailbox):
        from app.config import settings
        _user(db_session, "a@example.com")
        svc.deliver(db_session, now=NOW)
        assert settings.sender_identity in mailbox[0]["text"]
        assert "/product-mail/unsubscribe/" in mailbox[0]["text"]


class TestOptOut:
    def test_opening_the_link_changes_nothing_and_the_button_opts_out(
            self, anon_client, db_session):
        user = _user(db_session, "a@example.com")
        path = urlparse(account_mail.opt_out_link(user.id)).path
        assert anon_client.get(path).status_code == 200
        db_session.refresh(user)
        assert user.product_mail_opt_out_at is None
        assert anon_client.post(path).status_code == 200
        db_session.refresh(user)
        assert user.product_mail_opt_out_at is not None

    def test_a_bad_or_foreign_token_is_refused(self, anon_client, db_session):
        from app.core import crypto
        user = _user(db_session, "a@example.com")
        other = crypto.encrypt_link_json({"u": str(user.id), "p": "something_else"})
        for token in ("nope", other):
            assert anon_client.post(f"/product-mail/unsubscribe/{token}").status_code == 400
        db_session.refresh(user)
        assert user.product_mail_opt_out_at is None


class TestFeedback:
    def _at(self, db, email, days, **fields):
        return _user(db, email, email_verified_at=NOW - timedelta(days=days), **fields)

    def test_sent_once_and_only_a_month_in(self, db_session, mailbox):
        self._at(db_session, "early@example.com", 29)
        self._at(db_session, "due@example.com", 31)
        self._at(db_session, "old@example.com", 60)
        self._at(db_session, "out@example.com", 31, product_mail_opt_out_at=NOW)
        for _ in range(2):
            feedback_email.send_due(db_session, now=NOW)
        assert _to(mailbox) == ["due@example.com"]
        assert "/feedback" in mailbox[0]["text"]

    def test_a_failed_send_is_tried_again(self, db_session, mailbox, monkeypatch):
        self._at(db_session, "due@example.com", 31)
        real = feedback_email.send_email

        def down(**kw):
            raise EmailSendError("down")

        monkeypatch.setattr(feedback_email, "send_email", down)
        assert feedback_email.send_due(db_session, now=NOW)["failed"] == 1
        monkeypatch.setattr(feedback_email, "send_email", real)
        assert feedback_email.send_due(db_session, now=NOW)["sent"] == 1

    def test_an_operator_can_switch_it_off(self, db_session, mailbox):
        self._at(db_session, "due@example.com", 31)
        system_settings.set(db_session, "feedback_email_enabled", False)
        assert feedback_email.send_due(db_session, now=NOW)["sent"] == 0


class TestSchedule:
    def test_one_hourly_beat_entry_on_the_notifications_queue(self):
        name = notification_tasks.product_mail_sweep.name
        entries = [e for e in celery_app.conf.beat_schedule.values() if e["task"] == name]
        assert len(entries) == 1 and len(entries[0]["schedule"].minute) == 1
        for task in (notification_tasks.product_mail_sweep, notification_tasks.mailbox_plan_mail,
                     notification_tasks.product_update_mail):
            assert celery_app.amqp.router.route({}, task.name)["queue"].name == "notifications"

    def test_the_sweep_runs_all_three(self, db_session, monkeypatch, mailbox):
        monkeypatch.setattr(notification_tasks, "SessionLocal", lambda: db_session)
        assert set(notification_tasks.product_mail_sweep()) == {"feedback", "plans", "updates"}


def test_the_migration_builds_the_models_and_reverses(tmp_path):
    import importlib.util

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "alembic", "versions", "0147_product_updates.py")
    spec = importlib.util.spec_from_file_location("m0147", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = sa.create_engine(f"sqlite:///{tmp_path}/x.db")
    tables = ("product_updates", "product_update_deliveries")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id CHAR(32) PRIMARY KEY)"))
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
            seen = sa.inspect(conn)
            for name in tables:
                table = m.Base.metadata.tables[name]
                assert {c["name"]: c["nullable"] for c in seen.get_columns(name)} == {
                    c.name: c.nullable for c in table.columns}
                assert {i["name"] for i in seen.get_indexes(name)} == {
                    i.name for i in table.indexes}
            assert "product_mail_opt_out_at" in {c["name"] for c in seen.get_columns("users")}
            module.downgrade()
            seen = sa.inspect(conn)
            assert seen.get_table_names() == ["users"]
            assert [c["name"] for c in seen.get_columns("users")] == ["id"]
