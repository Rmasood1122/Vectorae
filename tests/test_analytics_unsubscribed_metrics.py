"""Unsubscribes, the UNSUBSCRIBED lead status and the nine extra metrics.

Every number is asserted against hand-counted rows with pinned timestamps (M-69),
and a second account's rows sit beside the first in every count that matters
(R-C4): an unscoped query would return one more than the right answer.

Spec: docs/features/analytics-unsubscribed-and-metrics.md.
"""

from __future__ import annotations

from app.db import models as m
from app.services import analytics_overview, lead_status, sequence_completion, sequence_engine
from tests.test_analytics_overview import (
    NOW,
    _account,
    _at,
    _campaign,
    _lead,
    _message,
    _outcome,
    _overview,
    _sequence,
)


def _window_metrics(db, user):
    return _overview(db, user)["metrics"]


class TestUnsubscribedCount:
    def test_counts_unsubscribes_in_the_window_for_this_account_only(self, db_session):
        mine = _account(db_session, "mine@example.com")
        other = _account(db_session, "other@example.com")
        strategy = _campaign(db_session, mine, "Mine")
        other_strategy = _campaign(db_session, other, "Other")

        lead_a = _lead(db_session, strategy)
        lead_b = _lead(db_session, strategy)
        _outcome(db_session, lead_a, m.OutcomeEvent.UNSUBSCRIBED, _at(2, 10))
        _outcome(db_session, lead_b, m.OutcomeEvent.UNSUBSCRIBED, _at(1, 9))
        # Before the 30-day window: not counted.
        _outcome(db_session, lead_a, m.OutcomeEvent.UNSUBSCRIBED,
                 _at(1, 9, month=10))
        # Another account's unsubscribe: never counted for mine.
        other_lead = _lead(db_session, other_strategy)
        _outcome(db_session, other_lead, m.OutcomeEvent.UNSUBSCRIBED, _at(2, 11))

        assert _overview(db_session, mine)["totals"]["unsubscribed"] == 2
        assert _overview(db_session, other)["totals"]["unsubscribed"] == 1

    def test_a_strategy_filter_narrows_the_count(self, db_session):
        user = _account(db_session, "filter@example.com")
        first = _campaign(db_session, user, "First")
        second = _campaign(db_session, user, "Second")
        _outcome(db_session, _lead(db_session, first),
                 m.OutcomeEvent.UNSUBSCRIBED, _at(2, 10))
        _outcome(db_session, _lead(db_session, second),
                 m.OutcomeEvent.UNSUBSCRIBED, _at(2, 10))

        narrowed = _overview(db_session, user, strategy_id=first.id)
        assert narrowed["totals"]["unsubscribed"] == 1


