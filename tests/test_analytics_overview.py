"""GET /analytics/overview -- every number against hand-counted, pinned rows.

An aggregation bug does not throw, it draws a plausible chart. So each series
is asserted against rows whose timestamps are pinned (M-69), the day
boundaries are checked in a zone that is NOT UTC, and a second account's rows
sit beside the first in every test that counts anything (R-C4).

Spec: docs/features/analytics-overview.md.
"""

from __future__ import annotations

import inspect
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import event as sa_event

from app.db import models as m
from app.main import app
from app.services import analytics_overview, daily_send_approval, send_holds, system_settings
from tests.conftest import auth_headers

# Wednesday 2026-12-02 18:00 UTC = 12:00 in America/Chicago (UTC-6, no DST).
NOW = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)
CHICAGO = "America/Chicago"


def _at(day: int, hour: int, minute: int = 0, month: int = 12) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=timezone.utc)


def _account(db, email: str, *, tz: str | None = None, plan=m.PlanTier.GROWTH) -> m.User:
    user = m.User(email=email, email_verified=True, plan=plan, timezone=tz)
    db.add(user)
    db.commit()
    return user


def _campaign(db, user: m.User, name: str, *, state: str = "active") -> m.Strategy:
    product = m.Product(user_id=user.id, name=name, description="synthetic",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS,
                          campaign_state=state)
    db.add(strategy)
    db.commit()
    return strategy


_serial = iter(range(1, 1_000_000))


def _lead(db, strategy, *, status=m.LeadStatus.VERIFIED, created=None) -> m.Lead:
    n = next(_serial)
    lead = m.Lead(strategy_id=strategy.id, source="manual", external_id=f"x{n}",
                  full_name=f"Synthetic Lead {n}", email=f"lead{n}@example.com",
                  status=status)
    if created is not None:
        lead.created_at = created
        lead.updated_at = created
    db.add(lead)
    db.flush()
    return lead


def _sequence(db, strategy, *, channel=m.ChannelType.EMAIL,
              status=m.SequenceStatus.ACTIVE) -> m.Sequence:
    seq = m.Sequence(strategy_id=strategy.id, channel=channel, name="Outreach",
                     status=status)
    db.add(seq)
    db.flush()
    return seq


def _enroll(db, seq, lead, *, created=None,
            status=m.EnrollmentStatus.ACTIVE) -> m.SequenceEnrollment:
    row = m.SequenceEnrollment(sequence_id=seq.id, lead_id=lead.id, status=status)
    if created is not None:
        row.created_at = created
        row.updated_at = created
    db.add(row)
    db.flush()
    return row


def _message(db, seq, lead, *, status=m.MessageStatus.SENT, sent_at=None,
             scheduled_at=None, error=None, channel=None, step_no=1) -> m.Message:
    msg = m.Message(sequence_id=seq.id, lead_id=lead.id, channel=channel or seq.channel,
                    step_no=step_no, template="brief", status=status, sent_at=sent_at,
                    scheduled_at=scheduled_at, error=error)
    db.add(msg)
    db.flush()
    return msg


def _outcome(db, lead, event, ts, *, channel="email") -> m.Outcome:
    row = m.Outcome(lead_id=lead.id, strategy_id=lead.strategy_id, event=event,
                    channel=channel, ts=ts)
    db.add(row)
    db.flush()
    return row


def _reply(db, lead, *, received_at, intent_label=None, classification=None,
           authenticity_kind=None) -> m.InboundReply:
    row = m.InboundReply(lead_id=lead.id, from_address="someone@example.com",
                         body="synthetic", received_at=received_at,
                         intent_label=intent_label, classification=classification,
                         authenticity_kind=authenticity_kind)
    db.add(row)
    db.flush()
    return row


def _day(body: dict, date: str) -> dict:
    return next(row for row in body["daily"] if row["date"] == date)


@pytest.fixture()
def chicago(db_session):
    return _account(db_session, "owner@leadpilot.dev", tz=CHICAGO)


