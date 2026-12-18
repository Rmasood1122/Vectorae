"""The sixth copy guard: the signed name must not contradict the mailbox.

WHY THIS EXISTS. Every brief on the live account ends "SIGN-OFF: always end
with Carla Duggan ... Never sign with any other name." On 2026-12-18 three
step-3 renders of ONE sequence, hours apart on identical input, were signed
"Carla Duggan" (09:34:55Z, correct), "Brooks" (09:34:31Z) and "Ankita"
(15:07:41Z). So the name was ON RECORD and the prompt rule was disobeyed --
M-86's documented shape, "a prohibition in a step brief is advisory".
check_signoff cannot see it: a well-formed first name is not a placeholder.

WHAT IT COMPARES. The sign-off against the mailbox the message will leave
from -- its display_name when set, otherwise the address local part, which
with no display name IS what the recipient sees in the From header
(smtp_channel: formataddr((display, addr)) if display else addr).

PRECISION IS THE POINT, NOT DETECTION (M-85). These go to HVAC, plumbing
and electrical contractors. A false positive silently stops legitimate
mail, so the negative controls below carry as much weight as the positives.
"""
from __future__ import annotations

import pytest

from app.services import generated_copy_guard as g

FOOTER = (
    "\n\n--\n2897 N. Druid Hills Rd. #299, Atlanta, GA 30329\n"
    "Don't want these emails? Unsubscribe instantly: https://example.com/u/tok"
)


class _Mailbox:
    """Stands in for CustomSmtpAccount: the guard reads two fields."""

    def __init__(self, email_address: str, display_name: str | None = None):
        self.email_address = email_address
        self.display_name = display_name


# The body really sent at 2026-12-18T15:07:41Z, synthetic lead/company (R-S5).
REAL_BODY = (
    "Hi Bryan,\n\n"
    "Quick follow-up for Example Remote Care. If marketing is currently under "
    "contract, or a renewal is coming up, I'd like to offer a second opinion "
    "that doesn't criticize whoever you work with.\n\n"
    "At TopLine Media Agency, we work month-to-month. No lock-in: we earn the "
    "next month or you walk.\n\n"
    "Is a contract the sticking point? A one-line reply is plenty.\n\n"
    "Ankita" + FOOTER
)

# The live account's shape: nine mailboxes, one person each, display names
# all empty. Every name in HELD below belongs to one of these, which is what
# makes the hold confident without a single display name on record.
POOL = [(None, "carla@example.com"), (None, "ankita@example.com"),
        (None, "brooks@example.com"), (None, "john@example.com"),
        (None, "michael@example.com"), (None, "sarah@example.com")]

HELD = [
    ("the real sent body, signed Ankita out of Carla's mailbox",
     REAL_BODY, _Mailbox("carla@example.com"), POOL),
    ("a display name that contradicts outright",
     "Hi Bryan,\n\nShort note.\n\nDana Whitfield" + FOOTER,
     _Mailbox("carla@example.com", "Carla Duggan"), []),
    ("a wrong name above a title line",
     "Hi Bryan,\n\nShort note.\n\nAnkita Rao\nOwner, TopLine Media" + FOOTER,
     _Mailbox("carla@example.com"), POOL),
    ("a one-line closing carrying the wrong name",
     "Hi Bryan,\n\nShort note.\n\nThanks, Ankita" + FOOTER,
     _Mailbox("carla@example.com"), POOL),
    ("a dotted local part still contradicts",
     "Hi Bryan,\n\nShort note.\n\nAnkita" + FOOTER,
     _Mailbox("carla.duggan@example.com"), POOL),
]

SENDABLE = [
    ("the mailbox's own first name",
     "Hi Bryan,\n\nShort note.\n\nCarla" + FOOTER, _Mailbox("carla@example.com")),
    ("first name plus last initial",
     "Hi Bryan,\n\nShort note.\n\nCarla D." + FOOTER,
     _Mailbox("carladuggan@example.com")),
    ("a surname-only sign-off",
     "Hi Bryan,\n\nShort note.\n\nDuggan" + FOOTER,
     _Mailbox("carladuggan@example.com")),
    ("the display name agrees and the local part does not",
     "Hi Bryan,\n\nShort note.\n\nAnkita" + FOOTER,
     _Mailbox("carla@example.com", "Ankita Sharma")),
    ("the greeting names the prospect, never read as the sign-off",
     "Hi Bryan,\n\nShort note.\n\nCarla" + FOOTER, _Mailbox("carla@example.com")),
    ("a third party named in the body",
     "Hi Bryan,\n\nYour rep at Carrier set this up, and we did the same for "
     "Mike at Apex HVAC.\n\nCarla" + FOOTER, _Mailbox("carla@example.com")),
    ("a quoted reply carrying a name",
     "Hi Bryan,\n\nShort note.\n\nCarla\n\nOn Tue, 16 Dec 2026, Bryan wrote:\n"
     "> Thanks Ankita, I'll look.\n" + FOOTER, _Mailbox("carla@example.com")),
    ("the footer postal line holds a person",
     "Hi Bryan,\n\nShort note.\n\nCarla\n\n--\nCarla Duggan, 2897 N. Druid "
     "Hills Rd. #299, Atlanta, GA 30329", _Mailbox("carla@example.com")),
    ("a company sign-off is not a person",
     "Hi Bryan,\n\nShort note.\n\nTopLine Media Agency" + FOOTER,
     _Mailbox("carla@example.com")),
    ("no sign-off at all",
     "Hi Bryan,\n\nWorth a conversation?" + FOOTER, _Mailbox("carla@example.com")),
    ("closes without a name",
     "Hi Bryan,\n\nShort note.\n\nThanks," + FOOTER, _Mailbox("carla@example.com")),
    ("a role mailbox cannot corroborate anything",
     "Hi Bryan,\n\nShort note.\n\nAnkita" + FOOTER, _Mailbox("info@example.com")),
    ("an initials-and-digits mailbox cannot corroborate",
     "Hi Bryan,\n\nShort note.\n\nAnkita" + FOOTER, _Mailbox("cd2024@example.com")),
    ("a mailbox with no address at all (Gmail) asserts no name",
     "Hi Bryan,\n\nShort note.\n\nAnkita" + FOOTER, _Mailbox("", None)),
    ("a city and state as the whole sign-off block is not a person",
     "Hi Bryan,\n\nShort note.\n\nBest,\nAtlanta Georgia" + FOOTER,
     _Mailbox("carla@example.com")),
    ("trade copy ending on a sentence with numbers",
     "Hi Bryan,\n\nThe panel is 200 A and the swap took 2 hours." + FOOTER,
     _Mailbox("carla@example.com")),
    ("an accented display name matches its unaccented sign-off",
     "Hi Bryan,\n\nShort note.\n\nJose" + FOOTER,
     _Mailbox("jr@example.com", "Jos\u00e9 Ram\u00edrez")),
]


