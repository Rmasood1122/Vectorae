"""One connection, two products (GAP-LI-12).

`network_messages.draft` looked the existing row up by `(user_id,
connection_id)` with NO product filter, and `linkedin_network_messages`
carried `UniqueConstraint("user_id", "connection_id")` -- which does not
include the NOT NULL `product_id` sitting beside it.

Two consequences, both reachable with one connection and two products:

  * once a message about product A has been SENT or queued, drafting about
    product B answers 409 "already sent or is queued" -- for ever, for every
    other product this user sells;
  * before that, drafting about B silently REWRITES A's draft in place
    (`existing.product_id, existing.text = ...`), so A's text is gone with
    no error anywhere.

A LinkedIn connection is a person, not a campaign. Messaging someone once
about SEO does not mean you may never message them about anything else, and
the per-connection send caps (`HARD_CAPS`) are what limit volume -- not a
unique constraint that happens to omit a column.
"""

from __future__ import annotations

import uuid

import pytest

from app.db import models as m


class StubClaude:
    def __init__(self):
        self.system = ""
        self.prompt = ""
        self.reply = {"text": "Hi Ana, saw you run Acme Fire Protection. Quick question?"}

    def complete_json(self, *, system, prompt, max_tokens=1024, **_kw):
        self.system, self.prompt = system, prompt
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture()
def claude(monkeypatch):
    stub = StubClaude()
    monkeypatch.setattr("app.services.anthropic_client.get_client", lambda: stub)
    return stub


class _KeepOpen:
    """Stand-in for SessionLocal(): hands the test session to the task and
    does not close it on exit."""

    def __init__(self, session):
        self.session = session

    def __call__(self):
        return self

    def __enter__(self):
        return self.session

    def __exit__(self, *exc):
        return False


@pytest.fixture(autouse=True)
def task_session(monkeypatch, db_session):
    monkeypatch.setattr("app.db.base.SessionLocal", _KeepOpen(db_session))


@pytest.fixture()
def world(db_session, test_user):
    test_user.plan = m.PlanTier.GROWTH
    db_session.commit()
    product = m.Product(user=test_user, name="Fire SEO", type=m.ProductType.SKILL,
                        description="Local SEO for fire protection companies")
    db_session.add(product)
    conn = m.LinkedInConnection(user_id=test_user.id, dedupe_key="k1", full_name="Ana Lopez",
                                company="Acme Fire Protection", position="Owner",
                                profile_url="https://www.linkedin.com/in/ana-lopez/")
    db_session.add(conn)
    db_session.commit()
    return {"user": test_user, "product": product, "conn": conn}


def _draft_for(client, w, product):
    return client.post("/linkedin-network/messages/draft",
                       json={"connection_id": str(w["conn"].id),
                             "product_id": str(product.id)})


def _second_product(db_session, w):
    product = m.Product(user=w["user"], name="Plumbing Ads",
                        type=m.ProductType.SKILL,
                        description="Paid search for plumbing companies")
    db_session.add(product)
    db_session.commit()
    return product


class TestTwoProductsOneConnection:
    def test_a_second_product_gets_its_own_draft(self, client, world, claude,
                                                 db_session):
        second = _second_product(db_session, world)

        first = _draft_for(client, world, world["product"])
        assert first.status_code == 200, first.text
        other = _draft_for(client, world, second)
        assert other.status_code == 200, other.text

        assert first.json()["id"] != other.json()["id"]
        rows = db_session.query(m.LinkedInNetworkMessage).filter_by(
            user_id=world["user"].id, connection_id=world["conn"].id).all()
        assert len(rows) == 2
        assert {str(r.product_id) for r in rows} == {
            str(world["product"].id), str(second.id)}

    def test_drafting_for_b_does_not_rewrite_as_draft(self, client, world,
                                                      claude, db_session):
        second = _second_product(db_session, world)
        first_id = _draft_for(client, world, world["product"]).json()["id"]
        client.put(f"/linkedin-network/messages/{first_id}",
                   json={"text": "Hi Ana, a note about fire protection SEO."})

        _draft_for(client, world, second)

        db_session.expire_all()
        kept = db_session.get(m.LinkedInNetworkMessage, uuid.UUID(first_id))
        assert kept is not None
        assert str(kept.product_id) == str(world["product"].id)
        assert "fire protection" in kept.text

    def test_a_sent_message_about_a_does_not_block_b(self, client, world,
                                                     claude, db_session):
        """The regression this row is really about: after one send, every
        other product was refused with a message about the wrong one."""
        first_id = _draft_for(client, world, world["product"]).json()["id"]
        sent = db_session.get(m.LinkedInNetworkMessage, uuid.UUID(first_id))
        sent.status = "sent"
        db_session.commit()
        second = _second_product(db_session, world)

        other = _draft_for(client, world, second)

        assert other.status_code == 200, other.text
        assert other.json()["id"] != first_id

    def test_redrafting_the_SAME_product_still_reuses_the_row(
            self, client, world, claude, db_session):
        """Unchanged behaviour: one row per (connection, product)."""
        first = _draft_for(client, world, world["product"]).json()["id"]
        again = _draft_for(client, world, world["product"]).json()["id"]

        assert first == again
        rows = db_session.query(m.LinkedInNetworkMessage).filter_by(
            user_id=world["user"].id, connection_id=world["conn"].id).count()
        assert rows == 1

    def test_the_same_product_is_still_refused_once_sent(self, client, world,
                                                          claude, db_session):
        """Also unchanged: you do not re-message one person about the same
        product just because the draft route was called again."""
        first_id = _draft_for(client, world, world["product"]).json()["id"]
        row = db_session.get(m.LinkedInNetworkMessage, uuid.UUID(first_id))
        row.status = "sent"
        db_session.commit()

        again = _draft_for(client, world, world["product"])

        assert again.status_code == 409
