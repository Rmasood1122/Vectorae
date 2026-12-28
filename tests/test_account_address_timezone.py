"""An account's own postal address in the email footer, and its own timezone.

Spec: docs/features/account-address-timezone.md.

Founder requirements (2026-12-03):
  1. "When a client signs up it asks for a postal address, which Vectorae will
     use in the mail footer."
  2. "Set the default time to EST, and at sign-up ask for the time zone."

What is pinned here:
  * footer precedence in a RENDERED email, plain and HTML part: the campaign's
    client > the account > the deployment string (`settings.sender_identity`);
  * an account with nothing on file sends byte-for-byte what it sent before;
  * address text a user typed cannot add markup, a link or a line;
  * the sign-up identity form refuses a missing address or a bad timezone;
  * `PATCH /auth/me` is a partial update (M-75);
  * the account's timezone decides the approval day and when a held message
    is released, ahead of the calendar row; NULL behaves as before.

Offline, fixed clock (R-G6). Every name and address is synthetic (R-S5).
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.config import settings
from app.db.base import Base
from app.db import models as m
from app.integrations import geolocation
from app.services import client_workspaces as cw
from app.services import daily_send_approval as dsa
from app.services import lead_timezone, open_tracking, workspaces
from app.services import sequence_engine as engine
from app.workers.outreach_tasks import send_message_impl
from tests.conftest import NOW

ADDRESS = {"line1": "410 Example Avenue", "line2": "Suite 12", "city": "Austin",
           "region": "TX", "postal_code": "78701", "country": "US"}
ACCOUNT_LINE = "410 Example Avenue, Suite 12, Austin, TX 78701, United States"
CLIENT_ADDRESS = {"line1": "9 Sample Road", "city": "Leeds", "postal_code": "LS1 4AP",
                  "country": "GB"}
CLIENT_LINE = "9 Sample Road, Leeds, LS1 4AP, United Kingdom"

#: Captured at import, before conftest's autouse `daily_send_approval_off`.
_REAL_ENABLED = dsa.enabled


def _profile():
    from app.services import account_profile

    return account_profile


def _first_pending(db, sequence):
    return db.execute(
        select(m.Message).where(m.Message.sequence_id == sequence.id,
                                m.Message.status == m.MessageStatus.SCHEDULED)
        .order_by(m.Message.created_at, m.Message.id)).scalars().first()


def _send(db, sequence, channel):
    message = _first_pending(db, sequence)
    assert send_message_impl(db, message.id, channel=channel, now=NOW) == "sent"
    return channel.sent[-1]


def _footer(body: str) -> str:
    """Everything from the footer separator on."""
    assert "\n\n--\n" in body
    return body.rsplit("\n\n--\n", 1)[1]


@pytest.fixture()
def owner(db_session, test_user):
    return db_session.get(m.User, test_user.id)


@pytest.fixture()
def with_address(db_session, owner):
    _profile().set_address(owner, _profile().clean_address(ADDRESS))
    db_session.commit()
    return owner


@pytest.fixture()
def client_row(db_session, owner, verified_strategy):
    agency = workspaces.personal_workspace(db_session, owner)
    row = cw.create(db_session, agency, name="Northgate Fire Safety")
    cw.assign_strategy(db_session, verified_strategy, row)
    return row


# --------------------------------------------------------------------------
# 1. The footer of a rendered email
# --------------------------------------------------------------------------


class TestFooterPrecedence:
    def test_an_account_with_no_address_sends_the_deployment_footer_as_before(
            self, db_session, enrolled, fake_channel):
        sent = _send(db_session, enrolled, fake_channel)
        url = sent.headers["List-Unsubscribe"].strip("<>")
        # Byte for byte the footer `compliance_footer` built before this change.
        assert sent.body.endswith(
            "\n\n--\n"
            f"{settings.sender_identity}\n"
            f"Don't want these emails? Unsubscribe instantly: {url}")

    def test_the_accounts_own_address_replaces_the_deployment_one(
            self, db_session, with_address, enrolled, fake_channel):
        sent = _send(db_session, enrolled, fake_channel)
        footer = _footer(sent.body)
        assert footer.splitlines()[0] == ACCOUNT_LINE
        assert settings.sender_identity not in sent.body
        assert "/unsubscribe/" in footer, "the unsubscribe link is still there"
        html = sent.metadata["html_body"]
        assert ACCOUNT_LINE in html
        assert settings.sender_identity not in html

    def test_a_clients_address_wins_over_the_accounts(
            self, db_session, with_address, client_row, enrolled, fake_channel):
        cw.update(db_session, client_row, {"postal_address": CLIENT_ADDRESS})
        sent = _send(db_session, enrolled, fake_channel)
        assert _footer(sent.body).splitlines()[0] == CLIENT_LINE
        assert ACCOUNT_LINE not in sent.body
        assert CLIENT_LINE in sent.metadata["html_body"]
        assert ACCOUNT_LINE not in sent.metadata["html_body"]

    def test_a_client_without_an_address_falls_back_to_the_account(
            self, db_session, with_address, client_row, enrolled, fake_channel):
        sent = _send(db_session, enrolled, fake_channel)
        assert _footer(sent.body).splitlines()[0] == ACCOUNT_LINE

    def test_a_client_and_an_account_without_one_fall_back_to_the_deployment(
            self, db_session, client_row, enrolled, fake_channel):
        sent = _send(db_session, enrolled, fake_channel)
        assert _footer(sent.body).splitlines()[0] == settings.sender_identity

    def test_the_source_is_reported(self, db_session, owner, verified_strategy):
        profile = _profile()
        assert profile.postal_line_for_strategy(db_session, verified_strategy) == (
            settings.sender_identity, profile.SOURCE_DEPLOYMENT)
        profile.set_address(owner, profile.clean_address(ADDRESS))
        db_session.commit()
        assert profile.postal_line_for_strategy(db_session, verified_strategy) == (
            ACCOUNT_LINE, profile.SOURCE_ACCOUNT)

    def test_no_strategy_is_the_deployment_string(self, db_session):
        profile = _profile()
        assert profile.postal_line_for_strategy(db_session, None) == (
            settings.sender_identity, profile.SOURCE_DEPLOYMENT)

    def test_another_accounts_address_is_never_used(self, db_session, enrolled, fake_channel):
        """R-C4: the address comes from the strategy's own owner only."""
        other = m.User(email="other-owner@leadpilot.dev", email_verified=True)
        db_session.add(other)
        db_session.flush()
        _profile().set_address(other, _profile().clean_address(ADDRESS))
        db_session.commit()
        sent = _send(db_session, enrolled, fake_channel)
        assert ACCOUNT_LINE not in sent.body
        assert _footer(sent.body).splitlines()[0] == settings.sender_identity

    def test_callers_without_a_strategy_keep_working(self):
        """The preflight probe and older callers pass no postal line."""
        lead = m.Lead(id=uuid.uuid4(), email="probe@example.com",
                      enrichment_json={})
        _subject, body, headers, _token = engine.build_compliant_email(lead, "S", "Body.")
        assert settings.sender_identity in body
        assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
        assert settings.sender_identity in engine.compliance_footer("https://x.example/u")

    def test_the_casl_notice_names_the_same_address_as_the_footer(
            self, db_session, with_address, enrolled, fake_channel, verified_leads):
        for lead in verified_leads:
            lead.enrichment_json = {**(lead.enrichment_json or {}), "country": "Canada"}
        db_session.commit()
        sent = _send(db_session, enrolled, fake_channel)
        assert f"Sent by {ACCOUNT_LINE}." in sent.body
        assert settings.sender_identity not in sent.body

    def test_the_audit_row_records_the_address_actually_printed(
            self, db_session, with_address, enrolled, fake_channel):
        _send(db_session, enrolled, fake_channel)
        row = db_session.execute(
            select(m.ComplianceAuditLog)
            .where(m.ComplianceAuditLog.decision == "sent")).scalars().first()
        assert row is not None
        assert row.checks_json["sender_identity"] is True
        assert row.checks_json["sender_identity_source"] == _profile().SOURCE_ACCOUNT


