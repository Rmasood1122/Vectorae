"""Pre-send sender authentication: does the From domain authorise the channel?

GAP-DELIV-01. On 2026-12-12 this account had sent 146 outreach emails through
Gmail, from the connected Gmail mailbox's own address, while neither of its
domains authorised Google to send for it:

    calendarharvest.com   v=spf1 include:zohomail.com ~all      (MX: Zoho)
    toplines.online       v=spf1 include:spf.protection.outlook.com
                          include:privateemail.namecheap.com ~all  (MX: Outlook)

and neither published a Google DKIM key. 144 of the 146 were ACCEPTED (2
bounced, 1.4%) and produced 2 opens and 0 replies -- the signature of mail
that is delivered to spam, not rejected. Nothing in the product warned, because
nothing checked. This module is that check.

What it decides, and what it deliberately does not
--------------------------------------------------
It answers one question: would a receiving server be able to authenticate mail
this channel sends as this domain? That is SPF (does the domain's record
authorise the channel's infrastructure) plus DKIM (is a key published for the
channel's selector). It does NOT verify a signature -- that needs a real
message in flight -- and it does not read DMARC policy: a domain with aligned
SPF and DKIM passes DMARC whatever `p=` says, and `p=none` is exactly the
setting that let 146 unauthenticated emails through unnoticed.

Fail-open is deliberate
-----------------------
A DNS lookup that FAILS returns `unknown` and the send proceeds. The send queue
must not stall because a resolver is slow (the worker has been OOM-killed for
less -- M-38), and a deliverability check is not a compliance check: R-L1
guards the compliance path and nothing here touches it. Only a DEFINITE
negative -- a record that exists and does not authorise this channel -- holds a
message, and then only while the operator leaves the hold setting on.

The resolver is injected. Tests pass a dict; nothing in the offline suite makes
a DNS query (R-G6, R-S6).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable, Iterable

from app.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

#: A TXT lookup: the records at `name`, or None when the lookup FAILED.
#: An empty list means "the name resolved and carries no TXT record", which is
#: a real answer; None means "we do not know". The two must not be conflated --
#: treating a failure as "no record" would hold every message whenever DNS
#: hiccupped.
TxtLookup = Callable[[str], "list[str] | None"]

#: Consumer webmail. Mail from these authenticates perfectly well -- they
#: publish their own SPF and DKIM -- so this is NOT an alignment failure. It is
#: reported separately because cold B2B outreach from a free mailbox whose
#: domain has no relationship to the business is filtered on reputation
#: grounds, and whether that should stop a send is a product decision (R-C1),
#: so it is off by default.
CONSUMER_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com",
    "msn.com", "yahoo.com", "ymail.com", "aol.com", "icloud.com", "me.com",
    "mac.com", "proton.me", "protonmail.com", "pm.me", "gmx.com", "gmx.net",
    "mail.com", "yandex.com", "yandex.ru", "zoho.com", "fastmail.com",
})

#: SPF include tokens that authorise each channel's sending infrastructure,
#: and the DKIM selectors each publishes a key under. Only channels whose
#: infrastructure is KNOWN can be judged: a custom SMTP mailbox may be relayed
#: by any provider in the world and we hold no record of which, so it is
#: `unsupported` rather than guessed at.
_CHANNEL_SPF: dict[str, tuple[str, ...]] = {
    "gmail": ("_spf.google.com", "_spf.gmail.com"),
    "microsoft365": ("spf.protection.outlook.com",),
}
_CHANNEL_DKIM: dict[str, tuple[str, ...]] = {
    "gmail": ("google",),
    # Microsoft publishes CNAMEs at selector1/selector2 that point into
    # onmicrosoft.com; a CNAME answer counts as published (see `doh_txt`).
    "microsoft365": ("selector1", "selector2"),
}

ALIGNED = "aligned"
MISALIGNED = "misaligned"
CONSUMER_MAILBOX = "consumer_mailbox"
UNKNOWN = "unknown"
UNSUPPORTED = "unsupported"

#: A failure is cached briefly, a real answer for as long as the operator says.
#: Caching `unknown` for an hour would turn one slow resolver into an hour of
#: unchecked sending.
_UNKNOWN_TTL_SECONDS = 60

_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")

#: What may be sent to the resolver as a query name: a domain, optionally with
#: underscore labels such as `_domainkey`. Nothing else.
_QUERY_NAME = re.compile(r"^[a-z0-9_][a-z0-9._-]{0,252}$")


@dataclass(frozen=True)
class Verdict:
    """What we were able to establish about `domain` sending over `channel`."""

    state: str
    domain: str
    channel: str
    reason: str = ""

    @property
    def authenticated(self) -> bool:
        return self.state in (ALIGNED, CONSUMER_MAILBOX)


def valid_domain(domain: str) -> bool:
    """A resolvable DNS name, checked before it is put in a query.

    Not cosmetic: `domain` comes from a stored mailbox address and is
    interpolated into the resolver URL, so anything that is not a plain DNS
    name is refused rather than escaped.
    """
    if not domain or len(domain) > 253 or "." not in domain:
        return False
    return all(_LABEL.match(label) for label in domain.split("."))


def domain_of(address: str | None) -> str:
    """The domain half of an email address, lowercased."""
    if not address or "@" not in address:
        return ""
    return address.rsplit("@", 1)[1].strip().lower()


def _spf_record(records: Iterable[str]) -> str | None:
    for record in records:
        if record.strip().lower().startswith("v=spf1"):
            return record.strip()
    return None


def check(domain: str, channel: str, *, txt: TxtLookup) -> Verdict:
    """Decide whether `channel` can send authenticated mail as `domain`.

    Pure: every DNS answer arrives through `txt`, so this is the function the
    tests exercise directly.
    """
    domain = (domain or "").strip().lower()
    if not valid_domain(domain):
        return Verdict(UNKNOWN, domain, channel, "not a usable domain name")
    if channel not in _CHANNEL_SPF:
        return Verdict(UNSUPPORTED, domain, channel,
                       "this channel's sending infrastructure is not on record")
    if domain in CONSUMER_DOMAINS:
        return Verdict(CONSUMER_MAILBOX, domain, channel,
                       f"{domain} is consumer webmail: it authenticates, but cold "
                       "outreach from it is filtered on reputation")

    records = txt(domain)
    if records is None:
        return Verdict(UNKNOWN, domain, channel, "the SPF lookup did not answer")
    spf = _spf_record(records)
    if spf is None:
        return Verdict(MISALIGNED, domain, channel,
                       f"{domain} publishes no SPF record")
    if not any(token in spf.lower() for token in _CHANNEL_SPF[channel]):
        return Verdict(MISALIGNED, domain, channel,
                       f"{domain}'s SPF record does not authorise {channel} "
                       f"(expected {_CHANNEL_SPF[channel][0]})")

    answered = False
    for selector in _CHANNEL_DKIM[channel]:
        found = txt(f"{selector}._domainkey.{domain}")
        if found is None:
            continue           # this selector's lookup failed; try the next
        answered = True
        if found:
            return Verdict(ALIGNED, domain, channel, "SPF and DKIM both authorise")
    if not answered:
        return Verdict(UNKNOWN, domain, channel, "the DKIM lookup did not answer")
    return Verdict(MISALIGNED, domain, channel,
                   f"{domain} publishes no DKIM key for {channel} "
                   f"({_CHANNEL_DKIM[channel][0]}._domainkey.{domain} is absent)")


# --------------------------------------------------------------------------
# The default resolver, and a process-local cache in front of it
# --------------------------------------------------------------------------

_cache: dict[tuple[str, str], tuple[float, Verdict]] = {}


def doh_txt(name: str) -> list[str] | None:
    """The default resolver. A one-line indirection on purpose: the offline
    suite replaces THIS name with a refusing stub (tests/conftest.py
    no_sender_auth_dns), so the real implementation below stays reachable for
    the tests that exercise it directly. Production behaviour is unchanged.
    """
    return _resolve_txt_over_https(name)


def _resolve_txt_over_https(name: str) -> list[str] | None:
    """TXT records for `name` over DNS-over-HTTPS, or None if the lookup failed.

    DoH rather than a DNS library on purpose: `dnspython` reaches this
    container only as a transitive dependency of `email-validator` and is
    declared in neither `requirements.txt` nor `pyproject.toml`, so importing
    it directly would be an undeclared direct dependency -- M-20's trap, where
    the image and CI install different sets and production fails at import.
    `httpx` is declared for both. DoH also works where egress blocks UDP 53.

    A CNAME answer counts as a record: Microsoft publishes its DKIM selectors
    as CNAMEs, and what matters here is that the name exists.
    """
    import httpx  # noqa: PLC0415

    # httpx encodes `params`, so this is defence in depth rather than the only
    # guard. A DKIM name carries an underscore label (`google._domainkey.x`),
    # which `valid_domain` refuses by design, so the query name is checked
    # against its own charset here.
    if not _QUERY_NAME.match(name.lower()):
        return None
    try:
        response = httpx.get(settings.doh_resolver_url,
                             params={"name": name, "type": "TXT"},
                             headers={"accept": "application/dns-json"},
                             timeout=settings.sender_auth_dns_timeout_seconds)
        response.raise_for_status()
        payload = response.json()
    except Exception:
        logger.info("sender_auth dns lookup failed name=%s", name)
        return None
    if payload.get("Status") == 3:          # NXDOMAIN: a real "nothing here"
        return []
    if payload.get("Status") != 0:
        return None
    out: list[str] = []
    for answer in payload.get("Answer") or []:
        data = (answer.get("data") or "").strip()
        if answer.get("type") in (16, 5) and data:
            out.append(data.strip('"'))
    return out


def cached_check(domain: str, channel: str, *,
                 txt: TxtLookup | None = None,
                 now: float | None = None) -> Verdict:
    """`check` with a process-local TTL cache.

    Process-local, so it empties whenever the worker restarts (M-23). That is
    the right trade here: the result is a DNS fact that changes rarely, a stale
    allow lasts at most one TTL, and the alternative -- a column -- is a
    migration for a cache.
    """
    now = time.monotonic() if now is None else now
    key = (domain.strip().lower(), channel)
    hit = _cache.get(key)
    if hit is not None and hit[0] > now:
        return hit[1]
    verdict = check(domain, channel, txt=txt or doh_txt)
    ttl = (_UNKNOWN_TTL_SECONDS if verdict.state == UNKNOWN
           else max(0, settings.sender_auth_cache_seconds))
    _cache[key] = (now + ttl, verdict)
    return verdict


def reset_cache() -> None:
    """Forget every cached verdict (tests, and an operator-visible reset)."""
    _cache.clear()


def channel_of(account) -> str:
    """Which sending infrastructure this account's mail leaves by."""
    from app.db.models import (CustomSmtpAccount, GmailAccount,  # noqa: PLC0415
                               Microsoft365Account)

    if isinstance(account, GmailAccount):
        return "gmail"
    if isinstance(account, Microsoft365Account):
        return "microsoft365"
    if isinstance(account, CustomSmtpAccount):
        return "smtp"
    return "unknown"


