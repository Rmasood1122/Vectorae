"""Admin > Sales: Vectorae's own customers and its sales team's commission.

Spec: docs/features/sales-ledger.md. What must hold:
  * only growth-dashboard viewers (an admin AND on the list) can read or write;
  * paid Stripe invoices and credit purchases are recorded once each, and a
    ledger failure can never change the payment outcome;
  * a cancel records the reason the customer gave (in-app or from Stripe);
  * a customer whose sign-up email matches a lead in the sales account is
    credited to the rep who chatted (setter) and the rep who hosted the
    meeting (closer), from that account's own records;
  * commission is 10% / 15% of the FIRST payment only, and nothing is owed
    before it; payouts can never exceed what is owed;
  * admins, sales reps' own logins and erased accounts are not customers;
  * the overview counts who is using it, who left (and why) and plans.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from app.db import models as m
from app.core import billing_catalog as catalog
from app.services import billing, sales_ledger as svc, system_settings, workspaces
from tests.conftest import auth_headers

VIEWER = "rehanmasood@calendarharvest.com"
CONSENT = {"accept_renewal_terms": True, "disclosure_version": catalog.DISCLOSURE_VERSION}
NOW = datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc)


def _user(db, email, **kw):
    user = m.User(email=email, email_verified=True, **kw)
    db.add(user)
    db.commit()
    return user


@pytest.fixture()
def viewer(db_session):
    return _user(db_session, VIEWER, is_admin=True)


@pytest.fixture()
def sales(db_session):
    """The Vectorae sales account: owner + two reps on its workspace, and a
    campaign the team prospects from."""
    owner = _user(db_session, "sales@vectorae.test", full_name="Sales Owner")
    ws = workspaces.personal_workspace(db_session, owner)
    ayesha = _user(db_session, "ayesha@vectorae.test", full_name="Ayesha Khan")
    omar = _user(db_session, "omar@vectorae.test", full_name="Omar Siddiqui")
    for rep in (ayesha, omar):
        db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=rep.id, role="sdr"))
    product = m.Product(user_id=owner.id, name="Vectorae", description="d",
                        type=m.ProductType.PRODUCT)
    db_session.add(product)
    db_session.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db_session.add(strategy)
    db_session.commit()
    system_settings.set(db_session, "sales_account_email", owner.email)
    db_session.commit()
    return {"owner": owner, "ayesha": ayesha, "omar": omar, "strategy": strategy}


def _prospect(db, sales, email, company="Northwind Dental"):
    lead = m.Lead(strategy_id=sales["strategy"].id, source="manual", full_name="Laura Benson",
                  email=email, company=company, status=m.LeadStatus.MEETING_BOOKED)
    db.add(lead)
    db.commit()
    return lead


def _worked(db, sales, lead):
    """Ayesha handled the prospect's reply; Omar hosted the meeting."""
    db.add(m.InboundReply(lead_id=lead.id, from_address=lead.email, body="Interested",
                          handled_by_user_id=sales["ayesha"].id,
                          handled_at=NOW - timedelta(days=10)))
    start = NOW - timedelta(days=5)
    db.add(m.Meeting(host_user_id=sales["omar"].id, lead_id=lead.id, start_at=start,
                     end_at=start + timedelta(minutes=30)))
    db.commit()


def _subscribe(db, user, tier="growth", status="active", sub_id=None, **kw):
    sub = m.BillingSubscription(user_id=user.id, billing_model="monthly", tier=tier,
                                status=status, stripe_subscription_id=sub_id, **kw)
    db.add(sub)
    db.commit()
    return sub


def _pay(db, user, cents, ref, when=NOW):
    svc.record_payment(db, user_id=user.id, amount_cents=cents, currency="usd", paid_at=when,
                       source="subscription", external_ref=ref)
    db.commit()


def _row(rows, email):
    return next(r for r in rows if r["email"] == email)


def _line(row, role):
    return next(ln for ln in row["lines"] if ln["role"] == role)


# --------------------------------------------------------------------------
# Access
# --------------------------------------------------------------------------


class TestAccess:
    def test_a_listed_admin_reads_it(self, client, viewer):
        assert client.get("/admin/sales/overview", headers=auth_headers(viewer)).status_code == 200

    @pytest.mark.parametrize("path", ["/admin/sales/overview", "/admin/sales/customers",
                                      "/admin/sales/reps", "/admin/sales/settings"])
    def test_an_ordinary_user_is_refused(self, client, path):
        assert client.get(path).status_code == 403

    def test_an_admin_not_on_the_list_is_refused(self, client, db_session):
        other = _user(db_session, "ops@vectorae.test", is_admin=True)
        assert client.get("/admin/sales/customers",
                          headers=auth_headers(other)).status_code == 403
        assert client.post("/admin/sales/reps", json={"name": "X"},
                           headers=auth_headers(other)).status_code == 403


