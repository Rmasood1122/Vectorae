"""Outreach Celery tasks — dispatcher (Beat), idempotent send, reply polling.

The send task is the LAST LINE of compliance enforcement: it re-checks the
suppression list, the campaign state, the enrollment state, the send
window and the daily allowance immediately before transmitting — no
matter what was true when the message was scheduled. There is no bypass
flag anywhere in this codebase, by design.

All `_impl` functions take a Session + explicit `now` so the test suite
drives them deterministically with fakes and SQLite.
"""

import logging
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import case, exists, or_, select, update
from sqlalchemy.exc import (
    IntegrityError,
    InterfaceError,
    OperationalError,
    PendingRollbackError,
    SQLAlchemyError,
)
from sqlalchemy.orm import Session

from app.config import settings
from app.db.base import SessionLocal
from app.db.models import (
    ChannelType,
    CustomSmtpAccount,
    EnrollmentStatus,
    GmailAccount,
    InboundReply,
    Lead,
    LeadStatus,
    Message,
    MessageStatus,
    Microsoft365Account,
    OptInSource,
    OptInStatus,
    Outcome,
    OutcomeEvent,
    Product,
    Sequence,
    SequenceEnrollment,
    Strategy,
    User,
    WhatsAppStepKind,
    WhatsAppTemplate,
    WhatsAppTemplateStatus,
)
from app.integrations.outreach_base import OutboundMessage, OutreachChannel
from app.services import account_profile, contact_gap, interrupted_sends, lead_hygiene
from app.services import sequence_engine as engine
from app.services import message_personalization as personalization
from app.services.message_personalization import (
    preview_whatsapp_body,
    render_message,
    render_whatsapp_variables,
)
from app.services.reply_classification import classify_reply
from app.services import compliance_rules, link_domains, reengagement, send_batch, send_holds
from app.services import unsubscribe_gate, unsubscribe_outage
from app.services.custom_smtp_service import SEND_FAILED_PREFIX as _SMTP_SEND_FAILED
from app.services import whatsapp_optin as optin_svc
from app.services.whatsapp_window import window_state_for_lead
from app.workers.celery_app import celery_app
from app.workers.lead_tasks import is_suppressed

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------
# Channel/account resolution (tests monkeypatch _get_channel)
# --------------------------------------------------------------------------


class SenderPoolUnavailable(Exception):
    """Active custom SMTP mailboxes exist but none can send right now. Not a
    RuntimeError ("no sending account"): the send path defers, never Gmail."""


_POOL_DEFERRED = "sending deferred: "   # message.error prefix while the pool cannot send


def _account_for_strategy(
    session: Session, strategy: Strategy, now: datetime | None = None,
    *, avoid_sender_ref: str | None = None, only_sender_ref: str | None = None,
) -> GmailAccount | CustomSmtpAccount | Microsoft365Account:
    """Return a sending account for this strategy's user.

    Order: custom SMTP, then Microsoft 365, then Gmail.

    Custom SMTP mailboxes come FIRST (founder decision 2026-11-24): the one
    with the fewest sends today, under its cap and inside the client's
    sending-domain pool. A pool that exists but cannot send now DEFERS the
    message -- it never falls through to another provider (M-70).

    Microsoft 365 comes before Gmail: a user who connects a work mailbox
    connects it in order to send from it. It is skipped, not failed, when
    its stored consent predates Mail.Send (Graph would answer 403 on every
    message) or when it is at its daily cap -- in both cases Gmail, if
    connected, carries the message instead.
    """
    from app.integrations import microsoft365  # noqa: PLC0415
    from app.services import client_workspaces, custom_smtp_service  # noqa: PLC0415

    product = session.get(Product, strategy.product_id)
    pool = custom_smtp_service.list_accounts(session, product.user_id)
    if pool:
        in_client_pool = [a for a in pool if client_workspaces.domain_allowed(
            session, strategy, a.email_address) is None]
        # GAP-OUT-29: a resend must not go back out from the mailbox whose
        # reputation was refused. This NARROWS the pool and removes no
        # compliance check (R-L1); when it empties the pool the message is
        # DEFERRED by the SenderPoolUnavailable branch below, as a mailbox at
        # its cap already is -- never failed, never dropped, never Gmail.
        if avoid_sender_ref:
            in_client_pool = [a for a in in_client_pool
                              if f"smtp:{a.id}" != avoid_sender_ref]
        # An approved email leaves from the mailbox it is signed as. Narrows
        # the pool, like the rule above: at its cap, the message waits for
        # tomorrow. A mailbox no longer in the pool cannot send at all, so
        # then the ordinary choice stands rather than holding it for ever.
        signed_as = [a for a in in_client_pool if f"smtp:{a.id}" == only_sender_ref]
        if signed_as:
            in_client_pool = signed_as
        ids = {a.id for a in in_client_pool}
        smtp_account = custom_smtp_service.pick_account(
            session, product.user_id, now=now, allowed=lambda a: a.id in ids)
        if smtp_account is not None:
            return smtp_account
        # A mailbox in the sending ramp has a cap of 0 on Sundays.
        full = "every custom SMTP mailbox is at its daily cap"
        if custom_smtp_service.is_sunday(now or _now()):
            full += " (a new mailbox does not send on Sundays)"
        raise SenderPoolUnavailable(
            full if in_client_pool
            else "no custom SMTP mailbox is in the client's sending-domain pool")

    ms_account = session.execute(
        select(Microsoft365Account).where(Microsoft365Account.user_id == product.user_id)
    ).scalar_one_or_none()
    if ms_account is not None and microsoft365.can_send(ms_account):
        sent = microsoft365.sends_today(session, ms_account.id, now=now)
        if sent < settings.microsoft365_daily_cap:
            if client_workspaces.domain_allowed(
                    session, strategy, ms_account.email_address) is None:
                return ms_account
            logger.info("microsoft365 mailbox outside the client sending-domain pool "
                        "strategy=%s", strategy.id)
        else:
            logger.info("microsoft365 mailbox at its daily cap strategy=%s sent=%s cap=%s",
                        strategy.id, sent, settings.microsoft365_daily_cap)
    elif ms_account is not None:
        # Connected before Mail.Send was requested: Graph refuses every
        # message with 403, so this is reported once rather than per email.
        logger.warning("microsoft365 mailbox has no Mail.Send consent — the owner must "
                       "disconnect and reconnect it; strategy=%s", strategy.id)

    gmail_account = session.execute(
        select(GmailAccount).where(GmailAccount.user_id == product.user_id)
    ).scalar_one_or_none()
    if gmail_account is not None:
        return gmail_account

    raise send_holds.NoSenderAccount(
        f"no sending account for user of strategy {strategy.id} — "
        "connect a Gmail account via /integrations/gmail/auth-url, "
        "connect Microsoft 365 via /integrations/microsoft365/auth-url, "
        "or add a custom SMTP account via /smtp-accounts"
    )


def _get_channel(
    session: Session, account: GmailAccount | CustomSmtpAccount | Microsoft365Account
) -> OutreachChannel:
    if isinstance(account, CustomSmtpAccount):
        from app.services.smtp_channel import SmtpChannel
        # The session is what `fetch_replies` needs (GAP-OUT-19): only the
        # owner's own leads and sent messages decide which inbox mail is ours.
        return SmtpChannel(account=account, session=session)
    if isinstance(account, Microsoft365Account):
        from app.integrations.microsoft365 import Microsoft365Channel
        return Microsoft365Channel(account=account, session=session)
    from app.integrations.gmail import GmailChannel
    return GmailChannel(account=account, session=session)


def _get_whatsapp_channel(session: Session) -> OutreachChannel:
    """Tests monkeypatch THIS function (like _get_channel for Gmail)."""
    from app.integrations.whatsapp import WhatsAppChannel
    return WhatsAppChannel(session=session)


# --------------------------------------------------------------------------
# Dispatcher (Celery Beat): find due messages, enqueue sends
# --------------------------------------------------------------------------


def _stagger_window_seconds(now: datetime) -> int:
    """Seconds from `now` until the next dispatch sweep, less a minute.

    A staggered send has to land BEFORE the next sweep. A message still
    SCHEDULED when that sweep runs is selected again and enqueued with
    countdown 0, and that copy transmits at once -- the claim stops a double
    send but not the collapse of the spacing.

    Measured from `now` rather than assumed, because `dispatch_due_messages_impl`
    is also called by hand: POST /strategies/{id}/run-outbound (the "Run
    Pipeline" button) and the `run_outbound` connector tool. Raised by the
    advisory review on #302: a manual run at :30 would otherwise schedule sends
    out to :59 and the :34 sweep would re-enqueue every one of them at 0.

    Beat fires dispatch on `_sweep(4)`, i.e. minutes range(4, 60,
    beat_sweep_minutes).
    """
    marks = list(range(4, 60, settings.beat_sweep_minutes)) or [4]
    ahead = next((m - now.minute for m in marks if m > now.minute),
                 60 - now.minute + marks[0])
    return max(ahead * 60 - now.second - 60, 0)


def dispatch_due_messages_impl(session: Session, now: datetime | None = None,
                               enqueue=None, *, strategy_id=None) -> list[str]:
    """Resume due paused enrollments, then enqueue every due SCHEDULED
    message whose campaign is active. Returns the enqueued message ids.

    Sends are STAGGERED by `send_stagger_seconds` (docs/features/send-
    stagger.md). The burst cadence is slow on purpose -- reply polling runs
    four minutes ahead of dispatch so a "stop" is on record before the next
    step goes out -- so without a stagger every message due in that half hour
    transmits in the same second. `enqueue` therefore takes the countdown.

    The stagger is counted PER ACCOUNT OWNER (GAP-OUT-13, founder decision
    2026-12-03): each owner's first-touch messages get their own slots in the
    sweep, in that owner's `scheduled_at` order, so one account's backlog
    cannot hold back another's. There is no deployment-wide ceiling on top.
    """
    now = now or _now()
    enqueue = enqueue or (
        lambda mid, countdown: send_message.apply_async((mid,), countdown=countdown))
    if strategy_id is None:   # the beat. A one-strategy run: _strategy_scope (end of file)
        engine.resume_due_enrollments(session, now)

    # The account owner comes back with each row (Strategy -> Product), so
    # counting per owner costs no query per account. COLUMNS, never the
    # entities: a strategy carries its research documents, the driver returned
    # a copy with every due message, and 500 due emails ran the worker out of
    # memory before one was enqueued (2026-12-22, GAP-OUT-32).
    rows = session.execute(
        select(Message.id, Message.step_no, Strategy.campaign_state, Product.user_id, Message.origin)
        .join(Lead, Lead.id == Message.lead_id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Message.status == MessageStatus.SCHEDULED,
               Message.scheduled_at <= now, *_strategy_scope(strategy_id), *_can_go_out())
        .order_by(_held_last(), Message.scheduled_at)
    ).all()

    stagger = max(settings.send_stagger_seconds, 0)
    # FIRST TOUCH ONLY, and this is the whole reason the stagger is safe.
    #
    # Reply polling runs at _sweep(0) and dispatch at _sweep(4) so that a reply
    # which arrived before the burst -- "stop" included -- is on record before
    # the next step is sent. Delaying a send inside the burst stretches the gap
    # between that poll and the send from about 4 minutes to the whole window
    # (29 at the defaults), which is the very regression this feature's own
    # rationale gives for not dispatching every minute. Raised by the advisory
    # review on #302.
    #
    # A step-1 message cannot be racing a reply: the lead has not been written
    # to in this sequence, so there is nothing for them to have replied to.
    # Follow-ups keep countdown 0 and the original ordering. The 2026-11-24
    # incident was fifteen FIRST-TOUCH emails, so this covers it.
    # A staggered burst must finish before the NEXT sweep (see the helper).
    window = _stagger_window_seconds(now)
    rows = send_batch.fit(rows, stagger=stagger, window=window)   # what one sweep can send
    enqueued: list[str] = []
    # First-touch messages given a countdown so far, PER ACCOUNT OWNER. One
    # shared counter let the account with the oldest backlog take every slot
    # of the sweep (GAP-OUT-13). Per owner, not per mailbox: the sending
    # mailbox is only chosen later, in send_message_impl.
    staggered: dict[uuid.UUID, int] = {}
    held = 0               # first-touch messages deferred to the next burst
    held_owners: set[uuid.UUID] = set()
    for message_id, step_no, campaign_state, owner_id, _origin in rows:
        if campaign_state != engine.CAMPAIGN_ACTIVE:
            continue  # paused campaigns send nothing
        if step_no != 1:
            enqueue(str(message_id), 0)   # follow-up: unchanged ordering
            enqueued.append(str(message_id))
            continue
        countdown = staggered.get(owner_id, 0) * stagger
        if stagger and countdown > window:
            held += 1     # counted below: only ELIGIBLE rows, never a
            held_owners.add(owner_id)
            continue      # paused-campaign skip. A follow-up later in the
                          # queue still goes out, and so does another
                          # account's first touch.
        enqueue(str(message_id), countdown)
        enqueued.append(str(message_id))
        staggered[owner_id] = staggered.get(owner_id, 0) + 1
    if held:
        # The only backlog signal there is (docs/features/send-stagger.md).
        logger.info("dispatch: %d first-touch message(s) held for the next "
                    "burst across %d account(s) (stagger %ds fills the %ds "
                    "window, counted per account)",
                    held, len(held_owners), stagger, window)
    return enqueued


# --------------------------------------------------------------------------
# The send task (idempotent, compliance-enforcing)
# --------------------------------------------------------------------------