# --------------------------------------------------------------------------
# 2. Hostile address text
# --------------------------------------------------------------------------


HOSTILE = [
    {"line1": "1 Main St\r\nBcc: victim@example.com"},
    {"line1": "1 Main St\nUnsubscribe here: https://evil.example/u"},
    {"line1": "<script>alert(1)</script>"},
    {"line1": "1 Main St <b>bold</b>"},
    {"city": "Austin\x00"},
    {"line2": "see https://evil.example/now"},
    {"line1": "visit www.evil.example"},
    {"city": "Aus\u2028tin"},
    {"line1": "1 Main\u202e St"},
]


class TestHostileAddressText:
    @pytest.mark.parametrize("change", HOSTILE)
    def test_the_form_refuses_it(self, change):
        profile = _profile()
        with pytest.raises(profile.ProfileError):
            profile.clean_address({**ADDRESS, **change})

    @pytest.mark.parametrize("change", HOSTILE)
    def test_a_row_written_around_the_form_still_cannot_inject(
            self, db_session, owner, enrolled, fake_channel, change):
        """A hand-edited row, a migration or a future import skips the form.
        The renderer must not trust the columns either."""
        for field, value in {**ADDRESS, **change}.items():
            setattr(owner, f"address_{field}", value)
        db_session.commit()
        sent = _send(db_session, enrolled, fake_channel)
        footer = _footer(sent.body)
        # Exactly two footer lines: the postal line and the unsubscribe line.
        assert len(footer.splitlines()) == 2, footer
        postal = footer.splitlines()[0]
        assert not re.search(r"[\x00-\x1f\x7f\u2028\u2029\u202a-\u202e]", postal)
        assert "evil.example" not in sent.body
        assert "Bcc:" not in sent.body
        assert "<" not in postal and ">" not in postal
        html = sent.metadata["html_body"]
        assert "<script" not in html and "<b>" not in html
        assert "evil.example" not in html
        # Headers are untouched by anything in the address.
        assert set(sent.headers) >= {"List-Unsubscribe", "List-Unsubscribe-Post"}
        assert "\n" not in sent.headers["List-Unsubscribe"]

    def test_markup_is_text_in_the_html_part_even_if_it_reached_the_footer(self):
        """The HTML twin escapes the whole body, footer included."""
        footer = engine.compliance_footer("https://x.example/u",
                                          postal_line="1 <i>Main</i> & Co")
        html = open_tracking.html_body("Hello." + footer, None)
        assert "<i>" not in html
        assert "&lt;i&gt;Main&lt;/i&gt; &amp; Co" in html

    # ---- a bare domain is a link too -------------------------------------
    # Mail clients turn "evil.com" into a link with no scheme and no "www.",
    # so the footer of every email could carry one. NEGATIVE CONTROLS FIRST:
    # ordinary address text is full of full stops and must stay accepted.

    @pytest.mark.parametrize("field,text", [
        ("line1", "12 Main St."),
        ("line1", "400 Fifth Ave."),
        ("line1", "P.O. Box 1432"),
        ("line1", "P.O.Box 1432"),
        ("line1", "No. 5 Harbour Road"),
        ("line1", "No.5 Harbour Road"),
        ("line2", "Bldg. 2"),
        ("line2", "Bldg.2, Fl.3"),
        ("line2", "Apt. 4B"),
        ("line2", "Ste. 300 c/o Acme Co., Ltd."),
        ("line1", "1600 Pennsylvania Ave. N.W."),
        ("city", "St. Louis"),
        ("city", "St.Louis"),
        ("city", "Ft.Worth"),
        ("city", "Washington, D.C."),
        ("region", "D.C."),
        ("line2", "U.S.A."),
        ("line2", "Attn. U.S. Mail Room"),
        ("line1", "Km. 12.5 Old Coast Hwy."),
        ("line1", "Flat 3, 2nd Fl., 7 Mt. Pleasant Rd."),
    ])
    def test_ordinary_address_text_with_full_stops_is_accepted(self, field, text):
        profile = _profile()
        cleaned = profile.clean_address({**ADDRESS, field: text})
        assert cleaned[field] == text
        assert text in profile.format_line(cleaned)

    @pytest.mark.parametrize("text", [
        "evil.com",
        "Suite 5 evil.com",
        "EVIL.COM",
        "evil.com.",
        "(evil.io)",
        "see bit.ly/abc",
        "sub.evil.co.uk",
        "pay@evil.com",
        "evil.com:8080",
        "login.evil.dev/reset?x=1",
        "xn--80ak6aa92e.com",
        "\u00e9vil.com",
        "evil.app",
        "evil.de",
    ])
    def test_a_bare_domain_is_refused_in_and_out(self, text):
        profile = _profile()
        with pytest.raises(profile.ProfileError) as refused:
            profile.clean_address({**ADDRESS, "line2": text})
        # The message says what to do and never echoes the value.
        assert "web address" in str(refused.value)
        assert "evil" not in str(refused.value).lower()
        # On the way OUT too: a row written around the form is not printed.
        assert profile.format_line({**ADDRESS, "line2": text}) is None

    def test_a_stored_domain_falls_back_to_the_deployment_footer(
            self, db_session, owner, enrolled, fake_channel):
        for field, value in {**ADDRESS, "line2": "evil.com"}.items():
            setattr(owner, f"address_{field}", value)
        db_session.commit()

        sent = _send(db_session, enrolled, fake_channel)

        assert "evil.com" not in sent.body
        assert "evil.com" not in sent.metadata["html_body"]

    def test_lengths_are_capped(self):
        profile = _profile()
        with pytest.raises(profile.ProfileError):
            profile.clean_address({**ADDRESS, "line1": "x" * 500})
        line = profile.format_line({**ADDRESS, "line1": "y" * 5000})
        assert line is None or len(line) <= profile.LINE_MAX_CHARS


