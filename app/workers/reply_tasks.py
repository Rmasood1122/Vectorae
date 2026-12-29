"""Feature 2 background work: classify one inbound reply.

  process_inbound_reply(reply_id)   dispatched the moment an InboundReply row
                                    is committed, from every channel that
                                    creates one (email polling, the WhatsApp
                                    webhook). LinkedIn replies happen in the
                                    user's own inbox; the user marks the task
                                    "replied" (app/services/linkedin_tasks.py)

On the `outreach` queue, with every other reply-path task: this is the same
work as routing a reply, it just answers a different question about it.

IDEMPOTENT BY CONSTRUCTION. A reply that already carries `classified_at` is
skipped -- a duplicate webhook delivery, a Celery redelivery after a lost
worker, or a manual re-enqueue costs nothing and cannot overwrite a draft the
user may already be editing. `force=True` is the deliberate override.

WHY THIS IS A TASK AND NOT INLINE. Classifying a reply is two model calls in
the worst case. Running that inside the webhook handler would hold the request
open for seconds and make Meta retry on timeout -- creating duplicate
replies to classify. The webhook stores the reply, routes it the way it always
did, and hands this off.
"""

import logging

from sqlalchemy.orm import Session

from app.db.base import SessionLocal
from app.db.models import InboundReply
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def process_inbound_reply_impl(session: Session, reply_id, force: bool = False) -> dict:
    """Classify one reply and persist the result.

    WHAT IT RETURNS. {"status": "classified"|"skipped"|"not_found"|"failed",
    "category": str|None}.

    WHAT IT NEVER RAISES. Anything reachable from a reply. classify_reply and
    apply both swallow their own failures; this adds the already-classified
    guard and turns a missing row into a status rather than an exception, so a
    retry of a deleted reply does not spin.
    """
    import uuid  # noqa: PLC0415

    from app.services import reply_intelligence  # noqa: PLC0415

    try:
        reply = session.get(InboundReply, uuid.UUID(str(reply_id)))
    except (ValueError, TypeError):
        logger.warning("reply intelligence: %r is not a reply id", reply_id)
        return {"status": "not_found", "category": None}
    if reply is None:
        return {"status": "not_found", "category": None}
    # P0-5b: every model call below is metered to the account that owns the
    # reply -- counted, never capped (it drives STOP / not-now handling).
    from app.services import usage_meter  # noqa: PLC0415

    with usage_meter.user_scope(session, _reply_owner(session, reply), "reply_handling"):
        # Part 1 Feature 1: the positive-reply label is a SEPARATE question with
        # its own idempotency marker (intent_at), so a reply classified before
        # that feature existed still gets a label on the next pass without
        # regenerating the draft the user may already be editing.
        from app.services import reply_intent  # noqa: PLC0415

        intent = reply_intent.classify_and_apply(session, reply, force=force)

        # Part 1 Feature 7: a "not now" is a DATE, not a dead end. Turning it into
        # a plan happens here, right after the label is decided, and never raises
        # -- a prospect who said "not now" must still be stored and routed exactly
        # as before if the plan cannot be made.
        from app.services import reengagement_memory  # noqa: PLC0415

        plan = reengagement_memory.plan_for_reply(session, reply)

    # F04 Reply Copilot: a grounded, claim-verified answer queued for a person.
    # Behind reply_copilot_enabled (default off): off = one settings read and a
    # return value identical to before. Its own idempotency (one draft per
    # reply, UNIQUE), so a redelivery or force=True never replaces a draft a
    # person may be editing. Never raises. Deliberately OUTSIDE the
    # reply_handling scope: it opens its own "reply_copilot" scope, which is
    # account-capped, and a nested scope would join (and be counted as) the
    # uncapped reply_handling one.
    from app.services import reply_copilot  # noqa: PLC0415

    copilot = (reply_copilot.draft_for_reply(session, reply)
               if reply_copilot.enabled(session) else None)

    # Run Pipeline v2 (docs/features/run-pipeline-v2-reply-scoring.md): sign
    # and score a draft that was JUST created, before a person sees it.
    # Behind reply_draft_scoring_enabled (default off), and read only when
    # Reply Copilot made a new draft -- so with either switch off nothing
    # here is entered and the return value is what it was. It approves and
    # sends nothing; an opt-out goes to the existing unsubscribe path.
    scoring = score_new_draft(session, reply, copilot)

    def _out(result: dict) -> dict:
        if copilot is not None:
            result["copilot"] = copilot
        if scoring is not None:
            result["copilot_score"] = scoring
        return result

    if reply.classified_at is not None and not force:
        return _out({"status": "skipped", "category": reply.reply_category,
                     "intent": intent["label"],
                     "reengagement_plan_id": str(plan.id) if plan else None})

    with usage_meter.user_scope(session, _reply_owner(session, reply), "reply_handling"):
        result = reply_intelligence.classify_reply(session, reply.id)
        if result.get("error"):
            return _out({"status": "failed", "category": None, "intent": intent["label"],
                         "reengagement_plan_id": str(plan.id) if plan else None})
        reply_intelligence.apply(session, reply, result)
    return _out({"status": "classified", "category": reply.reply_category,
                 "intent": intent["label"],
                 "reengagement_plan_id": str(plan.id) if plan else None})

