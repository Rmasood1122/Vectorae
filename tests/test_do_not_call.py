"""POST /leads/{lead_id}/do-not-call and app/services/do_not_call.py.

WHY: a person who says "do not call me" on a call must be remembered for
good. These pin that one press writes one permanent phone suppression row and
one dated ledger row, stops outreach to that lead, is tenant-scoped (R-C4),
answers the same for a number another account already listed, and never puts
the number in a response or a log line.

Offline and deterministic (R-G6): SQLite session fixture, no network. Every
person, phone (555-01xx) and address here is made up (R-S5).
"""

from __future__ import annotations

import logging
import re
import uuid

import pytest
import structlog
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db import models as m
from app.services import sequence_completion

PHONE = "+1 (512) 555-0142"
CANONICAL = "+15125550142"
DIGITS = "15125550142"


@pytest.fixture()
def make_lead(db_session, verified_strategy):
    def _make(status: m.LeadStatus = m.LeadStatus.VERIFIED, *, phone: str | None = PHONE,
              strategy: m.Strategy | None = None) -> m.Lead:
        lead = m.Lead(strategy_id=(strategy or verified_strategy).id, source="manual",
                      full_name="Sam Sample", company="Sample Plumbing",
                      email=f"{uuid.uuid4().hex[:8]}@example.com", phone=phone, status=status)
        db_session.add(lead)
        db_session.commit()
        return lead
    return _make


@pytest.fixture()
def other_account_lead(db_session):
    """A lead with a phone that belongs to a second, unrelated account."""
    other = m.User(email="other-account@example.com", email_verified=True)
    db_session.add(other)
    db_session.flush()
    product = m.Product(user=other, name="Other", description="d", type=m.ProductType.SKILL)
    db_session.add(product)
    db_session.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db_session.add(strategy)
    db_session.flush()
    lead = m.Lead(strategy_id=strategy.id, source="manual", email="them@example.com",
                  phone="+1 512 555 0177", status=m.LeadStatus.VERIFIED)
    db_session.add(lead)
    db_session.commit()
    return lead


def _enroll(db_session, lead: m.Lead) -> m.SequenceEnrollment:
    sequence = m.Sequence(strategy_id=lead.strategy_id, channel=m.ChannelType.EMAIL,
                          name="Outreach", status=m.SequenceStatus.ACTIVE)
    db_session.add(sequence)
    db_session.flush()
    enrollment = m.SequenceEnrollment(sequence_id=sequence.id, lead_id=lead.id,
                                      status=m.EnrollmentStatus.ACTIVE)
    db_session.add(enrollment)
    db_session.commit()
    return enrollment


def _suppressions(db_session) -> list[m.SuppressionEntry]:
    return list(db_session.execute(select(m.SuppressionEntry)).scalars())


def _ledger(db_session) -> list[m.ConsentEvent]:
    return list(db_session.execute(select(m.ConsentEvent)).scalars())


def _press(client, lead_id) -> object:
    return client.post(f"/leads/{lead_id}/do-not-call")


# --- 1. success ------------------------------------------------------------


def test_a_press_records_one_suppression_row_and_one_ledger_row(
        client, db_session, test_user, make_lead) -> None:
    lead = make_lead()

    response = _press(client, lead.id)

    assert response.status_code == 200, response.text
    assert response.json() == {"status": "recorded"}
    rows = _suppressions(db_session)
    assert len(rows) == 1
    assert rows[0].phone == CANONICAL, "written in the one canonical form"
    assert rows[0].email is None
    assert rows[0].reason == "do_not_call_request"
    events = _ledger(db_session)
    assert len(events) == 1
    assert (events[0].kind, events[0].channel) == ("suppressed", "phone")
    assert events[0].source == "do_not_call_button"
    assert events[0].lead_id == lead.id
    assert events[0].user_id == test_user.id
    assert events[0].actor_user_id == test_user.id


# --- 2. second press -------------------------------------------------------


