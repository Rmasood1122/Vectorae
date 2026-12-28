"""Links in an email on the SENDER's own domain, and which host this one uses.

Mail sent as `someone@example.com` whose links point at another domain looks
borrowed. A `link_domains` row names a host inside the sending domain
(`links.example.com`), and while that row is VERIFIED every link the recipient
sees -- unsubscribe, its one-click header, the open pixel, click links -- is on
it. With no verified row the links keep the deployment's own host.

Verified means one thing: `https://{link_host}/unsubscribe-check/<token>`
answered, over the public internet, that it can read our link. That proves DNS,
the TLS certificate and the routing at once. For it to pass, the operator needs
TWO things: a CNAME from link_host to `cname_target()`, and link_host added as a
custom domain at the hosting provider, which is what gets it a certificate.

It does NOT prove whose domain it is: the host answers for every account, and a
mailbox is an address somebody typed into a form. So `verify` first asks for one
of these (`_mailbox_proves` / `txt_record`):

  * a mailbox on the domain that a server able to speak for the domain has just
    let the user into: a connected Google or Microsoft account, or an SMTP login
    at Google, Microsoft or the domain's own host. A login at any other server
    proves nothing, because the user chose the server;
  * or a TXT record at `_vectorae.<domain>` with the account's own value, which
    only somebody who runs the domain's DNS can add. It outranks a mailbox: it
    takes a host back from an account whose own record is not there.

A verified host that fails is not forgotten. The emails that met it are held,
after FAILURES_BEFORE_FALLBACK failures in a row links go back to the
deployment's own host, and the health sweep asks again until it answers.

OAuth redirect URIs never read anything here: they stay on `public_base_url`,
as each provider has it registered (GAP-DELIV-02).

Which host an email uses is carried by a context variable, because
`sequence_engine.build_compliant_email` cannot take a new argument (MEMORY
M-106). `isolated` / `using` reset it, so it never reaches the next email.
"""

from __future__ import annotations

import functools
import hashlib
import ipaddress
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.core.logging import get_logger
from app.db.models import (
    CustomSmtpAccount,
    GmailAccount,
    Lead,
    LinkDomain,
    Microsoft365Account,
)

logger = get_logger("services.link_domains")

#: Failures in a row before a verified host is left out of new emails...
FAILURES_BEFORE_FALLBACK = 3
#: ...counting those closer together than this once: many emails are due at the
#: same minute, and one short fault meets all of them.
FAILURE_SPACING = timedelta(minutes=5)
#: How many failing hosts one sweep asks (each may take seconds to time out).
RECHECK_LIMIT = 50

# --------------------------------------------------------------------------
# The link this email carries
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class LinkContext:
    """The unsubscribe link of ONE email to ONE lead."""

    base: str                               # https://host, no trailing slash
    token: str
    lead_id: uuid.UUID
    address: str                            # the lead's address, normalised
    link_domain_id: uuid.UUID | None = None  # None = the deployment's own host
    #: time.monotonic() when the live check answered for THIS token; None when
    #: the operator switched the live check off.
    checked_at: float | None = None

    @property
    def url(self) -> str:
        return f"{self.base}/unsubscribe/{self.token}"


_active: ContextVar[LinkContext | None] = ContextVar("link_context", default=None)


def normalise_address(address: str | None) -> str:
    return (address or "").strip().lower()


def active() -> LinkContext | None:
    return _active.get()


def activate(context: LinkContext) -> None:
    """Set the context for the rest of an `isolated` call."""
    _active.set(context)


@contextmanager
def using(context: LinkContext) -> Iterator[None]:
    token = _active.set(context)
    try:
        yield
    finally:
        _active.reset(token)