# --------------------------------------------------------------------------
# Payments and cancellations recorded from billing
# --------------------------------------------------------------------------


class TestRecording:
    def test_a_paid_invoice_is_recorded_once(self, db_session, test_user):
        _subscribe(db_session, test_user, sub_id="sub_1", status="past_due")
        invoice = {"id": "in_1", "subscription": "sub_1", "amount_paid": 14900,
                   "currency": "usd", "status_transitions": {"paid_at": int(NOW.timestamp())}}
        assert billing._on_invoice(db_session, invoice, paid=True) == "subscription_paid"
        billing._on_invoice(db_session, invoice, paid=True)        # Stripe re-delivers
        rows = db_session.query(m.CustomerPayment).all()
        assert [(r.amount_cents, r.currency, r.source, r.external_ref) for r in rows] == [
            (14900, "USD", "subscription", "in_1")]
        assert rows[0].user_id == test_user.id

    def test_a_zero_amount_invoice_is_not_a_payment(self, db_session, test_user):
        _subscribe(db_session, test_user, sub_id="sub_2")
        billing._on_invoice(db_session, {"id": "in_2", "subscription": "sub_2",
                                         "amount_paid": 0}, paid=True)
        assert db_session.query(m.CustomerPayment).count() == 0

    def test_a_ledger_failure_never_changes_the_payment(self, db_session, test_user,
                                                        monkeypatch):
        sub = _subscribe(db_session, test_user, sub_id="sub_3", status="past_due")

        def boom(*_a, **_k):
            raise RuntimeError("ledger down")

        monkeypatch.setattr(svc, "record_payment", boom)
        assert billing._on_invoice(db_session, {"id": "in_3", "subscription": "sub_3",
                                                "amount_paid": 500}, paid=True) == "subscription_paid"
        db_session.refresh(sub)
        assert sub.status == "active"

    def test_cancel_records_the_reason_given(self, client, db_session, test_user):
        res = client.post("/billing/checkout", json={"billing_model": "monthly", "tier": "starter",
                                                     **CONSENT})
        assert res.status_code in (200, 201), res.text
        resp = client.post("/billing/cancel", json={"reason": "too_expensive",
                                                    "comment": "Budget cut this quarter"})
        assert resp.status_code == 200, resp.text
        fb = db_session.query(m.CancellationFeedback).one()
        assert (fb.user_id, fb.reason, fb.comment, fb.source) == (
            test_user.id, "too_expensive", "Budget cut this quarter", "app")

    def test_cancel_without_a_reason_still_cancels(self, client, db_session):
        res = client.post("/billing/checkout", json={"billing_model": "monthly", "tier": "starter",
                                                     **CONSENT})
        assert res.status_code in (200, 201), res.text
        assert client.post("/billing/cancel").status_code == 200
        assert db_session.query(m.CancellationFeedback).count() == 0

    def test_stripe_cancellation_feedback_is_recorded(self, db_session, test_user):
        _subscribe(db_session, test_user, sub_id="sub_4")
        billing._on_subscription_deleted(db_session, {
            "id": "sub_4", "cancellation_details": {"feedback": "switched_service",
                                                    "comment": "Went with a competitor"}})
        fb = db_session.query(m.CancellationFeedback).one()
        assert (fb.reason, fb.source, fb.tier) == ("switched_tool", "stripe", "growth")

    def test_an_unknown_reason_becomes_other(self, db_session, test_user):
        svc.record_cancellation(db_session, user_id=test_user.id, reason="<script>",
                                comment=None, source="app", tier=None)
        assert db_session.query(m.CancellationFeedback).one().reason == "other"


# --------------------------------------------------------------------------
# Attribution and first-payment commission
# --------------------------------------------------------------------------