def score_new_draft(session: Session, reply, copilot: dict | None) -> dict | None:
    """Sign and score the Reply Copilot draft this task just created.

    RETURNS None when there is nothing to do -- Reply Copilot is off, made no
    new draft, or `reply_draft_scoring_enabled` is off -- and otherwise a dict
    of codes and numbers only: {"status": "scored"|"skipped"|"failed",
    "outcome", "next_step", "problems", "naturalness", "signed",
    "unsubscribed", "draft"}.

    WHAT IT DOES, IN ORDER
      1. Signs the draft with the sender's name on record
         (reply_draft_score.with_signature) and stores the signed text, so
         what is scored is what the person will review. Only a draft still
         `pending`, by a conditional UPDATE: a draft someone already decided
         is never rewritten.
      2. Scores it (reply_draft_score.score), metered against the draft's
         owning account.
      3. `refused_opt_out` -> the EXISTING unsubscribe path
         (reply_draft_score.hand_to_unsubscribe -> sequence_engine.
         unsubscribe_lead) and the pending draft is discarded. Never a reply.
      4. Anything else -> the draft stays `pending` in the Reply Copilot
         queue, for a person. Passing approves nothing.

    WHAT IT NEVER DOES. Approve, queue or send: there is no call here that
    can (the verdict's `auto_send` is always False). A draft Reply Copilot's
    own auto-send already approved is not rewritten and not put to the model;
    only the opt-out gate is applied to it, which can only stop contact.

    NEVER RAISES: a failure is {"status": "failed"} and the reply is stored,
    routed and classified exactly as before."""
    import uuid  # noqa: PLC0415

    if not copilot or copilot.get("status") != "drafted" or not copilot.get("draft_id"):
        return None
    from app.services import reply_draft_score  # noqa: PLC0415

    try:
        if not reply_draft_score.enabled(session):
            return None
    except Exception:  # noqa: BLE001 -- an unreadable switch is off
        return None
    try:
        from datetime import datetime, timezone  # noqa: PLC0415

        from sqlalchemy import update  # noqa: PLC0415

        from app.db.models import Lead, ReplyDraft, Strategy  # noqa: PLC0415
        from app.services import reply_copilot, sender_identity  # noqa: PLC0415

        draft = session.get(ReplyDraft, uuid.UUID(str(copilot["draft_id"])))
        if draft is None or draft.reply_id != reply.id:
            return {"status": "skipped", "reason": "draft_not_found"}
        draft_id, owner_id = draft.id, draft.user_id
        strategy = (session.get(Strategy, draft.strategy_id)
                    if draft.strategy_id is not None else None)
        sender = (sender_identity.for_strategy(session, strategy) if strategy is not None
                  else sender_identity.SenderIdentity())
        pending = draft.status == reply_copilot.PENDING
        body = draft.draft_body
        signed = False
        if pending:
            wanted = reply_draft_score.with_signature(body, sender)
            if wanted != body:
                changed = session.execute(
                    update(ReplyDraft)
                    .where(ReplyDraft.id == draft_id, ReplyDraft.user_id == owner_id,
                           ReplyDraft.status == reply_copilot.PENDING)
                    .values(draft_body=wanted)
                    .execution_options(synchronize_session=False)).rowcount
                session.commit()
                session.refresh(draft)
                if changed == 1:
                    body, signed = wanted, True
                pending = draft.status == reply_copilot.PENDING

        verdict = reply_draft_score.score(
            inbound_subject=reply.subject, inbound_body=reply.body,
            draft_subject=draft.draft_subject, draft_body=body, sender=sender,
            offered_times=list((draft.grounding_json or {}).get("proposed_times") or []),
            classification=reply.classification, intent_label=reply.intent_label,
            # Not pending = already decided: no model call is spent on it.
            session=session if pending else None,
            owner_user_id=owner_id if pending else None)
        out = {"status": "scored", "outcome": verdict.outcome,
               "next_step": verdict.next_step, "problems": list(verdict.problems),
               "naturalness": verdict.naturalness, "signed": signed,
               "unsubscribed": False, "draft": "pending" if pending else "decided"}

        if verdict.outcome == reply_draft_score.REFUSED_OPT_OUT:
            lead = session.get(Lead, draft.lead_id)
            if lead is not None:
                out["unsubscribed"] = reply_draft_score.hand_to_unsubscribe(
                    session, lead, verdict, message_id=reply.message_id)
            discarded = session.execute(
                update(ReplyDraft)
                .where(ReplyDraft.id == draft_id, ReplyDraft.user_id == owner_id,
                       ReplyDraft.status == reply_copilot.PENDING)
                .values(status=reply_copilot.DISCARDED,
                        decided_at=datetime.now(timezone.utc))
                .execution_options(synchronize_session=False)).rowcount
            session.commit()
            if discarded == 1:
                out["draft"] = "discarded"
        # Ids, codes and numbers only (M-108).
        logger.info("reply draft scored: reply=%s draft=%s outcome=%s next_step=%s "
                    "signed=%s draft_state=%s", reply.id, draft_id, verdict.outcome,
                    verdict.next_step, signed, out["draft"])
        return out
    except Exception as exc:  # noqa: BLE001 -- see the docstring
        logger.warning("reply draft scoring failed for reply %s: %s",
                       getattr(reply, "id", None), type(exc).__name__)
        try:
            session.rollback()
        except Exception:  # noqa: BLE001
            pass
        return {"status": "failed", "reason": type(exc).__name__}


