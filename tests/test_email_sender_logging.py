"""What the transactional-email gateway writes to the log (R-S5).

`send_email` logged `to=<address> subject=<subject>` at INFO on every send,
and these emails are verification links, reset links and one-time codes. It
now logs a keyed reference to the recipient and the provider's message id:
no address, no subject, no body. The console transport still prints the whole
message -- that is what it is for -- and is refused in production.

Both loggers are read: the standard `logging` records (caplog) and the
structlog events (the capture tests/test_two_step.py uses), because either
could carry a field. Synthetic addresses only.
"""

from __future__ import annotations

import logging

import httpx
import pytest
import structlog

from app.config import settings
from app.core import production_guard
from app.services import email_sender
from app.services.email_sender import EmailSendError, recipient_ref, send_email

ADDRESS = "Pat.Example@Customer.Example.com"
SUBJECT = "Your sign-in code is 481516"
TEXT = "Your code is 481516. Or open https://app.example.com/verify?token=tok-2342"
HTML = "<p>Your code is <b>481516</b></p>"
#: Nothing of the message may appear in a log line.
PRIVATE = ("customer.example.com", "pat.example", "481516", "tok-2342", "sign-in code")


@pytest.fixture()
def logs(caplog):
    """Every line either logger emitted during the test, lower-cased -- and,
    when the test is over, the assertion that none carries anything private."""
    lines: list[str] = []
    with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
        yield lines
        lines.extend(record.getMessage().lower() for record in caplog.get_records("call"))
        lines.extend(repr(event).lower() for event in events)
    assert lines, "the send logged nothing at all"
    _assert_nothing_private(lines)


def _send():
    return send_email(to=ADDRESS, subject=SUBJECT, html=HTML, text=TEXT)


def _assert_nothing_private(lines: list[str]) -> None:
    for line in lines:
        assert "@" not in line, line
        for fragment in PRIVATE:
            assert fragment not in line, f"{fragment!r} in a log line: {line}"


class TestWhatASendLogs:
    def test_the_memory_transport_logs_no_address_subject_or_body(
            self, monkeypatch, mailbox, logs):
        monkeypatch.setattr(settings, "email_provider", "memory")

        _send()

        assert [m["to"] for m in mailbox] == [ADDRESS], "the mail itself is unchanged"
        assert mailbox[0]["subject"] == SUBJECT and mailbox[0]["text"] == TEXT

    def test_the_line_carries_a_reference_instead(self, monkeypatch, mailbox, caplog):
        monkeypatch.setattr(settings, "email_provider", "memory")
        with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
            message_id = _send()

        lines = ([record.getMessage().lower() for record in caplog.records]
                 + [repr(event).lower() for event in events])
        _assert_nothing_private(lines)
        sent = [line for line in lines if line.startswith("email sent")]
        assert sent == [f"email sent provider=memory recipient={recipient_ref(ADDRESS)} "
                        f"message_id={message_id}"]

    def test_a_delivering_transport_logs_no_address_subject_or_body(
            self, monkeypatch, caplog):
        """The production path (resend): same rule at INFO."""
        monkeypatch.setattr(settings, "email_provider", "resend")
        monkeypatch.setattr(settings, "resend_api_key", "not-a-real-key")
        monkeypatch.setattr(settings, "email_from", "noreply@leadpilot.dev")
        posted: list[dict] = []

        def post(url, json, headers, timeout):
            posted.append(json)
            return httpx.Response(200, json={"id": "prov-123"})

        monkeypatch.setattr(email_sender.httpx, "post", post)
        with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
            assert _send() == "prov-123"

        assert posted[0]["to"] == [ADDRESS] and posted[0]["subject"] == SUBJECT
        ours = [r.getMessage().lower() for r in caplog.records
                if r.name == "app.services.email_sender"]
        _assert_nothing_private(ours + [repr(event).lower() for event in events])
        assert any("message_id=prov-123" in line for line in ours)


class TestTheReference:
    def test_it_is_stable_and_ignores_case_and_spaces(self):
        assert recipient_ref(ADDRESS) == recipient_ref(f"  {ADDRESS.lower()} ")
        assert recipient_ref(ADDRESS) == recipient_ref(ADDRESS)

    def test_it_is_short_and_shows_nothing_of_the_address(self):
        ref = recipient_ref(ADDRESS)
        assert ref.startswith("rcpt:") and len(ref) == len("rcpt:") + 12
        assert "@" not in ref and "pat" not in ref and "customer" not in ref

    def test_different_people_get_different_references(self):
        assert recipient_ref("a@example.com") != recipient_ref("b@example.com")

    def test_it_is_keyed_so_a_guess_cannot_be_confirmed_without_the_key(self, monkeypatch):
        """A bare hash of an address is confirmed by hashing a guess. This one
        changes with the deployment's signing key."""
        import hashlib

        from app.services import auth

        before = recipient_ref(ADDRESS)
        assert hashlib.sha256(ADDRESS.lower().encode()).hexdigest()[:12] not in before
        monkeypatch.setattr(auth, "_secret", lambda: "another-deployments-signing-key")
        assert recipient_ref(ADDRESS) != before

    def test_no_address_and_no_key_never_raise(self, monkeypatch):
        from app.services import auth

        assert recipient_ref(None) == recipient_ref("") == email_sender.NO_RECIPIENT_REF

        def broken():
            raise RuntimeError("no key")

        monkeypatch.setattr(auth, "_secret", broken)
        assert recipient_ref(ADDRESS) == email_sender.NO_RECIPIENT_REF


class TestTheConsoleTransport:
    def test_it_still_shows_the_mail_to_a_developer(self, monkeypatch, caplog):
        monkeypatch.setattr(settings, "email_provider", "console")
        monkeypatch.setenv("APP_ENV", "development")
        with caplog.at_level(logging.DEBUG):
            _send()

        shown = [r for r in caplog.records if "EMAIL NOT SENT" in r.getMessage()]
        assert len(shown) == 1 and shown[0].levelno == logging.WARNING
        assert ADDRESS in shown[0].getMessage() and "481516" in shown[0].getMessage()
        # The gateway's own INFO line still names nobody.
        info = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
        _assert_nothing_private([line.lower() for line in info])

    @pytest.mark.parametrize("env", sorted(production_guard._PRODUCTION_ENVS))
    def test_it_is_refused_in_production_and_logs_nothing(self, monkeypatch, caplog, env):
        monkeypatch.setattr(settings, "email_provider", "console")
        monkeypatch.setenv("APP_ENV", env)
        with caplog.at_level(logging.DEBUG), pytest.raises(EmailSendError,
                                                           match="refused in production"):
            _send()

        _assert_nothing_private([r.getMessage().lower() for r in caplog.records])

    def test_production_start_up_refuses_it_too(self):
        """The start-up guard (sealed tests/test_production_guard.py pins the
        behaviour); this pins that the two lists agree."""
        assert "console" in production_guard._UNDELIVERABLE_EMAIL_PROVIDERS
