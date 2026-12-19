"""Setting a mailbox's display name after it exists.

The column exists, `sender_identity._mailbox_name` reads it, `PATCH
/smtp-accounts/{id}` accepts it and `SmtpAccountPatch` declares it -- and on
2026-12-19 NOTHING sent it: no connector tool, and the only `.tsx` caller of
`patchSmtpAccount` sends `is_active` or `smtp_password`. So the field the
live sign-off defect turns on could not be set by anyone. GAP-UI-01's shape
for the fifth time this week.

The tool takes an EXPLICIT name and derives nothing. Deriving "Carla" from
`carla@` is right for a person's mailbox and wrong for `info@`, `sales@` or
any shared box, and a tool that guesses makes the guess authoritative for
every mailbox added later. The owner's rule is applied by the caller, once,
to the mailboxes they named.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.crypto import encrypt
from app.db import models as m
from app.mcp.tools import smtp_accounts as smtp_tools
from app.services import sender_identity
from app.services.smtp_channel import SmtpChannel
from tests.mcp.conftest import call_tool, data, error_text, list_tools

WRITE = "leadpilot:read leadpilot:write"
TOOL = "set_smtp_display_name"


def _mailbox(db, user, email, *, active=True) -> m.CustomSmtpAccount:
    row = m.CustomSmtpAccount(
        user_id=user.id, email_address=email, smtp_host="smtp.leadpilot.dev",
        smtp_port=587, smtp_username=email,
        smtp_password_ciphertext=encrypt("not-a-real-secret"),
        use_tls=True, daily_limit=25, is_active=active)
    db.add(row)
    db.commit()
    return row


@pytest.fixture()
def boxes(world, db_session):
    return {"live": _mailbox(db_session, world.me, "live@leadpilot.dev"),
            "theirs": _mailbox(db_session, world.other, "theirs@leadpilot.dev")}


def _audits(db, tool):
    db.expire_all()
    return db.execute(select(m.SecurityAuditEvent).where(
        m.SecurityAuditEvent.action == f"mcp.{tool}")).scalars().all()


def _row(db, account_id) -> m.CustomSmtpAccount:
    db.expire_all()
    return db.get(m.CustomSmtpAccount, account_id)


class TestItIsRegisteredAsAWrite:
    def test_the_tool_exists(self, world):
        assert TOOL in {t.name for t in list_tools(world.me).tools}

    def test_it_is_in_the_modules_write_set(self):
        assert TOOL in smtp_tools.WRITE_TOOLS

    def test_the_scope_challenge_covers_this_module(self):
        """M-89: the union in server.py is hand-written per module, and a
        module missing from it makes its writes callable read-scoped."""
        import pathlib
        assert "smtp_accounts.WRITE_TOOLS" in pathlib.Path("app/mcp/server.py").read_text()


class TestItSetsTheName:
    def test_the_name_is_stored_and_returned(self, world, boxes, db_session):
        out = data(call_tool(world.me, TOOL,
                             {"account_id": str(boxes["live"].id),
                              "display_name": "Carla"}, scope=WRITE))
        assert out["display_name"] == "Carla"
        assert _row(db_session, boxes["live"].id).display_name == "Carla"

    def test_the_send_path_then_uses_it(self, world, boxes, db_session):
        """The whole point: sender_identity must report this name, because
        an empty one is what let the model invent a sign-off."""
        data(call_tool(world.me, TOOL,
                       {"account_id": str(boxes["live"].id),
                        "display_name": "Brooks"}, scope=WRITE))
        account = _row(db_session, boxes["live"].id)
        assert sender_identity._mailbox_name(
            db_session, account.user_id, account) == "Brooks"

    def test_surrounding_whitespace_is_dropped(self, world, boxes, db_session):
        out = data(call_tool(world.me, TOOL,
                             {"account_id": str(boxes["live"].id),
                              "display_name": "  Carla  "}, scope=WRITE))
        assert out["display_name"] == "Carla"

    def test_it_writes_exactly_one_audit_row(self, world, boxes, db_session):
        """M-91: three of five tools in this module once crashed on their
        success path while their refusal tests stayed green."""
        data(call_tool(world.me, TOOL,
                       {"account_id": str(boxes["live"].id),
                        "display_name": "Carla"}, scope=WRITE))
        audits = _audits(db_session, TOOL)
        assert len(audits) == 1
        assert audits[0].details_json["outcome"] == "renamed"

    def test_the_name_itself_is_not_audited(self, world, boxes, db_session):
        """A display name is a person's name. The row says WHICH mailbox
        changed, not what it now claims to be (R-S5)."""
        data(call_tool(world.me, TOOL,
                       {"account_id": str(boxes["live"].id),
                        "display_name": "Carla"}, scope=WRITE))
        assert "Carla" not in str(_audits(db_session, TOOL)[0].details_json)

    def test_it_can_be_changed_again(self, world, boxes, db_session):
        for name in ("Carla", "Carla Duggan"):
            data(call_tool(world.me, TOOL,
                           {"account_id": str(boxes["live"].id),
                            "display_name": name}, scope=WRITE))
        assert _row(db_session, boxes["live"].id).display_name == "Carla Duggan"


class TestWhatItRefuses:
    def test_a_blank_name_is_refused(self, world, boxes, db_session):
        """Blank is what the defect LOOKS like; storing it would be a silent
        no-op that reads as success."""
        text = error_text(call_tool(world.me, TOOL,
                                    {"account_id": str(boxes["live"].id),
                                     "display_name": "   "}, scope=WRITE))
        assert "name" in text.lower()
        assert _row(db_session, boxes["live"].id).display_name is None

    def test_a_removed_mailbox_is_refused(self, world, boxes, monkeypatch):
        monkeypatch.setattr(SmtpChannel, "health_check",
                            lambda self: pytest.fail("connected"))
        data(call_tool(world.me, "delete_smtp_account",
                       {"account_id": str(boxes["live"].id)}, scope=WRITE))
        text = error_text(call_tool(world.me, TOOL,
                                    {"account_id": str(boxes["live"].id),
                                     "display_name": "Carla"}, scope=WRITE))
        assert "removed" in text.lower()

    def test_another_accounts_mailbox_is_refused(self, world, boxes, db_session):
        """R-C4: another tenant's id answers like a missing one."""
        error_text(call_tool(world.me, TOOL,
                             {"account_id": str(boxes["theirs"].id),
                              "display_name": "Carla"}, scope=WRITE))
        assert _row(db_session, boxes["theirs"].id).display_name is None


