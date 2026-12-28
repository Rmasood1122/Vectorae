"""One person does not get mail from two sequences within a few days
(app/services/contact_gap.py, docs/features/contact-gap-and-queue.md).

Every clock is pinned: `created_at` decides whose turn it is, so it is always
set by hand (MEMORY M-69)."""

from __future__ import annotations

from datetime import timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import event, select

from app.db import models as m
from app.services import system_settings, why_reasons
from app.workers import outreach_tasks as tasks
from tests.conftest import NOW

GAP = "deferred_contact_gap"


@pytest.fixture()
def world(db_session, fake_claude, verified_strategy, email_sequence, verified_leads,
          gmail_account, fake_channel):
    """Two running email sequences of one account; nothing is queued yet."""
    other = _sequence(db_session, verified_strategy, "Second sequence")
    return SimpleNamespace(db=db_session, strategy=verified_strategy, first=email_sequence,
                           second=other, lead=verified_leads[0], leads=verified_leads,
                           channel=fake_channel)


def _sequence(db, strategy, name):
    sequence = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL, name=name,
                          status=m.SequenceStatus.ACTIVE)
    db.add(sequence)
    db.flush()
    for step_no in (1, 2, 3):
        db.add(m.SequenceStep(sequence_id=sequence.id, step_no=step_no, delay_days=1,
                              template=f"Step {step_no} brief"))
    db.commit()
    return sequence


def _enrolled(db, sequence, lead, status=m.EnrollmentStatus.ACTIVE):
    found = db.execute(select(m.SequenceEnrollment).where(
        m.SequenceEnrollment.sequence_id == sequence.id,
        m.SequenceEnrollment.lead_id == lead.id)).scalar_one_or_none()
    if found is None:
        db.add(m.SequenceEnrollment(sequence_id=sequence.id, lead_id=lead.id, planned_steps=3,
                                    status=status))
        db.commit()


def _mail(db, sequence, lead, *, step=2, due=NOW, made=NOW - timedelta(days=5), **values):
    """One email of `sequence` to `lead`; scheduled unless told otherwise."""
    _enrolled(db, sequence, lead)
    message = m.Message(sequence_id=sequence.id, lead_id=lead.id, channel=m.ChannelType.EMAIL,
                        step_no=step, template=f"Step {step} brief", scheduled_at=due,
                        created_at=made, **{"status": m.MessageStatus.SCHEDULED, **values})
    db.add(message)
    db.commit()
    return message


def _sent(db, sequence, lead, when, step=1):
    return _mail(db, sequence, lead, step=step, status=m.MessageStatus.SENT, sent_at=when,
                 due=when)


def _go(world, message, now=NOW):
    result = tasks.send_message_impl(world.db, message.id, channel=world.channel, now=now)
    world.db.refresh(message)
    return result


def _due(message):
    return message.scheduled_at.replace(tzinfo=timezone.utc)