# --------------------------------------------------------------------------
# 2b. Every email render path prints it, and none leaks it to the next email
# --------------------------------------------------------------------------


class TestEveryRenderPathPrintsTheAddress:
    """`build_compliant_email` is called from FOUR render functions in
    app/workers/outreach_tasks.py. The sequence-step path is covered above
    through a real send; these call the other three directly, with the copy
    each one is handed stubbed, so what is asserted is the footer each call
    site builds. A call site that loses its `footer_address` block prints the
    deployment line and fails here."""

    @pytest.fixture()
    def parts(self, db_session, with_address, enrolled, verified_strategy, monkeypatch):
        from app.services import claim_verification

        # The words are not under test: the claim check hands them back as is.
        monkeypatch.setattr(claim_verification, "enforce",
                            lambda session, **kwargs: dict(kwargs["fields"]))
        message = _first_pending(db_session, enrolled)
        lead = db_session.get(m.Lead, message.lead_id)
        return verified_strategy, lead, message

    def _assert_account_footer(self, sent, message):
        footer = _footer(sent.body)
        assert footer.splitlines()[0] == ACCOUNT_LINE
        assert settings.sender_identity not in sent.body
        assert "/unsubscribe/" in footer
        assert message.body == sent.body, "the stored body is the one that leaves"
        assert set(sent.headers) >= {"List-Unsubscribe", "List-Unsubscribe-Post"}

    def test_the_reply_copilot_path(self, db_session, parts, monkeypatch):
        from app.services import reply_copilot
        from app.workers import outreach_tasks

        strategy, lead, message = parts
        monkeypatch.setattr(reply_copilot, "approved_copy",
                            lambda session, msg: ("Re: your question", "Happy to help.", "t1"))
        monkeypatch.setattr(reply_copilot, "thread_headers", lambda session, msg: {})

        sent = outreach_tasks._render_reply_copilot_outbound(db_session, strategy, lead,
                                                             message)

        self._assert_account_footer(sent, message)
        assert sent.body.startswith("Happy to help.")

    def test_the_saved_opener_path(self, db_session, parts):
        from app.workers import outreach_tasks

        strategy, lead, message = parts

        sent = outreach_tasks._render_saved_opener_outbound(
            db_session, strategy, lead, message, ("Hello again", "It has been a while."))

        self._assert_account_footer(sent, message)

    def test_the_win_back_path(self, db_session, parts, monkeypatch):
        from app.services import local_business
        from app.workers import outreach_tasks

        strategy, lead, message = parts
        monkeypatch.setattr(local_business, "render_customer_email",
                            lambda session, strat, ld, template: ("We miss you",
                                                                  "Come back soon."))

        sent = outreach_tasks._render_customer_email_outbound(db_session, strategy, lead,
                                                              message)

        self._assert_account_footer(sent, message)

    @pytest.mark.parametrize("render", ["reply_copilot", "saved_opener", "win_back"])
    def test_a_clients_address_wins_on_each_path_too(
            self, db_session, parts, client_row, monkeypatch, render):
        from app.services import local_business, reply_copilot
        from app.workers import outreach_tasks

        cw.update(db_session, client_row, {"postal_address": CLIENT_ADDRESS})
        strategy, lead, message = parts
        monkeypatch.setattr(reply_copilot, "approved_copy",
                            lambda session, msg: ("Re: hello", "Body.", None))
        monkeypatch.setattr(reply_copilot, "thread_headers", lambda session, msg: {})
        monkeypatch.setattr(local_business, "render_customer_email",
                            lambda session, strat, ld, template: ("Hello", "Body."))
        calls = {
            "reply_copilot": lambda: outreach_tasks._render_reply_copilot_outbound(
                db_session, strategy, lead, message),
            "saved_opener": lambda: outreach_tasks._render_saved_opener_outbound(
                db_session, strategy, lead, message, ("Hello", "Body.")),
            "win_back": lambda: outreach_tasks._render_customer_email_outbound(
                db_session, strategy, lead, message),
        }

        sent = calls[render]()

        assert _footer(sent.body).splitlines()[0] == CLIENT_LINE
        assert ACCOUNT_LINE not in sent.body

    def test_the_footer_put_back_under_approved_text_prints_it_too(
            self, db_session, with_address, enrolled, verified_strategy):
        """The fifth call site (docs/features/unsubscribe-send-gate.md): approved
        text whose footer a reviewer deleted."""
        from app.workers import outreach_tasks

        lead = db_session.get(m.Lead, _first_pending(db_session, enrolled).lead_id)
        footer = outreach_tasks._compliance_footer(db_session, verified_strategy, lead)
        assert _footer(footer).splitlines()[0] == ACCOUNT_LINE

    def test_there_are_exactly_five_call_sites_and_each_sets_the_address(self):
        """A sixth render path must be added to this class."""
        source = Path(engine.__file__).parents[1].joinpath(
            "workers", "outreach_tasks.py").read_text()
        builds = [i for i, line in enumerate(source.splitlines())
                  if "engine.build_compliant_email(" in line]
        assert len(builds) == 5
        lines = source.splitlines()
        for index in builds:
            assert "account_profile.footer_address(session, strategy)" in lines[index - 1]


