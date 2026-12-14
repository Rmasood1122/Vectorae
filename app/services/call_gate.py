"""The ONE gate list for an AI call that is not a sequence step.

Two callers place such a call: "Call now" (`POST /leads/{lead_id}/call`) and
the automatic dialler (`app/services/auto_dialler.py`). Until 2026-12-14 the
list lived in the router, where a second caller could not reach it; a rule
held in a route is enforced for one caller only (MEMORY M-93). It lives here
now, and both callers dial only through `place`.

WHAT IS CHECKED, in this order (`CHECKS`):
  customer_no_calls   an imported customer is never called (local business)
  ai_concealment      the brief asks the AI to hide that it is an AI
  calling_off         `phone_calling_enabled` is off
  calls_paused        a disclosure incident paused this account's AI calls
  plan_not_entitled   the account's plan does not carry the phone channel
  no_number           the lead has no dialable number
  suppressed          the contact is on the suppression list
  excluded            the account's own exclusion list (Guardrails Studio)
  left_company        the person is confirmed to have left that company
  opted_out_earlier   the person opted out under an earlier record
  no_consent          `phone_calls.consent_ok` -- recorded consent, while
                      `phone_require_consent` is on
  no_provider         no voice provider is configured
then, in `place`: the account's daily call slot (`reserve_call_slot`, the one
counter shared by every path), the script and voicemail (`prepare_call`,
which forces the AI disclosure), and the dial through `PhoneChannel.send`,
whose own guard re-checks suppression at the last moment (R-L1).

WHAT "Call now" DELIBERATELY SKIPS and the dialler adds itself: the lead's
local send window and daily send approval (a person pressed the button, on
purpose), and the claim check of the script. `place(automatic=True)` runs the
script through the same claim check and forbidden-phrase check the sequence
phone step gets (`verify_script`, shared with `outreach_tasks`); the window,
the approval and the dialler's own refusals are in `auto_dialler`.

Statuses and sentences are the ones the route has always answered: moving
the list did not change a response.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.exceptions import ComplianceError
from app.core.logging import get_logger
from app.db.models import Call, Lead, Message, Strategy, User

logger = get_logger("services.call_gate")

#: Which side of a refusal a check belongs to: something about the ACCOUNT
#: (true for every lead of it) or about this LEAD.
ACCOUNT, LEAD = "account", "lead"


class CallRefused(Exception):
    """A gate refused the call. Nothing was reserved, written or dialled."""

    def __init__(self, code: str, status_code: int, detail):
        super().__init__(code)
        self.code = code
        self.status_code = status_code
        self.detail = detail


#: What happened to a call that was not placed (`CallNotPlaced.outcome`).
#: Only NOTHING_SENT says nobody can have been rung AND nobody was asked.
NOTHING_SENT, REJECTED_US, REFUSED, UNKNOWN = ("nothing_sent", "rejected_us", "refused",
                                               "unknown")
_WORST = (NOTHING_SENT, REJECTED_US, REFUSED, UNKNOWN)


class CallNotPlaced(Exception):
    """Every gate passed and the call still was not placed.

    `outcome` (set for an automatic call; "Call now" does not use it):
      NOTHING_SENT  it failed before any request left this process: the
                    script could not be written or was refused, the spend cap
                    stopped the model call, the provider could not be reached
                    at all. Nobody was rung.
      REJECTED_US   the request left and the provider refused the ACCOUNT
                    (401, 402, 403, 429). Nobody was rung, and it says
                    nothing about this lead.
      REFUSED       the request left and the provider answered no to THIS
                    request (any other 4xx). Nobody was rung; asking again
                    would get the same answer.
      UNKNOWN       the request left and nobody can say: a call MAY be
                    ringing. A caller that must not ring a person twice never
                    retries (`outcome_unknown` is True).
    `lead_fault` marks a NOTHING_SENT refusal that is about THIS lead's call
    (a forbidden phrase in its script, a suppression found at the last
    moment) as opposed to an outage on our side or the provider's.
    """

    def __init__(self, code: str, detail: str, *, outcome_unknown: bool = False,
                 call_id: uuid.UUID | None = None, outcome: str | None = None,
                 lead_fault: bool = False):
        super().__init__(code)
        self.code = code
        self.status_code = 502
        self.detail = detail
        self.outcome_unknown = outcome_unknown
        self.call_id = call_id
        self.outcome = outcome or (UNKNOWN if outcome_unknown else NOTHING_SENT)
        self.lead_fault = lead_fault


@dataclass(frozen=True)
class Check:
    code: str
    scope: str
    run: Callable[[Session, User, Lead, str], CallRefused | None]


def _customer(db: Session, owner: User, lead: Lead, brief: str) -> CallRefused | None:
    from app.services import local_business  # noqa: PLC0415

    refusal = local_business.channel_refusal(lead, "phone")
    return CallRefused("customer_no_calls", 409, refusal) if refusal else None


def _concealment(db: Session, owner: User, lead: Lead, brief: str) -> CallRefused | None:
    from app.services import voice_twin  # noqa: PLC0415

    # Voice twin guard 2: a brief that tells the AI to hide that it is an AI
    # is refused, with the reason.
    try:
        voice_twin.refuse_concealment(brief, voice_twin.owner_names(db, owner.id))
    except voice_twin.VoiceTwinError as exc:
        return CallRefused("ai_concealment", exc.status_code, exc.detail)
    return None


def _calling_on(db: Session, owner: User, lead: Lead, brief: str) -> CallRefused | None:
    from app.services import system_settings  # noqa: PLC0415

    if not system_settings.get(db, "phone_calling_enabled"):
        return CallRefused("calling_off", 409, "AI calling is disabled by the administrator")
    return None


def _not_paused(db: Session, owner: User, lead: Lead, brief: str) -> CallRefused | None:
    from app.services import voice_twin  # noqa: PLC0415

    if voice_twin.calls_paused(db, owner.id):
        return CallRefused("calls_paused", 409,
                           "AI calls are paused after a disclosure incident -- read "
                           "the transcript and resume them in Settings > Voice")
    return None


def _plan(db: Session, owner: User, lead: Lead, brief: str) -> CallRefused | None:
    from app.core.plans import (  # noqa: PLC0415
        PlanLimitExceeded,
        check_send_channel,
        plan_limit_response,
    )

    try:  # Scale by plan, Growth when an administrator allowed it
        check_send_channel(owner, "phone")
    except PlanLimitExceeded as exc:
        return CallRefused("plan_not_entitled", 402, plan_limit_response(exc))
    return None


def _number(db: Session, owner: User, lead: Lead, brief: str) -> CallRefused | None:
    from app.services import phone_calls  # noqa: PLC0415

    if not phone_calls.e164(lead.phone):
        return CallRefused("no_number", 422, "this lead has no dialable phone number")
    return None


def _suppression(db: Session, owner: User, lead: Lead, brief: str) -> CallRefused | None:
    from app.workers.lead_tasks import is_suppressed  # noqa: PLC0415

    if is_suppressed(db, lead.email, lead.phone, linkedin=lead.linkedin_url):
        return CallRefused("suppressed", 409, "this contact is on the suppression list")
    return None


def _exclusions(db: Session, owner: User, lead: Lead, brief: str) -> CallRefused | None:
    # F05 Guardrails Studio: a call placed here does not pass through
    # send_message_impl, so the account's exclusion lists are checked here
    # too (no-op while guardrails_enabled is off).
    from app.services import guardrails  # noqa: PLC0415

    if guardrails.send_block(db, lead, db.get(Strategy, lead.strategy_id)) is not None:
        return CallRefused("excluded", 409, "this contact is on your exclusion list")
    return None


def _departure(db: Session, owner: User, lead: Lead, brief: str) -> CallRefused | None:
    # F10 Champion Tracker: a person confirmed to have left the company this
    # lead was sourced at is never contacted through the old lead again (same
    # SAFETY GUARD as the send chokepoint; not behind the flag).
    from app.services import champion_tracker  # noqa: PLC0415

    if champion_tracker.departure_block(db, lead, db.get(Strategy, lead.strategy_id)):
        return CallRefused("left_company", 409,
                           "this person has left the company -- contact them at "
                           "their new company instead")
    return None


def _earlier_opt_out(db: Session, owner: User, lead: Lead, brief: str) -> CallRefused | None:
    from app.services import champion_tracker  # noqa: PLC0415

    if champion_tracker.derived_opt_out(db, lead, owner.id):
        return CallRefused("opted_out_earlier", 409,
                           "this person opted out under an earlier record")
    return None


def _consent(db: Session, owner: User, lead: Lead, brief: str) -> CallRefused | None:
    from app.services import phone_calls  # noqa: PLC0415

    if not phone_calls.consent_ok(db, lead):
        return CallRefused("no_consent", 409,
                           "no phone consent recorded for this lead -- record it first")
    return None


def _provider(db: Session, owner: User, lead: Lead, brief: str) -> CallRefused | None:
    from app.integrations import voice_providers  # noqa: PLC0415

    vapi, eleven = voice_providers.get_clients(db, owner.id)
    if vapi is None and not (eleven is not None and eleven.can_call):
        return CallRefused("no_provider", 503, "no AI voice provider is configured")
    return None


#: The list, in the order "Call now" has always answered in. A check removed
#: from here is removed for the route AND the dialler; there is no other copy.
CHECKS: tuple[Check, ...] = (
    Check("customer_no_calls", LEAD, _customer),
    Check("ai_concealment", ACCOUNT, _concealment),
    Check("calling_off", ACCOUNT, _calling_on),
    Check("calls_paused", ACCOUNT, _not_paused),
    Check("plan_not_entitled", ACCOUNT, _plan),
    Check("no_number", LEAD, _number),
    Check("suppressed", LEAD, _suppression),
    Check("excluded", LEAD, _exclusions),
    Check("left_company", LEAD, _departure),
    Check("opted_out_earlier", LEAD, _earlier_opt_out),
    Check("no_consent", LEAD, _consent),
    Check("no_provider", ACCOUNT, _provider),
)


def refusal(db: Session, owner: User, lead: Lead, brief: str, *,
            scope: str | None = None) -> CallRefused | None:
    """The first gate that refuses this call, or None. Reads only.

    `scope` narrows the list to the checks about the ACCOUNT or about the
    LEAD (the dialler reports the two separately); `place` always runs all
    of them. RAISES when a lookup fails: a caller either answers an error
    (the route) or counts the lead as refused (the dialler). It never dials.
    """
    for check in CHECKS:
        if scope is not None and check.scope != scope:
            continue
        refused = check.run(db, owner, lead, brief)
        if refused is not None:
            return refused
    return None


def verify_script(session: Session, strategy: Strategy, lead: Lead, call: Call, meta: dict,
                  message: Message | None = None) -> dict:
    """Feature A1 for a call: the script is spoken verbatim, so its claims are
    checked like an email's. Talking points with an unsupported claim are
    dropped and the system prompt is rebuilt from the checked script. Returns
    the metadata to dial with; rewrites `call.script_json`. No commit.

    Shared by the sequence phone step (`outreach_tasks._render_phone_outbound`)
    and the automatic dialler, so both speak a script checked the same way.
    """
    from app.services import claim_verification, phone_calls, voice_twin  # noqa: PLC0415

    script = dict(call.script_json or {})
    points = [p for p in (script.get("talking_points") or []) if isinstance(p, str)]
    fields = {"first_message": script.get("first_message"), "voicemail": script.get("voicemail"),
              "close": script.get("close")}
    fields.update({f"item:talking_point:{i}": p for i, p in enumerate(points)})
    checked = claim_verification.enforce(session, strategy=strategy, lead=lead, message=message,
                                         channel="phone", fields=fields)
    # Voice twin guard 1: whatever the claim check changed, the disclosure and
    # the recording notice still open the call (and the voicemail).
    opening = meta.get("disclosure")
    if not voice_twin.valid_opening(opening):
        opening = voice_twin.GENERIC_OPENING
    vm_opening = meta.get("voicemail_disclosure")
    if not voice_twin.valid_voicemail_opening(vm_opening):
        vm_opening = voice_twin.GENERIC_VOICEMAIL_OPENING
    names = tuple(meta.get("owner_names") or ()) + (str(meta.get("owner_name") or ""),)
    script["first_message"] = voice_twin.enforce_opening(
        checked["first_message"] or script.get("first_message"), opening, names)
    if checked["voicemail"]:
        checked["voicemail"] = voice_twin.enforce_opening(checked["voicemail"], vm_opening,
                                                          names)
    script["close"] = checked["close"]
    script["talking_points"] = [checked[f"item:talking_point:{i}"] for i in range(len(points))
                                if checked[f"item:talking_point:{i}"]]
    if checked["voicemail"] != script.get("voicemail"):
        script["voicemail"] = checked["voicemail"]
        call.voicemail_text = checked["voicemail"] or None
        # The pre-rendered audio says the unchecked text; never play it.
        call.voicemail_audio_url = None
    call.script_json = script
    return {**meta, "first_message": script["first_message"],
            "voicemail_text": call.voicemail_text,
            "system_prompt": phone_calls.system_prompt(script, lead, meta.get("identity"))}


def place(db: Session, owner: User, lead: Lead, brief: str, *,
          now: datetime | None = None, automatic: bool = False) -> Call:
    """Place ONE AI call to `lead` for `owner`, through every gate.

    Raises `CallRefused` when a gate refuses (nothing reserved or written)
    and `CallNotPlaced` when the gates passed and the call was not placed.
    Returns the Call row, `ringing`. Commits.

    `automatic=False` is "Call now": exactly what the route did before this
    module existed. `automatic=True` is a call no person asked for one by one
    (the dialler), which adds what a sequence phone step gets and the button
    does not: the script is claim-checked (`verify_script`) and checked for
    the account's forbidden phrases before the dial; the call row is dated
    `now`; a failure is classified (`CallNotPlaced.outcome`) and logged by
    its TYPE only; and after an UNKNOWN outcome the daily slot is kept and
    the call row is left as it is, because the call may have been placed.
    """
    from app.core.errors import public_detail  # noqa: PLC0415
    from app.integrations import voice_providers  # noqa: PLC0415
    from app.integrations.outreach_base import OutboundMessage  # noqa: PLC0415
    from app.integrations.phone_channel import PhoneChannel  # noqa: PLC0415
    from app.services import guardrails, phone_calls, usage_meter  # noqa: PLC0415

    refused = refusal(db, owner, lead, brief)
    if refused is not None:
        raise refused
    owner_id, lead_id = owner.id, lead.id
    vapi, eleven = voice_providers.get_clients(db, owner_id)
    if automatic and vapi is None:
        # An automatic call is placed through ONE provider and never fails
        # over, and only Vapi's request carries a maximum call duration --
        # what the dialler's budget holds a call in flight at.
        raise CallRefused("no_capped_provider", 503,
                          "automatic calls need Vapi: it is the only voice provider "
                          "whose calls carry a maximum duration")
    if not phone_calls.reserve_call_slot(db, owner_id, now=now):
        raise CallRefused("daily_limit_reached", 429, "daily AI call limit reached")

    strategy = db.get(Strategy, lead.strategy_id)
    call_id: uuid.UUID | None = None
    dialling = False
    channel = None
    try:
        # P0-5b: the call script is a model call, counted to the account.
        with usage_meter.user_scope(db, owner_id, "outreach"):
            call, meta = phone_calls.prepare_call(db, strategy, lead, brief, owner_id=owner_id)
            if automatic:
                if now is not None:
                    call.created_at = now
                meta = verify_script(db, strategy, lead, call, meta)
                banned = guardrails.send_copy_block(db, strategy, None,
                                                    call.script_json["first_message"])
                if banned:
                    raise guardrails.ForbiddenPhraseBlocked(banned)
        db.commit()
        call_id = call.id
        dialling = True
        channel = PhoneChannel(session=db, vapi=vapi, eleven=eleven)
        result = channel.send(OutboundMessage(
            message_id=str(uuid.uuid4()), lead_id=str(lead_id), to_address=call.to_number,
            body=call.script_json["first_message"], metadata=meta),
            **({"capped_provider_only": True} if automatic else {}))
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        if automatic:
            seen = getattr(channel, "worst_outcome", NOTHING_SENT)
            raise _automatic_failure(db, exc, dialling, call_id, owner_id, lead_id, now,
                                     seen) from exc
        phone_calls.release_call_slot(owner_id, now)
        why = public_detail(exc, "the voice provider returned an error",
                            event="api.call_now_failed", lead_id=str(lead_id))
        raise CallNotPlaced("not_placed", f"the call could not be placed: {why}",
                            call_id=call_id) from exc
    if not result.ok:
        # No classification on the result is read as the worst case.
        outcome = (result.raw or {}).get("outcome") or UNKNOWN if automatic else REFUSED
        if outcome == UNKNOWN:
            _mark_unknown(db, call_id, "provider did not answer")
        else:
            phone_calls.mark_send_failed(db, call, result.error or "call failed", owner_id, now)
        # The provider's own error text stays on the call record; the log
        # line carries ids only, and the caller says what happened, not the
        # provider's body.
        logger.warning("call_not_placed_provider_refused", call_id=str(call_id),
                       outcome_unknown=outcome == UNKNOWN,
                       **({"outcome": outcome} if automatic else {}))
        raise CallNotPlaced({UNKNOWN: "outcome_unknown", NOTHING_SENT: "not_placed",
                             REJECTED_US: "provider_rejected_account"}.get(
                                outcome, "provider_refused"),
                            "the call could not be placed: the voice provider refused it "
                            "(see the call record)",
                            outcome_unknown=outcome == UNKNOWN, call_id=call_id,
                            outcome=outcome)
    call.provider_call_id = result.provider_message_id
    call.provider = (result.raw or {}).get("provider") or call.provider
    call.status = "ringing"
    call.control_url = (result.raw or {}).get("control_url") or None
    db.commit()
    return call


def _mark_unknown(db: Session, call_id: uuid.UUID | None, why: str) -> None:
    """Note on the call row that its outcome is unknown. The row keeps its
    status (the provider's webhook settles it if a call was placed) and the
    daily slot is NOT given back."""
    call = db.get(Call, call_id) if call_id is not None else None
    if call is not None:
        call.error = f"outcome unknown: {why}"[:2000]
        db.commit()


def _automatic_failure(db: Session, exc: BaseException, dialling: bool,
                       call_id: uuid.UUID | None, owner_id: uuid.UUID, lead_id: uuid.UUID,
                       now: datetime | None, seen: str = NOTHING_SENT) -> CallNotPlaced:
    """Settle an automatic call that raised, and say what it was.

    Before the provider was asked (`dialling` False), or stopped by our own
    guard, or a connection that never opened: NOTHING_SENT -- the call row is
    marked failed and the daily slot comes back. Anything else raised while
    the provider was being asked: UNKNOWN -- the row and the slot are kept.
    Never milder than `seen`, the worst outcome the channel met on the way.

    Logs the exception's TYPE and ids only. Its text is never logged or
    returned: a database error quotes the row, which holds the number and the
    script (`public_detail` logs the text, so it is not used here).
    """
    from app.integrations import phone_channel  # noqa: PLC0415
    from app.services import guardrails, phone_calls  # noqa: PLC0415

    import httpx  # noqa: PLC0415

    ours = isinstance(exc, (ComplianceError, guardrails.ForbiddenPhraseBlocked))
    if not dialling or ours:
        outcome = NOTHING_SENT
    elif isinstance(exc, (httpx.HTTPError, httpx.InvalidURL)):
        outcome = phone_channel.transport_outcome(exc)
    else:
        outcome = UNKNOWN
    # `seen` is the worst thing the channel saw before this exception left
    # it: the exception is the LAST failure and may be milder than an earlier
    # one (a 5xx, then a refused connection). Never told less than happened.
    if seen in _WORST:
        outcome = max(outcome, seen, key=_WORST.index)
        ours = ours and outcome == NOTHING_SENT
    error_type = type(exc).__name__
    if outcome == UNKNOWN:
        _mark_unknown(db, call_id, error_type)
    elif call_id is not None:
        phone_calls.mark_send_failed(db, db.get(Call, call_id), f"not placed: {error_type}",
                                     owner_id, now)
    else:
        phone_calls.release_call_slot(owner_id, now)
    logger.warning("call_gate_automatic_call_not_placed", error_type=error_type,
                   outcome=outcome, lead_id=str(lead_id),
                   call_id=str(call_id) if call_id else None)
    code = {UNKNOWN: "outcome_unknown", REFUSED: "provider_refused",
            REJECTED_US: "provider_rejected_account"}.get(
                outcome, "lead_refused" if ours else "not_placed")
    return CallNotPlaced(code, "the call could not be placed", outcome=outcome,
                         outcome_unknown=outcome == UNKNOWN, call_id=call_id, lead_fault=ours)