class TestCommission:
    def test_a_matched_customer_is_credited_to_the_reps_who_won_it(self, db_session, sales):
        lead = _prospect(db_session, sales, "Laura@Northwind.test")
        _worked(db_session, sales, lead)
        customer = _user(db_session, "laura@northwind.test", company_name="Northwind Dental")
        _subscribe(db_session, customer)
        _pay(db_session, customer, 49900, "in_first", NOW - timedelta(days=2))
        _pay(db_session, customer, 49900, "in_second", NOW)      # renewals earn nothing

        row = _row(svc.customer_list(db_session), "laura@northwind.test")
        assert _line(row, "setter")["rep"]["name"] == "Ayesha Khan"
        assert _line(row, "closer")["rep"]["name"] == "Omar Siddiqui"
        assert _line(row, "setter")["owed_total_cents"] == 4990    # 10% of the first payment
        assert _line(row, "closer")["owed_total_cents"] == 7485    # 15% of the first payment
        assert row["total_paid_cents"] == 99800
        sale = db_session.query(m.CustomerSale).filter_by(customer_user_id=customer.id).one()
        assert (sale.setter_source, sale.closer_source) == ("reply_handled", "meeting_host")

    def test_nothing_is_owed_before_the_first_payment(self, db_session, sales, viewer):
        lead = _prospect(db_session, sales, "trial@clinic.test")
        _worked(db_session, sales, lead)
        customer = _user(db_session, "trial@clinic.test")
        _subscribe(db_session, customer, status="trialing")
        row = _row(svc.customer_list(db_session), "trial@clinic.test")
        assert {ln["status"] for ln in row["lines"]} == {"awaiting_first_payment"}
        with pytest.raises(svc.SalesError):
            svc.record_payout(db_session, customer.id, role="setter", amount_cents=None,
                              paid_on=date.today(), method=None, reference=None,
                              recorded_by=viewer)

    def test_an_unmatched_customer_needs_assignment_then_is_assigned(self, db_session, sales,
                                                                     viewer):
        customer = _user(db_session, "walkin@shop.test")
        _subscribe(db_session, customer)
        _pay(db_session, customer, 20000, "in_w")
        row = _row(svc.customer_list(db_session), "walkin@shop.test")
        assert {ln["status"] for ln in row["lines"]} == {"needs_assignment"}

        sara = svc.add_rep(db_session, {"name": "Sara Malik", "setter_rate_bp": 1200})
        svc.update_sale(db_session, customer.id, {"setter_rep_id": sara.id})
        row = _row(svc.customer_list(db_session), "walkin@shop.test")
        assert _line(row, "setter")["owed_total_cents"] == 2400      # Sara's 12%

        svc.record_payout(db_session, customer.id, role="setter", amount_cents=None,
                          paid_on=date.today(), method="Bank transfer", reference="TT-1",
                          recorded_by=viewer)
        row = _row(svc.customer_list(db_session), "walkin@shop.test")
        assert _line(row, "setter")["status"] == "paid"
        with pytest.raises(svc.SalesError):          # the rep can't change once paid
            svc.update_sale(db_session, customer.id, {"setter_rep_id": None})
        with pytest.raises(svc.SalesError):          # nothing left to pay
            svc.record_payout(db_session, customer.id, role="setter", amount_cents=1,
                              paid_on=date.today(), method=None, reference=None,
                              recorded_by=viewer)

    def test_a_rate_change_does_not_rewrite_a_past_sale(self, db_session, sales):
        lead = _prospect(db_session, sales, "rate@clinic.test")
        _worked(db_session, sales, lead)
        customer = _user(db_session, "rate@clinic.test")
        _subscribe(db_session, customer)
        _pay(db_session, customer, 10000, "in_r")
        svc.sync(db_session)
        rep = db_session.query(m.SalesRep).filter_by(user_id=sales["ayesha"].id).one()
        svc.update_rep(db_session, rep.id, {"setter_rate_bp": 3000})
        row = _row(svc.customer_list(db_session), "rate@clinic.test")
        assert _line(row, "setter")["owed_total_cents"] == 1000

    def test_a_lead_in_another_account_is_never_matched(self, db_session, sales):
        stranger = _user(db_session, "agency@else.test")
        product = m.Product(user_id=stranger.id, name="P", description="d",
                            type=m.ProductType.SKILL)
        db_session.add(product)
        db_session.flush()
        strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
        db_session.add(strategy)
        db_session.flush()
        lead = m.Lead(strategy_id=strategy.id, source="manual", full_name="X",
                      email="match@x.test")
        db_session.add(lead)
        db_session.commit()
        _worked(db_session, sales, lead)
        _user(db_session, "match@x.test")
        row = _row(svc.customer_list(db_session), "match@x.test")
        assert {ln["status"] for ln in row["lines"]} == {"needs_assignment"}

    def test_admins_reps_and_erased_accounts_are_not_customers(self, db_session, sales, viewer):
        from app.services import account_erasure  # noqa: PLC0415

        gone = _user(db_session, "gone@x.test")
        account_erasure.erase_account(db_session, gone, now=NOW)
        db_session.commit()
        emails = {r["email"] for r in svc.customer_list(db_session)}
        assert VIEWER not in emails
        assert {"ayesha@vectorae.test", "omar@vectorae.test", "sales@vectorae.test"} & emails == set()
        assert not any(e.startswith("deleted-") for e in emails)


