"""PATCH /sequences/{id}/steps/{step_no} -- partial, and live-editable.

WHY THIS FILE EXISTS. The endpoint shipped in #301 (`69421f8`) with **no
tests at all** -- 118 lines of a new write route, a status guard and an error
code, none of it executed. Two defects rode in with it, and both are the kind
a single test would have caught:

  * IT WAS A PUT WEARING PATCH'S NAME. The body was `StepIn`, a CREATION
    model, so every field carried a default and every field was assigned. A
    caller who sent only `template` silently reset `delay_days` to 3,
    `variant` to "A", `channel` to None, and BOTH follow-up settings -- which
    belong to a different endpoint (`update_followup_settings`). On the live
    sequence that would have moved step 1 from delay_days 0 to 3.
  * IT REFUSED EVERY NON-DRAFT SEQUENCE and told the caller to "delete and
    create a new one instead" -- while `sequence_admin.delete_sequence`
    refuses any sequence that has sent mail. A cadence that had sent one
    message could be neither edited nor deleted. That dead end was hit for
    real on 2026-11-25, on a cadence whose step-1 brief was producing copy
    claiming an attachment the send path cannot carry.

The rule now: CONTENT at any status, SHAPE only before launch.
"""

from __future__ import annotations

import uuid

import pytest

from app.api.sequences import STRUCTURAL_STEP_FIELDS
from app.db import models as m


def _url(seq, step_no: int = 1) -> str:
    return f"/sequences/{seq.id}/steps/{step_no}"


def _step(db_session, seq, step_no: int = 1) -> m.SequenceStep:
    db_session.expire_all()
    return next(s for s in db_session.get(m.Sequence, seq.id).steps
                if s.step_no == step_no)


class TestPartialUpdate:
    """Only what you send changes. This is the data-loss bug."""

    def test_sending_only_the_brief_leaves_every_other_field_alone(
            self, client, db_session, email_sequence):
        before = _step(db_session, email_sequence)
        assert before.delay_days == 0, "fixture: step 1 opens immediately"
        db_session.expire_all()

        r = client.patch(_url(email_sequence), json={"template": "A new brief entirely."})
        assert r.status_code == 200, r.text

        after = _step(db_session, email_sequence)
        assert after.template == "A new brief entirely."
        # The whole point: none of these moved.
        assert after.delay_days == 0
        assert after.variant == "A"
        assert after.channel is None

    def test_a_brief_edit_does_not_clobber_the_followup_settings(
            self, client, db_session, email_sequence):
        """Those two fields have their OWN endpoint
        (POST .../followup-settings). A route that never mentions them must
        not reset them, which assigning the whole creation model did."""
        step = _step(db_session, email_sequence)
        step.followup_enabled = False
        step.followup_delay_hours = 200
        db_session.commit()

        r = client.patch(_url(email_sequence), json={"template": "Another brief here."})
        assert r.status_code == 200, r.text

        after = _step(db_session, email_sequence)
        assert after.followup_enabled is False
        assert after.followup_delay_hours == 200

    def test_sending_only_the_delay_leaves_the_brief_alone(
            self, client, db_session, email_sequence):
        r = client.patch(_url(email_sequence, 2), json={"delay_days": 9})
        assert r.status_code == 200, r.text
        after = _step(db_session, email_sequence, 2)
        assert after.delay_days == 9 and after.template == "Step 2 brief"

    def test_an_empty_body_changes_nothing_and_does_not_error(
            self, client, db_session, email_sequence):
        r = client.patch(_url(email_sequence), json={})
        assert r.status_code == 200, r.text
        after = _step(db_session, email_sequence)
        assert after.template == "Step 1 brief" and after.delay_days == 0

    def test_an_explicit_null_still_clears_a_nullable_field(
            self, client, db_session, email_sequence):
        """"Absent" and "sent as null" must not mean the same thing."""
        step = _step(db_session, email_sequence)
        # variable_mapping_json, NOT variable_mapping -- assigning the API
        # field name on the ORM object is exactly the phantom-attribute bug
        # this endpoint shipped with, and it would make the test pass on a
        # value that was never stored.
        step.variable_mapping_json = {"1": "lead.company"}
        db_session.commit()
        r = client.patch(_url(email_sequence), json={"variable_mapping": None})
        assert r.status_code == 200, r.text
        # Also the regression for the phantom attribute: #301 assigned
        # step.variable_mapping, which SQLAlchemy accepts and never persists,
        # so this clear would have appeared to work while changing nothing.
        assert _step(db_session, email_sequence).variable_mapping_json is None

    def test_an_empty_brief_is_still_refused(self, client, email_sequence):
        r = client.patch(_url(email_sequence), json={"template": ""})
        assert r.status_code == 422

    def test_an_out_of_range_delay_is_still_refused(self, client, email_sequence):
        assert client.patch(_url(email_sequence), json={"delay_days": 61}).status_code == 422
        assert client.patch(_url(email_sequence), json={"delay_days": -1}).status_code == 422