def test_a_second_press_is_not_an_error_and_writes_nothing_more(
        client, db_session, make_lead) -> None:
    lead = make_lead()

    first = _press(client, lead.id)
    second = _press(client, lead.id)

    assert (first.status_code, second.status_code) == (200, 200)
    assert second.json() == {"status": "recorded"}
    assert len(_suppressions(db_session)) == 1
    assert len(_ledger(db_session)) == 1


# --- 3. already listed in another format -----------------------------------


def test_a_number_already_listed_in_another_format_gets_the_same_answer(
        client, db_session, make_lead) -> None:
    db_session.add(m.SuppressionEntry(phone="1-512-555-0142", reason="unsubscribed"))
    db_session.commit()
    lead = make_lead()

    response = _press(client, lead.id)

    assert response.status_code == 200
    assert response.json() == {"status": "recorded"}, \
        "the same body as a new number: one account must not learn another listed it"
    rows = _suppressions(db_session)
    assert len(rows) == 1 and rows[0].reason == "unsubscribed"
    assert _ledger(db_session) == []
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.DROPPED, \
        "outreach to this lead still stops"


# --- 4. tenancy (R-C4) -----------------------------------------------------


def test_another_accounts_lead_answers_the_same_404_as_a_missing_one(
        client, db_session, other_account_lead) -> None:
    theirs = _press(client, other_account_lead.id)
    missing = _press(client, uuid.uuid4())

    assert (theirs.status_code, missing.status_code) == (404, 404)
    # request_id is a per-request trace id (ERRORS.md section 1), not part of the answer.
    bodies = [{k: v for k, v in r.json().items() if k != "request_id"}
              for r in (theirs, missing)]
    assert bodies[0] == bodies[1], "existence must not be inferable"
    assert bodies[0]["error"] == "not_found"
    assert _suppressions(db_session) == []
    assert _ledger(db_session) == []
    db_session.expire_all()
    assert db_session.get(m.Lead, other_account_lead.id).status is m.LeadStatus.VERIFIED


# --- 5. no phone -----------------------------------------------------------


@pytest.mark.parametrize("phone", [None, "", "   "])
def test_a_lead_with_no_phone_is_refused_and_nothing_is_written(
        client, db_session, make_lead, phone) -> None:
    lead = make_lead(phone=phone)

    response = _press(client, lead.id)

    assert response.status_code == 422
    assert response.json()["detail"]["error"] == "lead_has_no_phone"
    assert _suppressions(db_session) == []
    assert _ledger(db_session) == []
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.VERIFIED


# --- 6. a lead that can be dropped ------------------------------------------


def test_a_verified_lead_is_dropped_and_its_live_enrollment_stopped(
        client, db_session, make_lead) -> None:
    lead = make_lead(m.LeadStatus.VERIFIED)
    enrollment = _enroll(db_session, lead)

    assert _press(client, lead.id).status_code == 200

    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.DROPPED
    stopped = db_session.get(m.SequenceEnrollment, enrollment.id)
    assert stopped.status is m.EnrollmentStatus.STOPPED
    assert len(stopped.stop_reason) <= 100, "column is String(100); SQLite hides overflow"
    assert sequence_completion.categorize(stopped.stop_reason) in sequence_completion.AUTHORISED


# --- 7. a lead whose status cannot move to dropped ---------------------------


def test_a_contacted_lead_keeps_its_status_and_its_enrollment_is_stopped(
        client, db_session, make_lead) -> None:
    lead = make_lead(m.LeadStatus.CONTACTED)
    enrollment = _enroll(db_session, lead)

    assert _press(client, lead.id).status_code == 200

    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.CONTACTED
    stopped = db_session.get(m.SequenceEnrollment, enrollment.id)
    assert stopped.status is m.EnrollmentStatus.STOPPED
    assert sequence_completion.categorize(stopped.stop_reason) in sequence_completion.AUTHORISED
    assert [row.phone for row in _suppressions(db_session)] == [CANONICAL]


# --- 8. proposal_sent has no transitions at all (M-45) ------------------------