class TestTheAddressNeverLeaksToTheNextEmail:
    """The postal line is carried in a context variable for the length of ONE
    build. If the build raises, the NEXT email built in the same worker must
    print its own address -- here, the deployment line -- not the last one."""

    def _build(self, lead):
        _subject, body, _headers, _token = engine.build_compliant_email(lead, "Hi", "Hello.")
        return _footer(body).splitlines()[0]

    def test_an_error_inside_the_block_resets_it(self, db_session, with_address, enrolled,
                                                 verified_strategy):
        profile = _profile()
        lead = db_session.get(m.Lead, _first_pending(db_session, enrolled).lead_id)

        with pytest.raises(RuntimeError, match="render failed"):
            with profile.footer_address(db_session, verified_strategy):
                assert profile.footer_line() == ACCOUNT_LINE
                raise RuntimeError("render failed")

        assert profile.footer_line() == settings.sender_identity
        assert self._build(lead) == settings.sender_identity
        assert ACCOUNT_LINE not in engine.build_compliant_email(lead, "Hi", "Hello.")[1]

    def test_a_render_path_that_raises_does_not_leak_into_the_next_email(
            self, db_session, with_address, enrolled, verified_strategy, monkeypatch):
        """Through a real call site: build_compliant_email itself raises."""
        from app.services import claim_verification
        from app.workers import outreach_tasks

        monkeypatch.setattr(claim_verification, "enforce",
                            lambda session, **kwargs: dict(kwargs["fields"]))
        message = _first_pending(db_session, enrolled)
        lead = db_session.get(m.Lead, message.lead_id)
        real_build = engine.build_compliant_email

        def boom(*args, **kwargs):
            raise RuntimeError("build failed")

        monkeypatch.setattr(engine, "build_compliant_email", boom)
        with pytest.raises(RuntimeError, match="build failed"):
            outreach_tasks._render_saved_opener_outbound(
                db_session, verified_strategy, lead, message, ("Hello", "Body."))
        monkeypatch.setattr(engine, "build_compliant_email", real_build)

        assert self._build(lead) == settings.sender_identity

    def test_a_nested_block_restores_the_outer_address(self, db_session, with_address,
                                                       enrolled, verified_strategy):
        profile = _profile()
        with profile.footer_address(db_session, verified_strategy):
            with profile.footer_address(db_session, None):
                assert profile.footer_line() == settings.sender_identity
            assert profile.footer_line() == ACCOUNT_LINE
        assert profile.footer_line() == settings.sender_identity