class TestContentIsEditableOnALiveSequence:
    """The dead end: could not edit, could not delete."""

    def test_the_brief_of_an_active_sequence_can_be_fixed(
            self, client, db_session, email_sequence):
        assert email_sequence.status is m.SequenceStatus.ACTIVE
        r = client.patch(_url(email_sequence),
                         json={"template": "Never claim anything is attached."})
        assert r.status_code == 200, r.text
        assert "attached" in _step(db_session, email_sequence).template

    @pytest.mark.parametrize("status", [m.SequenceStatus.ACTIVE,
                                        m.SequenceStatus.PAUSED,
                                        m.SequenceStatus.DRAFT,
                                        m.SequenceStatus.PENDING_APPROVAL])
    def test_content_is_editable_at_every_status(
            self, client, db_session, email_sequence, status):
        email_sequence.status = status
        db_session.commit()
        r = client.patch(_url(email_sequence), json={"template": f"Brief for {status.value}."})
        assert r.status_code == 200, r.text

    def test_a_sequence_that_has_sent_mail_is_still_editable(
            self, client, db_session, email_sequence):
        """This is the exact shape that had no way out: delete_sequence
        refuses a sequence that has sent, so a blanket edit refusal left the
        cadence frozen with broken copy."""
        from datetime import datetime, timezone

        from app.services import sequence_admin

        lead = m.Lead(strategy_id=email_sequence.strategy_id, source="manual",
                      full_name="Sent To", email="sent@leadpilot.dev")
        db_session.add(lead)
        db_session.flush()
        db_session.add(m.Message(
            sequence_id=email_sequence.id, lead_id=lead.id, step_no=1,
            channel=m.ChannelType.EMAIL, status=m.MessageStatus.SENT,
            template="Step 1 brief", sent_at=datetime.now(timezone.utc)))
        db_session.commit()

        assert sequence_admin.sent_count(db_session, email_sequence.id) == 1
        with pytest.raises(sequence_admin.SequenceHasSentMail):
            sequence_admin.delete_sequence(db_session, email_sequence)
        db_session.rollback()

        r = client.patch(_url(email_sequence), json={"template": "Repaired brief text."})
        assert r.status_code == 200, r.text


class TestShapeIsLockedAfterLaunch:
    def test_the_structural_field_set_is_what_it_says(self):
        assert STRUCTURAL_STEP_FIELDS == {
            "channel", "whatsapp_kind", "whatsapp_template_id", "linkedin_action"}

    def test_changing_the_channel_on_an_active_sequence_is_refused(
            self, client, email_sequence):
        r = client.patch(_url(email_sequence), json={"channel": "whatsapp"})
        assert r.status_code == 409
        assert r.json()["detail"]["error"] == "sequence_already_launched"

    def test_the_refusal_names_the_locked_field_and_says_what_is_still_editable(
            self, client, email_sequence):
        r = client.patch(_url(email_sequence), json={"channel": "whatsapp"})
        message = r.json()["detail"]["message"]
        assert "channel" in message
        assert "brief" in message, "the refusal must not read as 'nothing can be edited'"

    def test_the_channel_is_editable_while_the_sequence_is_a_draft(
            self, client, db_session, email_sequence):
        email_sequence.status = m.SequenceStatus.DRAFT
        db_session.commit()
        r = client.patch(_url(email_sequence), json={"channel": "linkedin"})
        assert r.status_code == 200, r.text
        # LinkedIn steps get the default action rather than a null one.
        assert _step(db_session, email_sequence).linkedin_action == "auto"

    def test_a_structural_change_refused_leaves_the_brief_untouched(
            self, client, db_session, email_sequence):
        r = client.patch(_url(email_sequence),
                         json={"template": "Should not be saved.", "channel": "whatsapp"})
        assert r.status_code == 409
        assert _step(db_session, email_sequence).template == "Step 1 brief"