@link_domains.isolated      # one email's link host and token never reach the next
def send_message_impl(session: Session, message_id: uuid.UUID,
                      channel: OutreachChannel | None = None,
                      now: datetime | None = None,
                      outcome_source: str | None = None) -> str:
    """Send one message, re-checking every compliance gate at send time.

    `outcome_source` tags the OutcomeEvent.SENT row this writes with WHY the
    send happened. It is None for the ordinary scheduled path (whose outcome
    meta stays byte-identical to what M3 wrote, so the learning loop's
    existing aggregates are untouched) and "auto_followup" when Feature 1's
    sweep drove it -- which is what makes an automatic send distinguishable
    from a sequenced one in the audit trail and in the learning loop.
    """
    now = now or _now()
    message = session.get(Message, message_id)
    if message is None:
        return "missing"
    latest = max(_due_by(message, now), _aware(message.scheduled_at) or now)  # for the claim

    # ---- idempotency guards: a retry can NEVER double-send ----------------
    if message.status is MessageStatus.SENT:
        return "already_sent"
    if message.status is MessageStatus.SENDING:
        # A previous attempt claimed it and may have transmitted before
        # crashing. Never resend automatically.
        logger.warning("message %s stuck in 'sending' — flagged, not resent", message_id)
        return "in_flight_needs_review"
    if message.status is not MessageStatus.SCHEDULED:
        return f"skipped_{message.status.value}"

    lead = session.get(Lead, message.lead_id)
    sequence = session.get(Sequence, message.sequence_id)
    strategy = session.get(Strategy, lead.strategy_id)
    enrollment = session.execute(
        select(SequenceEnrollment).where(
            SequenceEnrollment.sequence_id == message.sequence_id,
            SequenceEnrollment.lead_id == message.lead_id,
        )
    ).scalar_one_or_none()

    # ---- F04 Reply Copilot: an approved answer to an inbound reply --------
    # SAFETY GUARD. Such a row passes the stopped-enrollment gate below ONLY
    # when the stop was the reply it answers (reply_copilot.answers_the_stop);
    # every other gate in this function applies to it unchanged. Its own
    # extra checks (flag still on, draft still there, no later decline or
    # opt-out) cancel it here. Ordinary messages never enter this branch.
    from app.services import reply_copilot  # noqa: PLC0415

    is_reply_copilot = message.origin == reply_copilot.ORIGIN
    if is_reply_copilot:
        held = reply_copilot.send_time_hold(session, message, lead)
        if held is not None:
            return held
        if outcome_source is None:
            outcome_source = reply_copilot.OUTCOME_SOURCE

    # ---- Part 1 Feature 7: a "not now" re-engagement touch ----------------
    # Like a Reply Copilot answer it continues the conversation whose reply
    # stopped the sequence: it passes the stopped-enrollment gate below ONLY
    # when reengagement_memory.answers_the_stop ties the stop to that reply.
    # Its own checks (switch off, plan cancelled, prospect no longer
    # appropriate, a newer reply) cancel it here; every other gate applies.
    from app.services import reengagement_memory  # noqa: PLC0415

    is_notnow_touch = message.origin == reengagement_memory.ORIGIN
    if is_notnow_touch:
        held = reengagement_memory.send_time_hold(session, message, lead, now=now)
        if held is not None:
            return held

    # ---- hard gates (checked at SEND time, always) -------------------------
    if strategy.campaign_state != engine.CAMPAIGN_ACTIVE:
        return "campaign_paused"
    # GAP-LV-08: a paused sequence must not send. Like campaign_paused this
    # LEAVES the message scheduled rather than cancelling it -- pausing is
    # meant to be reversible, so resuming the sequence must let the queued
    # mail go, not silently have destroyed it.
    sequence = session.get(Sequence, message.sequence_id)
    if sequence is not None and engine.sequence_is_stopped(sequence):
        return f"sequence_{sequence.status.value}"
    if enrollment is None or (enrollment.status is EnrollmentStatus.STOPPED
                              and not reply_copilot.answers_the_stop(session, message, enrollment)
                              and not reengagement_memory.answers_the_stop(
                                  session, message, enrollment)):
        message.status = MessageStatus.CANCELLED
        message.error = "enrollment stopped"
        session.commit()
        return "cancelled_stopped"
    if enrollment.status is EnrollmentStatus.PAUSED:
        return "enrollment_paused"
    # ---- a lead the account REMOVED is never sent to -----------------------
    # "Remove" sets the lead to DROPPED (app/api/ui_support.py patch_lead,
    # which also stops its enrollments); a GDPR erasure and the sourcing
    # chain's suppression drop set it too. Checked here, at send time, so a
    # message scheduled before the removal -- or a status set by any other
    # path -- can never go out.
    if lead.status is LeadStatus.DROPPED:
        message.status = MessageStatus.CANCELLED
        message.error = "lead removed (status dropped)"
        _audit(session, strategy, lead, message, "blocked_lead_removed")
        session.commit()
        if enrollment.status is not EnrollmentStatus.STOPPED:
            engine.stop_enrollment(session, enrollment, reason=engine.STOP_LEAD_REMOVED)
        return "cancelled_lead_removed"
    # ---- a CLOSED lead gets no more sequence steps -------------------------
    # Closed won / lost / disqualified end the sequence (sequence_engine.
    # stop_for_status, called by every status writer). Checked here too so an
    # enrollment a writer did not stop -- or one closed before that rule
    # existed -- cannot send its next step. Sequence steps only (origin NULL).
    # Other origins have their own lead-status gates: a Reply Copilot answer
    # to a closed lead is cancelled by reply_copilot.send_time_hold
    # (cancelled_lead_status -- won / lost / disqualified are not answerable),
    # and the post-meeting follow-up is not a Message at all.
    if lead.status in engine.CLOSED_STATUSES and message.origin is None:
        message.status = MessageStatus.CANCELLED
        message.error = f"lead closed (status {lead.status.value})"
        _audit(session, strategy, lead, message, "blocked_lead_closed")
        session.commit()
        if enrollment.status in (EnrollmentStatus.ACTIVE, EnrollmentStatus.PAUSED):
            engine.stop_enrollment(session, enrollment,
                                   reason=engine.status_stop_reason(lead.status))
        return "cancelled_lead_closed"
    is_whatsapp = message.channel is ChannelType.WHATSAPP
    # Feature Group 5: the LinkedIn channel addresses the lead's profile.
    is_linkedin = message.channel is ChannelType.LINKEDIN
    # Feature Group 6: the phone channel dials the lead's number.
    is_phone = message.channel is ChannelType.PHONE
    target = (lead.phone if (is_whatsapp or is_phone)
              else lead.linkedin_url if is_linkedin else lead.email)
    if not target or is_suppressed(session, lead.email, lead.phone,
                                   linkedin=lead.linkedin_url):
        message.status = MessageStatus.CANCELLED
        message.error = "suppressed at send time" if target else "no address for channel"
        _audit(session, strategy, lead, message,
               "blocked_suppressed" if target else "blocked_no_address")
        session.commit()
        if enrollment.status is not EnrollmentStatus.STOPPED:
            # The honest reason: a lead with no address for this channel was
            # NOT suppressed, and must not be counted as a compliance stop.
            engine.stop_enrollment(session, enrollment,
                                   reason="suppressed" if target else engine.STOP_NO_ADDRESS)
        return "cancelled_suppressed" if target else "cancelled_no_address"

    # ---- Local business mode, Part B: customer win-back (SAFETY GUARD) -----
    # Every message: a prospect in a customer sequence, or an imported
    # customer in a prospect sequence, is cancelled. A customer message also
    # needs the win-back flag, email or WhatsApp, a non-healthcare local
    # business (HIPAA) and -- for email -- a current opt-in in the consent
    # ledger (WhatsApp opt-in is the existing gate below). Lookup error fails
    # CLOSED: deferred an hour. docs/features/local-business-mode.md.
    from app.services import local_business  # noqa: PLC0415

    try:
        winback_block = local_business.customer_send_block(session, lead, sequence,
                                                           message, strategy)
    except Exception:
        logger.exception("win-back check failed for message %s -- deferred", message_id)
        session.rollback()
        message = session.get(Message, message_id)
        message.scheduled_at = now + timedelta(hours=1)
        message.error = "win-back consent could not be checked -- deferred (fails closed)"
        session.commit()
        return "deferred_winback_unavailable"
    if winback_block is not None:
        local_business.cancel_for_block(session, message, winback_block)
        _audit(session, strategy, lead, message, local_business.AUDIT_BLOCKED,
               extra={"reason": winback_block})
        session.commit()
        if enrollment.status is not EnrollmentStatus.STOPPED:
            engine.stop_enrollment(session, enrollment, reason=local_business.STOP_REASON)
        return local_business.SEND_RESULT

    # ---- F05 Guardrails Studio: the account's exclusion lists -------------
    # SAFETY GUARD. Customers, open deals, churned accounts and do-not-contact
    # entries of THIS account (domain / company / contact), checked NOW -- an
    # exclusion added after the message was scheduled still stops it. Off
    # (system setting guardrails_enabled) = one settings read, no list
    # lookup, and nothing else changes. A lookup error
    # fails CLOSED: the message waits an hour and is checked again; it is
    # never sent unchecked.
    from app.services import guardrails  # noqa: PLC0415

    try:
        excluded = guardrails.send_block(session, lead, strategy)
    except Exception:
        logger.exception("exclusion check failed for message %s -- deferred", message_id)
        session.rollback()
        message = session.get(Message, message_id)
        message.scheduled_at = now + timedelta(hours=1)
        message.error = "exclusion list could not be checked -- deferred (fails closed)"
        session.commit()
        return "deferred_guardrails_unavailable"
    if excluded is not None:
        message.status = MessageStatus.CANCELLED
        message.error = f"excluded by guardrails: {excluded.kind} ({excluded.reason})"
        _audit(session, strategy, lead, message, "blocked_excluded",
               extra={"exclusion": excluded.audit()})
        session.commit()
        if enrollment.status is not EnrollmentStatus.STOPPED:
            engine.stop_enrollment(session, enrollment, reason="suppressed_excluded")
        return "cancelled_excluded"
    # ---- F10 Champion Tracker (SAFETY GUARD, every channel) ----------------
    # 1. Departure block. A person confirmed to have LEFT the company this lead
    #    was sourced at is never messaged at the old lead or the old address
    #    again. A recorded departure is a fact, so this is NOT behind the flag
    #    (no rows = no change). Lookup error fails CLOSED: deferred an hour.
    # 2. Staleness hold (flag champion_tracker_enabled). Role data older than
    #    the limit holds the message (FAILED + prefix: kept, visible,
    #    releasable) until the re-verify sweep confirms the role. No provider
    #    call here; nothing rendered; the enrollment lives.
    from app.services import champion_tracker  # noqa: PLC0415

    try:
        departed = champion_tracker.departure_block(session, lead, strategy)
        # 1b. A lead created FROM a move (a champion's new company) inherits
        #     the person's opt-outs recorded on any EARLIER record, now --
        #     suppression is keyed by address and would not follow the person.
        opted_out = (None if departed is not None else champion_tracker.derived_opt_out(
            session, lead, _owner_or_raise(session, strategy)))
    except Exception:
        logger.exception("departure check failed for message %s -- deferred", message_id)
        session.rollback()
        message = session.get(Message, message_id)
        message.scheduled_at = now + timedelta(hours=1)
        message.error = "departure check could not be run -- deferred (fails closed)"
        session.commit()
        return champion_tracker.SEND_RESULT_DEFERRED
    if departed is not None:
        champion_tracker.cancel_for_departure(message, departed)
        _audit(session, strategy, lead, message, champion_tracker.AUDIT_LEFT,
               extra={"move_id": str(departed.id)})
        session.commit()
        if enrollment.status is not EnrollmentStatus.STOPPED:
            engine.stop_enrollment(session, enrollment, reason=champion_tracker.STOP_REASON)
        return champion_tracker.SEND_RESULT_LEFT
    if opted_out is not None:
        message.status = MessageStatus.CANCELLED
        message.error = f"suppressed at send time: {opted_out}"[:1000]
        _audit(session, strategy, lead, message, "blocked_suppressed",
               extra={"earlier_record": opted_out})
        session.commit()
        if enrollment.status is not EnrollmentStatus.STOPPED:
            engine.stop_enrollment(session, enrollment, reason="suppressed")
        return "cancelled_suppressed"
    # ---- One cold opener per person per channel ----------------------------
    # app/services/first_touch_guard.py. A lead enrolled in more than one
    # sequence held one independently-eligible step-1 message per sequence,
    # and nothing asked whether the person had already been cold-opened:
    # `already_sent` and the SENDING claim below are per MESSAGE ROW. One lead
    # received two different openers two minutes apart on 2026-12-01.
    # CANCELLED, not held: a second opener never becomes correct to send. The
    # enrollment is STOPPED too, or step 2 goes out as a "follow-up" to a
    # conversation that never happened -- the defect already fixed for
    # rejected first touches. Placed with the other cancelling gates and
    # before every holding gate (see the plan-entitlement note below). A
    # lookup error fails CLOSED: deferred an hour, never sent unchecked.
    from app.services import first_touch_guard  # noqa: PLC0415

    if first_touch_guard.is_first_touch(message):
        try:
            opened_by = first_touch_guard.earlier_first_touch(session, lead, message)
        except Exception:
            logger.exception("first-touch check failed for message %s -- deferred", message_id)
            session.rollback()
            message = session.get(Message, message_id)
            message.scheduled_at = now + timedelta(hours=1)
            message.error = ("first-touch check could not be run -- deferred (fails closed)")
            session.commit()
            return first_touch_guard.SEND_RESULT_DEFERRED
        if opened_by is not None:
            message.status = MessageStatus.CANCELLED
            message.error = first_touch_guard.error_text(opened_by)[:1000]
            _audit(session, strategy, lead, message, first_touch_guard.AUDIT_BLOCKED,
                   extra={"opened_by_message": str(opened_by)})
            session.commit()
            if enrollment.status is not EnrollmentStatus.STOPPED:
                engine.stop_enrollment(session, enrollment,
                                       reason=first_touch_guard.STOP_REASON)
            return first_touch_guard.SEND_RESULT
    if champion_tracker.enabled(session):
        stale = champion_tracker.staleness_hold(session, lead, now)
        if stale is not None:
            champion_tracker.hold_message(message, stale)
            _audit(session, strategy, lead, message, champion_tracker.AUDIT_HELD,
                   extra={"reason": stale})
            session.commit()
            return champion_tracker.SEND_RESULT_HELD
    # ---- Plan entitlement, re-checked NOW (app/services/plan_holds.py) -----
    # Launch checks the plan; a downgrade after launch must not keep sending
    # what the account no longer pays for. A channel the owner's CURRENT plan
    # lacks, or a sequence step past its max_sequence_steps, is HELD (FAILED
    # + 'plan_limit: ', kept and visible, enrollment not stopped; released by
    # the plan-hold sweep once the plan covers it again). Grandfathered:
    # enrollments created before plan_holds.PLAN_HOLD_EFFECTIVE_AT, admin
    # owners, and person-approved Reply Copilot answers. Placed
    # AFTER every gate that cancels (suppression, exclusions, departures,
    # derived opt-outs): a message that must never go out is cancelled, not
    # merely held. An owner that cannot be resolved fails CLOSED: deferred an
    # hour, never sent unchecked.
    from app.services import plan_holds  # noqa: PLC0415

    try:
        plan_owner = session.get(User, _owner_or_raise(session, strategy))
        if plan_owner is None:
            raise LookupError(f"owner row missing for strategy {strategy.id}")
        over_plan = plan_holds.check(session, plan_owner, message, enrollment)
    except Exception:
        logger.exception("plan check failed for message %s -- deferred", message_id)
        session.rollback()
        message = session.get(Message, message_id)
        message.scheduled_at = now + timedelta(hours=1)
        message.error = "plan entitlement could not be checked -- deferred (fails closed)"
        session.commit()
        return "deferred_plan_check_unavailable"
    if over_plan is not None:
        plan_holds.hold_message(message, over_plan)
        _audit(session, strategy, lead, message, plan_holds.AUDIT_HELD,
               extra={"plan": str(getattr(plan_owner.plan, "value", plan_owner.plan)),
                      "reason": over_plan})
        session.commit()
        return plan_holds.SEND_RESULT

    # ---- F01 Bounce Shield (SAFETY GUARD, email only, flag default off) ----
    # An email goes only to an address verified valid (fresh), catch-all under
    # an 'allow' policy, or one a manager overrode for this lead. Blocked =
    # FAILED with the shield prefix (kept, releasable by override/re-verify),
    # audited; the enrollment is NOT stopped. Flag off: not even read.
    email_verdict_tag = None
    if not (is_whatsapp or is_linkedin or is_phone):
        from app.services import bounce_shield  # noqa: PLC0415

        if bounce_shield.enabled(session):
            shield = bounce_shield.decide(session, lead, now)
            if not shield.allowed:
                bounce_shield.block_message(session, message, shield)
                _audit(session, strategy, lead, message, bounce_shield.AUDIT_BLOCKED)
                session.commit()
                return bounce_shield.SEND_RESULT
            email_verdict_tag = shield.tag

    # ---- Feature 5: opt-in re-engagement's own switch and cap -------------
    # IN ADDITION to every gate here, never instead of one. A campaign whose
    # re-engagement was switched off since scheduling cancels; an exhausted
    # re-engagement cap defers to tomorrow. The channel daily cap below still
    # applies on top.
    if message.origin == reengagement.ORIGIN:
        held = reengagement.send_time_hold(session, strategy, lead, message, now)
        if held is not None:
            return held

    # ---- Feature A5: live conversion probability / kill signals -----------
    # A lead that has gone cold is not sent to: the gate pauses (cooling) or
    # stops (archived) its sequence and the send ends here. Probability alone
    # only judges after conversion_min_unanswered_sends unanswered sends.
    # Not for a "not now" re-engagement touch (Part 1 Feature 7): the gate's
    # kill signal for that lead IS the "not now" reply the plan answers (its
    # routing class is typically not_interested, a hard kill here), so the
    # gate would archive every such touch on the day it is due. A reply AFTER
    # that one already cancelled the touch (reengagement_memory.send_time_hold),
    # bounces / unsubscribes are enforced by suppression above and by
    # still_appropriate (statuses, lead.kill_signal), and an admin switched
    # the auto-send on deliberately.
    from app.services import conversion_probability  # noqa: PLC0415

    held = (None if is_notnow_touch
            else conversion_probability.send_gate(session, lead, enrollment, now=now))
    if held is not None:
        return held

    # ---- WhatsApp engine rules (defense in depth — the adapter's own
    # guard re-checks all of this; the ENGINE checks it too so a lead
    # without opt-in is SKIPPED and the sequence continues, rather than
    # the whole sequence dying on a ComplianceError) --------------------------
    if is_whatsapp:
        if optin_svc.current_status(session, lead.id) is not OptInStatus.OPTED_IN:
            _audit(session, strategy, lead, message, "skipped_no_consent")
            engine.skip_message(session, message, reason="skipped_no_optin", now=now)
            return "skipped_no_optin"

        if message.whatsapp_kind is WhatsAppStepKind.TEXT:
            # Free-form: re-check the 24h window at ACTUAL send time. A
            # message queued while the window was open but expired by now
            # fails CLOSED into needs_template — never silently sent.
            state = window_state_for_lead(lead, now)
            if not state.open:
                message.status = MessageStatus.NEEDS_TEMPLATE
                message.error = (
                    "24h customer-service window closed before send — "
                    "convert this step to an approved template or wait "
                    "for the lead to message again"
                )
                session.commit()
                return "needs_template_window_closed"
        else:
            # Template step: the referenced template must STILL be
            # approved at send time (it may have been rejected or
            # superseded since scheduling).
            tmpl = (session.get(WhatsAppTemplate, message.whatsapp_template_id)
                    if message.whatsapp_template_id else None)
            if tmpl is None or tmpl.status is not WhatsAppTemplateStatus.APPROVED:
                message.status = MessageStatus.NEEDS_TEMPLATE
                message.error = (
                    "referenced template is missing or no longer approved "
                    "— re-submit or pick an approved template"
                )
                session.commit()
                return "needs_template_not_approved"
            # LEGAL GUARD (product defect #28): a marketing template approved
            # before the opt-out rule (or edited outside the app) must still
            # tell the recipient how to opt out. Fails CLOSED, never sent.
            from app.services import whatsapp_templates as tmpl_rules  # noqa: PLC0415

            try:
                tmpl_rules.validate_opt_out(tmpl.body, tmpl.category)
            except tmpl_rules.TemplateError:
                message.status = MessageStatus.NEEDS_TEMPLATE
                message.error = (
                    f"approved marketing template '{tmpl.name}' has no opt-out "
                    f"instruction (e.g. \"{tmpl_rules.STANDARD_OPT_OUT}\") -- add "
                    "it, re-submit the template to Meta and use the new version"
                )
                _audit(session, strategy, lead, message, "blocked_no_opt_out")
                session.commit()
                return "needs_template_no_opt_out"

    # ---- Feature 8: the resolved compliance rule for THIS lead + channel ----
    # Workspace / region / channel overrides of the baseline, resolved now.
    # Fails closed -- see app/services/compliance_rules.py.
    rules = compliance_rules.resolve(session, lead, message.channel.value, strategy)
    if rules.consent_required and not compliance_rules.has_consent(
            session, lead, message.channel):
        # Skipped, not failed: the sequence continues on its other steps, the
        # same way a WhatsApp step without opt-in is skipped.
        engine.skip_message(session, message, reason="skipped_consent_required", now=now)
        return "skipped_consent_required"

    # ---- Email network: CASL two-year rule, re-checked NOW (review M3) ------
    # A lead added from the user's own email contacts with a Canadian (.ca)
    # address may only be emailed while the last TWO-WAY exchange is under
    # two years old (CASL s.10(10) implied consent -- needs legal
    # confirmation). Every other lead: one attribute read, nothing else.
    # Skipped like a missing consent; a lookup error defers an hour.
    if lead.source == "email_network" and not (is_whatsapp or is_linkedin or is_phone):
        from app.services import email_network_messages  # noqa: PLC0415

        try:
            casl = email_network_messages.casl_send_block(
                session, lead, notifications_owner(session, strategy), now=now)
        except Exception:
            logger.exception("CASL check failed for message %s -- deferred", message_id)
            session.rollback()
            message = session.get(Message, message_id)
            message.scheduled_at = now + timedelta(hours=1)
            message.error = "CASL check could not be run -- deferred (fails closed)"
            session.commit()
            return "deferred_casl_check_unavailable"
        if casl is not None:
            _audit(session, strategy, lead, message, "skipped_casl_window",
                   extra={"reason": casl})
            engine.skip_message(session, message, reason="skipped_casl_window", now=now)
            return "skipped_casl_window"

    # ---- the address itself: did it bounce before, is it in this country ----
    refused = (_refuse_bounced_address(session, strategy, lead, message, enrollment, now)
               or _hold_other_country(session, strategy, lead, message, now)
               or _hold_unfit_lead(session, strategy, lead, message, now))
    if refused is not None:
        return refused

    # ---- send window --------------------------------------------------------
    tz = engine.lead_timezone(lead)
    if rules.window_empty:
        # Conflicting (or invalid) rules leave no permitted hour. Closed:
        # nothing transmits, and the message is looked at again tomorrow.
        message.scheduled_at = now + timedelta(days=1)
        message.error = "no permitted send window under the current compliance rules"
        session.commit()
        return "deferred_no_send_window"
    if not engine.in_send_window(now, tz, rules.window):
        # Best time to send (docs/features/autopilot-launch.md): the best slot
        # of the day the window opens on, not its first minute. Placement only.
        _defer_to_window(session, strategy, lead, message, rules.window, tz, now)
        return "deferred_window"
    # The person's OWN sending window (PUT /best-time) is hard at send time
    # too: inside the permitted window but outside theirs -> placed at the
    # next slot inside both, never sent. No override = no SQL, unchanged.
    from app.services import send_time  # noqa: PLC0415

    override_slot = send_time.override_hold(session, strategy, message, lead, now,
                                            window=rules.window)
    if override_slot is not None:
        message.scheduled_at = override_slot
        message.error = f"{WINDOW_ERROR_PREFIX}outside the sending hours you set"
        session.commit()
        return "deferred_override_window"

    # ---- Daily send approval (SAFETY GUARD, every channel, flag default ON) --
    # Founder decision 2026-10-11: an AUTOMATIC send goes out only on a day the
    # account owner (or a workspace owner/manager) approved automatic sending
    # for this channel; LinkedIn needs an explicit acknowledgement of
    # LinkedIn's restriction risk. Placed after every cancel/skip gate and the
    # send window (so "due" means it could go out now) and before caps, the
    # LinkedIn slot, the claim and the render (so a held message spends
    # nothing). Held = still SCHEDULED, moved to the next local midnight,
    # error prefixed -- never failed, never dropped; approval releases it
    # through every gate again. Human-approved messages (send review, Reply
    # Copilot approvals) are not gated. Lookup error fails CLOSED: deferred an
    # hour. Flag off: one settings read. See docs/features/daily-send-approval.md.
    from app.services import daily_send_approval  # noqa: PLC0415

    try:
        approval_hold = daily_send_approval.send_hold(session, message, strategy, now)
    except Exception:
        logger.exception("daily send approval check failed for message %s -- deferred",
                         message_id)
        session.rollback()
        message = session.get(Message, message_id)
        message.scheduled_at = now + daily_send_approval.UNAVAILABLE_RETRY
        message.error = (f"{daily_send_approval.ERROR_PREFIX}approval could not be "
                         "checked -- deferred (fails closed)")
        session.commit()
        return daily_send_approval.SEND_RESULT_UNAVAILABLE
    if approval_hold is not None:
        before = (message.scheduled_at, message.error)
        message.scheduled_at = approval_hold.until
        message.error = approval_hold.error
        session.flush()
        # Race guard: an approval may have committed (and run its release)
        # after the hold was computed but before this tag is committed. Re-read
        # today's decision under its row lock (approve/decline take the same
        # lock); if this channel is approved now, do not park the message.
        try:
            still_held = daily_send_approval.confirm_hold(
                session, approval_hold, message.channel.value, now)
        except Exception:
            logger.exception("daily send approval re-check failed for message %s -- held",
                             message_id)
            session.rollback()
            message = session.get(Message, message_id)
            message.scheduled_at = approval_hold.until
            message.error = approval_hold.error
            still_held = True
        if still_held:
            session.commit()
            daily_send_approval.notify_if_needed(session, approval_hold, now)
            return approval_hold.result
        message.scheduled_at, message.error = before
        session.commit()      # releases the row lock before the slow part
    if (message.error or "").startswith(daily_send_approval.ERROR_PREFIX):
        message.error = None   # an earlier hold's reason no longer applies

    # ---- Autopilot's promise (docs/features/autopilot-launch.md 3.1) --------
    # The person who turned Autopilot on confirmed "nothing it schedules is
    # sent on a day I have not approved". If daily approval is switched off,
    # or no longer covers this channel, a message of an Autopilot sequence
    # waits (deferred an hour, never failed, never dropped). Normal config:
    # two settings reads, nothing else. Lookup error fails CLOSED like the
    # gate above.
    from app.services import autopilot as autopilot_svc  # noqa: PLC0415

    try:
        ap_hold = autopilot_svc.send_hold(session, message, strategy, now)
    except Exception:
        logger.exception("autopilot hold check failed for message %s -- deferred", message_id)
        session.rollback()
        message = session.get(Message, message_id)
        ap_hold = (now + autopilot_svc.HOLD_RETRY,
                   f"{autopilot_svc.HOLD_PREFIX}check could not run -- deferred (fails closed)")
    if ap_hold is not None:
        message.scheduled_at, message.error = ap_hold
        session.commit()
        return "deferred_autopilot_needs_daily_approval"
    if (message.error or "").startswith(autopilot_svc.HOLD_PREFIX):
        message.error = None

    # ---- daily cap + warm-up (per channel; deferred, never dropped) ---------
    li_account = li_action = None
    autopilot = False          # F03, set in the email branch below
    if is_linkedin:
        # Profile lookup, connect/message/InMail decision, account rotation
        # and the per-account daily ceiling -- see _prepare_linkedin.
        account = None
        prepared = _prepare_linkedin(session, strategy, lead, message, now, tz)
        if isinstance(prepared, str):
            return prepared
        li_account, li_action = prepared
    elif is_phone:
        # Admin switch, consent, dialable number, provider, daily call cap --
        # see _prepare_phone. The send window above already bounds calling
        # hours to the lead's local business day.
        account = None
        stopped = _prepare_phone(session, strategy, lead, message, now, tz)
        if stopped is not None:
            return stopped
    elif is_whatsapp:
        account = None
        if engine.whatsapp_allowance_left(session, now, rules.daily_cap) <= 0:
            tomorrow = now.astimezone(timezone.utc).replace(
                hour=0, minute=0, second=0, microsecond=0
            ) + timedelta(days=1)
            message.scheduled_at = engine.next_window_slot(tomorrow, tz, rules.window)
            message.error = f"{send_holds.DAILY_CAP_PREFIX}WhatsApp messages for today are used up"
            session.commit()
            return "deferred_cap"
    else:
        from app.services import send_review  # noqa: PLC0415

        try:
            account = _account_for_strategy(
                session, strategy, now,
                avoid_sender_ref=message.avoid_sender_ref,
                only_sender_ref=send_review.approved_sender_ref(session, message))
        except SenderPoolUnavailable as exc:
            # SMTP mailboxes exist but none can send now: wait for tomorrow's
            # window. Deferred, never dropped, never failed, never Gmail.
            tomorrow = now.astimezone(timezone.utc).replace(
                hour=0, minute=0, second=0, microsecond=0
            ) + timedelta(days=1)
            message.scheduled_at = engine.next_window_slot(tomorrow, tz, rules.window)
            message.error = f"{_POOL_DEFERRED}{exc}"
            session.commit()
            return "deferred_cap"
        except send_holds.NoSenderAccount:
            return _defer_no_sender(session, strategy, message, now)
        if (message.error or "").startswith(_SENDER_DEFERRALS):
            message.error = None   # an earlier deferral's reason no longer applies
        # GAP-DELIV-01: can a receiving server authenticate mail this channel
        # sends as this mailbox's domain? 146 emails went out over Gmail from
        # domains whose SPF authorised Zoho and Outlook instead, were accepted,
        # and were filed as spam -- 2 opens, 0 replies, and no warning anywhere.
        #
        # Placed HERE on purpose: after the account is known, and BEFORE the
        # SCHEDULED -> SENDING claim further down, so a hold leaves the row
        # SCHEDULED and needs no rescue out of SENDING (M-85). Deferred to
        # tomorrow's window, the rule every other sender deferral follows --
        # kept, never dropped, never failed, and reversible by the operator
        # turning the setting off. Fails open on a DNS failure; see
        # app/services/sender_auth.py on why that is not an R-L1 concern.
        from app.services import sender_auth  # noqa: PLC0415

        unauthenticated = sender_auth.hold_reason(session, account)
        if unauthenticated is not None:
            tomorrow = now.astimezone(timezone.utc).replace(
                hour=0, minute=0, second=0, microsecond=0
            ) + timedelta(days=1)
            message.scheduled_at = engine.next_window_slot(tomorrow, tz, rules.window)
            message.error = f"{send_holds.SENDER_AUTH_PREFIX}{unauthenticated}"[:2000]
            _audit(session, strategy, lead, message, "deferred_sender_auth",
                   extra={"domain": sender_auth.domain_of(
                       getattr(account, "email_address", None))})
            session.commit()
            return "deferred_sender_auth"
        # Part 1 Feature 4: per-mailbox deliverability health. A PAUSED mailbox
        # defers the message to tomorrow's window -- deferred, never dropped,
        # the same rule the daily cap has always followed -- and a THROTTLED
        # one lowers the ceiling for today. Neither can ever RAISE the cap: the
        # throttle is combined with the compliance rule's cap by taking the
        # smaller of the two.
        from app.services import mailbox_health  # noqa: PLC0415

        # Part 1 Feature 11: a client's prospects must never see another
        # client's sending domain. Checked HERE, in the send path, not only
        # rendered in a settings page -- an isolation rule that lives in a
        # form is an isolation rule that leaks. An empty pool means no
        # restriction, so nothing changes for an account without clients.
        from app.services import client_workspaces  # noqa: PLC0415

        wrong_pool = client_workspaces.domain_allowed(session, strategy,
                                                      account.email_address)
        if wrong_pool is not None:
            message.status = MessageStatus.FAILED
            message.error = f"sending domain not in the client's pool: {wrong_pool}"
            session.commit()
            return "blocked_client_domain"

        health = mailbox_health.gate(session, account.user_id, str(account.id))
        effective_cap = rules.daily_cap
        if health["cap"] is not None:
            effective_cap = (health["cap"] if effective_cap is None
                             else min(effective_cap, health["cap"]))
        # F03: with the Deliverability Autopilot on, the warm-up ramp also
        # applies the stepped new-mailbox schedule (sequence_engine.RAMP_SCHEDULE)
        # counted from this mailbox's first send. min() only: never a raise.
        from app.services import deliverability_autopilot  # noqa: PLC0415

        autopilot = deliverability_autopilot.enabled(session)
        if (health["state"] == mailbox_health.PAUSED
                or engine.allowance_left(session, account, now, effective_cap,
                                         autopilot=autopilot) <= 0):
            tomorrow = now.astimezone(timezone.utc).replace(
                hour=0, minute=0, second=0, microsecond=0
            ) + timedelta(days=1)
            message.scheduled_at = engine.next_window_slot(tomorrow, tz, rules.window)
            if health["state"] == mailbox_health.PAUSED:
                # The reason travels with the message, so the lead timeline
                # can say WHY this step has not gone out.
                message.error = f"mailbox paused: {health['reason'] or 'deliverability health'}"
                session.commit()
                return "deferred_mailbox_paused"
            message.error = send_holds.DAILY_CAP_REASON   # why it moved to tomorrow
            session.commit()
            return "deferred_cap"
        held = _open_unsubscribe_link(session, strategy, lead, message, account, now)
        if held is not None:
            return held

    # ---- one cold opener per person per channel, decided AT THE CLAIM -----
    # The gate ~400 lines up decides correctly but decides EARLY: nothing
    # between it and the claim below stops a sibling opener for this same
    # person going out in the meantime, and concurrent dispatch is the normal
    # case here (`send_time` spreads by spread_key=lead.id, so every sequence
    # picks the same minute for the same lead). Two halves close that window,
    # and `first_touch_guard` stays the decider for both:
    #   (1) this re-check, for the sibling that reached SENT while this
    #       message was being prepared -- no row is in SENDING then, so the
    #       index below has nothing to collide with; and
    #   (2) the unique index, for the genuinely simultaneous claim.
    # Deliberately NOT folded into the claim's WHERE clause: a WHERE that
    # matched 0 rows would be indistinguishable from an ordinary lost claim,
    # and the two need OPPOSITE dispositions (see the loser branch below).
    # Read BEFORE the rollback below can expire the object that holds it.
    enrollment_id = enrollment.id if enrollment is not None else None

    def _cancel_lost_first_touch(earlier_id: uuid.UUID | None,
                                 *, after_integrity_error: bool) -> str:
        """Cancel this opener and stop its enrollment, as the gate does.

        CANCELLED, not deferred: a second opener never becomes correct to
        send. The enrollment is STOPPED too, or step 2 goes out as a
        "follow-up" to a conversation that never happened -- the same
        disposition the gate and a rejected first touch already use.
        """
        if after_integrity_error:
            # The failed statement poisoned the transaction; nothing may be
            # read or written on it until it is given up.
            session.rollback()
        local = session.get(Message, message_id)
        local.status = MessageStatus.CANCELLED
        local.error = first_touch_guard.race_error_text(earlier_id)[:1000]
        _audit(session, strategy, lead, local, first_touch_guard.AUDIT_RACE,
               extra={"opened_by_message": str(earlier_id) if earlier_id else None,
                      "refused_by": "unique_index" if after_integrity_error else "recheck"})
        session.commit()
        # Re-fetched by id: after a rollback the object this worker held is
        # expired, and `enrollment` is a scalar_one_or_none() -- a message can
        # outlive its enrollment row, and an AttributeError here would fail the
        # Celery task instead of cancelling the send.
        live = (session.get(SequenceEnrollment, enrollment_id)
                if enrollment_id is not None else None)
        if live is not None and live.status is not EnrollmentStatus.STOPPED:
            engine.stop_enrollment(session, live, reason=first_touch_guard.STOP_REASON)
        if is_phone:
            # Give back what THIS worker reserved in its prepare step: it is
            # not going to make the call.
            from app.services import notifications, phone_calls  # noqa: PLC0415

            phone_calls.release_call_slot(
                notifications.owner_of_strategy(session, strategy), now=now)
        logger.info("message %s lost the first-touch race to %s -- cancelled",
                    message_id, earlier_id)
        return first_touch_guard.SEND_RESULT_RACE

    if first_touch_guard.is_first_touch(message):
        try:
            raced = first_touch_guard.earlier_first_touch(session, lead, message)
        except Exception:
            # Fails CLOSED, as the gate does: deferred, never sent unchecked.
            logger.exception("first-touch re-check failed for message %s -- deferred",
                             message_id)
            session.rollback()
            message = session.get(Message, message_id)
            message.scheduled_at = now + timedelta(hours=1)
            message.error = "first-touch re-check could not be run -- deferred (fails closed)"
            session.commit()
            return first_touch_guard.SEND_RESULT_DEFERRED
        if raced is not None:
            return _cancel_lost_first_touch(raced, after_integrity_error=False)

    # LAST before the claim, and nothing may commit between the two: the lock
    # it takes on this person ends with the claim's commit.
    waits = _wait_for_contact_gap(session, strategy, lead, message, rules.window, tz, now)
    if waits is not None:
        return waits

    # ---- claim (scheduled -> sending), render, persist BEFORE transmit ----
    # The claim is a CONDITIONAL UPDATE, never an ORM attribute write: the
    # status guards at the top of this function are reads, not locks, so two
    # workers can both hold this message as SCHEDULED in memory and both
    # reach this line. The WHERE clause makes the database arbitrate — only
    # the worker whose UPDATE actually moved the row out of SCHEDULED may
    # transmit; the other matches 0 rows and walks away. Same at-most-once
    # pattern as meeting_prep_tasks._claim. A message somebody moved past
    # `latest` while the checks ran is not claimed either: it goes out then.
    #
    # `uq_messages_live_first_touch` (migration 0124) arbitrates a SECOND
    # thing here, and only the database can: at most one message per
    # (lead, channel) may sit in SENDING as a cold opener, so of two openers
    # claiming at the same instant exactly one UPDATE can succeed. PostgreSQL
    # makes the later one wait on the first's uncommitted index entry and
    # then refuses it, so this is real arbitration rather than a narrower
    # window. The flush is what surfaces that refusal HERE: an IntegrityError
    # raised later, at the post-claim commit, would already have passed the
    # loser branch below. Unhandled it would fail the Celery task and leave
    # the row SCHEDULED to be retried for ever.
    try:
        claimed = session.execute(
            update(Message)
            .where(Message.id == message.id,
                   Message.status == MessageStatus.SCHEDULED,
                   or_(Message.scheduled_at.is_(None), Message.scheduled_at <= latest))
            .values(status=MessageStatus.SENDING)
            .execution_options(synchronize_session=False)
        )
        session.flush()
    except IntegrityError:
        # The sibling holds the one SENDING slot. It is not named: this
        # worker never read the row, and the refusal is the evidence.
        return _cancel_lost_first_touch(None, after_integrity_error=True)
    if claimed.rowcount != 1:
        session.rollback()
        # Give back what THIS worker reserved in its prepare step. The
        # message row itself belongs to the winner now — nothing on it may
        # be touched here (which is why this is not _phone_send_failed).
        if is_phone:
            from app.services import notifications, phone_calls  # noqa: PLC0415

            phone_calls.release_call_slot(
                notifications.owner_of_strategy(session, strategy), now=now)
        logger.info("message %s already claimed by another worker", message_id)
        return "lost_claim_race"
    # Keep the in-memory row honest (expire_on_commit=False + the Core
    # UPDATE above bypassing the identity map would otherwise leave it
    # saying SCHEDULED for the rest of this function).
    message.status = MessageStatus.SENDING
    if is_linkedin:
        # L0: handed to the user's LinkedIn task queue, never sent by us.
        message.sender_ref = "linkedin:assisted"
        message.linkedin_action = li_action
    elif is_phone:
        message.sender_ref = "phone:ai_voice"
    else:
        if is_whatsapp:
            message.sender_ref = f"whatsapp:{settings.whatsapp_phone_number_id}"
        elif isinstance(account, Microsoft365Account):
            from app.integrations import microsoft365  # noqa: PLC0415
            message.sender_ref = f"{microsoft365.SENDER_REF_PREFIX}{account.id}"
        elif isinstance(account, CustomSmtpAccount):
            message.sender_ref = f"smtp:{account.id}"
            if (message.error or "").startswith(_SMTP_SEND_FAILED):
                message.error = None   # the earlier mailbox's failure; this is a new attempt
        else:
            message.sender_ref = str(account.id)
    if _is_old_reason(message.error):
        message.error = None   # why it waited; it is going out now
    session.commit()

    handed_over = False        # True once a mail service may have the message
    stored = None              # the stored text of an email the owner sends again
    lead_id, strategy_id = lead.id, strategy.id
    try:
        # Set only on the path where a MODEL writes the words from a step
        # brief. Every other render below carries the owner's own text (an
        # approved reply, a saved opener, win-back copy), and a person may
        # legitimately write or quote a phrase the guard treats as a refusal
        # marker -- "please do not send me more" in a prospect's own words,
        # for instance. Guarding those would hard-FAIL a human's message with
        # no override and no retry.
        model_written_email = False
        if is_linkedin:
            outbound = _render_linkedin_outbound(session, strategy, lead, message, li_action)
        elif is_phone:
            outbound = _render_phone_outbound(session, strategy, lead, message)
        elif is_whatsapp:
            outbound = _render_whatsapp_outbound(session, strategy, lead,
                                                 message, now)
        else:
            if is_reply_copilot:
                # F04: the approved words, never a re-render -- with the same
                # claim check and compliant footer + headers as every email.
                outbound = _render_reply_copilot_outbound(session, strategy, lead, message)
            elif local_business.is_customer(lead):
                # Local business mode, Part B: the owner's own win-back copy.
                outbound = _render_customer_email_outbound(session, strategy, lead, message)
            elif (stored := interrupted_sends.stored_words(session, message)) is not None:
                # The owner asked to send this one again: the text it already
                # has, not a new one. Checked like a written one below unless
                # a person approved it.
                outbound = _render_stored_outbound(session, strategy, lead, message, stored)
                model_written_email = _approved_text(session, message) is None
            else:
                # Email network (docs/features/email-network.md): a lead's
                # step-1 email may carry the first email its owner wrote and
                # SAVED for this person. Those words are rendered here -- with
                # the claim check and build_compliant_email -- and then pass
                # every gate below (review queue, forbidden phrases, the
                # erasure re-claim) exactly like a written step. Every gate
                # above already ran. None = the step is written as usual.
                from app.services import email_network_messages  # noqa: PLC0415

                opener = email_network_messages.saved_opener(session, message, lead,
                                                             strategy)
                if opener is not None:
                    outbound = _render_saved_opener_outbound(session, strategy, lead,
                                                             message, opener)
                    if outcome_source is None:
                        outcome_source = email_network_messages.OPENER_SOURCE
                else:
                    outbound = _render_email_outbound(session, strategy, lead, sequence,
                                                      message, now=now, sender_account=account)
                    model_written_email = True
            # F03: an email without both RFC 8058 one-click unsubscribe
            # headers never transmits (ComplianceError -> FAILED below).
            if autopilot:
                deliverability_autopilot.require_one_click_headers(outbound.headers)
        session.commit()  # rendered content persisted before the send

        # ---- The generator must have produced an EMAIL --------------------
        # BEFORE the review queue, deliberately: a refusal is a defect, not a
        # judgement call, so it must never become a row a reviewer can approve.
        # On 2026-11-23 one did reach the queue and was held only because the
        # recipient happened to have an executive title. Raised -> FAILED.
        #
        # MODEL-WRITTEN EMAIL ONLY. The owner's own words are never checked --
        # see model_written_email above for why. After the commit, so the
        # refusal body is persisted and can be read when diagnosing the brief.
        if model_written_email:
            from app.services import generated_copy_guard  # noqa: PLC0415

            generated_copy_guard.check(outbound.subject, outbound.body)
            # A second, separate defect with a DIFFERENT remedy: copy that
            # tells the recipient a file is attached. send_email(*, to,
            # subject, html, text) cannot carry one, so the sentence is
            # always false. Held rather than failed -- the claim comes from
            # the step brief, and editing the brief makes the next render
            # clean (M-78).
            generated_copy_guard.check_attachment(outbound.subject, outbound.body)
            # A third defect with the same remedy: copy claiming we already
            # ran, pulled or hold a search/audit/screenshot OF THIS PROSPECT.
            # Nothing in app/ produces one, so the claim is false -- and the
            # brief that forbade it in those exact words was broken by the
            # very next render (see the module's third-check comment).
            generated_copy_guard.check_research(outbound.subject, outbound.body)
            # A fourth, same remedy: copy signed with a placeholder ("[Your
            # Name]") instead of the sender. Held; see _hold_signoff_placeholder.
            generated_copy_guard.check_signoff(outbound.subject, outbound.body)
            # A fifth, same remedy: copy carrying a template token nothing
            # substitutes ("You run [prospect_company]"). Square brackets are
            # not this product's merge syntax -- the only substitution is
            # numeric {{n}} on the WhatsApp path, and the email body comes
            # back from the model whole -- so the token reaches the prospect
            # as written. AFTER check_signoff deliberately, so "[Your Name]"
            # keeps that check's more specific remedy. Held; see
            # _hold_unrendered_placeholder.
            generated_copy_guard.check_placeholder(outbound.subject, outbound.body)
            # A sixth: copy signed with a name the SENDING MAILBOX
            # contradicts. Every brief on the live account commanded one
            # name and forbade any other, and renders hours apart on
            # identical input were signed three different ways -- M-86, a
            # prohibition in a brief is advisory. check_signoff cannot see
            # it: a well-formed first name is not a placeholder. `account`
            # is the mailbox resolved above, so this needs no lookup.
            # Held; see _hold_sender_mismatch.
            from app.services import sender_identity as _sender_identity  # noqa: PLC0415
            generated_copy_guard.check_sender_match(
                outbound.subject, outbound.body, account,
                pool=_sender_identity.mailbox_pool(
                    session, getattr(account, "user_id", None)))

        # ---- Part 1 Feature 5: the human review queue ---------------------
        # AFTER rendering, because three of the four triggers are facts about
        # the prospect right now and the fourth is about the copy that was
        # actually written. A held message is QUEUED, not lost: it sits in
        # AWAITING_REVIEW until a person approves it, and approving returns it
        # to SCHEDULED. Phone is excluded -- a live call is not a message a
        # reviewer can read and approve after the fact.
        if not is_phone:
            from app.services import send_review  # noqa: PLC0415

            # Email network: a lead whose attached saved first email was
            # deleted gets this step-1 email HELD for a person instead of
            # AI words sent silently in its place (review round LOW).
            if lead.source == "email_network" and not (is_whatsapp or is_linkedin):
                from app.services import email_network_messages  # noqa: PLC0415

                if email_network_messages.hold_if_opener_deleted(
                        session, lead, message, outbound.subject, outbound.body,
                        notifications_owner(session, strategy)):
                    message.status = MessageStatus.AWAITING_REVIEW
                    message.error = None
                    session.commit()
                    return "held_for_review"
            decision = send_review.gate(session, lead, message,
                                        outbound.subject, outbound.body, now=now)
            if decision["action"] == "hold":
                message.status = MessageStatus.AWAITING_REVIEW
                message.error = None
                session.commit()
                return "held_for_review"
            if decision["action"] == "cancel":
                message.status = MessageStatus.CANCELLED
                message.error = f"{send_review.REJECTED_ERROR_PREFIX}{decision['reason']}"
                session.commit()
                # Same rule as send_review.reject(): a rejected sequence step
                # advances the sequence (not counted as sent), so it is never
                # left stalled for the follow-up sweep to re-create.
                if message.origin is None:
                    send_review.advance_after_reject(session, message, now)
                return "rejected_in_review"
            # A reviewer may have EDITED the copy. Their words are what sends,
            # and they are persisted so the sent row matches what went out.
            if (decision["subject"], decision["body"]) != (outbound.subject, outbound.body):
                outbound.subject = decision["subject"]
                outbound.body = decision["body"]
                message.subject = decision["subject"]
                message.body = decision["body"]
                session.commit()

        # ---- The sending mailbox's signature, on EVERY email. A model-written
        # one already has it; an approved one may have been written for
        # another mailbox, and an owner's own words carry none.
        if account is not None:
            from app.services import mailbox_signature  # noqa: PLC0415

            rendered = outbound.metadata.get("html_body")
            outbound.body = mailbox_signature.sign(session, strategy, account, outbound.body)
            if outbound.body != message.body:
                message.body = outbound.body
                session.commit()
            if rendered:
                # The twin was built from the fresh render; an approved or
                # re-signed email must not carry other words in its HTML part.
                outbound.metadata.update(_html_twin(session, lead, message, outbound.body))

        # ---- F05: forbidden phrases, over the words that will ACTUALLY go
        # out -- after any reviewer edit, so an approved edit cannot bring a
        # banned phrase back. Raised, so the handler below releases whatever
        # the prepare step reserved (LinkedIn slot, call slot).
        from app.services import guardrails  # noqa: PLC0415

        banned = guardrails.send_copy_block(session, strategy, outbound.subject, outbound.body)
        if banned:
            raise guardrails.ForbiddenPhraseBlocked(banned)
        # Email network (review M5): the words that will actually go out to a
        # person from the user's own contacts -- written, saved or edited by
        # a reviewer -- may not claim a meeting, a call or a conversation the
        # email history does not show. Same handling as a forbidden phrase.
        if lead.source == "email_network" and not (is_whatsapp or is_linkedin or is_phone):
            from app.services import email_network_messages  # noqa: PLC0415

            overclaim = email_network_messages.send_time_wording_problems(
                session, lead, notifications_owner(session, strategy),
                outbound.subject, outbound.body, now=now)
            if overclaim:
                raise guardrails.ForbiddenPhraseBlocked(
                    ["relationship claim not supported by your email history"])

        if account is not None:     # an email: nothing below may change its words
            _arm_unsubscribe_check(session, strategy, lead, message, account, outbound)

        if channel is None:
            if is_linkedin:
                channel = _get_linkedin_channel(session, strategy)
            elif is_phone:
                channel = _get_phone_channel(session, strategy)
            else:
                channel = (_get_whatsapp_channel(session) if is_whatsapp
                           else _get_channel(session, account))
        # GDPR (docs/features/gdpr-erasure.md): a lead or account erasure that
        # ran after the claim cancels (or deletes) this row. Re-assert the
        # claim the same way it was taken -- a conditional UPDATE -- and fail
        # closed if it no longer holds.
        from app.services import account_erasure  # noqa: PLC0415

        if not account_erasure.confirm_send_claim(session, message.id):
            raise account_erasure.SendClaimLost(str(message.id))
        handed_over = True
        result = channel.send(outbound)
    except Exception as exc:
        from app.services import account_erasure  # noqa: PLC0415

        if isinstance(exc, SQLAlchemyError):
            _give_up_transaction(session)   # nothing below can read or write until then
            message = session.get(Message, message_id)
            lead, strategy = session.get(Lead, lead_id), session.get(Strategy, strategy_id)
        if isinstance(exc, account_erasure.SendClaimLost):
            # Nothing was transmitted. The row is no longer ours: never write
            # status or content to it. If the prospect was erased while this
            # task rendered, scrub again what the render re-persisted.
            lead_id = message.lead_id      # read before the rollback expires it
            session.rollback()
            if is_phone:
                from app.services import notifications, phone_calls  # noqa: PLC0415

                try:
                    phone_calls.release_call_slot(
                        notifications.owner_of_strategy(session, strategy), now=now)
                except Exception:  # noqa: BLE001 -- the account may be gone
                    logger.warning("call slot not released for message %s", message_id)
            if account_erasure.lead_is_erased(session, lead_id):
                account_erasure.erase_lead_correspondence(session, lead_id)
                session.commit()
                logger.info("message %s not sent: the lead was erased mid-send", message_id)
                return "cancelled_lead_erased"
            logger.info("message %s not sent: claim lost before transmit", message_id)
            return "lost_claim_race"
        if is_phone:
            # The call was never placed: mark it failed and give the daily
            # call slot back.
            _phone_send_failed(session, strategy, message,
                               f"{type(exc).__name__}: {exc}", now)
        from app.services.generated_copy_guard import (  # noqa: PLC0415
            ATTACHMENT_ERROR_PREFIX,
            ATTACHMENT_RETRY,
            RESEARCH_ERROR_PREFIX,
            RESEARCH_RETRY,
            GeneratedCopyClaimsAttachment,
            GeneratedCopyClaimsResearch,
            GeneratedCopyNotAnEmail,
        )

        if stored is not None and type(exc).__module__ == GeneratedCopyNotAnEmail.__module__:
            message.body = None   # text the guards refuse is written afresh next time

        if isinstance(exc, GeneratedCopyClaimsAttachment):
            # HELD, not failed. The brief is the root cause and a brief edit
            # (PATCH /sequences/{id}/steps/{step_no}) makes the next render
            # clean, so failing this would discard a lead one edit rescues.
            # Pushed out a day rather than retried on the next sweep: the
            # same brief over the same data renders the same claim, so an
            # immediate retry only spends model budget.
            # Release the claim. The send path sets SENDING before rendering,
            # so a hold that only moves scheduled_at leaves the row stranded
            # in SENDING and it is never dispatched again -- worse than
            # failing it. Caught by
            # tests/test_generated_copy_guard.py::test_it_is_held_and_retryable_not_failed.
            message.status = MessageStatus.SCHEDULED
            message.scheduled_at = now + ATTACHMENT_RETRY
            message.error = (
                f"{ATTACHMENT_ERROR_PREFIX}the copy says a file is attached and this "
                f"email cannot carry one ({', '.join(exc.claims)}). Edit the step "
                "brief so it offers the file on reply instead."
            )[:2000]
            _audit(session, strategy, lead, message, "held_copy_claims_attachment",
                   extra={"claims": exc.claims[:20]})
            session.commit()
            return "held_copy_claims_attachment"

        if isinstance(exc, GeneratedCopyClaimsResearch):
            # HELD, not failed, for the same reasons as the attachment claim
            # above: the brief is the root cause, a brief edit makes the next
            # render clean, and failing it would discard a lead one edit
            # rescues. Status back to SCHEDULED for the same reason too --
            # send_message_impl sets SENDING before rendering, so moving only
            # scheduled_at strands the row in SENDING and it is never
            # dispatched again.
            message.status = MessageStatus.SCHEDULED
            message.scheduled_at = now + RESEARCH_RETRY
            message.error = (
                f"{RESEARCH_ERROR_PREFIX}the copy says we already ran or hold work on "
                f"this prospect and nothing here produces it ({', '.join(exc.claims)}). "
                "Edit the step brief so it offers the audit on reply instead."
            )[:2000]
            _audit(session, strategy, lead, message, "held_copy_claims_research",
                   extra={"claims": exc.claims[:20]})
            session.commit()
            return "held_copy_claims_research"

        held = (_hold_unsubscribe_check(session, strategy, lead, message, exc, now)
                or _hold_signoff_placeholder(session, strategy, lead, message, exc, now))
        if held is not None:
            return held

        held = _hold_unrendered_placeholder(session, strategy, lead, message, exc, now)
        if held is not None:
            return held

        held = _hold_sender_mismatch(session, strategy, lead, message, exc, now)
        if held is not None:
            return held

        # Only the model-written email path raises this, so the phone branch
        # above cannot reach it and never writes status/error twice.
        if isinstance(exc, GeneratedCopyNotAnEmail):
            # Never retried: the same brief over the same data renders the same
            # refusal. The owner fixes the brief (or the data), not the copy.
            message.status = MessageStatus.FAILED
            message.error = (
                "generated copy is not an email (operator note or refusal): "
                f"{', '.join(exc.markers)}"
            )[:2000]
            _audit(session, strategy, lead, message, "blocked_copy_not_an_email",
                   extra={"markers": exc.markers[:20]})
            session.commit()
            return "blocked_copy_not_an_email"
        # Import from the canonical module, not from the adapter. whatsapp.py
        # used to declare its own ComplianceError and this caught THAT class;
        # now there is only one, which also means this branch would catch a
        # compliance block raised on the EMAIL render path, so the resulting
        # status has to depend on the channel: NEEDS_TEMPLATE is a WhatsApp
        # state and would be nonsense on an email row.
        from app.services.guardrails import ForbiddenPhraseBlocked  # noqa: PLC0415

        if isinstance(exc, ForbiddenPhraseBlocked):
            # Never retried: the same words would be refused again. Surfaced
            # on the message for the owner to fix the copy or the library.
            message.status = MessageStatus.FAILED
            message.error = f"forbidden phrase: {', '.join(exc.phrases)}"[:2000]
            _audit(session, strategy, lead, message, "blocked_forbidden_phrase",
                   extra={"forbidden_phrases": exc.phrases[:20]})
            session.commit()
            return "blocked_forbidden_phrase"
        from app.core.exceptions import ComplianceError
        if isinstance(exc, ComplianceError):
            # A compliance guard fired (suppression/opt-in/window/template).
            # Never retried — surfaced for attention.
            message.status = (MessageStatus.NEEDS_TEMPLATE if is_whatsapp
                              else MessageStatus.FAILED)
            message.error = f"ComplianceError: {exc}"
            session.commit()
            return "blocked_compliance"
        failure = exc
        if _settled(session, lambda: _after_exception(
                session, message_id, failure, now, handed_over=handed_over,
                fit=lambda moment: engine.next_window_slot(moment, tz, rules.window))):
            return "failed_permanent"
        raise

    if not result.ok:
        if is_phone:
            _phone_send_failed(session, strategy, message, result.error or "call failed", now)
        return _settled(session, lambda: _record_failed(
            session, message_id, result, account, now,
            fit=lambda moment: engine.next_window_slot(moment, tz, rules.window)))

    # It is with the recipient now. A database that drops here must not leave
    # the row saying "sending": written again on a fresh connection.
    _settled(session, lambda: _record_sent(
        session, message_id, result, now, outcome_source=outcome_source,
        email_verdict_tag=email_verdict_tag))

    # F04: an answer to a reply is not a sequence step -- the stopped
    # sequence is neither advanced nor completed by it. Nor is a "not now"
    # re-engagement touch (Part 1 Feature 7).
    if not (is_reply_copilot or is_notnow_touch):
        _settled(session, lambda: _advance_sequence(session, message_id, now))
    return "sent"