@pytest.fixture()
def other(db_session):
    return _account(db_session, "other@leadpilot.dev", tz="UTC")


@pytest.fixture()
def seeded(db_session, chicago, other):
    """Two campaigns for `chicago`, one for `other`, with known counts.

    Campaign A (chicago):
      sent  email  Dec 2 05:30Z  -> Dec 1 local (23:30 CST)
      sent  email  Dec 2 06:30Z  -> Dec 2 local (00:30 CST)
      sent  email  Dec 2 17:00Z  -> Dec 2 local
      bounced email, sent_at Dec 1 20:00Z -> Dec 1 local (a bounce was sent)
      sent  whatsapp Dec 2 16:00Z -> Dec 2 local (sent yes, emails_sent no)
      sent  email  Oct 1          -> outside a 30-day window
      failed email (sent_at NULL) -> never counted as sent
      replied Dec 2 05:59Z -> Dec 1 local;  replied Dec 2 15:00Z -> Dec 2 local
      booked  Dec 2 15:30Z -> Dec 2 local
      opened  Dec 2 15:00Z -> not in any series
    Campaign B (chicago): sent email Nov 30 12:00Z -> Nov 30 local
    Campaign X (other):   sent email Dec 2 12:00Z, replied + booked Dec 2 12:00Z
    """
    db = db_session
    a = _campaign(db, chicago, "Campaign A")
    b = _campaign(db, chicago, "Campaign B")
    x = _campaign(db, other, "Campaign X")
    seq_a, seq_b, seq_x = _sequence(db, a), _sequence(db, b), _sequence(db, x)
    wa_a = _sequence(db, a, channel=m.ChannelType.WHATSAPP)

    la = [_lead(db, a, status=m.LeadStatus.CONTACTED, created=_at(1, 12)) for _ in range(3)]
    la.append(_lead(db, a, status=m.LeadStatus.REPLIED, created=_at(1, 12, month=9)))
    la.append(_lead(db, a, status=m.LeadStatus.DROPPED, created=_at(1, 12, month=9)))
    lb = [_lead(db, b, status=m.LeadStatus.VERIFIED, created=_at(30, 12, month=11))]
    lx = [_lead(db, x, status=m.LeadStatus.MEETING_BOOKED, created=_at(2, 12))]

    _enroll(db, seq_a, la[0], created=_at(1, 12))
    _enroll(db, seq_a, la[1], created=_at(2, 12))
    _enroll(db, seq_a, la[3], created=_at(1, 12, month=9))     # outside the window
    _enroll(db, seq_b, lb[0], created=_at(30, 12, month=11))
    _enroll(db, seq_x, lx[0], created=_at(2, 12))

    _message(db, seq_a, la[0], sent_at=_at(2, 5, 30))
    _message(db, seq_a, la[1], sent_at=_at(2, 6, 30))
    _message(db, seq_a, la[2], sent_at=_at(2, 17))
    _message(db, seq_a, la[3], status=m.MessageStatus.BOUNCED, sent_at=_at(1, 20))
    _message(db, wa_a, la[0], sent_at=_at(2, 16))
    _message(db, seq_a, la[3], sent_at=_at(1, 12, month=10), step_no=2)
    _message(db, seq_a, la[4], status=m.MessageStatus.FAILED, error="smtp said no")
    _message(db, seq_b, lb[0], sent_at=_at(30, 12, month=11))
    _message(db, seq_x, lx[0], sent_at=_at(2, 12))

    _outcome(db, la[0], m.OutcomeEvent.REPLIED, _at(2, 5, 59))
    _outcome(db, la[1], m.OutcomeEvent.REPLIED, _at(2, 15))
    _outcome(db, la[1], m.OutcomeEvent.BOOKED, _at(2, 15, 30))
    _outcome(db, la[2], m.OutcomeEvent.OPENED, _at(2, 15))
    _outcome(db, lx[0], m.OutcomeEvent.REPLIED, _at(2, 12))
    _outcome(db, lx[0], m.OutcomeEvent.BOOKED, _at(2, 12))
    db.commit()
    return {"a": a, "b": b, "x": x, "seq_a": seq_a, "seq_b": seq_b, "seq_x": seq_x,
            "la": la, "lb": lb, "lx": lx}


