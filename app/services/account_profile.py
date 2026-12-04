"""An account's postal address and time zone.

Spec: docs/features/account-address-timezone.md.

WHY THIS EXISTS
---------------
The postal line in every email footer was `settings.sender_identity`, one
string for the whole deployment (GAP-OPS-04), and the account had no time zone
of its own: its "day" came from a calendar-availability row or was UTC
(GAP-OUT-12). The founder asked for both to be asked at sign-up.

THE POSTAL LINE (`postal_line_for_strategy`), first one that is set:
  1. the CLIENT the campaign is run for (`Strategy.client_workspace_id`),
  2. the ACCOUNT that owns the campaign,
  3. the deployment's `settings.sender_identity` -- exactly what every email
     carried before, so an account with nothing on file is unchanged.
Owner and client are resolved by `sender_identity.owner_and_client`, the same
walk that decides the name a message is signed with.

NO SEND IS HELD for a missing address: existing accounts keep the deployment
footer. `missing_fields` is what the profile page uses to ask for it.

USER-ENTERED TEXT IN EVERY EMAIL
--------------------------------
These fields are typed into a form and printed in the footer of every email
the account sends, so they are checked twice:
  * on the way IN (`clean_address`): control characters, line breaks, angle
    brackets, links and bare domains ("evil.com", which a mail client turns
    into a link by itself) are REFUSED, lengths are capped, the country must
    be a real ISO code;
  * on the way OUT (`format_line`): the same check runs again on the stored
    columns, because a row can be written around the form (a migration, an
    import, a hand edit). An address that fails it is treated as NOT SET and
    the next source is used -- it is never "repaired" into the footer.
The result is one line of plain text. It is never HTML: the HTML twin of an
email is built from the plain body by `open_tracking.html_body`, which
escapes all of it, footer included.

LEGAL NOTE. Whether a per-account or per-client address satisfies CAN-SPAM's
"valid physical postal address of the sender" for a given campaign has had NO
lawyer review (GAP-OPS-04). Nothing here verifies that an address is real.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from contextlib import contextmanager
from contextvars import ContextVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from app.config import settings
from app.services.countries import COUNTRIES, normalize_country

logger = logging.getLogger(__name__)

#: The zone the sign-up form preselects (founder: "set the default time to
#: EST"). It is a FORM default only: an account with no stored zone resolves
#: as it did before (calendar row, then UTC) -- see
#: daily_send_approval.account_timezone.
DEFAULT_TIMEZONE = "America/New_York"

ADDRESS_FIELDS = ("line1", "line2", "city", "region", "postal_code", "country")
REQUIRED_FIELDS = ("line1", "city", "postal_code", "country")
#: Countries whose addresses need a state / province.
REGION_REQUIRED = frozenset({"US", "CA"})
#: Caps per field; equal to the column lengths (migration 0121).
LIMITS = {"line1": 120, "line2": 120, "city": 80, "region": 80, "postal_code": 20,
          "country": 2}
TIMEZONE_MAX_CHARS = 64
#: The longest line the footer will ever print.
LINE_MAX_CHARS = 480

SOURCE_CLIENT = "client"
SOURCE_ACCOUNT = "account"
SOURCE_DEPLOYMENT = "deployment"

MISSING_ADDRESS = "postal_address"
MISSING_TIMEZONE = "timezone"

_LABELS = {"line1": "Address line 1", "line2": "Address line 2", "city": "City",
           "region": "State / province", "postal_code": "Postal code",
           "country": "Country"}
_LINK = re.compile(r"://|www\.|https?:", re.IGNORECASE)

# ---- a bare domain is a link too -------------------------------------------
# Mail clients turn "evil.com" into a link with no scheme and no "www.", so a
# domain typed into an address field would be a link in the footer of every
# email the account sends. A piece of the text is refused when it reads
# name.suffix -- two or more dot-separated labels, none empty -- and the
# suffix is one a mail client recognises: a country code or one of the common
# generic endings below.
#
# What that leaves alone, on purpose (tests/test_account_address_timezone.py
# lists them as negative controls): "St.", "Ave.", "P.O. Box", "No. 5",
# "Bldg. 2", "U.S.A.", "D.C." -- a trailing full stop ends a word, a
# one-letter last label is an initial, a last label with a digit is a number
# -- and "St.Louis", "Ft.Worth", "Co.Ltd": their last word is not a suffix on
# the list. The list is deliberately NOT every registered ending (.ltd, .inc
# and .box exist): each one added refuses real addresses.
#
# What it does refuse that is not hostile: an abbreviation run into a
# two-letter word that is also a country code ("Av.de la Paz"). The message
# says how to write it: with a space after the full stop.
_GENERIC_SUFFIXES = frozenset({
    "com", "net", "org", "edu", "gov", "mil", "int", "info", "biz", "name", "pro",
    "mobi", "app", "dev", "xyz", "online", "site", "shop", "store", "tech", "top",
    "club", "live", "link", "click", "page", "web", "blog", "cloud", "email", "news",
    "agency", "digital", "media", "world", "today", "life", "space", "website", "icu",
    "vip", "work", "fun", "art", "zone", "uk", "eu", "su", "ac",
})
_DOMAIN_SUFFIXES = _GENERIC_SUFFIXES | frozenset(code.lower() for code in COUNTRIES)
#: Where one candidate piece ends: white space and everything that can sit
#: around a host name in running text or in a URL.
_PIECE_BREAK = re.compile(r"""[\s,;()\[\]{}"'/\\?#=&:@!|]+""")