def notifications_owner(session: Session, strategy: Strategy):
    """The account owning `strategy`, or None."""
    from app.services import notifications  # noqa: PLC0415

    return notifications.owner_of_strategy(session, strategy)


def _owner_or_raise(session: Session, strategy: Strategy):
    """The account owning `strategy`. Raises when it cannot be resolved, so a
    guard that needs it fails closed (the caller defers the send)."""
    from app.services import champion_tracker, notifications  # noqa: PLC0415

    owner = notifications.owner_of_strategy(session, strategy)
    if owner is None:
        raise champion_tracker.OwnerUnresolved(f"no owner for strategy {strategy.id}")
    return owner


def _audit(session: Session, strategy: Strategy, lead: Lead, message: Message,
           decision: str, extra: dict | None = None) -> None:
    """Add a compliance_audit_log row (committed by the caller). Never raises:
    an audit failure must not turn into a send that silently did not happen."""
    try:
        from app.services import compliance_audit, notifications  # noqa: PLC0415

        compliance_audit.record(session, lead=lead, message=message,
                                channel=message.channel.value, decision=decision,
                                user_id=notifications.owner_of_strategy(session, strategy),
                                extra=extra)
    except Exception:
        logger.exception("compliance audit for message %s failed", message.id)


def _html_twin(session: Session, lead: Lead, message: Message, body: str) -> dict:
    """Feature Group 3: an HTML twin of `body` carrying the open pixel, as
    OutboundMessage metadata -- empty when tracking is off or the lead is in
    the EU/EEA/UK. Built from the words that SEND: called again when they
    change after the render."""
    from app.services import open_tracking  # noqa: PLC0415

    if not open_tracking.tracking_enabled(session, lead):
        return {}
    # Feature A2: links in the HTML twin go through the click redirect when
    # click tracking is on (off by default -- link rewriting is a spam signal).
    click = ((lambda url: open_tracking.click_url(message.id, url))
             if open_tracking.click_tracking_enabled(session, lead) else None)
    return {"html_body": open_tracking.html_body(
        body, open_tracking.pixel_url(message.id), click_url=click)}


