"""A key rotation can never break a link that has been delivered
(docs/features/key-rotation.md, SECURITY.md).

The unsubscribe link in every email, the WhatsApp opt-in link, the video
page link and OAuth `state` are Fernet tokens. Only the first three are ever
in delivered mail; OAuth state is not, and it never verifies under a retired
key (TestOAuthStateIgnoresRetiredKeys). A rotation re-encrypts
database columns; it cannot reach a link a recipient already holds. Before
this, those tokens were read with ENCRYPTION_KEY and ENCRYPTION_KEY_PREVIOUS
only, and the documented procedure ended by removing the previous key -- at
which point every unsubscribe link in mail already delivered answered
"invalid link".

Each test walks the real procedure with keys generated here (R-S1):

    A is current              tokens are minted and delivered
    B current, A previous     the rotation window
    B current, A retired      after the rotation: A is in LINK_TOKEN_KEYS_RETIRED
    B current, A nowhere      what the old procedure did -- must FAIL, which
                              is what makes the tests above it real
"""

from __future__ import annotations

import inspect
import time
import uuid

import pytest
from cryptography.fernet import Fernet, InvalidToken

from app.config import settings
from app.core import crypto
from app.db import models as m
from app.integrations import gmail, microsoft365
from app.services import loom_video, oauth_state, whatsapp_optin
from app.services import sequence_engine as engine

LEAD_ID = uuid.UUID("11111111-2222-4333-8444-555555555555")
USER_ID = uuid.UUID("66666666-7777-4888-8999-000000000000")
ADDRESS = "pat.example@customer.example.com"


class Keys:
    """The key variables, set the way an operator sets them."""

    def __init__(self, monkeypatch):
        self._patch = monkeypatch
        self.a = Fernet.generate_key().decode()
        self.b = Fernet.generate_key().decode()
        self.c = Fernet.generate_key().decode()
        self.configure(current=self.a)

    def configure(self, *, current: str, previous: str | None = None,
                  retired: str = "", link_key: str = "") -> None:
        self._patch.setenv("ENCRYPTION_KEY", current)
        if previous is None:
            self._patch.delenv("ENCRYPTION_KEY_PREVIOUS", raising=False)
        else:
            self._patch.setenv("ENCRYPTION_KEY_PREVIOUS", previous)
        self._patch.setattr(settings, "LINK_TOKEN_KEYS_RETIRED", retired)
        self._patch.setattr(settings, "LINK_TOKEN_KEY", link_key)
        crypto._get_fernet.cache_clear()

    @staticmethod
    def made_under(key: str, token: str) -> bool:
        try:
            Fernet(key.encode()).decrypt(token.encode())
            return True
        except InvalidToken:
            return False


@pytest.fixture()
def keys(monkeypatch):
    yield Keys(monkeypatch)
    monkeypatch.undo()
    crypto._get_fernet.cache_clear()


#: Every kind of token that is in DELIVERED MAIL: name -> (mint, read, expected).
KINDS = {
    "unsubscribe": (lambda: engine.make_unsubscribe_token(LEAD_ID, ADDRESS),
                    engine.parse_unsubscribe_payload, (LEAD_ID, ADDRESS)),
    "unsubscribe_without_address": (lambda: engine.make_unsubscribe_token(LEAD_ID),
                                    engine.parse_unsubscribe_token, LEAD_ID),
    "whatsapp_optin": (lambda: whatsapp_optin.make_optin_token(LEAD_ID),
                       whatsapp_optin.parse_optin_token, LEAD_ID),
    "video_page": (lambda: loom_video.make_token(LEAD_ID), loom_video.parse_token, LEAD_ID),
}

#: OAuth `state`: name -> (mint, read, expected). Short-lived and never in
#: delivered mail, so it reads only under the keys a state minted during a
#: rotation overlap could have been made with.
OAUTH_KINDS = {
    "oauth_state": (lambda: oauth_state.make(USER_ID, "hubspot"),
                    lambda state: oauth_state.parse(state, "hubspot"), USER_ID),
    "gmail_oauth_state": (lambda: gmail.make_state(USER_ID), gmail.parse_state, USER_ID),
    "microsoft365_oauth_state": (lambda: microsoft365.make_state(USER_ID),
                                 microsoft365.parse_state, USER_ID),
}


