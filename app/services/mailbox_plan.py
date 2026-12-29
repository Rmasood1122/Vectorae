"""The mailbox planner: how many emails a week, which mailboxes, at what price.

Spec: docs/features/mailbox-planner.md. Reads the account, saves a plan and
emails the owner and the administrators what changed. It connects nothing,
charges nothing and touches no send path: a mailbox still sends only what
custom_smtp_service.pick_account allows.
"""
from __future__ import annotations

import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.core import mailbox_catalog as cat
from app.core.logging import get_logger
from app.core.plans import check_channel, get_plan
from app.db.models import GmailAccount, MailboxPlanChange, Microsoft365Account, User
from app.services import account_mail, custom_smtp_service, send_days, signup_watch
from app.services.email_sender import EmailSendError, send_email

logger = get_logger("services.mailbox_plan")

#: The hourly sweep only looks back this far for an email that never went out.
SWEEP_WINDOW = timedelta(days=7)
SWEEP_LIMIT = 50


class MailboxPlanError(ValueError):
    """The plan cannot be saved; the text is ours and safe to show."""


def sending_days() -> int:
    skip = send_days.baseline_skip("email")
    return sum(not send_days.is_closed(day, skip) for day in range(7))


def plan_weekly_emails(plan_name: str) -> int | None:
    """The weekly volume the plan was priced for. 0 = the plan cannot send
    email; None = no figure exists for it."""
    if not get_plan(plan_name)["channels"]:
        return 0
    monthly = cat.PLAN_MONTHLY_EMAILS.get(plan_name)
    return None if monthly is None else monthly * 7 // 30


def connected_mailboxes(db: Session, user_id: uuid.UUID) -> list[dict]:
    """The mailboxes that would actually send, in the send path's own order:
    custom SMTP if there is any, else Microsoft 365, else Gmail. `daily` is
    the limit in force for SMTP and the recommended volume for the others."""
    from app.integrations import microsoft365  # noqa: PLC0415

    pool = custom_smtp_service.list_accounts(db, user_id)
    if pool:
        limits = custom_smtp_service.warmup_limits(db, pool, sunday_rest=False)
        return [{"email": a.email_address, "provider": "smtp",
                 "daily": limits[a.id]} for a in pool]
    ms = db.execute(select(Microsoft365Account).where(
        Microsoft365Account.user_id == user_id)).scalar_one_or_none()
    if ms is not None and microsoft365.can_send(ms):
        return [{"email": ms.email_address, "provider": "microsoft365",
                 "daily": cat.WARM_DAILY}]
    gmail = db.execute(select(GmailAccount).where(
        GmailAccount.user_id == user_id)).scalar_one_or_none()
    return [] if gmail is None else [{"email": gmail.email_address or "Gmail",
                                      "provider": "gmail", "daily": cat.WARM_DAILY}]


