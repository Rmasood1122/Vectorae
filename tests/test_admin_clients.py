"""Admin > Clients: booked meetings and payment status per client workspace.

Spec: docs/features/admin-client-dashboard.md. The properties that matter:
  * a client's meetings are only the meetings of leads in ITS campaigns --
    another client's or the agency's own leads never leak in,
  * each source maps to Booked / Completed / Cancelled / No-show without
    guessing (a past meeting nobody marked stays "booked"),
  * a Calendly reschedule is one meeting, not two,
  * payment status says which months still need an invoice and which
    invoices are unpaid or overdue,
  * only admins can read or write any of it.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from app.db import models as m
from app.services import admin_clients as svc
from app.services import client_workspaces as cw
from app.services import workspaces
from tests.conftest import auth_headers

NOW = datetime(2026, 9, 16, 12, 0, tzinfo=timezone.utc)


# --------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------


@pytest.fixture()
def admin(db_session):
    user = m.User(email="admin@vectorae.test", is_admin=True, email_verified=True)
    db_session.add(user)
    db_session.commit()
    return user


@pytest.fixture()
def agency(db_session, test_user):
    return workspaces.personal_workspace(db_session, test_user)


def _client(db_session, agency, name, **fields):
    row = cw.create(db_session, agency, name=name, **fields)
    row.created_at = datetime(2026, 5, 3, tzinfo=timezone.utc)
    db_session.commit()
    return row


@pytest.fixture()
def blaze(db_session, agency):
    return _client(db_session, agency, "Blaze Safety", monthly_fee_cents=0,
                   per_meeting_fee_cents=15000, currency="GBP",
                   billing_email="ap@blaze.test")


def _strategy(db_session, user, client=None):
    product = m.Product(user=user, name="SEO", description="d", type=m.ProductType.SKILL)
    db_session.add(product)
    db_session.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                          client_workspace_id=client.id if client else None)
    db_session.add(strategy)
    db_session.commit()
    return strategy


def _lead(db_session, strategy, name, email):
    lead = m.Lead(strategy_id=strategy.id, source="manual", full_name=name, email=email,
                  company=f"{name} Co", status=m.LeadStatus.MEETING_BOOKED)
    db_session.add(lead)
    db_session.commit()
    return lead


@pytest.fixture()
def page(db_session, test_user):
    row = m.CalendarBookingPage(user_id=test_user.id, slug="intro", title="Intro call",
                                duration_minutes=30)
    db_session.add(row)
    db_session.commit()
    return row


def _booking(db_session, page, lead, start, status=m.BookingStatus.CONFIRMED,
             name=None, email=None):
    row = m.CalendarBooking(booking_page_id=page.id, lead_id=lead.id,
                            invitee_name=name or lead.full_name,
                            invitee_email=email or lead.email, start_at=start,
                            end_at=start + timedelta(minutes=30), status=status)
    db_session.add(row)
    db_session.commit()
    return row


def _outcome(db_session, lead, event, ts, **meta):
    row = m.Outcome(lead_id=lead.id, event=event, channel="calendly",
                    meta_json=meta or None, ts=ts)
    db_session.add(row)
    db_session.commit()
    return row


@pytest.fixture()
def admin_client(client, admin):
    client.headers.update(auth_headers(admin))
    return client


# --------------------------------------------------------------------------
# Meetings
# --------------------------------------------------------------------------


class TestMeetingSources:
    def test_a_booking_page_booking_carries_the_prospect_and_time(
            self, db_session, test_user, blaze, page):
        lead = _lead(db_session, _strategy(db_session, test_user, blaze),
                     "Ada Lovelace", "ada@prospect.test")
        start = datetime(2026, 9, 20, 15, 0, tzinfo=timezone.utc)
        _booking(db_session, page, lead, start, name="Ada L.", email="ada.l@prospect.test")

        (row,) = svc.client_meetings(db_session, blaze)
        assert row["source"] == "calendar"
        assert row["prospect_name"] == "Ada L."
        assert row["prospect_email"] == "ada.l@prospect.test"
        assert datetime.fromisoformat(row["start_at"]) == start
        assert row["status"] == svc.BOOKED

    @pytest.mark.parametrize("booking_status,meeting_status,expected", [
        (m.BookingStatus.CANCELLED, None, svc.CANCELLED),
        (m.BookingStatus.NO_SHOW, None, svc.NO_SHOW),
        (m.BookingStatus.CONFIRMED, m.MeetingStatus.COMPLETED, svc.COMPLETED),
        (m.BookingStatus.CONFIRMED, m.MeetingStatus.CANCELLED, svc.CANCELLED),
        (m.BookingStatus.CONFIRMED, m.MeetingStatus.SCHEDULED, svc.BOOKED),
        (m.BookingStatus.PENDING, None, svc.BOOKED),
    ])
    def test_booking_status_maps_to_the_four_admin_statuses(
            self, db_session, test_user, blaze, page, booking_status, meeting_status,
            expected):
        lead = _lead(db_session, _strategy(db_session, test_user, blaze), "B", "b@p.test")
        start = datetime(2026, 9, 1, 10, tzinfo=timezone.utc)
        booking = _booking(db_session, page, lead, start, status=booking_status)
        if meeting_status is not None:
            db_session.add(m.Meeting(booking_id=booking.id, host_user_id=test_user.id,
                                     lead_id=lead.id, start_at=start,
                                     end_at=start + timedelta(minutes=30),
                                     status=meeting_status))
            db_session.commit()

        rows = svc.client_meetings(db_session, blaze)
        assert [r["status"] for r in rows] == [expected]   # one row, not booking + meeting

    def test_a_past_meeting_nobody_marked_stays_booked(self, db_session, test_user,
                                                       blaze, page):
        lead = _lead(db_session, _strategy(db_session, test_user, blaze), "C", "c@p.test")
        _booking(db_session, page, lead, NOW - timedelta(days=30))
        assert svc.client_meetings(db_session, blaze)[0]["status"] == svc.BOOKED

    def test_a_manual_meeting_uses_the_leads_name_and_email(self, db_session, test_user,
                                                            blaze):
        lead = _lead(db_session, _strategy(db_session, test_user, blaze),
                     "Grace Hopper", "grace@prospect.test")
        start = datetime(2026, 8, 4, 9, tzinfo=timezone.utc)
        db_session.add(m.Meeting(host_user_id=test_user.id, lead_id=lead.id, start_at=start,
                                 end_at=start + timedelta(hours=1),
                                 status=m.MeetingStatus.COMPLETED, title="Discovery"))
        db_session.commit()

        (row,) = svc.client_meetings(db_session, blaze)
        assert (row["source"], row["status"], row["prospect_name"], row["prospect_email"]) == (
            "manual", svc.COMPLETED, "Grace Hopper", "grace@prospect.test")

    def test_a_calendly_booking_takes_its_time_from_the_prep_brief(
            self, db_session, test_user, blaze):
        lead = _lead(db_session, _strategy(db_session, test_user, blaze), "D", "d@p.test")
        booked_at = datetime(2026, 9, 2, 8, tzinfo=timezone.utc)
        start = datetime(2026, 9, 9, 14, tzinfo=timezone.utc)
        _outcome(db_session, lead, m.OutcomeEvent.BOOKED, booked_at, calendly_event="e1")
        brief = m.MeetingPrepBrief(lead_id=lead.id, user_id=test_user.id, source="calendly",
                                   external_ref="uri-1", meeting_start_at=start)
        db_session.add(brief)
        db_session.commit()
        brief.created_at = booked_at + timedelta(seconds=2)
        db_session.commit()

        (row,) = svc.client_meetings(db_session, blaze)
        assert row["source"] == "calendly" and row["status"] == svc.BOOKED
        assert datetime.fromisoformat(row["start_at"]) == start
        assert row["prospect_email"] == "d@p.test"

    def test_a_calendly_cancel_marks_the_booking_cancelled(self, db_session, test_user,
                                                           blaze):
        lead = _lead(db_session, _strategy(db_session, test_user, blaze), "E", "e@p.test")
        _outcome(db_session, lead, m.OutcomeEvent.BOOKED, NOW - timedelta(days=3))
        _outcome(db_session, lead, m.OutcomeEvent.REPLIED, NOW - timedelta(days=2),
                 canceled=True)
        (row,) = svc.client_meetings(db_session, blaze)
        assert row["status"] == svc.CANCELLED and row["start_at"] is None

    def test_a_calendly_reschedule_is_one_meeting_not_two(self, db_session, test_user,
                                                          blaze):
        lead = _lead(db_session, _strategy(db_session, test_user, blaze), "F", "f@p.test")
        first = _outcome(db_session, lead, m.OutcomeEvent.BOOKED, NOW - timedelta(days=5))
        second = _outcome(db_session, lead, m.OutcomeEvent.BOOKED, NOW - timedelta(days=4))
        rows = svc.client_meetings(db_session, blaze)
        assert [r["id"] for r in rows] == [f"calendly:{second.id}"]
        assert f"calendly:{first.id}" not in {r["id"] for r in rows}

    def test_a_plain_calendly_reply_is_not_a_cancel(self, db_session, test_user, blaze):
        lead = _lead(db_session, _strategy(db_session, test_user, blaze), "G", "g@p.test")
        _outcome(db_session, lead, m.OutcomeEvent.BOOKED, NOW - timedelta(days=3))
        _outcome(db_session, lead, m.OutcomeEvent.REPLIED, NOW - timedelta(days=2))
        assert svc.client_meetings(db_session, blaze)[0]["status"] == svc.BOOKED


class TestIsolation:
    def test_another_clients_and_the_agencys_own_meetings_never_appear(
            self, db_session, test_user, agency, blaze, page):
        other = _client(db_session, agency, "Other Co")
        mine = _lead(db_session, _strategy(db_session, test_user, blaze), "Mine", "m@p.test")
        theirs = _lead(db_session, _strategy(db_session, test_user, other), "T", "t@p.test")
        own = _lead(db_session, _strategy(db_session, test_user, None), "Own", "o@p.test")
        start = datetime(2026, 9, 3, 10, tzinfo=timezone.utc)
        for i, lead in enumerate((mine, theirs, own)):
            _booking(db_session, page, lead, start + timedelta(hours=i))
            _outcome(db_session, lead, m.OutcomeEvent.BOOKED, NOW - timedelta(days=1))

        rows = svc.client_meetings(db_session, blaze)
        assert {r["lead_id"] for r in rows} == {str(mine.id)}
        assert len(rows) == 2   # its booking and its Calendly booking

    def test_a_client_with_no_campaigns_has_no_meetings(self, db_session, blaze):
        assert svc.client_meetings(db_session, blaze) == []
        assert svc.meeting_counts([])["total_booked"] == 0


class TestCounts:
    def test_counts_cover_every_status(self, db_session, test_user, blaze, page):
        strategy = _strategy(db_session, test_user, blaze)
        start = datetime(2026, 9, 1, 10, tzinfo=timezone.utc)
        for i, status in enumerate([m.BookingStatus.CONFIRMED, m.BookingStatus.CONFIRMED,
                                    m.BookingStatus.CANCELLED, m.BookingStatus.NO_SHOW]):
            lead = _lead(db_session, strategy, f"L{i}", f"l{i}@p.test")
            _booking(db_session, page, lead, start + timedelta(hours=i), status=status)
        counts = svc.meeting_counts(svc.client_meetings(db_session, blaze))
        assert counts == {"total_booked": 4, "booked": 2, "completed": 0,
                          "cancelled": 1, "no_show": 1}


# --------------------------------------------------------------------------
# Invoices and payment status
# --------------------------------------------------------------------------


def _billable_in(db_session, test_user, blaze, page, month_day: datetime, n: int,
                 status=m.BookingStatus.CONFIRMED):
    strategy = _strategy(db_session, test_user, blaze)
    for i in range(n):
        lead = _lead(db_session, strategy, f"P{month_day:%m}{i}{status.value}",
                     f"p{month_day:%m}{i}{status.value}@p.test")
        _booking(db_session, page, lead, month_day + timedelta(hours=i), status=status)


class TestPaymentStatus:
    def test_a_closed_month_with_meetings_and_no_invoice_needs_one(
            self, db_session, test_user, blaze, page):
        _billable_in(db_session, test_user, blaze, page,
                     datetime(2026, 8, 5, 10, tzinfo=timezone.utc), 3)
        _billable_in(db_session, test_user, blaze, page,
                     datetime(2026, 8, 6, 10, tzinfo=timezone.utc), 2,
                     status=m.BookingStatus.CANCELLED)
        view = svc.detail(db_session, blaze, now=NOW)
        pay = view["payment"]
        assert pay["status"] == svc.NEEDS_INVOICE
        assert pay["months_to_invoice"] == [{
            "period": "2026-08", "billable_meetings": 3, "retainer_cents": 0,
            "per_meeting_fee_cents": 15000, "suggested_amount_cents": 45000,
            "currency": "GBP"}]

    def test_the_current_month_is_not_yet_invoiceable(self, db_session, test_user, blaze,
                                                      page):
        _billable_in(db_session, test_user, blaze, page,
                     datetime(2026, 9, 2, 10, tzinfo=timezone.utc), 2)
        pay = svc.detail(db_session, blaze, now=NOW)["payment"]
        assert pay["months_to_invoice"] == [] and pay["status"] == svc.NOTHING_TO_BILL

    def test_a_retainer_needs_an_invoice_every_month_since_the_client_started(
            self, db_session, agency):
        client = _client(db_session, agency, "Retainer Co", monthly_fee_cents=200000)
        months = [r["period"] for r in svc.detail(db_session, client,
                                                  now=NOW)["payment"]["months_to_invoice"]]
        assert months == ["2026-05", "2026-06", "2026-07", "2026-08"]

    def test_issued_then_paid(self, db_session, test_user, admin, blaze, page):
        _billable_in(db_session, test_user, blaze, page,
                     datetime(2026, 8, 5, 10, tzinfo=timezone.utc), 1)
        invoice = svc.issue_invoice(db_session, blaze, admin, period="2026-08",
                                    amount_cents=15000, reference="INV-001",
                                    issued_at=NOW - timedelta(days=10),
                                    due_at=NOW + timedelta(days=20))
        pay = svc.detail(db_session, blaze, now=NOW)["payment"]
        assert pay["status"] == svc.AWAITING_PAYMENT
        assert (pay["outstanding_cents"], pay["months_to_invoice"]) == (15000, [])
        assert invoice.currency == "GBP" and invoice.issued_by_user_id == admin.id

        svc.mark_paid(db_session, invoice, admin, paid_at=NOW - timedelta(days=1))
        pay = svc.detail(db_session, blaze, now=NOW)["payment"]
        assert pay["status"] == svc.PAID_UP
        assert (pay["paid_cents"], pay["outstanding_cents"]) == (15000, 0)
        assert pay["last_invoice"]["paid_at"] is not None
        assert invoice.paid_recorded_by_user_id == admin.id

    def test_an_unpaid_invoice_past_its_due_date_is_overdue(self, db_session, admin, blaze):
        svc.issue_invoice(db_session, blaze, admin, period="2026-07", amount_cents=100,
                          issued_at=NOW - timedelta(days=40), due_at=NOW - timedelta(days=10))
        pay = svc.detail(db_session, blaze, now=NOW)["payment"]
        assert pay["status"] == svc.OVERDUE and pay["overdue_invoices"] == 1

    def test_a_second_invoice_for_the_same_month_is_refused_until_the_first_is_voided(
            self, db_session, admin, blaze):
        first = svc.issue_invoice(db_session, blaze, admin, period="2026-08", amount_cents=100)
        with pytest.raises(svc.AdminClientError):
            svc.issue_invoice(db_session, blaze, admin, period="2026-08", amount_cents=200)
        svc.void_invoice(db_session, first, admin, note="wrong amount")
        second = svc.issue_invoice(db_session, blaze, admin, period="2026-08",
                                   amount_cents=200)
        assert second.status == svc.ISSUED and first.status == svc.VOID
        assert "wrong amount" in first.note

    def test_a_voided_invoice_leaves_the_month_needing_an_invoice(
            self, db_session, test_user, admin, blaze, page):
        _billable_in(db_session, test_user, blaze, page,
                     datetime(2026, 8, 5, 10, tzinfo=timezone.utc), 1)
        inv = svc.issue_invoice(db_session, blaze, admin, period="2026-08", amount_cents=1)
        svc.void_invoice(db_session, inv, admin, note="duplicate")
        assert svc.detail(db_session, blaze, now=NOW)["payment"]["status"] == svc.NEEDS_INVOICE

    @pytest.mark.parametrize("kwargs", [
        {"period": "August", "amount_cents": 100},
        {"period": "2026-08", "amount_cents": 0},
        {"period": "2026-08", "amount_cents": 100, "currency": "pounds"},
        {"period": "2026-08", "amount_cents": 100, "issued_at": NOW,
         "due_at": NOW - timedelta(days=1)},
    ])
    def test_bad_invoices_are_refused_not_stored(self, db_session, admin, blaze, kwargs):
        with pytest.raises(svc.AdminClientError):
            svc.issue_invoice(db_session, blaze, admin, **kwargs)
        assert db_session.query(m.ClientInvoice).count() == 0

    def test_a_paid_invoice_cannot_be_voided_or_paid_twice(self, db_session, admin, blaze):
        inv = svc.issue_invoice(db_session, blaze, admin, period="2026-08", amount_cents=1)
        svc.mark_paid(db_session, inv, admin)
        with pytest.raises(svc.AdminClientError):
            svc.mark_paid(db_session, inv, admin)
        with pytest.raises(svc.AdminClientError):
            svc.void_invoice(db_session, inv, admin, note="x")

    def test_a_void_needs_a_reason(self, db_session, admin, blaze):
        inv = svc.issue_invoice(db_session, blaze, admin, period="2026-08", amount_cents=1)
        with pytest.raises(svc.AdminClientError):
            svc.void_invoice(db_session, inv, admin, note="  ")

    def test_parse_period(self):
        assert svc.parse_period("2026-03") == date(2026, 3, 1)
        assert svc.parse_period("2026-03-17") == date(2026, 3, 1)


# --------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------


class TestApi:
    def test_a_non_admin_gets_403_on_every_route(self, client, blaze):
        base = f"/admin/clients/{blaze.id}"
        assert client.get("/admin/clients").status_code == 403
        assert client.get(base).status_code == 403
        assert client.post(f"{base}/invoices",
                           json={"period": "2026-08", "amount_cents": 1}).status_code == 403

    def test_overview_lists_counts_and_payment(self, admin_client, db_session, test_user,
                                               blaze, page):
        lead = _lead(db_session, _strategy(db_session, test_user, blaze), "H", "h@p.test")
        _booking(db_session, page, lead, datetime(2026, 9, 1, 10, tzinfo=timezone.utc),
                 status=m.BookingStatus.CANCELLED)
        resp = admin_client.get("/admin/clients")
        assert resp.status_code == 200, resp.text
        (row,) = resp.json()
        assert row["name"] == "Blaze Safety" and row["agency_email"] == test_user.email
        assert row["meetings"]["total_booked"] == 1 and row["meetings"]["cancelled"] == 1
        assert row["payment"]["status"] in svc.PAYMENT_LABELS

    def test_dashboard_lists_meeting_details_and_filters_by_status(
            self, admin_client, db_session, test_user, blaze, page):
        strategy = _strategy(db_session, test_user, blaze)
        start = datetime(2026, 9, 1, 10, tzinfo=timezone.utc)
        _booking(db_session, page, _lead(db_session, strategy, "I", "i@p.test"), start)
        _booking(db_session, page, _lead(db_session, strategy, "J", "j@p.test"),
                 start + timedelta(hours=1), status=m.BookingStatus.NO_SHOW)

        body = admin_client.get(f"/admin/clients/{blaze.id}").json()
        assert len(body["meeting_rows"]) == 2
        assert {"prospect_name", "prospect_email", "start_at", "status"} <= set(
            body["meeting_rows"][0])
        only = admin_client.get(f"/admin/clients/{blaze.id}?status=no_show").json()
        assert [r["prospect_email"] for r in only["meeting_rows"]] == ["j@p.test"]
        assert only["meetings"]["total_booked"] == 2   # counts are never filtered
        assert admin_client.get(f"/admin/clients/{blaze.id}?status=vibes").status_code == 422

    def test_unknown_client_is_404(self, admin_client):
        assert admin_client.get(
            "/admin/clients/00000000-0000-0000-0000-000000000000").status_code == 404

    def test_invoice_lifecycle_over_http(self, admin_client, blaze):
        base = f"/admin/clients/{blaze.id}/invoices"
        resp = admin_client.post(base, json={"period": "2026-08", "amount_cents": 45000,
                                             "reference": "INV-9", "meetings_count": 3})
        assert resp.status_code == 201, resp.text
        inv = resp.json()
        assert (inv["status"], inv["period"], inv["currency"]) == ("issued", "2026-08", "GBP")

        dup = admin_client.post(base, json={"period": "2026-08", "amount_cents": 1})
        assert dup.status_code == 422

        paid = admin_client.post(f"{base}/{inv['id']}/paid", json={"note": "BACS"})
        assert paid.status_code == 200 and paid.json()["status"] == "paid"
        again = admin_client.post(f"{base}/{inv['id']}/void", json={"note": "x"})
        assert again.status_code == 409

    def test_an_invoice_of_another_client_is_404(self, admin_client, db_session, admin,
                                                 agency, blaze):
        other = _client(db_session, agency, "Other Co")
        inv = svc.issue_invoice(db_session, other, admin, period="2026-08", amount_cents=1)
        resp = admin_client.post(f"/admin/clients/{blaze.id}/invoices/{inv.id}/paid",
                                 json={})
        assert resp.status_code == 404
        assert inv.status == svc.ISSUED