def _overview(db, user, **kwargs):
    kwargs.setdefault("days", 30)
    kwargs.setdefault("now", NOW)
    return analytics_overview.overview(db, user, **kwargs)


# --------------------------------------------------------------------------
# The window
# --------------------------------------------------------------------------


class TestWindow:
    def test_the_zone_is_the_accounts_and_is_named(self, db_session, chicago, seeded):
        window = _overview(db_session, chicago)["window"]
        assert window["timezone"] == CHICAGO
        assert window["timezone_source"] == "account"
        assert window["days"] == 30
        # 30 local days ending today (Dec 2 in Chicago): Nov 3 .. Dec 2.
        assert window["first_day"] == "2026-11-03"
        assert window["last_day"] == "2026-12-02"
        # Midnight Nov 3 in Chicago is 06:00 UTC (CST).
        assert window["start"] == "2026-11-03T06:00:00+00:00"

    def test_no_account_zone_falls_back_to_utc_and_says_so(self, db_session):
        user = _account(db_session, "nozone@leadpilot.dev")
        window = _overview(db_session, user)["window"]
        assert window["timezone"] == "UTC"
        assert window["timezone_source"] == "utc_fallback"

    def test_one_point_per_day_in_order(self, db_session, chicago, seeded):
        daily = _overview(db_session, chicago, days=7)["daily"]
        assert [row["date"] for row in daily] == [
            "2026-11-26", "2026-11-27", "2026-11-28", "2026-11-29",
            "2026-11-30", "2026-12-01", "2026-12-02"]

    def test_a_dst_change_inside_the_window_keeps_local_days(self, db_session):
        """Chicago left DST on 2026-11-01: that local day is 25 hours long.
        A send at 05:30Z on Nov 1 is 00:30 CDT on Nov 1; one at 05:30Z on
        Nov 2 is 23:30 CST on Nov 1. Both belong to Nov 1."""
        user = _account(db_session, "dst@leadpilot.dev", tz=CHICAGO)
        s = _campaign(db_session, user, "DST")
        seq, lead = _sequence(db_session, s), _lead(db_session, s)
        _message(db_session, seq, lead, sent_at=_at(1, 5, 30, month=11))
        _message(db_session, seq, lead, sent_at=_at(2, 5, 30, month=11), step_no=2)
        _message(db_session, seq, lead, sent_at=_at(2, 6, 30, month=11), step_no=3)
        db_session.commit()
        body = _overview(db_session, user, days=7, now=_at(3, 18, month=11))
        assert _day(body, "2026-11-01")["sent"] == 2
        assert _day(body, "2026-11-02")["sent"] == 1

    def test_the_plan_limits_the_window_and_the_response_says_so(self, db_session):
        """Free sells 30 days of analytics history (app/core/plans.py). Asking
        for 90 returns 30 and names both numbers -- never 90 days of axis
        with 60 of them silently empty."""
        user = _account(db_session, "free@leadpilot.dev", plan=m.PlanTier.FREE)
        window = _overview(db_session, user, days=90)["window"]
        assert window["requested_days"] == 90
        assert window["days"] == 30
        assert window["history_days_limit"] == 30
        assert len(_overview(db_session, user, days=90)["daily"]) == 30


# --------------------------------------------------------------------------
# The daily series and totals
# --------------------------------------------------------------------------