def _reply_owner(session: Session, reply):
    """The account a reply belongs to: its lead's owner, else the Gmail
    account it arrived in (unmatched email). None when neither is known."""
    try:
        if reply.lead_id is not None:
            from app.db.models import Lead  # noqa: PLC0415
            from app.services import notifications  # noqa: PLC0415

            lead = session.get(Lead, reply.lead_id)
            if lead is not None:
                return notifications.owner_of_lead(session, lead)
        import uuid  # noqa: PLC0415

        from app.db.models import GmailAccount  # noqa: PLC0415

        account = session.get(GmailAccount, uuid.UUID(str(reply.account_ref)))
        return account.user_id if account is not None else None
    except Exception:  # noqa: BLE001 -- attribution must never block a reply
        return None


@celery_app.task(name="app.workers.reply_tasks.process_inbound_reply")
def process_inbound_reply(reply_id: str, force: bool = False) -> dict:
    """Celery entry point. Safe to retry; see the module docstring."""
    session = SessionLocal()
    try:
        return process_inbound_reply_impl(session, reply_id, force=force)
    finally:
        session.close()


def enqueue(reply_id) -> bool:
    """Publish process_inbound_reply for `reply_id`.

    WHAT IT RETURNS. True when the job was published, False when the broker
    refused it.

    WHAT IT NEVER RAISES. Anything. This is called from inside webhook
    handlers that have already committed the reply and already routed it; a
    broker that is down must not turn a successfully stored reply into a 500
    and a provider retry. The reply simply goes unclassified.
    """
    try:
        process_inbound_reply.apply_async(args=[str(reply_id)], retry=False)
        return True
    except Exception:  # noqa: BLE001 -- see the docstring
        logger.exception("reply intelligence: could not enqueue reply %s", reply_id)
        return False


