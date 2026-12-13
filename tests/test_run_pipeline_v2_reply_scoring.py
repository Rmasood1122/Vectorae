"""Run Pipeline v2 wiring, point 3: a new Reply Copilot draft is signed and
scored before a person sees it (app/workers/reply_tasks.py score_new_draft;
docs/features/run-pipeline-v2-reply-scoring.md).

OFF IS UNCHANGED: with `reply_draft_scoring_enabled` at its default the reply
task enters no scoring code, stores the draft exactly as Reply Copilot wrote
it and returns the dict it returned before -- no `copilot_score`.

ON: the draft is signed, then scored, metered against its owner. A pass
leaves it PENDING for a person: nothing is approved, queued or sent. An
opt-out goes to the existing unsubscribe path and the draft is discarded.
A failure never fails the reply task.

Offline: FakeClaude (M-26), synthetic people (R-S5), logs read from caplog
AND structlog (M-108).
"""

from __future__ import annotations

import logging

import pytest
import structlog
from sqlalchemy import func, select

from app.db import models as m
from app.services import reply_copilot, reply_draft_score, system_settings
from app.workers import reply_tasks
from tests.test_reply_copilot import _build, _row

SENDER = "Dana Whitfield"
BASE_KEYS = {"status", "category", "intent", "reengagement_plan_id"}
OPT_OUT_BODY = "How does it work? Actually, never mind - please lose my number."


@pytest.fixture(autouse=True)
def sends(monkeypatch):
    queued: list[str] = []
    monkeypatch.setattr(reply_tasks, "enqueue_send",
                        lambda message_id: queued.append(str(message_id)) or True)
    return queued


@pytest.fixture()
def owner(db_session, test_user):
    test_user.full_name = SENDER
    db_session.commit()
    return test_user


@pytest.fixture()
def world(db_session, owner):
    return _build(db_session, owner, email="sara@acme.example.com")


@pytest.fixture()
def copilot_on(db_session):
    system_settings.set(db_session, "reply_copilot_enabled", True)
    db_session.commit()


@pytest.fixture()
def scoring_on(db_session, copilot_on):
    system_settings.set(db_session, reply_draft_score.SETTING, True)
    db_session.commit()


class Scorer:
    """Answers the naturalness call; every other model call goes to
    FakeClaude as before."""

    def __init__(self, fake, response):
        self.calls: list[str] = []
        self.response = response
        self._real = fake.complete_json
        fake.complete_json = self

    def __call__(self, system, prompt, **kwargs):
        if "reply naturalness scorer" not in system:
            return self._real(system, prompt, **kwargs)
        self.calls.append(prompt)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


ANSWER = ("Hi Sara,\n\nGood question. It works like this: you book an inspection slot "
          "online, we confirm it the same day and send the report after the visit. "
          "If it helps I can walk you through it on a short call.")


@pytest.fixture(autouse=True)
def _a_draft_that_answers(fake_claude):
    """What the drafter returns: an answer to "how does this actually work?"."""
    fake_claude.reply_copilot_response = {"body": ANSWER, "meeting_time_request": False}


@pytest.fixture()
def scorer(fake_claude):
    return Scorer(fake_claude, {"score": 88, "reasons": ["answers the question directly"]})


def _messages(db) -> int:
    return db.execute(select(func.count(m.Message.id))).scalar_one()


def _run(db, world, **kw):
    return reply_tasks.process_inbound_reply_impl(db, world["reply"].id, **kw)


# --------------------------------------------------------------------------
# Off is unchanged
# --------------------------------------------------------------------------


class V2Entered(AssertionError):
    """Scoring code ran while the switch was off."""


@pytest.fixture()
def tripwires(monkeypatch) -> list[str]:
    entered: list[str] = []
    for name in ("score", "with_signature", "hand_to_unsubscribe", "is_opt_out"):
        def trip(*_a, _n=name, **_k):
            entered.append(_n)
            raise V2Entered(_n)
        monkeypatch.setattr(reply_draft_score, name, trip)
    return entered


