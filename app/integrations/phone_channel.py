"""PhoneChannel — Feature Group 6's implementation of OutreachChannel.

send() places ONE AI call through Vapi, falling back to ElevenLabs'
Conversational AI when Vapi is not configured or refuses the call. "Sent"
means the call was placed; what happened on it arrives later on the
provider's webhook (app/api/calls.py).

It re-checks suppression at the last moment (like WhatsApp and LinkedIn),
because a number on the do-not-contact list must never ring.

OutboundMessage.metadata carries everything the provider needs:
    {"call_id", "system_prompt", "first_message", "voicemail_text",
     "customer_name", "server_url", "server_secret",
     voice twin: "disclosure", "voicemail_disclosure", "owner_name",
     "voice_id", "voice_clone", "transfer_number"}

VOICE TWIN, THE LAST-MOMENT GUARD (docs/features/voice-twin.md): whatever the
metadata says, the first message and the voicemail are re-checked here to OPEN
with the AI disclosure and recording notice, and the system prompt to START
with the identity rules. An invalid or missing disclosure in the metadata is
replaced by the generic one -- a call never goes out without it.

ElevenLabs takes those words only as per-call overrides, which its agent
must allow (Security tab; off by default). So before an ElevenLabs call the
agent's override settings are read (voice_providers.require_overrides) and
the call is refused, permanently and before anything is dialled, unless the
opening line and the script (and the voice, for a cloned voice) can be set.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.exceptions import ComplianceError
from app.db.models import Lead
from app.integrations import voice_providers
from app.integrations.outreach_base import (
    InboundMessage,
    OutboundMessage,
    OutreachChannel,
    SendResult,
    register_channel,
)
from app.integrations.voice_providers import VoiceProviderError


@register_channel
class PhoneChannel(OutreachChannel):
    channel = "phone"
    provider = "ai_voice"

    def __init__(self, session: Session, vapi=None, eleven=None):
        self.session = session
        self.vapi = vapi
        self.eleven = eleven

    def _guard(self, message: OutboundMessage) -> None:
        from app.workers.lead_tasks import is_suppressed  # noqa: PLC0415

        # OutboundMessage.lead_id is a STRING (the send path builds it with
        # str(lead.id)); the Uuid column needs a UUID on SQLite. PostgreSQL
        # accepts the string, which is how this class of bug hides -- see
        # app/workers/tasks.py::_pk.
        lead = self.session.get(Lead, uuid.UUID(str(message.lead_id))) \
            if message.lead_id else None
        if lead is not None and is_suppressed(self.session, lead.email, lead.phone,
                                              linkedin=lead.linkedin_url):
            raise ComplianceError("lead is suppressed", compliance_code="SUPPRESSED")

    def _owner_names(self, message: OutboundMessage, meta: dict) -> tuple[str, ...]:
        """Every name the account owner goes by (H1): from the metadata AND
        from the database, so a call whose metadata lost them still filters
        "this is <owner>" out of what is said."""
        from app.services import notifications, voice_twin  # noqa: PLC0415

        names = list(meta.get("owner_names") or []) + [str(meta.get("owner_name") or "")]
        try:
            lead = self.session.get(Lead, uuid.UUID(str(message.lead_id))) \
                if message.lead_id else None
            owner = notifications.owner_of_lead(self.session, lead) if lead is not None else None
            if owner is not None:
                names += list(voice_twin.owner_names(self.session, owner))
        except Exception:  # noqa: BLE001 -- the metadata names still apply
            pass
        return tuple(n for n in names if n)

    @staticmethod
    def _disclosed(meta: dict, body: str | None, names: tuple[str, ...] = ()) -> dict:
        """Guard 1 + 2, enforced on the words that actually go to the provider."""
        from app.services import voice_twin  # noqa: PLC0415

        opening = meta.get("disclosure")
        if not voice_twin.valid_opening(opening):
            opening = voice_twin.GENERIC_OPENING
        vm_opening = meta.get("voicemail_disclosure")
        if not voice_twin.valid_voicemail_opening(vm_opening):
            vm_opening = voice_twin.GENERIC_VOICEMAIL_OPENING
        voicemail = meta.get("voicemail_text")
        owner = voice_twin.clean_name(meta.get("owner_name")) or "the seller"
        clone = bool(meta.get("voice_clone") and meta.get("voice_id"))
        return {
            "first_message": voice_twin.enforce_opening(meta.get("first_message") or body,
                                                        opening, names),
            "voicemail_message": (voice_twin.enforce_opening(voicemail, vm_opening, names)
                                  if voicemail else None),
            "system_prompt": voice_twin.ensure_identity_rules(
                meta.get("system_prompt") or "", owner, clone=clone,
                can_transfer=bool(meta.get("transfer_number"))),
            "voice_id": meta.get("voice_id") if clone else None,
            "voice_is_clone": clone,
            "transfer_number": meta.get("transfer_number") or None,
        }

    def send(self, message: OutboundMessage, *, capped_provider_only: bool = False) -> SendResult:
        """Place the call. Vapi first, then ElevenLabs when Vapi raised a
        provider error -- unless `capped_provider_only`, which ONLY the
        automatic dialler sets: then Vapi alone is asked and nothing fails
        over. Two reasons: a failover after an error that may have queued the
        call rings one person twice, and Vapi is the only provider whose
        request carries a maximum duration (`maxDurationSeconds`).

        `self.worst_outcome` is the worst thing any provider asked in this
        call did (see `_OUTCOME_ORDER`), also when an exception leaves this
        method: the exception is the LAST failure, not the worst."""
        meta = message.metadata or {}
        self.worst_outcome = NOTHING_SENT
        self._guard(message)
        kwargs = dict(to_number=message.to_address, customer_name=meta.get("customer_name"),
                      server_url=meta.get("server_url") or "",
                      server_secret=meta.get("server_secret"),
                      metadata={"call_id": meta.get("call_id"), "lead_id": message.lead_id,
                                "message_id": message.message_id},
                      **self._disclosed(meta, message.body, self._owner_names(message, meta)))
        errors = []
        providers = (self.vapi,) if capped_provider_only else (self.vapi, self.eleven)
        for provider in providers:
            if provider is None or (provider is self.eleven and not getattr(provider, "can_call", False)):
                continue
            dialling = False
            try:
                if isinstance(provider, voice_providers.ElevenLabsClient):
                    voice_providers.require_overrides(
                        provider, voice_providers.overrides_needed(kwargs["voice_id"]))
                dialling = True
                data = provider.create_call(**kwargs)
                return SendResult(ok=True, provider_message_id=data.get("id"),
                                  raw={"provider": provider.provider, **data})
            except VoiceProviderError as exc:
                errors.append(f"{provider.provider}: {exc}")
                # A check made BEFORE the dial (the agent-settings lookup)
                # rang nobody, whatever its error was.
                self._saw(outcome_of(exc) if dialling else NOTHING_SENT)
                if provider is self.vapi and self.eleven is not None and \
                        getattr(self.eleven, "can_call", False):
                    continue        # to ElevenLabs, unless `providers` is Vapi alone
                return SendResult(ok=False, error="; ".join(errors),
                                  permanent_failure=exc.permanent,
                                  raw=_failure_raw(self.worst_outcome))
            except Exception as exc:
                # Not handled here (unchanged); only remembered, so a caller
                # reading `worst_outcome` is not told less than happened.
                if dialling:
                    self._saw(transport_outcome(exc))
                raise
        return SendResult(ok=False, permanent_failure=True,
                          raw=_failure_raw(self.worst_outcome),
                          error="; ".join(errors) or "no voice provider configured")

    def _saw(self, outcome: str) -> None:
        self.worst_outcome = max(self.worst_outcome, outcome, key=_OUTCOME_ORDER.index)

    def fetch_replies(self, since: datetime | None = None) -> list[InboundMessage]:
        return []   # results arrive on the provider webhook

    def status(self, provider_message_id: str) -> dict:
        return {"provider_call_id": provider_message_id}

    def health_check(self) -> bool:
        return self.vapi is not None or (self.eleven is not None and self.eleven.can_call)


#: What a failed create-call did, for a caller that must never ring one
#: person twice (the automatic dialler; MEMORY M-71's rule for a send):
#:   NOTHING_SENT  no request left this process -- nobody can have been rung
#:   REJECTED_US   the request left and the provider refused the ACCOUNT, not
#:                 the call: a rejected key (401, 403), no credit (402), a
#:                 rate limit (429). Nothing was placed.
#:   REFUSED       the request left and the provider ANSWERED no to this
#:                 request (any other 4xx: a number it will not dial)
#:   UNKNOWN       the request left and nobody can say whether a call was
#:                 placed: a lost reply, a 5xx (a gateway can time out after
#:                 the provider queued the call), or the provider's own
#:                 "started but did not confirm" (`maybe_placed`)
NOTHING_SENT, REJECTED_US, REFUSED, UNKNOWN = ("nothing_sent", "rejected_us", "refused",
                                               "unknown")
_OUTCOME_ORDER = (NOTHING_SENT, REJECTED_US, REFUSED, UNKNOWN)       # the worst one wins
#: HTTP statuses that are about us, not about the number.
ACCOUNT_STATUSES = frozenset({401, 402, 403, 429})


def transport_outcome(exc: BaseException) -> str:
    """A raw `httpx` error from a create-call. Both clients POST outside
    `voice_providers._transport()`, so this is what a real time-out or a
    refused connection arrives as. A connection that never opened, or that
    was never handed out by the pool, wrote nothing; anything later (the
    request or the reply was in flight) is UNKNOWN."""
    import httpx  # noqa: PLC0415

    before_the_request = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout,
                          httpx.UnsupportedProtocol, httpx.InvalidURL)
    if isinstance(exc, VoiceProviderError):
        return outcome_of(exc)
    return NOTHING_SENT if isinstance(exc, before_the_request) else UNKNOWN


def outcome_of(exc: VoiceProviderError) -> str:
    """NOTHING_SENT, REFUSED or UNKNOWN for a provider error (see above)."""
    import httpx  # noqa: PLC0415

    if getattr(exc, "maybe_placed", False):
        return UNKNOWN
    if exc.status is not None:
        if exc.status >= 500:
            return UNKNOWN
        return REJECTED_US if exc.status in ACCOUNT_STATUSES else REFUSED
    if isinstance(exc.__cause__, (httpx.HTTPError, httpx.InvalidURL)):
        return transport_outcome(exc.__cause__)       # wrapped by `_transport()`
    # No status and no transport error: raised by our own check before any
    # request (agent not configured, an override the agent does not allow).
    return NOTHING_SENT


def _failure_raw(outcome: str) -> dict:
    return {"outcome": outcome, **({"outcome_unknown": True} if outcome == UNKNOWN else {})}