def quote(plan_name: str, counts: dict[str, int], connected: list[dict]) -> dict:
    """Volume and price of `counts` mailboxes ON TOP of the connected ones.

    Adding any mailbox means sending from SMTP, and the send path never falls
    back to Gmail or Microsoft 365 while an SMTP mailbox exists -- so those
    stop counting (`replaces_connected`)."""
    days, added = sending_days(), sum(counts.values())
    replaces = bool(added and connected and connected[0]["provider"] != "smtp")
    base = 0 if replaces else sum(m["daily"] for m in connected)
    weeks = [days * (base + sum(n * cat.KINDS[k]["ramp"][w] for k, n in counts.items()))
             for w in range(cat.RAMP_WEEKS)]
    volume = plan_weekly_emails(plan_name)
    provisioned = sum(n for k, n in counts.items() if k != cat.EXISTING)
    domains = -(-provisioned // cat.MAILBOXES_PER_DOMAIN)
    return {
        "capacity_by_week": weeks,
        "weekly_emails": weeks[-1] if volume is None else min(weeks[-1], volume),
        "limited_by_plan": volume is not None and weeks[-1] > volume,
        "replaces_connected": replaces,
        "monthly_price_cents": sum(n * cat.monthly_price_cents(k) for k, n in counts.items()),
        "domains": domains,
        "domain_price_cents": domains * cat.domain_price_cents(),
    }


def _counts(rows: list[dict], connected: list[dict]) -> dict[str, int]:
    """Kinds in a plan, leaving out the mailboxes connected since it was saved."""
    have = {m["email"].lower() for m in connected}
    counts = Counter(r["kind"] for r in rows if (r.get("email") or "").lower() not in have)
    return {kind: counts.get(kind, 0) for kind in cat.KINDS}


def latest(db: Session, user_id: uuid.UUID) -> MailboxPlanChange | None:
    return db.execute(
        select(MailboxPlanChange).where(MailboxPlanChange.user_id == user_id)
        .order_by(MailboxPlanChange.created_at.desc()).limit(1)).scalar_one_or_none()


def plan_out(row: MailboxPlanChange | None) -> dict | None:
    return None if row is None else {
        "mailboxes": row.mailboxes_json, "domain": row.domain,
        "weekly_emails": row.weekly_emails, "monthly_price_cents": row.monthly_price_cents,
        "domain_price_cents": row.domain_price_cents, "saved_at": row.created_at.isoformat()}


def overview(db: Session, user: User) -> dict:
    plan_name = getattr(user.plan, "value", user.plan) or "free"
    plan, volume = get_plan(plan_name), plan_weekly_emails(plan_name)
    connected, saved = connected_mailboxes(db, user.id), latest(db, user.id)
    return {
        "plan": {"name": plan["display_name"], "can_send_email": bool(plan["channels"]),
                 "weekly_emails": volume,
                 "recommended_mailboxes":
                     None if not volume else -(-volume // (cat.WARM_DAILY * sending_days())),
                 "max_leads_per_strategy": plan["max_leads_per_strategy"],
                 "max_sequence_steps": plan["max_sequence_steps"]},
        "sending_days": sending_days(), "warm_daily": cat.WARM_DAILY,
        "max_mailboxes": custom_smtp_service.MAX_ACCOUNTS,
        "mailboxes_per_domain": cat.MAILBOXES_PER_DOMAIN,
        "domain_price_cents": cat.domain_price_cents(),
        "options": cat.options(), "connected": connected, "saved": plan_out(saved),
        "quote": quote(plan_name, _counts(saved.mailboxes_json if saved else [], connected),
                       connected)}


def save(db: Session, user: User, rows: list[dict],
         domain: str | None) -> tuple[MailboxPlanChange | None, bool]:
    """Store the plan as a new version and commit. (row, changed): saving the
    same plan again writes nothing, so it emails nobody. Raises
    PlanLimitExceeded when the plan cannot send email at all."""
    plan_name = getattr(user.plan, "value", user.plan) or "free"
    check_channel(user, "gmail")
    connected, before = connected_mailboxes(db, user.id), latest(db, user.id)
    counts = _counts(rows, connected)
    smtp = [m for m in connected if m["provider"] == "smtp"]
    if len(smtp) + sum(counts.values()) > custom_smtp_service.MAX_ACCOUNTS:
        raise MailboxPlanError(
            f"An account can have {custom_smtp_service.MAX_ACCOUNTS} mailboxes. "
            f"You have {len(smtp)} connected.")
    if (before.mailboxes_json if before else []) == rows and (
            before.domain if before else None) == domain:
        return before, False
    figures = quote(plan_name, counts, connected)
    row = MailboxPlanChange(user_id=user.id, mailboxes_json=rows, domain=domain,
                            weekly_emails=figures["weekly_emails"],
                            monthly_price_cents=figures["monthly_price_cents"],
                            domain_price_cents=figures["domain_price_cents"])
    db.add(row)
    db.commit()
    return row, True


# -- the two emails ----------------------------------------------------------

def _usd(cents: int) -> str:
    return f"${cents / 100:,.2f}".replace(".00", "")


def _labels(row: MailboxPlanChange | None) -> Counter:
    return Counter() if row is None else Counter(
        f"{r['name']}{' <' + r['email'] + '>' if r.get('email') else ''}: "
        f"{cat.KINDS[r['kind']]['label']}" for r in row.mailboxes_json)


def _sections(row: MailboxPlanChange, before: MailboxPlanChange | None) -> list:
    new, old = _labels(row), _labels(before)
    changed = ([f"Added: {x}" for x in (new - old).elements()]
               + [f"Removed: {x}" for x in (old - new).elements()])
    if (before.domain if before else None) != row.domain:
        changed.append(f"Preferred domain: {row.domain or 'none'}")

    def was(now: str, then: str | None) -> str:
        return now if then is None or then == now else f"{now} (was {then})"

    monthly = was(_usd(row.monthly_price_cents),
                  _usd(before.monthly_price_cents) if before else None)
    return [
        ("What changed", changed or ["The order of the mailboxes"]),
        ("What it affects", [
            "Emails a week once every mailbox is warm: about "
            + was(f"{row.weekly_emails:,}", f"{before.weekly_emails:,}" if before else None),
            f"Mailbox price: {monthly} a month",
            f"Domain fee: {_usd(row.domain_price_cents)} a year"]),
        ("Your mailboxes now", list(new.elements()) or ["None"])]


def _claim(db: Session, column, change_id) -> bool:
    taken = db.execute(update(MailboxPlanChange)
                       .where(MailboxPlanChange.id == change_id, column.is_(None))
                       .values({column: datetime.now(timezone.utc)})
                       .execution_options(synchronize_session=False)).rowcount == 1
    db.commit()
    return taken


def _release(db: Session, column, change_id) -> None:
    db.execute(update(MailboxPlanChange).where(MailboxPlanChange.id == change_id)
               .values({column: None}).execution_options(synchronize_session=False))
    db.commit()


def notify(db: Session, change_id) -> dict:
    """Email the owner and every administrator about one saved version. Each
    side is claimed on its own, so a retry never repeats the one that worked."""
    row = db.get(MailboxPlanChange, uuid.UUID(str(change_id)))
    owner = db.get(User, row.user_id) if row else None
    if owner is None:
        return {"owner": 0, "admins": 0, "failed": 0}
    before = db.execute(
        select(MailboxPlanChange)
        .where(MailboxPlanChange.user_id == row.user_id,
               MailboxPlanChange.created_at < row.created_at)
        .order_by(MailboxPlanChange.created_at.desc()).limit(1)).scalar_one_or_none()
    sections = _sections(row, before)
    when = f"{row.created_at:%d %B %Y, %H:%M} UTC"
    verb = "changed" if before else "saved"
    result = {"owner": 0, "admins": 0, "failed": 0}

    costs = [cat.KINDS[r["kind"]]["cost_cents"] for r in row.mailboxes_json]
    profit = sum(cat.net_profit_cents(cat.monthly_price_cents(r["kind"]), c)
                 for r, c in zip(row.mailboxes_json, costs, strict=True) if c)
    jobs = [
        ("owner", MailboxPlanChange.owner_notified_at, [owner.email], account_mail.compose(
            subject=f"Your mailbox plan was {verb}", name=owner.full_name,
            intro=[f"Your mailbox plan was {verb} on {when}.",
                   "Nothing has been charged. If you asked for new mailboxes, we will "
                   "contact you before anything is set up or billed.",
                   "A new mailbox needs 2 to 4 weeks of warm-up. Vectorae does not raise its "
                   "daily limit for you: start low and raise it each week in Settings."],
            sections=sections, button=("Open your mailbox plan", "/mailboxes"),
            footer=f"You are receiving this because the mailbox plan of {owner.email} "
                   "was saved. It is a service message, not marketing.")),
        ("admins", MailboxPlanChange.admins_notified_at,
         [e for e in signup_watch.admin_emails(db) if e != owner.email], account_mail.compose(
            subject=f"Mailbox plan {verb}: {owner.email}", name=None,
            intro=[f"{owner.email} {verb} their mailbox plan on {when}.",
                   "Nothing was charged. Contact them to arrange any new mailboxes."],
            sections=[*sections, ("Internal: do not forward", [
                f"Vendor cost: {_usd(sum(costs))} a month",
                f"Owners' profit before income tax: {_usd(profit)} a month"])],
            button=("Open Admin", "/admin/users"),
            footer="Sent to Vectorae administrators."))]
    for side, column, addresses, (subject, html, text) in jobs:
        if not _claim(db, column, row.id):
            continue
        for address in addresses:
            try:
                send_email(to=address, subject=subject, html=html, text=text)
                result[side] += 1
            except EmailSendError:
                result["failed"] += 1
        if addresses and not result[side]:
            _release(db, column, row.id)
    logger.info("mailbox_plan_notified", change_id=str(row.id), **result)
    return result


def sweep(db: Session, *, now: datetime | None = None) -> dict:
    """Hourly: the emails a stopped broker or worker never sent."""
    cutoff = (now or datetime.now(timezone.utc)) - SWEEP_WINDOW
    ids = db.execute(
        select(MailboxPlanChange.id)
        .where(MailboxPlanChange.created_at >= cutoff,
               or_(MailboxPlanChange.owner_notified_at.is_(None),
                   MailboxPlanChange.admins_notified_at.is_(None)))
        .order_by(MailboxPlanChange.created_at.asc()).limit(SWEEP_LIMIT)).scalars().all()
    for change_id in ids:
        notify(db, change_id)
    return {"checked": len(ids)}