def test_a_proposal_sent_lead_is_still_recorded(client, db_session, make_lead) -> None:
    lead = make_lead(m.LeadStatus.PROPOSAL_SENT)

    response = _press(client, lead.id)

    assert response.status_code == 200, response.text
    assert [row.phone for row in _suppressions(db_session)] == [CANONICAL]
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.PROPOSAL_SENT


def test_an_already_dropped_lead_is_still_recorded(client, db_session, make_lead) -> None:
    lead = make_lead(m.LeadStatus.DROPPED)

    assert _press(client, lead.id).status_code == 200
    assert [row.phone for row in _suppressions(db_session)] == [CANONICAL]


# --- 9. phone only ----------------------------------------------------------


def test_the_email_address_is_not_suppressed(client, db_session, make_lead) -> None:
    lead = make_lead()

    assert _press(client, lead.id).status_code == 200

    assert db_session.execute(
        select(func.count()).select_from(m.SuppressionEntry)
        .where(m.SuppressionEntry.email.isnot(None))).scalar_one() == 0
    assert db_session.execute(
        select(func.count()).select_from(m.LinkedInSuppression)).scalar_one() == 0
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).email is not None


# --- 10. nothing personal in the response or the logs (M-108) -----------------


def test_no_phone_name_or_address_reaches_the_response_or_a_log(
        client, db_session, make_lead, caplog) -> None:
    lead = make_lead()

    with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
        response = _press(client, lead.id)

    assert response.status_code == 200
    logged = " ".join([record.getMessage() for record in caplog.records]
                      + [repr(event) for event in events])
    assert any(event.get("event") == "do_not_call_recorded" for event in events), \
        "the capture must be seeing this module's log line, or the scan proves nothing"
    for text in (response.text, logged):
        assert DIGITS not in re.sub(r"\D", "", text.replace(str(lead.id), ""))
        assert "555-0142" not in text
        assert lead.email not in text
        assert "Sam Sample" not in text and "Sample Plumbing" not in text


# --- 11. authentication ------------------------------------------------------


def test_a_request_with_no_token_is_refused(db_session, make_lead) -> None:
    from app.db.base import get_db  # noqa: PLC0415
    from app.main import app  # noqa: PLC0415

    lead = make_lead()
    app.dependency_overrides[get_db] = lambda: db_session
    try:
        with TestClient(app) as anonymous:
            response = anonymous.post(f"/leads/{lead.id}/do-not-call")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 401
    assert _suppressions(db_session) == []


# --- the service, called directly (the connector reuses it: CONN-SERVICES) ---


def test_the_service_refuses_another_owner(db_session, test_user, other_account_lead) -> None:
    from app.core.exceptions import ResourceNotFoundError  # noqa: PLC0415
    from app.services import do_not_call  # noqa: PLC0415

    with pytest.raises(ResourceNotFoundError):
        do_not_call.mark(db_session, owner=test_user, actor=test_user,
                         lead_id=other_account_lead.id)
    assert _suppressions(db_session) == []


def test_losing_a_race_on_the_unique_phone_still_stops_outreach(
        db_session, test_user, make_lead, monkeypatch) -> None:
    """Two presses can both read "not listed"; the second insert then breaks
    the unique phone column. Only its savepoint may be rolled back: the status
    change in the same transaction must survive."""
    from app.services import do_not_call  # noqa: PLC0415
    from app.workers import lead_tasks  # noqa: PLC0415

    db_session.add(m.SuppressionEntry(phone=CANONICAL, reason="do_not_call_request"))
    db_session.commit()
    lead = make_lead()
    enrollment = _enroll(db_session, lead)
    monkeypatch.setattr(lead_tasks, "is_suppressed", lambda *args, **kwargs: False)

    result = do_not_call.mark(db_session, owner=test_user, actor=test_user, lead_id=lead.id)

    assert result == {"status": "recorded"}
    db_session.expire_all()
    assert len(_suppressions(db_session)) == 1
    assert _ledger(db_session) == [], "the row was not added by this press"
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.DROPPED
    assert db_session.get(m.SequenceEnrollment, enrollment.id).status \
        is m.EnrollmentStatus.STOPPED
