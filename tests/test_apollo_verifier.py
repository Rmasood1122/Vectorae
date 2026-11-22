"""Apollo as the email verifier — the fallback when Hunter's quota is gone.

Hunter was the ONLY registered verifier, so its HTTP 429 made every lead
permanently unverifiable and nothing could be mailed. These tests pin the
status mapping, which is the part that decides whether a real person gets a
real email, and the deliberate refusal to treat a GUESSED address as
mailable. Spec: docs/features/apollo-email-verifier.md.

Offline (R-G6): httpx.MockTransport, no network, no credit spent.
"""

from __future__ import annotations

import httpx
import pytest

from app.db.models import LeadStatus
from app.integrations.apollo import ApolloEmailVerifier
from app.integrations.base import EmailVerificationStatus, get_email_verifier


def make_verifier(fake_redis, handler) -> ApolloEmailVerifier:
    return ApolloEmailVerifier(
        api_key="test-apollo-key",
        redis=fake_redis,
        http=httpx.Client(base_url="https://api.apollo.io/api/v1",
                          transport=httpx.MockTransport(handler)),
        sleep=lambda s: None,
    )


def _responds(person: dict | None):
    def handler(request):
        return httpx.Response(200, json={"person": person})
    return handler


class TestRegistered:
    def test_apollo_is_now_a_choosable_verifier(self):
        """The whole point: before this, get_email_verifier('apollo') raised
        and Hunter's billing could stop the product."""
        assert get_email_verifier("apollo", api_key="k").provider == "apollo"

    def test_hunter_is_still_registered(self):
        assert get_email_verifier("hunter", api_key="k").provider == "hunter"


class TestStatusMapping:
    @pytest.mark.parametrize("apollo_status,expected,lead", [
        ("verified", EmailVerificationStatus.DELIVERABLE, LeadStatus.VERIFIED),
        ("guessed", EmailVerificationStatus.RISKY, LeadStatus.FLAGGED),
        ("bounced", EmailVerificationStatus.UNDELIVERABLE, LeadStatus.DROPPED),
        ("invalid", EmailVerificationStatus.UNDELIVERABLE, LeadStatus.DROPPED),
        ("unavailable", EmailVerificationStatus.UNKNOWN, LeadStatus.FLAGGED),
        ("pending_manual_fulfillment", EmailVerificationStatus.UNKNOWN, LeadStatus.FLAGGED),
    ])
    def test_each_apollo_status(self, fake_redis, apollo_status, expected, lead):
        verifier = make_verifier(fake_redis, _responds({"email_status": apollo_status}))
        result = verifier.verify("someone@example.com")
        assert result.status is expected
        assert result.lead_status is lead

    def test_only_verified_is_mailable(self, fake_redis):
        """A guessed address is a PATTERN. Treating it as deliverable is what
        drives the bounce rate, and bounces above ~3% pause the campaign."""
        guessed = make_verifier(fake_redis, _responds({"email_status": "guessed"}))
        assert guessed.verify("a@example.com").lead_status is not LeadStatus.VERIFIED

    @pytest.mark.parametrize("person", [
        {},                                   # Apollo holds no such person
        {"email_status": None},
        {"email_status": ""},
        {"email_status": "something_new"},    # a value Apollo adds later
        None,                                 # no person key at all
    ])
    def test_anything_unrecognised_fails_closed(self, fake_redis, person):
        verifier = make_verifier(fake_redis, _responds(person))
        result = verifier.verify("someone@example.com")
        assert result.status is EmailVerificationStatus.UNKNOWN
        assert result.lead_status is LeadStatus.FLAGGED   # never VERIFIED

    def test_case_and_whitespace_do_not_decide_mailability(self, fake_redis):
        verifier = make_verifier(fake_redis, _responds({"email_status": "  VERIFIED "}))
        assert verifier.verify("a@example.com").lead_status is LeadStatus.VERIFIED


class TestFindEmail:
    def test_returns_the_address(self, fake_redis):
        verifier = make_verifier(fake_redis, _responds({"email": "dana@acme.com"}))
        assert verifier.find_email("Dana Okafor", "acme.com") == "dana@acme.com"

    def test_a_locked_placeholder_is_not_an_address(self, fake_redis):
        verifier = make_verifier(
            fake_redis, _responds({"email": "email_not_unlocked@domain.com"}))
        assert verifier.find_email("Dana Okafor", "acme.com") is None

    @pytest.mark.parametrize("name,domain", [("", "acme.com"), ("Dana", ""), ("", "")])
    def test_no_call_without_both_parts(self, fake_redis, name, domain):
        def handler(request):                      # pragma: no cover - must not run
            raise AssertionError("a credit was spent with nothing to look up")
        verifier = make_verifier(fake_redis, handler)
        assert verifier.find_email(name, domain) is None