class TestValidationSeesTheMergedStep:
    """A partial patch must be judged against the step as it WILL be, not
    against a creation model's defaults."""

    def test_linkedin_action_is_refused_on_an_email_step(self, client, email_sequence):
        r = client.patch(_url(email_sequence), json={"linkedin_action": "connect"})
        # Structural on an ACTIVE sequence, so the 409 comes first.
        assert r.status_code == 409

    def test_a_linkedin_steps_existing_action_survives_a_brief_edit(
            self, client, db_session, email_sequence):
        """Validation used to read body.linkedin_action, which is None on a
        brief-only patch, and reset a real 'message' action to 'auto'."""
        step = _step(db_session, email_sequence)
        step.linkedin_action = "message"
        # Set the channel AFTER _step(): it calls expire_all(), which would
        # discard an uncommitted change made before it.
        db_session.get(m.Sequence, email_sequence.id).channel = m.ChannelType.LINKEDIN
        db_session.commit()

        r = client.patch(_url(email_sequence), json={"template": "New LinkedIn brief."})
        assert r.status_code == 200, r.text
        assert _step(db_session, email_sequence).linkedin_action == "message"

    def test_whatsapp_fields_are_refused_on_an_email_step_as_a_draft(
            self, client, db_session, email_sequence):
        email_sequence.status = m.SequenceStatus.DRAFT
        db_session.commit()
        r = client.patch(_url(email_sequence),
                         json={"whatsapp_template_id": str(uuid.uuid4())})
        assert r.status_code == 422
        assert "only valid on WhatsApp" in r.text


class TestNotFoundAndTenancy:
    def test_an_unknown_step_is_404(self, client, email_sequence):
        r = client.patch(_url(email_sequence, 9), json={"template": "No such step here."})
        assert r.status_code == 404

    def test_an_unknown_sequence_is_404(self, client):
        r = client.patch(f"/sequences/{uuid.uuid4()}/steps/1",
                         json={"template": "No such sequence."})
        assert r.status_code == 404

    def test_another_account_cannot_edit_this_step(self, client, db_session, email_sequence):
        """R-C4: another tenant's id answers 404, never 200."""
        other = m.User(email="other-editor@leadpilot.dev", email_verified=True)
        db_session.add(other)
        db_session.commit()
        seq = db_session.get(m.Sequence, email_sequence.id)
        strategy = db_session.get(m.Strategy, seq.strategy_id)
        product = db_session.get(m.Product, strategy.product_id)
        product.user_id = other.id
        strategy.user_id = other.id
        db_session.commit()

        r = client.patch(_url(email_sequence), json={"template": "Not mine to edit."})
        assert r.status_code == 404
        assert _step(db_session, email_sequence).template == "Step 1 brief"


class TestTheConnectorAgrees:
    """The connector writes `template` only -- content -- so it is allowed at
    any status, which is exactly the rule above. Before this change the two
    disagreed: the endpoint refused an ACTIVE sequence while the connector
    edited one happily, same column, two rules."""

    def test_update_step_brief_writes_only_content(self):
        import inspect

        from app.mcp.tools import sequence_ops

        source = inspect.getsource(sequence_ops)
        body = source[source.index("def update_step_brief"):source.index("name=\"enroll_leads")]
        for field in STRUCTURAL_STEP_FIELDS:
            assert f"step.{field}" not in body, (
                f"the connector now writes the structural field {field}; it must "
                "apply the same launch lock the endpoint does")
        assert "step.template = brief" in body