class TestTheGap:
    def test_a_second_sequence_waits(self, world):
        _sent(world.db, world.first, world.lead, NOW - timedelta(hours=3))
        message = _mail(world.db, world.second, world.lead)
        assert _go(world, message) == GAP
        assert world.channel.sent == []
        assert message.status is m.MessageStatus.SCHEDULED, "kept, never dropped"
        assert _due(message) == NOW + timedelta(days=2) - timedelta(hours=3) + timedelta(hours=2), \
            "two days after the other email is 07:00, so 09:00 when the window opens"
        assert why_reasons.message_reason(message.error, "scheduled") == "contact_gap"
        decisions = world.db.execute(select(m.ComplianceAuditLog.decision).where(
            m.ComplianceAuditLog.message_id == message.id)).scalars().all()
        assert decisions == [GAP]

    def test_it_goes_out_after_the_gap(self, world):
        _sent(world.db, world.first, world.lead, NOW - timedelta(hours=3))
        message = _mail(world.db, world.second, world.lead)
        assert _go(world, message) == GAP
        assert _go(world, message, now=_due(message)) == "sent"
        assert message.error is None, "the reason for waiting does not outlive the wait"

    def test_its_own_sequence_is_not_held(self, world):
        _sent(world.db, world.first, world.lead, NOW - timedelta(hours=3))
        assert _go(world, _mail(world.db, world.first, world.lead)) == "sent"

    def test_the_same_address_on_another_lead_in_another_strategy(self, world):
        elsewhere = m.Strategy(product_id=world.strategy.product_id,
                               flow_type=world.strategy.flow_type,
                               status=m.StrategyStatus.VERIFIED)
        world.db.add(elsewhere)
        world.db.flush()
        twin = m.Lead(strategy_id=elsewhere.id, source="apollo", external_id="twin",
                      full_name="Lead 0", title="Owner", company="Co 0",
                      email=" LEAD0@co0.com", status=m.LeadStatus.CONTACTED)
        world.db.add(twin)
        world.db.commit()
        _sent(world.db, _sequence(world.db, elsewhere, "Elsewhere"), twin, NOW - timedelta(days=1))
        assert _go(world, _mail(world.db, world.first, world.lead, step=1)) == GAP

    def test_another_account_does_not_count(self, world):
        """R-C4: what another customer sends to the same address is theirs."""
        user = m.User(email="other@leadpilot.dev", email_verified=True)
        world.db.add(user)
        world.db.flush()
        product = m.Product(user_id=user.id, name="Other", description="Other",
                            type=world.db.get(m.Product, world.strategy.product_id).type)
        world.db.add(product)
        world.db.flush()
        strategy = m.Strategy(product_id=product.id, flow_type=world.strategy.flow_type,
                              status=m.StrategyStatus.VERIFIED)
        world.db.add(strategy)
        world.db.flush()
        lead = m.Lead(strategy_id=strategy.id, source="apollo", external_id="x",
                      full_name="Lead 0", company="Co 0", email=world.lead.email,
                      status=m.LeadStatus.CONTACTED)
        world.db.add(lead)
        world.db.commit()
        _sent(world.db, _sequence(world.db, strategy, "Theirs"), lead, NOW - timedelta(hours=3))
        assert _go(world, _mail(world.db, world.first, world.lead)) == "sent"

    def test_zero_switches_it_off(self, world):
        assert system_settings.get(world.db, "contact_gap_days") == 2
        system_settings.set(world.db, "contact_gap_days", 0)
        _sent(world.db, world.first, world.lead, NOW - timedelta(hours=3))
        assert _go(world, _mail(world.db, world.second, world.lead)) == "sent"

    def test_an_email_that_may_have_arrived_counts(self, world):
        other = _mail(world.db, world.first, world.lead, status=m.MessageStatus.FAILED,
                      error="timed out -- the SMTP server did not confirm this send")
        other.updated_at = NOW - timedelta(hours=3)
        world.db.commit()
        assert _go(world, _mail(world.db, world.second, world.lead)) == GAP

    def test_an_email_that_failed_does_not(self, world):
        other = _mail(world.db, world.first, world.lead, status=m.MessageStatus.FAILED,
                      error="recipient refused")
        other.updated_at = NOW - timedelta(hours=3)
        world.db.commit()
        assert _go(world, _mail(world.db, world.second, world.lead)) == "sent"

    def test_one_that_is_being_sent_right_now_is_looked_at_again_soon(self, world):
        other = _mail(world.db, world.first, world.lead, status=m.MessageStatus.SENDING)
        other.updated_at = NOW - timedelta(minutes=1)
        world.db.commit()
        message = _mail(world.db, world.second, world.lead)
        assert _go(world, message) == GAP
        assert _due(message) == NOW + timedelta(hours=1)

    def test_a_check_that_cannot_run_waits_and_sends_nothing(self, world, monkeypatch):
        from app.services import contact_gap

        def broken(*_a, **_k):
            raise RuntimeError("lookup down")

        monkeypatch.setattr(contact_gap, "decide", broken)
        message = _mail(world.db, world.first, world.lead)
        assert _go(world, message) == "deferred_contact_gap_unavailable"
        assert world.channel.sent == [] and message.status is m.MessageStatus.SCHEDULED
        assert why_reasons.message_reason(message.error, "scheduled") == "check_unavailable"


class TestAnswers:
    def test_an_answer_to_somebody_who_wrote_is_never_held(self, world):
        from app.services import contact_gap, notifications

        _sent(world.db, world.first, world.lead, NOW - timedelta(hours=3))
        answer = _mail(world.db, world.second, world.lead, origin="reply_copilot")
        owner = notifications.owner_of_strategy(world.db, world.strategy)
        assert contact_gap.applies_to(answer) is False
        assert contact_gap.decide(world.db, owner, world.lead, answer, NOW) is None
        answer.origin = None
        assert contact_gap.decide(world.db, owner, world.lead, answer, NOW) is not None