class TestDailySeries:
    def test_sent_is_bucketed_by_sent_at_in_the_account_zone(self, db_session, chicago, seeded):
        body = _overview(db_session, chicago)
        # Dec 1 local: 05:30Z send (23:30 CST) + the bounce at Dec 1 20:00Z.
        assert _day(body, "2026-12-01")["sent"] == 2
        # Dec 2 local: 06:30Z, 17:00Z and the WhatsApp at 16:00Z.
        assert _day(body, "2026-12-02")["sent"] == 3
        assert _day(body, "2026-11-30")["sent"] == 1          # campaign B

    def test_emails_sent_leaves_other_channels_out(self, db_session, chicago, seeded):
        body = _overview(db_session, chicago)
        assert _day(body, "2026-12-02")["emails_sent"] == 2
        assert _day(body, "2026-12-01")["emails_sent"] == 2

    def test_replies_and_bookings_use_the_outcome_timestamp(self, db_session, chicago, seeded):
        body = _overview(db_session, chicago)
        assert _day(body, "2026-12-01")["replied"] == 1       # 05:59Z = 23:59 CST Dec 1
        assert _day(body, "2026-12-02")["replied"] == 1
        assert _day(body, "2026-12-02")["booked"] == 1
        assert _day(body, "2026-12-01")["booked"] == 0

    def test_totals_are_the_sum_of_the_series(self, db_session, chicago, seeded):
        body = _overview(db_session, chicago)
        totals = body["totals"]
        assert totals["sent"] == 6           # the October send and the FAILED row are out
        assert totals["emails_sent"] == 5
        assert totals["replied"] == 2
        assert totals["booked"] == 1
        for key in ("sent", "emails_sent", "replied", "booked"):
            assert totals[key] == sum(row[key] for row in body["daily"])

    def test_a_row_outside_the_window_is_not_counted(self, db_session, chicago, seeded):
        body = _overview(db_session, chicago, days=1)       # Dec 2 local only
        assert body["totals"]["sent"] == 3
        assert body["totals"]["replied"] == 1
        assert [row["date"] for row in body["daily"]] == ["2026-12-02"]

    def test_the_strategy_filter_narrows_every_series(self, db_session, chicago, seeded):
        body = _overview(db_session, chicago, strategy_id=seeded["b"].id)
        assert body["strategy_id"] == str(seeded["b"].id)
        # "unsubscribed" joined the totals with the unsubscribed-status change
        # (tests/test_analytics_unsubscribed_metrics.py); the rest is unchanged.
        assert body["totals"] == {"sent": 1, "emails_sent": 1, "replied": 0, "booked": 0,
                                  "leads_added": 1, "enrolled": 1, "unsubscribed": 0}
        assert [c["strategy_id"] for c in body["campaigns"]["items"]] == [str(seeded["b"].id)]


# --------------------------------------------------------------------------
# Breakdowns
# --------------------------------------------------------------------------


class TestLeadStatuses:
    def test_counts_per_status_are_exact(self, db_session, chicago, seeded):
        statuses = _overview(db_session, chicago)["lead_statuses"]
        counts = {row["status"]: row["count"] for row in statuses["items"]}
        assert counts["contacted"] == 3
        assert counts["replied"] == 1
        assert counts["dropped"] == 1
        assert counts["verified"] == 1
        assert counts["meeting_booked"] == 0     # the other account's lead
        assert statuses["total"] == 6
        # Every status is listed, so the table alternative has no gaps.
        assert set(counts) == {s.value for s in m.LeadStatus}

    def test_the_total_matches_what_the_leads_list_reports(self, client, db_session,
                                                           test_user):
        """M-97: the Leads page reads `total` from GET /leads. Same rows, same
        number -- seeded past the list's default page of 50."""
        test_user.plan = m.PlanTier.GROWTH
        s = _campaign(db_session, test_user, "Many")
        for _ in range(73):
            _lead(db_session, s)
        db_session.commit()
        listed = client.get("/leads").json()["total"]
        shown = client.get("/analytics/overview").json()["lead_statuses"]["total"]
        assert listed == shown == 73


