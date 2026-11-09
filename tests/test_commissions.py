"""Commissions ledger (docs/features/commissions.md).

What must hold:
  * a won deal gets a commission record automatically, with the employee who
    chatted with the client as setter and the meeting host as closer;
  * the setter is the EARLIEST human touch (a reply decision or an inbox
    reply handled), then the CRM lead owner, otherwise "needs assignment";
  * the inbox records the member who acted, not the workspace owner the
    request runs as (that is what makes the setter attribution correct);
  * commission is earned only on money the client actually paid, at 10% for
    the setter and 15% for the closer by default, and rates are copied onto
    the record so a later rate change never rewrites past deals;
  * payments cannot exceed the deal, payouts cannot exceed what is earned,
    and a payment that a payout depends on cannot be removed;
  * owners and managers change commissions; SDRs and viewers only see their
    own deals and change nothing;
  * another account's records and employees 404.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from app.db import models as m
from app.services import commissions as svc
from app.services import workspaces

from .conftest import auth_headers

TODAY = date(2026, 11, 9)


def _user(db, email, name=None):
    user = m.User(email=email, email_verified=True, full_name=name)
    db.add(user)
    db.commit()
    return user


def _as(user, ws=None):
    headers = auth_headers(user)
    if ws is not None:
        headers["X-Workspace-Id"] = str(ws.id)
    return headers


@pytest.fixture()
def team(db_session, test_user):
    ws = workspaces.personal_workspace(db_session, test_user)
    people = {}
    for key, role, name in (("ayesha", "sdr", "Ayesha Khan"), ("omar", "manager", "Omar Siddiqui"),
                            ("viewer", "viewer", None), ("bilal", "sdr", "Bilal Ahmed")):
        user = _user(db_session, f"{key}@team.test", name)
        db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=user.id, role=role))
        people[key] = user
    db_session.commit()
    return ws, people


@pytest.fixture()
def lead(db_session, verified_strategy):
    row = m.Lead(strategy_id=verified_strategy.id, source="manual", full_name="Laura Benson",
                 email="laura@northwind.test", company="Northwind Dental",
                 status=m.LeadStatus.MEETING_BOOKED)
    db_session.add(row)
    db_session.commit()
    return row


def _reply(db, lead, *, handled_by=None, handled_at=None):
    row = m.InboundReply(lead_id=lead.id, from_address=lead.email, body="Sounds good",
                         received_at=datetime(2026, 8, 5, tzinfo=timezone.utc),
                         handled_by_user_id=handled_by.id if handled_by else None,
                         handled_at=handled_at)
    db.add(row)
    db.commit()
    return row


def _meeting(db, lead, host, start):
    row = m.Meeting(host_user_id=host.id, lead_id=lead.id, start_at=start,
                    end_at=start + timedelta(minutes=30))
    db.add(row)
    db.commit()
    return row


def _deal(db, owner, lead=None, value_cents=600000, stage=m.DealStage.WON,
          close_date=date(2026, 8, 14), name="Northwind retainer"):
    row = m.Deal(user_id=owner.id, lead_id=lead.id if lead else None, name=name,
                 value_cents=value_cents, stage=stage, close_date=close_date)
    db.add(row)
    db.commit()
    return row


def _record(db, deal):
    return db.query(m.CommissionDeal).filter_by(deal_id=deal.id).one()


def _line(row, role):
    return next(ln for ln in row["lines"] if ln["role"] == role)


# --------------------------------------------------------------------------
# Automatic attribution
# --------------------------------------------------------------------------


def test_won_deal_gets_setter_and_closer_from_the_apps_own_records(
        db_session, test_user, team, lead):
    _, people = team
    _reply(db_session, lead, handled_by=people["ayesha"],
           handled_at=datetime(2026, 8, 6, tzinfo=timezone.utc))
    _meeting(db_session, lead, people["omar"], datetime(2026, 8, 12, 15, tzinfo=timezone.utc))
    deal = _deal(db_session, test_user, lead)

    data = svc.ledger(db_session, test_user, today=TODAY)

    assert data["summary"]["clients"] == 1
    row = data["rows"][0]
    assert row["client_name"] == "Northwind Dental"
    assert _line(row, "setter")["member"]["name"] == "Ayesha Khan"
    assert _line(row, "closer")["member"]["name"] == "Omar Siddiqui"
    record = _record(db_session, deal)
    assert (record.setter_source, record.closer_source) == ("reply_handled", "meeting_host")
    assert (record.setter_rate_bp, record.closer_rate_bp) == (1000, 1500)
    assert _line(row, "setter")["total_cents"] == 60000      # 10% of $6,000
    assert _line(row, "closer")["total_cents"] == 90000      # 15% of $6,000


def test_earliest_human_touch_wins_and_closer_is_last_meeting_before_close(
        db_session, test_user, team, lead):
    _, people = team
    _reply(db_session, lead, handled_by=people["bilal"],
           handled_at=datetime(2026, 8, 9, tzinfo=timezone.utc))
    _reply(db_session, lead, handled_by=people["ayesha"],
           handled_at=datetime(2026, 8, 7, tzinfo=timezone.utc))
    _meeting(db_session, lead, people["ayesha"], datetime(2026, 8, 10, tzinfo=timezone.utc))
    _meeting(db_session, lead, people["omar"], datetime(2026, 8, 13, tzinfo=timezone.utc))
    _meeting(db_session, lead, people["bilal"], datetime(2026, 9, 1, tzinfo=timezone.utc))
    _deal(db_session, test_user, lead, close_date=date(2026, 8, 14))

    row = svc.ledger(db_session, test_user, today=TODAY)["rows"][0]
    assert _line(row, "setter")["member"]["name"] == "Ayesha Khan"
    assert _line(row, "closer")["member"]["name"] == "Omar Siddiqui"


def test_setter_falls_back_to_crm_owner_then_needs_assignment(
        db_session, test_user, team, lead, verified_strategy):
    _, people = team
    db_session.add(m.CrmLeadMeta(lead_id=lead.id, owner_user_id=people["bilal"].id))
    db_session.commit()
    deal = _deal(db_session, test_user, lead)
    other = m.Lead(strategy_id=verified_strategy.id, source="manual", full_name="No One",
                   email="none@x.test", company="Unassigned Co")
    db_session.add(other)
    db_session.commit()
    _deal(db_session, test_user, other, name="Unassigned deal", close_date=date(2026, 8, 1))

    data = svc.ledger(db_session, test_user, today=TODAY)
    assert _record(db_session, deal).setter_source == "lead_owner"
    by_client = {r["client_name"]: r for r in data["rows"]}
    assert _line(by_client["Northwind Dental"], "setter")["member"]["name"] == "Bilal Ahmed"
    assert _line(by_client["Unassigned Co"], "setter")["member"] is None
    assert _line(by_client["Unassigned Co"], "closer")["member"] is None
    assert data["summary"]["needs_assignment"] == 3


def test_only_won_deals_are_on_the_ledger_and_sync_is_idempotent(db_session, test_user):
    _deal(db_session, test_user, stage=m.DealStage.OPEN, name="Open")
    _deal(db_session, test_user, stage=m.DealStage.LOST, name="Lost")
    won = _deal(db_session, test_user, name="Won")
    assert svc.sync(db_session, test_user) == 1
    assert svc.sync(db_session, test_user) == 0
    assert [r["deal_id"] for r in svc.ledger(db_session, test_user)["rows"]] == [str(won.id)]


def test_workspace_members_become_employees_automatically(db_session, test_user, team):
    svc.sync(db_session, test_user)
    names = {mem.name for mem in svc.members(db_session, test_user)}
    assert {"Ayesha Khan", "Omar Siddiqui", "Bilal Ahmed", "viewer"} <= names
    assert len(names) == 5     # four members + the owner


def test_inbox_records_the_member_who_acted_not_the_owner(client, db_session, team, lead):
    ws, people = team
    reply = _reply(db_session, lead)
    res = client.post(f"/inbox/replies/{reply.id}/handled", json={"handled": True},
                      headers=_as(people["ayesha"], ws))
    assert res.status_code == 200, res.text
    db_session.refresh(reply)
    assert reply.handled_by_user_id == people["ayesha"].id


# --------------------------------------------------------------------------
# Money: earned only on what the client paid
# --------------------------------------------------------------------------


@pytest.fixture()
def assigned(db_session, test_user, team, lead):
    _, people = team
    _reply(db_session, lead, handled_by=people["ayesha"],
           handled_at=datetime(2026, 8, 6, tzinfo=timezone.utc))
    _meeting(db_session, lead, people["omar"], datetime(2026, 8, 12, tzinfo=timezone.utc))
    deal = _deal(db_session, test_user, lead, value_cents=1200000)   # $12,000
    svc.sync(db_session, test_user)
    return _record(db_session, deal)


def test_partial_payment_unlocks_proportional_commission(db_session, test_user, assigned):
    svc.update_record(db_session, test_user, assigned.id, {"due_date": date(2026, 12, 1)})
    svc.record_payment(db_session, test_user, assigned.id, amount_cents=600000,
                       received_on=date(2026, 9, 10), reference="HBL-7781", recorded_by=None)
    row = svc.record_out(db_session, assigned, TODAY)
    assert row["payment_status"] == svc.PARTIAL
    assert row["payout_status"] == svc.PENDING
    assert _line(row, "setter")["earned_cents"] == 60000     # 10% of $6,000 received
    assert _line(row, "closer")["earned_cents"] == 90000
    assert _line(row, "closer")["total_cents"] == 180000


def test_unpaid_deal_owes_nothing_and_goes_overdue(db_session, test_user, assigned):
    svc.update_record(db_session, test_user, assigned.id, {"due_date": date(2026, 10, 1)})
    row = svc.record_out(db_session, assigned, TODAY)
    assert row["payment_status"] == svc.OVERDUE
    assert row["payout_status"] == svc.AWAITING
    assert all(ln["owed_cents"] == 0 for ln in row["lines"])
    with pytest.raises(svc.CommissionError):
        svc.record_payout(db_session, test_user, assigned.id, role="setter", amount_cents=None,
                          paid_on=TODAY, method=None, reference=None, recorded_by=None)


def test_full_payment_then_payouts_mark_distributed(db_session, test_user, assigned):
    svc.record_payment(db_session, test_user, assigned.id, amount_cents=1200000,
                       received_on=TODAY, reference=None, recorded_by=None)
    for role in ("setter", "closer"):
        svc.record_payout(db_session, test_user, assigned.id, role=role, amount_cents=None,
                          paid_on=TODAY, method="Bank transfer", reference=None,
                          recorded_by=None)
    row = svc.record_out(db_session, assigned, TODAY)
    assert row["payment_status"] == svc.PAID
    assert row["payout_status"] == svc.DISTRIBUTED
    assert {p["amount_cents"] for p in row["payouts"]} == {120000, 180000}
    summary = svc.ledger(db_session, test_user, today=TODAY)["summary"]
    assert summary["commission_paid_cents"] == 300000
    assert summary["commission_owed_cents"] == 0


def test_overpayment_and_overpayout_are_refused(db_session, test_user, assigned):
    with pytest.raises(svc.CommissionError):
        svc.record_payment(db_session, test_user, assigned.id, amount_cents=1200001,
                           received_on=TODAY, reference=None, recorded_by=None)
    svc.record_payment(db_session, test_user, assigned.id, amount_cents=100000,
                       received_on=TODAY, reference=None, recorded_by=None)
    with pytest.raises(svc.CommissionError):    # earned is $100, not $101
        svc.record_payout(db_session, test_user, assigned.id, role="setter",
                          amount_cents=10001, paid_on=TODAY, method=None, reference=None,
                          recorded_by=None)


def test_payment_a_payout_depends_on_cannot_be_removed(db_session, test_user, assigned):
    payment = svc.record_payment(db_session, test_user, assigned.id, amount_cents=600000,
                                 received_on=TODAY, reference=None, recorded_by=None)
    svc.record_payout(db_session, test_user, assigned.id, role="setter", amount_cents=None,
                      paid_on=TODAY, method=None, reference=None, recorded_by=None)
    with pytest.raises(svc.CommissionError) as exc:
        svc.delete_payment(db_session, test_user, assigned.id, payment.id)
    assert exc.value.status == 409


def test_rate_change_does_not_rewrite_existing_records(db_session, test_user, team, assigned):
    _, people = team
    ayesha = svc.member_for_actor(db_session, test_user, people["ayesha"])
    svc.update_member(db_session, test_user, ayesha.id, {"setter_rate_bp": 2000})
    db_session.refresh(assigned)
    assert assigned.setter_rate_bp == 1000


def test_setter_cannot_change_after_commission_was_sent(db_session, test_user, team, assigned):
    _, people = team
    svc.record_payment(db_session, test_user, assigned.id, amount_cents=1200000,
                       received_on=TODAY, reference=None, recorded_by=None)
    svc.record_payout(db_session, test_user, assigned.id, role="setter", amount_cents=None,
                      paid_on=TODAY, method=None, reference=None, recorded_by=None)
    bilal = svc.member_for_actor(db_session, test_user, people["bilal"])
    with pytest.raises(svc.CommissionError):
        svc.update_record(db_session, test_user, assigned.id, {"setter_member_id": bilal.id})


def test_commission_rounds_to_the_cent():
    assert svc._commission(333, 1500) == 50        # 49.95 -> 50
    assert svc._commission(100, 1000) == 10


# --------------------------------------------------------------------------
# API: roles and ownership
# --------------------------------------------------------------------------


def test_manager_records_payment_and_payout_through_the_api(client, db_session, team, assigned):
    ws, people = team
    h = _as(people["omar"], ws)
    res = client.post(f"/commissions/records/{assigned.id}/payments",
                      json={"amount_cents": 1200000, "reference": "Meezan TT 4471"}, headers=h)
    assert res.status_code == 201, res.text
    assert res.json()["payment_status"] == "paid"
    res = client.post(f"/commissions/records/{assigned.id}/payouts",
                      json={"role": "closer"}, headers=h)
    assert res.status_code == 201, res.text
    assert _line(res.json(), "closer")["status"] == "distributed"
    payment = db_session.query(m.CommissionClientPayment).one()
    assert payment.recorded_by_user_id == people["omar"].id


def test_sdr_cannot_change_money_and_sees_only_own_deals(
        client, db_session, test_user, team, assigned, verified_strategy):
    ws, people = team
    other_lead = m.Lead(strategy_id=verified_strategy.id, source="manual", full_name="Other",
                        email="o@x.test", company="Bilal's Client")
    db_session.add(other_lead)
    db_session.commit()
    db_session.add(m.CrmLeadMeta(lead_id=other_lead.id, owner_user_id=people["bilal"].id))
    db_session.commit()
    _deal(db_session, test_user, other_lead, name="Other deal")

    h = _as(people["ayesha"], ws)
    res = client.post(f"/commissions/records/{assigned.id}/payments",
                      json={"amount_cents": 100}, headers=h)
    assert res.status_code == 403
    res = client.get("/commissions/ledger", headers=h)
    assert res.status_code == 200
    body = res.json()
    assert body["can_manage"] is False
    assert [r["client_name"] for r in body["rows"]] == ["Northwind Dental"]
    assert [ln["role"] for ln in body["rows"][0]["lines"]] == ["setter"]
    team_res = client.get("/commissions/team", headers=h).json()
    assert [t["name"] for t in team_res["items"]] == ["Ayesha Khan"]


def test_viewer_cannot_add_employees(client, team):
    ws, people = team
    res = client.post("/commissions/members", json={"name": "Sara Malik"},
                      headers=_as(people["viewer"], ws))
    assert res.status_code == 403


def test_owner_adds_employee_without_a_login_and_assigns_them(client, db_session, assigned):
    res = client.post("/commissions/members",
                      json={"name": "Sara Malik", "setter_rate_bp": 1200,
                            "payout_method": "Payoneer"})
    assert res.status_code == 201, res.text
    sara_id = res.json()["id"]
    res = client.patch(f"/commissions/records/{assigned.id}",
                       json={"setter_member_id": sara_id})
    assert res.status_code == 200, res.text
    setter = _line(res.json(), "setter")
    assert setter["member"]["name"] == "Sara Malik"
    assert setter["rate_bp"] == 1200
    db_session.refresh(assigned)
    assert assigned.setter_source == "manual"


def test_rate_out_of_range_is_refused(client):
    res = client.post("/commissions/members", json={"name": "X", "closer_rate_bp": 10001})
    assert res.status_code == 422


def test_another_accounts_records_and_employees_404(client, db_session, assigned):
    stranger = _user(db_session, "stranger@other.test")
    foreign_member = svc.add_member(db_session, stranger, name="Foreign")
    res = client.patch(f"/commissions/records/{assigned.id}",
                       json={"setter_member_id": str(foreign_member.id)})
    assert res.status_code == 404
    res = client.post(f"/commissions/records/{assigned.id}/payments",
                      json={"amount_cents": 100}, headers=auth_headers(stranger))
    assert res.status_code == 404
    assert client.get("/commissions/ledger",
                      headers=auth_headers(stranger)).json()["rows"] == []
    res = client.patch(f"/commissions/members/{uuid.uuid4()}", json={"name": "x"})
    assert res.status_code == 404


def test_deal_with_another_accounts_lead_is_not_attributed(db_session, test_user, team):
    _, people = team
    stranger = _user(db_session, "s2@other.test")
    product = m.Product(user=stranger, name="P", description="d", type=m.ProductType.SKILL)
    db_session.add(product)
    db_session.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db_session.add(strategy)
    db_session.flush()
    foreign = m.Lead(strategy_id=strategy.id, source="manual", full_name="F", email="f@x.test")
    db_session.add(foreign)
    db_session.commit()
    _meeting(db_session, foreign, people["omar"], datetime(2026, 8, 1, tzinfo=timezone.utc))
    deal = _deal(db_session, test_user, foreign)
    svc.sync(db_session, test_user)
    assert _record(db_session, deal).closer_member_id is None


def test_reply_copilot_records_the_member_and_they_become_setter(
        client, db_session, test_user, team, fake_claude):
    from app.services import reply_copilot, system_settings  # noqa: PLC0415

    from .test_reply_copilot import _build  # noqa: PLC0415

    ws, people = team
    system_settings.set(db_session, "reply_copilot_enabled", True)
    world = _build(db_session, test_user, channel="linkedin")
    draft_id = reply_copilot.draft_for_reply(db_session, world["reply"])["draft_id"]
    res = client.post(f"/reply-copilot/drafts/{draft_id}/copy", json={},
                      headers=_as(people["ayesha"], ws))
    assert res.status_code == 200, res.text
    draft = db_session.get(m.ReplyDraft, uuid.UUID(draft_id))
    assert draft.decided_by_user_id == people["ayesha"].id

    deal = _deal(db_session, test_user, world["lead"])
    row = svc.ledger(db_session, test_user, today=TODAY)["rows"][0]
    assert _line(row, "setter")["member"]["name"] == "Ayesha Khan"
    assert _record(db_session, deal).setter_source in ("reply_sent", "reply_handled")