def _reads_as_domain(text: str) -> bool:
    for piece in _PIECE_BREAK.split(text):
        labels = piece.strip(".-").split(".")
        if len(labels) >= 2 and all(labels) and labels[-1].lower() in _DOMAIN_SUFFIXES:
            return True
    return False

_ZONE = re.compile(r"[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+)*")
#: Unicode categories that never belong in an address: control (Cc), format
#: (Cf: bidi overrides, zero-width), line / paragraph separators, surrogates,
#: private use and unassigned.
_BAD_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs", "Co", "Cn"})


class ProfileError(ValueError):
    """A submitted address or time zone is invalid. The message is user-facing
    and never echoes the rejected value."""


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------


def _problem(field: str, text: str) -> str | None:
    """Why `text` may not be printed in a footer, or None."""
    if any(unicodedata.category(ch) in _BAD_CATEGORIES for ch in text):
        return "contains characters that are not allowed"
    if "<" in text or ">" in text:
        return "cannot contain < or >"
    if _LINK.search(text):
        return "cannot contain a link"
    if _reads_as_domain(text):
        return ("cannot contain something that reads as a web address (put a space "
                "after a full stop, as in \"St. Louis\")")
    if len(text) > LIMITS[field]:
        return f"must be {LIMITS[field]} characters or fewer"
    return None