@pytest.mark.parametrize("kind", sorted(KINDS))
class TestADeliveredLinkSurvivesARotation:
    def test_it_verifies_at_every_step_of_the_procedure(self, keys, kind):
        mint, read, expected = KINDS[kind]
        delivered = mint()                                   # under A
        assert keys.made_under(keys.a, delivered)
        assert read(delivered) == expected

        keys.configure(current=keys.b, previous=keys.a)      # the rotation window
        assert read(delivered) == expected

        keys.configure(current=keys.b, retired=keys.a)       # A moved, not deleted
        assert read(delivered) == expected

    def test_it_fails_when_the_old_key_is_in_no_list(self, keys, kind):
        """What the old procedure's last step did. If this passed, the test
        above would prove nothing."""
        mint, read, _expected = KINDS[kind]
        delivered = mint()
        keys.configure(current=keys.b)                       # A deleted outright

        with pytest.raises(Exception) as refused:
            read(delivered)
        assert isinstance(refused.value, (InvalidToken, ValueError)), refused.value

    def test_a_new_one_is_minted_under_the_current_key(self, keys, kind):
        mint, read, expected = KINDS[kind]
        keys.configure(current=keys.b, retired=keys.a)

        fresh = mint()

        assert keys.made_under(keys.b, fresh) and not keys.made_under(keys.a, fresh)
        assert read(fresh) == expected

    def test_it_survives_a_second_rotation(self, keys, kind):
        """A -> B -> C: the retired list is ordered and keeps growing."""
        mint, read, expected = KINDS[kind]
        under_a = mint()
        keys.configure(current=keys.b, retired=keys.a)
        under_b = mint()

        keys.configure(current=keys.c, retired=f"{keys.a}, {keys.b}")

        assert read(under_a) == expected and read(under_b) == expected

    def test_the_token_format_did_not_change(self, keys, kind):
        """A link minted the OLD way (crypto.encrypt_json, before the link
        helpers existed) is the same format and still reads."""
        mint, read, expected = KINDS[kind]
        payload = crypto.decrypt_link_json(mint())

        old_style = crypto.encrypt_json(payload)

        assert read(old_style) == expected


# REQUIREMENT CHANGED (2026-12-04 verifier finding, R-G2 / M-62): OAuth state
# used to be asserted by TestADeliveredLinkSurvivesARotation, i.e. to verify
# under a RETIRED key. Retired keys exist only for links in mail already
# delivered; OAuth state is never in mail, and Gmail's state has no expiry, so
# a holder of a compromised retired key could forge connect state for any user
# for ever. The requirement is now: OAuth state verifies under LINK_TOKEN_KEY,
# ENCRYPTION_KEY and ENCRYPTION_KEY_PREVIOUS, and never under a retired key.
@pytest.mark.parametrize("kind", sorted(OAUTH_KINDS))
class TestOAuthStateIgnoresRetiredKeys:
    def test_it_verifies_under_the_current_and_previous_key(self, keys, kind):
        mint, read, expected = OAUTH_KINDS[kind]
        state = mint()                                       # under A
        assert keys.made_under(keys.a, state)
        assert read(state) == expected

        keys.configure(current=keys.b, previous=keys.a)      # the rotation window
        assert read(state) == expected

    def test_it_is_refused_under_a_key_that_is_only_retired(self, keys, kind):
        mint, read, _expected = OAUTH_KINDS[kind]
        state = mint()                                       # under A
        keys.configure(current=keys.b, retired=keys.a)

        with pytest.raises(ValueError):
            read(state)

    def test_a_retired_key_is_refused_even_beside_a_dedicated_link_key(self, keys, kind):
        mint, read, _expected = OAUTH_KINDS[kind]
        state = mint()
        keys.configure(current=keys.b, link_key=keys.c, retired=keys.a)

        with pytest.raises(ValueError):
            read(state)

    def test_it_verifies_under_the_dedicated_link_key(self, keys, kind):
        mint, read, expected = OAUTH_KINDS[kind]
        keys.configure(current=keys.a, link_key=keys.c)
        state = mint()
        assert keys.made_under(keys.c, state)

        keys.configure(current=keys.b, link_key=keys.c, retired=keys.a)
        assert read(state) == expected

    def test_a_new_one_is_minted_under_the_current_key(self, keys, kind):
        mint, read, expected = OAUTH_KINDS[kind]
        keys.configure(current=keys.b, retired=keys.a)

        fresh = mint()

        assert keys.made_under(keys.b, fresh) and not keys.made_under(keys.a, fresh)
        assert read(fresh) == expected

    def test_the_token_format_did_not_change(self, keys, kind):
        """A state minted the way origin/master mints it still reads."""
        mint, read, expected = OAUTH_KINDS[kind]
        payload = crypto.decrypt_link_json(mint())

        assert read(crypto.encrypt_json(payload)) == expected
        assert read(crypto.encrypt_link_json(payload)) == expected


