"""No recipient address, subject or body in any log line (R-S5).

CLAUDE.md: "never log secrets, tokens, message bodies or lead PII". The
transactional-mail gateway was fixed first (tests/test_email_sender_logging.py);
the rest of app/ still logged addresses -- the verification and reset failure
lines, `by=<administrator's address>` on every admin action, the SMTP
refusal, the bulk import's "Created lead <address>", the invitation failure.

Two guards, because each sees what the other cannot:

1. `TestNoLogCallNamesMail` reads app/ as an AST and fails on a logger call
   whose arguments reference something NAMED like an address, a subject or a
   body. It catches a leak on a path no test drives; it cannot see a leak
   through a variable with an innocent name or through an exception's text.
2. `TestTheFlowsLogNoMail` drives the real flows through the memory
   transport and reads every record both loggers emitted (caplog for the
   standard library, structlog's capture for key=value fields).

Synthetic addresses only.
"""

from __future__ import annotations

import ast
import logging
import pathlib
import re

import pytest
import structlog
from sqlalchemy import select

from app.config import settings
from app.db import models as m
from app.services import email_sender
from app.services.email_sender import EmailSendError, recipient_ref
from tests.conftest import NOW, auth_headers

APP = pathlib.Path(__file__).resolve().parents[1] / "app"

# --------------------------------------------------------------------------
# 1. The static guard
# --------------------------------------------------------------------------

LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical",
               "log", "msg"}
#: What a logger is called: `logger`, `log`, `_log`, `self._logger`,
#: `logging`, and the console transport's `_dev_console_logger()`.
LOGGER_NAME = re.compile(r"(^|_)(log|logger|logging)$|^getLogger$|^get_logger$", re.I)

#: A leaf name that means "this is an address, a subject, a body or a
#: person's name or number". Judged on the LAST name of an attribute chain:
#: `user.email` is flagged, `body.plan` (a request model's field) is not.
SENSITIVE = re.compile(
    r"(^|_)(email|emails|recipient|recipients|rcpt|addr|address|addresses|subject|"
    r"body|html|text|snippet|preview|to|reply_to|sender|full_name|first_name|"
    r"last_name|phone|phones|msisdn)(_|$)", re.I)
#: Names that match the pattern and are not mail: (leaf name) -> why.
NOT_MAIL = {
    "ip_address": "a network address (and none is logged with one today)",
    "DAILY_EMAIL_LIMIT": "a constant: how many reset emails one account may be sent a day",
    "phone_number_id": "the telephony provider's id for a number, not the number",
}
#: structlog fields that say "this value is an address / subject / body".
SENSITIVE_KEYWORDS = {"email", "to", "recipient", "recipients", "address", "subject",
                      "body", "html", "text", "phone", "full_name", "name_and_email"}
#: Calls whose RESULT is safe whatever goes in: a keyed reference, a mask, a
#: size, a type. The argument is not read as logged.
SAFE_WRAPPERS = {"recipient_ref", "mask_phone", "len", "type", "bool", "isinstance"}

#: (file under app/, leaf name) -> why this one is not a leak. Every entry is
#: a decision, with its reason; an entry that no longer matches anything
#: fails the test, so the list cannot rot.
ALLOWED: dict[tuple[str, str], str] = {
    ("services/email_sender.py", "to"):
        "the console transport: a developer tool whose whole purpose is to print the "
        "mail. Its own logger (DEV_CONSOLE_LOGGER), stdout only, never propagated, used "
        "only when APP_ENV is a development value, refused in production "
        "(tests/test_email_sender_logging.py TestTheConsoleTransport)",
    ("services/email_sender.py", "subject"): "the console transport, as above",
    ("services/email_sender.py", "text"): "the console transport, as above",
    ("integrations/zoom.py", "text"):
        "Zoom's OAuth token endpoint refusing OUR credentials: an error document "
        "about the app, with no recipient, subject or body in the request or the reply",
    ("services/embeddings_client.py", "text"):
        "Voyage refusing an embeddings request: the provider's error document "
        "(status and reason); Voyage does not echo the input back",
}


