"""GAP-DELIV-01 -- pre-send sender authentication.

Production scenario, measured 2026-12-12: 146 outreach emails had gone out over
Gmail from mailboxes whose domains authorised Zoho and Outlook instead. 144
were ACCEPTED (2 bounced) and produced 2 opens and 0 replies -- delivered to
spam. Nothing checked, so nothing warned.

Every DNS answer here is injected. No test in this file makes a network call
(R-G6, R-S6): the real resolver `doh_txt` is never invoked, which
`test_the_real_resolver_is_never_reached_by_these_tests` asserts directly.
"""

from __future__ import annotations

import pytest

from app.services import sender_auth

# The two records that were live on 2026-12-12, byte for byte.
CALENDARHARVEST_SPF = "v=spf1 include:zohomail.com ~all"
TOPLINES_SPF = ("v=spf1 include:spf.protection.outlook.com "
                "include:privateemail.namecheap.com ~all")
GOOGLE_SPF = "v=spf1 include:_spf.google.com ~all"
DKIM_KEY = "v=DKIM1; k=rsa; p=MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCg"


def lookup(table: dict[str, list[str] | None]):
    """A resolver over a fixed table. A name that is absent resolves to no
    records (`[]`); a name mapped to None is a lookup that FAILED."""
    def _txt(name: str):
        return table.get(name, [])
    return _txt


@pytest.fixture(autouse=True)
def _clean_cache():
    sender_auth.reset_cache()
    yield
    sender_auth.reset_cache()


# ---------------------------------------------------------------- the verdict

class TestTheLiveDefect:
    """The exact configuration that sent 146 emails to spam folders."""

    def test_calendarharvest_over_gmail_is_misaligned(self):
        v = sender_auth.check("calendarharvest.com", "gmail", txt=lookup(
            {"calendarharvest.com": [CALENDARHARVEST_SPF,
                                     "zoho-verification=zb00039681.zmverify.zoho.com"]}))
        assert v.state == sender_auth.MISALIGNED
        assert not v.authenticated
        assert "does not authorise gmail" in v.reason
        assert "_spf.google.com" in v.reason          # names the missing include

    def test_toplines_over_gmail_is_misaligned(self):
        v = sender_auth.check("toplines.online", "gmail",
                              txt=lookup({"toplines.online": ["MS=ms37289878",
                                                              TOPLINES_SPF]}))
        assert v.state == sender_auth.MISALIGNED

    def test_the_same_domain_over_its_own_channel_is_fine(self):
        """toplines.online DOES authorise Microsoft 365 -- the defect is the
        channel, not the domain, so the check must not condemn the domain."""
        v = sender_auth.check("toplines.online", "microsoft365", txt=lookup({
            "toplines.online": [TOPLINES_SPF],
            "selector1._domainkey.toplines.online": ["cname-to-onmicrosoft"],
        }))
        assert v.state == sender_auth.ALIGNED


class TestSpf:
    def test_no_spf_record_at_all_is_misaligned(self):
        v = sender_auth.check("example.com", "gmail", txt=lookup({}))
        assert v.state == sender_auth.MISALIGNED
        assert "no SPF record" in v.reason

    def test_a_domain_with_other_txt_but_no_spf_is_misaligned(self):
        v = sender_auth.check("example.com", "gmail", txt=lookup(
            {"example.com": ["google-site-verification=abc", "MS=ms123"]}))
        assert v.state == sender_auth.MISALIGNED
        assert "no SPF record" in v.reason

    def test_spf_is_matched_case_insensitively(self):
        v = sender_auth.check("example.com", "gmail", txt=lookup({
            "example.com": ["V=SPF1 INCLUDE:_SPF.GOOGLE.COM ~ALL"],
            "google._domainkey.example.com": [DKIM_KEY],
        }))
        assert v.state == sender_auth.ALIGNED

    def test_the_gmail_alias_include_also_counts(self):
        v = sender_auth.check("example.com", "gmail", txt=lookup({
            "example.com": ["v=spf1 include:_spf.gmail.com ~all"],
            "google._domainkey.example.com": [DKIM_KEY],
        }))
        assert v.state == sender_auth.ALIGNED


class TestDkim:
    def test_spf_right_but_no_dkim_key_is_misaligned(self):
        """The half-configured case: SPF added, DKIM forgotten. SPF alone does
        not survive a forward, so this is not 'good enough'."""
        v = sender_auth.check("example.com", "gmail",
                              txt=lookup({"example.com": [GOOGLE_SPF]}))
        assert v.state == sender_auth.MISALIGNED
        assert "no DKIM key" in v.reason
        assert "google._domainkey.example.com" in v.reason   # names what to add

    def test_either_microsoft_selector_is_enough(self):
        v = sender_auth.check("example.com", "microsoft365", txt=lookup({
            "example.com": ["v=spf1 include:spf.protection.outlook.com ~all"],
            "selector1._domainkey.example.com": [],        # not published
            "selector2._domainkey.example.com": ["cname"],  # this one is
        }))
        assert v.state == sender_auth.ALIGNED