# --------------------------------------------------------------------------
# F04 Reply Copilot: send an approved answer THROUGH the chokepoint
# --------------------------------------------------------------------------


def send_reply_draft_impl(session: Session, message_id) -> str:
    """Send one approved Reply Copilot message via
    outreach_tasks.send_message_impl -- every gate applies (suppression,
    exclusions, Bounce Shield, consent, send window, caps, send review,
    forbidden phrases, one-click unsubscribe headers). Records the result on
    the draft. Inside the same `outreach` usage scope as every send."""
    import uuid  # noqa: PLC0415

    from app.db.models import Message, Sequence, Strategy  # noqa: PLC0415
    from app.services import reply_copilot, send_holds, usage_meter  # noqa: PLC0415
    from app.workers import outreach_tasks  # noqa: PLC0415

    mid = uuid.UUID(str(message_id))
    message = session.get(Message, mid)
    # Given a later time since: the dispatch sends it then. Not one that waits for
    # today's approval: the send path asks for that again.
    if outreach_tasks._moved_later(message) and not (message.error or "").startswith(
            send_holds.DAILY_APPROVAL_PREFIX):
        return "not_due"
    sequence = session.get(Sequence, message.sequence_id) if message else None
    strategy = session.get(Strategy, sequence.strategy_id) if sequence else None
    with usage_meter.owner_scope(session, strategy, "outreach"):
        result = outreach_tasks.send_message_impl(
            session, mid, outcome_source=reply_copilot.OUTCOME_SOURCE)
    reply_copilot.after_send_attempt(session, mid, result)
    return result


@celery_app.task(name="app.workers.reply_tasks.send_reply_draft", bind=True, max_retries=3)
def send_reply_draft(self, message_id: str) -> str:
    """Celery entry point. Retried on a transient failure like every send
    (send_message_impl leaves the row SCHEDULED, and its idempotency guards
    make a retry unable to double-send)."""
    session = SessionLocal()
    try:
        return send_reply_draft_impl(session, message_id)
    except Exception as exc:
        session.rollback()
        logger.exception("reply copilot: send failed for message %s -- retrying", message_id)
        raise self.retry(exc=exc, countdown=60)
    finally:
        session.close()


def enqueue_send(message_id) -> bool:
    """Publish send_reply_draft. Never raises: if the broker refuses, the
    message is still SCHEDULED and the beat dispatcher sends it once its
    dispatch guard has passed."""
    try:
        send_reply_draft.apply_async(args=[str(message_id)], retry=False)
        return True
    except Exception:  # noqa: BLE001 -- see the docstring
        logger.exception("reply copilot: could not enqueue send of message %s", message_id)
        return False


@celery_app.task(name="app.workers.reply_tasks.run_reengagement_memory")
def run_reengagement_memory() -> dict:
    """Part 1 Feature 7: the daily sweep over dated return visits.

    DAILY, not hourly: the unit of this feature is a day ("come back in
    March"), and nothing is made better by noticing at 03:00 rather than at
    06:00. It runs early enough that a plan coming due today is in the user's
    list before they start work.
    """
    from app.services import reengagement_memory  # noqa: PLC0415

    session = SessionLocal()
    try:
        return reengagement_memory.run_due(session)
    finally:
        session.close()