def _callee_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call):
        return _callee_name(node.func)
    return ""


def _is_log_call(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in LOG_METHODS
            and bool(LOGGER_NAME.search(_callee_name(node.func.value))))


def _leaves(node: ast.AST):
    """The names an expression would PRINT: the last name of each attribute
    chain, bare variables, constant subscript keys. Nothing inside a safe
    wrapper, and not the object a field is read from."""
    if isinstance(node, ast.Call):
        if _callee_name(node.func) in SAFE_WRAPPERS:
            return
        if isinstance(node.func, ast.Attribute):     # x.strip(), x.lower(), ", ".join(x)
            yield from _leaves(node.func.value)
        for arg in node.args:
            yield from _leaves(arg)
        for keyword in node.keywords:
            yield from _leaves(keyword.value)
        return
    if isinstance(node, ast.Attribute):
        yield node.attr
        if not isinstance(node.value, (ast.Name, ast.Attribute)):
            yield from _leaves(node.value)
        return
    if isinstance(node, ast.Name):
        yield node.id
        return
    if isinstance(node, ast.Subscript):
        key = node.slice
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            yield key.value                          # row["email"]
        else:
            yield from _leaves(node.value)           # text[:80]
        return
    if isinstance(node, ast.Constant):
        return
    for child in ast.iter_child_nodes(node):
        yield from _leaves(child)


def _sensitive(name: str) -> bool:
    return bool(SENSITIVE.search(name)) and name not in NOT_MAIL


