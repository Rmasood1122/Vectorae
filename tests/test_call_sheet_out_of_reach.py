"""A strategy whose stored criteria name no industry and no keyword cannot
reach the bar (docs/features/daily-call-sheet.md, "A strategy that cannot reach
the bar"). Found 2026-12-07: the best such a lead can score is 66 against a
bar of 77, so that strategy's sheet stayed empty and nothing said why.

The score is not changed (a product decision). The sheet now SAYS it.
Offline; names and numbers are made up (R-S5).
"""
from __future__ import annotations

import pytest
import structlog

from app.config import settings
from app.services import call_score, call_sheet
from tests.test_call_sheet_delivery import DAY1
from tests.test_call_sheet_selection import make_lead

NO_CRITERIA = {"icp": {"job_titles": ["Owner"], "locations": ["Texas"]}, "tactics": {}}


@pytest.fixture()
def strategy(verified_strategy):
    return verified_strategy


@pytest.fixture()
def switched_on(monkeypatch, test_user):
    monkeypatch.setattr(settings, "call_sheet_enabled", True)
    monkeypatch.setattr(settings, "call_sheet_recipients", "caller1@example.com")
    monkeypatch.setattr(settings, "call_sheet_owner_email", test_user.email)
    monkeypatch.setattr(settings, "call_sheet_states_cleared", "tx")
    monkeypatch.setattr(settings, "call_sheet_score_threshold", 77)
    return monkeypatch


def test_the_most_a_lead_can_score_with_nothing_to_compare():
    assert call_score.BEST_WITHOUT_INDUSTRY == 66


def test_the_mail_and_a_log_line_say_a_strategy_cannot_reach_the_bar(
        db_session, strategy, switched_on, test_user):
    strategy.pattern_inputs_json = NO_CRITERIA
    make_lead(db_session, strategy, score=100)          # an owner, a Texas number
    sent = []

    with structlog.testing.capture_logs() as logs:
        result = call_sheet.send_daily(
            db_session, DAY1, send=lambda **mail: sent.append(mail) or "sent")

    assert result["leads_new"] == 0 and result["strategies_out_of_reach"] == 1
    assert ("1 strategy with leads waiting names no industry and no keyword in its search "
            "criteria. A lead of such a strategy scores 66 at most, so none can reach "
            "77.") in sent[0]["text"]
    (line,) = [log for log in logs if log["event"] == "call_sheet_strategies_out_of_reach"]
    assert (line["count"], line["best"], line["threshold"]) == (1, 66, 77)
    assert line["log_level"] == "warning"


def test_nothing_is_said_when_the_bar_is_within_reach(db_session, strategy, switched_on):
    strategy.pattern_inputs_json = NO_CRITERIA
    switched_on.setattr(settings, "call_sheet_score_threshold", 66)
    make_lead(db_session, strategy, score=100)
    sent = []

    result = call_sheet.send_daily(
        db_session, DAY1, send=lambda **mail: sent.append(mail) or "sent")

    assert result["leads_new"] == 1 and result["strategies_out_of_reach"] == 0
    assert "names no industry" not in sent[0]["text"]


def test_a_strategy_that_names_an_industry_is_not_counted(db_session, strategy, switched_on):
    make_lead(db_session, strategy, score=52)            # under the bar, criteria present
    sent = []

    result = call_sheet.send_daily(
        db_session, DAY1, send=lambda **mail: sent.append(mail) or "sent")

    assert result["strategies_out_of_reach"] == 0
    assert "names no industry" not in sent[0]["text"]


def test_a_strategy_with_no_lead_waiting_is_not_counted(db_session, strategy, switched_on):
    strategy.pattern_inputs_json = NO_CRITERIA
    db_session.commit()

    result = call_sheet.send_daily(db_session, DAY1, send=lambda **mail: "sent")

    assert result["strategies_out_of_reach"] == 0