class TestMessageStates:
    def test_states_and_hold_reasons(self, db_session, chicago, other):
        db = db_session
        s = _campaign(db, chicago, "States")
        seq, lead = _sequence(db, s), _lead(db, s)
        sx = _campaign(db, other, "Other")
        _message(db, _sequence(db, sx), _lead(db, sx), status=m.MessageStatus.SCHEDULED,
                 scheduled_at=NOW)
        step = iter(range(1, 100))

        def add(status, error=None, n=1):
            for _ in range(n):
                _message(db, seq, lead, status=status, error=error, step_no=next(step),
                         sent_at=NOW if status is m.MessageStatus.SENT else None,
                         scheduled_at=NOW)

        add(m.MessageStatus.SCHEDULED, n=4)
        add(m.MessageStatus.SCHEDULED, send_holds.DAILY_APPROVAL_PREFIX + "waiting", n=3)
        add(m.MessageStatus.SCHEDULED, send_holds.NO_SENDER_REASON, n=2)
        add(m.MessageStatus.AWAITING_REVIEW, n=2)
        add(m.MessageStatus.FAILED, send_holds.BOUNCE_SHIELD_PREFIX + "no verdict", n=2)
        add(m.MessageStatus.FAILED, send_holds.PLAN_LIMIT_PREFIX + "over the plan")
        add(m.MessageStatus.FAILED, "smtp said no", n=5)
        add(m.MessageStatus.FAILED, None)
        add(m.MessageStatus.SENT, n=7)
        add(m.MessageStatus.CANCELLED)
        db.commit()

        states = _overview(db, chicago)["message_states"]
        by_key = {row["key"]: row for row in states["items"]}
        assert by_key["scheduled"]["count"] == 4
        assert by_key["held:daily_send_approval"]["count"] == 3
        assert by_key["held:daily_send_approval"]["label"] == "Held: Daily approval"
        assert by_key["deferred:no_sender"]["count"] == 2
        assert by_key["held:send_review"]["count"] == 2
        assert by_key["held:send_review"]["label"] == "Held: Send review"
        assert by_key["held:bounce_shield"]["count"] == 2
        assert by_key["held:bounce_shield"]["label"] == "Held: Bounce Shield"
        assert by_key["held:plan_limit"]["count"] == 1
        assert by_key["failed"]["count"] == 6        # a hold is not a failure
        assert by_key["sent"]["count"] == 7
        assert by_key["cancelled"]["count"] == 1
        assert states["total"] == 4 + 3 + 2 + 2 + 2 + 1 + 6 + 7 + 1
        assert states["total"] == sum(row["count"] for row in states["items"])

    def test_hold_labels_are_send_holds_own(self):
        """The labels come from app/services/send_holds.py (hold_of), so this
        screen and the conversation's "On hold" badge cannot name one hold
        two ways."""
        for prefix in (*send_holds.HOLD_PREFIXES, send_holds.DAILY_APPROVAL_PREFIX):
            status = (m.MessageStatus.SCHEDULED if prefix == send_holds.DAILY_APPROVAL_PREFIX
                      else m.MessageStatus.FAILED)
            hold = send_holds.hold_of(status, prefix + "x")
            key, label = analytics_overview.message_state(status, prefix)
            assert key == f"held:{hold['kind']}"
            assert label == f"Held: {hold['label']}"


class TestCampaignTotals:
    def test_each_campaign_row_is_exact(self, db_session, chicago, seeded):
        campaigns = _overview(db_session, chicago)["campaigns"]
        assert campaigns["total"] == 2
        rows = {row["name"]: row for row in campaigns["items"]}
        assert set(rows) == {"Campaign A", "Campaign B"}        # never Campaign X
        a = rows["Campaign A"]
        assert a["leads_total"] == 5
        assert a["leads_added"] == 3         # two were created in September
        assert a["enrolled"] == 2            # one enrollment is from September
        assert a["sent"] == 5
        assert a["replied"] == 2
        assert a["booked"] == 1
        assert a["campaign_state"] == "active"
        b = rows["Campaign B"]
        assert (b["leads_total"], b["leads_added"], b["enrolled"], b["sent"],
                b["replied"], b["booked"]) == (1, 1, 1, 1, 0, 0)

    def test_campaign_rows_sum_to_the_totals(self, db_session, chicago, seeded):
        body = _overview(db_session, chicago)
        for key in ("sent", "replied", "booked", "leads_added", "enrolled"):
            assert sum(row[key] for row in body["campaigns"]["items"]) == body["totals"][key]

    def test_the_list_is_capped_and_reports_how_many_there_are(self, db_session):
        """M-97: a capped list must say it is capped. The totals are computed
        over every campaign, not over the listed ones."""
        user = _account(db_session, "many@leadpilot.dev")
        cap = analytics_overview.CAMPAIGN_LIMIT
        for i in range(cap + 3):
            s = _campaign(db_session, user, f"C{i}")
            _message(db_session, _sequence(db_session, s), _lead(db_session, s),
                     sent_at=_at(2, 12))
        db_session.commit()
        body = _overview(db_session, user)
        assert len(body["campaigns"]["items"]) == cap
        assert body["campaigns"]["total"] == cap + 3
        assert body["campaigns"]["limit"] == cap
        assert body["totals"]["sent"] == cap + 3


