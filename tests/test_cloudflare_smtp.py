"""app/services/cloudflare_smtp.py: the Cloudflare SMTP connection payload.

Pins the fixed host, port, username and TLS mode, that the token is passed
through unchanged, and that a bad address or an empty token is refused
without echoing the secret. Offline and deterministic (R-G6).
"""

from __future__ import annotations

import pytest

from app.services import cloudflare_smtp as cf


def test_the_payload_uses_cloudflare_implicit_tls_on_465() -> None:
    body = cf.cloudflare_smtp_account(sender_email="ops@example.com", api_token="tok-123")

    assert body["smtp_host"] == "smtp.mx.cloudflare.net"
    assert body["smtp_port"] == 465
    assert body["smtp_username"] == "api_token"
    assert body["use_tls"] is False, "False is implicit TLS (SMTP_SSL) in this model"


def test_the_token_is_the_password_and_the_sender_is_the_address() -> None:
    body = cf.cloudflare_smtp_account(sender_email="  ops@example.com ",
                                      api_token=" tok-123 ")

    assert body["smtp_password"] == "tok-123"
    assert body["email_address"] == "ops@example.com"


@pytest.mark.parametrize("bad", ["", "not-an-email", "a@b", "a b@example.com"])
def test_a_malformed_sender_is_refused(bad: str) -> None:
    with pytest.raises(cf.CloudflareSmtpError):
        cf.cloudflare_smtp_account(sender_email=bad, api_token="tok-123")


def test_an_empty_token_is_refused_without_echoing_anything() -> None:
    with pytest.raises(cf.CloudflareSmtpError) as refused:
        cf.cloudflare_smtp_account(sender_email="ops@example.com", api_token="   ")

    assert "required" in str(refused.value)
    assert "ops@example.com" not in str(refused.value)


def test_the_token_never_appears_in_a_refusal() -> None:
    with pytest.raises(cf.CloudflareSmtpError) as refused:
        cf.cloudflare_smtp_account(sender_email="bad address", api_token="SECRET-TOKEN")

    assert "SECRET-TOKEN" not in str(refused.value)