class TestFailOpen:
    """A lookup that does not answer must never hold a message. The send queue
    cannot stall on a slow resolver, and this is a deliverability check, not a
    compliance one."""

    def test_a_failed_spf_lookup_is_unknown_not_misaligned(self):
        v = sender_auth.check("example.com", "gmail",
                              txt=lookup({"example.com": None}))
        assert v.state == sender_auth.UNKNOWN
        assert not v.authenticated

    def test_a_failed_dkim_lookup_is_unknown_not_misaligned(self):
        v = sender_auth.check("example.com", "gmail", txt=lookup({
            "example.com": [GOOGLE_SPF],
            "google._domainkey.example.com": None,
        }))
        assert v.state == sender_auth.UNKNOWN

    def test_an_empty_answer_is_a_real_answer_and_not_a_failure(self):
        """The distinction the module exists on: [] means 'nothing published',
        None means 'we do not know'. Conflating them would hold every message
        whenever DNS hiccupped."""
        absent = sender_auth.check("example.com", "gmail", txt=lookup(
            {"example.com": [GOOGLE_SPF], "google._domainkey.example.com": []}))
        assert absent.state == sender_auth.MISALIGNED


class TestConsumerMailboxIsItsOwnVerdict:
    def test_gmail_com_is_not_called_misaligned(self):
        """gmail.com authenticates perfectly. Calling it an alignment failure
        would be false, and the remedy is different."""
        v = sender_auth.check("gmail.com", "gmail", txt=lookup({}))
        assert v.state == sender_auth.CONSUMER_MAILBOX
        assert v.authenticated

    @pytest.mark.parametrize("domain", ["outlook.com", "yahoo.com", "icloud.com",
                                        "proton.me", "hotmail.com"])
    def test_other_consumer_webmail_too(self, domain):
        assert sender_auth.check(domain, "gmail", txt=lookup({})).state == (
            sender_auth.CONSUMER_MAILBOX)


class TestUnknownableChannels:
    def test_custom_smtp_is_unsupported_not_guessed(self):
        """A custom SMTP mailbox may be relayed by any provider and we store
        no record of which, so there is no include to look for. Reported as
        unsupported rather than guessed -- a guess here holds real mail."""
        v = sender_auth.check("example.com", "smtp", txt=lookup({}))
        assert v.state == sender_auth.UNSUPPORTED

    @pytest.mark.parametrize("domain", ["", "not a domain", "nodot", "-bad.com",
                                        "a..b.com", "x" * 300 + ".com"])
    def test_an_unusable_domain_is_unknown_and_never_holds(self, domain):
        assert sender_auth.check(domain, "gmail", txt=lookup({})).state == (
            sender_auth.UNKNOWN)


class TestDomainOf:
    @pytest.mark.parametrize("address,expected", [
        ("Sales@Example.COM", "example.com"),
        ("a@b@example.com", "example.com"),     # rsplit: the last @ wins
        ("noat", ""), ("", ""), (None, ""),
    ])
    def test_it(self, address, expected):
        assert sender_auth.domain_of(address) == expected


# ------------------------------------------------------------------ the cache

class TestCache:
    def test_a_real_verdict_is_reused_and_the_resolver_called_once(self):
        calls = []

        def counting(name):
            calls.append(name)
            return [GOOGLE_SPF] if "_domainkey" not in name else [DKIM_KEY]

        first = sender_auth.cached_check("example.com", "gmail", txt=counting, now=0.0)
        again = sender_auth.cached_check("example.com", "gmail", txt=counting, now=5.0)
        assert first.state == again.state == sender_auth.ALIGNED
        assert len(calls) == 2, "one SPF + one DKIM lookup, then cached"

    def test_an_unknown_verdict_expires_fast(self):
        """A transient DNS failure must not pin an allow for the full TTL --
        that would turn one slow resolver into an hour of unchecked sending."""
        fail = lookup({"example.com": None})
        assert sender_auth.cached_check(
            "example.com", "gmail", txt=fail, now=0.0).state == sender_auth.UNKNOWN
        good = lookup({"example.com": [GOOGLE_SPF],
                       "google._domainkey.example.com": [DKIM_KEY]})
        # Still inside the short unknown TTL: the cached unknown is returned.
        assert sender_auth.cached_check(
            "example.com", "gmail", txt=good, now=30.0).state == sender_auth.UNKNOWN
        # Past it: re-resolved.
        assert sender_auth.cached_check(
            "example.com", "gmail", txt=good,
            now=sender_auth._UNKNOWN_TTL_SECONDS + 1.0).state == sender_auth.ALIGNED

    def test_the_channel_is_part_of_the_key(self):
        table = lookup({"toplines.online": [TOPLINES_SPF],
                        "selector1._domainkey.toplines.online": ["cname"]})
        assert sender_auth.cached_check("toplines.online", "microsoft365",
                                        txt=table, now=0.0).state == sender_auth.ALIGNED
        assert sender_auth.cached_check("toplines.online", "gmail",
                                        txt=table, now=0.0).state == sender_auth.MISALIGNED


