"""A reviewer's edit must reach the HTML twin, not only the plain text.

`_render_email_outbound` builds `metadata["html_body"]` from the body it just
rendered, and the review gate runs AFTERWARDS. When a reviewer approves with an
edit, the send path replaced `outbound.body` and `message.body` and left the
HTML alone -- so the multipart/alternative mail carried the corrected text in
the part almost nobody reads and the original AI text in the part almost
everybody does. Open tracking is on by default outside the EU/EEA/UK, which is
exactly where the HTML twin is built.

The property: whatever the prospect can be shown says what the reviewer
approved, in every part of the message.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.db import models as m
from app.services import send_review
from app.workers import outreach_tasks

NOW = datetime(2026, 9, 16, 12, 0, tzinfo=timezone.utc)

ORIGINAL = "Hi Sara — who owns inspection scheduling at Blaze Safety?"
EDITED = "Hi Sara — is inspection scheduling worth a short call?"


@pytest.fixture(autouse=True)
def review_on(monkeypatch):
    from app.services import send_review as service

    monkeypatch.setattr(service, "enabled", lambda db, code=None: True)


@pytest.fixture()
def lead(db_session, verified_strategy):
    row = m.Lead(strategy_id=verified_strategy.id, source="apollo", external_id="RE1",
                 full_name="Sara Khan", title="CEO",            # fires the VIP trigger
                 company="Blaze Safety", email="sara@blaze.test", status=m.LeadStatus.VERIFIED)
    db_session.add(row)
    db_session.commit()
    return row


def _message(db_session, sequence, lead) -> m.Message:
    message = m.Message(sequence_id=sequence.id, lead_id=lead.id,
                        channel=m.ChannelType.EMAIL, step_no=1, template="t",
                        subject="Quick question", body=ORIGINAL,
                        status=m.MessageStatus.SCHEDULED, scheduled_at=NOW)
    db_session.add(message)
    db_session.commit()
    return message


class TestAnApprovedEditReachesEveryPart:
    def test_the_html_twin_carries_the_reviewers_words(
            self, db_session, lead, email_sequence, gmail_account, fake_channel,
            monkeypatch):
        monkeypatch.setattr(outreach_tasks, "render_message",
                            lambda *a, **k: ("Quick question", ORIGINAL))
        message = _message(db_session, email_sequence, lead)
        db_session.add(m.SequenceEnrollment(sequence_id=email_sequence.id,
                                            lead_id=lead.id, current_step=1))
        db_session.commit()

        held = send_review.gate(db_session, lead, message, "Quick question", ORIGINAL,
                                now=NOW)
        assert held["action"] == "hold", "the VIP trigger should hold this message"
        message.status = m.MessageStatus.AWAITING_REVIEW
        db_session.commit()
        send_review.approve(db_session, held["review"], subject="Quick question",
                            body=EDITED, now=NOW)
        message.status = m.MessageStatus.SCHEDULED
        db_session.commit()

        assert outreach_tasks.send_message_impl(
            db_session, message.id, channel=fake_channel, now=NOW) == "sent"
        out = fake_channel.sent[-1]
        html = (out.metadata or {}).get("html_body")
        assert html, "open tracking is on for a US lead, so an HTML twin is built"
        assert EDITED in html
        assert "who owns inspection scheduling" not in html
