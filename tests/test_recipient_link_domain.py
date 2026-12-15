"""Recipient-facing links move domain independently of OAuth redirect URIs.

Founder-reported 2026-12-15 from real delivered mail: every unsubscribe link
pointed at the service's shared `*.onrender.com` hostname. That host matches no
sending domain -- a signal receivers weigh -- and still carried the pre-rename
product name.

The obvious fix, repointing `PUBLIC_BASE_URL`, is a trap: the same setting
builds every OAuth redirect URI, which is registered byte-for-byte with
Microsoft, Google and the CRMs. Moving it breaks every "Connect" button with
AADSTS50011 / redirect_uri_mismatch -- including the Microsoft 365 reconnect
this account depends on to send at all. So recipient links get their own
setting, `LINK_BASE_URL`, and the tests below pin BOTH halves: the links move,
and the redirect URIs do not.

`TestNothingMovesUntilItIsSet` is the compatibility contract. Every deployment
has `LINK_BASE_URL` unset, and the sealed `tests/test_compliance.py` and
`tests/test_unsubscribe_headers_raw.py` assert unsubscribe URLs built from
`public_base_url`; the fallback is what keeps them true (R-G1, R-G2).
"""

from __future__ import annotations

import os
import tokenize
import uuid

import pytest

from app.config import Settings, settings
from app.core.production_guard import ProductionConfigError, validate_production_config

LINK_ORIGIN = "https://links.example.com"
API_ORIGIN = "https://api.example.com"


# --------------------------------------------------------------------------
# Resolution
# --------------------------------------------------------------------------


class TestNothingMovesUntilItIsSet:
    """Unset is the state every live deployment is in. It must be a no-op."""

    def test_unset_falls_back_to_the_public_base_url(self):
        s = Settings(public_base_url=API_ORIGIN, link_base_url="")
        assert s.recipient_link_base == API_ORIGIN

    def test_a_blank_string_is_treated_as_unset(self):
        s = Settings(public_base_url=API_ORIGIN, link_base_url="")
        assert s.recipient_link_base == API_ORIGIN
        assert s.recipient_link_host == "api.example.com"

    def test_the_default_settings_object_resolves_to_its_public_base_url(self):
        s = Settings()
        assert s.recipient_link_base == s.public_base_url.rstrip("/")


class TestWhenItIsSet:
    def test_it_overrides_the_public_base_url(self):
        s = Settings(public_base_url=API_ORIGIN, link_base_url=LINK_ORIGIN)
        assert s.recipient_link_base == LINK_ORIGIN

    def test_a_trailing_slash_is_stripped_so_urls_do_not_double_up(self):
        s = Settings(public_base_url=API_ORIGIN, link_base_url=LINK_ORIGIN + "/")
        assert s.recipient_link_base == LINK_ORIGIN
        assert f"{s.recipient_link_base}/unsubscribe/x" == f"{LINK_ORIGIN}/unsubscribe/x"

    def test_the_public_base_url_itself_is_untouched(self):
        """The whole point: OAuth keeps the origin it registered."""
        s = Settings(public_base_url=API_ORIGIN, link_base_url=LINK_ORIGIN)
        assert s.public_base_url == API_ORIGIN

    def test_the_host_is_exposed_lowercased(self):
        s = Settings(public_base_url=API_ORIGIN, link_base_url="https://LINKS.Example.COM")
        assert s.recipient_link_host == "links.example.com"

    def test_an_unparseable_value_yields_an_empty_host_rather_than_raising(self):
        s = Settings(public_base_url=API_ORIGIN, link_base_url="https://[oops")
        assert s.recipient_link_host == ""


# --------------------------------------------------------------------------
# The links a recipient actually clicks
# --------------------------------------------------------------------------


class TestRecipientLinksUseIt:
    @pytest.fixture(autouse=True)
    def _moved(self, monkeypatch):
        monkeypatch.setattr(settings, "public_base_url", API_ORIGIN)
        monkeypatch.setattr(settings, "link_base_url", LINK_ORIGIN)

    def test_the_unsubscribe_link_and_its_rfc_8058_header_both_move(self):
        """No DB row needed: build_compliant_email reads the lead in memory."""
        from app.db import models as m
        from app.services import sequence_engine

        lead = m.Lead(id=uuid.uuid4(), full_name="Dana Example",
                      email="dana@example.com", company="Example Plumbing")

        _subject, body, headers, token = sequence_engine.build_compliant_email(
            lead, "Subject", "Body")

        expected = f"{LINK_ORIGIN}/unsubscribe/{token}"
        assert expected in body
        assert headers["List-Unsubscribe"] == f"<{expected}>"
        assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
        # R-L2's header pair must not merely exist -- it must point at the
        # moved host, or one-click unsubscribe goes to the old one.
        assert API_ORIGIN not in body
        assert API_ORIGIN not in headers["List-Unsubscribe"]

    def test_the_open_pixel_moves(self):
        from app.services import open_tracking

        url = open_tracking.pixel_url(uuid.uuid4())
        assert url.startswith(f"{LINK_ORIGIN}/t/o/")
        assert API_ORIGIN not in url

    def test_the_click_redirect_moves(self):
        from app.services import open_tracking

        url = open_tracking.click_url(uuid.uuid4(), "https://example.com/page")
        assert url.startswith(f"{LINK_ORIGIN}/t/c/")
        assert API_ORIGIN not in url

    def test_the_moved_host_is_allowlisted_for_generated_copy(
            self, db_session, verified_strategy):
        """`_own_domains` gates which hosts generated copy may link to. Without
        the moved host on it, the unsubscribe link's own domain would be
        stripped out of a body that mentioned it."""
        from app.services import message_personalization

        hosts = message_personalization._own_domains(db_session, verified_strategy)
        assert "links.example.com" in hosts