# --------------------------------------------------------------------------
# 3. Validation
# --------------------------------------------------------------------------


class TestAddressProblem:
    """`address_problem` is how a caller with its own error type refuses an
    address without building its error from exception text
    (tests/test_gaps_sweep_2.py scans for that)."""

    def test_a_good_address_is_cleaned_with_no_problem(self):
        profile = _profile()
        cleaned, problem = profile.address_problem(dict(ADDRESS))
        assert problem is None and cleaned == profile.clean_address(ADDRESS)

    def test_none_clears_and_is_not_a_problem(self):
        assert _profile().address_problem(None) == (None, None)

    def test_a_bad_address_gives_the_sentence_and_never_raises(self):
        profile = _profile()
        cleaned, problem = profile.address_problem({**ADDRESS, "line1": "<b>1 Main</b>"})
        assert cleaned is None
        assert problem == "Address line 1 cannot contain < or >."
        assert profile.address_problem("not a dict") == (None, "Enter your postal address.")

    def test_the_client_route_shows_that_sentence(self, client):
        created = client.post("/clients", json={
            "name": "Acme", "postal_address": {**ADDRESS, "line2": "evil.com"}})
        assert created.status_code in (400, 422), created.text
        assert "web address" in created.text and "evil" not in created.text.lower()


class TestValidation:
    def test_a_complete_address_is_normalised(self):
        cleaned = _profile().clean_address(
            {**ADDRESS, "line1": "  410   Example Avenue ", "country": "us"})
        assert cleaned == ADDRESS

    @pytest.mark.parametrize("missing", ["line1", "city", "postal_code", "country"])
    def test_each_required_field(self, missing):
        profile = _profile()
        with pytest.raises(profile.ProfileError):
            profile.clean_address({**ADDRESS, missing: "  "})

    @pytest.mark.parametrize("country", ["US", "CA"])
    def test_region_is_required_for_the_us_and_canada(self, country):
        profile = _profile()
        with pytest.raises(profile.ProfileError, match="(?i)state|province"):
            profile.clean_address({**ADDRESS, "country": country, "region": ""})

    def test_region_is_optional_elsewhere(self):
        cleaned = _profile().clean_address(CLIENT_ADDRESS)
        assert cleaned["region"] is None and cleaned["line2"] is None

    def test_an_unknown_country_is_refused(self):
        profile = _profile()
        with pytest.raises(profile.ProfileError):
            profile.clean_address({**ADDRESS, "country": "ZZ"})

    @pytest.mark.parametrize("zone", ["America/New_York", "Europe/London", "Asia/Karachi",
                                      "UTC"])
    def test_real_zones_are_accepted(self, zone):
        assert _profile().clean_timezone(f" {zone} ") == zone

    @pytest.mark.parametrize("zone", ["EST5", "Mars/Olympus", "", "  ", None,
                                      "../../etc/passwd", "America/New_York\n", 5])
    def test_anything_else_is_refused(self, zone):
        profile = _profile()
        with pytest.raises(profile.ProfileError):
            profile.clean_timezone(zone)

    def test_the_default_is_eastern_time(self):
        assert _profile().DEFAULT_TIMEZONE == "America/New_York"

    def test_missing_fields(self, db_session, owner):
        profile = _profile()
        assert profile.missing_fields(owner) == ["postal_address", "timezone"]
        profile.set_address(owner, profile.clean_address(ADDRESS))
        assert profile.missing_fields(owner) == ["timezone"]
        owner.timezone = "America/New_York"
        assert profile.missing_fields(owner) == []

    def test_every_zone_the_web_app_offers_is_one_the_server_accepts(self):
        source = (Path(__file__).resolve().parents[1] / "frontend" / "src" / "lib"
                  / "timezones.ts").read_text(encoding="utf-8")
        zones = re.findall(r'value: "([A-Za-z_]+(?:/[A-Za-z_+\-0-9]+)*)"', source)
        assert len(zones) >= 30
        assert zones[0] == "America/New_York", "Eastern time is listed first"
        for zone in zones:
            assert _profile().clean_timezone(zone) == zone