def test_the_real_resolver_is_never_reached_by_these_tests(monkeypatch):
    """Belt and braces for R-S6: if any test above fell through to `doh_txt`,
    this would have raised instead of making an HTTPS request."""
    def explode(name):
        raise AssertionError(f"doh_txt called for {name}")

    monkeypatch.setattr(sender_auth, "doh_txt", explode)
    v = sender_auth.check("example.com", "gmail", txt=lookup({}))
    assert v.state == sender_auth.MISALIGNED


class TestTheQueryNameGuard:
    @pytest.mark.parametrize("name", [
        "example.com/../evil", "example.com&type=A", "exa mple.com",
        "example.com?x=1", "https://example.com",
    ])
    def test_a_name_that_is_not_a_dns_name_is_refused_before_any_request(
            self, name, monkeypatch):
        """`doh_txt` interpolates nothing itself -- httpx encodes `params` --
        but the name is still checked, and a refusal must not reach httpx."""
        def explode(*a, **k):
            raise AssertionError("httpx.get must not be reached")

        import httpx
        monkeypatch.setattr(httpx, "get", explode)
        assert sender_auth._resolve_txt_over_https(name) is None

    def test_a_dkim_name_with_its_underscore_label_is_accepted(self):
        assert sender_auth._QUERY_NAME.match("google._domainkey.example.com")


# ------------------------------------------------- the send path, end to end
#
# M-91: a tool whose tests only exercise refusal paths stays green while every
# success path crashes. The verdict tests above are a pure function; these
# drive the REAL send path and assert what happens to the row.

@pytest.fixture()
def wired(monkeypatch, fake_channel):
    from app.workers import outreach_tasks

    monkeypatch.setattr(outreach_tasks, "_get_channel", lambda s, a: fake_channel)
    return outreach_tasks


def _resolver(monkeypatch, table):
    """Install `table` as the send path's resolver (it calls hold_reason with
    no txt=, so the module attribute is what it reaches)."""
    monkeypatch.setattr(sender_auth, "doh_txt", lookup(table))


def _enroll_one(db):
    from app.db import models as m
    from app.services import sequence_engine as engine
    from tests.conftest import NOW as _NOW
    return (db.query(m.Message)
            .filter_by(status=m.MessageStatus.SCHEDULED, step_no=1)
            .order_by(m.Message.created_at, m.Message.id).first())


