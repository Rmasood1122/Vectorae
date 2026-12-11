"""A branded domain is only LIVE when ownership AND routing both hold
(docs/features/branded-domain-routing.md).

The defect these tests exist for, seen on a real customer account: they
added the TXT record, Vectorae showed the domain as "verified", the UI then
HID the DNS instructions — and the branded link did not load, because
nothing on the internet pointed at us. Ownership and routing answer
different questions and were stored in one column, OR-ed together, so
whichever passed first ended the flow.

Offline: every DNS lookup is a fake, no network (R-G6).
"""

from __future__ import annotations

import pytest

from app.config import settings
from app.db import models as m
from app.services import workspaces

TARGET = "branded.vectorae.app"
TOKEN_NAME = "_leadpilot-verify.outreach.acme.dev"
DOMAIN = "outreach.acme.dev"


@pytest.fixture()
def configured(monkeypatch):
    """A deployment that HAS a branded-link target, which production did
    not: `white_label_cname_target` was empty everywhere."""
    monkeypatch.setattr(settings, "white_label_cname_target", TARGET)
    return TARGET


@pytest.fixture()
def ws(db_session, test_user, configured):
    workspace = workspaces.personal_workspace(db_session, test_user)
    workspace.white_label_enabled = True
    workspace.brand_name = "Acme Growth"
    workspace.custom_domain = DOMAIN
    workspace.domain_verification_token = "tok-123"
    db_session.commit()
    return workspace


def _ctx(db, ws, user):
    return workspaces.Context(workspace=ws, role="owner", actor=user)


def _dns(monkeypatch, *, txt=None, cname=None, a=None, target_a=None):
    monkeypatch.setattr(workspaces, "_txt_records",
                        lambda name: list(txt or []))

    def cname_of(name):
        if cname is None:
            raise RuntimeError("NXDOMAIN")
        return cname
    monkeypatch.setattr(workspaces, "_cname", cname_of)

    def a_of(name):
        value = (target_a if name == TARGET else a)
        if value is None:
            raise RuntimeError("NXDOMAIN")
        return set(value)
    monkeypatch.setattr(workspaces, "_a_records", a_of)


# --------------------------------------------------------------------------
# The defect itself
# --------------------------------------------------------------------------


class TestOwnershipAloneIsNotLive:
    def test_the_txt_record_alone_does_not_make_it_live(self, db_session, ws,
                                                        test_user, monkeypatch):
        """THE BUG. Before this, `verified` came back True here and the
        customer was told the domain was done."""
        _dns(monkeypatch, txt=["other", "tok-123"])
        out = workspaces.verify_domain(db_session, _ctx(db_session, ws, test_user))
        assert out["ownership_verified"] is True
        assert out["routing_verified"] is False
        assert out["live"] is False
        assert out["status"] == workspaces.STATUS_OWNERSHIP_ONLY

    def test_it_says_what_is_missing(self, db_session, ws, test_user, monkeypatch):
        _dns(monkeypatch, txt=["tok-123"])
        out = workspaces.verify_domain(db_session, _ctx(db_session, ws, test_user))
        assert "CNAME" in out["problem"]
        assert "cannot load" in out["problem"]

    def test_both_records_are_still_offered_after_ownership_passes(
            self, db_session, ws, test_user, monkeypatch):
        """The UI hid the instructions once ownership passed, so the second
        record was never shown. The records are returned whatever the
        status, each carrying its own `ok`."""
        _dns(monkeypatch, txt=["tok-123"])
        out = workspaces.verify_domain(db_session, _ctx(db_session, ws, test_user))
        by_purpose = {r["purpose"]: r for r in out["records"]}
        assert set(by_purpose) == {"ownership", "routing"}
        assert by_purpose["ownership"]["ok"] is True
        assert by_purpose["routing"]["ok"] is False
        assert by_purpose["routing"]["type"] == "CNAME"
        assert by_purpose["routing"]["name"] == DOMAIN
        assert by_purpose["routing"]["value"] == TARGET

    def test_routing_alone_is_not_live_either(self, db_session, ws, test_user,
                                              monkeypatch):
        _dns(monkeypatch, txt=["nothing-of-ours"], cname=TARGET)
        out = workspaces.verify_domain(db_session, _ctx(db_session, ws, test_user))
        assert out["status"] == workspaces.STATUS_ROUTING_ONLY
        assert out["live"] is False
        assert "TXT" in out["problem"]

    def test_both_together_are_live(self, db_session, ws, test_user, monkeypatch):
        _dns(monkeypatch, txt=["tok-123"], cname=TARGET)
        out = workspaces.verify_domain(db_session, _ctx(db_session, ws, test_user))
        assert out["status"] == workspaces.STATUS_LIVE
        assert out["live"] is True
        assert out["problem"] == ""
        assert all(r["ok"] for r in out["records"])


# --------------------------------------------------------------------------
# The deployment has to have somewhere to point
# --------------------------------------------------------------------------