class TestDataAtRestIsNotWidened:
    def test_a_retired_key_does_not_decrypt_a_stored_secret(self, keys):
        stored = crypto.encrypt("not-a-real-secret-value")           # under A
        keys.configure(current=keys.b, retired=keys.a)

        with pytest.raises(InvalidToken):
            crypto.decrypt(stored)
        with pytest.raises(InvalidToken):
            crypto.decrypt_json(stored)

    def test_the_previous_key_still_does_during_the_window(self, keys):
        stored = crypto.encrypt("not-a-real-secret-value")
        keys.configure(current=keys.b, previous=keys.a)

        assert crypto.decrypt(stored) == "not-a-real-secret-value"

    def test_a_dedicated_link_key_does_not_decrypt_a_stored_secret(self, keys):
        keys.configure(current=keys.a, link_key=keys.c)
        under_link_key = Fernet(keys.c.encode()).encrypt(b"x").decode()

        with pytest.raises(InvalidToken):
            crypto.decrypt(under_link_key)

    def test_stored_secrets_are_never_written_under_the_link_key(self, keys):
        keys.configure(current=keys.a, link_key=keys.c)

        stored = crypto.encrypt("not-a-real-secret-value")

        assert keys.made_under(keys.a, stored) and not keys.made_under(keys.c, stored)


class TestTheDedicatedLinkKey:
    """LINK_TOKEN_KEY: new links stop depending on the data key at all."""

    def test_new_links_are_minted_under_it_and_outlive_a_data_key_rotation(self, keys):
        keys.configure(current=keys.a, link_key=keys.c)
        delivered = engine.make_unsubscribe_token(LEAD_ID, ADDRESS)
        assert keys.made_under(keys.c, delivered) and not keys.made_under(keys.a, delivered)

        keys.configure(current=keys.b, link_key=keys.c)      # A deleted, nothing retired

        assert engine.parse_unsubscribe_payload(delivered) == (LEAD_ID, ADDRESS)

    def test_links_from_before_it_was_set_still_need_their_old_key(self, keys):
        before = engine.make_unsubscribe_token(LEAD_ID, ADDRESS)     # under A

        keys.configure(current=keys.a, link_key=keys.c)
        assert engine.parse_unsubscribe_token(before) == LEAD_ID     # A is still current

        keys.configure(current=keys.b, link_key=keys.c, retired=keys.a)
        assert engine.parse_unsubscribe_token(before) == LEAD_ID

        keys.configure(current=keys.b, link_key=keys.c)
        with pytest.raises(InvalidToken):
            engine.parse_unsubscribe_token(before)

    def test_an_invalid_one_refuses_to_mint_rather_than_use_another_key(self, keys):
        keys.configure(current=keys.a, link_key="not-a-fernet-key")

        with pytest.raises(crypto.EncryptionKeyError) as refused:
            engine.make_unsubscribe_token(LEAD_ID, ADDRESS)
        assert "not-a-fernet-key" not in str(refused.value)

    def test_an_invalid_one_does_not_stop_links_already_delivered(self, keys):
        delivered = engine.make_unsubscribe_token(LEAD_ID, ADDRESS)
        keys.configure(current=keys.a, link_key="not-a-fernet-key")

        assert engine.parse_unsubscribe_token(delivered) == LEAD_ID


class TestTheRetiredList:
    def test_blank_entries_and_spaces_are_ignored(self, keys):
        delivered = engine.make_unsubscribe_token(LEAD_ID)
        keys.configure(current=keys.b, retired=f" , {keys.c} ,, {keys.a} ,")

        assert engine.parse_unsubscribe_token(delivered) == LEAD_ID
        usable, invalid = crypto.retired_link_keys()
        assert len(usable) == 2 and invalid == 0

    def test_one_bad_entry_is_counted_and_does_not_break_the_others(self, keys):
        delivered = engine.make_unsubscribe_token(LEAD_ID)
        keys.configure(current=keys.b, retired=f"not-a-fernet-key,{keys.a}")

        assert engine.parse_unsubscribe_token(delivered) == LEAD_ID
        assert crypto.retired_link_keys()[1] == 1

    def test_it_is_empty_by_default(self):
        assert type(settings).model_fields["LINK_TOKEN_KEYS_RETIRED"].default == ""
        assert type(settings).model_fields["LINK_TOKEN_KEY"].default == ""

    def test_a_forged_or_empty_token_is_refused(self, keys):
        for bad in ("", "not-a-token", Fernet(Fernet.generate_key()).encrypt(b"{}").decode()):
            with pytest.raises(InvalidToken):
                crypto.decrypt_link_json(bad)

    def test_the_delivered_kinds_still_read_under_a_retired_key(self, keys):
        """The other half of TestOAuthStateIgnoresRetiredKeys: narrowing OAuth
        state must not narrow a link in delivered mail."""
        delivered = {name: mint() for name, (mint, _r, _e) in KINDS.items()}
        keys.configure(current=keys.b, retired=keys.a)

        for name, (_mint, read, expected) in KINDS.items():
            assert read(delivered[name]) == expected, name

    def test_a_token_of_another_purpose_is_still_refused(self, keys):
        """More keys to verify with does not mean fewer checks."""
        optin = whatsapp_optin.make_optin_token(LEAD_ID)
        keys.configure(current=keys.b, retired=keys.a)

        with pytest.raises(ValueError):
            engine.parse_unsubscribe_token(optin)

    def test_an_expired_oauth_state_stays_expired(self, keys, monkeypatch):
        # Was configured with A retired; OAuth state no longer reads under a
        # retired key at all (TestOAuthStateIgnoresRetiredKeys), so the expiry
        # check is reached with A as the previous key instead.
        state = oauth_state.make(USER_ID, "hubspot")
        keys.configure(current=keys.b, previous=keys.a)
        real = time.time()
        monkeypatch.setattr(oauth_state.time, "time", lambda: real + oauth_state.TTL_SECONDS + 5)

        with pytest.raises(oauth_state.InvalidState, match="expired"):
            oauth_state.parse(state, "hubspot")


