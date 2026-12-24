"""Weekly reply patterns: evidence rules first, then the effect on new emails."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.db import models as m
from app.services import copy_patterns, reply_patterns as rp
from app.services.reply_patterns import SentEmail
from app.workers import outreach_tasks
from app.workers.celery_app import celery_app
from app.workers.outreach_tasks import send_message_impl
from tests.conftest import NOW


def emails(n, replied, patterns=(), step=1, arm=None):
    return [SentEmail(step, frozenset(patterns), i < replied, arm) for i in range(n)]


def action(findings, key):
    return next(f["action"] for f in findings if f["key"] == key)


class TestEvidence:
    def test_a_clear_winner_is_preferred_and_a_clear_loser_avoided(self):
        status, findings, _ = rp.decide(
            emails(300, 45, ["asks_question"]) + emails(300, 6, ["stock_opener"]))
        assert status == rp.APPLIED
        assert action(findings, "asks_question") == rp.PREFER
        assert action(findings, "stock_opener") == rp.AVOID

    def test_267_emails_and_no_replies_teaches_nothing(self):
        status, findings, _ = rp.decide(emails(130, 0, ["asks_question"]) + emails(137, 0))
        assert status == rp.INSUFFICIENT
        assert {f["action"] for f in findings} == {rp.NONE}

    def test_a_big_looking_gap_on_a_small_side_is_not_applied(self):
        status, findings, _ = rp.decide(emails(20, 6, ["has_number"]) + emails(500, 20))
        assert action(findings, "has_number") == rp.NONE and status == rp.NO_PATTERN

    def test_follow_ups_being_shorter_is_not_mistaken_for_short_emails_failing(self):
        """Inside each step the reply rate is the same with and without the
        pattern; pooled, short emails look three times worse."""
        data = (emails(50, 6, ["body_short"], step=1) + emails(450, 54, step=1)
                + emails(450, 9, ["body_short"], step=3) + emails(50, 1, step=3))
        pooled = rp.compare([SentEmail(1, e.patterns, e.replied) for e in data],
                            lambda e: "body_short" in e.patterns)
        assert pooled.p_value < 0.001
        assert action(rp.read_patterns(data), "body_short") == rp.NONE

    def test_many_tests_are_corrected_for(self):
        assert rp.discoveries({"a": 0.04, **{str(i): 0.9 for i in range(8)}}) == set()
        assert rp.discoveries({"a": 0.001, "b": 0.02, "c": 0.9}) == {"a", "b"}
        assert rp.discoveries({}) == set()

    def test_guidance_that_makes_replies_worse_is_withdrawn(self):
        status, _f, lift = rp.decide(
            emails(400, 60, ["asks_question"]) + emails(400, 10)
            + emails(400, 8, arm="applied") + emails(150, 20, arm="holdout"))
        assert lift["worse"] and status == rp.WITHDRAWN

    def test_a_link_is_measured_but_never_applied(self):
        status, findings, _ = rp.decide(emails(300, 60, ["has_link"]) + emails(300, 5))
        assert action(findings, "has_link") == rp.PREFER and status == rp.NO_PATTERN


@pytest.mark.parametrize("subject,body,key,present", [
    ("Who answers at night?", "x", "subject_question", True),
    ("Night calls", "Hi Dana,\n\nI'm writing about calls.", "opens_about_sender", True),
    ("Night calls", "Hi Dana,\n\nIce storms fill your phone line.", "opens_about_sender", False),
    ("Night calls", "Hi Dana,\n\nHope this finds you well.", "stock_opener", True),
    ("Night calls", "Hi Dana,\n\nDo calls go to voicemail?\n\n--\n100 Main St",
     "has_number", False),
])
def test_patterns_read_the_writing_and_not_the_footer(subject, body, key, present):
    assert (key in copy_patterns.found(subject, body)) is present


# --- the account's own rows --------------------------------------------------


@pytest.fixture()
def owner(db_session, verified_strategy):
    return db_session.get(m.Product, verified_strategy.product_id).user_id


def sent(db, sequence, lead, *, days_ago=30, body="Hi Dana,\n\nDo calls go to voicemail?",
         status=m.MessageStatus.SENT, step=1):
    row = m.Message(sequence_id=sequence.id, lead_id=lead.id, channel=m.ChannelType.EMAIL,
                    step_no=step, template="t", subject="Night calls", body=body, status=status,
                    sent_at=NOW - timedelta(days=days_ago))
    db.add(row)
    db.commit()
    return row


def reply(db, lead, *, message=None, days_ago=29, **fields):
    db.add(m.InboundReply(lead_id=lead.id, message_id=message.id if message else None,
                          from_address=lead.email, body="x", channel="email",
                          received_at=NOW - timedelta(days=days_ago),
                          created_at=NOW - timedelta(days=days_ago), **fields))
    db.commit()


class TestReadingAnAccount:
    def test_only_a_persons_answer_counts_as_a_reply(
            self, db_session, email_sequence, verified_leads, owner):
        a, b, c = verified_leads
        for lead in (a, b, c):
            sent(db_session, email_sequence, lead)
        reply(db_session, a, classification="interested")
        reply(db_session, b, classification="out_of_office")
        reply(db_session, c, classification="unsubscribe_request")
        assert sorted(e.replied for e in rp.load_emails(db_session, owner, NOW)) == [
            False, False, True]

    def test_a_reply_without_a_message_id_goes_to_the_last_email_before_it(
            self, db_session, email_sequence, verified_leads, owner):
        lead = verified_leads[0]
        sent(db_session, email_sequence, lead, days_ago=30, step=1)
        sent(db_session, email_sequence, lead, days_ago=25, step=2)
        sent(db_session, email_sequence, lead, days_ago=20, step=3)
        reply(db_session, lead, days_ago=22)
        got = {e.step_no: e.replied for e in rp.load_emails(db_session, owner, NOW)}
        assert got == {1: False, 2: True, 3: False}

    @pytest.mark.parametrize("named", [True, False])
    def test_a_reply_to_a_recent_email_earns_an_older_one_no_credit(
            self, db_session, email_sequence, verified_leads, owner, named):
        lead = verified_leads[0]
        sent(db_session, email_sequence, lead, days_ago=10, step=1)
        recent = sent(db_session, email_sequence, lead, days_ago=3, step=2)
        reply(db_session, lead, message=recent if named else None, days_ago=2)
        assert [(e.step_no, e.replied) for e in rp.load_emails(db_session, owner, NOW)] == [
            (1, False)]

    @pytest.mark.parametrize("own", ["Sam Lee\n(212) 555-0100", None])
    def test_the_mailbox_signature_is_not_read_as_writing(
            self, db_session, email_sequence, verified_leads, owner, own):
        db_session.add(m.CustomSmtpAccount(
            user_id=owner, email_address="sam@example.com", smtp_host="smtp.example.com",
            smtp_port=587, smtp_username="sam", display_name="Sam Lee", signature=own))
        sent(db_session, email_sequence, verified_leads[0],
             body="Hi Dana,\n\nDo calls go to voicemail?\n\n"
                  + (own or "Sam Lee\nNorthwind 24") + "\n\n--\n1 Main St")
        [email] = rp.load_emails(db_session, owner, NOW)
        assert "has_number" not in email.patterns and "asks_question" in email.patterns

    def test_fresh_and_bounced_emails_are_not_judged(
            self, db_session, email_sequence, verified_leads, owner):
        sent(db_session, email_sequence, verified_leads[0], days_ago=2)
        sent(db_session, email_sequence, verified_leads[1], status=m.MessageStatus.BOUNCED)
        assert rp.load_emails(db_session, owner, NOW) == []

    def test_another_accounts_emails_are_never_read(
            self, db_session, email_sequence, verified_leads):
        sent(db_session, email_sequence, verified_leads[0])
        assert rp.load_emails(db_session, uuid.uuid4(), NOW) == []

    def test_the_weekly_run_stores_a_reading_with_no_words_in_it(
            self, db_session, email_sequence, verified_leads, owner):
        sent(db_session, email_sequence, verified_leads[0], body="Hi Dana,\n\nZebra invoice?")
        assert rp.run_all(db_session, NOW) == {"accounts": 1, "failed": 0, "enabled": True}
        run = rp.latest_run(db_session, owner)
        assert (run.status, run.emails) == (rp.INSUFFICIENT, 1)
        assert "Zebra" not in str(run.findings_json)


def store(db, user_id, *, status=rp.APPLIED, days_ago=1, actions=None):
    db.add(m.ReplyPatternRun(
        user_id=user_id, emails=600, replies=50, status=status,
        created_at=NOW - timedelta(days=days_ago),
        findings_json=[{"key": k, "action": a, "with_sent": 300, "with_replied": 40,
                        "without_sent": 300, "without_replied": 10, "p_value": 0.001}
                       for k, a in (actions or {"asks_question": rp.PREFER,
                                                "stock_opener": rp.AVOID}).items()]))
    db.commit()


class TestApplyingIt:
    def test_the_guidance_names_what_to_do_and_what_to_drop(self, db_session, owner, monkeypatch):
        monkeypatch.setattr(rp, "held_out", lambda _id: False)
        store(db_session, owner)
        got = rp.guidance_for(db_session, owner, uuid.uuid4(), NOW)
        assert copy_patterns.BY_KEY["asks_question"].prefer in got.prompt
        assert copy_patterns.BY_KEY["stock_opener"].avoid in got.prompt
        assert [r.code for r in got.problems("Hi", "Hi Dana,\n\nHope this finds you well.")] == [
            "pattern:stock_opener"]
        assert got.problems("Hi", "Hi Dana,\n\nYour phones ring late.") == []

    @pytest.mark.parametrize("fields", [
        {"status": rp.INSUFFICIENT}, {"status": rp.WITHDRAWN}, {"days_ago": 22}])
    def test_weak_withdrawn_or_stale_readings_steer_nothing(self, db_session, owner, fields):
        store(db_session, owner, **fields)
        assert rp.guidance_for(db_session, owner, uuid.uuid4(), NOW) == rp.Guidance()

    def test_it_never_asks_for_two_things_that_contradict(self, db_session, owner, monkeypatch):
        monkeypatch.setattr(rp, "held_out", lambda _id: False)
        store(db_session, owner, actions={"asks_question": rp.AVOID, "many_questions": rp.PREFER})
        got = rp.guidance_for(db_session, owner, uuid.uuid4(), NOW)
        assert (got.used["prefer"], got.used["avoid"]) == ([], ["asks_question"])

    def test_the_newest_reading_replaces_the_old_one(self, db_session, owner):
        store(db_session, owner, days_ago=8)
        store(db_session, owner, days_ago=1, status=rp.NO_PATTERN)
        assert rp.guidance_for(db_session, owner, uuid.uuid4(), NOW).prompt is None

    def test_about_a_fifth_of_leads_are_held_out_for_good(self, db_session, owner):
        ids = [uuid.UUID(int=i) for i in range(2000)]
        assert 0.17 < sum(map(rp.held_out, ids)) / len(ids) < 0.23
        store(db_session, owner)
        lead = next(i for i in ids if rp.held_out(i))
        got = rp.guidance_for(db_session, owner, lead, NOW)
        assert got.prompt is None and got.used["arm"] == "holdout"

    @pytest.mark.parametrize("held", [False, True])
    def test_the_send_path_writes_with_it_and_records_the_group(
            self, db_session, enrolled, verified_leads, owner, fake_channel, monkeypatch, held):
        seen = {}

        def render(*_a, **kwargs):
            seen.update(kwargs)
            return "Night calls", "Hi Dana,\n\nDo calls go to voicemail after five?"
        monkeypatch.setattr(outreach_tasks, "render_message", render)
        monkeypatch.setattr(rp, "held_out", lambda _id: held)
        store(db_session, owner)
        msg = db_session.execute(select(m.Message).where(
            m.Message.lead_id == verified_leads[0].id)).scalar_one()
        assert send_message_impl(db_session, msg.id, channel=fake_channel, now=NOW) == "sent"
        assert ("learned" in seen) is not held
        assert msg.personalization_json["reply_patterns"]["arm"] == (
            "holdout" if held else "applied")

    def test_the_writer_reads_it(self, db_session, enrolled, verified_leads, verified_strategy,
                                 fake_claude):
        from app.services.message_personalization import render_message

        step = db_session.execute(select(m.SequenceStep)).scalars().first()
        render_message(db_session, verified_strategy, verified_leads[0], step,
                       learned="WHAT GETS REPLIES: - Ask.")
        assert "WHAT GETS REPLIES" in fake_claude.personalization_calls[-1][1]


def test_beat_runs_it_every_week():
    entry = celery_app.conf.beat_schedule["reply-patterns-weekly"]
    import app.workers.reply_pattern_tasks as tasks

    assert entry["task"] == tasks.learn_reply_patterns.name
    assert entry["schedule"].day_of_week == {1}