def isolated(func):
    """Run `func` with no context of its own, and put back what was there. One
    email's host and token can then never reach the next, whatever is raised."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        token = _active.set(None)
        try:
            return func(*args, **kwargs)
        finally:
            _active.reset(token)
    return wrapper


def current_base() -> str | None:
    """The origin this email's links use, or None for the deployment's own."""
    context = _active.get()
    return context.base if context is not None else None


def current_token(lead: Lead) -> str | None:
    """The token already checked for this lead AND this address, or None."""
    context = _active.get()
    if (context is None or context.lead_id != lead.id
            or context.address != normalise_address(lead.email)):
        return None
    return context.token


# --------------------------------------------------------------------------
# Host names
# --------------------------------------------------------------------------


class LinkDomainError(Exception):
    """A refusal the API answers with `status` and `detail`."""

    def __init__(self, status: int, detail: dict):
        super().__init__(detail["message"])
        self.status = status
        self.detail = detail


#: Names a registry sells under, as in co.uk or com.au. There is no public
#: suffix list here (that would be a dependency), so this is the common shape
#: plus the shared hosting names below. The rule that carries the weight is a
#: different one: the sending domain must be one the user has a mailbox on.
_REGISTRY_LABELS = frozenset({"ac", "co", "com", "edu", "gob", "gouv", "gov", "ltd", "me", "mil",
                              "net", "nhs", "nom", "org", "plc", "sch"})
_SHARED_SUFFIXES = frozenset({
    "onrender.com", "vercel.app", "netlify.app", "herokuapp.com", "github.io", "pages.dev",
    "workers.dev", "web.app", "firebaseapp.com", "azurewebsites.net", "cloudfront.net",
    "amazonaws.com", "blogspot.com", "uk.com", "us.com", "eu.com", "co.com"})
_LABEL = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)")


def _invalid(message: str) -> LinkDomainError:
    return LinkDomainError(422, {"error": "link_domain_invalid", "message": message})


def is_public_suffix(domain: str) -> bool:
    labels = domain.split(".")
    if len(labels) < 2 or domain in _SHARED_SUFFIXES:
        return True
    return len(labels) == 2 and len(labels[1]) == 2 and labels[0] in _REGISTRY_LABELS


def normalise_domain(raw: str | None) -> str:
    """Lower-case ASCII host name with no trailing dot. Raises LinkDomainError
    for a URL, an IP address or anything that is not a full host name."""
    host = (raw or "").strip().lower().rstrip(".")
    if not host.isascii():
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            raise _invalid("That is not a valid domain name.") from None
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        raise _invalid("Enter a domain name, not an IP address.")
    labels = host.split(".")
    if (len(host) > 253 or len(labels) < 2 or labels[-1].isdigit()
            or not all(_LABEL.fullmatch(label) for label in labels)):
        raise _invalid("Enter only the domain name, like links.example.com, with no "
                       "https:// and no path.")
    return host


def _is_inside(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def cname_target() -> str | None:
    """Where the CNAME of a link host must point: the API's own host name."""
    return settings.recipient_link_host or None