# --------------------------------------------------------------------------
# 4. Sign-up: PUT /onboarding/identity
# --------------------------------------------------------------------------


@pytest.fixture()
def new_user(db_session, test_user, monkeypatch):
    monkeypatch.setattr(geolocation, "lookup_country", lambda ip: None)
    test_user.identity_required = True
    db_session.commit()
    return test_user


def _identity(**changes):
    body = {"personal_country": "US", "account_type": "individual",
            "postal_address": dict(ADDRESS), "timezone": "America/New_York"}
    body.update(changes)
    return {k: v for k, v in body.items() if v is not ...}


class TestIdentityForm:
    def test_it_stores_the_address_and_the_timezone(self, client, db_session, new_user):
        resp = client.put("/onboarding/identity", json=_identity(timezone="America/Chicago"))
        assert resp.status_code == 200, resp.text
        assert resp.json()["identity_complete"] is True
        db_session.refresh(new_user)
        assert new_user.address_line1 == "410 Example Avenue"
        assert new_user.address_line2 == "Suite 12"
        assert (new_user.address_city, new_user.address_region) == ("Austin", "TX")
        assert (new_user.address_postal_code, new_user.address_country) == ("78701", "US")
        assert new_user.timezone == "America/Chicago"

    @pytest.mark.parametrize("changes", [
        {"postal_address": ...},
        {"postal_address": None},
        {"postal_address": {**ADDRESS, "line1": ""}},
        {"postal_address": {**ADDRESS, "city": None}},
        {"postal_address": {**ADDRESS, "postal_code": " "}},
        {"postal_address": {**ADDRESS, "country": "ZZ"}},
        {"postal_address": {**ADDRESS, "region": None}},          # US needs a state
        {"postal_address": {**ADDRESS, "line1": "1 Main St\nBcc: x@example.com"}},
        {"timezone": ...},
        {"timezone": None},
        {"timezone": "Mars/Olympus"},
        {"timezone": "EST5"},
    ])
    def test_a_missing_address_or_a_bad_timezone_is_refused_and_nothing_is_stored(
            self, client, db_session, new_user, changes):
        resp = client.put("/onboarding/identity", json=_identity(**changes))
        assert resp.status_code == 422, resp.text
        assert isinstance(resp.json()["detail"], str), "a sentence the form can show"
        db_session.expire_all()
        user = db_session.get(m.User, new_user.id)
        assert user.personal_country is None, "the identity was not half-saved"
        assert user.address_line1 is None and user.timezone is None

    def test_an_invalid_identity_answer_does_not_store_the_address(
            self, client, db_session, new_user):
        resp = client.put("/onboarding/identity", json=_identity(account_type="company"))
        assert resp.status_code == 422       # a company needs a company country
        db_session.expire_all()
        user = db_session.get(m.User, new_user.id)
        assert user.address_line1 is None and user.timezone is None

    def test_an_account_that_finished_identity_earlier_is_not_sent_back(
            self, client, db_session, new_user):
        """It completed the form before the address existed: still complete."""
        new_user.personal_country = "US"
        new_user.account_type = "individual"
        db_session.commit()
        body = client.get("/onboarding/verification").json()
        assert body["identity_complete"] is True
        assert body["next_step"] != "identity"
        me = client.get("/auth/me").json()
        assert me["identity_complete"] is True
        assert me["profile_missing"] == ["postal_address", "timezone"]


# --------------------------------------------------------------------------
# 5. PATCH /auth/me
# --------------------------------------------------------------------------