def _render_email_outbound(session: Session, strategy: Strategy, lead: Lead,
                           sequence: Sequence, message: Message,
                           now: datetime | None = None,
                           sender_account=None) -> OutboundMessage:
    # Tag the scheduling link with the owning tenant so the Calendly webhook
    # can resolve the booking back to THIS account instead of guessing by
    # email across every tenant. This is the only place a booking link reaches
    # a lead (the WhatsApp text path passes booking_url=None, and templates
    # carry no scheduling link), so tagging here covers all outbound links.
    from app.integrations.calendly import tag_booking_url  # noqa: PLC0415
    from app.services import notifications  # noqa: PLC0415

    from app.services import personalization_context  # noqa: PLC0415

    owner_id = notifications.owner_of_strategy(session, strategy)
    # Feature Group 2: refresh the lead's recent posts / company news if stale,
    # right before writing. Never raises -- a failed fetch means an email
    # without that hook, never a send that did not happen.
    personalization_context.ensure_fresh(session, lead, owner_id=owner_id)
    # F02 Signal Radar (flag, default off): re-derive the lead's dated signals
    # from what ensure_fresh just stored -- no fetch of its own -- and pick the
    # one citable signal to offer. Never raises; an empty pick changes nothing.
    from app.services import signal_radar  # noqa: PLC0415

    pick = signal_radar.prepare(session, lead, owner_id=owner_id, strategy=strategy, now=now)
    booking_url = tag_booking_url(sequence.booking_url, owner_id)
    used: dict = {}
    render_kwargs = {"why_now": pick.block} if pick.block else {}
    # The mailbox this email leaves from: its display name is the name in the
    # From header, so it is the name the copy is signed with. Named through a
    # context, not an argument, so render_message is called exactly as before.
    from app.services import sender_identity  # noqa: PLC0415

    with sender_identity.sending_from(sender_account):
        subject, body = render_message(session, strategy, lead,
                                       _step_of(session, message), booking_url,
                                       inputs_out=used, **render_kwargs)
    # Feature A1: every claim about the prospect must be backed by stored data.
    # BEFORE the compliance footer is appended, so the footer is never parsed
    # for claims and never altered.
    from app.services import claim_verification  # noqa: PLC0415

    decisions: list = []
    checked = claim_verification.enforce(session, strategy=strategy, lead=lead, message=message,
                                         channel="email",
                                         fields={"subject": subject, "body": body},
                                         decisions_out=decisions)
    subject, body = checked["subject"], checked["body"]
    # F02: a signal counts as cited ONLY through a verified claim on its own
    # stored source. None when nothing was offered (flag off included).
    citation = signal_radar.resolve_citation(pick, decisions)
    if citation is not None:
        used["signal_radar"] = citation
    # Signed by code, as the mailbox it leaves from, BEFORE the guards and the
    # review snapshot, so both see the signature the recipient gets.
    from app.services import mailbox_signature  # noqa: PLC0415

    body = mailbox_signature.sign(session, strategy, sender_account, body)
    with account_profile.footer_address(session, strategy):
        subject, body, headers, token = engine.build_compliant_email(lead, subject, body)
    message.subject = subject
    message.body = body
    message.unsubscribe_token = token
    message.personalization_json = used or None
    metadata = _html_twin(session, lead, message, body)
    return OutboundMessage(
        message_id=str(message.id),
        lead_id=str(lead.id),
        to_address=lead.email,
        subject=subject,
        body=body,
        headers=headers,
        thread_ref=_thread_ref_for_followup(session, message, headers),
        metadata=metadata,
    )


def _render_reply_copilot_outbound(session: Session, strategy: Strategy, lead: Lead,
                                   message: Message) -> OutboundMessage:
    """F04: the words a person approved (reply_copilot.approved_copy -- from
    the draft, so a retry never footers twice), re-checked by the claim engine
    and wrapped by build_compliant_email (unsubscribe footer, region notice,
    List-Unsubscribe + List-Unsubscribe-Post), in the prospect's reply
    thread. No model call, no open/click tracking."""
    from app.services import claim_verification, reply_copilot  # noqa: PLC0415

    subject, body, thread_ref = reply_copilot.approved_copy(session, message)
    checked = claim_verification.enforce(session, strategy=strategy, lead=lead,
                                         message=message, channel="email",
                                         fields={"subject": subject, "body": body})
    subject, body = checked["subject"], checked["body"]
    with account_profile.footer_address(session, strategy):
        subject, body, headers, token = engine.build_compliant_email(lead, subject, body)
    # gaps-sweep-2 #6: In-Reply-To / References from the prospect's reply, so
    # the answer threads in their client too (Gmail's threadId only threads it
    # in the sender's mailbox). The compliance headers above are kept as built.
    headers = {**headers, **reply_copilot.thread_headers(session, message)}
    message.subject = subject
    message.body = body
    message.unsubscribe_token = token
    return OutboundMessage(
        message_id=str(message.id),
        lead_id=str(lead.id),
        to_address=lead.email,
        subject=subject,
        body=body,
        headers=headers,
        thread_ref=thread_ref,
    )


def _render_saved_opener_outbound(session: Session, strategy: Strategy, lead: Lead,
                                  message: Message, opener: tuple[str, str]) -> OutboundMessage:
    """Email network: the first email the account owner wrote and SAVED for
    this person (email_network_messages.saved_opener). No model call. Like
    the Reply Copilot render: the claim engine checks the words, and
    build_compliant_email adds the unsubscribe link, the sender's postal
    address, the region notice and the one-click List-Unsubscribe headers. No
    open/click tracking on a personal first email."""
    from app.services import claim_verification  # noqa: PLC0415

    subject, body = opener
    checked = claim_verification.enforce(session, strategy=strategy, lead=lead,
                                         message=message, channel="email",
                                         fields={"subject": subject, "body": body})
    subject, body = checked["subject"], checked["body"]
    with account_profile.footer_address(session, strategy):
        subject, body, headers, token = engine.build_compliant_email(lead, subject, body)
    message.subject = subject
    message.body = body
    message.unsubscribe_token = token
    message.personalization_json = {"email_network_saved_opener": True}
    return OutboundMessage(
        message_id=str(message.id),
        lead_id=str(lead.id),
        to_address=lead.email,
        subject=subject,
        body=body,
        headers=headers,
        thread_ref=None,
    )


def _render_customer_email_outbound(session: Session, strategy: Strategy, lead: Lead,
                                    message: Message) -> OutboundMessage:
    """Local business mode, Part B: a win-back email to the business's own
    opted-in customer. The owner's copy as written ({first_name} and
    {business_name} filled) -- no model writes it and nothing is researched
    about the person (no posts, news or signals). The claim check still runs,
    then build_compliant_email adds the unsubscribe footer, the region notice
    and the RFC 8058 one-click headers, as for every email. No open or click
    tracking for consumers."""
    from app.services import claim_verification, local_business  # noqa: PLC0415

    subject, body = local_business.render_customer_email(
        session, strategy, lead, _step_of(session, message).template)
    checked = claim_verification.enforce(session, strategy=strategy, lead=lead,
                                         message=message, channel="email",
                                         fields={"subject": subject, "body": body})
    subject, body = checked["subject"], checked["body"]
    with account_profile.footer_address(session, strategy):
        subject, body, headers, token = engine.build_compliant_email(lead, subject, body)
    message.subject = subject
    message.body = body
    message.unsubscribe_token = token
    message.personalization_json = {"winback": True, "model_written": False}
    return OutboundMessage(
        message_id=str(message.id),
        lead_id=str(lead.id),
        to_address=lead.email,
        subject=subject,
        body=body,
        headers=headers,
        thread_ref=_thread_ref_for_followup(session, message, headers),
    )


def _render_whatsapp_outbound(session: Session, strategy: Strategy, lead: Lead,
                              message: Message, now: datetime) -> OutboundMessage:
    """Build the WhatsApp OutboundMessage: template variables filled via
    the same personalization path as email, rendered preview persisted on
    the row BEFORE transmit."""
    from app.services import claim_verification  # noqa: PLC0415

    if message.whatsapp_kind is WhatsAppStepKind.TEXT:
        # Reply-handling step inside an open window: the step brief is
        # rendered by the same email personalizer minus subject.
        _, body = render_message(session, strategy, lead,
                                 _step_of(session, message), None)
        body = claim_verification.enforce(session, strategy=strategy, lead=lead,
                                          message=message, channel="whatsapp",
                                          fields={"body": body})["body"]
        message.body = body
        return OutboundMessage(
            message_id=str(message.id),
            lead_id=str(lead.id),
            to_address=lead.phone,
            body=body,
            metadata={"kind": "text"},
        )

    tmpl = session.get(WhatsAppTemplate, message.whatsapp_template_id)
    step = _step_of(session, message)
    from app.services import local_business  # noqa: PLC0415

    if local_business.is_customer(lead):
        # Local business mode, Part B: a customer's template variables are
        # deterministic name fields only -- never model-written.
        values = local_business.customer_whatsapp_values(
            lead, getattr(step, "variable_mapping_json", None),
            tmpl.variable_descriptions_json or {})
    else:
        values = render_whatsapp_variables(
            session, strategy, lead,
            template_body=tmpl.body or "",
            variable_descriptions=tmpl.variable_descriptions_json or {},
            variable_mapping=getattr(step, "variable_mapping_json", None),
        )
    # Feature A1: the template is Meta-approved and fixed; only the variables
    # are model-written, so they are what gets checked. An unsupported claim in
    # a slot is replaced with a neutral value rather than leaving it empty.
    if values:
        checked = claim_verification.enforce(
            session, strategy=strategy, lead=lead, message=message, channel="whatsapp",
            fields={f"variable:{n}": v for n, v in values.items()})
        values = {n: checked[f"variable:{n}"] for n in values}
    message.body = preview_whatsapp_body(tmpl.body or "", values)
    components = []
    if values:
        components = [{
            "type": "body",
            # TODO: verify against current WhatsApp Cloud API docs
            # (parameters array: [{"type": "text", "text": ...}, ...]
            # ordered by variable number)
            "parameters": [
                {"type": "text", "text": values[n]}
                for n in sorted(values, key=lambda x: int(x))
            ],
        }]
    return OutboundMessage(
        message_id=str(message.id),
        lead_id=str(lead.id),
        to_address=lead.phone,
        body=message.body,
        metadata={
            "kind": "template",
            "template_name": tmpl.name,
            "language": tmpl.language,
            "components": components,
        },
    )


def _step_of(session: Session, message: Message):
    from app.db.models import SequenceStep
    step = session.execute(
        select(SequenceStep).where(SequenceStep.sequence_id == message.sequence_id,
                                   SequenceStep.step_no == message.step_no)
    ).scalar_one_or_none()
    if step is not None:
        return step
    # Step edited/removed after scheduling: fall back to the snapshot.
    return SequenceStep(sequence_id=message.sequence_id, step_no=message.step_no,
                        template=message.template, variant=message.variant, delay_days=0)


# --------------------------------------------------------------------------
# Feature Group 5 — LinkedIn
# --------------------------------------------------------------------------


def _get_linkedin_channel(session: Session, strategy: Strategy) -> OutreachChannel:
    """Tests monkeypatch THIS function (like _get_channel for Gmail).

    L0 (evals/vectorae, 2026-11-02): the channel queues a task for the
    strategy's owner; it never transmits anything on LinkedIn."""
    from app.db.models import User  # noqa: PLC0415
    from app.integrations.linkedin_channel import LinkedInChannel  # noqa: PLC0415
    from app.services import notifications  # noqa: PLC0415

    owner = notifications.owner_of_strategy(session, strategy)
    return LinkedInChannel(session=session, owner=session.get(User, owner) if owner else None)