class TestReplyOutcomes:
    def test_breakdown_over_human_replies_in_the_window(self, db_session, chicago, other,
                                                        seeded):
        db = db_session
        la, lx = seeded["la"], seeded["lx"]
        _reply(db, la[0], received_at=_at(2, 15), intent_label="interested")
        _reply(db, la[1], received_at=_at(2, 15), intent_label="interested")
        _reply(db, la[1], received_at=_at(1, 15), intent_label="objection")
        _reply(db, la[2], received_at=_at(1, 15))                       # not classified
        _reply(db, la[2], received_at=_at(1, 15), classification="out_of_office",
               intent_label="neutral")                                  # a machine
        _reply(db, la[3], received_at=_at(1, 15), authenticity_kind="bot")
        _reply(db, la[3], received_at=_at(1, 15, month=9), intent_label="interested")
        _reply(db, lx[0], received_at=_at(2, 15), intent_label="not_now")
        db.commit()

        outcomes = _overview(db, chicago)["reply_outcomes"]
        counts = {row["label"]: row["count"] for row in outcomes["items"]}
        assert counts == {"interested": 2, "neutral": 0, "objection": 1, "not_now": 0,
                          "unsubscribe": 0}
        assert outcomes["human_replies"] == 4
        assert outcomes["classified"] == 3
        assert outcomes["unclassified"] == 1
        assert outcomes["machine_replies"] == 2

    def test_same_definition_as_the_reply_quality_panel(self, db_session, chicago, seeded):
        """The Analytics page already shows reply_intent.strategy_metrics for
        one strategy. Over a window that holds every reply, both must agree."""
        from app.services import reply_intent

        la = seeded["la"]
        _reply(db_session, la[0], received_at=_at(2, 15), intent_label="interested")
        _reply(db_session, la[1], received_at=_at(2, 15), classification="bounce")
        _reply(db_session, la[2], received_at=_at(2, 15), authenticity_kind="auto_responder")
        _reply(db_session, la[2], received_at=_at(2, 16))
        db_session.commit()
        panel = reply_intent.strategy_metrics(db_session, seeded["a"].id)
        mine = _overview(db_session, chicago, strategy_id=seeded["a"].id)["reply_outcomes"]
        assert mine["human_replies"] == panel["human_replies"]
        assert mine["classified"] == panel["classified"]
        assert mine["unclassified"] == panel["unclassified"]
        assert {r["label"]: r["count"] for r in mine["items"]} == panel["breakdown"]


# --------------------------------------------------------------------------
# Nothing there, tenancy, bounds, cost
# --------------------------------------------------------------------------