class TestItDerivesNothing:
    def test_the_tool_module_does_not_guess_from_the_address(self):
        """A tool that guesses makes the guess authoritative for `info@`,
        `sales@` and every shared box added later. Reads the CODE through
        `tokenize`, so the docstring explaining this cannot satisfy it."""
        import io
        import pathlib
        import tokenize
        src = pathlib.Path("app/mcp/tools/smtp_accounts.py").read_text()
        # SPLITTING ON "@" is the derivation; a bare `.split()` is just
        # whitespace normalisation of the caller's own name, and `title` is
        # the @server.tool(title=...) keyword on every tool here. The first
        # two versions of this check flagged both -- the same precision
        # failure the copy guards had (M-85), in a test instead of a guard.
        toks = list(tokenize.generate_tokens(io.StringIO(src).readline))
        for i, t in enumerate(toks):
            if t.type != tokenize.NAME or t.string not in (
                    "split", "rsplit", "partition", "rpartition"):
                continue
            arg = toks[i + 2].string if i + 2 < len(toks) else ""
            assert "@" not in arg, (
                f"line {t.start[0]} splits on '@'; a display name must come "
                f"from the caller, never from the address")
        called = {t.string for i, t in enumerate(toks)
                  if t.type == tokenize.NAME and i and toks[i - 1].string == "."}
        assert "capitalize" not in called, (
            "the tool module capitalises something; a display name must come "
            "from the caller, never be reshaped from the address")