class TestWhoseTurnItIs:
    def test_the_older_email_goes_first_whichever_is_tried_first(self, world):
        older = _mail(world.db, world.first, world.lead, made=NOW - timedelta(days=5))
        younger = _mail(world.db, world.second, world.lead, made=NOW - timedelta(days=4))
        assert _go(world, younger) == GAP
        assert _go(world, older) == "sent"

    def test_they_never_wait_for_each_other(self, world):
        """Same creation time: the id decides, so exactly one goes out."""
        pair = [_mail(world.db, sequence, world.lead) for sequence in (world.first, world.second)]
        assert sorted(_go(world, message) for message in pair + pair)[:2] == ["already_sent", GAP]
        assert len(world.channel.sent) == 1

    def test_a_sequence_with_short_delays_does_not_starve_the_other(self, world):
        """The first sequence has an email ready every single day. Three weeks
        of hourly sweeps: both get through, never two of them within the gap."""
        first = [_mail(world.db, world.first, world.lead, step=step,
                       due=NOW + timedelta(days=step - 2),
                       made=NOW + timedelta(days=step - 3)) for step in range(2, 6)]
        waiting = _mail(world.db, world.second, world.lead, made=NOW - timedelta(hours=1))
        log = []
        for hours in range(0, 24 * 21):
            now = NOW + timedelta(hours=hours)
            for message in (*first, waiting):
                if message.status is m.MessageStatus.SCHEDULED and _due(message) <= now:
                    if _go(world, message, now=now) == "sent":
                        log.append((now, message.sequence_id))
        assert waiting.status is m.MessageStatus.SENT, "it was pushed back for ever"
        assert all(message.status is m.MessageStatus.SENT for message in first)
        for (before, one), (after, two) in zip(log, log[1:], strict=False):
            assert one == two or after - before >= timedelta(days=2)

    @pytest.mark.parametrize("stuck", ["enrollment", "sequence", "overdue", "other_hold"])
    def test_an_older_email_that_cannot_go_out_holds_nobody(self, world, stuck):
        older = _mail(world.db, world.first, world.lead)
        if stuck == "enrollment":
            world.db.execute(m.SequenceEnrollment.__table__.update().where(
                m.SequenceEnrollment.sequence_id == world.first.id)
                .values(status=m.EnrollmentStatus.PAUSED))
        elif stuck == "sequence":
            world.first.status = m.SequenceStatus.PAUSED
        elif stuck == "overdue":
            older.scheduled_at = NOW - timedelta(days=2)
        else:
            older.scheduled_at = NOW + timedelta(hours=6)
            older.error = "bounce_shield: waiting"
        world.db.commit()
        younger = _mail(world.db, world.second, world.lead, made=NOW - timedelta(days=1))
        assert _go(world, younger) == "sent"

    def test_two_first_emails_are_still_settled_by_the_first_touch_guard(self, world):
        """One goes out, the other is CANCELLED -- not kept waiting for a turn
        it will never get."""
        one = _mail(world.db, world.first, world.lead, step=1)
        two = _mail(world.db, world.second, world.lead, step=1, made=NOW - timedelta(days=4))
        assert _go(world, two) == "sent"
        assert _go(world, one).startswith("cancelled")


class TestTwoWorkers:
    def test_the_person_is_locked_from_the_check_until_the_claim_is_stored(self, world,
                                                                           monkeypatch):
        """PostgreSQL's lock ends with the transaction (M-99), so a commit
        between the lock and the claim would let a second worker read "nobody
        wrote" and send too."""
        from app.services import contact_gap

        log = []
        real = contact_gap.decide
        monkeypatch.setattr(contact_gap, "lock", lambda *_a: log.append("lock"))
        monkeypatch.setattr(contact_gap, "decide",
                            lambda *a: log.append("check") or real(*a))
        message = _mail(world.db, world.first, world.lead)

        def committed(session):
            log.append(f"commit:{message.status.value}")

        event.listen(world.db, "after_commit", committed)
        try:
            assert _go(world, message) == "sent"
        finally:
            event.remove(world.db, "after_commit", committed)
        start = log.index("lock")
        assert log[start:start + 3] == ["lock", "check", "commit:sending"]

    def test_the_lock_is_postgres_only_and_names_the_person(self, world):
        from app.services import contact_gap, notifications

        asked = []
        owner = notifications.owner_of_strategy(world.db, world.strategy)

        def session(dialect):
            return SimpleNamespace(
                get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name=dialect)),
                execute=lambda statement, values: asked.append((str(statement), values["key"])))

        contact_gap.lock(session("sqlite"), owner, world.lead)
        assert asked == []
        same = m.Lead(id=world.leads[1].id, email=world.lead.email.upper())
        for lead in (world.lead, same, world.leads[1]):
            contact_gap.lock(session("postgresql"), owner, lead)
        assert all("pg_advisory_xact_lock" in text for text, _key in asked)
        keys = [key for _text, key in asked]
        assert keys[0] == keys[1] != keys[2], "one lock per address, whatever the lead"
        assert all(-2**63 <= key < 2**63 for key in keys)