class TestEmptyAccount:
    def test_an_account_with_nothing_returns_zeros_and_empties(self, db_session):
        user = _account(db_session, "empty@leadpilot.dev")
        body = _overview(db_session, user)
        # "unsubscribed" joined the totals with the unsubscribed-status change
        # (tests/test_analytics_unsubscribed_metrics.py); the rest is unchanged.
        assert body["totals"] == {"sent": 0, "emails_sent": 0, "replied": 0, "booked": 0,
                                  "leads_added": 0, "enrolled": 0, "unsubscribed": 0}
        assert len(body["daily"]) == 30
        assert all(row["sent"] == row["replied"] == row["booked"] == 0
                   for row in body["daily"])
        assert body["lead_statuses"]["total"] == 0
        assert body["message_states"] == {"total": 0, "items": []}
        assert body["campaigns"]["items"] == []
        assert body["campaigns"]["total"] == 0
        assert body["reply_outcomes"]["human_replies"] == 0

    def test_the_route_answers_200_for_an_empty_account(self, client):
        response = client.get("/analytics/overview")
        assert response.status_code == 200
        assert response.json()["totals"]["sent"] == 0


class TestTenancy:
    def test_another_accounts_rows_are_in_no_number(self, db_session, chicago, other, seeded):
        mine = _overview(db_session, chicago)
        theirs = _overview(db_session, other)
        assert theirs["totals"]["sent"] == 1
        assert theirs["totals"]["replied"] == 1
        assert theirs["totals"]["booked"] == 1
        assert [c["name"] for c in theirs["campaigns"]["items"]] == ["Campaign X"]
        assert theirs["lead_statuses"]["total"] == 1
        assert mine["totals"]["sent"] == 6           # unchanged by X's send

    def test_another_accounts_strategy_id_is_404(self, client, db_session, other, seeded):
        response = client.get("/analytics/overview",
                              params={"strategy_id": str(seeded["x"].id)})
        assert response.status_code == 404
        # ... and reads exactly like an id that does not exist.
        missing = client.get("/analytics/overview",
                             params={"strategy_id": str(uuid.uuid4())})
        assert missing.status_code == 404
        assert missing.json() == response.json()

    def test_the_route_is_scoped_to_the_signed_in_account(self, client, db_session, other,
                                                          seeded, monkeypatch):
        monkeypatch.setattr(analytics_overview, "_now", lambda: NOW)
        as_other = client.get("/analytics/overview", headers=auth_headers(other)).json()
        assert [c["name"] for c in as_other["campaigns"]["items"]] == ["Campaign X"]
        as_test_user = client.get("/analytics/overview").json()
        assert as_test_user["campaigns"]["items"] == []

    def test_no_session_is_401(self, anon_client):
        assert anon_client.get("/analytics/overview").status_code == 401


class TestBounds:
    @pytest.mark.parametrize("days", [0, -1, 366, 100000])
    def test_days_out_of_bounds_is_422(self, client, days):
        assert client.get("/analytics/overview", params={"days": days}).status_code == 422

    @pytest.mark.parametrize("days", [1, 7, 30, 90, 365])
    def test_days_in_bounds_is_200(self, client, days):
        assert client.get("/analytics/overview", params={"days": days}).status_code == 200

    def test_a_malformed_strategy_id_is_422(self, client):
        response = client.get("/analytics/overview", params={"strategy_id": "not-a-uuid"})
        assert response.status_code == 422


def _statements(db, fn) -> int:
    seen = {"n": 0}

    def _count(*_a, **_k):
        seen["n"] += 1

    bind = db.get_bind()
    sa_event.listen(bind, "before_cursor_execute", _count)
    try:
        fn()
    finally:
        sa_event.remove(bind, "before_cursor_execute", _count)
    return seen["n"]


