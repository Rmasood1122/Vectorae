"""The mailbox planner (docs/features/mailbox-planner.md): prices keep the
owners' profit, volume follows the plan and the real send path, and every
change emails the owner and the administrators exactly once."""
from __future__ import annotations

import os

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from app.core import mailbox_catalog as cat
from app.db import models as m
from app.services import custom_smtp_service, mailbox_plan as svc
from app.services.email_sender import EmailSendError
from tests.conftest import auth_headers

CONFIRMED = {"names_confirmed": True}


def _user(db, email, plan="starter", **fields):
    user = m.User(email=email, password_hash="x", email_verified=True,
                  plan=m.PlanTier(plan), **fields)
    db.add(user)
    db.commit()
    return user


def _smtp(db, user, email="jane@example.com", daily_limit=25):
    account = custom_smtp_service.add_account(
        db, user.id, email, "smtp.example.com", 587, email, "not-a-real-password",
        daily_limit=daily_limit)
    db.commit()
    return account


def _row(name="Jane Smith", kind="fresh", email=None):
    return {"name": name, "kind": kind, "email": email}


@pytest.fixture()
def owner(db_session, test_user):
    test_user.plan = m.PlanTier.STARTER
    db_session.commit()
    return test_user


class TestPrices:
    @pytest.mark.parametrize("kind", [k for k in cat.KINDS if k != cat.EXISTING])
    def test_every_price_leaves_the_owners_their_profit(self, kind):
        price, cost = cat.monthly_price_cents(kind), cat.KINDS[kind]["cost_cents"]
        assert price % 100 == 0
        # The founder's figures: $1 on a local mailbox, $3 on Google or Microsoft.
        target = 100 if kind == cat.LOCAL else 300
        assert cat.net_profit_cents(price, cost) >= target
        # A dollar less would not: the price is not padded either.
        assert cat.net_profit_cents(price - 100, cost) < target

    @pytest.mark.parametrize("kind", list(cat.KINDS))
    def test_the_route_prices_each_kind_it_is_asked_for(self, client, kind):
        body = client.get(f"/mailbox-plan/quote?{kind}=2").json()
        assert body["monthly_price_cents"] == 2 * cat.monthly_price_cents(kind)
        assert body["capacity_by_week"][-1] == 2 * cat.WARM_DAILY * svc.sending_days()

    def test_the_route_adds_the_kinds_together(self, client):
        body = client.get("/mailbox-plan/quote?local=2&fresh=1").json()
        assert body["monthly_price_cents"] == 2 * 600 + 900

    def test_a_domain_never_loses_money(self):
        assert cat.net_profit_cents(cat.domain_price_cents(), cat.DOMAIN_COST_CENTS) >= 0

    def test_an_existing_mailbox_is_free(self):
        assert cat.monthly_price_cents(cat.EXISTING) == 0

    def test_a_customer_never_sees_cost_or_profit(self, client, owner):
        body = client.get("/mailbox-plan").text
        assert "cost" not in body and "profit" not in body


