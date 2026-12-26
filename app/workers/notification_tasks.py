"""The `notifications` queue: fan-out of event_bus events off the request path.

WHY A QUEUE OF ITS OWN
Push, Slack and webhook fan-out are small, latency-sensitive jobs -- a
reminder that arrives twenty minutes late is a reminder for a call already in
progress. On `default` they would queue behind the learning loop; on
`pipeline` behind a 144-step strategy build. A dedicated queue with its own
worker concurrency keeps them prompt whatever else the system is doing.

enqueue_event() is what request handlers call. If the broker is unreachable it
falls back to delivering inline rather than dropping the event: a notification
is best effort, but "Redis blipped" is not a reason to lose one.
"""

from __future__ import annotations

import logging
import uuid

from app.db.base import SessionLocal
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def _emit(user_id: str, event: str, kwargs: dict) -> dict:
    from app.services import event_bus  # noqa: PLC0415

    session = SessionLocal()
    try:
        return event_bus.emit(session, uuid.UUID(user_id), event, **kwargs)
    finally:
        session.close()


@celery_app.task(name="app.workers.notification_tasks.emit_event",
                 bind=True, max_retries=2)
def emit_event(self, user_id: str, event: str, kwargs: dict) -> dict:
    try:
        return _emit(user_id, event, kwargs)
    except Exception as exc:
        logger.exception("event %s for %s failed -- retrying", event, user_id)
        raise self.retry(exc=exc, countdown=30)


@celery_app.task(name="app.workers.notification_tasks.signup_alert",
                 bind=True, max_retries=2)
def signup_alert(self, event_id: str) -> dict:
    from app.services import signup_watch  # noqa: PLC0415

    session = SessionLocal()
    try:
        return signup_watch.alert_admins(session, event_id)
    except Exception as exc:
        logger.exception("sign-up alert %s failed -- retrying", event_id)
        raise self.retry(exc=exc, countdown=30)
    finally:
        session.close()


def enqueue_signup_alert(event_id) -> bool:
    """Queue the admin alert for one sign-up. Never raises; tests monkeypatch.

    Broker down: nothing is sent inline. The country lookup and the mail
    would then run on the sign-up request itself, and the sign-up is already
    listed under Admin > Sign-ups whatever happens here."""
    try:
        signup_alert.apply_async(args=[str(event_id)], retry=False)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not queue the sign-up alert for %s: %s", event_id,
                       type(exc).__name__)
        return False


@celery_app.task(name="app.workers.notification_tasks.onboarding_email",
                 bind=True, max_retries=3)
def onboarding_email(self, user_id: str) -> str:
    """Send the one-time onboarding email. Retries only a transport failure;
    send_once releases its claim first, and its once-only UPDATE makes a retry
    that races a duplicate harmless."""
    from app.services import onboarding_email as onboarding_svc  # noqa: PLC0415
    from app.services.email_sender import EmailSendError  # noqa: PLC0415

    session = SessionLocal()
    try:
        return onboarding_svc.send_once(session, user_id)
    except EmailSendError as exc:
        logger.warning("onboarding email for %s failed -- retrying", user_id)
        raise self.retry(exc=exc, countdown=120)
    finally:
        session.close()


def enqueue_onboarding_email(user_id) -> bool:
    """Queue the onboarding email for one freshly verified account.

    Never raises; tests monkeypatch. Broker down: nothing is sent inline,
    because the caller is the verification-link redirect and a slow mail
    relay must not hold that page. The account keeps
    onboarding_email_sent_at NULL, and the hourly sweep below
    (onboarding_email_catch_up, beat entry `onboarding-email-catch-up`) sends
    it -- as it does when the worker was down or the task above ran out of
    retries. The sweep only reaches accounts verified within
    onboarding_email.CATCH_UP_WINDOW; after that an admin sends it from
    Admin > Users (POST /admin/users/{user_id}/onboarding-email)."""
    try:
        onboarding_email.apply_async(args=[str(user_id)], retry=False)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not queue the onboarding email for %s: %s", user_id,
                       type(exc).__name__)
        return False


@celery_app.task(name="app.workers.notification_tasks.onboarding_email_catch_up")
def onboarding_email_catch_up() -> dict:
    """Hourly: send the onboarding email to recently verified accounts that
    never got it (onboarding_email.catch_up). No retries -- failures are
    isolated per account inside the sweep, and the next hour is the retry."""
    from app.services import onboarding_email as onboarding_svc  # noqa: PLC0415

    session = SessionLocal()
    try:
        return onboarding_svc.catch_up(session)
    finally:
        session.close()


def _with_session(work):
    session = SessionLocal()
    try:
        return work(session)
    finally:
        session.close()


@celery_app.task(name="app.workers.notification_tasks.mailbox_plan_mail")
def mailbox_plan_mail(change_id: str) -> dict:
    """Email the owner and the admins about one saved mailbox plan. No
    retries: product_mail_sweep picks up whatever this did not send."""
    from app.services import mailbox_plan  # noqa: PLC0415

    return _with_session(lambda db: mailbox_plan.notify(db, change_id))


@celery_app.task(name="app.workers.notification_tasks.product_update_mail")
def product_update_mail() -> dict:
    """One batch of published product updates; queues the next batch while
    there is one, a minute apart, so other jobs run in between."""
    from app.services import product_updates  # noqa: PLC0415

    result = _with_session(product_updates.deliver)
    if result["more"] and result["sent"]:
        enqueue_mail(product_update_mail, countdown=60)
    return result


@celery_app.task(name="app.workers.notification_tasks.product_mail_sweep")
def product_mail_sweep() -> dict:
    """Hourly (beat entry `product-mail-sweep`): feedback requests that are
    due, plan emails that were never sent, and undelivered product updates."""
    from app.services import feedback_email, mailbox_plan  # noqa: PLC0415

    return {"feedback": _with_session(feedback_email.send_due),
            "plans": _with_session(mailbox_plan.sweep),
            "updates": product_update_mail()}


def enqueue_mail(task, *args, countdown: int = 0) -> bool:
    """Queue one of the three tasks above. Never raises; tests monkeypatch.
    Broker down: the hourly sweep sends it."""
    try:
        task.apply_async(args=list(args), countdown=countdown, retry=False)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not queue %s: %s", task.name, type(exc).__name__)
        return False


def enqueue_event(user_id, event: str, **kwargs) -> bool:
    """Queue one event_bus.emit. Returns True when queued, False when it had
    to be delivered inline. Never raises. Tests monkeypatch this."""
    try:
        emit_event.apply_async(args=[str(user_id), event, kwargs], retry=False)
        return True
    except Exception as exc:  # noqa: BLE001 -- broker down: deliver inline
        logger.warning("could not queue event %s (%s) -- delivering inline",
                       event, exc)
        try:
            _emit(str(user_id), event, kwargs)
        except Exception as inline_exc:  # noqa: BLE001
            logger.warning("inline delivery of %s failed: %s", event, inline_exc)
        return False