class TestTheUnsubscribeRouteAfterARotation:
    """The thing a recipient does: click the link in an email sent before."""

    @pytest.fixture()
    def lead(self, db_session, verified_leads):
        return verified_leads[0]

    def _suppressed(self, db, lead) -> bool:
        db.expire_all()
        return db.query(m.SuppressionEntry).filter(
            m.SuppressionEntry.email == lead.email.lower()).first() is not None

    def test_a_link_from_before_the_rotation_still_unsubscribes(
            self, client, db_session, lead, keys):
        token = engine.make_unsubscribe_token(lead.id, lead.email)   # delivered under A
        keys.configure(current=keys.b, retired=keys.a)

        response = client.get(f"/unsubscribe/{token}")

        assert response.status_code == 200, response.text
        assert self._suppressed(db_session, lead)

    def test_the_one_click_post_works_too(self, client, db_session, lead, keys):
        token = engine.make_unsubscribe_token(lead.id, lead.email)
        keys.configure(current=keys.b, retired=keys.a)

        response = client.post(f"/unsubscribe/{token}")

        assert response.status_code == 200, response.text
        assert self._suppressed(db_session, lead)

    def test_with_the_key_deleted_it_answers_invalid_and_suppresses_nobody(
            self, client, db_session, lead, keys):
        """The failure this change exists to prevent, shown."""
        token = engine.make_unsubscribe_token(lead.id, lead.email)
        keys.configure(current=keys.b)

        response = client.get(f"/unsubscribe/{token}")

        assert response.status_code == 400
        assert not self._suppressed(db_session, lead)


class TestEveryDeliveredTokenUsesTheLinkHelpers:
    """A module that mints a link with the DATA helpers would be broken by
    the next rotation again. These are the functions that mint or read one."""

    FUNCTIONS = (engine.make_unsubscribe_token, engine.parse_unsubscribe_payload,
                 whatsapp_optin.make_optin_token, whatsapp_optin.parse_optin_token,
                 loom_video.make_token, loom_video.parse_token,
                 oauth_state.make, oauth_state.parse, gmail.make_state, gmail.parse_state)

    @pytest.mark.parametrize("function", FUNCTIONS,
                             ids=lambda f: f"{f.__module__}.{f.__name__}")
    def test_it_uses_a_link_helper_and_no_data_helper(self, function):
        source = inspect.getsource(function)

        assert "encrypt_link_json" in source or "decrypt_link_json" in source
        for data_helper in ("crypto.encrypt_json", "crypto.decrypt_json",
                            "crypto.encrypt_str", "crypto.decrypt_str"):
            assert data_helper not in source

    def test_no_other_module_mints_a_token_from_a_purpose_payload(self):
        """A new kind of link shows up as an encrypt_json({... "purpose": ...})
        somewhere in app/: it must be added to FUNCTIONS and use the link
        helpers."""
        import ast
        import pathlib

        root = pathlib.Path(__file__).resolve().parents[1] / "app"
        offenders = []
        for path in sorted(root.rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if not (isinstance(node, ast.Call) and node.args
                        and isinstance(node.args[0], ast.Dict)):
                    continue
                name = (node.func.attr if isinstance(node.func, ast.Attribute)
                        else getattr(node.func, "id", ""))
                keys_ = {k.value for k in node.args[0].keys if isinstance(k, ast.Constant)}
                if name == "encrypt_json" and keys_ & {"purpose", "nonce", "p", "n"}:
                    offenders.append(f"{path.relative_to(root.parent)}:{node.lineno}")
        assert offenders == [], f"link tokens minted with the data helper: {offenders}"