class TestVolume:
    def test_the_planned_volume_comes_from_the_plan(self):
        assert svc.plan_weekly_emails("starter") == 560
        assert svc.plan_weekly_emails("scale") == 5600
        assert svc.plan_weekly_emails("leads_only") == 0
        assert svc.plan_weekly_emails("free") is None

    def test_a_new_mailbox_ramps_and_a_prewarmed_one_starts_higher(self):
        fresh = svc.quote("free", {"fresh": 2}, [])["capacity_by_week"]
        warm = svc.quote("free", {"prewarmed_8": 2}, [])["capacity_by_week"]
        assert fresh == [50, 100, 150, 200, 250]
        assert warm[0] > fresh[0] and warm[-1] == fresh[-1]

    def test_the_answer_is_capped_by_the_plan(self):
        quote = svc.quote("starter", {"fresh": 10}, [])
        assert quote["capacity_by_week"][-1] == 1250
        assert quote["weekly_emails"] == 560 and quote["limited_by_plan"]

    def test_adding_a_mailbox_stops_gmail_from_counting(self):
        gmail = [{"email": "a@example.com", "provider": "gmail", "daily": 25}]
        assert svc.quote("free", {}, gmail)["weekly_emails"] == 125
        quote = svc.quote("free", {"existing": 1}, gmail)
        assert quote["replaces_connected"] and quote["weekly_emails"] == 125

    def test_a_connected_mailbox_uses_its_own_limit(self, db_session, owner):
        _smtp(db_session, owner, daily_limit=10)
        assert svc.overview(db_session, owner)["quote"]["weekly_emails"] == 50

    def test_a_planned_mailbox_is_not_counted_twice_once_connected(self, db_session, owner):
        rows = [_row(kind="existing", email="jane@example.com")]
        svc.save(db_session, owner, rows, None)
        assert svc.overview(db_session, owner)["quote"]["weekly_emails"] == 125
        # REQUIREMENT CHANGED 2026-12-29 (founder's sending ramp): once connected, a
        # new mailbox counts at the 10 a day it may really send, not at 25.
        # Counted twice it would be 125 + 50.
        _smtp(db_session, owner)
        assert svc.overview(db_session, owner)["quote"]["weekly_emails"] == 50

    def test_domains_are_shared_by_three(self):
        assert svc.quote("free", {"fresh": 3}, [])["domains"] == 1
        assert svc.quote("free", {"fresh": 3, "prewarmed_8": 1}, [])["domains"] == 2
        assert svc.quote("free", {"existing": 9}, [])["domains"] == 0


class TestSaving:
    def test_saving_stores_the_plan_and_queues_one_email_job(self, client, owner, queued_jobs):
        r = client.put("/mailbox-plan", json={"mailboxes": [_row()], "domain": "try-acme.com",
                                              **CONFIRMED})
        assert r.status_code == 200, r.text
        assert r.json()["changed"] and r.json()["saved"]["mailboxes"][0]["name"] == "Jane Smith"
        assert [name for name, _ in queued_jobs["mail"]] == ["mailbox_plan_mail"]
        again = client.put("/mailbox-plan", json={"mailboxes": [_row()],
                                                  "domain": "try-acme.com", **CONFIRMED})
        assert again.json()["changed"] is False and len(queued_jobs["mail"]) == 1

    def test_an_empty_first_save_is_not_a_change(self, client, owner, queued_jobs):
        assert client.put("/mailbox-plan", json={"mailboxes": []}).json()["changed"] is False
        assert queued_jobs["mail"] == []

    def test_names_must_be_confirmed(self, client, owner):
        r = client.put("/mailbox-plan", json={"mailboxes": [_row()]})
        assert r.status_code == 422
        assert r.json()["detail"]["error"] == "mailbox_names_not_confirmed"

    @pytest.mark.parametrize("bad", [
        _row(name="  "), _row(name="Jane <a@b.c>"), _row(kind="existing"),
        _row(kind="warm"), _row(kind="existing", email="nope")])
    def test_bad_rows_are_refused(self, client, owner, bad):
        r = client.put("/mailbox-plan", json={"mailboxes": [bad], **CONFIRMED})
        assert r.status_code == 422

    def test_a_plan_with_no_email_channel_is_refused(self, client, db_session, owner):
        owner.plan = m.PlanTier.LEADS_ONLY
        db_session.commit()
        assert client.get("/mailbox-plan").json()["plan"]["can_send_email"] is False
        r = client.put("/mailbox-plan", json={"mailboxes": [_row()], **CONFIRMED})
        assert r.status_code == 402

    def test_the_account_limit_counts_connected_mailboxes(self, client, db_session, owner):
        _smtp(db_session, owner)
        rows = [_row(name=f"Person {i}") for i in range(50)]
        r = client.put("/mailbox-plan", json={"mailboxes": rows, **CONFIRMED})
        assert r.status_code == 422 and r.json()["detail"]["error"] == "mailbox_plan_too_large"

    def test_another_account_sees_none_of_it(self, client, db_session, owner):
        svc.save(db_session, owner, [_row(name="Private Person")], None)
        other = _user(db_session, "other@example.com")
        r = client.get("/mailbox-plan", headers=auth_headers(other))
        assert r.json()["saved"] is None and "Private Person" not in r.text

    def test_an_sdr_cannot_save(self):
        from fastapi import HTTPException

        from app.services import rbac
        with pytest.raises(HTTPException):
            rbac.enforce("sdr", "PUT", "/mailbox-plan")
        rbac.enforce("manager", "PUT", "/mailbox-plan")


