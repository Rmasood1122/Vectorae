"""Which strategy does an inbound mail belong to? (P13.4)

`inbound_match` decides it from data already stored, in a fixed order: our
own Message-ID in the mail's References / In-Reply-To chain first, then the
sender being a lead THIS owner has emailed. Anything else is reported
unmatched and is never guessed onto a lead.

All names and addresses are synthetic (R-S5); offline and deterministic
(R-G6); no model is involved.
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta

import pytest
import structlog
from sqlalchemy import select

from app.db import models as m
from app.services import inbound_match as im
from tests.conftest import NOW

OUR_ID = "<step1.aaaa@mail.example.com>"
OUR_ID_2 = "<step2.bbbb@mail.example.com>"
THEIR_ID = "<reply.zzzz@client.example.com>"


def _strategy(db, user, name="Product"):
    product = m.Product(user=user, name=name, description="Synthetic product",
                        type=m.ProductType.SKILL)
    db.add(product)
    db.flush()
    strategy = m.Strategy(product_id=product.id, flow_type=m.FlowType.WITH_CLIENTS)
    db.add(strategy)
    db.flush()
    return strategy


def _lead(db, strategy, email, name="Dana Example"):
    lead = m.Lead(strategy_id=strategy.id, source="dataset",
                  external_id=uuid.uuid4().hex, full_name=name, title="Owner",
                  company="Example Fire Co", email=email,
                  status=m.LeadStatus.CONTACTED)
    db.add(lead)
    db.flush()
    return lead


def _sent(db, strategy, lead, *, rfc_id=None, step_no=1, sent=True):
    sequence = db.execute(
        select(m.Sequence).where(m.Sequence.strategy_id == strategy.id)
    ).scalars().first()
    if sequence is None:
        sequence = m.Sequence(strategy_id=strategy.id, channel=m.ChannelType.EMAIL,
                              name="Intro", status=m.SequenceStatus.ACTIVE)
        db.add(sequence)
        db.flush()
    message = m.Message(
        sequence_id=sequence.id, lead_id=lead.id, channel=m.ChannelType.EMAIL,
        step_no=step_no, template="brief", subject="A quick question",
        body="Synthetic body.", rfc_message_id=rfc_id,
        status=m.MessageStatus.SENT if sent else m.MessageStatus.SCHEDULED,
        sent_at=(NOW - timedelta(hours=3)) if sent else None)
    db.add(message)
    db.flush()
    return message


@pytest.fixture()
def owner(db_session):
    user = m.User(email="owner@leadpilot.dev", email_verified=True)
    db_session.add(user)
    db_session.flush()
    return user


@pytest.fixture()
def other(db_session):
    user = m.User(email="other@leadpilot.dev", email_verified=True)
    db_session.add(user)
    db_session.flush()
    return user


@pytest.fixture()
def world(db_session, owner):
    """One owner, one strategy, one lead who was sent step 1 with OUR_ID."""
    strategy = _strategy(db_session, owner)
    lead = _lead(db_session, strategy, "dana@client.example.com")
    message = _sent(db_session, strategy, lead, rfc_id=OUR_ID)
    db_session.commit()
    return strategy, lead, message


class TestMessageIdComesFirst:
    def test_our_message_id_in_references_names_the_strategy(self, db_session, owner, world):
        strategy, lead, message = world
        got = im.match(db_session, owner.id, references=f"{OUR_ID} {THEIR_ID}",
                       from_address="dana@client.example.com")
        assert got.basis == im.BASIS_MESSAGE_ID
        assert got.matched is True
        assert (got.lead_id, got.message_id, got.strategy_id) == (
            lead.id, message.id, strategy.id)
        assert got.sequence_id == message.sequence_id

    def test_in_reply_to_alone_is_enough(self, db_session, owner, world):
        strategy, lead, _ = world
        got = im.match(db_session, owner.id, references=None, in_reply_to=OUR_ID,
                       from_address=None)
        assert got.basis == im.BASIS_MESSAGE_ID
        assert got.strategy_id == strategy.id and got.lead_id == lead.id

    def test_it_wins_over_a_sender_we_never_wrote_to(self, db_session, owner, world):
        """A colleague answers from another address: the chain still names us."""
        strategy, lead, _ = world
        got = im.match(db_session, owner.id, references=OUR_ID,
                       from_address="colleague@client.example.com")
        assert got.basis == im.BASIS_MESSAGE_ID and got.lead_id == lead.id

    def test_it_wins_over_a_sender_that_is_another_lead(self, db_session, owner, world):
        strategy, lead, _ = world
        second = _strategy(db_session, owner, name="Second")
        elsewhere = _lead(db_session, second, "pat@other.example.com")
        _sent(db_session, second, elsewhere)
        db_session.commit()
        got = im.match(db_session, owner.id, references=OUR_ID,
                       from_address="pat@other.example.com")
        assert got.basis == im.BASIS_MESSAGE_ID
        assert got.strategy_id == strategy.id and got.lead_id == lead.id

    def test_the_most_recent_of_our_ids_in_the_chain_is_the_parent(
            self, db_session, owner, world):
        strategy, lead, _ = world
        step2 = _sent(db_session, strategy, lead, rfc_id=OUR_ID_2, step_no=2)
        db_session.commit()
        got = im.match(db_session, owner.id,
                       references=f"{OUR_ID} {THEIR_ID} {OUR_ID_2}", from_address=None)
        assert got.message_id == step2.id

    def test_a_malformed_chain_is_ignored_not_trusted(self, db_session, owner, world):
        got = im.match(db_session, owner.id,
                       references="step1.aaaa@mail.example.com <bad id>\r\nBcc: x",
                       from_address=None)
        assert got.matched is False and got.reason == im.REASON_NOTHING_TO_MATCH_ON


class TestSenderIsTheFallback:
    def test_a_lead_we_emailed_matches_by_address(self, db_session, owner, world):
        strategy, lead, _ = world
        got = im.match(db_session, owner.id, references=THEIR_ID,
                       from_address="Dana Example <DANA@Client.Example.com>")
        assert got.basis == im.BASIS_SENDER
        assert (got.lead_id, got.strategy_id) == (lead.id, strategy.id)
        assert got.message_id is None

    def test_a_lead_we_never_emailed_is_not_matched(self, db_session, owner, world):
        strategy, _, _ = world
        cold = _lead(db_session, strategy, "cold@client.example.com")
        _sent(db_session, strategy, cold, sent=False)      # scheduled, never sent
        db_session.commit()
        got = im.match(db_session, owner.id, references=None,
                       from_address="cold@client.example.com")
        assert got.matched is False and got.reason == im.REASON_SENDER_NOT_EMAILED

    def test_a_stranger_is_unmatched(self, db_session, owner, world):
        got = im.match(db_session, owner.id, references=THEIR_ID,
                       from_address="stranger@nowhere.example.com")
        assert got.basis == im.BASIS_UNMATCHED and got.matched is False
        assert got.reason == im.REASON_SENDER_NOT_EMAILED
        assert got.lead_id is None and got.strategy_id is None

    def test_nothing_to_match_on(self, db_session, owner, world):
        got = im.match(db_session, owner.id, references=None, from_address="  ")
        assert got.matched is False and got.reason == im.REASON_NOTHING_TO_MATCH_ON

    def test_one_address_emailed_from_two_strategies_is_not_guessed(
            self, db_session, owner, world):
        strategy, _, _ = world
        second = _strategy(db_session, owner, name="Second")
        twin = _lead(db_session, second, "dana@client.example.com")
        _sent(db_session, second, twin)
        db_session.commit()
        got = im.match(db_session, owner.id, references=None,
                       from_address="dana@client.example.com")
        assert got.matched is False and got.reason == im.REASON_AMBIGUOUS_SENDER
        assert got.lead_id is None and got.strategy_id is None
        assert set(got.candidate_strategy_ids) == {strategy.id, second.id}

    def test_the_ambiguity_is_settled_by_the_message_id_when_there_is_one(
            self, db_session, owner, world):
        strategy, lead, _ = world
        second = _strategy(db_session, owner, name="Second")
        twin = _lead(db_session, second, "dana@client.example.com")
        _sent(db_session, second, twin)
        db_session.commit()
        got = im.match(db_session, owner.id, references=OUR_ID,
                       from_address="dana@client.example.com")
        assert got.basis == im.BASIS_MESSAGE_ID and got.lead_id == lead.id


class TestTenancy:
    """R-C4: another account's sends and leads can never be matched."""

    def test_another_owners_message_id_is_not_ours(self, db_session, owner, other, world):
        got = im.match(db_session, other.id, references=OUR_ID, from_address=None)
        assert got.matched is False

    def test_another_owners_lead_is_not_ours(self, db_session, owner, other, world):
        got = im.match(db_session, other.id, references=None,
                       from_address="dana@client.example.com")
        assert got.matched is False and got.reason == im.REASON_SENDER_NOT_EMAILED

    def test_each_owner_gets_their_own_lead_for_a_shared_prospect(
            self, db_session, owner, other, world):
        strategy, lead, _ = world
        theirs = _strategy(db_session, other, name="Theirs")
        their_lead = _lead(db_session, theirs, "dana@client.example.com")
        _sent(db_session, theirs, their_lead, rfc_id="<x.1@mail.example.com>")
        db_session.commit()
        mine = im.match(db_session, owner.id, references=None,
                        from_address="dana@client.example.com")
        other_side = im.match(db_session, other.id, references=None,
                              from_address="dana@client.example.com")
        assert mine.lead_id == lead.id and other_side.lead_id == their_lead.id
        # ...and the other owner's Message-ID does not pull my mail to them.
        crossed = im.match(db_session, owner.id, references="<x.1@mail.example.com>",
                           from_address=None)
        assert crossed.matched is False

    def test_no_owner_matches_nothing(self, db_session, world):
        got = im.match(db_session, None, references=OUR_ID,
                       from_address="dana@client.example.com")
        assert got.matched is False and got.reason == im.REASON_NO_OWNER