def scan(source: str) -> list[tuple[int, str]]:
    """(line, leaf name) for every logger call argument named like mail."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if not _is_log_call(node):
            continue
        names: set[str] = set()
        for arg in node.args:
            names.update(name for name in _leaves(arg) if _sensitive(name))
        for keyword in node.keywords:
            if (keyword.arg in SENSITIVE_KEYWORDS
                    and not (isinstance(keyword.value, ast.Call)
                             and _callee_name(keyword.value.func) in SAFE_WRAPPERS)
                    and not isinstance(keyword.value, ast.Constant)):
                names.add(keyword.arg)
            names.update(name for name in _leaves(keyword.value) if _sensitive(name))
        found.extend((node.lineno, name) for name in sorted(names))
    return found


def _hits() -> dict[tuple[str, str], list[int]]:
    hits: dict[tuple[str, str], list[int]] = {}
    for path in sorted(APP.rglob("*.py")):
        for line, name in scan(path.read_text()):
            hits.setdefault((path.relative_to(APP).as_posix(), name), []).append(line)
    return hits


class TestNoLogCallNamesMail:
    def test_no_logger_call_in_app_is_handed_an_address_a_subject_or_a_body(self):
        leaks = {f"app/{file}:{lines} logs `{name}`"
                 for (file, name), lines in _hits().items() if (file, name) not in ALLOWED}
        assert not leaks, (
            "logger calls that reference an address, a subject, a body or a person's "
            "name or number. Log an id, or email_sender.recipient_ref(address) -- or, if "
            "it truly is not mail, add it to ALLOWED with the reason:\n  "
            + "\n  ".join(sorted(leaks)))

    def test_every_allowed_entry_still_matches_a_call_and_says_why(self):
        hits = _hits()
        stale = sorted(key for key in ALLOWED if key not in hits)
        assert stale == [], f"ALLOWED entries that match no logger call any more: {stale}"
        assert all(len(reason) > 30 for reason in ALLOWED.values())

    @pytest.mark.parametrize("call", [
        'logger.error("verification email FAILED for %s: %s", user.email, exc)',
        'logger.info("admin.user_suspended", user_id=user_id, by=admin.email)',
        'logger.info(f"Row {row.row_number}: Created lead {email}")',
        'logger.warning("smtp: recipient refused %s: %s", message.to_address, exc)',
        'log.info("sent", to=address)',
        'logger.info("sent", email=who)',
        'self._logger.warning("reply from %s", from_address)',
        'logger.info("reason %r", text[:80])',
        'logger.info("lead %s", row["email"])',
        'logger.info("subject=%s", message.subject.strip())',
        'logging.getLogger("x").info("to %s", lead.full_name)',
        'logger.exception("could not email the invitation to %s", email)',
    ])
    def test_the_scan_catches_the_shapes_that_leaked(self, call):
        assert scan(call), call

    @pytest.mark.parametrize("call", [
        'logger.info("email sent recipient=%s", recipient_ref(to))',
        'logger.info("admin.plan_updated", plan=body.plan, by=str(admin.id))',
        'logger.warning("SMS to %s (%d chars)", mask_phone(to), len(body))',
        'logger.info("lead %s changed", lead.id)',
        'logger.warning("failed: %s", type(exc).__name__)',
        'logger.info("email verification is required")',
        'logger.info("row", error=str(exc), email_count=3)',
        'result.info("not a logger", user.email)',
    ])
    def test_the_scan_leaves_safe_calls_alone(self, call):
        assert scan(call) == [], call


# --------------------------------------------------------------------------
# 2. The behavioural guard
# --------------------------------------------------------------------------

PERSON = "Morgan.Vale@Synthetic-Customer.Example.com"
INVITEE = "Robin.Quill@Synthetic-Agency.Example.com"
PASSWORD = "A-long-synthetic-passphrase-91"


class Records:
    """Every line both loggers emitted, lower-cased."""

    def __init__(self, caplog, events):
        self._caplog, self._events = caplog, events

    def lines(self) -> list[str]:
        out = []
        for record in self._caplog.records:
            out.append(record.getMessage().lower())
            if record.exc_text:
                out.append(record.exc_text.lower())
            if record.exc_info:
                out.append(repr(record.exc_info[1]).lower())
        out.extend(repr(event).lower() for event in self._events)
        return out

    def assert_free_of(self, *fragments: str) -> None:
        # Prove both captures are live before trusting an absence.
        logging.getLogger("app.capture_check").info("capture-check-stdlib")
        structlog.get_logger("capture_check").info("capture-check-structlog")
        lines = self.lines()
        assert any("capture-check-stdlib" in line for line in lines)
        assert any("capture-check-structlog" in line for line in lines)
        for fragment in fragments:
            needle = fragment.lower()
            assert needle, "an empty fragment proves nothing"
            for line in lines:
                assert needle not in line, f"{fragment!r} in a log line: {line[:400]}"


@pytest.fixture()
def records(caplog, monkeypatch):
    monkeypatch.setattr(settings, "email_provider", "memory")
    with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
        yield Records(caplog, events)


def _address_parts(address: str) -> tuple[str, ...]:
    local, domain = address.lower().split("@")
    return (address.lower(), local, domain)


class TestTheFlowsLogNoMail:
    def test_a_sign_up(self, client, mailbox, records):
        response = client.post("/auth/signup", json={"email": PERSON, "password": PASSWORD})

        assert response.status_code == 201, response.text
        assert [mail["to"].lower() for mail in mailbox] == [PERSON.lower()]
        records.assert_free_of(*_address_parts(PERSON), mailbox[0]["subject"],
                               mailbox[0]["text"][:60])
        assert any(recipient_ref(PERSON) in line for line in records.lines()), \
            "the send is still findable, by reference"

    def test_a_verification_email_that_fails_to_send(self, client, records, monkeypatch):
        """The provider's refusal QUOTES the address; the log line must not."""
        import httpx

        monkeypatch.setattr(settings, "email_provider", "resend")
        monkeypatch.setattr(settings, "resend_api_key", "not-a-real-key")
        monkeypatch.setattr(settings, "email_from", "noreply@leadpilot.dev")
        monkeypatch.setattr(email_sender.httpx, "post", lambda *a, **k: httpx.Response(
            422, json={"name": "validation_error", "statusCode": 422,
                       "message": f"Invalid `to` field: {PERSON} (subject: Confirm it)"}))

        response = client.post("/auth/signup", json={"email": PERSON, "password": PASSWORD})

        assert response.status_code == 201 and \
            response.json()["verification_email_sent"] is False
        failed = [line for line in records.lines() if "verification email failed" in line]
        assert len(failed) == 1, "the failure is still logged, and greppable"
        assert recipient_ref(PERSON) in failed[0] and "http 422" in failed[0] \
            and "validation_error" in failed[0]
        records.assert_free_of(*_address_parts(PERSON), "confirm it", "invalid `to`")

    def test_a_password_reset_request(self, client, db_session, mailbox, records):
        from app.services.auth import hash_password

        db_session.add(m.User(email=PERSON.lower(), email_verified=True,
                              password_hash=hash_password(PASSWORD)))
        db_session.commit()

        response = client.post("/auth/password-reset/request", json={"email": PERSON})

        assert response.status_code in (200, 202), response.text
        assert [mail["to"].lower() for mail in mailbox] == [PERSON.lower()]
        records.assert_free_of(*_address_parts(PERSON), mailbox[0]["subject"],
                               mailbox[0]["text"][:60])

    @pytest.mark.parametrize("failure", [
        EmailSendError("smtp send failed: SMTPRecipientsRefused (SMTP 550)"),
        RuntimeError(f"relay said: no such user {PERSON}"),
    ], ids=["transport-error", "unexpected-error"])
    def test_a_password_reset_email_that_fails_to_send(self, records, monkeypatch, failure):
        from app.api import auth as auth_api
        from app.services import password_reset

        def refuse(email, raw):
            raise failure

        monkeypatch.setattr(password_reset, "send_link", refuse)

        auth_api._send_reset_link(PERSON, "raw-token-never-logged")

        failed = [line for line in records.lines() if "password reset email failed" in line]
        assert len(failed) == 1 and recipient_ref(PERSON) in failed[0]
        records.assert_free_of(*_address_parts(PERSON), "raw-token-never-logged")

    def test_an_invitation(self, client, db_session, test_user, mailbox, records):
        from app.services import workspaces

        workspaces.personal_workspace(db_session, test_user)
        db_session.commit()

        made = client.post("/workspaces/current/invitations",
                           json={"email": INVITEE, "role": "sdr"})

        assert made.status_code == 201, made.text
        assert [mail["to"].lower() for mail in mailbox] == [INVITEE.lower()]
        records.assert_free_of(*_address_parts(INVITEE), mailbox[0]["subject"],
                               mailbox[0]["text"][:60])

    def test_an_invitation_that_fails_to_send(self, client, db_session, test_user, records,
                                              monkeypatch):
        from app.services import workspaces

        workspaces.personal_workspace(db_session, test_user)
        db_session.commit()

        def refuse(**kwargs):
            raise RuntimeError(f"550 mailbox unavailable: {kwargs['to']}")

        monkeypatch.setattr(email_sender, "send_email", refuse)

        made = client.post("/workspaces/current/invitations",
                           json={"email": INVITEE, "role": "sdr"})

        assert made.status_code == 201, "the invitation stands; it can be resent"
        assert any("could not email the invitation" in line for line in records.lines())
        records.assert_free_of(*_address_parts(INVITEE))

    def test_an_outreach_send(self, db_session, enrolled, verified_leads, fake_channel,
                              records):
        from app.workers.outreach_tasks import send_message_impl

        lead = verified_leads[0]
        message = db_session.execute(select(m.Message).where(
            m.Message.lead_id == lead.id)).scalars().first()

        assert send_message_impl(db_session, message.id, channel=fake_channel, now=NOW) \
            == "sent"

        sent = fake_channel.sent[0]
        assert sent.to_address == lead.email and sent.subject and sent.body
        records.assert_free_of(*_address_parts(lead.email), sent.subject, sent.body[:60],
                               lead.full_name)

    def test_an_admin_action_names_the_administrator_by_id(self, client, db_session,
                                                           records):
        admin = m.User(email=PERSON.lower(), email_verified=True, is_admin=True)
        db_session.add(admin)
        db_session.commit()

        response = client.post("/admin/playbook/recompute", headers=auth_headers(admin))

        assert response.status_code == 200, response.text
        assert any(str(admin.id) in line for line in records.lines()), \
            "the action is still attributed, by id"
        records.assert_free_of(*_address_parts(PERSON))
