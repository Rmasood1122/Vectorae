"""The bytes Vectorae actually sends to Stripe.

Production 2026-11-05: every live checkout failed with HTTP 500
("TypeError: expected a bytes-like object, tuple found") because
stripe_billing._request handed httpx a LIST of form pairs as `data=`;
httpx accepts only a dict there and streamed the tuples as raw body bytes.
Every other billing test replaces _request wholesale, so the encoding
never ran under test. These run the real _request through httpx with a
MockTransport standing in for api.stripe.com: no network.
"""

from urllib.parse import parse_qsl

import httpx
import pytest

from app.config import settings
from app.integrations import stripe_billing


@pytest.fixture()
def stripe_server(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        request.read()
        seen.append(request)
        if request.url.path == "/v1/customers":
            return httpx.Response(200, json={"id": "cus_test_1"})
        if request.url.path == "/v1/checkout/sessions":
            return httpx.Response(200, json={"id": "cs_test_1", "url": "https://checkout.example/x"})
        if request.url.path.startswith("/v1/subscriptions/"):
            return httpx.Response(200, json={"id": "sub_test_1", "status": "active"})
        return httpx.Response(404, json={"error": {"message": "no such route"}})

    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test_fake_for_wire_test")
    monkeypatch.setattr(stripe_billing, "_http", lambda: httpx.Client(
        base_url="https://api.stripe.test", transport=httpx.MockTransport(handler)))
    return seen


def test_create_customer_sends_a_form_body(stripe_server):
    out = stripe_billing.create_customer(email="buyer@example.com", user_id="u-1")
    assert out["id"] == "cus_test_1"
    req = stripe_server[0]
    assert req.method == "POST"
    assert req.headers["content-type"] == "application/x-www-form-urlencoded"
    assert dict(parse_qsl(req.content.decode())) == {
        "email": "buyer@example.com", "metadata[user_id]": "u-1"}


def test_nested_and_list_keys_survive_encoding(stripe_server):
    tier = {"id": "growth", "name": "Growth", "price_cents": 34_900}
    stripe_billing.create_subscription_checkout(
        customer_id="cus_test_1", user_id="u-1", tier=tier, trial_days=14,
        success_url="https://www.example.com/settings?billing=success",
        cancel_url="https://www.example.com/pricing?checkout=cancelled")
    pairs = parse_qsl(stripe_server[0].content.decode())
    body = dict(pairs)
    assert body["mode"] == "subscription"
    assert body["line_items[0][price_data][unit_amount]"] == "34900"
    assert body["line_items[0][price_data][recurring][interval]"] == "month"
    assert body["success_url"] == "https://www.example.com/settings?billing=success"


def test_a_stripe_error_is_a_stripe_error_not_a_crash(stripe_server, monkeypatch):
    with pytest.raises(stripe_billing.StripeError, match="404"):
        stripe_billing._request("POST", "/v1/nope", {"a": 1})


def test_a_bodyless_call_sends_no_body(stripe_server):
    stripe_billing._request("POST", "/v1/customers")
    assert stripe_server[0].content == b""
    assert "content-type" not in stripe_server[0].headers


# --------------------------------------------------------------------------
# Billing hold: pausing and resuming collection
# (docs/features/billing-hold.md)
#
# These two carry the whole "stop the payment" half of the feature, and
# tests/test_billing_hold.py monkeypatches BOTH of them -- so without the
# bytes asserted here, nothing proves Stripe would accept either request.
# That is the exact gap this file was created for (see the module docstring).
# --------------------------------------------------------------------------

def test_pause_collection_sends_behavior_void_and_cancels_nothing(stripe_server):
    """`void` is what leaves the subscription ACTIVE while raising no invoice,
    so the account keeps its plan and keeps working."""
    stripe_billing.pause_collection("sub_test_1")

    request = stripe_server[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/subscriptions/sub_test_1"
    body = dict(parse_qsl(request.content.decode(), keep_blank_values=True))
    assert body["pause_collection[behavior]"] == "void"
    # A hold must not cancel: cancelling takes the plan away, which is the
    # suspension this feature exists NOT to be.
    assert "cancel_at_period_end" not in body
    assert body.get("status") != "canceled"


def test_resume_collection_sends_pause_collection_EMPTY_not_an_omitted_key(stripe_server):
    """Stripe clears the pause when the field arrives empty. An OMITTED key
    means "leave it as it is", so a dropped empty value would leave the
    customer paused for ever after the hold was released -- silently, because
    the call still answers 200."""
    stripe_billing.resume_collection("sub_test_1")

    request = stripe_server[0]
    assert request.method == "POST"
    body_text = request.content.decode()
    # keep_blank_values: parse_qsl DROPS "k=" by default, which would hide
    # exactly the bug this test is here to catch.
    body = dict(parse_qsl(body_text, keep_blank_values=True))
    assert "pause_collection" in body, f"the key must be on the wire: {body_text!r}"
    assert body["pause_collection"] == ""
    # And it is sent as the bare key, not as a nested object.
    assert "pause_collection[" not in body_text