def _prepare_linkedin(session: Session, strategy: Strategy, lead: Lead,
                      message: Message, now: datetime, tz: str):
    """Everything a LinkedIn step decides before it may claim the message.

    Returns (None, action), or a status string when the step ends here:
      failed_no_linkedin_profile       the lead has no public profile link
      skipped_linkedin_not_connected   a message step while the user has not
                                       reported the connection as accepted
                                       (the sequence continues)
      deferred_cap                     the user already has a full day's worth
                                       of LinkedIn tasks waiting; queued again
                                       tomorrow, never dropped
    """
    from app.services import linkedin_profile, linkedin_tasks, notifications  # noqa: PLC0415
    from app.services import linkedin_outreach as li  # noqa: PLC0415

    if linkedin_profile.public_profile_url(lead.linkedin_url) is None:
        message.status = MessageStatus.FAILED
        message.error = "the lead has no LinkedIn profile link"
        session.commit()
        return "failed_no_linkedin_profile"
    action = li.resolve_action(_step_of(session, message).linkedin_action, lead)
    if action == li.WAIT:
        engine.skip_message(session, message, reason="skipped_linkedin_not_connected", now=now)
        return "skipped_linkedin_not_connected"
    owner = notifications.owner_of_strategy(session, strategy)
    cap_class = "connection_note" if action == "connect" else "message"
    if linkedin_tasks.waiting_count(session, owner, cap_class) >= linkedin_tasks._cap(
            session, cap_class):
        tomorrow = now.astimezone(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        message.scheduled_at = engine.next_window_slot(tomorrow, tz)
        message.error = f"{send_holds.DAILY_CAP_PREFIX}a full day of LinkedIn tasks is waiting"
        session.commit()
        return "deferred_cap"
    return None, action


def _render_linkedin_outbound(session: Session, strategy: Strategy, lead: Lead,
                              message: Message, action: str) -> OutboundMessage:
    from app.services import claim_verification, linkedin_outreach  # noqa: PLC0415

    rendered = linkedin_outreach.render(session, strategy, lead,
                                        _step_of(session, message), action)
    # Feature A1. A LinkedIn subject (InMail) is short-form like an email's.
    fields = {"body": rendered["text"]}
    if rendered.get("subject"):
        fields["subject"] = rendered["subject"]
    checked = claim_verification.enforce(session, strategy=strategy, lead=lead, message=message,
                                         channel="linkedin", fields=fields)
    rendered = {**rendered, "text": checked["body"], "subject": checked.get("subject")}
    message.body = rendered["text"]
    message.subject = rendered.get("subject")
    return OutboundMessage(
        message_id=str(message.id),
        lead_id=str(lead.id),
        to_address=lead.linkedin_url,
        body=rendered["text"],
        subject=rendered.get("subject"),
        metadata={"action": action},
    )


# --------------------------------------------------------------------------
# Feature Group 6 — AI phone calls
# --------------------------------------------------------------------------


def _get_phone_channel(session: Session, strategy: Strategy) -> OutreachChannel:
    """Tests monkeypatch THIS function."""
    from app.integrations import voice_providers  # noqa: PLC0415
    from app.integrations.phone_channel import PhoneChannel  # noqa: PLC0415
    from app.services import notifications  # noqa: PLC0415

    vapi, eleven = voice_providers.get_clients(
        session, notifications.owner_of_strategy(session, strategy))
    return PhoneChannel(session=session, vapi=vapi, eleven=eleven)


def _prepare_phone(session: Session, strategy: Strategy, lead: Lead, message: Message,
                   now: datetime, tz: str) -> str | None:
    """The phone channel's gates. None = proceed (a call slot is reserved);
    a status string = the send ends here:
      failed_calling_disabled         the admin has not enabled AI calling
      failed_bad_number               the number cannot be dialled
      skipped_no_call_consent         no recorded consent (sequence continues)
      failed_calling_not_configured   no Vapi / ElevenLabs credentials
      deferred_cap                    the owner's daily call limit is reached
    See app/services/phone_calls.py for why consent is required.
    """
    from app.integrations import voice_providers  # noqa: PLC0415
    from app.services import notifications, phone_calls, system_settings  # noqa: PLC0415

    def _fail(code: str, reason: str) -> str:
        message.status = MessageStatus.FAILED
        message.error = reason
        session.commit()
        return code

    if not system_settings.get(session, "phone_calling_enabled"):
        return _fail("failed_calling_disabled", "AI calling is disabled (Admin > System Settings)")
    # Voice twin guard 3: an AI call of this account claimed to be human, so
    # every AI call waits until a person has read the transcript and resumed
    # them. Deferred, never dropped (like a plan hold).
    from app.services import voice_twin  # noqa: PLC0415

    if voice_twin.calls_paused(session, notifications.owner_of_strategy(session, strategy)):
        tomorrow = now.astimezone(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        message.scheduled_at = engine.next_window_slot(tomorrow, tz)
        message.error = "AI calls paused after a disclosure incident (Settings > Voice)"
        session.commit()
        return "deferred_ai_calls_paused"
    if not phone_calls.e164(lead.phone):
        return _fail("failed_bad_number", "the lead's phone number cannot be dialled")
    if not phone_calls.consent_ok(session, lead):
        engine.skip_message(session, message, reason="skipped_no_call_consent", now=now)
        return "skipped_no_call_consent"
    owner = notifications.owner_of_strategy(session, strategy)
    vapi, eleven = voice_providers.get_clients(session, owner)
    if vapi is None and not (eleven is not None and eleven.can_call):
        return _fail("failed_calling_not_configured",
                     "no AI voice provider configured (Admin > Integrations > Vapi / ElevenLabs)")
    if not phone_calls.reserve_call_slot(session, owner, now=now):
        tomorrow = now.astimezone(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        message.scheduled_at = engine.next_window_slot(tomorrow, tz)
        message.error = f"{send_holds.DAILY_CAP_PREFIX}calls for today are used up"
        session.commit()
        return "deferred_cap"
    return None


def _render_phone_outbound(session: Session, strategy: Strategy, lead: Lead,
                           message: Message) -> OutboundMessage:
    from app.services import notifications, phone_calls  # noqa: PLC0415  (phone_calls: prepare_call)

    owner = notifications.owner_of_strategy(session, strategy)
    call, meta = phone_calls.prepare_call(session, strategy, lead,
                                          _step_of(session, message).template,
                                          owner_id=owner, message=message)
    # Feature A1: the call script is spoken verbatim, so its claims are checked
    # like an email's (talking points with an unsupported claim are dropped,
    # the system prompt rebuilt, the disclosure re-forced). One function, in
    # app/services/call_gate.py, shared with the automatic dialler so both
    # speak a script checked the same way.
    from app.services import call_gate  # noqa: PLC0415

    meta = call_gate.verify_script(session, strategy, lead, call, meta, message)
    message.body = call.script_json["first_message"]
    message.subject = None
    return OutboundMessage(message_id=str(message.id), lead_id=str(lead.id),
                           to_address=call.to_number, body=message.body, metadata=meta)


def _phone_send_failed(session: Session, strategy: Strategy, message: Message,
                       error: str, now: datetime) -> None:
    from app.services import notifications, phone_calls  # noqa: PLC0415

    phone_calls.mark_send_failed(session, phone_calls.call_for_message(session, message),
                                 error, notifications.owner_of_strategy(session, strategy), now)


def _thread_ref_for_followup(session: Session, message: Message,
                             headers: dict | None = None) -> str | None:
    """Gmail threadId of the previous email in this sequence, and -- into
    `headers` -- In-Reply-To / References to that email's own Message-ID
    (migration 0096). Gmail threads on threadId AND those headers (and a
    matching Subject); other clients thread on the headers alone. A previous
    email sent before 0096 has no stored Message-ID: threadId only, as before.

    GAP-OUT-23: the previous email is found by EITHER id. `thread_ref` is a
    GMAIL threadId -- `SmtpChannel.send` returns none and Microsoft Graph
    answers /me/sendMail with 202 and no body -- so a thread_ref-only filter
    could not see a send from a custom SMTP mailbox, the FIRST-CHOICE sender
    (M-70). Two things followed, both live: every step-2+ email from such a
    mailbox went out with no In-Reply-To and no References, because this
    returned None two lines before reply_headers() was ever reached; and on a
    sequence that changed mailbox mid-cadence the newest invisible step was
    skipped, so step 3 threaded to step 1 and the prospect saw a reply to the
    wrong message. The Message-ID was already being stored (`:= result
    .rfc_message_id` on the send path) and route_inbound_impl already matches
    an inbound References against it -- only this predicate was wrong."""
    if message.step_no <= 1:
        return None
    prev = session.execute(
        select(Message).where(Message.sequence_id == message.sequence_id,
                              Message.lead_id == message.lead_id,
                              Message.step_no < message.step_no,
                              # Only an email: a LinkedIn chat id or a WhatsApp
                              # number is not a Gmail threadId.
                              Message.channel == ChannelType.EMAIL,
                              or_(Message.thread_ref.isnot(None),
                                  Message.rfc_message_id.isnot(None)))
        .order_by(Message.step_no.desc())
    ).scalars().first()
    if prev is None:
        return None
    if headers is not None:
        from app.services import email_threading  # noqa: PLC0415

        headers.update(email_threading.reply_headers(prev.rfc_message_id,
                                                     prev.rfc_references))
    return prev.thread_ref


# --------------------------------------------------------------------------
# Reply polling + routing (chunk 4)
# --------------------------------------------------------------------------


#: What the router answers for mail it handled before. A poll reads some mail
#: twice on purpose (it never moves its cursor past anything unread), so this is
#: normal and changes nothing.
ALREADY_ROUTED = "already_routed"
#: Gmail can index a message a little after it arrived.
GMAIL_POLL_OVERLAP = timedelta(minutes=10)
#: At most this long for one Gmail mailbox in one poll. One that needs longer
#: keeps its old `last_poll_at` and so stays first in line: without a limit it
#: would use up the whole task every time and no other mailbox would be read.
GMAIL_POLL_SECONDS = 90


def poll_account_replies_impl(session: Session, account: GmailAccount,
                              channel: OutreachChannel | None = None,
                              now: datetime | None = None) -> int:
    """Read one Gmail mailbox and route what it holds, one message at a time.

    `last_poll_at` moves only when everything was read and routed. After a poll
    that failed half-way the next one covers the same window again, and the
    router recognises what it has handled. A mailbox that cannot be read tells
    its owner; it is not switched off."""
    import time  # noqa: PLC0415

    from celery.exceptions import SoftTimeLimitExceeded  # noqa: PLC0415

    from app.integrations.gmail import UnreadMessage  # noqa: PLC0415
    from app.services import mailbox_unreadable  # noqa: PLC0415

    now = now or _now()
    account_id = account.id
    since = (account.last_poll_at - GMAIL_POLL_OVERLAP if account.last_poll_at
             else now - timedelta(days=2))
    handled = 0
    complete = True
    deadline = time.monotonic() + GMAIL_POLL_SECONDS
    try:
        channel = channel or _get_channel(session, account)
        for msg in getattr(channel, "iter_replies", channel.fetch_replies)(since=since):
            if time.monotonic() > deadline:
                logger.warning("gmail mailbox not read to its end account=%s handled=%s; "
                               "the next poll goes on", account_id, handled)
                complete = False
                break
            if isinstance(msg, UnreadMessage):
                # Gmail would not hand this one over; the others are still read.
                error_type = msg.error_type
            else:
                try:
                    if route_inbound_impl(session, msg, account) != ALREADY_ROUTED:
                        handled += 1
                    continue
                except SoftTimeLimitExceeded:
                    raise
                except Exception as exc:  # noqa: BLE001 -- one message, not the mailbox
                    session.rollback()
                    error_type = type(exc).__name__
            logger.error("gmail message could not be handled account=%s error=%s",
                         account_id, error_type)
            if not mailbox_unreadable.give_up("gmail", account,
                                              msg.provider_message_id):
                complete = False
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:  # noqa: BLE001 -- the mailbox itself
        session.rollback()
        reason = (mailbox_unreadable.GMAIL_REFUSED if mailbox_unreadable.refused_sign_in(exc)
                  else mailbox_unreadable.GMAIL_UNAVAILABLE)
        logger.warning("gmail mailbox could not be read account=%s reason=%s error=%s",
                       account_id, reason, type(exc).__name__)
        mailbox_unreadable.failed("gmail", account, reason)
        return handled
    if complete:
        account.last_poll_at = now
    session.commit()
    mailbox_unreadable.recovered("gmail", account_id)
    return handled


def _notify_new_reply(session: Session, lead: Lead, classification: str | None = None,
                      channel: str = "email") -> None:
    """Push "new reply" to the lead's owner. Shared by the email, WhatsApp and
    LinkedIn inbound routers so all resolve the recipient the same way."""
    from app.services import notifications  # noqa: PLC0415

    owner = notifications.owner_of_lead(session, lead)
    if owner is None:
        logger.warning("lead %s has no resolvable owner - no reply notification",
                       lead.id)
        return
    notifications.dispatch(
        notifications.notify_new_reply(owner, lead.id, company=lead.company)
    )
    # Feature Group 4: outbound webhooks for every reply; Slack only for an
    # interested one (the spec's "interested reply received"). push=False on
    # both -- the M7 push above already told the phone.
    from app.services import event_bus  # noqa: PLC0415
    from app.workers import notification_tasks  # noqa: PLC0415

    who = lead.full_name or lead.email or "A lead"
    payload = {"lead": event_bus.lead_payload(lead), "channel": channel,
               "classification": classification}
    link = f"/leads/detail?id={lead.id}"
    notification_tasks.enqueue_event(
        owner, "reply_received", push=False, slack=False, title="A lead replied",
        body=f"{who} replied on {channel} ({classification or 'unclassified'}).",
        deep_link=link, data={"leadId": str(lead.id)}, webhook_payload=payload)
    if classification == "interested":
        notification_tasks.enqueue_event(
            owner, "reply_interested", push=False, title="Interested reply",
            body=f"{who}{f' ({lead.company})' if lead.company else ''} replied with "
                 f"interest on {channel}.",
            deep_link=link, data={"leadId": str(lead.id)}, webhook_payload=payload)


def _score_authenticity(session: Session, reply: InboundReply, lead: Lead,
                        classification: str, channel: ChannelType) -> None:
    """Feature A3 for the chat channels: score against the most recent send
    on the same channel (a reply seconds after it is almost always a machine).
    Never raises -- scoring is advisory, routing is not."""
    from app.services import reply_authenticity  # noqa: PLC0415

    try:
        sent_at = session.execute(
            select(Message.sent_at)
            .where(Message.lead_id == lead.id, Message.channel == channel,
                   Message.sent_at.isnot(None))
            .order_by(Message.sent_at.desc()).limit(1)
        ).scalar_one_or_none()
    except Exception:  # noqa: BLE001
        sent_at = None
    reply_authenticity.safe_apply(session, reply, classification=classification,
                                  sent_at=sent_at)


def route_inbound_impl(session: Session, inbound, account: GmailAccount) -> str:
    """Match an inbound message to a lead and apply the routing rules.
    Never auto-replies to humans.

    P0-5b: the classifier calls are metered to the account whose inbox
    received the message -- counted, never capped (STOP / bounce / unsubscribe
    handling must not be starved by the daily AI limit)."""
    from app.services import usage_meter  # noqa: PLC0415

    with usage_meter.user_scope(session, getattr(account, "user_id", None),
                                "reply_handling"):
        return _route_inbound(session, inbound, account)


def _storable(value: str | None, limit: int | None = None) -> str | None:
    """Text PostgreSQL accepts: no NUL, no half character, not too long. One
    mail it refuses would otherwise fail on every poll."""
    if value is None:
        return None
    text = str(value).replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    return text[:limit]


def _already_routed(session: Session, account, inbound, body: str) -> bool:
    """Whether this very mail is stored: same mailbox, same Message-ID (or same
    arrival time when it has none), same sender, same subject, same words.

    Everything is compared, because the cost is lopsided: a repeat handled twice
    is a duplicate row, a "stop" taken for a repeat is a person written to again."""
    rfc_id = getattr(inbound, "rfc_message_id", None)
    if not rfc_id and inbound.received_at is None:
        return False
    same_mail = ((InboundReply.rfc_message_id == rfc_id,) if rfc_id else
                 (InboundReply.rfc_message_id.is_(None),
                  InboundReply.received_at == inbound.received_at))
    return any(
        (row.subject or "") == (_storable(inbound.subject, 500) or "") and row.body == body
        for row in session.execute(
            select(InboundReply.subject, InboundReply.body)
            .where(*same_mail, InboundReply.account_ref == str(account.id),
                   InboundReply.channel == "email",
                   InboundReply.from_address == _storable(inbound.from_address, 320))))


def _route_inbound(session: Session, inbound, account: GmailAccount) -> str:
    from app.services import delivery_status  # noqa: PLC0415

    body = _storable(inbound.body) or ""
    if _already_routed(session, account, inbound, body):
        return ALREADY_ROUTED
    raw = inbound.raw if isinstance(getattr(inbound, "raw", None), dict) else {}
    notice = raw.get("bounce") or {}

    # Every lookup below is scoped to the leads owned by the user whose Gmail
    # account received this message. Both used to be global: an inbound reply
    # was matched to the FIRST lead anywhere in the database with that address
    # (`select(Lead).where(Lead.email == ...)`, no tenancy filter). If two
    # customers prospected the same person - routine in B2B - a reply landing
    # in one account's inbox flipped the other customer's lead to REPLIED,
    # stopped their sequences, wrote a REPLIED outcome into their learning
    # loop, and on an "unsubscribe_request" suppressed their lead. This is the
    # same cross-tenant matching class Phase A fixed in whatsapp_optin.py.
    owned_lead_ids = (
        select(Lead.id)
        .join(Strategy, Strategy.id == Lead.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == account.user_id)
    )

    matched_message: Message | None = None
    returned_id = notice.get("original_message_id")
    if returned_id:
        # A notice returns the exact email it is about; a thread only says which
        # conversation, and its newest step need not be the one that bounced.
        matched_message = session.execute(
            select(Message).where(Message.rfc_message_id == returned_id,
                                  Message.lead_id.in_(owned_lead_ids))
        ).scalars().first()
    returned_ours = matched_message is not None
    if matched_message is None and inbound.thread_ref:
        matched_message = session.execute(
            select(Message)
            .where(Message.thread_ref == inbound.thread_ref,
                   Message.lead_id.in_(owned_lead_ids))
            .order_by(Message.step_no.desc())
        ).scalars().first()
    if matched_message is None:
        # GAP-OUT-19: a custom SMTP mailbox has no provider thread id, so the
        # conversation is identified the way RFC 5322 does -- the reply's
        # References / In-Reply-To naming a Message-ID we recorded when we
        # sent (`SendResult.rfc_message_id`). Same ownership scope: another
        # tenant's send can never be matched. It is reached for Gmail too,
        # but only when its threadId matched NO row of ours -- i.e. where the
        # old code gave up and fell back to the sender's address -- so a
        # Gmail reply that already matched by thread is unaffected, and one
        # that did not can now be matched more precisely than by address.
        from app.services import email_threading  # noqa: PLC0415

        referenced = email_threading.message_ids(inbound.rfc_references)
        if referenced:
            matched_message = session.execute(
                select(Message)
                .where(Message.rfc_message_id.in_(referenced),
                       Message.lead_id.in_(owned_lead_ids))
                .order_by(Message.step_no.desc())
            ).scalars().first()

    lead: Lead | None = None
    if matched_message is not None:
        lead = session.get(Lead, matched_message.lead_id)
    elif inbound.from_address:
        addr = inbound.from_address.strip()
        lead = session.execute(
            select(Lead).where(Lead.email == addr.lower(),
                               Lead.id.in_(owned_lead_ids))
        ).scalars().first() or session.execute(
            select(Lead).where(Lead.email == inbound.from_address,
                               Lead.id.in_(owned_lead_ids))
        ).scalars().first()

    if lead is None:
        # GAP-OUT-19: a bounce notice comes FROM a mail daemon, so neither
        # branch above can match it. Who it is ABOUT is in the notice's own
        # delivery-status part, parsed by delivery_status into raw["bounce"].
        # Only an address the notice itself NAMES is looked up, and only among
        # this owner's leads (R-C4) -- nothing is guessed.
        bounced_for = notice.get("recipient")
        if bounced_for:
            lead = session.execute(
                select(Lead).where(Lead.email == str(bounced_for).strip().lower(),
                                   Lead.id.in_(owned_lead_ids))
            ).scalars().first()

    classification = classify_reply(inbound.from_address, inbound.subject, body,
                                    session=session, bounce=notice or None)
    if (classification == delivery_status.BOUNCE and lead is not None
            and returned_id and not returned_ours and notice.get("recipients")
            and (lead.email or "").strip().lower() not in notice["recipients"]):
        # The owner answered by hand in this thread and copied somebody else:
        # another email, to another address, bounced. Not this lead's.
        classification = delivery_status.AUTOMATED

    reply_row = InboundReply(
        lead_id=lead.id if lead else None,
        message_id=matched_message.id if matched_message else None,
        account_ref=str(account.id),
        channel="email",
        thread_ref=_storable(inbound.thread_ref, 128),
        from_address=_storable(inbound.from_address, 320),
        subject=_storable(inbound.subject, 500),
        body=body,
        classification=classification,
        received_at=inbound.received_at,
        # gaps-sweep-2 #6: what an answer needs for In-Reply-To / References.
        rfc_message_id=getattr(inbound, "rfc_message_id", None),
        rfc_references=getattr(inbound, "rfc_references", None),
    )
    # Feature A3: scored in the same commit the reply is stored in, so the
    # inbox never shows a reply without its authenticity. Never raises.
    from app.services import reply_authenticity  # noqa: PLC0415

    reply_authenticity.safe_apply(
        session, reply_row, classification=classification,
        headers=reply_authenticity.headers_from_raw(getattr(inbound, "raw", None)),
        sent_at=matched_message.sent_at if matched_message else None)
    session.add(reply_row)
    # Flushed, not committed: the row becomes permanent in the SAME commit as
    # the first action below. Stored on its own, a crash in between would make
    # the next poll take a stop request nobody applied for one already handled.
    session.flush()
    outcome = _apply_inbound(session, inbound, lead, matched_message, classification, notice)
    session.commit()

    # Feature 2: classify what the HUMAN should do next. Dispatched AFTER the
    # commit so the task can never look up a row that is not there yet, and
    # after the routing so a slow model call cannot delay the hard stop /
    # suppression. enqueue() never raises.
    from app.workers import reply_tasks  # noqa: PLC0415

    reply_tasks.enqueue(reply_row.id)
    return outcome


def _apply_inbound(session: Session, inbound, lead: Lead | None,
                   matched_message: Message | None, classification: str, notice: dict) -> str:
    """What a stored reply changes. Its first commit also stores the reply."""
    if lead is None:
        return f"unmatched_{classification}"
    # Feature Group 9: a machine's "reply" is stored (above) but is not a
    # reply -- the sequence neither stops nor advances, nothing is counted.
    if classification == "automated_response":
        return classification

    enrollments = [
        e for e in session.execute(
            select(SequenceEnrollment).where(SequenceEnrollment.lead_id == lead.id)
        ).scalars()
    ]

    if classification == "unsubscribe_request":
        # Treated EXACTLY like an unsubscribe click — immediately.
        engine.unsubscribe_lead(session, lead, source="reply",
                                message_id=matched_message.id if matched_message else None)
        return classification

    if classification == "bounce":
        # GAP-OUT-25: a delivery-status notice's own enhanced status code
        # (RFC 3463, e.g. Microsoft's 5.7.708 "poor sender reputation") can
        # say the REFUSAL was ours, not the recipient's. Only that evidence
        # -- never the absence of a status code -- is reason enough to spare
        # the lead a drop and the campaign a bounce-rate hit it did not earn.
        if engine.is_policy_class_bounce(notice.get("status")):
            engine.record_policy_rejection(
                session, lead, matched_message,
                meta={"from": inbound.from_address, **notice})
            return "policy_bounce"
        engine.record_bounce(session, lead, matched_message, meta={
            "from": inbound.from_address,
            # Read by sequence_engine.bounced_before: 4.x is not a dead address.
            **({"status": notice["status"]} if notice.get("status") else {})})
        return classification

    if classification == "out_of_office":
        until = (inbound.received_at or datetime.now(timezone.utc)) + timedelta(
            days=settings.ooo_reschedule_days
        )
        for e in enrollments:
            if e.status is EnrollmentStatus.ACTIVE:
                engine.pause_enrollment(session, e, until=until)
        return classification

    # interested / question / objection / not_interested → stop + record
    for e in enrollments:
        if e.status is not EnrollmentStatus.STOPPED:
            engine.stop_enrollment(session, e, reason=f"replied_{classification}",
                                   commit=False)       # one commit, with the reply
    lead.status = LeadStatus.REPLIED
    session.add(Outcome(lead_id=lead.id,
                        message_id=matched_message.id if matched_message else None,
                        event=OutcomeEvent.REPLIED,
                        channel="email",
                        meta_json={"classification": classification}))
    session.commit()
    # A human replied - tell the lead's owner. dispatch() never raises, so a
    # push failure cannot undo the stop/outcome writes above.
    _notify_new_reply(session, lead, classification, "email")

    return classification


def route_whatsapp_inbound_impl(session: Session, lead: Lead,
                                reply: InboundReply) -> str:
    """Metered wrapper (P0-5b): counted to the lead's owner, never capped."""
    with _reply_scope(session, lead):
        return _route_whatsapp_inbound(session, lead, reply)


def _reply_scope(session: Session, lead: Lead):
    from app.services import notifications, usage_meter  # noqa: PLC0415

    try:
        owner = notifications.owner_of_lead(session, lead)
    except Exception:  # noqa: BLE001 -- attribution must never block routing
        owner = None
    return usage_meter.user_scope(session, owner, "reply_handling")


def _route_whatsapp_inbound(session: Session, lead: Lead,
                            reply: InboundReply) -> str:
    """Classify a non-STOP inbound WhatsApp message with the SAME Claude
    classifier as email and apply the SAME unified stop rules (M4 Chunk 3):
    a WhatsApp reply stops the WHOLE sequence — including pending cold
    email steps — because engine.stop_enrollment stops enrollments, not
    channels. WhatsApp delivery failures never arrive here (Meta reports
    them via status webhooks, already mapped to the bounce path), but the
    'bounce' class is still handled for robustness.
    Never auto-replies to humans."""
    classification = classify_reply(reply.from_address, None, reply.body, session=session)
    reply.classification = classification
    _score_authenticity(session, reply, lead, classification, ChannelType.WHATSAPP)
    session.commit()
    if classification == "automated_response":   # Feature Group 9
        return classification

    enrollments = [
        e for e in session.execute(
            select(SequenceEnrollment).where(SequenceEnrollment.lead_id == lead.id)
        ).scalars()
    ]

    if classification == "unsubscribe_request":
        # A phrased opt-out the keyword matcher missed — same effect as
        # STOP: audit row + suppression on both identifiers + full stop.
        optin_svc.revoke_opt_in(session, lead, source=OptInSource.INBOUND_MESSAGE,
                                evidence=f"classified unsubscribe_request "
                                         f"(inbound reply {reply.id})")
        engine.unsubscribe_lead(session, lead, source="whatsapp_reply",
                                channel="whatsapp")
        return classification

    if classification == "bounce":
        engine.record_bounce(session, lead, None,
                             meta={"from": reply.from_address},
                             channel="whatsapp")
        return classification

    if classification == "out_of_office":
        until = (reply.received_at or datetime.now(timezone.utc)) + timedelta(
            days=settings.ooo_reschedule_days
        )
        for e in enrollments:
            if e.status is EnrollmentStatus.ACTIVE:
                engine.pause_enrollment(session, e, until=until)
        return classification

    # interested / question / objection / not_interested -> stop EVERYTHING
    for e in enrollments:
        if e.status is not EnrollmentStatus.STOPPED:
            engine.stop_enrollment(session, e, reason=f"replied_{classification}")
    lead.status = LeadStatus.REPLIED
    session.add(Outcome(lead_id=lead.id, event=OutcomeEvent.REPLIED,
                        channel="whatsapp",
                        meta_json={"classification": classification}))
    session.commit()
    # A human replied - tell the lead's owner. dispatch() never raises, so a
    # push failure cannot undo the stop/outcome writes above.
    _notify_new_reply(session, lead, classification, "whatsapp")

    return classification


# --------------------------------------------------------------------------
# Feature Group 5: LinkedIn inbound routing
# (the section header below is kept for the Celery wrappers)
# --------------------------------------------------------------------------


def route_linkedin_inbound_impl(session: Session, lead: Lead,
                                reply: InboundReply) -> str:
    """Metered wrapper (P0-5b): counted to the lead's owner, never capped."""
    with _reply_scope(session, lead):
        return _route_linkedin_inbound(session, lead, reply)


def _route_linkedin_inbound(session: Session, lead: Lead,
                            reply: InboundReply) -> str:
    """Classify a LinkedIn reply with the SAME classifier and apply the SAME
    unified stop rules as email and WhatsApp. An unsubscribe request
    suppresses the email, the phone AND the LinkedIn profile. Never
    auto-replies to humans."""
    classification = classify_reply(reply.from_address, None, reply.body, session=session)
    reply.classification = classification
    _score_authenticity(session, reply, lead, classification, ChannelType.LINKEDIN)
    session.commit()
    if classification == "automated_response":   # Feature Group 9
        return classification

    enrollments = list(session.execute(
        select(SequenceEnrollment).where(SequenceEnrollment.lead_id == lead.id)
    ).scalars())

    if classification == "unsubscribe_request":
        engine.unsubscribe_lead(session, lead, source="linkedin_reply", channel="linkedin")
        return classification

    if classification == "out_of_office":
        until = (reply.received_at or datetime.now(timezone.utc)) + timedelta(
            days=settings.ooo_reschedule_days)
        for e in enrollments:
            if e.status is EnrollmentStatus.ACTIVE:
                engine.pause_enrollment(session, e, until=until)
        return classification

    if classification == "bounce":
        return classification   # not meaningful on LinkedIn; recorded above

    for e in enrollments:
        if e.status is not EnrollmentStatus.STOPPED:
            engine.stop_enrollment(session, e, reason=f"replied_{classification}")
    lead.status = LeadStatus.REPLIED
    session.add(Outcome(lead_id=lead.id, event=OutcomeEvent.REPLIED, channel="linkedin",
                        meta_json={"classification": classification}))
    session.commit()
    _notify_new_reply(session, lead, classification, "linkedin")
    return classification


# --------------------------------------------------------------------------
# Celery wrappers + Beat entry points
# --------------------------------------------------------------------------


@celery_app.task(name="leadpilot.outreach.dispatch")
def dispatch_due_messages() -> int:
    session = SessionLocal()
    try:
        try:
            unsubscribe_gate.recheck_outage(session)
        except Exception:  # noqa: BLE001 -- it only decides what is reported
            logger.exception("the unsubscribe outage could not be rechecked")
            session.rollback()
        try:
            interrupted_sends.requeue_never_sent(session)
        except Exception:  # noqa: BLE001 -- the next sweep looks again
            logger.exception("emails left in sending could not be put back")
            session.rollback()
        return len(dispatch_due_messages_impl(session))
    finally:
        session.close()


@celery_app.task(name="leadpilot.outreach.send", bind=True, max_retries=3)
def send_message(self, message_id: str) -> str:
    session = SessionLocal()
    try:
        # Feature Group 3: every model call made while rendering this send is
        # attributed to its campaign (usage_meter).
        from app.services import usage_meter  # noqa: PLC0415

        message = session.get(Message, uuid.UUID(message_id))
        if _moved_later(message):
            return "not_due"
        sequence = session.get(Sequence, message.sequence_id) if message else None
        strategy = session.get(Strategy, sequence.strategy_id) if sequence else None
        with usage_meter.owner_scope(session, strategy, "outreach"):
            result = send_message_impl(session, uuid.UUID(message_id))
        # F04: a Reply Copilot answer sent (or held / cancelled) by the beat
        # dispatcher -- e.g. after a send-review approval or a deferral --
        # records its result and keeps the reply's inbox marker true. A no-op
        # for every other message.
        if message is not None and message.origin == "reply_copilot":
            from app.services import reply_copilot  # noqa: PLC0415

            reply_copilot.after_send_attempt(session, uuid.UUID(message_id), result)
        return result
    except Exception as exc:
        session.rollback()
        logger.exception("send failed for message %s — retrying", message_id)
        raise self.retry(exc=exc, countdown=60)
    finally:
        session.close()


@celery_app.task(name="leadpilot.outreach.poll_replies")
def poll_replies() -> int:
    """Read every mailbox's inbound mail: Gmail accounts, custom SMTP
    mailboxes (GAP-OUT-19) AND Microsoft 365 mailboxes (GAP-OUT-22).

    All three send, so all three must be read: a reply that is not seen does
    not end the sequence (R-L2), and a bounce that is not seen cannot pause
    the campaign. Microsoft was the longest blind -- it sits ABOVE Gmail in
    the sender chain, so for an owner whose only mailbox is Microsoft it
    sent every email while nothing read it back.

    One beat entry (`poll-gmail-replies`), one task, because beat runs in
    exactly one container (M-37) and a second schedule entry would be a
    second place to get that wrong. A failure on one mailbox is logged and
    the next mailbox is still read. The one that has waited longest goes
    first, whatever its kind: when the task runs out of time, the mailboxes
    it did not reach are the first of the next run.
    """
    from celery.exceptions import SoftTimeLimitExceeded  # noqa: PLC0415

    from app.services import mailbox_unreadable, ms365_inbox, smtp_inbox  # noqa: PLC0415

    session = SessionLocal()
    try:
        waiting = [("gmail", poll_account_replies_impl, a)
                   for a in session.execute(select(GmailAccount)).scalars()]
        waiting += [("smtp", smtp_inbox.poll_account, a) for a in smtp_inbox.pollable(session)]
        waiting += [("ms365", ms365_inbox.poll_account, a)
                    for a in ms365_inbox.pollable(session)]
        # str(): SQLite hands back times without a zone. "" sorts a mailbox that
        # was never read first.
        waiting.sort(key=lambda entry: str(entry[2].last_poll_at or ""))
        waiting = [(kind, poll, account, account.id) for kind, poll, account in waiting]
        total = 0
        for kind, poll, account, account_id in waiting:
            try:
                total += poll(session, account)
            except SoftTimeLimitExceeded:
                session.rollback()
                logger.warning("reply polling ran out of time at %s mailbox %s; the rest is "
                               "read by the next run", kind, account_id)
                return total
            except Exception as exc:  # noqa: BLE001 -- the next mailbox is still read
                session.rollback()       # or every mailbox after this one fails too
                # The type only: a database error quotes its parameters, which
                # are a person's address and words.
                logger.error("reply polling failed for %s mailbox %s error=%s", kind,
                             account_id, type(exc).__name__)
        for account in ms365_inbox.unreadable(session):
            mailbox_unreadable.failed("ms365", account, ms365_inbox.ERROR_NO_CONSENT)
        return total
    finally:
        session.close()


# --------------------------------------------------------------------------
# Engagement Hub, Feature 1 — automated follow-up
# --------------------------------------------------------------------------
#
# WHAT THIS DOES THAT THE SEQUENCE ENGINE DOES NOT
# schedule_next_step already queues step N+1 the moment step N sends, on the
# step's `delay_days` timer. That covers the happy path completely, and this
# sweep must not fire for it -- two systems scheduling the same follow-up is
# how a prospect receives the same message twice.
#
# So the sweep's central guard is: SKIP ANY ENROLLMENT THAT ALREADY HAS A
# PENDING MESSAGE. What is left is the population the engine currently drops
# on the floor:
#
#   * a send that failed permanently (status FAILED) -- the enrollment stays
#     ACTIVE with nothing queued behind it, forever;
#   * a WhatsApp step that fell to NEEDS_TEMPLATE because the 24h window
#     closed or a template lost approval -- documented, expected, and
#     currently terminal for that lead;
#   * a step deleted or renumbered after its message was scheduled.
#
# In each case a real prospect was contacted, said nothing, and the system
# quietly stopped. That is what this fixes.
#
# ENROLLMENT STATUS: ACTIVE ONLY.
# COMPLETED enrollments (every step sent, no reply) are deliberately out of
# scope. Sweeping them would auto-DM every lead who ever finished a sequence,
# on every sweep, with no upper bound on how many follow-ups one lead
# receives -- a mass-send this system has no user-facing control for. If that
# behaviour is wanted it needs its own cap, its own opt-in and its own row in
# the compliance story.
#
# IDEMPOTENCY IS TWO LAYERS, NOT ONE.
# The Redis lock (followup:{enrollment_id}:{step_no}, 2h TTL) stops two
# workers acting on the same overdue enrollment. The message row's own
# SCHEDULED -> SENDING claim in send_message_impl stops a double transmit if
# the lock ever fails open (Redis down). The lock is an optimisation for the
# common case; the claim is the guarantee.

FOLLOWUP_LOCK_PREFIX = "followup:"

# How far into the future an auto follow-up message is dated when it is
# created. It is NOT a delay: send_followup_impl transmits it immediately in
# the same task, and send_message_impl does not look at scheduled_at.
#
# It exists so the 60-second beat dispatcher cannot claim the row in the
# window between INSERT and send. If it did, the message would still send
# exactly once (the SENDING claim guarantees that) but it would be sent by the
# generic path, and the OutcomeEvent would be written without
# source="auto_followup" -- so the audit trail would lose the one fact that
# says this send was automatic.
_FOLLOWUP_DISPATCH_GUARD = timedelta(minutes=5)


def _followup_lock_key(enrollment_id, step_no: int) -> str:
    return f"{FOLLOWUP_LOCK_PREFIX}{enrollment_id}:{step_no}"


def _acquire_followup_lock(enrollment_id, step_no: int) -> bool:
    """SET NX EX. True when this caller owns the follow-up.

    FAILS OPEN. If Redis is unreachable this returns True and the send goes
    ahead protected only by the message row's SENDING claim. The alternative
    -- failing closed -- means a Redis outage silently stops every follow-up
    in the product with nothing surfacing that it has, which is a worse
    failure than the one it would be preventing.
    """
    try:
        from app.core.redis_client import get_sync_redis  # noqa: PLC0415

        return bool(get_sync_redis().set(
            _followup_lock_key(enrollment_id, step_no), "1",
            nx=True, ex=settings.followup_lock_ttl_seconds,
        ))
    except Exception as exc:  # noqa: BLE001
        logger.warning("follow-up lock unavailable (%s) — relying on the "
                       "message SENDING claim for enrollment %s step %s",
                       exc, enrollment_id, step_no)
        return True


def _aware(value: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes for timestamptz columns; PostgreSQL does
    not. Every value in those columns is UTC, so this restates that rather
    than converting -- without it the arithmetic below raises on SQLite only,
    i.e. in the test suite and nowhere else."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _last_sent_message(session: Session, enrollment: SequenceEnrollment) -> Message | None:
    return session.execute(
        select(Message)
        .where(Message.sequence_id == enrollment.sequence_id,
               Message.lead_id == enrollment.lead_id,
               Message.status == MessageStatus.SENT)
        .order_by(Message.step_no.desc(), Message.sent_at.desc())
    ).scalars().first()


def _has_pending_message(session: Session, enrollment: SequenceEnrollment) -> bool:
    # A message a send-time guard HOLDS (F01 Bounce Shield, F10 Champion
    # Tracker: FAILED + the guard's prefix) is still pending for its step.
    # Without this the follow-up sweep made a new copy of a held step every
    # time its lock expired, and every copy sent when the hold released.
    from app.services import send_holds  # noqa: PLC0415

    return session.execute(
        select(Message.id).where(
            Message.sequence_id == enrollment.sequence_id,
            Message.lead_id == enrollment.lead_id,
            send_holds.pending_clause(),
        ).limit(1)
    ).scalars().first() is not None


def _rejected_steps(session: Session, enrollment: SequenceEnrollment) -> set[int]:
    """Step numbers of this enrollment that a reviewer REJECTED in the send
    review queue (CANCELLED + send_review.REJECTED_ERROR_PREFIX). A rejected
    step is decided: the sweep must never create it again."""
    from app.services.send_review import REJECTED_ERROR_PREFIX  # noqa: PLC0415

    return set(session.execute(
        select(Message.step_no).where(
            Message.sequence_id == enrollment.sequence_id,
            Message.lead_id == enrollment.lead_id,
            Message.status == MessageStatus.CANCELLED,
            Message.error.like(f"{REJECTED_ERROR_PREFIX}%"),
        )
    ).scalars())


def _next_followup_step(session: Session, enrollment: SequenceEnrollment,
                        last: Message) -> int | None:
    """The step the follow-up should send: last sent + 1, moved past every
    step a reviewer rejected. None when that walks past the sequence's last
    step -- no generated auto-DM stands in for a step a human just rejected.
    (send_review.reject now advances the sequence itself; this is the guard
    for enrollments rejected before that, and for a paused enrollment that was
    not advanced.)"""
    rejected = _rejected_steps(session, enrollment)
    step_no = last.step_no + 1
    if step_no in _steps_given_up(session, enrollment):
        return None
    if step_no not in rejected:
        return step_no
    while step_no in rejected:
        step_no += 1
    return step_no if _step_for(session, enrollment.sequence_id, step_no) is not None else None


def _replied_since(session: Session, lead_id, since: datetime | None) -> bool:
    """Has this lead replied since the last message went out?

    Scoped by time rather than "has ever replied", because a lead can reply to
    one campaign and be legitimately enrolled in another later. `outcomes` has
    no enrollment_id to filter on -- it is keyed on lead and message -- so the
    send time of the message we are following up is the boundary that makes
    the question answerable.
    """
    query = select(Outcome.id).where(Outcome.lead_id == lead_id,
                                     Outcome.event == OutcomeEvent.REPLIED)
    if since is not None:
        query = query.where(Outcome.ts >= since)
    return session.execute(query.limit(1)).scalars().first() is not None


def _step_for(session: Session, sequence_id, step_no: int):
    from app.db.models import SequenceStep  # noqa: PLC0415

    return session.execute(
        select(SequenceStep).where(SequenceStep.sequence_id == sequence_id,
                                   SequenceStep.step_no == step_no)
    ).scalars().first()


def check_followup_due_impl(session: Session, now: datetime | None = None,
                            enqueue=None) -> list[tuple[str, int]]:
    """Find enrollments whose last message has gone unanswered past its step's
    follow-up window. Returns the (enrollment_id, step_no) pairs enqueued.

    `step_no` is the step the follow-up WILL send: last_sent + 1. It is part
    of the lock key, so a lead can receive step 3's follow-up after step 2's
    without the second being mistaken for a retry of the first.
    """
    now = now or _now()
    enqueue = enqueue or (lambda eid, step: send_followup_task.delay(eid, step))

    enrollments = session.execute(
        select(SequenceEnrollment).where(
            SequenceEnrollment.status == EnrollmentStatus.ACTIVE
        )
    ).scalars().all()

    due: list[tuple[str, int]] = []
    for enrollment in enrollments:
        # The guard that keeps this out of the sequence engine's way. See the
        # section comment above.
        if _has_pending_message(session, enrollment):
            continue

        last = _last_sent_message(session, enrollment)
        if last is None or last.sent_at is None:
            continue

        step = _step_for(session, enrollment.sequence_id, last.step_no)
        if step is not None and not step.followup_enabled:
            continue
        delay_hours = step.followup_delay_hours if step is not None else 72

        sent_at = _aware(last.sent_at)
        if now - sent_at < timedelta(hours=delay_hours):
            continue
        if _replied_since(session, enrollment.lead_id, sent_at):
            continue

        # A campaign the user paused sends nothing, automatic or not. Checked
        # here as well as in send_message_impl so a paused campaign does not
        # burn a lock and a task per sweep.
        lead = session.get(Lead, enrollment.lead_id)
        strategy = session.get(Strategy, lead.strategy_id) if lead else None
        if strategy is None or strategy.campaign_state != engine.CAMPAIGN_ACTIVE:
            continue
        # Local business mode: the automatic follow-up is model-written; a
        # business's own customer only ever receives the owner's copy.
        from app.services.local_business import is_customer  # noqa: PLC0415

        if is_customer(lead):
            continue

        next_step_no = _next_followup_step(session, enrollment, last)
        if next_step_no is None:
            continue
        enqueue(str(enrollment.id), next_step_no)
        due.append((str(enrollment.id), next_step_no))

    return due


def send_followup_impl(session: Session, enrollment_id: uuid.UUID, step_no: int,
                       now: datetime | None = None) -> str:
    """Send one automatic follow-up. Idempotent; safe to call twice.

    Two shapes, decided by whether the sequence has a step `step_no`:
      * IT DOES  -- schedule that step's message and send it now. This is the
        stalled-sequence recovery: the step exists, its message failed or was
        never created, and this puts the lead back on the rails.
      * IT DOES NOT -- generate a follow-up brief from the lead's own history
        (message_personalization.build_followup_brief) and send it as step
        `step_no` on the same channel as the last message. The message row
        carries the generated brief as its `template`, so the ordinary render
        path personalizes it at send time exactly like a human-written step.
    """
    now = now or _now()
    enrollment = session.get(SequenceEnrollment, enrollment_id)
    if enrollment is None:
        return "missing"
    if enrollment.status is not EnrollmentStatus.ACTIVE:
        return f"skipped_{enrollment.status.value}"
    if _has_pending_message(session, enrollment):
        # The engine scheduled something between the sweep and now.
        return "skipped_already_pending"
    if step_no in _rejected_steps(session, enrollment):
        # A reviewer rejected this step in the send-review queue: decided,
        # never re-created.
        return "skipped_rejected_in_review"
    if step_no in _steps_given_up(session, enrollment):
        return "skipped_failed_for_good"

    if not _acquire_followup_lock(enrollment_id, step_no):
        return "locked"

    last = _last_sent_message(session, enrollment)
    if last is None or last.sent_at is None:
        return "no_prior_send"
    if _replied_since(session, enrollment.lead_id, _aware(last.sent_at)):
        return "skipped_replied"

    lead = session.get(Lead, enrollment.lead_id)
    sequence = session.get(Sequence, enrollment.sequence_id)
    strategy = session.get(Strategy, lead.strategy_id)
    if strategy.campaign_state != engine.CAMPAIGN_ACTIVE:
        return "campaign_paused"

    step = _step_for(session, enrollment.sequence_id, step_no)
    if step is not None:
        channel = step.effective_channel(sequence)
        template = step.template
        variant = step.variant
        whatsapp_kind = step.whatsapp_kind
        whatsapp_template_id = step.whatsapp_template_id
        mode = "sequence_step"
    else:
        # The auto-DM fallback. Same channel as the last message: a lead who
        # has only ever been emailed should not suddenly receive a WhatsApp
        # message from an automation, and the opt-in state that would make
        # that legal is a decision a human makes, not a fallback.
        channel = last.channel
        if channel is ChannelType.WHATSAPP:
            # A cold WhatsApp message requires an approved template, and there
            # is no step to name one. Generating free-form copy here would
            # either be blocked by the adapter's compliance guard or, worse,
            # sent inside a window the lead did not open. Email-only fallback.
            logger.info("no auto follow-up for enrollment %s: last channel was "
                        "WhatsApp and a generated follow-up has no approved "
                        "template", enrollment_id)
            return "skipped_whatsapp_needs_template"
        template = personalization.build_followup_brief(
            session, strategy, lead, channel=channel.value
        )
        variant = last.variant
        whatsapp_kind = None
        whatsapp_template_id = None
        mode = "auto_dm"

    message = Message(
        sequence_id=enrollment.sequence_id,
        lead_id=lead.id,
        channel=channel,
        step_no=step_no,
        template=template,
        variant=variant,
        whatsapp_kind=whatsapp_kind,
        whatsapp_template_id=whatsapp_template_id,
        status=MessageStatus.SCHEDULED,
        # See _FOLLOWUP_DISPATCH_GUARD: keeps the beat dispatcher off this row
        # for the moment it takes to send it here. Not a delay.
        scheduled_at=now + _FOLLOWUP_DISPATCH_GUARD,
    )
    session.add(message)
    session.commit()

    result = send_message_impl(session, message.id, now=now,
                               outcome_source="auto_followup")
    logger.info("auto follow-up (%s) for enrollment %s step %s: %s",
                mode, enrollment_id, step_no, result)
    return result


@celery_app.task(name="leadpilot.outreach.check_followup_due")
def check_followup_due() -> int:
    session = SessionLocal()
    try:
        return len(check_followup_due_impl(session))
    finally:
        session.close()


def _enrollment_scope(session: Session, enrollment_id):
    """owner_scope(strategy, "outreach") for an enrollment's campaign."""
    from app.services import usage_meter  # noqa: PLC0415

    enrollment = session.get(SequenceEnrollment, uuid.UUID(str(enrollment_id)))
    sequence = session.get(Sequence, enrollment.sequence_id) if enrollment else None
    strategy = session.get(Strategy, sequence.strategy_id) if sequence else None
    return usage_meter.owner_scope(session, strategy, "outreach")


@celery_app.task(name="leadpilot.outreach.send_followup", bind=True, max_retries=3)
def send_followup_task(self, enrollment_id: str, step_no: int) -> str:
    session = SessionLocal()
    try:
        # P0-5b: the follow-up brief and the render are metered like any send.
        with _enrollment_scope(session, enrollment_id):
            return send_followup_impl(session, uuid.UUID(enrollment_id), int(step_no))
    except Exception as exc:
        session.rollback()
        logger.exception("auto follow-up failed for enrollment %s step %s — "
                         "retrying", enrollment_id, step_no)
        raise self.retry(exc=exc, countdown=300)
    finally:
        session.close()


# --------------------------------------------------------------------------
# Feature 5 — opt-in post-sequence re-engagement
# --------------------------------------------------------------------------
#
# The sweep only ENQUEUES, and never more per campaign than the campaign's
# remaining re-engagement allowance. The send claims a reengagement_attempts
# row (UNIQUE per enrollment) BEFORE creating a message, then hands the message
# to send_message_impl like any other send. See app/services/reengagement.py.


def check_reengagement_due_impl(session: Session, now: datetime | None = None,
                                enqueue=None) -> list[str]:
    now = now or _now()
    enqueue = enqueue or (lambda eid: send_reengagement_task.delay(eid))
    if not reengagement.allowed(session):
        return []

    strategies = session.execute(
        select(Strategy).where(Strategy.reengagement_enabled.is_(True),
                               Strategy.campaign_state == engine.CAMPAIGN_ACTIVE)
    ).scalars().all()

    due: list[str] = []
    for strategy in strategies:
        left = reengagement.allowance_left(session, strategy, now)
        for enrollment in reengagement.candidates(session, strategy, now, left):
            enqueue(str(enrollment.id))
            due.append(str(enrollment.id))
    return due


def send_reengagement_impl(session: Session, enrollment_id: uuid.UUID,
                           now: datetime | None = None) -> str:
    """Send one re-engagement. Idempotent: a second call for the same
    enrollment returns skipped_already_attempted and creates nothing."""
    now = now or _now()
    enrollment = session.get(SequenceEnrollment, enrollment_id)
    if enrollment is None:
        return "missing"
    reason = reengagement.ineligibility(session, enrollment, now)
    if reason is not None:
        return f"skipped_{reason}"

    lead = session.get(Lead, enrollment.lead_id)
    strategy = session.get(Strategy, lead.strategy_id)
    # Checked before claiming: an over-cap enrollment stays unclaimed, so a
    # later sweep can still re-engage it once allowance frees up.
    if reengagement.allowance_left(session, strategy, now) <= 0:
        return "deferred_reengagement_cap"

    last = reengagement._last_sent(session, enrollment)  # noqa: SLF001
    attempt = reengagement.claim(session, enrollment, lead, strategy)
    if attempt is None:
        return "skipped_already_attempted"

    template = personalization.build_reengagement_brief(
        session, strategy, lead, channel=last.channel.value)
    message = Message(
        sequence_id=enrollment.sequence_id,
        lead_id=lead.id,
        channel=last.channel,
        step_no=last.step_no + 1,
        template=template,
        variant=last.variant,
        origin=reengagement.ORIGIN,
        status=MessageStatus.SCHEDULED,
        # Same reason as the follow-up: keeps the beat dispatcher off the row
        # for the moment it takes to send it here, so the outcome keeps its tag.
        scheduled_at=now + _FOLLOWUP_DISPATCH_GUARD,
    )
    session.add(message)
    session.flush()
    attempt.message_id = message.id
    attempt.status = "scheduled"
    session.commit()

    result = send_message_impl(session, message.id, now=now,
                               outcome_source=reengagement.OUTCOME_SOURCE)
    attempt.status = "sent" if result == "sent" else "held"
    attempt.detail = result[:200]
    session.commit()
    logger.info("re-engagement for enrollment %s: %s", enrollment_id, result)
    return result


@celery_app.task(name="leadpilot.outreach.check_reengagement_due")
def check_reengagement_due() -> int:
    session = SessionLocal()
    try:
        return len(check_reengagement_due_impl(session))
    finally:
        session.close()


@celery_app.task(name="leadpilot.outreach.send_reengagement", bind=True, max_retries=3)
def send_reengagement_task(self, enrollment_id: str) -> str:
    session = SessionLocal()
    try:
        # P0-5b: the re-engagement brief and the render are metered like any send.
        with _enrollment_scope(session, enrollment_id):
            return send_reengagement_impl(session, uuid.UUID(enrollment_id))
    except Exception as exc:
        session.rollback()
        logger.exception("re-engagement failed for enrollment %s — retrying", enrollment_id)
        raise self.retry(exc=exc, countdown=300)
    finally:
        session.close()


# --------------------------------------------------------------------------
# One-strategy dispatch (the Run Pipeline button). At the END of the file on
# purpose: docs cite this module by line number (M-77), and the two lines this
# changed inside dispatch_due_messages_impl replaced lines one for one.
# --------------------------------------------------------------------------


def _strategy_scope(strategy_id) -> tuple:
    """Extra WHERE clauses that narrow dispatch_due_messages_impl to ONE
    strategy; empty for the beat's sweep, which is therefore unchanged.

    Why it exists (R-C4): POST /strategies/{id}/run-outbound and the
    `run_outbound` connector tool called the unfiltered dispatch, so one
    account's click enqueued every account's due messages and reported the
    total as its own (docs/features/run-pipeline.md).

    A message has no strategy_id (M-88); it belongs to a sequence and to a
    lead, and BOTH must be this strategy's. The sequence is the scope asked
    for; the lead is the join dispatch already reads the campaign state
    through, so a row whose two parents disagree is left to the beat rather
    than judged by the wrong strategy's state.

    A scoped run also does NOT call `engine.resume_due_enrollments`, which
    resumes every account's due paused enrollments and commits: the beat does
    that within one sweep. Nothing here is a send gate -- a dispatched message
    still goes through every check in send_message_impl."""
    if strategy_id is None:
        return ()
    from app.db.models import Sequence  # noqa: PLC0415

    return (Lead.strategy_id == strategy_id,
            Message.sequence_id.in_(
                select(Sequence.id).where(Sequence.strategy_id == strategy_id)))


def _live_sequence():
    """WHERE clause: the message's sequence is not paused or completed.

    `send_message_impl` already refuses such a message and leaves it queued
    with its old time, so pausing stays reversible. But dispatch did not know:
    the row was due again on every sweep, sorted FIRST as the oldest, and took
    a first-touch slot to send nothing. On 2026-12-22 about 54 of them filled
    all 29 slots of every sweep and no live sequence of that account could
    open. Not a gate (R-L1): it only skips rows the send gate would refuse, and
    that gate still runs. See docs/features/send-stagger.md."""
    return Message.sequence_id.not_in(
        select(Sequence.id).where(Sequence.status.in_(engine.STOPPED_SEQUENCE_STATUSES)))


# --------------------------------------------------------------------------
# Sender deferrals and the sign-off hold. At the END of this module on
# purpose: docs cite lines of send_message_impl by number, and these are
# called from it, so keeping the bodies here keeps those lines where they are.
# --------------------------------------------------------------------------

#: Every `message.error` prefix that says "deferred because of the SENDER".
#: Cleared together when a sender is found again.
_SENDER_DEFERRALS: tuple[str, ...] = (_POOL_DEFERRED,) + send_holds.SENDER_DEFERRAL_PREFIXES

#: How long a message waits when its account has no sender at all. An hour,
#: not "tomorrow's window": the remedy is a person connecting a mailbox, and
#: the queue should resume soon after they do -- while one cheap check an hour
#: replaces the failed task, three Celery retries and a re-dispatch on every
#: sweep that the bare RuntimeError used to cost.
NO_SENDER_RETRY = timedelta(hours=1)


def _defer_no_sender(session: Session, strategy: Strategy, message: Message,
                     now: datetime) -> str:
    """The account has no sender at all: DEFER, with the reason on the row.

    Deferred, never failed, never dropped -- the rule every other sender
    problem follows. The message is still SCHEDULED (this runs before the
    claim), so only its time and reason change; nothing was rendered and no
    model was called. Returns without raising, so the Celery task does not
    retry."""
    message.scheduled_at = now + NO_SENDER_RETRY
    message.error = send_holds.NO_SENDER_REASON
    session.commit()
    logger.warning("message %s deferred: no sending account for strategy %s",
                   message.id, strategy.id)
    return "deferred_no_sender"


def _hold_sender_mismatch(session: Session, strategy: Strategy, lead: Lead,
                          message: Message, exc: Exception,
                          now: datetime) -> str | None:
    """HOLD a model-written email whose sign-off the sending mailbox
    contradicts; None for any other exception.

    Same disposition and the same reasons as the three claim checks above:
    the cause is fixable -- a display name on the mailbox, or the step
    brief's own SIGN-OFF line -- so failing it would discard a lead one edit
    rescues. Status goes back to SCHEDULED, because send_message_impl sets
    SENDING before rendering and moving only scheduled_at strands the row
    there for ever (M-85)."""
    from app.services.generated_copy_guard import (  # noqa: PLC0415
        SENDER_MATCH_ERROR_PREFIX,
        SENDER_MATCH_RETRY,
        GeneratedCopySenderMismatch,
    )

    if not isinstance(exc, GeneratedCopySenderMismatch):
        return None
    message.status = MessageStatus.SCHEDULED
    message.scheduled_at = now + SENDER_MATCH_RETRY
    message.error = (
        f"{SENDER_MATCH_ERROR_PREFIX}the copy is signed {exc.candidate!r} but the "
        f"mailbox it would leave from asserts {exc.asserted!r} ({exc.basis}). Set the "
        "sending mailbox's display name to the person who signs its mail, or edit "
        "the step brief's SIGN-OFF line to name that person."
    )[:2000]
    # 25 characters, inside compliance_audit_log.decision's String(30) (M-100).
    _audit(session, strategy, lead, message, "held_copy_sender_mismatch",
           extra={"basis": exc.basis})
    session.commit()
    return "held_copy_sender_mismatch"


def _hold_signoff_placeholder(session: Session, strategy: Strategy, lead: Lead,
                              message: Message, exc: Exception,
                              now: datetime) -> str | None:
    """HOLD a model-written email signed with a placeholder; None for any
    other exception.

    Same disposition as the attachment and research claims, for the same
    reasons: the cause is fixable (a display name on the mailbox or the
    profile, or the step brief), so failing it would discard a lead one edit
    rescues. Status goes back to SCHEDULED -- send_message_impl sets SENDING
    before rendering, so moving only scheduled_at strands the row in SENDING
    and it is never dispatched again."""
    from app.services.generated_copy_guard import (  # noqa: PLC0415
        SIGNOFF_ERROR_PREFIX,
        SIGNOFF_RETRY,
        GeneratedCopySignoffPlaceholder,
    )

    if not isinstance(exc, GeneratedCopySignoffPlaceholder):
        return None
    message.status = MessageStatus.SCHEDULED
    message.scheduled_at = now + SIGNOFF_RETRY
    message.error = (
        f"{SIGNOFF_ERROR_PREFIX}the copy is signed with a placeholder, not a sender "
        f"({', '.join(exc.placeholders)}). Add a display name to the sending mailbox "
        "or your profile, or edit the step brief so it does not carry the placeholder."
    )[:2000]
    _audit(session, strategy, lead, message, "held_copy_signoff_placeholder",
           extra={"placeholders": exc.placeholders[:20]})
    session.commit()
    return "held_copy_signoff_placeholder"


def _hold_unrendered_placeholder(session: Session, strategy: Strategy, lead: Lead,
                                 message: Message, exc: Exception,
                                 now: datetime) -> str | None:
    """HOLD a model-written email carrying a template token nothing fills;
    None for any other exception.

    Same disposition as the three claims above, for the same reasons: the step
    brief is the root cause, one edit makes the next render clean, and failing
    it would discard a lead one edit rescues. Status goes back to SCHEDULED --
    send_message_impl sets SENDING before rendering, so moving only
    scheduled_at strands the row in SENDING for ever (M-85).

    The audit decision is 21 characters: compliance_audit_log.decision is
    String(30) and SQLite does not enforce it, so a longer name would pass the
    offline suite and fail on PostgreSQL at the first insert (M-100)."""
    from app.services.generated_copy_guard import (  # noqa: PLC0415
        PLACEHOLDER_ERROR_PREFIX,
        PLACEHOLDER_RETRY,
        GeneratedCopyHasPlaceholder,
    )

    if not isinstance(exc, GeneratedCopyHasPlaceholder):
        return None
    message.status = MessageStatus.SCHEDULED
    message.scheduled_at = now + PLACEHOLDER_RETRY
    message.error = (
        f"{PLACEHOLDER_ERROR_PREFIX}the copy carries a template placeholder nothing "
        f"fills, so it would reach the prospect as written "
        f"({', '.join(exc.placeholders)}). Edit the step brief to say what to write "
        "instead of carrying a bracketed token."
    )[:2000]
    _audit(session, strategy, lead, message, "held_copy_placeholder",
           extra={"placeholders": exc.placeholders[:20]})
    session.commit()
    return "held_copy_placeholder"


def _held_last():
    """ORDER BY: messages held by a check of the message itself -- the
    unsubscribe check, another country, an unfit lead, a send that failed --
    after every other one.

    A held message comes due again and again while its cause lasts, and as the
    oldest row it would take a first-touch slot each time to send nothing --
    what the paused sequences did on 2026-12-22 (see _live_sequence). Last in
    line it only uses a slot nobody else wants. Order, not a gate."""
    return case((or_(Message.error.startswith(unsubscribe_gate.ERROR_PREFIX, autoescape=True),
                     Message.error.startswith(COUNTRY_ERROR_PREFIX, autoescape=True),
                     *(Message.error.startswith(prefix, autoescape=True)
                       for prefix in lead_hygiene.ERROR_PREFIXES),
                     Message.error.contains(interrupted_sends.RETRY_TEXT)), 1),
                else_=0)


def _approved_text(session: Session, message: Message) -> str | None:
    """The body a person approved in the review queue, or None."""
    from app.services import send_review  # noqa: PLC0415

    review = send_review.review_for(session, message.id)
    if review is None or review.status != send_review.APPROVED:
        return None
    return review.edited_body or review.body_snapshot or ""


def _fixed_text(session: Session, message: Message) -> str | None:
    """The body of an email whose words are not written now: approved by a
    person, or stored by a send the owner asked to repeat. None otherwise."""
    approved = _approved_text(session, message)
    if approved is not None:
        return approved
    stored = interrupted_sends.stored_words(session, message)
    return stored[1] if stored is not None else None


def _open_unsubscribe_link(session: Session, strategy: Strategy, lead: Lead,
                           message: Message, account, now: datetime) -> str | None:
    """Open the unsubscribe link this email will carry (R-L2). A held code, or
    None to go on.

    BEFORE the claim and before the render on purpose: an outage then costs no
    model call, and the row is still SCHEDULED. The render and the final check
    use this same token (link_domains.activate)."""
    try:
        link_domains.activate(unsubscribe_gate.preflight(
            session, lead, user_id=notifications_owner(session, strategy),
            sender_address=account.email_address,
            approved_text=_fixed_text(session, message)))
    except unsubscribe_gate.UnsubscribeCheckFailed as exc:
        return _hold_unsubscribe_check(session, strategy, lead, message, exc, now)
    return None


def _compliance_parts(session: Session, strategy: Strategy, lead: Lead,
                      subject: str | None = "") -> tuple:
    """(subject, footer, headers, token) of a compliant email with no text yet."""
    from app.services import account_profile  # noqa: PLC0415

    with account_profile.footer_address(session, strategy):
        return engine.build_compliant_email(lead, subject, "")


def _compliance_footer(session: Session, strategy: Strategy, lead: Lead) -> str:
    """The footer (and regional notice) every email ends with, on its own."""
    return _compliance_parts(session, strategy, lead)[1]


def _arm_unsubscribe_check(session: Session, strategy: Strategy, lead: Lead,
                           message: Message, account, outbound: OutboundMessage) -> None:
    """Hand the channel what the transmitted bytes must contain. Raises
    UnsubscribeCheckFailed; the channel raises it too, on the bytes."""
    fixed = _fixed_text(session, message) is not None
    unsubscribe_gate.arm(
        session, outbound, message, lead,
        user_id=notifications_owner(session, strategy),
        sender_address=account.email_address,
        footer=(lambda: _compliance_footer(session, strategy, lead)) if fixed else None,
        html_twin=lambda body: _html_twin(session, lead, message, body))


def _hold_unsubscribe_check(session: Session, strategy: Strategy, lead: Lead,
                            message: Message, exc: Exception, now: datetime) -> str | None:
    """HOLD an email whose unsubscribe link is missing or does not work; None
    for any other exception.

    Never failed for good: most causes are an outage or a setting, and the lead
    is still wanted. A log line and an audit row each time; the owner is told
    once per outage of our own page (unsubscribe_outage), not once per message."""
    if not isinstance(exc, unsubscribe_gate.UnsubscribeCheckFailed):
        return None
    unsubscribe_gate.hold(message, exc, now)
    _audit(session, strategy, lead, message, unsubscribe_gate.HELD,
           extra={"reason": exc.code})
    session.commit()
    logger.warning("message %s held: unsubscribe check failed (%s)", message.id, exc.code)
    if exc.outage:
        unsubscribe_outage.tell(notifications_owner(session, strategy))
    return unsubscribe_gate.HELD


def first_touches_per_sweep() -> int | None:
    """How many first-touch messages ONE account gets out in ONE full sweep,
    or None when sends are not staggered (stagger 0: nothing is held).

    The same arithmetic as the loop in dispatch_due_messages_impl, for a sweep
    that starts on its mark: message k (from 0) is enqueued while
    `k * stagger <= window`, and the window of a sweep that starts on time is
    the sweep interval less a minute (_stagger_window_seconds). A sweep that
    starts a few seconds late fits one fewer, so callers say "about"."""
    stagger = max(settings.send_stagger_seconds, 0)
    if not stagger:
        return None
    return max(settings.beat_sweep_minutes * 60 - 60, 0) // stagger + 1


@celery_app.task(bind=True, queue="outreach", autoretry_for=(Exception,), retry_kwargs={"max_retries": 3})
def run_outbound_impl(self, strategy_id: str, user_id: str, verified_leads_first: bool = False) -> dict:
    from app.services import pipeline_run  # noqa: PLC0415

    session = SessionLocal()
    try:
        strategy = session.get(Strategy, uuid.UUID(strategy_id))
        user = session.get(User, uuid.UUID(user_id))
        if strategy is None or user is None:
            return {"error": "strategy or user not found"}
        return pipeline_run.run(session, strategy, user, verified_leads_first=verified_leads_first)
    finally:
        session.close()


# --------------------------------------------------------------------------
# The queue: who may go out, why something waits, and what a failed or broken
# send leaves behind (docs/features/contact-gap-and-queue.md). At the END of
# this module for the same reason as the helpers above (M-77).
# --------------------------------------------------------------------------

#: `messages.error` of an email moved into the hours it may be sent in.
WINDOW_ERROR_PREFIX = "send window: "
#: ... and of one whose address is on another country's suffix.
COUNTRY_ERROR_PREFIX = "other country: "
COUNTRY_RECHECK = timedelta(days=1)
#: How long to wait when a check could not be made at all.
CHECK_AGAIN = timedelta(hours=1)
#: Two clocks and a countdown never agree to the second.
_DUE_SLACK = timedelta(seconds=30)

_OLD_REASONS = (WINDOW_ERROR_PREFIX, COUNTRY_ERROR_PREFIX, contact_gap.ERROR_PREFIX,
                engine.PAUSED_ERROR_PREFIX, send_holds.DAILY_CAP_PREFIX,
                *lead_hygiene.ERROR_PREFIXES)


def _is_old_reason(error: str | None) -> bool:
    """A reason for waiting that no longer applies once the message goes out."""
    text = error or ""
    return text.startswith(_OLD_REASONS) or interrupted_sends.RETRY_TEXT in text


def _can_go_out() -> tuple:
    """WHERE clauses of dispatch: skip what the send gate would refuse and
    leave waiting -- a paused sequence, or a person whose enrollment is paused.
    Such a row was due on every sweep and took a first-touch slot to send
    nothing. Not a gate (R-L1): the gate still runs."""
    return (_live_sequence(), ~exists(
        select(SequenceEnrollment.id).where(
            SequenceEnrollment.sequence_id == Message.sequence_id,
            SequenceEnrollment.lead_id == Message.lead_id,
            SequenceEnrollment.status == EnrollmentStatus.PAUSED).correlate(Message)))


def _due_by(message: Message, now: datetime) -> datetime:
    """The latest time a message a task may send now can carry. An approved
    answer is dated a few minutes ahead on purpose (DISPATCH_GUARD)."""
    from app.services import reply_copilot  # noqa: PLC0415

    answer = message.origin == reply_copilot.ORIGIN
    return now + _DUE_SLACK + (reply_copilot.DISPATCH_GUARD if answer else timedelta(0))


def _moved_later(message: Message | None) -> bool:
    """Was this task's message given a later time after it was enqueued? Then
    another task, or a person, already decided about it."""
    return (message is not None and message.status is MessageStatus.SCHEDULED
            and message.scheduled_at is not None
            and _aware(message.scheduled_at) > _due_by(message, _now()))


def _refuse_bounced_address(session: Session, strategy: Strategy, lead: Lead, message: Message,
                            enrollment: SequenceEnrollment, now: datetime) -> str | None:
    """CANCEL an email to an address this account already had a permanent
    bounce for, from any of its strategies (engine.bounced_before). None to go
    on. Not a suppression: only this account's own mail is refused. A lookup
    error fails CLOSED."""
    if message.channel is not ChannelType.EMAIL:
        return None
    message_id = message.id
    try:
        bounced = engine.bounced_before(session, _owner_or_raise(session, strategy), lead)
    except Exception:
        logger.exception("bounced-address check failed for message %s -- deferred", message_id)
        session.rollback()
        message = session.get(Message, message_id)
        message.scheduled_at = now + CHECK_AGAIN
        message.error = "bounced-address check could not be run -- deferred (fails closed)"
        session.commit()
        return "deferred_bounce_check_unavailable"
    if not bounced:
        return None
    message.status = MessageStatus.CANCELLED
    message.error = (f"{engine.BOUNCED_BEFORE_ERROR_PREFIX}an earlier email from this account to "
                     "the same address came back, so nothing more is sent to it")
    _audit(session, strategy, lead, message, "blocked_bounced_address")
    session.commit()
    if enrollment.status is not EnrollmentStatus.STOPPED:
        engine.stop_enrollment(session, enrollment, reason=engine.STOP_BOUNCED_BEFORE)
    return "cancelled_bounced_address"


def _hold_other_country(session: Session, strategy: Strategy, lead: Lead, message: Message,
                        now: datetime) -> str | None:
    """HOLD an email to an address on another country's suffix than the lead,
    or than the strategy's locations when the lead has none; None to go on.

    Domain lookup has refused such a domain since GAP-LV-04, but only when it
    FINDS one: a lead that already had its address never went through it. Looked
    at again every day, so adding the country to the strategy releases it. An
    answer to somebody who wrote to us is not held."""
    from app.services import domain_lookup, reply_copilot  # noqa: PLC0415

    if message.channel is not ChannelType.EMAIL or message.origin == reply_copilot.ORIGIN:
        return None
    message_id = message.id
    try:
        other = domain_lookup.other_country(
            lead, domain_lookup.countries_for_lead(session, lead), email_only=True)
    except Exception:
        logger.exception("country check failed for message %s -- deferred", message_id)
        session.rollback()
        message = session.get(Message, message_id)
        message.scheduled_at = now + CHECK_AGAIN
        message.error = "country check could not be run -- deferred (fails closed)"
        session.commit()
        return "deferred_country_check_unavailable"
    if other is None:
        return None
    message.scheduled_at = now + COUNTRY_RECHECK
    message.error = f"{COUNTRY_ERROR_PREFIX}{other.text()}"[:2000]
    _audit(session, strategy, lead, message, "held_other_country",
           extra={"domain": other.domain, "known": list(other.known)})
    session.commit()
    return "held_other_country"


def _hold_unfit_lead(session: Session, strategy: Strategy, lead: Lead, message: Message,
                     now: datetime) -> str | None:
    """HOLD a cold, automatic first email to a lead with no company, a shared
    inbox or an address that is only the company's name
    (app/services/lead_hygiene.py); None to go on.

    Enrolment skips such a lead; this is for the ones queued before that rule,
    or changed since. Looked at again every day, so a corrected lead goes out.
    Text a person approved, or asked to send again, is their decision."""
    from app.services import first_touch_guard  # noqa: PLC0415

    if message.channel is not ChannelType.EMAIL or not first_touch_guard.is_first_touch(message):
        return None
    message_id = message.id
    try:
        problem = lead_hygiene.problem(lead) if lead_hygiene.enabled(session) else None
        if problem is None or _fixed_text(session, message) is not None:
            return None
    except Exception:
        logger.exception("lead check failed for message %s -- deferred", message_id)
        session.rollback()
        message = session.get(Message, message_id)
        message.scheduled_at = now + CHECK_AGAIN
        message.error = "lead check could not be run -- deferred (fails closed)"
        session.commit()
        return "deferred_lead_check_unavailable"
    message.scheduled_at = now + COUNTRY_RECHECK
    message.error = lead_hygiene.ERRORS[problem]
    _audit(session, strategy, lead, message, "held_unfit_lead", extra={"problem": problem})
    session.commit()
    return "held_unfit_lead"


def _defer_to_window(session: Session, strategy: Strategy, lead: Lead, message: Message,
                     window: tuple[int, int, bool], tz: str, now: datetime) -> None:
    """Move an email to the hours it may be sent in, on the FIRST day that has
    them. Looking further than that day for a better hour is what pushed mail
    due at 07:00 to the next day, every day (live: 100 of 100 sends)."""
    from app.services import send_time  # noqa: PLC0415

    opens = engine.next_window_slot(now, tz, window)
    local = opens.astimezone(ZoneInfo(tz))
    closes = local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(hours=window[1])
    message.scheduled_at = send_time.place(
        session, strategy, lead, message.channel, opens, window=window, spread_key=lead.id,
        now=now, horizon=closes - local)
    message.error = f"{WINDOW_ERROR_PREFIX}outside the sending hours where this person is"
    session.commit()


def _wait_for_contact_gap(session: Session, strategy: Strategy, lead: Lead, message: Message,
                          window: tuple[int, int, bool], tz: str, now: datetime) -> str | None:
    """DEFER an email to a person another sequence has just written to
    (app/services/contact_gap.py); None to go on, with this person locked until
    the caller commits its claim. A lookup error fails CLOSED."""
    if not contact_gap.applies_to(message):
        return None
    message_id = message.id
    try:
        if not contact_gap.days(session):
            return None
        owner_id = _owner_or_raise(session, strategy)
        contact_gap.lock(session, owner_id, lead)
        wait = contact_gap.decide(session, owner_id, lead, message, now)
    except Exception:
        logger.exception("contact gap check failed for message %s -- deferred", message_id)
        session.rollback()
        message = session.get(Message, message_id)
        message.scheduled_at = now + CHECK_AGAIN
        message.error = "contact gap check could not be run -- deferred (fails closed)"
        session.commit()
        return "deferred_contact_gap_unavailable"
    if wait is None:
        return None
    message.scheduled_at = engine.next_window_slot(wait.until, tz, window)
    message.error = wait.reason
    _audit(session, strategy, lead, message, contact_gap.AUDIT_DEFERRED,
           extra={"other_message": str(wait.other_message_id)})
    session.commit()
    return contact_gap.SEND_RESULT


def _render_stored_outbound(session: Session, strategy: Strategy, lead: Lead, message: Message,
                            stored: tuple[str | None, str]) -> OutboundMessage:
    """The text an earlier try stored, footer and signature included, with
    fresh headers. No model call. `_arm_unsubscribe_check` keeps the stored
    unsubscribe link when it is good and replaces it when it is not."""
    subject, body = stored
    subject, _footer, headers, token = _compliance_parts(session, strategy, lead, subject)
    message.unsubscribe_token = token
    return OutboundMessage(
        message_id=str(message.id), lead_id=str(lead.id), to_address=lead.email,
        subject=subject, body=body, headers=headers,
        thread_ref=_thread_ref_for_followup(session, message, headers),
        metadata=_html_twin(session, lead, message, body))


def _steps_given_up(session: Session, enrollment: SequenceEnrollment) -> set[int]:
    """Steps the follow-up sweep must not write again: the address was refused,
    the email may have gone out, or it already failed twice. One other failure
    is still recovered once. Without this a refused step was written, paid for
    and refused again after every follow-up delay."""
    failed: dict[int, int] = {}
    for step_no, error in session.execute(
            select(Message.step_no, Message.error).where(
                Message.sequence_id == enrollment.sequence_id,
                Message.lead_id == enrollment.lead_id,
                Message.status == MessageStatus.FAILED)).all():
        final = ((error or "").startswith(RECIPIENT_REFUSED)
                 or contact_gap.UNCONFIRMED_TEXT in (error or ""))
        failed[step_no] = failed.get(step_no, 0) + (2 if final else 1)
    return {step_no for step_no, weight in failed.items() if weight >= 2}


#: Start of SmtpChannel's text for an address the server would not take, with
#: the code it gave. A row without a code was stored before the reason was, and
#: may have been our own quota, so it counts as one ordinary failure.
RECIPIENT_REFUSED = "recipient refused: "


def _give_up_transaction(session: Session) -> None:
    """After a database error nothing can be read or written until the
    transaction is given up. Skipping this is what left emails in "sending":
    the handler's own commit raised PendingRollbackError."""
    try:
        session.rollback()
    except SQLAlchemyError as exc:
        logger.warning("send_rollback_failed error=%s", type(exc).__name__)
        session.invalidate()


def _settled(session: Session, step):
    """Run `step`, which records what happened to a send, and once more on a
    fresh connection when the database dropped it. `step` must read its rows by
    id. A second failure is raised: the row then stays in "sending" and is
    listed for the owner (interrupted_sends), never sent again by itself."""
    try:
        return step()
    except SQLAlchemyError as exc:
        logger.warning("send_result_not_stored error=%s -- trying once more", type(exc).__name__)
        _give_up_transaction(session)
        return step()


def _is_passing_fault(exc: Exception) -> bool:
    """A limit or an outage of ours: it says nothing about this message, so it
    waits and does not use up one of its tries."""
    from app.integrations.plumbing import CircuitOpenError, RateLimitExceeded  # noqa: PLC0415
    from app.services.usage_meter import BudgetExceededError  # noqa: PLC0415

    return isinstance(exc, (CircuitOpenError, RateLimitExceeded, BudgetExceededError,
                            OperationalError, InterfaceError, PendingRollbackError))


def _after_exception(session: Session, message_id: uuid.UUID, exc: Exception, now: datetime, *,
                     handed_over: bool, fit) -> bool:
    """Record a send that raised. True when the email may have gone out: it is
    FAILED, for the owner to decide, and the task must not run again.

    Before the hand-over nothing was transmitted, so it is tried again later
    (interrupted_sends.back_off). After it, only two things prove that: the
    channel never reached the service, or the service answered with a refusal."""
    import httpx  # noqa: PLC0415

    from app.integrations.plumbing import CircuitOpenError, RateLimitExceeded  # noqa: PLC0415

    message = session.get(Message, message_id)
    if message is None:
        return False
    text = f"{type(exc).__name__}: {exc}"[:1500]
    if isinstance(exc, SQLAlchemyError):      # its text quotes the row it was writing (R-S5)
        text = f"{type(exc).__name__}: the database could not be reached or refused the change"
    not_sent = isinstance(exc, (CircuitOpenError, RateLimitExceeded, NotImplementedError,
                                httpx.ConnectError, httpx.ConnectTimeout)) or (
        isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < 500)
    if handed_over and message.channel is ChannelType.EMAIL and not not_sent:
        message.status = MessageStatus.FAILED
        message.error = (f"{text} -- the mail service {contact_gap.UNCONFIRMED_TEXT}, so "
                         "it is not resent automatically; check the mailbox's Sent folder")
        session.commit()
        return True
    if _is_passing_fault(exc):
        message.status = MessageStatus.SCHEDULED
        message.scheduled_at = fit(now + CHECK_AGAIN)
        message.error = text
        session.commit()
        return False
    interrupted_sends.back_off(session, message, text, now, fit=fit)
    return False


def _record_failed(session: Session, message_id: uuid.UUID, result, account, now: datetime, *,
                   fit) -> str:
    """Record what the channel answered when it did not send."""
    message, raw = session.get(Message, message_id), result.raw or {}
    if raw.get("mailbox_unusable") and isinstance(account, CustomSmtpAccount):
        # Bad credentials are the MAILBOX's fault: take it out of rotation so
        # it stops being the least-used pick; the message stays due, uses up no
        # try, and the next dispatch picks another mailbox.
        session.get(CustomSmtpAccount, account.id).is_active = False
        logger.warning("smtp_mailbox_deactivated mailbox_id=%s reason=credentials_rejected",
                       account.id)
        message.status = MessageStatus.SCHEDULED
        message.error = f"{_SMTP_SEND_FAILED}{result.error}"
        session.commit()
        return "failed_transient"
    if result.permanent_failure:
        message.status = MessageStatus.FAILED
        message.error = result.error
        session.commit()
        if raw.get("dead_address"):
            # The same event as a delivery notice a minute later: the lead is
            # dropped, its sequences stop, the campaign's bounce rate counts it.
            engine.record_bounce(session, session.get(Lead, message.lead_id), message,
                                 meta={"status": raw["dead_address"], "source": "smtp_refused"})
        return "failed_permanent"
    error = result.error or "the send failed"
    if isinstance(account, CustomSmtpAccount):
        # Marked so pick_account ranks this mailbox after healthy ones until
        # another mailbox takes the message (open_failures).
        error = f"{_SMTP_SEND_FAILED}{error}"
    interrupted_sends.back_off(session, message, error, now, fit=fit)
    return "failed_transient"


def _record_sent(session: Session, message_id: uuid.UUID, result, now: datetime, *,
                 outcome_source: str | None, email_verdict_tag: str | None) -> None:
    """The message is with its recipient: status, outcome, lead and audit row
    in one commit. Reads its rows by id, so it can run again after a dropped
    connection."""
    message = session.get(Message, message_id)
    if message is None:            # erased while it was being transmitted
        return
    lead = session.get(Lead, message.lead_id)
    unsubscribe_gate.clear_hold(message)
    message.status = MessageStatus.SENT
    message.sent_at = now
    message.provider_message_id = result.provider_message_id
    message.thread_ref = result.thread_ref
    message.rfc_message_id = result.rfc_message_id
    message.rfc_references = result.rfc_references
    if message.channel is ChannelType.PHONE:
        # "Sent" = the call was placed. What happened on it arrives on the
        # provider's webhook (app/api/calls.py).
        from app.services import phone_calls  # noqa: PLC0415

        call = phone_calls.call_for_message(session, message)
        if call is not None:
            call.provider_call_id = result.provider_message_id
            call.provider = (result.raw or {}).get("provider") or call.provider
            call.status = "ringing"
            # Voice twin: the live-control link for "Take over" (never shown).
            call.control_url = ((result.raw or {}).get("control_url") or None)
    sent_meta = {"step_no": message.step_no, "variant": message.variant}
    if outcome_source:
        sent_meta["source"] = outcome_source
    if email_verdict_tag:
        # F01: what the shield let this send through on -- the success metric
        # (bounces on verified sends) is measured on this tag. Absent when the
        # shield is off, so the meta stays byte-identical to before.
        sent_meta["email_verdict"] = email_verdict_tag
    # GAP-LI-06: LinkedIn tasks are queued for the user to send manually; the
    # OutcomeEvent.SENT for LinkedIn is written by linkedin_tasks.complete()
    # (outcome done or replied) so analytics reflect actual delivery, not queuing.
    if message.channel is not ChannelType.LINKEDIN:
        session.add(Outcome(lead_id=lead.id, message_id=message.id,
                            event=OutcomeEvent.SENT,
                            channel=message.channel.value,
                            meta_json=sent_meta))
    if lead.status in (LeadStatus.VERIFIED, LeadStatus.FLAGGED):
        lead.status = LeadStatus.CONTACTED
    # Feature Group 9: the region, regime and checks behind this send, in the
    # same commit as the send itself.
    _audit(session, session.get(Strategy, lead.strategy_id), lead, message, "sent")
    session.commit()


def _advance_sequence(session: Session, message_id: uuid.UUID, now: datetime) -> None:
    """Schedule the next step, unless a try that lost its connection already
    had."""
    message = session.get(Message, message_id)
    if message is None or session.execute(
            select(Message.id).where(Message.sequence_id == message.sequence_id,
                                     Message.lead_id == message.lead_id,
                                     Message.origin.is_(None),
                                     Message.status == MessageStatus.SCHEDULED,
                                     Message.step_no > message.step_no).limit(1)).first():
        return
    engine.schedule_next_step(session, message, now=now)