class TestNothingIsWritten:
    def test_a_mail_matching_nobodys_lead_is_never_guessed_and_touches_no_row(
            self, db_session, owner, world):
        _, lead, _ = world
        before = (lead.status, lead.updated_at)
        got = im.match(db_session, owner.id, references=THEIR_ID,
                       from_address="stranger@nowhere.example.com")
        assert got.matched is False
        assert not db_session.new and not db_session.dirty and not db_session.deleted
        db_session.refresh(lead)
        assert (lead.status, lead.updated_at) == before

    def test_a_match_writes_nothing_either(self, db_session, owner, world):
        im.match(db_session, owner.id, references=OUR_ID, from_address=None)
        assert not db_session.new and not db_session.dirty and not db_session.deleted


class TestStoredReplies:
    def _reply(self, db, lead, *, references=None, frm="dana@client.example.com"):
        row = m.InboundReply(lead_id=lead.id if lead else None, channel="email",
                             from_address=frm, subject="Re: A quick question",
                             body="Synthetic reply.", rfc_references=references,
                             received_at=NOW)
        db.add(row)
        db.flush()
        return row

    def test_the_match_basis_is_reported_for_a_stored_row(self, db_session, owner, world):
        strategy, lead, message = world
        by_id = self._reply(db_session, lead, references=OUR_ID)
        by_sender = self._reply(db_session, lead)
        db_session.commit()
        assert im.match_reply(db_session, owner.id, by_id).basis == im.BASIS_MESSAGE_ID
        assert im.match_reply(db_session, owner.id, by_sender).basis == im.BASIS_SENDER

    def test_a_mail_is_reachable_from_its_strategy(self, db_session, owner, world):
        strategy, lead, message = world
        second = _strategy(db_session, owner, name="Second")
        elsewhere = _lead(db_session, second, "pat@other.example.com")
        _sent(db_session, second, elsewhere)
        mine = self._reply(db_session, lead, references=OUR_ID)
        self._reply(db_session, elsewhere, frm="pat@other.example.com")
        self._reply(db_session, None, frm="stranger@nowhere.example.com")
        db_session.commit()
        rows = im.mail_for_strategy(db_session, owner.id, strategy.id)
        assert [r["reply_id"] for r in rows] == [mine.id]
        assert rows[0]["basis"] == im.BASIS_MESSAGE_ID
        assert rows[0]["lead_id"] == lead.id and rows[0]["message_id"] == message.id
        assert rows[0]["agrees_with_stored_lead"] is True

    def test_a_stored_link_that_cannot_be_rederived_says_so(self, db_session, owner, world):
        """A row linked to a lead by something this module does not accept
        (a lead never emailed) is listed, and flagged, not silently trusted."""
        strategy, _, _ = world
        cold = _lead(db_session, strategy, "cold@client.example.com")
        row = self._reply(db_session, cold, frm="cold@client.example.com")
        db_session.commit()
        rows = im.mail_for_strategy(db_session, owner.id, strategy.id)
        assert rows[0]["reply_id"] == row.id
        assert rows[0]["basis"] == im.BASIS_UNMATCHED
        assert rows[0]["agrees_with_stored_lead"] is False

    def test_another_owner_reaches_nothing_through_my_strategy(
            self, db_session, owner, other, world):
        strategy, lead, _ = world
        self._reply(db_session, lead, references=OUR_ID)
        db_session.commit()
        assert im.mail_for_strategy(db_session, other.id, strategy.id) == []

    def test_the_listing_is_bounded(self, db_session, owner, world):
        strategy, lead, _ = world
        for _ in range(4):
            self._reply(db_session, lead, references=OUR_ID)
        db_session.commit()
        assert len(im.mail_for_strategy(db_session, owner.id, strategy.id, limit=3)) == 3
        assert im.MAX_LISTED >= 3


class TestLogs:
    def test_no_address_or_message_id_reaches_a_log(self, db_session, owner, world, caplog):
        """M-108: read caplog AND structlog; either can carry a field."""
        with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
            im.match(db_session, owner.id, references=OUR_ID,
                     from_address="dana@client.example.com")
            im.match(db_session, owner.id, references=THEIR_ID,
                     from_address="stranger@nowhere.example.com")
        text = caplog.text + repr(events)
        for secret in ("dana@client.example.com", "stranger@nowhere.example.com",
                       "step1.aaaa", "reply.zzzz"):
            assert secret not in text


def test_the_bases_are_a_closed_set():
    assert im.BASES == (im.BASIS_MESSAGE_ID, im.BASIS_SENDER, im.BASIS_UNMATCHED)
    # There is deliberately no "guessed" / "fuzzy" / "domain" basis.
    assert not any(word in basis for basis in im.BASES
                   for word in ("guess", "fuzzy", "domain", "name"))