class TestOffIsUnchanged:
    def test_the_switch_is_off_by_default(self, db_session):
        assert system_settings.DEFAULTS[reply_draft_score.SETTING][0] is False
        assert reply_draft_score.enabled(db_session) is False

    def test_with_reply_copilot_off_the_switch_is_not_even_read(
            self, db_session, world, fake_claude, tripwires, monkeypatch):
        system_settings.set(db_session, reply_draft_score.SETTING, True)
        db_session.commit()

        def trip(_session):
            raise V2Entered("enabled")

        monkeypatch.setattr(reply_draft_score, "enabled", trip)
        result = _run(db_session, world)
        assert set(result) == BASE_KEYS
        assert tripwires == []
        assert db_session.query(m.ReplyDraft).count() == 0

    def test_the_draft_and_the_result_are_what_reply_copilot_alone_produces(
            self, db_session, world, fake_claude, copilot_on, tripwires, sends):
        scorer = Scorer(fake_claude, {"score": 100, "reasons": []})
        before = _messages(db_session)
        result = _run(db_session, world)
        assert set(result) == BASE_KEYS | {"copilot"}
        assert result["copilot"]["status"] == "drafted" and result["status"] == "classified"
        assert tripwires == [] and scorer.calls == []
        draft = _row(db_session, world["reply"])
        assert draft.status == "pending"
        assert SENDER not in draft.draft_body, "unsigned, as Reply Copilot wrote it"
        assert _messages(db_session) == before and sends == []

    @pytest.mark.parametrize("junk", [{"v": "true"}, {"v": 1}, {"v": None}, "true", 1])
    def test_only_a_stored_true_is_on(self, db_session, world, fake_claude, copilot_on,
                                      tripwires, junk):
        """Only a stored boolean true is on (M-82); a malformed row is off."""
        db_session.merge(m.SystemSetting(key=reply_draft_score.SETTING, value_json=junk))
        db_session.commit()
        assert "copilot_score" not in _run(db_session, world)
        assert tripwires == []


# --------------------------------------------------------------------------
# On
# --------------------------------------------------------------------------


class TestScoring:
    def test_the_draft_is_signed_and_then_scored(self, db_session, world, scoring_on,
                                                 scorer):
        result = _run(db_session, world)
        verdict = result["copilot_score"]
        assert verdict["status"] == "scored" and verdict["signed"] is True
        draft = _row(db_session, world["reply"])
        assert draft.draft_body.rstrip().endswith(SENDER)
        assert len(scorer.calls) == 1
        assert SENDER in scorer.calls[0], "what is scored is the signed text"
        assert set(result) == BASE_KEYS | {"copilot", "copilot_score"}
        assert result["status"] == "classified", "the rest of the task is untouched"

    def test_a_pass_goes_to_a_person_and_nothing_is_approved_or_sent(
            self, db_session, world, scoring_on, scorer, sends):
        before = _messages(db_session)
        verdict = _run(db_session, world)["copilot_score"]
        assert verdict["outcome"] == reply_draft_score.PASSED
        assert verdict["next_step"] == reply_draft_score.NEXT_REVIEW_QUEUE
        assert verdict["draft"] == "pending" and verdict["unsubscribed"] is False
        draft = _row(db_session, world["reply"])
        assert draft.status == reply_copilot.PENDING
        assert draft.decided_at is None and draft.message_id is None
        assert _messages(db_session) == before and sends == []
        assert db_session.query(m.SuppressionEntry).count() == 0

    def test_a_low_score_fails_and_the_draft_still_waits_for_a_person(
            self, db_session, world, scoring_on, fake_claude, sends):
        Scorer(fake_claude, {"score": 31, "reasons": ["reads like a template"]})
        verdict = _run(db_session, world)["copilot_score"]
        assert verdict["outcome"] == reply_draft_score.FAILED
        assert reply_draft_score.PROBLEM_LOW_NATURALNESS in verdict["problems"]
        assert _row(db_session, world["reply"]).status == reply_copilot.PENDING
        assert sends == []

    def test_a_scorer_that_is_down_holds_the_draft_for_a_person(
            self, db_session, world, scoring_on, fake_claude, sends):
        Scorer(fake_claude, RuntimeError("synthetic model outage"))
        result = _run(db_session, world)
        assert result["copilot_score"]["outcome"] == reply_draft_score.NOT_SCORED
        assert result["copilot_score"]["next_step"] == reply_draft_score.NEXT_HOLD_FOR_PERSON
        assert _row(db_session, world["reply"]).status == reply_copilot.PENDING
        assert result["status"] == "classified" and sends == []

    def test_the_scoring_call_is_metered_against_the_drafts_owner(
            self, db_session, world, scoring_on, scorer, owner, monkeypatch):
        seen = {}
        real = reply_draft_score.score

        def spy(**kw):
            seen.update(kw)
            return real(**kw)

        monkeypatch.setattr(reply_draft_score, "score", spy)
        _run(db_session, world)
        assert seen["owner_user_id"] == owner.id and seen["session"] is db_session
        assert seen["classification"] == "interested"
        assert seen["sender"].name == SENDER

    def test_a_redelivery_does_not_score_or_sign_again(self, db_session, world, scoring_on,
                                                       scorer):
        _run(db_session, world)
        body = _row(db_session, world["reply"]).draft_body
        again = _run(db_session, world, force=True)
        assert again["copilot"]["status"] == "exists" and "copilot_score" not in again
        assert len(scorer.calls) == 1
        assert _row(db_session, world["reply"]).draft_body == body

    def test_a_draft_already_decided_is_not_rewritten_and_not_put_to_the_model(
            self, db_session, world, scoring_on, scorer, monkeypatch):
        real = reply_copilot.draft_for_reply

        def decided(session, reply):
            out = real(session, reply)
            row = _row(session, reply)
            row.status = "approved"
            session.commit()
            return out

        monkeypatch.setattr(reply_copilot, "draft_for_reply", decided)
        verdict = _run(db_session, world)["copilot_score"]
        draft = _row(db_session, world["reply"])
        assert verdict["draft"] == "decided" and verdict["signed"] is False
        assert draft.status == "approved" and SENDER not in draft.draft_body
        assert scorer.calls == []
        assert verdict["unsubscribed"] is False

    def test_a_scoring_failure_never_fails_the_reply_task(
            self, db_session, world, scoring_on, scorer, monkeypatch, sends):
        def boom(**_k):
            raise RuntimeError("synthetic failure quoting sara@acme.example.com")

        monkeypatch.setattr(reply_draft_score, "score", boom)
        result = _run(db_session, world)
        assert result["copilot_score"] == {"status": "failed", "reason": "RuntimeError"}
        assert result["status"] == "classified"
        assert _row(db_session, world["reply"]).status == reply_copilot.PENDING
        assert sends == []


