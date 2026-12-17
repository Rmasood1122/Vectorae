"""The opt-in link a prospect can actually reach (GAP-WA-01).

`make_optin_token` and the hosted `/optin/whatsapp/{token}` page have
existed since Milestone 4, and the send adapter's own refusal message
points at them -- but NOTHING in the product ever minted a token or put
that URL anywhere a prospect could see it (zero callers outside the
module). So no lead could ever opt in, and the WhatsApp channel could
never send a single message. Same shape as GAP-UI-01: a working gate
with no control in front of it.

These tests pin the control, not the gate. No send-path or consent rule
is changed here (R-L1): the link only leads to the existing hosted page,
which records consent through the existing `record_opt_in`.
"""

from __future__ import annotations

import uuid

from app.db import models as m
from app.services import whatsapp_optin as svc


class TestOptInLink:
    def test_the_link_points_at_the_hosted_page_for_that_lead(self):
        lead_id = uuid.uuid4()
        link = svc.optin_link(lead_id)

        assert "/optin/whatsapp/" in link
        token = link.rsplit("/", 1)[-1]
        # the token in the link is the one the public page will accept
        assert svc.parse_optin_token(token) == lead_id

    def test_the_link_uses_the_recipient_link_base_not_the_api_origin(
            self, monkeypatch):
        """Recipient-facing links follow `recipient_link_base`, like the
        unsubscribe URL -- never `public_base_url`, which also builds every
        OAuth redirect URI (GAP-DELIV-02)."""
        from app.config import settings

        monkeypatch.setattr(settings, "link_base_url",
                            "https://links.example.com", raising=False)
        link = svc.optin_link(uuid.uuid4())

        assert link.startswith("https://links.example.com/optin/whatsapp/")


class TestWhoGetsALink:
    def test_a_lead_with_no_consent_yet_gets_one(self, db_session,
                                                 wa_lead_no_optin):
        offer = svc.link_offer(db_session, wa_lead_no_optin)

        assert offer["status"] == m.OptInStatus.UNKNOWN.value
        assert offer["link"] is not None
        assert offer["can_send_now"] is False

    def test_an_opted_in_lead_is_already_reachable(self, db_session, wa_lead):
        offer = svc.link_offer(db_session, wa_lead)

        assert offer["status"] == m.OptInStatus.OPTED_IN.value
        assert offer["can_send_now"] is True

    def test_an_opted_out_lead_gets_NO_link_and_is_told_why(self, db_session,
                                                           wa_lead):
        """The hosted page would refuse this person anyway (the phone is
        suppressed and `record_opt_in` raises), so handing out a link that
        leads to a 422 invites the sender to chase a contact who said no."""
        svc.revoke_opt_in(db_session, wa_lead)

        offer = svc.link_offer(db_session, wa_lead)

        assert offer["status"] == m.OptInStatus.OPTED_OUT.value
        assert offer["link"] is None
        assert offer["can_send_now"] is False
        assert "opted out" in offer["reason"].lower()


class TestRoutes:
    def test_the_per_lead_route_hands_back_the_link(self, client, wa_lead_no_optin):
        r = client.get(f"/leads/{wa_lead_no_optin.id}/whatsapp-optin")

        assert r.status_code == 200, r.text
        body = r.json()
        # the existing status + audit history are unchanged
        assert body["current_status"] == m.OptInStatus.UNKNOWN.value
        assert body["history"] == []
        # and the control is now there
        assert "/optin/whatsapp/" in body["optin"]["link"]
        assert body["optin"]["can_send_now"] is False

    def test_the_strategy_route_lists_every_lead_with_a_phone(
            self, client, db_session, wa_lead, wa_lead_no_optin):
        r = client.get(
            f"/strategies/{wa_lead.strategy_id}/whatsapp-optin-links")

        assert r.status_code == 200, r.text
        body = r.json()
        assert body["total"] == 2
        by_id = {o["lead_id"]: o for o in body["offers"]}
        assert by_id[str(wa_lead.id)]["can_send_now"] is True
        assert by_id[str(wa_lead_no_optin.id)]["can_send_now"] is False
        assert body["reachable_now"] == 1

    def test_a_lead_with_no_phone_is_left_out_and_counted(
            self, client, db_session, wa_lead, verified_strategy):
        """A WhatsApp opt-in needs a number. A lead with none cannot be
        made reachable by any link, so it is reported as a separate count
        rather than given a link that can never work."""
        db_session.add(m.Lead(
            strategy_id=verified_strategy.id, source="dataset",
            external_id="WA-NOPHONE", full_name="No Phone",
            status=m.LeadStatus.VERIFIED,
        ))
        db_session.commit()

        body = client.get(
            f"/strategies/{verified_strategy.id}/whatsapp-optin-links").json()

        assert body["without_phone"] == 1
        assert "WA-NOPHONE" not in [o.get("external_id") for o in body["offers"]]

    def test_another_tenants_strategy_is_a_404(self, client, db_session,
                                               verified_strategy):
        other = m.User(email="someone-else@example.com", password_hash="x",
                       full_name="Other")
        db_session.add(other)
        db_session.commit()
        product = m.Product(user_id=other.id, name="Theirs",
                            description="theirs", type=m.ProductType.SKILL)
        db_session.add(product)
        db_session.commit()
        strategy = m.Strategy(product_id=product.id,
                              flow_type=m.FlowType.NO_CLIENTS,
                              status=m.StrategyStatus.VERIFIED)
        db_session.add(strategy)
        db_session.commit()

        r = client.get(f"/strategies/{strategy.id}/whatsapp-optin-links")

        assert r.status_code == 404