class TestCost:
    @pytest.mark.parametrize("approval", [False, True])
    def test_the_statement_count_does_not_grow_with_the_data(self, db_session, approval):
        user = _account(db_session, "cost@leadpilot.dev", tz=CHICAGO)
        system_settings.set(db_session, daily_send_approval.FLAG, approval)
        s = _campaign(db_session, user, "First")
        _message(db_session, _sequence(db_session, s), _lead(db_session, s), sent_at=_at(2, 12))
        db_session.commit()
        small = _statements(db_session, lambda: _overview(db_session, user, days=90))

        for i in range(8):
            extra = _campaign(db_session, user, f"More {i}")
            seq = _sequence(db_session, extra)
            for j in range(25):
                lead = _lead(db_session, extra)
                _enroll(db_session, seq, lead, created=_at(1, 12))
                _message(db_session, seq, lead, sent_at=_at(1, 12) + timedelta(hours=j))
                _outcome(db_session, lead, m.OutcomeEvent.REPLIED, _at(2, 12))
                _reply(db_session, lead, received_at=_at(2, 12), intent_label="neutral")
        db_session.commit()
        large = _statements(db_session, lambda: _overview(db_session, user, days=90))

        assert large == small, (
            f"{small} statements for 1 campaign, {large} for 9: an aggregate has "
            "become a per-row or per-campaign loop")
        assert large <= analytics_overview.OVERVIEW_STATEMENT_CEILING


class TestRoute:
    def _route(self, path: str) -> APIRoute:
        return next(r for r in app.routes
                    if isinstance(r, APIRoute) and r.path == path and "GET" in r.methods)

    @pytest.mark.parametrize("path", ["/analytics/overview", "/analytics/sending-now"])
    def test_the_rate_limit_is_the_handlers_first_statement(self, path):
        """Same two checks tests/test_rate_limit_ordering.py makes for the
        routes on its list: no route-level limiter, and the limit is consumed
        before any lookup."""
        route = self._route(path)
        names = " ".join(getattr(d.call, "__qualname__", "") or getattr(d.call, "__name__", "")
                         for d in route.dependant.dependencies)
        assert "rate_limit" not in names.lower()
        lines = [ln.strip() for ln in inspect.getsource(route.endpoint).splitlines()
                 if ln.strip() and not ln.strip().startswith("#")]
        doc_end = next(i for i, ln in enumerate(lines) if ln.endswith('"""') and i > 0)
        first = next(ln for ln in lines[doc_end + 1:] if not ln.startswith(("@", "def ", ")")))
        assert "enforce_rate_limit(" in first

    def test_the_limit_refuses_with_429(self, client, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "RATE_LIMIT_GET", 2)
        codes = [client.get("/analytics/overview").status_code for _ in range(3)]
        assert codes == [200, 200, 429]

    def test_a_422_costs_no_slot(self, client, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "RATE_LIMIT_GET", 1)
        assert client.get("/analytics/overview", params={"days": 0}).status_code == 422
        assert client.get("/analytics/overview").status_code == 200


class TestWorkspaceContext:
    """In a workspace the principal is the workspace OWNER (X-Workspace-Id),
    exactly as for the strategy and lead routes next door."""

    @pytest.fixture()
    def member(self, db_session, test_user):
        from app.services import workspaces

        ws = workspaces.personal_workspace(db_session, test_user)
        user = _account(db_session, "viewer@leadpilot.dev")
        db_session.add(m.WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="viewer"))
        db_session.commit()
        return ws, user

    @pytest.mark.parametrize("path,names", [
        ("/analytics/overview", lambda body: [c["name"] for c in body["campaigns"]["items"]]),
        ("/analytics/sending-now", lambda body: [c["name"] for c in body["campaigns"]]),
    ])
    def test_a_member_reads_the_owners_campaigns(self, client, db_session, test_user, member,
                                                 path, names):
        ws, user = member
        _campaign(db_session, test_user, "Owner campaign")
        in_workspace = {**auth_headers(user), "X-Workspace-Id": str(ws.id)}
        assert names(client.get(path, headers=in_workspace).json()) == ["Owner campaign"]
        # Outside the workspace the same person sees only their own (nothing).
        assert names(client.get(path, headers=auth_headers(user)).json()) == []

    def test_a_member_cannot_name_a_strategy_outside_the_workspace(self, client, db_session,
                                                                   member, other):
        ws, user = member
        foreign = _campaign(db_session, other, "Foreign")
        in_workspace = {**auth_headers(user), "X-Workspace-Id": str(ws.id)}
        response = client.get("/analytics/overview", headers=in_workspace,
                              params={"strategy_id": str(foreign.id)})
        assert response.status_code == 404
