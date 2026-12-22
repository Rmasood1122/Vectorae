"""One account can pause its executive hold, and it returns by itself.

Spec: docs/features/executive-hold-pause.md."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.db import models as m
from app.services import send_review
from tests.conftest import NOW, auth_headers
from tests.test_sender_account_priority import _enroll, _smtp, wired  # noqa: F401


@pytest.fixture(autouse=True)
def review_on(monkeypatch):
    monkeypatch.setattr(send_review, "enabled", lambda db, code=None: True)


def _owner(db, strategy):
    return db.get(m.User, db.get(m.Product, strategy.product_id).user_id)


@pytest.fixture()
def due(db_session, fake_claude, wired, email_sequence, verified_leads,  # noqa: F811
        verified_strategy):
    _smtp(db_session, verified_strategy, name="one")
    message = _enroll(db_session, email_sequence)[0]
    db_session.get(m.Lead, message.lead_id).title = "CEO"
    db_session.commit()
    return message


class TestTheSendPath:
    def test_without_a_pause_an_executive_is_held(self, db_session, wired, due):  # noqa: F811
        assert wired.send_message_impl(db_session, due.id, now=NOW) == "held_for_review"

    def test_during_the_pause_it_sends(self, db_session, wired, due, verified_strategy):  # noqa: F811
        send_review.pause_vip_hold(db_session, _owner(db_session, verified_strategy), 2,
                                   now=NOW - timedelta(days=1))
        db_session.commit()
        assert wired.send_message_impl(db_session, due.id, now=NOW) == "sent"

    def test_after_two_days_it_holds_again_with_nothing_having_run(
            self, db_session, wired, due, verified_strategy):  # noqa: F811
        send_review.pause_vip_hold(db_session, _owner(db_session, verified_strategy), 2,
                                   now=NOW - timedelta(days=2))
        db_session.commit()
        assert wired.send_message_impl(db_session, due.id, now=NOW) == "held_for_review"

    def test_another_accounts_pause_changes_nothing(self, db_session, wired, due):  # noqa: F811
        other = m.User(email="other@example.com")
        db_session.add(other)
        send_review.pause_vip_hold(db_session, other, 2, now=NOW)
        db_session.commit()
        assert wired.send_message_impl(db_session, due.id, now=NOW) == "held_for_review"


def test_the_other_reasons_still_hold(db_session, due, verified_strategy, monkeypatch):
    send_review.pause_vip_hold(db_session, _owner(db_session, verified_strategy), 2, now=NOW)
    db_session.commit()
    flag = {"code": send_review.TONE_FLAG, "label": "x", "detail": "x"}
    monkeypatch.setattr(send_review, "tone_flags", lambda *a: flag)
    lead = db_session.get(m.Lead, due.lead_id)
    assert send_review.evaluate(db_session, lead, "s", "b", "email", NOW) == [flag]


def test_a_pause_that_cannot_be_read_is_no_pause(db_session, due, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("db")

    monkeypatch.setattr(send_review, "vip_paused_until", broken)
    lead = db_session.get(m.Lead, due.lead_id)
    found = send_review.evaluate(db_session, lead, "s", "b", "email", NOW)
    assert [f["code"] for f in found] == [send_review.VIP_TITLE]


@pytest.mark.parametrize("days", [-1, 8])
def test_the_length_is_bounded(db_session, days):
    with pytest.raises(ValueError):
        send_review.pause_vip_hold(db_session, m.User(email="a@example.com"), days)


class TestTheRoute:
    def _post(self, client, user, days):
        return client.post("/send-reviews/vip-pause", json={"days": days},
                           headers=auth_headers(user))

    def test_pause_then_switch_back_on(self, client, db_session, test_user):
        paused = self._post(client, test_user, 2)
        assert paused.status_code == 200 and paused.json()["vip_hold_paused_until"]
        page = client.get("/send-reviews", headers=auth_headers(test_user)).json()
        assert page["vip_hold_paused_until"]
        assert self._post(client, test_user, 0).json() == {"vip_hold_paused_until": None}
        page = client.get("/send-reviews", headers=auth_headers(test_user)).json()
        assert page["vip_hold_paused_until"] is None
        actions = [e.action for e in db_session.query(m.SecurityAuditEvent)
                   .filter(m.SecurityAuditEvent.action.like("send_review.%"))]
        assert sorted(actions) == ["send_review.vip_hold_paused", "send_review.vip_hold_resumed"]

    def test_more_than_a_week_is_refused(self, client, test_user):
        assert self._post(client, test_user, 8).status_code == 422