# --------------------------------------------------------------------------
# The half that must NOT move
# --------------------------------------------------------------------------


def _reads(path: str, name: str) -> bool:
    """True if `path`'s CODE reads `settings.<name>`, comments excluded.

    Read with tokenize, not a grep: every one of these modules names the
    settings it does and does not use in its own comments, so a text search
    matches the prose explaining the rule it is checking.
    """
    with open(path, "rb") as fh:
        toks = [t for t in tokenize.tokenize(fh.readline)
                if t.type not in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE)]
    return any(t.type == tokenize.NAME and t.string == name for t in toks)


class TestOauthKeepsThePublicBaseUrl:
    """A redirect URI is registered with the provider. If a later change points
    one of these at the link domain, every Connect button 400s and the mailbox
    cannot be reconnected -- the failure that motivated a separate setting.
    """

    @pytest.mark.parametrize("path", [
        "app/api/crm_integrations.py",
        "app/integrations/microsoft365.py",
    ])
    def test_the_redirect_uri_builders_do_not_read_the_link_base(self, path):
        assert not _reads(path, "recipient_link_base"), (
            f"{path} builds OAuth redirect URIs; they must stay on "
            "public_base_url, which is what each provider has registered."
        )

    @pytest.mark.parametrize("path", [
        "app/services/sequence_engine.py",
        "app/services/open_tracking.py",
    ])
    def test_the_recipient_link_builders_no_longer_read_the_public_base(self, path):
        assert not _reads(path, "public_base_url"), (
            f"{path} builds links a recipient clicks; they must read "
            "recipient_link_base so they move with LINK_BASE_URL."
        )


# --------------------------------------------------------------------------
# Production guard
# --------------------------------------------------------------------------


def _prod_env(monkeypatch, **overrides):
    """A valid production environment, taken from the sealed guard test.

    Imported rather than copied: a local copy would drift the moment a new
    required variable is added there, and this file may not edit it (R-G1).
    """
    from tests.test_production_guard import _prod_env as sealed

    return sealed(monkeypatch, **overrides)


class TestTheGuard:
    def test_unset_is_accepted(self, monkeypatch):
        _prod_env(monkeypatch, LINK_BASE_URL=None)
        validate_production_config()   # must not raise

    def test_a_valid_https_origin_is_accepted(self, monkeypatch):
        _prod_env(monkeypatch, LINK_BASE_URL=LINK_ORIGIN)
        validate_production_config()

    def test_plaintext_http_is_refused(self, monkeypatch):
        _prod_env(monkeypatch, LINK_BASE_URL="http://links.example.com")
        with pytest.raises(ProductionConfigError, match="LINK_BASE_URL"):
            validate_production_config()

    def test_localhost_is_refused_because_no_recipient_could_act_on_it(self, monkeypatch):
        _prod_env(monkeypatch, LINK_BASE_URL="https://localhost:8000")
        with pytest.raises(ProductionConfigError, match="CAN-SPAM"):
            validate_production_config()

    def test_a_bare_hostname_with_no_scheme_is_refused(self, monkeypatch):
        _prod_env(monkeypatch, LINK_BASE_URL="links.example.com")
        with pytest.raises(ProductionConfigError, match="full origin"):
            validate_production_config()

    def test_a_shared_platform_host_on_public_base_url_is_NOT_fatal(self, monkeypatch):
        """Deliberate, and the reason is worth keeping in front of a reader.

        This is the defect itself -- recipient links on a shared platform
        hostname -- and failing the boot on it would crash-loop a deployment
        that is merely sending poorly-branded mail. Every problem this guard
        collects is fatal, and Render auto-deploys master on commit.
        """
        _prod_env(monkeypatch,
                  PUBLIC_BASE_URL="https://leadpilot-api-ph3t.onrender.com",
                  LINK_BASE_URL=None)
        validate_production_config()


class TestTheVariableIsDeclaredWhereOperatorsLook:
    def test_env_example_names_it(self):
        assert "LINK_BASE_URL" in open(".env.example").read()

    def test_render_declares_it_on_the_api_and_the_worker(self):
        """The worker mints the unsubscribe token for a send
        (app/workers/outreach_tasks.py), so a value set on the api alone would
        put the two processes on different hosts -- M-20's shape."""
        assert open("render.yaml").read().count("LINK_BASE_URL") == 2

    def test_the_spec_exists(self):
        assert os.path.exists("docs/features/recipient-link-domain.md")