def _field(raw, field: str) -> str | None:
    """One cleaned field, or None when blank. Raises ProfileError."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ProfileError(f"{_LABELS[field]} must be text.")
    problem = _problem(field, raw.strip())
    if problem:
        raise ProfileError(f"{_LABELS[field]} {problem}.")
    return " ".join(raw.split()) or None


def clean_address(raw) -> dict:
    """Validate a submitted address and return it normalised: the six
    ADDRESS_FIELDS, blanks as None, country as an upper-case ISO code.
    Raises ProfileError with a sentence the form can show."""
    if not isinstance(raw, dict):
        raise ProfileError("Enter your postal address.")
    cleaned = {field: _field(raw.get(field), field) for field in ADDRESS_FIELDS}
    for field in REQUIRED_FIELDS:
        if not cleaned[field]:
            raise ProfileError(f"{_LABELS[field]} is required for your postal address.")
    country = normalize_country(cleaned["country"])
    if country is None:
        raise ProfileError("Choose the country of your postal address.")
    cleaned["country"] = country
    if country in REGION_REQUIRED and not cleaned["region"]:
        raise ProfileError("State / province is required for an address in the "
                           "United States or Canada.")
    return cleaned


#: What `address_problem` answers when a refusal carries no sentence of its own.
ADDRESS_REFUSED = "That postal address cannot be used."


def address_problem(raw) -> tuple[dict | None, str | None]:
    """(cleaned address, None) or (None, the sentence to show). `raw` of None
    means "clear the address" and gives (None, None). Never raises: a caller
    with its own error type raises it from the returned sentence, outside any
    `except`, so no error is ever built from exception text."""
    if raw is None:
        return None, None
    try:
        return clean_address(raw), None
    except ProfileError as exc:
        return None, (exc.args[0] if exc.args and isinstance(exc.args[0], str)
                      else ADDRESS_REFUSED) or ADDRESS_REFUSED


def clean_timezone(value) -> str:
    """A real IANA zone name, or ProfileError."""
    if not isinstance(value, str) or not value.strip():
        raise ProfileError("Choose your time zone.")
    value = value.strip(" ")
    if len(value) > TIMEZONE_MAX_CHARS or not _ZONE.fullmatch(value):
        raise ProfileError("That is not a time zone we recognise.")
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ProfileError("That is not a time zone we recognise.") from None
    return value


def valid_timezone(value) -> str | None:
    """`value` when it is a usable zone name, else None. Never raises."""
    try:
        return clean_timezone(value)
    except ProfileError:
        return None


# --------------------------------------------------------------------------
# Reading and writing a row (User or ClientWorkspace: same column names)
# --------------------------------------------------------------------------


def set_address(row, address: dict | None) -> None:
    """Write a CLEANED address (clean_address) onto `row`, or clear it with
    None. An address is one value: all six columns are replaced together."""
    for field in ADDRESS_FIELDS:
        setattr(row, f"address_{field}", (address or {}).get(field) or None)


def _stored(row) -> dict | None:
    """The address on `row` when it is complete and safe to print, else None."""
    if row is None:
        return None
    raw = {field: getattr(row, f"address_{field}", None) for field in ADDRESS_FIELDS}
    if not any(raw.values()):
        return None
    try:
        return clean_address(raw)
    except ProfileError as exc:
        logger.warning("stored postal address on %s %s is not usable (%s) -- not printed",
                       type(row).__name__, getattr(row, "id", None), exc)
        return None


def address_of(row) -> dict | None:
    """The address to show in a form / API response, or None when not set."""
    return _stored(row)


def format_line(address: dict | None) -> str | None:
    """One line of plain text for the footer, e.g.
    "410 Example Avenue, Suite 12, Austin, TX 78701, United States".
    Re-validates, so it is safe on anything: an address that does not pass
    `clean_address` gives None."""
    if not address:
        return None
    try:
        a = clean_address(address)
    except ProfileError:
        return None
    locality = " ".join(part for part in (a["region"], a["postal_code"]) if part)
    parts = [a["line1"], a["line2"], a["city"], locality, COUNTRIES[a["country"]]]
    line = ", ".join(part for part in parts if part)
    return line[:LINE_MAX_CHARS] or None


def postal_line(row) -> str | None:
    return format_line(_stored(row))


# --------------------------------------------------------------------------
# The footer's postal line
# --------------------------------------------------------------------------


def _deployment() -> tuple[str, str]:
    return settings.sender_identity, SOURCE_DEPLOYMENT


def postal_line_for_strategy(db: Session, strategy) -> tuple[str, str]:
    """(postal line, source) for a message of `strategy`: the client's
    address, else the owning account's, else the deployment string. Never
    raises -- a lookup that breaks gives the deployment string, which is what
    every email carried before this existed."""
    if db is None or strategy is None:
        return _deployment()
    try:
        from app.services import sender_identity  # noqa: PLC0415

        _product, user, client = sender_identity.owner_and_client(db, strategy)
        for row, source in ((client, SOURCE_CLIENT), (user, SOURCE_ACCOUNT)):
            line = postal_line(row)
            if line:
                return line, source
    except Exception:  # noqa: BLE001 -- the deployment line is always safe
        logger.exception("postal address lookup failed for strategy %s",
                         getattr(strategy, "id", None))
    return _deployment()


def postal_line_for_lead(db: Session, lead) -> tuple[str, str]:
    """The same answer, reached from a lead (the compliance audit row)."""
    if db is None or lead is None or getattr(lead, "strategy_id", None) is None:
        return _deployment()
    try:
        from app.db.models import Strategy  # noqa: PLC0415

        return postal_line_for_strategy(db, db.get(Strategy, lead.strategy_id))
    except Exception:  # noqa: BLE001
        logger.exception("postal address lookup failed for lead %s", getattr(lead, "id", None))
        return _deployment()


#: The postal line of the campaign whose email is being built, set by the
#: send path for the duration of one build (footer_address). A context
#: variable, like sender_identity.sending_from, so the send path still calls
#: `build_compliant_email(lead, subject, body)` exactly as before: the sealed
#: tests/test_deliverability_autopilot.py replaces that function with a
#: three-argument stand-in, which an extra argument would break.
_footer_line: ContextVar = ContextVar("account_profile_footer_line", default=None)


@contextmanager
def footer_address(db: Session, strategy):
    """Within this block, `sequence_engine.compliance_footer` and the CASL
    notice print the postal address resolved for `strategy`."""
    token = _footer_line.set(postal_line_for_strategy(db, strategy)[0])
    try:
        yield
    finally:
        _footer_line.reset(token)


def footer_line(explicit: str | None = None) -> str:
    """The postal line to print: the one passed, else the one set by
    footer_address, else the deployment string. Always one line."""
    for candidate in (explicit, _footer_line.get()):
        line = " ".join((candidate or "").split())
        if line:
            return line
    return settings.sender_identity


# --------------------------------------------------------------------------
# The profile, as the API returns it
# --------------------------------------------------------------------------


def missing_fields(user) -> list[str]:
    """What the profile page should ask for. Informational: nothing is
    blocked on it."""
    missing = []
    if _stored(user) is None:
        missing.append(MISSING_ADDRESS)
    if valid_timezone(getattr(user, "timezone", None)) is None:
        missing.append(MISSING_TIMEZONE)
    return missing


def profile_out(user) -> dict:
    return {
        "postal_address": address_of(user),
        "timezone": valid_timezone(getattr(user, "timezone", None)),
        "default_timezone": DEFAULT_TIMEZONE,
        "profile_missing": missing_fields(user),
    }