def host_of(url: str | None) -> str:
    try:
        return (urlparse(url or "").hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


# --------------------------------------------------------------------------
# Reads (every one filtered by the owner, R-C4)
# --------------------------------------------------------------------------


def _domain_of_address(address: str | None) -> str | None:
    if not address or "@" not in address:
        return None
    try:
        return normalise_domain(address.rsplit("@", 1)[1])
    except LinkDomainError:
        return None


def mailbox_domains(session: Session, user_id) -> dict[str, int]:
    """{sending domain: how many of the user's mailboxes are on it}. A removed
    mailbox does not count, and neither does consumer webmail (gmail.com): its
    owner cannot add a host to it."""
    from app.services import deliverability  # noqa: PLC0415

    addresses = [
        *session.execute(select(CustomSmtpAccount.email_address).where(
            CustomSmtpAccount.user_id == user_id,
            CustomSmtpAccount.removed_at.is_(None))).scalars(),
        *session.execute(select(GmailAccount.email_address).where(
            GmailAccount.user_id == user_id)).scalars(),
        *session.execute(select(Microsoft365Account.email_address).where(
            Microsoft365Account.user_id == user_id)).scalars(),
    ]
    counts: dict[str, int] = {}
    for address in addresses:
        domain = _domain_of_address(address)
        if domain and domain not in deliverability.CONSUMER_DOMAINS:
            counts[domain] = counts.get(domain, 0) + 1
    return counts


def verified_for_sender(session: Session, user_id, address: str | None) -> LinkDomain | None:
    """The verified and working row for EXACTLY this mailbox's domain, or None."""
    domain = _domain_of_address(address)
    if user_id is None or domain is None:
        return None
    return session.execute(select(LinkDomain).where(
        LinkDomain.user_id == user_id, LinkDomain.sending_domain == domain,
        LinkDomain.verified_at.is_not(None),
        LinkDomain.failed_checks < FAILURES_BEFORE_FALLBACK)
        .execution_options(populate_existing=True)).scalar_one_or_none()


def link_hosts(session: Session, user_id, *, verified_only: bool = False) -> set[str]:
    if user_id is None:
        return set()
    query = select(LinkDomain.link_host).where(LinkDomain.user_id == user_id)
    if verified_only:
        query = query.where(LinkDomain.verified_at.is_not(None))
    return set(session.execute(query).scalars())


def owned(session: Session, user_id, link_domain_id: uuid.UUID) -> LinkDomain:
    """The user's own row; another account's id is 404, like a missing one."""
    row = session.execute(select(LinkDomain).where(
        LinkDomain.id == link_domain_id, LinkDomain.user_id == user_id)
        .execution_options(populate_existing=True)).scalar_one_or_none()
    if row is None:
        raise LinkDomainError(404, {"error": "link_domain_not_found",
                                    "message": "This link domain does not exist."})
    return row


def _in_use(row: LinkDomain) -> bool:
    return row.verified_at is not None and row.failed_checks < FAILURES_BEFORE_FALLBACK


def _item(user_id, domain: str, row: LinkDomain | None, mailboxes: int) -> dict:
    verified = row is not None and _in_use(row)
    txt_name, txt_value = txt_record(user_id, domain)
    in_use = row.link_host if verified else settings.recipient_link_host
    if row is None:
        status = "not_set"
    elif verified:
        status = "verified"
    else:
        status = "failed" if row.last_error else "pending"

    def _iso(value: datetime | None) -> str | None:
        return value.isoformat() if value else None

    return {
        "id": str(row.id) if row is not None else None,
        "sending_domain": domain,
        "link_host": row.link_host if row is not None else None,
        "status": status,
        "links_use": in_use,
        "mismatch": not _is_inside(in_use, domain),
        "mailboxes": mailboxes,
        "verified_at": _iso(row.verified_at) if row is not None else None,
        "last_checked_at": _iso(row.last_checked_at) if row is not None else None,
        "last_error": row.last_error if row is not None else None,
        "proof_needed": row is not None and row.proof_needed,
        "txt_name": txt_name,
        "txt_value": txt_value,
    }


def item(session: Session, row: LinkDomain) -> dict:
    return _item(row.user_id, row.sending_domain, row,
                 mailbox_domains(session, row.user_id).get(row.sending_domain, 0))


def overview(session: Session, user_id) -> dict:
    """Every sending domain of the user's mailboxes, set up or not, plus any
    row whose mailboxes are gone. `mismatch` says the links in that domain's
    mail are on another domain today."""
    mailboxes = mailbox_domains(session, user_id)
    rows = {row.sending_domain: row for row in session.execute(
        select(LinkDomain).where(LinkDomain.user_id == user_id)).scalars()}
    return {"cname_target": cname_target(),
            "items": [_item(user_id, domain, rows.get(domain), mailboxes.get(domain, 0))
                      for domain in sorted({*mailboxes, *rows})]}


# --------------------------------------------------------------------------
# Whose domain it is
# --------------------------------------------------------------------------

#: Mail servers that let a name into `user@domain` only after the domain's owner
#: proved it to them.
_HOSTED_SMTP = frozenset({"smtp.gmail.com", "smtp-relay.gmail.com", "smtp.office365.com"})
#: Each login may take seconds; a domain needs one that works.
_LOGINS_TRIED = 3


def txt_record(user_id, domain: str) -> tuple[str, str]:
    """(name, value) of the record that shows this ACCOUNT runs `domain`. The
    value differs per account, so another account's record proves nothing here."""
    digest = hashlib.sha256(f"vectorae link domain|{user_id}|{domain}".encode()).hexdigest()
    return f"_vectorae.{domain}", f"vectorae-domain-verify={digest[:32]}"


def _txt_records(domain: str) -> list[str] | None:
    """What is published at the record's name; None when the lookup failed."""
    from app.services import sender_auth  # noqa: PLC0415

    try:
        return sender_auth.doh_txt(txt_record(None, domain)[0])
    except Exception as exc:  # noqa: BLE001 -- the same answer as a lookup that failed
        logger.warning("link_domain_txt_lookup_failed", error_type=type(exc).__name__)
        return None


def _mailbox_proves(session: Session, user_id, domain: str) -> bool:
    """Whether one of the user's mailboxes shows, now, that they were let into
    `domain`. Makes network calls; commits first."""
    from app.integrations import microsoft365  # noqa: PLC0415
    from app.services.smtp_channel import SmtpChannel  # noqa: PLC0415

    # Google itself told us this address when the account was connected.
    for address in session.execute(select(GmailAccount.email_address).where(
            GmailAccount.user_id == user_id)).scalars():
        if _domain_of_address(address) == domain:
            return True
    session.commit()
    for account in session.execute(select(Microsoft365Account).where(
            Microsoft365Account.user_id == user_id)).scalars().all():
        if _domain_of_address(account.email_address) != domain:
            continue
        try:
            token = microsoft365.get_valid_access_token(session, account)
            name = microsoft365.get_oauth().fetch_sign_in_name(token)
        except Exception as exc:  # noqa: BLE001 -- no proof from this one
            session.rollback()
            logger.warning("link_domain_microsoft_check_failed", error_type=type(exc).__name__)
            continue
        if _domain_of_address(name) == domain:
            return True
    accounts = [
        account for account in session.execute(select(CustomSmtpAccount).where(
            CustomSmtpAccount.user_id == user_id,
            CustomSmtpAccount.removed_at.is_(None)).order_by(
            CustomSmtpAccount.created_at)).scalars().all()
        if _domain_of_address(account.email_address) == domain
        and normalise_address(account.smtp_username) == normalise_address(account.email_address)
        and _speaks_for(account.smtp_host, domain)]
    session.commit()
    return any(SmtpChannel(account).health_check() for account in accounts[:_LOGINS_TRIED])


def _speaks_for(smtp_host: str | None, domain: str) -> bool:
    host = (smtp_host or "").strip().lower().rstrip(".")
    return host in _HOSTED_SMTP or _is_inside(host, domain)


@dataclass(frozen=True)
class _Proof:
    ok: bool
    by_txt: bool = False
    problem: str = ""
    records: tuple[str, ...] = ()       # everything published at the record's name


def _prove(session: Session, user_id, domain: str) -> _Proof:
    records = _txt_records(domain)
    published = tuple(record.strip() for record in records or ())
    if txt_record(user_id, domain)[1] in published:
        return _Proof(True, by_txt=True, records=published)
    if _mailbox_proves(session, user_id, domain):
        return _Proof(True, records=published)
    if records is None:
        return _Proof(False, problem=f"the TXT record of {domain} could not be read. "
                      "Try again in a few minutes")
    return _Proof(False, problem=f"nothing shows yet that {domain} is yours. "
                  "Add the TXT record shown here, then check again")


# --------------------------------------------------------------------------
# Writes
# --------------------------------------------------------------------------


def _release_others(session: Session, row: LinkDomain, proof: _Proof) -> str | None:
    """Take `row.link_host` from the accounts that have it verified, or say why
    not. Only a TXT record takes one, and never from an account whose own record
    still stands. Not committed."""
    others = session.execute(select(LinkDomain).where(
        LinkDomain.link_host == row.link_host, LinkDomain.user_id != row.user_id,
        LinkDomain.verified_at.is_not(None)).with_for_update()).scalars().all()
    if not others:
        return None
    if not proof.by_txt:
        return ("this address is used on another account. Add the TXT record shown here "
                "to show that the domain is yours, then check again")
    if any(txt_record(other.user_id, other.sending_domain)[1] in proof.records
           for other in others):
        return ("this address is used on another account, and its TXT record is still "
                "there. Remove that record, then check again")
    for other in others:
        other.verified_at = None
        other.proof_needed = True
        other.last_error = "another account showed that this domain is its own"
        logger.warning("link_domain_reclaimed", link_domain_id=str(other.id),
                       by_link_domain_id=str(row.id))
    return None


def save(session: Session, user_id, *, sending_domain: str, link_host: str) -> LinkDomain:
    """Create the row, or point it at another host. A changed host has to be
    verified again; saving the same one again changes nothing. Commits."""
    from app.services import deliverability  # noqa: PLC0415

    domain, host = normalise_domain(sending_domain), normalise_domain(link_host)
    if is_public_suffix(domain) or domain in deliverability.CONSUMER_DOMAINS:
        raise _invalid(f"{domain} is shared by many senders, so links cannot be moved to it.")
    if domain not in mailbox_domains(session, user_id):
        raise _invalid(f"None of your mailboxes sends from {domain}. Connect one first.")
    if host == domain or not _is_inside(host, domain):
        raise _invalid(f"The link host must be a name inside {domain}, like links.{domain}.")

    query = select(LinkDomain).where(LinkDomain.user_id == user_id,
                                     LinkDomain.sending_domain == domain)
    row = session.execute(query).scalar_one_or_none()
    if row is None:
        row = LinkDomain(user_id=user_id, sending_domain=domain, link_host=host)
        session.add(row)
        try:
            session.commit()
            return row
        except IntegrityError:      # the same domain was saved a moment ago
            session.rollback()
            row = session.execute(query).scalar_one()
    if row.link_host != host:
        row.link_host = host
        row.verified_at = row.last_checked_at = row.last_error = None
        row.failed_checks, row.proof_needed = 0, False
        session.commit()
    return row


def _host_problem(host: str) -> str | None:
    """Ask link_host, over HTTPS, whether it can read one of our links."""
    from app.services import sequence_engine, unsubscribe_gate  # noqa: PLC0415

    # A link of the real shape for a lead that does not exist: the check reads
    # the token and looks nobody up.
    token = sequence_engine.make_unsubscribe_token(uuid.uuid4())
    try:
        unsubscribe_gate.live_check(f"https://{host}", token, public_only=True)
    except unsubscribe_gate.UnsubscribeCheckFailed as exc:
        return exc.reason
    return None


def verify(session: Session, user_id, link_domain_id: uuid.UUID,
           *, now: datetime | None = None) -> LinkDomain:
    """Check that the domain is this account's and that link_host works. The
    outcome is stored either way: a failed check is an answer, not an error."""
    row = owned(session, user_id, link_domain_id)
    host, domain = row.link_host, row.sending_domain
    session.commit()                # no transaction is open across the network calls
    proof = _prove(session, user_id, domain)
    session.commit()
    error = _host_problem(host) if proof.ok else proof.problem
    # Read again: it may have been changed, deleted or claimed meanwhile.
    row = owned(session, user_id, link_domain_id)
    if row.link_host != host:
        return row                  # the answer was about another host: not stored
    proof_needed = not proof.ok
    if error is None:
        error = _release_others(session, row, proof)
        proof_needed = error is not None
    row.last_checked_at = now or datetime.now(timezone.utc)
    row.last_error = error[:200] if error else None
    row.proof_needed = proof_needed
    if error is None:
        row.verified_at, row.failed_checks = row.last_checked_at, 0
    elif proof_needed:
        row.verified_at = None
    else:
        # Somebody looked and it did not work: out of use now. One that worked
        # before is asked again by `recheck_failing`.
        row.failed_checks = max(row.failed_checks, FAILURES_BEFORE_FALLBACK)
    session.commit()
    logger.info("link_domain_checked", link_domain_id=str(row.id), ok=error is None)
    return row


def mark_failed(session: Session, link_domain_id: uuid.UUID, reason: str,
                *, now: datetime | None = None) -> None:
    """The send path found a verified host not answering. Commits."""
    row = session.get(LinkDomain, link_domain_id)    # an id this process read, not a caller's
    if row is None:
        return
    now = now or datetime.now(timezone.utc)
    last = row.last_checked_at
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    if row.failed_checks and last is not None and now - last < FAILURE_SPACING:
        return                      # the same fault, met by the next email
    row.failed_checks += 1
    row.last_checked_at = now
    row.last_error = reason[:200]
    session.commit()
    logger.warning("link_domain_failed", link_domain_id=str(link_domain_id),
                   failures=row.failed_checks)


def mark_working(session: Session, link_domain_id: uuid.UUID) -> None:
    """It answered: earlier failures no longer count. Commits when any did."""
    done = session.execute(update(LinkDomain).where(
        LinkDomain.id == link_domain_id, LinkDomain.failed_checks > 0).values(
        failed_checks=0, last_error=None, last_checked_at=datetime.now(timezone.utc)))
    if done.rowcount:
        session.commit()
        logger.info("link_domain_working_again", link_domain_id=str(link_domain_id))


def recheck_failing(session: Session) -> dict[str, int]:
    """Ask every verified host with a failure on record again. Called by an
    existing sweep (deliverability_tasks.refresh_mailbox_health)."""
    rows = session.execute(select(LinkDomain.id, LinkDomain.link_host).where(
        LinkDomain.verified_at.is_not(None), LinkDomain.failed_checks > 0)
        .order_by(LinkDomain.last_checked_at).limit(RECHECK_LIMIT)).all()
    working = 0
    for link_domain_id, host in rows:
        session.commit()            # no transaction is open across the HTTP call
        problem = _host_problem(host)
        if problem is None:
            mark_working(session, link_domain_id)
            working += 1
        else:
            # Still failing: the count that keeps it out of use stays as it is.
            session.execute(update(LinkDomain).where(LinkDomain.id == link_domain_id).values(
                last_checked_at=datetime.now(timezone.utc), last_error=problem[:200]))
            session.commit()
    return {"checked": len(rows), "working": working}


def delete(session: Session, user_id, link_domain_id: uuid.UUID) -> None:
    session.delete(owned(session, user_id, link_domain_id))
    session.commit()