def hold_reason(session, account, *, txt: TxtLookup | None = None) -> str | None:
    """The sentence to store on a held message, or None to let it send.

    Never raises. A deliverability check that can break a send is worse than no
    check at all, so every failure below -- a resolver that throws rather than
    returning None, a settings read that fails, an account shape this does not
    recognise -- ends as "let it send", logged. This is also what makes the
    offline suite's refusing stub safe (tests/conftest.py no_sender_auth_dns).

    `session` is accepted so the operator's settings are read from the database
    rather than from a module constant; nothing is written.
    """
    try:
        return _hold_reason(session, account, txt=txt)
    except Exception:
        logger.info("sender_auth check failed; letting the message send")
        return None


def _hold_reason(session, account, *, txt: TxtLookup | None = None) -> str | None:
    from app.services import system_settings  # noqa: PLC0415

    if not system_settings.get(session, "sender_auth_check_enabled"):
        return None
    channel = channel_of(account)
    domain = domain_of(getattr(account, "email_address", None))
    verdict = cached_check(domain, channel, txt=txt)

    if verdict.state == MISALIGNED:
        logger.warning("sender_auth misaligned domain=%s channel=%s reason=%s",
                       verdict.domain, channel, verdict.reason)
        if system_settings.get(session, "sender_auth_hold_misaligned"):
            return (f"{verdict.reason}. Mail sent this way is accepted and filed as "
                    "spam. Publish SPF and DKIM for this domain, or send from a "
                    "mailbox on a domain that authorises this channel.")
    elif verdict.state == CONSUMER_MAILBOX:
        logger.warning("sender_auth consumer mailbox domain=%s channel=%s",
                       verdict.domain, channel)
        if system_settings.get(session, "sender_auth_hold_consumer_mailbox"):
            return (f"{verdict.reason}. Send from a mailbox on your own "
                    "authenticated sending domain instead.")
    return None