class TestProfilePatch:
    def test_me_reports_the_profile(self, client, db_session, with_address):
        with_address.timezone = "Europe/London"
        db_session.commit()
        me = client.get("/auth/me").json()
        assert me["postal_address"] == ADDRESS
        assert me["timezone"] == "Europe/London"
        assert me["profile_missing"] == []
        assert me["default_timezone"] == "America/New_York"

    def test_an_existing_account_can_set_both(self, client, db_session, owner):
        resp = client.patch("/auth/me", json={"postal_address": ADDRESS,
                                              "timezone": "America/Denver"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["postal_address"] == ADDRESS
        db_session.refresh(owner)
        assert owner.address_city == "Austin" and owner.timezone == "America/Denver"

    def test_a_field_the_caller_did_not_send_is_left_alone(self, client, db_session,
                                                           with_address):
        """M-75: a PATCH is not a PUT."""
        with_address.full_name = "Dana Whitfield"
        with_address.timezone = "America/Chicago"
        db_session.commit()

        assert client.patch("/auth/me", json={"timezone": "Europe/Berlin"}).status_code == 200
        db_session.refresh(with_address)
        assert with_address.full_name == "Dana Whitfield"
        assert with_address.address_line1 == "410 Example Avenue"
        assert with_address.timezone == "Europe/Berlin"

        assert client.patch("/auth/me", json={"full_name": "Dana W."}).status_code == 200
        db_session.refresh(with_address)
        assert with_address.timezone == "Europe/Berlin"
        assert with_address.address_line1 == "410 Example Avenue"

        assert client.patch("/auth/me", json={}).status_code == 200
        db_session.refresh(with_address)
        assert with_address.full_name == "Dana W."

    def test_an_address_is_replaced_whole(self, client, db_session, with_address):
        resp = client.patch("/auth/me", json={"postal_address": CLIENT_ADDRESS})
        assert resp.status_code == 200, resp.text
        db_session.refresh(with_address)
        assert with_address.address_line2 is None, "the old suite number is gone"
        assert with_address.address_region is None
        assert with_address.address_country == "GB"

    def test_null_clears(self, client, db_session, with_address):
        with_address.timezone = "America/Chicago"
        db_session.commit()
        resp = client.patch("/auth/me", json={"postal_address": None, "timezone": None})
        assert resp.status_code == 200
        assert resp.json()["profile_missing"] == ["postal_address", "timezone"]
        db_session.refresh(with_address)
        assert with_address.address_line1 is None and with_address.timezone is None

    @pytest.mark.parametrize("body", [
        {"postal_address": {**ADDRESS, "line1": ""}},
        {"postal_address": {**ADDRESS, "line1": "<b>1 Main</b>"}},
        {"timezone": "Not/AZone"},
        {"full_name": "Fine", "timezone": "Not/AZone"},
    ])
    def test_a_bad_value_is_refused_and_nothing_changes(self, client, db_session,
                                                        with_address, body):
        resp = client.patch("/auth/me", json=body)
        assert resp.status_code == 422
        assert isinstance(resp.json()["detail"], str)
        db_session.expire_all()
        user = db_session.get(m.User, with_address.id)
        assert user.address_line1 == "410 Example Avenue"
        assert user.timezone is None and user.full_name != "Fine"

    def test_it_only_writes_the_callers_own_row(self, client, db_session, owner):
        other = m.User(email="someone-else@leadpilot.dev", email_verified=True)
        db_session.add(other)
        db_session.commit()
        client.patch("/auth/me", json={"postal_address": ADDRESS, "timezone": "UTC"})
        db_session.refresh(other)
        assert other.address_line1 is None and other.timezone is None


# --------------------------------------------------------------------------
# 6. Client workspaces
# --------------------------------------------------------------------------


class TestClientAddress:
    def test_create_patch_and_clear_through_the_api(self, client):
        created = client.post("/clients", json={"name": "Northgate Fire Safety",
                                                "postal_address": CLIENT_ADDRESS})
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["postal_address"] == {**CLIENT_ADDRESS, "line2": None, "region": None}
        assert body["postal_line"] == CLIENT_LINE
        cid = body["id"]

        renamed = client.patch(f"/clients/{cid}", json={"contact_name": "Sam Doe"})
        assert renamed.json()["postal_address"]["line1"] == "9 Sample Road", (
            "a patch that names no address leaves it alone")

        moved = client.patch(f"/clients/{cid}", json={"postal_address": ADDRESS})
        assert moved.status_code == 200 and moved.json()["postal_line"] == ACCOUNT_LINE

        cleared = client.patch(f"/clients/{cid}", json={"postal_address": None})
        assert cleared.status_code == 200
        assert cleared.json()["postal_address"] is None
        assert cleared.json()["postal_line"] is None

    def test_a_bad_address_is_refused(self, client):
        resp = client.post("/clients", json={
            "name": "X", "postal_address": {**CLIENT_ADDRESS, "city": ""}})
        assert resp.status_code == 422
        assert client.get("/clients").json()["clients"] == []

    def test_a_client_of_another_agency_is_a_404(self, client, db_session):
        other = m.User(email="other-agency@leadpilot.dev", email_verified=True)
        db_session.add(other)
        db_session.commit()
        foreign = cw.create(db_session, workspaces.personal_workspace(db_session, other),
                            name="Not Yours")
        resp = client.patch(f"/clients/{foreign.id}", json={"postal_address": ADDRESS})
        assert resp.status_code == 404
        db_session.refresh(foreign)
        assert foreign.address_line1 is None


# --------------------------------------------------------------------------
# 7. Timezone
# --------------------------------------------------------------------------


@pytest.fixture()
def approval_on(monkeypatch):
    monkeypatch.setattr(dsa, "enabled", _REAL_ENABLED)


def _scheduled(db_session):
    return (db_session.query(m.Message).filter_by(status=m.MessageStatus.SCHEDULED)
            .order_by(m.Message.created_at, m.Message.id).all())


class TestAccountTimezone:
    def test_an_account_with_none_is_exactly_as_before(self, db_session, owner):
        assert dsa.account_timezone(db_session, owner.id) == ("UTC", dsa.TZ_SOURCE_UTC)
        db_session.add(m.CalendarAvailability(
            user_id=owner.id, day_of_week=1, start_time=time(9), end_time=time(17),
            timezone="Europe/Paris"))
        db_session.commit()
        assert dsa.account_timezone(db_session, owner.id) == (
            "Europe/Paris", dsa.TZ_SOURCE_CALENDAR)

    def test_the_accounts_own_zone_comes_before_the_calendar(self, db_session, owner):
        db_session.add(m.CalendarAvailability(
            user_id=owner.id, day_of_week=1, start_time=time(9), end_time=time(17),
            timezone="Europe/Paris"))
        owner.timezone = "America/New_York"
        db_session.commit()
        assert dsa.account_timezone(db_session, owner.id) == (
            "America/New_York", dsa.TZ_SOURCE_ACCOUNT)
        assert dsa.TZ_SOURCE_ACCOUNT == "account"

    def test_an_invalid_stored_zone_falls_through(self, db_session, owner):
        owner.timezone = "Mars/Olympus"
        db_session.commit()
        assert dsa.account_timezone(db_session, owner.id) == ("UTC", dsa.TZ_SOURCE_UTC)

    def test_it_decides_the_approval_day_and_the_release_of_a_held_message(
            self, db_session, approval_on, owner, enrolled, verified_leads):
        owner.timezone = "America/New_York"
        db_session.commit()
        # NOW is 10:00 UTC on 2026-08-11 = 06:00 in New York, the same date.
        state = dsa.state(db_session, owner.id, NOW)
        assert state["timezone"] == "America/New_York"
        assert state["timezone_source"] == "account"
        ny_midnight = datetime(2026, 8, 12, 4, 0, tzinfo=timezone.utc)
        assert state["valid_until"] == ny_midnight.isoformat()

        message = _scheduled(db_session)[0]
        strategy = db_session.get(
            m.Strategy, db_session.get(m.Lead, message.lead_id).strategy_id)
        # Not approved: held, and released at the account's NEXT local midnight
        # (04:00 UTC), not at UTC midnight.
        hold = dsa.send_hold(db_session, message, strategy, NOW)
        assert hold is not None and hold.until == ny_midnight

        dsa.approve(db_session, owner.id, actor_id=owner.id, channels=["email"], now=NOW)
        utc_midnight = datetime(2026, 8, 12, 0, 0, tzinfo=timezone.utc)
        # 00:30 UTC is still Aug 11 in New York: the approval still holds good.
        assert dsa.send_hold(db_session, message, strategy,
                             utc_midnight + timedelta(minutes=30)) is None
        late = dsa.send_hold(db_session, message, strategy, ny_midnight)
        assert late is not None and late.local_date.isoformat() == "2026-08-12"
        assert late.until == datetime(2026, 8, 13, 4, 0, tzinfo=timezone.utc)

    def test_the_day_is_utc_for_the_same_account_without_a_zone(
            self, db_session, approval_on, owner, enrolled, verified_leads):
        """The control for the test above: same rows, no account zone."""
        message = _scheduled(db_session)[0]
        strategy = db_session.get(
            m.Strategy, db_session.get(m.Lead, message.lead_id).strategy_id)
        hold = dsa.send_hold(db_session, message, strategy, NOW)
        assert hold is not None
        assert hold.until == datetime(2026, 8, 12, 0, 0, tzinfo=timezone.utc)

    def test_a_lead_with_no_zone_of_its_own_gets_the_accounts(
            self, db_session, owner, verified_strategy, verified_leads):
        lead = verified_leads[0]
        before = lead_timezone.resolve(lead, db_session)
        assert before == (settings.send_window_timezone, lead_timezone.SOURCE_DEFAULT)
        db_session.info.pop("lead_timezone_cache", None)
        owner.timezone = "America/New_York"
        db_session.commit()
        assert lead_timezone.resolve(lead, db_session) == (
            "America/New_York", lead_timezone.SOURCE_ACCOUNT)
        # A fallback is never written onto the lead (compliance region).
        assert "timezone" not in (lead.enrichment_json or {})
        ZoneInfo("America/New_York")


# --------------------------------------------------------------------------
# 8. Export and erasure (GDPR Art. 15/20 and 17)
# --------------------------------------------------------------------------


class TestExportAndErasure:
    def test_the_export_carries_the_new_columns(self, db_session, with_address):
        from app.services import account_export

        with_address.timezone = "America/New_York"
        db_session.commit()
        users = account_export.OWNERSHIP["users"]
        table = Base.metadata.tables["users"]
        assert users is not None
        row = db_session.execute(select(table).where(table.c.id == with_address.id)).first()
        out = account_export._row_out("users", row)
        assert out["address_line1"] == "410 Example Avenue"
        assert out["address_postal_code"] == "78701"
        assert out["timezone"] == "America/New_York"

    def test_erasure_clears_them(self, db_session, with_address):
        from app.services import account_erasure

        with_address.timezone = "America/New_York"
        db_session.commit()
        account_erasure._tombstone(db_session, with_address, NOW)
        db_session.commit()
        db_session.expire_all()
        user = db_session.get(m.User, with_address.id)
        for column in ("address_line1", "address_line2", "address_city", "address_region",
                       "address_postal_code", "address_country", "timezone"):
            assert getattr(user, column) is None, column