class TestAnUnconfiguredDeployment:
    def test_no_target_means_the_feature_is_not_set_up(self, db_session, ws,
                                                       test_user, monkeypatch):
        """Production had `WHITE_LABEL_CNAME_TARGET` empty, so there was no
        address to give a customer at all — and the old code silently
        skipped the CNAME check instead of saying so."""
        monkeypatch.setattr(settings, "white_label_cname_target", "")
        _dns(monkeypatch, txt=["tok-123"])
        out = workspaces.verify_domain(db_session, _ctx(db_session, ws, test_user))
        assert out["status"] == workspaces.STATUS_NOT_CONFIGURED
        assert out["live"] is False
        assert "WHITE_LABEL_CNAME_TARGET" in out["problem"]

    def test_no_routing_record_is_offered_with_no_target(self, db_session, ws,
                                                         test_user, monkeypatch):
        """Asking a customer to CNAME a domain at nothing is worse than
        saying the feature is not set up here."""
        monkeypatch.setattr(settings, "white_label_cname_target", "")
        records = workspaces.domain_records(ws)
        assert [r["purpose"] for r in records] == ["ownership"]


# --------------------------------------------------------------------------
# Routing, measured honestly
# --------------------------------------------------------------------------


class TestRoutingDetection:
    def test_a_flattened_record_counts_when_the_addresses_match(
            self, db_session, ws, test_user, monkeypatch):
        """Some providers answer an ALIAS/ANAME with A records and no CNAME
        to read. Matching addresses is still proof the host reaches us."""
        _dns(monkeypatch, txt=["tok-123"], cname=None,
             a=["203.0.113.7"], target_a=["203.0.113.7"])
        out = workspaces.verify_domain(db_session, _ctx(db_session, ws, test_user))
        assert out["routing_verified"] is True

    def test_a_host_pointing_somewhere_else_is_not_routed(self, db_session, ws,
                                                          test_user, monkeypatch):
        _dns(monkeypatch, txt=["tok-123"], cname="someone-else.example.com",
             a=["198.51.100.9"], target_a=["203.0.113.7"])
        out = workspaces.verify_domain(db_session, _ctx(db_session, ws, test_user))
        assert out["routing_verified"] is False

    def test_a_host_that_does_not_resolve_at_all_is_not_routed(
            self, db_session, ws, test_user, monkeypatch):
        """The live customer case: the hostname had no A record and no
        CNAME, so nothing could load there."""
        _dns(monkeypatch, txt=["tok-123"], cname=None, a=None, target_a=["203.0.113.7"])
        out = workspaces.verify_domain(db_session, _ctx(db_session, ws, test_user))
        assert out["routing_verified"] is False
        assert out["status"] == workspaces.STATUS_OWNERSHIP_ONLY


# --------------------------------------------------------------------------
# What is remembered, and what is not
# --------------------------------------------------------------------------


class TestPersistence:
    def test_a_failed_check_never_clears_what_was_proven(self, db_session, ws,
                                                         test_user, monkeypatch):
        """DNS is the customer's and a timeout is not evidence a record was
        withdrawn. Only changing the domain invalidates these."""
        _dns(monkeypatch, txt=["tok-123"], cname=TARGET)
        workspaces.verify_domain(db_session, _ctx(db_session, ws, test_user))
        assert ws.domain_routing_verified_at is not None

        _dns(monkeypatch, txt=[], cname=None, a=None)
        out = workspaces.verify_domain(db_session, _ctx(db_session, ws, test_user))
        assert out["live"] is True

    def test_changing_the_domain_clears_both(self, db_session, ws, test_user,
                                             monkeypatch):
        _dns(monkeypatch, txt=["tok-123"], cname=TARGET)
        workspaces.verify_domain(db_session, _ctx(db_session, ws, test_user))
        workspaces.update_branding(db_session, _ctx(db_session, ws, test_user),
                                   {"custom_domain": "other.acme.dev"})
        assert ws.domain_verified_at is None
        assert ws.domain_routing_verified_at is None


class TestOnlyALiveHostIsServed:
    def test_an_ownership_only_domain_is_not_branded(self, db_session, ws,
                                                     test_user, monkeypatch):
        """Before this, ownership alone served the branded page."""
        _dns(monkeypatch, txt=["tok-123"])
        workspaces.verify_domain(db_session, _ctx(db_session, ws, test_user))
        assert workspaces.branding_for_host(db_session, DOMAIN)["brand_name"] == "Vectorae"

    def test_a_live_domain_is_branded(self, db_session, ws, test_user, monkeypatch):
        _dns(monkeypatch, txt=["tok-123"], cname=TARGET)
        workspaces.verify_domain(db_session, _ctx(db_session, ws, test_user))
        assert workspaces.branding_for_host(db_session, DOMAIN)["brand_name"] == "Acme Growth"


class TestTheApiShape:
    def test_the_branding_payload_separates_the_two(self, db_session, ws,
                                                    test_user, monkeypatch):
        _dns(monkeypatch, txt=["tok-123"])
        workspaces.verify_domain(db_session, _ctx(db_session, ws, test_user))
        out = workspaces.branding_out(ws, private=True)
        assert out["domain_verified"] is True        # ownership, as it always meant
        assert out["domain_routing_verified"] is False
        assert out["domain_live"] is False
        assert out["domain_status"] == workspaces.STATUS_OWNERSHIP_ONLY
        assert len(out["domain_records"]) == 2

    def test_the_old_fields_are_still_there(self, db_session, ws, test_user):
        """A client written against the old shape must not break."""
        out = workspaces.branding_out(ws, private=True)
        assert out["verification_record"]["name"] == TOKEN_NAME
        assert out["cname_target"] == TARGET