class TestDeliveryAndEngagementMetrics:
    def test_rates_are_over_messages_sent_in_the_window(self, db_session):
        user = _account(db_session, "rates@example.com")
        strategy = _campaign(db_session, user, "Rates")
        seq = _sequence(db_session, strategy)
        lead = _lead(db_session, strategy)
        for _ in range(3):
            _message(db_session, seq, lead, status=m.MessageStatus.SENT,
                     sent_at=_at(2, 9))
        _message(db_session, seq, lead, status=m.MessageStatus.BOUNCED,
                 sent_at=_at(2, 9))
        _message(db_session, seq, lead, status=m.MessageStatus.REJECTED_DOWNSTREAM,
                 sent_at=_at(2, 9))
        _outcome(db_session, lead, m.OutcomeEvent.UNSUBSCRIBED, _at(2, 12))
        _outcome(db_session, lead, m.OutcomeEvent.CLICKED, _at(2, 12))
        _outcome(db_session, _lead(db_session, strategy),
                 m.OutcomeEvent.CLICKED, _at(2, 13))

        metrics = _window_metrics(db_session, user)
        # Sent counts the three SENT and the one BOUNCED (both are dispatched).
        assert _overview(db_session, user)["totals"]["sent"] == 4
        assert metrics["bounced"] == 1
        assert metrics["bounce_rate"] == 0.25
        assert metrics["delivery_rejected"] == 1
        assert metrics["unsubscribe_rate"] == 0.25
        assert metrics["clicked"] == 2
        assert metrics["click_rate"] == 0.5

    def test_rates_are_none_when_nothing_was_sent(self, db_session):
        user = _account(db_session, "empty@example.com")
        _campaign(db_session, user, "Empty")

        metrics = _window_metrics(db_session, user)
        assert metrics["unsubscribe_rate"] is None
        assert metrics["bounce_rate"] is None
        assert metrics["click_rate"] is None
        assert metrics["bounced"] == 0

    def test_stock_counts_read_the_state_right_now(self, db_session):
        user = _account(db_session, "stock@example.com")
        strategy = _campaign(db_session, user, "Stock")
        seq = _sequence(db_session, strategy)
        lead = _lead(db_session, strategy)
        # Scheduled before "now" and never sent: overdue.
        _message(db_session, seq, lead, status=m.MessageStatus.SCHEDULED,
                 scheduled_at=_at(1, 8))
        # Scheduled after "now": not overdue.
        _message(db_session, seq, lead, status=m.MessageStatus.SCHEDULED,
                 scheduled_at=NOW.replace(hour=23))
        _message(db_session, seq, lead, status=m.MessageStatus.AWAITING_REVIEW)
        _lead(db_session, strategy, status=m.LeadStatus.DROPPED)

        metrics = _window_metrics(db_session, user)
        assert metrics["overdue_scheduled"] == 1
        assert metrics["awaiting_review"] == 1
        assert metrics["dropped_leads"] == 1

    def test_stock_counts_do_not_read_another_account(self, db_session):
        user = _account(db_session, "tenant-a@example.com")
        other = _account(db_session, "tenant-b@example.com")
        other_strategy = _campaign(db_session, other, "Their campaign")
        other_seq = _sequence(db_session, other_strategy)
        other_lead = _lead(db_session, other_strategy)
        _message(db_session, other_seq, other_lead,
                 status=m.MessageStatus.AWAITING_REVIEW)
        _lead(db_session, other_strategy, status=m.LeadStatus.DROPPED)

        metrics = _window_metrics(db_session, user)
        assert metrics["awaiting_review"] == 0
        assert metrics["dropped_leads"] == 0

    def test_the_nine_metrics_are_all_present(self, db_session):
        user = _account(db_session, "nine@example.com")
        _campaign(db_session, user, "Nine")
        assert set(_window_metrics(db_session, user)) == {
            "unsubscribe_rate", "bounced", "bounce_rate", "delivery_rejected",
            "clicked", "click_rate", "overdue_scheduled", "awaiting_review",
            "dropped_leads",
        }


class TestUnsubscribedLeadStatus:
    def test_a_live_lead_can_become_unsubscribed(self):
        for live in (m.LeadStatus.SOURCED, m.LeadStatus.VERIFIED,
                     m.LeadStatus.FLAGGED, m.LeadStatus.CONTACTED,
                     m.LeadStatus.REPLIED):
            assert m.LeadStatus.UNSUBSCRIBED in lead_status.ALLOWED_TRANSITIONS[live], live

    def test_unsubscribed_is_final(self):
        assert lead_status.ALLOWED_TRANSITIONS[m.LeadStatus.UNSUBSCRIBED] == set()

    def test_unsubscribed_stops_every_sequence_like_a_removed_lead(self):
        assert m.LeadStatus.UNSUBSCRIBED in sequence_engine.STOPPING_STATUSES
        # It is a stop, not a close: the CRM terminal set is unchanged.
        assert m.LeadStatus.UNSUBSCRIBED not in sequence_engine.CLOSED_STATUSES

    def test_its_stop_reason_is_categorised_as_unsubscribed(self):
        reason = sequence_engine.status_stop_reason(m.LeadStatus.UNSUBSCRIBED)
        assert sequence_completion.categorize(reason) == sequence_completion.UNSUBSCRIBED


def test_overview_module_exposes_the_metric_helper():
    assert callable(analytics_overview._metrics)