class TestTheDetector:
    @pytest.mark.parametrize("what,body,account,pool", HELD, ids=[c[0] for c in HELD])
    def test_a_contradicting_sign_off_is_held(self, what, body, account, pool):
        with pytest.raises(g.GeneratedCopySenderMismatch):
            g.check_sender_match("Lead quality", body, account, pool=pool)

    @pytest.mark.parametrize("what,body,account", SENDABLE,
                             ids=[c[0] for c in SENDABLE])
    def test_legitimate_copy_still_sends(self, what, body, account):
        g.check_sender_match("Lead quality", body, account)

    def test_the_mismatch_is_reported(self):
        with pytest.raises(g.GeneratedCopySenderMismatch) as exc:
            g.check_sender_match("s", REAL_BODY, _Mailbox("carla@example.com"),
                                 pool=POOL)
        assert "Ankita" in str(exc.value)

    def test_a_nameless_mailbox_signing_a_stranger_SENDS(self):
        """The requirement that changed, and why (R-G2, M-62).

        The first version of this guard derived the owner from the address
        local part and held anything that disagreed. That held legitimate
        copy: the offline suite's own mailbox is sender@leadpilot.dev, which
        owns no one, and four tests in tests/test_signoff_guard.py and
        tests/test_placeholder_guard.py went red because a body signed "Dana
        Whitfield" was judged against the word "sender". A name derived from
        an address is a suggestion for a person to confirm, never evidence
        to hold mail on. So a mailbox with no display name whose signature
        matches nobody else in the pool now SENDS."""
        g.check_sender_match("s", REAL_BODY,
                             _Mailbox("sender@leadpilot.dev"), pool=[])
        g.check_sender_match(
            "s", "Hi Bryan,\n\nShort note.\n\nDana Whitfield" + FOOTER,
            _Mailbox("sender@leadpilot.dev"),
            pool=[(None, "carla@example.com")])

    def test_a_missing_account_is_not_a_hold(self):
        """No mailbox known: nothing to contradict, so it sends (fails open)."""
        g.check_sender_match("s", REAL_BODY, None)


class TestTheSendPathCallsIt:
    """Structural, not behavioural, and deliberately so.

    A wiring test that calls the helper itself passes with the send-path call
    removed -- M-80's shape, and the exact mistake the attachment guard's
    first wiring test made. These read the source instead.
    """

    def _source(self) -> str:
        from pathlib import Path
        return (Path(__file__).resolve().parents[1]
                / "app" / "workers" / "outreach_tasks.py").read_text()

    def test_the_send_path_calls_the_guard(self):
        src = self._source()
        assert "generated_copy_guard.check_sender_match(" in src, (
            "the send path no longer calls check_sender_match")

    def test_it_is_called_inside_the_model_written_block(self):
        """Only model prose may be checked: a saved opener, an approved reply
        and win-back copy are a person's own words and may legitimately be
        signed by someone other than the mailbox owner."""
        src = self._source()
        block = src.split("if model_written_email:", 1)
        assert len(block) == 2, "the model_written_email block has moved"
        after = block[1].split("\n        # ---- Part 1 Feature 5", 1)[0]
        assert "check_sender_match(" in after, (
            "check_sender_match left the model_written_email block")

    def test_it_is_passed_the_sending_account(self):
        """Not the strategy, not a lookup -- the mailbox resolved at dispatch."""
        src = self._source()
        call = src.split("generated_copy_guard.check_sender_match(", 1)[1][:120]
        assert "account" in call, "the guard is no longer given the mailbox"

    def test_the_hold_resets_status_to_scheduled(self):
        """M-85: send_message_impl sets SENDING before rendering, so moving
        only scheduled_at strands the row in SENDING for ever."""
        src = self._source()
        body = src.split("def _hold_sender_mismatch(", 1)[1].split("\ndef ", 1)[0]
        assert "MessageStatus.SCHEDULED" in body
        assert "SENDER_MATCH_RETRY" in body

    def test_the_hold_is_reached_from_the_chain(self):
        src = self._source()
        assert "held = _hold_sender_mismatch(" in src