class TestOptOut:
    @pytest.fixture()
    def world(self, db_session, owner):
        """Wording Reply Copilot's own detector does not cover, on a reply
        routed as a question: a draft IS made, and must never reach anyone."""
        assert reply_copilot.opt_out_language(OPT_OUT_BODY) is False
        return _build(db_session, owner, email="sara@acme.example.com",
                      reply_body=OPT_OUT_BODY, classification="question")

    def test_an_opt_out_goes_to_the_unsubscribe_path_and_is_never_answered(
            self, db_session, world, scoring_on, scorer, sends, monkeypatch):
        from app.services import sequence_engine

        calls = []
        real = sequence_engine.unsubscribe_lead

        def spy(session, lead, source, **kw):
            calls.append((lead.id, source, kw.get("message_id")))
            return real(session, lead, source, **kw)

        monkeypatch.setattr(sequence_engine, "unsubscribe_lead", spy)
        before = _messages(db_session)
        result = _run(db_session, world)
        verdict = result["copilot_score"]
        assert result["copilot"]["status"] == "drafted"
        assert verdict["outcome"] == reply_draft_score.REFUSED_OPT_OUT
        assert verdict["next_step"] == reply_draft_score.NEXT_UNSUBSCRIBE_PATH
        assert verdict["unsubscribed"] is True and verdict["draft"] == "discarded"
        assert calls == [(world["lead"].id, "reply", world["message"].id)]
        draft = _row(db_session, world["reply"])
        assert draft.status == reply_copilot.DISCARDED and draft.decided_at is not None
        assert scorer.calls == [], "no model call is spent on an opt-out"
        assert _messages(db_session) == before and sends == []
        suppressed = {row.email for row in db_session.query(m.SuppressionEntry).all()}
        assert "sara@acme.example.com" in suppressed

    def test_a_discarded_draft_cannot_be_approved_afterwards(
            self, client, db_session, world, scoring_on, scorer, owner):
        from tests.conftest import auth_headers

        _run(db_session, world)
        draft = _row(db_session, world["reply"])
        response = client.post(f"/reply-copilot/drafts/{draft.id}/approve",
                               headers=auth_headers(owner))
        assert response.status_code >= 400
        assert _row(db_session, world["reply"]).status == reply_copilot.DISCARDED


def test_nothing_private_reaches_a_log_line(db_session, world, scoring_on, scorer, caplog):
    with caplog.at_level(logging.DEBUG, logger="app.workers.reply_tasks"), \
            structlog.testing.capture_logs() as events:
        _run(db_session, world)
    scored = [r.getMessage() for r in caplog.records if "reply draft scored" in r.getMessage()]
    assert len(scored) == 1
    mine = " ".join(scored) + repr([e for e in events if "draft" in str(e.get("event", ""))])
    for private in ("sara@acme", "Sara", SENDER, "Interesting", "walk you through"):
        assert private not in mine, private


def test_the_task_has_no_way_to_approve_or_send():
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(reply_tasks.score_new_draft))
    called = {node.func.attr for node in ast.walk(tree)
              if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
    assert not called & {"approve", "enqueue_send", "send_message_impl", "send_email",
                         "_maybe_auto_send", "send", "delay", "apply_async"}
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert "enqueue_send" not in names
