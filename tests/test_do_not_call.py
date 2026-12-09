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
#: The same US number written with no country code. Both spellings are listed
#: by one press (F4: a lead that stores the other spelling must be blocked too).
TWIN = "+5125550142"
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
    assert [row.phone for row in rows] == [CANONICAL, TWIN], \
        "the number as written, then its other US spelling (requirement changed: F4)"
    assert all(row.email is None for row in rows)
    assert {row.reason for row in rows} == {"do_not_call_request"}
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
    assert [row.phone for row in _suppressions(db_session)] == [CANONICAL, TWIN]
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
    # The listed row is untouched; only the spelling it does not cover is
    # added (requirement changed: F4).
    assert [(row.phone, row.reason) for row in rows] == [
        ("1-512-555-0142", "unsubscribed"), (TWIN, "do_not_call_request")]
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
    assert [row.phone for row in _suppressions(db_session)] == [CANONICAL, TWIN]


# --- 8. proposal_sent has no transitions at all (M-45) ------------------------


def test_a_proposal_sent_lead_is_still_recorded(client, db_session, make_lead) -> None:
    lead = make_lead(m.LeadStatus.PROPOSAL_SENT)

    response = _press(client, lead.id)

    assert response.status_code == 200, response.text
    assert [row.phone for row in _suppressions(db_session)] == [CANONICAL, TWIN]
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.PROPOSAL_SENT


def test_an_already_dropped_lead_is_still_recorded(client, db_session, make_lead) -> None:
    lead = make_lead(m.LeadStatus.DROPPED)

    assert _press(client, lead.id).status_code == 200
    assert [row.phone for row in _suppressions(db_session)] == [CANONICAL, TWIN]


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
    assert sorted(row.phone for row in _suppressions(db_session)) == sorted([CANONICAL, TWIN])
    assert _ledger(db_session) == [], "the number as written was not added by this press"
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.DROPPED
    assert db_session.get(m.SequenceEnrollment, enrollment.id).status \
        is m.EnrollmentStatus.STOPPED


# --- 12. the daily call sheet (added after the call-sheet builder, WP1) -------


def test_the_call_sheet_no_longer_selects_the_lead_or_the_same_number(
        client, db_session, test_user, make_lead) -> None:
    """B13: after a press, the next call sheet holds neither the lead nor
    another lead of the account that carries the same number written another
    way. A lead with a different number is still selected."""
    from app.services import call_sheet  # noqa: PLC0415

    pressed = make_lead()
    same_number = make_lead(phone="1.512.555.0142")
    no_country_code = make_lead(phone="(512) 555-0142")
    with_extension = make_lead(phone="512-555-0142 x12")
    other_number = make_lead(phone="+1 512 555 0199")
    everyone = (pressed, same_number, no_country_code, with_extension, other_number)
    # Bar 0: this test is about suppression, and since 2026-12-06 the sheet
    # is chosen by the call score, which these made-up leads score low on.
    before = {lead.id for lead in call_sheet.select_leads(db_session, test_user.id, 0)}
    assert before == {lead.id for lead in everyone}

    assert _press(client, pressed.id).status_code == 200

    db_session.expire_all()
    after = {lead.id for lead in call_sheet.select_leads(db_session, test_user.id, 0)}
    assert after == {other_number.id}


# --- 13. one US number, however it is written (F4, E1, E2) -------------------


def _is_suppressed(db_session, phone: str) -> bool:
    from app.workers.lead_tasks import is_suppressed  # noqa: PLC0415

    return is_suppressed(db_session, phone=phone)


@pytest.mark.parametrize("pressed, other", [
    ("512-555-0142", "+1 512 555 0142"),
    ("+1 512 555 0142", "(512) 555-0142"),
    ("512-555-0142", "1-512-555-0142"),
    ("512-555-0142 ext 4", "512-555-0142"),
    ("(512) 555-0142 x12", "+1 512 555 0142"),
    ("512-555-0142 / 512-555-0143", "+1 (512) 555-0143"),
])
def test_a_press_blocks_the_other_spellings_of_the_number_on_every_send_path(
        client, db_session, make_lead, pressed, other) -> None:
    """`is_suppressed` is what every send path asks. It compares digits, so
    the press lists the number with and without the US country code, and
    without an extension."""
    lead = make_lead(phone=pressed)
    assert not _is_suppressed(db_session, other)

    assert _press(client, lead.id).status_code == 200

    assert _is_suppressed(db_session, other)
    assert not _is_suppressed(db_session, "512-555-0199"), "another number stays callable"


def test_phone_forms() -> None:
    from app.services.do_not_call import phone_forms  # noqa: PLC0415

    assert phone_forms("512-555-0142") == ["+5125550142", "+15125550142"]
    assert phone_forms("+1 (512) 555-0142") == ["+15125550142", "+5125550142"]
    assert phone_forms("512-555-0142 ext. 4") == ["+5125550142", "+15125550142"]
    assert phone_forms("+44 20 7946 0958") == ["+442079460958"], "no US twin for a foreign number"
    assert phone_forms("512/555-0142") == ["+5125550142", "+15125550142"], \
        "a slash inside one number does not split it"
    for junk in (None, "", "N/A", "call office", "12345", "5" * 50):
        assert phone_forms(junk) == []


# --- 14. a value that is not a phone number (E3, E10) ------------------------


@pytest.mark.parametrize("junk", ["N/A", "none", "-", "unknown", "x", "call office",
                                  "12345", "5" * 50])
def test_a_value_that_is_not_a_number_is_refused_and_lists_nothing(
        client, db_session, make_lead, other_account_lead, junk) -> None:
    """The list is shared by every account. A press on `N/A` used to store
    `N/A`, which then matched every lead of every account carrying that text
    and blocked its email too."""
    lead = make_lead(phone=junk)
    other_account_lead.phone = junk
    db_session.commit()

    response = _press(client, lead.id)

    assert response.status_code == 422
    assert response.json()["detail"]["error"] == "lead_has_no_phone"
    assert junk not in response.text
    assert _suppressions(db_session) == []
    assert _ledger(db_session) == []
    assert not _is_suppressed(db_session, junk)
    db_session.expire_all()
    assert db_session.get(m.Lead, lead.id).status is m.LeadStatus.VERIFIED


def test_no_listed_form_is_longer_than_the_column(client, db_session, make_lead) -> None:
    """suppression_list.phone is String(50); SQLite does not enforce it (M-100)."""
    lead = make_lead(phone="+1 512 555 0142 / +1 512 555 0143 / 512 555 0144")

    assert _press(client, lead.id).status_code == 200

    rows = _suppressions(db_session)
    assert len(rows) == 6
    assert all(len(row.phone) <= 16 for row in rows)