class TestEmails:
    def _saved(self, db, owner):
        first, _ = svc.save(db, owner, [_row(), _row(name="Tom Lee")], None)
        second, _ = svc.save(db, owner, [_row(), _row(name="Ana Roy", kind="prewarmed_8")], None)
        return first, second

    def test_owner_and_admin_are_told_what_changed(self, db_session, owner, mailbox):
        _user(db_session, "admin@example.com", is_admin=True)
        _, second = self._saved(db_session, owner)
        svc.notify(db_session, second.id)
        by_to = {mail["to"]: mail for mail in mailbox}
        assert set(by_to) == {owner.email, "admin@example.com"}
        text = by_to[owner.email]["text"]
        assert "Added: Ana Roy: Pre-warmed Google or Microsoft, 8 or more weeks" in text
        assert "Removed: Tom Lee" in text and "$27 (was $18) a month" in text
        assert "Nothing has been charged" in text

    def test_only_the_admin_sees_the_profit(self, db_session, owner, mailbox):
        _user(db_session, "admin@example.com", is_admin=True)
        svc.notify(db_session, self._saved(db_session, owner)[1].id)
        by_to = {mail["to"]: mail["text"] + mail["html"] for mail in mailbox}
        assert "profit" in by_to["admin@example.com"]
        assert "profit" not in by_to[owner.email] and "Vendor" not in by_to[owner.email]

    def test_an_owner_who_is_an_administrator_is_told_once(self, db_session, owner, mailbox):
        owner.is_admin = True
        db_session.commit()
        svc.notify(db_session, self._saved(db_session, owner)[1].id)
        assert [mail["to"] for mail in mailbox] == [owner.email]

    def test_a_retry_does_not_repeat_the_side_that_worked(
            self, db_session, owner, mailbox, monkeypatch):
        _user(db_session, "admin@example.com", is_admin=True)
        row, _ = self._saved(db_session, owner)
        real = svc.send_email

        def flaky(*, to, **kw):
            if to == "admin@example.com":
                raise EmailSendError("down")
            return real(to=to, **kw)

        monkeypatch.setattr(svc, "send_email", flaky)
        assert svc.notify(db_session, row.id) == {"owner": 1, "admins": 0, "failed": 1}
        monkeypatch.setattr(svc, "send_email", real)
        assert svc.notify(db_session, row.id) == {"owner": 0, "admins": 1, "failed": 0}
        assert svc.notify(db_session, row.id) == {"owner": 0, "admins": 0, "failed": 0}
        assert len(mailbox) == 2

    def test_the_sweep_sends_what_was_never_sent(self, db_session, owner, mailbox):
        self._saved(db_session, owner)
        assert svc.sweep(db_session) == {"checked": 2}
        assert svc.sweep(db_session) == {"checked": 0}
        assert len([x for x in mailbox if x["to"] == owner.email]) == 2

    def test_a_name_cannot_inject_markup(self, db_session, owner, mailbox):
        row, _ = svc.save(db_session, owner, [_row(name="A & <b>B")], None)
        svc.notify(db_session, row.id)
        assert "<b>B" not in mailbox[0]["html"] and "&lt;b&gt;B" in mailbox[0]["html"]


def test_the_migration_builds_the_models_and_reverses(tmp_path):
    import importlib.util

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "alembic", "versions", "0146_mailbox_plan_mail.py")
    spec = importlib.util.spec_from_file_location("m0146", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = sa.create_engine(f"sqlite:///{tmp_path}/x.db")
    tables = ("mailbox_plan_changes",)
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
            module.downgrade()
            seen = sa.inspect(conn)
            assert seen.get_table_names() == ["users"]
            assert [c["name"] for c in seen.get_columns("users")] == ["id"]


def test_every_saved_version_is_kept(db_session, owner):
    svc.save(db_session, owner, [_row()], None)
    svc.save(db_session, owner, [], None)
    rows = db_session.execute(select(m.MailboxPlanChange)).scalars().all()
    assert len(rows) == 2 and svc.latest(db_session, owner.id).mailboxes_json == []