# --------------------------------------------------------------------------
# Overview and the API
# --------------------------------------------------------------------------


class TestOverviewAndApi:
    def test_overview_counts_usage_churn_plans_and_reasons(self, db_session, sales):
        a = _user(db_session, "a@c.test")
        _subscribe(db_session, a, tier="growth")
        b = _user(db_session, "b@c.test")
        _subscribe(db_session, b, tier="growth", status="trialing")
        c = _user(db_session, "c@c.test")
        _subscribe(db_session, c, tier="starter", status="canceled",
                   canceled_at=datetime.now(timezone.utc) - timedelta(days=3))
        svc.record_cancellation(db_session, user_id=c.id, reason="too_expensive", comment=None,
                                source="app", tier="starter")
        _user(db_session, "d@c.test")                       # signed up, never subscribed
        db_session.commit()
        o = svc.overview(db_session, days=30)
        assert (o["customers"], o["using_now"], o["trialing"]) == (4, 2, 1)
        assert (o["churned_total"], o["churned_period"], o["no_plan"]) == (1, 1, 1)
        assert o["plans_using"] == [{"plan": "growth", "count": 2}]
        assert o["churn_reasons_period"][0]["reason"] == "too_expensive"
        assert o["sales_account_configured"] is True
        assert len(o["monthly"]) >= 6

    def test_profile_payments_payouts_and_reps_through_the_api(self, client, db_session,
                                                               sales, viewer):
        h = auth_headers(viewer)
        lead = _prospect(db_session, sales, "api@clinic.test")
        _worked(db_session, sales, lead)
        customer = _user(db_session, "api@clinic.test")
        _subscribe(db_session, customer)
        res = client.post(f"/admin/sales/customers/{customer.id}/payments",
                          json={"amount_cents": 30000, "note": "Bank transfer HBL"}, headers=h)
        assert res.status_code == 201, res.text
        profile = res.json()
        assert profile["sales_lead"]["replies"] == 1
        assert profile["sales_lead"]["meetings"][0]["host"] == "Omar Siddiqui"
        res = client.post(f"/admin/sales/customers/{customer.id}/payouts",
                          json={"role": "closer"}, headers=h)
        assert res.status_code == 201, res.text
        assert _line(res.json(), "closer")["status"] == "paid"
        payment_id = profile["payments"][0]["id"]
        res = client.delete(f"/admin/sales/customers/{customer.id}/payments/{payment_id}",
                            headers=h)
        assert res.status_code == 409                       # a payout depends on it

        reps = client.get("/admin/sales/reps", headers=h).json()["items"]
        omar = next(r for r in reps if r["name"] == "Omar Siddiqui")
        assert (omar["customers_closed"], omar["paid_cents"]) == (1, 4500)
        rep = client.get(f"/admin/sales/reps/{omar['id']}", headers=h).json()
        assert rep["customers"][0]["email"] == "api@clinic.test"
        res = client.post("/admin/sales/reps", json={"name": "Hina Raza", "closer_rate_bp": 2000},
                          headers=h)
        assert res.status_code == 201
        assert client.get(f"/admin/sales/customers/{uuid.uuid4()}",
                          headers=h).status_code == 404

    def test_stripe_payments_cannot_be_removed_by_hand(self, client, db_session, viewer):
        customer = _user(db_session, "stripe@c.test")
        _pay(db_session, customer, 100, "in_s")
        pid = db_session.query(m.CustomerPayment).one().id
        res = client.delete(f"/admin/sales/customers/{customer.id}/payments/{pid}",
                            headers=auth_headers(viewer))
        assert res.status_code == 409

    def test_the_sales_account_must_exist(self, client, viewer):
        h = auth_headers(viewer)
        res = client.put("/admin/sales/settings",
                         json={"sales_account_email": "nobody@nowhere.test"}, headers=h)
        assert res.status_code == 422
        res = client.put("/admin/sales/settings", json={"sales_account_email": VIEWER}, headers=h)
        assert res.status_code == 200 and res.json()["found"] is True


def test_credit_analytics_loads_for_a_pay_per_meeting_account(client, db_session, test_user):
    """Found while wiring payments: /billing/analytics called func.now()
    without importing func, so it failed with NameError (500) every time."""
    db_session.add(m.BillingSubscription(user_id=test_user.id, billing_model="pay_per_meeting",
                                         tier="pay_per_meeting", status="active"))
    db_session.commit()
    res = client.get("/billing/analytics")
    assert res.status_code == 200, res.text