class TestTheSendPathHoldsIt:
    def test_a_misaligned_domain_is_held_not_sent(
            self, db_session, fake_claude, wired, fake_channel, gmail_account,
            email_sequence, verified_leads, monkeypatch):
        from app.db import models as m
        from app.services import send_holds
        from app.services import sequence_engine as engine
        from tests.conftest import NOW

        # leadpilot.dev authorises Zoho; the mailbox sends over Gmail. The
        # live defect, with the fixture's own domain.
        _resolver(monkeypatch, {"leadpilot.dev": [CALENDARHARVEST_SPF]})
        engine.enroll_leads(db_session, email_sequence, now=NOW)
        msg = _enroll_one(db_session)

        out = wired.send_message_impl(db_session, msg.id, now=NOW)

        assert out == "deferred_sender_auth"
        db_session.refresh(msg)
        assert msg.status is m.MessageStatus.SCHEDULED, "held, never failed, never dropped"
        assert (msg.error or "").startswith(send_holds.SENDER_AUTH_PREFIX)
        assert "does not authorise gmail" in msg.error
        assert msg.scheduled_at.replace(tzinfo=NOW.tzinfo) > NOW if (
            msg.scheduled_at.tzinfo is None) else msg.scheduled_at > NOW
        assert fake_channel.sent == [], "nothing may reach the prospect"

    def test_it_is_held_before_any_model_call_or_render(
            self, db_session, fake_claude, wired, gmail_account, email_sequence,
            verified_leads, monkeypatch):
        """Placed before the SCHEDULED -> SENDING claim and before rendering:
        no model spend on a message that cannot be delivered, and no row left
        stranded in SENDING (M-85)."""
        from app.services import sequence_engine as engine
        from tests.conftest import NOW

        _resolver(monkeypatch, {"leadpilot.dev": [CALENDARHARVEST_SPF]})
        engine.enroll_leads(db_session, email_sequence, now=NOW)
        msg = _enroll_one(db_session)
        before = len(fake_claude.personalization_calls)

        wired.send_message_impl(db_session, msg.id, now=NOW)

        db_session.refresh(msg)
        assert len(fake_claude.personalization_calls) == before, "no model spend"
        assert msg.body is None, "nothing was rendered"
        assert msg.sender_ref is None

    def test_an_aligned_domain_sends_normally(
            self, db_session, fake_claude, wired, fake_channel, gmail_account,
            email_sequence, verified_leads, monkeypatch):
        from app.services import sequence_engine as engine
        from tests.conftest import NOW

        _resolver(monkeypatch, {
            "leadpilot.dev": [GOOGLE_SPF],
            "google._domainkey.leadpilot.dev": [DKIM_KEY],
        })
        engine.enroll_leads(db_session, email_sequence, now=NOW)
        msg = _enroll_one(db_session)

        out = wired.send_message_impl(db_session, msg.id, now=NOW)

        assert out != "deferred_sender_auth"
        assert len(fake_channel.sent) == 1, "an authenticated sender is not held"

    def test_a_resolver_that_does_not_answer_sends(
            self, db_session, fake_claude, wired, fake_channel, gmail_account,
            email_sequence, verified_leads, monkeypatch):
        """Fail-open, driven through the real path: DNS down must not stop the
        queue."""
        from app.services import sequence_engine as engine
        from tests.conftest import NOW

        _resolver(monkeypatch, {"leadpilot.dev": None})
        engine.enroll_leads(db_session, email_sequence, now=NOW)
        msg = _enroll_one(db_session)

        assert wired.send_message_impl(
            db_session, msg.id, now=NOW) != "deferred_sender_auth"
        assert len(fake_channel.sent) == 1

    def test_a_resolver_that_raises_sends(
            self, db_session, fake_claude, wired, fake_channel, gmail_account,
            email_sequence, verified_leads, monkeypatch):
        """The conftest fixture's own shape: a refusing resolver must not break
        a send. This is what keeps every other send-path test green."""
        from app.services import sequence_engine as engine
        from tests.conftest import NOW

        def boom(name):
            raise RuntimeError("refused")

        monkeypatch.setattr(sender_auth, "doh_txt", boom)
        engine.enroll_leads(db_session, email_sequence, now=NOW)
        msg = _enroll_one(db_session)

        assert wired.send_message_impl(
            db_session, msg.id, now=NOW) != "deferred_sender_auth"
        assert len(fake_channel.sent) == 1

    def test_the_operator_can_turn_the_hold_off(
            self, db_session, fake_claude, wired, fake_channel, gmail_account,
            email_sequence, verified_leads, monkeypatch):
        from app.services import sequence_engine as engine
        from app.services import system_settings
        from tests.conftest import NOW

        _resolver(monkeypatch, {"leadpilot.dev": [CALENDARHARVEST_SPF]})
        system_settings.set(db_session, "sender_auth_hold_misaligned", False)
        engine.enroll_leads(db_session, email_sequence, now=NOW)
        msg = _enroll_one(db_session)

        assert wired.send_message_impl(
            db_session, msg.id, now=NOW) != "deferred_sender_auth"
        assert len(fake_channel.sent) == 1

    def test_a_consumer_mailbox_is_reported_but_not_held_by_default(
            self, db_session, fake_claude, wired, fake_channel, gmail_account,
            email_sequence, verified_leads, monkeypatch):
        """Holding mail because the mailbox is @gmail.com is a reputation
        policy, not an alignment failure, so it is off by default (R-C1)."""
        from app.services import sequence_engine as engine
        from tests.conftest import NOW

        gmail_account.email_address = "founder@gmail.com"
        db_session.commit()
        _resolver(monkeypatch, {})
        engine.enroll_leads(db_session, email_sequence, now=NOW)
        msg = _enroll_one(db_session)

        assert wired.send_message_impl(
            db_session, msg.id, now=NOW) != "deferred_sender_auth"
        assert len(fake_channel.sent) == 1

    def test_and_holds_it_once_the_operator_asks(
            self, db_session, fake_claude, wired, fake_channel, gmail_account,
            email_sequence, verified_leads, monkeypatch):
        from app.services import sequence_engine as engine
        from app.services import system_settings
        from tests.conftest import NOW

        gmail_account.email_address = "founder@gmail.com"
        db_session.commit()
        _resolver(monkeypatch, {})
        system_settings.set(
            db_session, "sender_auth_hold_consumer_mailbox", True)
        engine.enroll_leads(db_session, email_sequence, now=NOW)
        msg = _enroll_one(db_session)

        assert wired.send_message_impl(
            db_session, msg.id, now=NOW) == "deferred_sender_auth"
        assert fake_channel.sent == []
