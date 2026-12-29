"""Sequence endpoints — create, enroll, inspect (M3)."""

import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.metering import metered
from app.core.plans import (
    SEQUENCE_STEP_CAP, PlanLimitExceeded, check_plan_quantity, check_send_channel,
    plan_limit_response,
)
from app.core.rate_limiting import enforce_rate_limit
from app.db.base import get_db
from app.db.models import (
    ChannelType,
    EnrollmentStatus,
    LeadStatus,
    Product,
    Sequence,
    SequenceEnrollment,
    SequenceStep,
    SequenceStatus,
    Strategy,
    User,
    WhatsAppStepKind,
    WhatsAppTemplate,
    WhatsAppTemplateStatus,
)
from app.services import rbac, sequence_admin, sequence_launch, standing_enrollment
from app.services import sequence_engine as engine
from app.services.whatsapp_templates import TemplateError, _validate_variable_descriptions

logger = logging.getLogger(__name__)
router = APIRouter(tags=["sequences"])


def _owned_strategy(db: Session, strategy_id: uuid.UUID, current_user: User) -> Strategy:
    from app.db.models import Workspace, WorkspaceMember  # noqa: PLC0415
    strategy = db.get(Strategy, strategy_id)
    if strategy is None:
        raise HTTPException(status_code=404, detail="strategy not found")
    product = db.get(Product, strategy.product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="strategy not found")
    # R-C4: User can access if they own the product's workspace OR are a member of it
    if product.user_id == current_user.id:
        return strategy
    # Check if current_user is a member of the workspace that owns this product
    ws = db.execute(select(Workspace).where(
        Workspace.owner_user_id == product.user_id)).scalar_one_or_none()
    if ws is None:
        raise HTTPException(status_code=404, detail="strategy not found")
    member_role = db.execute(select(WorkspaceMember.role).where(
        WorkspaceMember.workspace_id == ws.id,
        WorkspaceMember.user_id == current_user.id)).scalar_one_or_none()
    if member_role is None:
        raise HTTPException(status_code=404, detail="strategy not found")
    return strategy


def _owned_sequence(db: Session, sequence_id: uuid.UUID, current_user: User) -> Sequence:
    """404 with ONE message whether the id is unknown or another account's:
    two messages told a caller which sequence ids exist (review S-9)."""
    sequence = db.get(Sequence, sequence_id)
    try:
        if sequence is not None:
            _owned_strategy(db, sequence.strategy_id, current_user)
            return sequence
    except HTTPException:
        pass
    raise HTTPException(status_code=404, detail="sequence not found")


def _enforce_plan(user: User, channels, step_count: int) -> None:
    """402 when the account's plan does not cover this sequence.

    `channels` is every channel a step would send on (a step's own channel or
    the sequence's), `step_count` the number of steps. Checked at creation and
    again at every launch, so a sequence built on a higher plan cannot be
    launched after a downgrade. `user` is the data owner (in a workspace, the
    owner whose plan pays), which is what get_current_user returns here.
    """
    try:
        check_plan_quantity(user, "max_sequence_steps", step_count,
                            f"This sequence has {step_count} steps.")
        for channel in sorted({getattr(c, "value", c) for c in channels}):
            check_send_channel(user, channel)
    except PlanLimitExceeded as exc:
        raise HTTPException(status_code=402, detail=plan_limit_response(exc))


def _enforce_plan_for(db: Session, sequence: Sequence, user: User) -> None:
    steps = db.execute(
        select(SequenceStep).where(SequenceStep.sequence_id == sequence.id)
    ).scalars().all()
    _enforce_plan(user, [s.channel or sequence.channel for s in steps], len(steps))


class StepIn(BaseModel):
    step_no: int = Field(ge=1, le=SEQUENCE_STEP_CAP)
    template: str = Field(min_length=1, description="Messaging brief Claude personalizes per lead")
    variant: str = Field(default="A", max_length=20)
    delay_days: int = Field(default=3, ge=0, le=60, description="Wait after the previous step")
    # --- M4 Chunk 3: multi-channel steps ---------------------------------
    channel: ChannelType | None = Field(
        default=None, description="Overrides the sequence channel for this "
        "step (e.g. a WhatsApp follow-up inside an email sequence)")
    whatsapp_kind: WhatsAppStepKind | None = Field(
        default=None, description="WhatsApp steps only: 'template' (cold-"
        "capable) or 'text' (reply-handling, only sends inside an open 24h "
        "customer-service window)")
    whatsapp_template_id: uuid.UUID | None = None
    variable_mapping: dict[str, str] | None = Field(
        default=None, description="Per-variable fill sources: 'lead.<field>' "
        "or a free-text brief Claude fills from enrichment + messaging")
    # --- Engagement Hub, Feature 1 ---------------------------------------
    # NOT the same timer as delay_days. delay_days waits after this step
    # SENDS before the next one is scheduled; these two govern what happens
    # when the lead never replies to this step at all. See migration 0020.
    followup_enabled: bool = Field(
        default=True, description="Automatically follow up when this step "
        "gets no reply")
    followup_delay_hours: int = Field(
        default=72, ge=1, le=2160, description="Hours of silence after this "
        "step before the automatic follow-up fires (max 90 days)")
    # --- Feature Group 5 --------------------------------------------------
    linkedin_action: Literal["auto", "connect", "message", "inmail"] | None = Field(
        default=None, description="LinkedIn steps only: 'auto' (default) = "
        "message if connected, InMail for a Premium lead, else a connection "
        "request")


#: A booking link's host: dot-separated labels of letters, digits and hyphens,
#: ending in an alphabetic label ("calendly.com", "book.example.co.uk") or an
#: internationalised one in its ASCII form ("xn--p1ai").
_BOOKING_HOST = re.compile(r"(?:[a-z0-9-]+\.)+(?:[a-z]{2,}|xn--[a-z0-9-]+)", re.I)
_PUNYCODE = "xn--"


def _punycode_labels_decode(host: str) -> bool:
    """Every "xn--" label of `host` is real punycode for a non-ASCII name.
    A browser's URL parser refuses a host with one that is not."""
    for label in host.lower().split("."):
        if not label.startswith(_PUNYCODE):
            continue
        try:
            decoded = label[len(_PUNYCODE):].encode("ascii").decode("punycode")
            # The round trip through the standard library's IDNA codec also
            # refuses a name made of characters no host name may contain.
            if not decoded or decoded.isascii() or decoded.encode("idna") != label.encode():
                return False
        except (UnicodeError, ValueError):
            return False
    return True
BOOKING_URL_INVALID = ("booking_url must be a full web address starting with http:// or "
                       "https://, for example https://calendly.com/you/intro")


def booking_url_or_none(value: str | None) -> str | None:
    """`value` trimmed when it is a web address with a host; None for a blank.
    Raises ValueError otherwise.

    The email renderer keeps only links that match the sequence's booking_url
    (message_personalization.strip_foreign_links), so a stored value that is
    not a link silently leaves every email without one. No looser than the
    web form's own check (parseBookingUrl, CreateSequenceModal.tsx): http or
    https, no whitespace, a host with a dot, a usable port. Deliberately a
    little stricter on the host (no bare IP address, no percent sign), so
    nothing this accepts is something the form's URL parser refuses."""
    text = (value or "").strip()
    if not text:
        return None
    if any(ch.isspace() or not ch.isprintable() for ch in text):
        raise ValueError(BOOKING_URL_INVALID)
    if not re.match(r"https?://", text, re.I):
        raise ValueError(BOOKING_URL_INVALID)
    try:
        parts = urlsplit(text)
        host, _port = parts.hostname or "", parts.port     # .port raises on a bad one
    except ValueError:
        raise ValueError(BOOKING_URL_INVALID) from None
    if not _BOOKING_HOST.fullmatch(host) or not _punycode_labels_decode(host):
        raise ValueError(BOOKING_URL_INVALID)
    return text


class SequenceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    channel: ChannelType = ChannelType.EMAIL
    booking_url: str | None = Field(default=None, max_length=500)

    @field_validator("booking_url")
    @classmethod
    def _booking_url_is_a_web_address(cls, value: str | None) -> str | None:
        return booking_url_or_none(value)

    steps: list[StepIn] = Field(min_length=1, max_length=SEQUENCE_STEP_CAP)
    # Local business mode, Part B: "customers" = a win-back sequence for the
    # business's own opted-in customers (flag customer_winback_enabled).
    audience: Literal["prospects", "customers"] = Field(
        default="prospects",
        description="prospects (B2B leads, the default) or customers (win-back to "
                    "the business's own opted-in customers)")
    # --- Campaign duration (sequence-campaign-duration) --------------------
    campaign_duration_days: int | None = Field(
        default=None, ge=1, le=365,
        description="Optional: run this campaign for N days, then stop it "
                    "automatically (no more enrollment or sends). Omitted = "
                    "no limit. Can also be set on first enroll if left unset here.")
    # --- Standing sequence (docs/features/standing-sequence.md) ------------
    auto_enroll: bool = Field(
        default=False,
        description="Enroll this strategy's verified leads that are in no sequence "
                    "into this sequence automatically, a capped number per run, "
                    "until auto_enroll_days have passed. Email sequences only; "
                    "refused while Autopilot is on. Needs the two confirmation "
                    "fields below. One per strategy.")
    auto_enroll_days: int | None = Field(
        default=None, ge=1, le=standing_enrollment.MAX_DAYS,
        description="How many days automatic enrolment runs from now (default 30). "
                    "It bounds ENROLMENT only: people already enrolled keep "
                    "receiving their remaining steps after it.")
    # LEGAL GUARD (app/services/standing_enrollment.py): confirmed once here
    # and STORED, instead of on every enroll call. Optional in the schema so
    # a missing one gets the guard's own 422, not a bare "field required".
    auto_enroll_confirmed: bool | None = Field(
        default=None, description="Must be true when auto_enroll is true: you confirm a "
        "lawful basis to contact the leads it will enroll (text at GET "
        "/launch/standing-lawful-basis)")
    auto_enroll_text_version: str | None = Field(
        default=None, max_length=60,
        description="The version of the confirmation text you were shown")


class SequencePatch(BaseModel):
    """A PARTIAL sequence update: every field optional, nothing defaulted
    (the StepPatch rule -- a creation model here would be a PUT). `name` and
    `booking_url` are editable at any status; `auto_enroll` and its duration
    carry the standing-sequence rules, and the two confirmation fields are
    read when it is being switched ON or its end date changed."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    # booking_url is editable AT ANY STATUS, like a step's brief: the renderer
    # reads it at SEND time (message_personalization.strip_foreign_links keeps
    # only links that match it), so a correction reaches every message not yet
    # sent and nothing already delivered. Before this, a sequence created with
    # a wrong link -- or none -- sent every email with no booking link and
    # could not be corrected, nor deleted once it had sent (GAP-OUT-14).
    # Sent explicitly as null it CLEARS the link; absent from the body it is
    # left alone. model_dump(exclude_unset=True) is what tells the two apart.
    booking_url: str | None = Field(default=None, max_length=500)

    @field_validator("booking_url")
    @classmethod
    def _booking_url_is_a_web_address(cls, value: str | None) -> str | None:
        return booking_url_or_none(value)

    auto_enroll: bool | None = None
    auto_enroll_days: int | None = Field(default=None, ge=1,
                                         le=standing_enrollment.MAX_DAYS)
    auto_enroll_confirmed: bool | None = None
    auto_enroll_text_version: str | None = Field(default=None, max_length=60)


class StepOut(StepIn):
    model_config = ConfigDict(from_attributes=True)


class StepPatch(BaseModel):
    """A PARTIAL step update: every field optional, nothing defaulted.

    WHY NOT StepIn. StepIn is a creation body, so it carries defaults
    (variant "A", delay_days 3, followup_enabled True, followup_delay_hours
    72). PATCHing with it assigned every one of those to the row, so a caller
    who sent only `template` silently reset the step's delay to 3 days, its
    variant to A, its channel override to None, and both follow-up settings --
    which have their own endpoint (update_followup_settings) and were
    therefore clobbered from a route that never mentioned them. On the live
    sequence that would have pushed step 1 from delay_days 0 to 3.

    Here every field defaults to unset, and update_step assigns only what
    model_dump(exclude_unset=True) reports, so a field absent from the request
    body keeps the value it already had.
    """

    model_config = ConfigDict(from_attributes=True)

    # The cap is the APPEND path's own constant, not a second number: before
    # this, `POST /sequences/{id}/steps` refused a brief past
    # STEP_BRIEF_MAX_CHARS (GAP-OUT-10, after a 1,000,000-character one was
    # accepted) while this route had no cap at all -- so the web editor's
    # "edit brief" field took an unbounded brief into a LIVE sequence while
    # the identical-looking "add step" field refused it. The two paths write
    # the same column and must not disagree.
    template: str | None = Field(default=None, min_length=1,
                                 max_length=sequence_admin.STEP_BRIEF_MAX_CHARS,
                                 description="Messaging brief Claude personalizes per lead")
    variant: str | None = Field(default=None, max_length=20)
    delay_days: int | None = Field(default=None, ge=0, le=60)
    channel: ChannelType | None = None
    whatsapp_kind: WhatsAppStepKind | None = None
    whatsapp_template_id: uuid.UUID | None = None
    variable_mapping: dict[str, str] | None = None
    followup_enabled: bool | None = None
    followup_delay_hours: int | None = Field(default=None, ge=1, le=2160)
    linkedin_action: Literal["auto", "connect", "message", "inmail"] | None = None


class StepsAppend(BaseModel):
    steps: list[sequence_admin.NewStep] = Field(min_length=1, max_length=SEQUENCE_STEP_CAP)


class StepsReorder(BaseModel):
    """The sequence's EXISTING step numbers in their desired new order."""

    # min_length is 1, NOT 2. At 2, `{"order": [1]}` answered FastAPI's raw
    # `{"detail": [{"type": "too_short", ...}]}` envelope (M-21) instead of
    # the `{"error", "message"}` one these codes are documented in, so a
    # client reading `detail["error"]` raised TypeError on a list. The
    # permutation check answers instead -- and for a ONE-STEP sequence
    # `{"order": [1]}` is a valid permutation, so it is a 200 no-op, which is
    # the honest answer: the caller asked for the numbering it already has.
    # An EMPTY list is still refused here: it names no step at all, and the
    # permutation message would read as if the sequence were empty.
    order: list[int] = Field(min_length=1, max_length=SEQUENCE_STEP_CAP,
                             description="Every current step_no, each exactly once, in "
                                         "the order wanted: order[0] becomes step 1.")

    @field_validator("order")
    @classmethod
    def _within_the_cap(cls, value: list[int]) -> list[int]:
        for step_no in value:
            if step_no < 1 or step_no > SEQUENCE_STEP_CAP:
                raise ValueError(f"step numbers run from 1 to {SEQUENCE_STEP_CAP}")
        return value


#: API field name -> ORM attribute, where the two differ. The creation path
#: already maps this one (`variable_mapping_json=s.variable_mapping`); the
#: PATCH added in #301 did not, so `step.variable_mapping = ...` set a plain
#: Python attribute on the instance -- SQLAlchemy accepts that silently -- and
#: the value was never persisted at all.
STEP_FIELD_COLUMNS = {"variable_mapping": "variable_mapping_json"}


def _step_attr(field: str) -> str:
    return STEP_FIELD_COLUMNS.get(field, field)


#: Fields that change a step's SHAPE rather than its words. Editable only
#: before a sequence launches: a queued message was scheduled against this
#: step's channel, so switching it mid-flight would render an email step as
#: WhatsApp. The content fields are safe at any status -- see update_step.
STRUCTURAL_STEP_FIELDS = frozenset({
    "channel", "whatsapp_kind", "whatsapp_template_id", "linkedin_action",
})


class SequenceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    strategy_id: uuid.UUID
    name: str
    channel: ChannelType
    status: SequenceStatus
    booking_url: str | None
    steps: list[StepOut]
    audience: str = "prospects"
    campaign_ends_at: datetime | None = None
    auto_enroll: bool = False
    auto_enroll_confirmed_at: datetime | None = None
    auto_enroll_text_version: str | None = None
    # After this nobody NEW is enrolled; the sequence itself is not stopped.
    auto_enroll_ends_at: datetime | None = None
    # The last automatic enrolment run: when, why it enrolled nobody (null =
    # it enrolled), and how many it enrolled.
    auto_enroll_last_run_at: datetime | None = None
    auto_enroll_last_reason: str | None = None
    auto_enroll_last_enrolled: int | None = None
    # Eligible leads the pacing caps left for the next run (null = the last
    # run was refused before pacing).
    auto_enroll_last_held_back: int | None = None


class EnrollRequest(BaseModel):
    lead_statuses: list[LeadStatus] = Field(
        default=[LeadStatus.VERIFIED],
        description="Which leads to enroll; only `verified` is accepted "
                    "(sequence_engine.ENROLLABLE_STATUSES)",
    )
    # Enroll-leads picker: narrows enrollment to specific leads rather than
    # every matching lead. sequence_engine.enroll_leads already scopes the
    # query to `Lead.strategy_id == sequence.strategy_id` BEFORE applying
    # this filter, so another strategy's or account's lead id is a
    # structural no-op, not a cross-tenant read (R-C4).
    lead_ids: list[uuid.UUID] | None = Field(
        default=None, max_length=500,
        description="Enroll only these leads (must belong to this sequence's "
                    "strategy and match lead_statuses). Omitted = every "
                    "matching lead.")
    # --- Campaign duration (sequence-campaign-duration) --------------------
    # Applied only if the sequence does not already have an end date, so a
    # later enroll cannot extend or shorten one set at creation.
    campaign_duration_days: int | None = Field(
        default=None, ge=1, le=365,
        description="Same as SequenceCreate.campaign_duration_days, for a "
                    "sequence created without one.")

    @field_validator("lead_statuses")
    @classmethod
    def _only_enrollable(cls, value: list[LeadStatus]) -> list[LeadStatus]:
        # Dropped (removed / undeliverable / erased), flagged (risky or
        # unknown verdict -- a person decides by moving it to verified),
        # contacted / replied and later leads are never bulk-enrolled.
        refused = sorted(s.value for s in value if s not in engine.ENROLLABLE_STATUSES)
        if refused:
            allowed = ", ".join(sorted(s.value for s in engine.ENROLLABLE_STATUSES))
            raise ValueError(f"cannot enroll leads in status {', '.join(refused)}; "
                             f"allowed: {allowed}")
        return value or [LeadStatus.VERIFIED]

    # LEGAL GUARD (app/services/launch_consent.py): the person confirms, and
    # the server checks and records, that they may lawfully contact these
    # leads. Optional in the schema so an old client gets the guard's own clear
    # 422 rather than a bare "field required"; checked in the endpoint.
    lawful_basis_confirmed: bool | None = Field(
        default=None, description="Must be true: you confirm a lawful basis to contact "
        "the leads being enrolled (text at GET /launch/lawful-basis)")
    lawful_basis_text_version: str | None = Field(
        default=None, max_length=60,
        description="The version of the confirmation text you were shown")


class ApproveRequest(BaseModel):
    """A manager approving an SDR's launch. Needed only for a request stored
    before the lawful-basis confirmation existed."""
    lawful_basis_confirmed: bool | None = None
    lawful_basis_text_version: str | None = Field(default=None, max_length=60)


def _require_lawful_basis(confirmed, version) -> None:
    from app.services import launch_consent  # noqa: PLC0415

    try:
        launch_consent.check(confirmed, version)
    except launch_consent.LaunchConsentError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/launch/lawful-basis")
def launch_lawful_basis(current_user: User = Depends(get_current_user)) -> dict:
    """The confirmation text a person must accept to launch a sequence."""
    from app.services import launch_consent  # noqa: PLC0415

    return launch_consent.text()


@router.get("/launch/standing-lawful-basis")
def standing_lawful_basis(current_user: User = Depends(get_current_user)) -> dict:
    """The confirmation text a person must accept to switch automatic
    enrolment on for a sequence (`auto_enroll`)."""
    return standing_enrollment.lawful_basis()


STANDING_FORBIDDEN = ("Switching on automatic enrolment needs the account owner or a "
                      "workspace manager, signed in (not a personal API key): it launches "
                      "outreach without a separate approval.")


def _require_standing_actor(request: Request) -> None:
    """Who may switch auto-enrol ON: the Autopilot opt-in rule. An SDR's
    launch needs a manager's approval and a standing sequence would enrol
    without one; an API key cannot confirm a lawful basis."""
    if (getattr(request.state, "auth_via", None) == "api_key"
            or not rbac.at_least(_role(request), "manager")):
        raise HTTPException(status_code=403, detail={
            "error": "standing_enrollment_forbidden", "message": STANDING_FORBIDDEN})


def _shape_locked_http_error(exc: sequence_admin.ShapeLocked) -> HTTPException:
    """409 for a refused remove/reorder. `sent` and `pending` are returned so
    the caller can say WHICH of the two blocked it without re-counting."""
    return HTTPException(status_code=409, detail={
        "error": "sequence_shape_locked", "message": str(exc),
        "sent": exc.sent, "pending": exc.pending})


def _standing_http_error(exc: standing_enrollment.StandingEnrollmentError) -> HTTPException:
    if isinstance(exc, standing_enrollment.ConfirmationRequired):
        return HTTPException(status_code=422, detail={
            "error": "standing_confirmation_required", "message": str(exc)})
    if isinstance(exc, standing_enrollment.StandingSequenceExists):
        return HTTPException(status_code=409, detail={
            "error": "standing_sequence_exists", "message": str(exc),
            "sequence_id": str(exc.sequence_id)})
    if isinstance(exc, standing_enrollment.EmailOnly):
        return HTTPException(status_code=409, detail={
            "error": "standing_email_only", "message": str(exc)})
    if isinstance(exc, standing_enrollment.AutopilotIsOn):
        return HTTPException(status_code=409, detail={
            "error": "standing_autopilot_on", "message": str(exc)})
    if isinstance(exc, standing_enrollment.DurationInvalid):
        return HTTPException(status_code=422, detail={
            "error": "standing_duration_invalid", "message": str(exc)})
    return HTTPException(status_code=409, detail={
        "error": "standing_sequence_unavailable", "message": str(exc)})


@router.post("/strategies/{strategy_id}/sequences", response_model=SequenceOut, status_code=201)
def create_sequence(
    strategy_id: uuid.UUID,
    body: SequenceCreate,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Sequence:
    _require_sequence_permission(request)
    strategy = _owned_strategy(db, strategy_id, current_user)
    if body.auto_enroll_days is not None and not body.auto_enroll:
        raise _standing_http_error(standing_enrollment.DurationInvalid(
            "auto_enroll_days needs auto_enroll: true"))
    if body.auto_enroll:
        # Refused BEFORE anything is created (the Autopilot opt-in order).
        _require_standing_actor(request)
        try:
            standing_enrollment.check_switch_on(
                db, strategy_id=strategy.id, channel=body.channel, audience=body.audience,
                confirmed=body.auto_enroll_confirmed,
                text_version=body.auto_enroll_text_version,
                step_channels=[s.channel for s in body.steps],
                days=body.auto_enroll_days)
        except standing_enrollment.StandingEnrollmentError as exc:
            raise _standing_http_error(exc) from None
    # The per-step shape rules live in sequence_admin, so a step appended
    # later (append_steps) is held to exactly what one created here is.
    try:
        sequence_admin.validate_step_channels(
            db, body.steps, sequence_channel=body.channel, owner_id=current_user.id)
    except sequence_admin.StepInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    step_nos = [s.step_no for s in body.steps]
    if sorted(step_nos) != list(range(1, len(step_nos) + 1)):
        raise HTTPException(status_code=422,
                            detail="steps must be numbered 1..n with no gaps")

    try:
        sequence_admin.validate_whatsapp_steps(db, body.steps, sequence_channel=body.channel)
    except sequence_admin.StepInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Local business mode, Part B -- LEGAL GUARD: a customer (win-back)
    # sequence needs the flag and a non-healthcare local business; it sends by
    # email or approved WhatsApp template only, owner-written copy with the
    # allowed placeholders, deterministic template variables, and no automatic
    # no-reply follow-ups (docs/features/local-business-mode.md).
    if body.audience == "customers":
        from app.services import local_business  # noqa: PLC0415

        product = db.get(Product, strategy.product_id)
        try:
            local_business.refuse_unless_import_allowed(db, product)
        except local_business.ImportRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.detail)
        problems: list[str] = []
        for s in body.steps:
            tmpl = (db.get(WhatsAppTemplate, s.whatsapp_template_id)
                    if s.whatsapp_template_id else None)
            problems += local_business.customer_step_errors(
                s.step_no, s.channel or body.channel, s.template, s.whatsapp_kind,
                s.variable_mapping,
                expected_vars=(tmpl.variable_descriptions_json or {}) if tmpl else {})
        if problems:
            raise HTTPException(status_code=422, detail="; ".join(problems))
        for s in body.steps:
            s.followup_enabled = False

    # Plan (402) after every shape check (422), so a malformed request is told
    # what is wrong with it before being told to upgrade.
    _enforce_plan(current_user, [s.channel or body.channel for s in body.steps],
                  len(body.steps))
    campaign_ends_at = (
        datetime.now(timezone.utc) + timedelta(days=body.campaign_duration_days)
        if body.campaign_duration_days else None
    )
    sequence = Sequence(strategy_id=strategy.id, name=body.name,
                        channel=body.channel, booking_url=body.booking_url,
                        status=SequenceStatus.DRAFT, audience=body.audience,
                        campaign_ends_at=campaign_ends_at)
    db.add(sequence)
    db.flush()
    for s in body.steps:
        db.add(SequenceStep(sequence_id=sequence.id, step_no=s.step_no,
                            template=s.template, variant=s.variant,
                            delay_days=s.delay_days,
                            channel=s.channel,
                            whatsapp_kind=s.whatsapp_kind,
                            whatsapp_template_id=s.whatsapp_template_id,
                            variable_mapping_json=s.variable_mapping,
                            followup_enabled=s.followup_enabled,
                            followup_delay_hours=s.followup_delay_hours,
                            linkedin_action=s.linkedin_action))
    if body.auto_enroll:
        # One commit for the sequence, its confirmation and both audit rows.
        try:
            standing_enrollment.set_auto_enroll(
                db, sequence, enabled=True, confirmed=body.auto_enroll_confirmed,
                text_version=body.auto_enroll_text_version, days=body.auto_enroll_days,
                actor_id=_actor(request, current_user).id, owner_id=current_user.id,
                request=request)
        except standing_enrollment.StandingEnrollmentError as exc:
            db.rollback()
            raise _standing_http_error(exc) from None
        return sequence
    db.commit()
    db.refresh(sequence)
    return sequence


def _launch_checks(db: Session, sequence: Sequence) -> None:
    # sequence-campaign-duration note: this also refuses launching something
    # the next end_expired_campaigns sweep would immediately retire. Shared
    # with the MCP connector's launch tools (app/services/sequence_launch.py).
    sequence_launch.launch_checks(db, sequence)


def _deliverability_preflight(db: Session, sequence: Sequence, action: str) -> None:
    """F03 Deliverability Autopilot: a SAFETY GUARD. With the flag on, a launch
    whose mailbox fails SPF/DKIM/DMARC alignment, or whose send path would
    drop the one-click unsubscribe headers, is refused with 409. Flag off:
    returns immediately (no DNS, no row) -- launch_warning still warns."""
    from app.services import deliverability_autopilot  # noqa: PLC0415

    strategy = db.get(Strategy, sequence.strategy_id)
    blocked = deliverability_autopilot.launch_block(db, strategy, action=action,
                                                    sequence=sequence)
    if blocked:
        raise HTTPException(status_code=409, detail=blocked)


def _review_gate(db: Session, sequence: Sequence, current_user: User) -> None:
    """Feature A7: 409 SEQUENCE_REVIEW_BLOCKED while the current content has
    unresolved blocking findings and no override. The findings themselves are
    at GET /sequences/{id}/review (the detail stays a string -- the frontend
    only renders string details)."""
    from app.services import adversarial_review  # noqa: PLC0415

    review = adversarial_review.ensure_review(db, sequence, current_user.id)
    if review is not None and review.status == "blocked":
        raise HTTPException(status_code=409, detail=adversarial_review.REVIEW_BLOCKED,
                            headers={"X-Review-Id": str(review.id)})


def _note_enrolled(db: Session, sequence: Sequence, enrolled: int) -> None:
    """Add the enrolled count to this launch's lawful-basis audit row."""
    from sqlalchemy.orm.attributes import flag_modified  # noqa: PLC0415

    from app.db.models import ComplianceAuditLog  # noqa: PLC0415
    from app.services import launch_consent  # noqa: PLC0415

    row = db.execute(
        select(ComplianceAuditLog)
        .where(ComplianceAuditLog.channel == launch_consent.AUDIT_CHANNEL,
               ComplianceAuditLog.decision == launch_consent.AUDIT_DECISION)
        .order_by(ComplianceAuditLog.ts.desc(), ComplianceAuditLog.id.desc())
    ).scalars().first()
    if row is not None and (row.checks_json or {}).get("sequence_id") == str(sequence.id):
        row.checks_json = {**row.checks_json, "enrolled": enrolled}
        flag_modified(row, "checks_json")
        db.commit()


def _launch(db: Session, sequence: Sequence, lead_statuses, lead_ids=None,
           campaign_duration_days: int | None = None,
           skipped: dict[str, int] | None = None) -> int:
    # Set once, on the first launch that names a duration; a later enroll
    # with a different value never extends or shortens an end date already
    # on the row (sequence-campaign-duration).
    if sequence.campaign_ends_at is None and campaign_duration_days:
        sequence.campaign_ends_at = (
            datetime.now(timezone.utc) + timedelta(days=campaign_duration_days))
    enrolled = engine.enroll_leads(db, sequence, lead_statuses=lead_statuses, lead_ids=lead_ids,
                                   skipped=skipped)
    if enrolled and sequence.status in (SequenceStatus.DRAFT, SequenceStatus.PENDING_APPROVAL):
        sequence.status = SequenceStatus.ACTIVE
    db.commit()
    return enrolled


@router.post("/sequences/{sequence_id}/enroll", status_code=202)
def enroll(
    sequence_id: uuid.UUID,
    body: EnrollRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Enroll matching leads and schedule their first message. Requires a
    VERIFIED strategy with an active campaign — same gate as sourcing.

    Feature Group 8: an SDR's first launch of a sequence, in a workspace that
    requires approval, is held as `pending_approval` instead -- nothing is
    enrolled or scheduled until a manager approves it."""
    sequence = _owned_sequence(db, sequence_id, current_user)
    _require_lawful_basis(body.lawful_basis_confirmed, body.lawful_basis_text_version)
    # Migration 0039: outreach from an account whose phone is unproved (post-
    # 0039 signups only) is refused with PHONE_NOT_VERIFIED.
    from app.services import identity as identity_svc  # noqa: PLC0415

    identity_svc.require_verified_phone(current_user)
    _launch_checks(db, sequence)
    _deliverability_preflight(db, sequence, "enroll")
    _enforce_plan_for(db, sequence, current_user)
    # Feature A7: the red-team review gates the launch request itself, so an
    # SDR cannot queue blocked content for a manager to approve blind.
    with metered(db, current_user, "launch"):  # P0-5b: review + enrolment scoring, counted
        _review_gate(db, sequence, current_user)
        from app.services import launch_consent  # noqa: PLC0415

        actor = _actor(request, current_user)
        if _needs_approval(db, request, sequence):
            launch_consent.record(db, sequence=sequence, owner_id=current_user.id,
                                  actor_id=actor.id, request=request,
                                  lead_statuses=body.lead_statuses,
                                  outcome="approval_requested")
            return _request_approval(db, request, sequence, body)
        # In the same commit as the enrollment (enroll_leads commits).
        launch_consent.record(db, sequence=sequence, owner_id=current_user.id,
                              actor_id=actor.id, request=request,
                              lead_statuses=body.lead_statuses, outcome="launched")
        skipped: dict[str, int] = {}
        enrolled = _launch(db, sequence, body.lead_statuses, lead_ids=body.lead_ids,
                           campaign_duration_days=body.campaign_duration_days,
                           skipped=skipped)
        _note_enrolled(db, sequence, enrolled)
        result = {"enrolled": enrolled}
        if skipped:                      # lead_hygiene: {reason: leads}
            result["skipped"] = skipped
        # Feature Group 9: launching into a sick sending domain is allowed, but
        # never silently.
        from app.services import deliverability  # noqa: PLC0415

        warning = deliverability.launch_warning(db, current_user.id)
        if warning:
            result["warning"] = warning
        return result


# --------------------------------------------------------------------------
# Feature Group 8: manager approval
# --------------------------------------------------------------------------


def _role(request: Request) -> str:
    return getattr(request.state, "workspace_role", "owner")


def _actor(request: Request, fallback: User) -> User:
    return getattr(request.state, "actor", None) or fallback


def _require_sequence_permission(request: Request) -> None:
    """sequence-permissions: only owner/manager, or an sdr/viewer an owner
    or manager has explicitly granted it to, may create, edit, delete or
    append to a sequence. `enroll`/`approve`/`reject` are NOT gated here --
    an un-granted sdr already goes through the manager-approval queue below
    (_needs_approval), and a viewer could never reach them (rbac.enforce)."""
    if _role(request) in ("owner", "manager"):
        return
    if getattr(request.state, "can_manage_sequences", False):
        return
    raise HTTPException(status_code=403, detail={
        "error": "sequence_permission_required",
        "message": "Handling sequences needs the owner or a manager of this "
                   "workspace, or a permission one of them has granted you."})


def _needs_approval(db: Session, request: Request, sequence: Sequence) -> bool:
    from app.db.models import Workspace  # noqa: PLC0415

    if _role(request) != "sdr" or sequence.approved_at is not None:
        return False
    # A granted sdr handles sequences on the same footing as a manager: no
    # approval queue (sequence-permissions).
    if getattr(request.state, "can_manage_sequences", False):
        return False
    ws_id = getattr(request.state, "workspace_id", None)
    ws = db.get(Workspace, ws_id) if ws_id else None
    return ws is None or bool(ws.approval_required)


def _request_approval(db: Session, request: Request, sequence: Sequence,
                      body: EnrollRequest) -> dict:
    from app.db.models import Workspace  # noqa: PLC0415
    from app.services import workspaces  # noqa: PLC0415
    from app.workers import notification_tasks  # noqa: PLC0415

    actor = _actor(request, None)
    sequence.status = SequenceStatus.PENDING_APPROVAL
    sequence.approval_requested_by_user_id = actor.id if actor else None
    sequence.approval_requested_at = datetime.now(timezone.utc)
    sequence.approval_note = None
    sequence.approval_payload_json = {
        "lead_statuses": [s.value for s in body.lead_statuses],
        # The SDR's lawful-basis confirmation travels with the request.
        "lawful_basis_confirmed": body.lawful_basis_confirmed,
        "lawful_basis_text_version": body.lawful_basis_text_version,
        # The SDR's picked leads and requested duration travel with the
        # request too, so a manager's approval launches exactly what was
        # asked for (sequence-management-ui).
        "lead_ids": [str(i) for i in body.lead_ids] if body.lead_ids else None,
        "campaign_duration_days": body.campaign_duration_days,
    }
    db.commit()
    ws = db.get(Workspace, getattr(request.state, "workspace_id", None))
    for user_id in (workspaces.approvers(db, ws) if ws else []):
        if actor is None or user_id != actor.id:
            notification_tasks.enqueue_event(
                user_id, "approval_requested", title="Campaign awaiting approval",
                body=f"{actor.email if actor else 'An SDR'} wants to launch “{sequence.name}”.",
                deep_link=f"/campaigns?strategy={sequence.strategy_id}&tab=sequences",
                data={"sequenceId": str(sequence.id), "strategyId": str(sequence.strategy_id)},
            )
    return {"enrolled": 0, "status": SequenceStatus.PENDING_APPROVAL.value}


def _require_approver(request: Request) -> None:
    if _role(request) not in ("owner", "manager"):
        raise HTTPException(status_code=403, detail="Approving a launch needs a manager.")


def _notify_decision(sequence: Sequence, approved: bool, actor: User) -> None:
    from app.workers import notification_tasks  # noqa: PLC0415

    if sequence.approval_requested_by_user_id is None:
        return
    verdict = "approved" if approved else "declined"
    note = f" Note: {sequence.approval_note}" if sequence.approval_note else ""
    notification_tasks.enqueue_event(
        sequence.approval_requested_by_user_id, "approval_decided",
        title=f"Campaign {verdict}",
        body=f"{actor.email} {verdict} “{sequence.name}”.{note}",
        deep_link=f"/campaigns?strategy={sequence.strategy_id}&tab=sequences",
        data={"sequenceId": str(sequence.id), "approved": str(approved).lower()},
    )


def _pause_http_error(exc: sequence_admin.PauseRefused) -> HTTPException:
    return HTTPException(status_code=409,
                         detail={"error": exc.code, "message": str(exc)})


@router.post("/sequences/{sequence_id}/pause")
def pause_sequence(
    sequence_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Stop this one sequence sending and enrolling, reversibly (GAP-LV-15).

    Queued mail stays queued -- `resume` releases it. Refused with 409
    `cannot_pause` for a COMPLETED or already-paused sequence.
    """
    sequence = _owned_sequence(db, sequence_id, current_user)
    try:
        return sequence_admin.pause_sequence(db, sequence)
    except sequence_admin.PauseRefused as exc:
        raise _pause_http_error(exc) from exc


@router.post("/sequences/{sequence_id}/resume")
def resume_sequence(
    sequence_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Undo `pause`: put back the status the sequence was paused from.

    Refused with 409 `cannot_resume` when it is not paused, or when the row
    does not record what it was paused from (resuming would then be a guess
    about whether it may send).
    """
    sequence = _owned_sequence(db, sequence_id, current_user)
    try:
        return sequence_admin.resume_sequence(db, sequence)
    except sequence_admin.PauseRefused as exc:
        raise _pause_http_error(exc) from exc


@router.post("/sequences/{sequence_id}/approve")
def approve_sequence(
    sequence_id: uuid.UUID,
    request: Request,
    body: ApproveRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    _require_approver(request)
    sequence = _owned_sequence(db, sequence_id, current_user)
    if sequence.status is not SequenceStatus.PENDING_APPROVAL:
        raise HTTPException(status_code=409, detail="this sequence is not awaiting approval")
    # LEGAL GUARD: the SDR confirmed a lawful basis with the request; a request
    # stored before that confirmation existed needs the approving manager's.
    from app.services import launch_consent  # noqa: PLC0415

    managers_confirmation = not launch_consent.is_confirmed(sequence.approval_payload_json)
    if managers_confirmation:
        _require_lawful_basis(body.lawful_basis_confirmed if body else None,
                              body.lawful_basis_text_version if body else None)
    from app.services import identity as identity_svc  # noqa: PLC0415

    identity_svc.require_verified_phone(current_user)
    _launch_checks(db, sequence)
    _deliverability_preflight(db, sequence, "approve")
    _enforce_plan_for(db, sequence, current_user)
    with metered(db, current_user, "launch"):  # P0-5b: review + enrolment scoring, counted
        _review_gate(db, sequence, current_user)
        actor = _actor(request, current_user)
        try:
            payload = EnrollRequest(**(sequence.approval_payload_json or {}))
        except ValidationError:
            # A request stored before enrollment was limited to verified
            # leads may name a status that can no longer be enrolled.
            raise HTTPException(
                status_code=409,
                detail="this launch request names lead statuses that can no longer "
                       "be enrolled (only verified leads can be). Decline it and "
                       "ask for a new launch.") from None
        sequence.approved_by_user_id = actor.id
        sequence.approved_at = datetime.now(timezone.utc)
        if managers_confirmation:
            launch_consent.record(db, sequence=sequence, owner_id=current_user.id,
                                  actor_id=actor.id, request=request,
                                  lead_statuses=payload.lead_statuses, outcome="launched")
        db.commit()
        enrolled = _launch(db, sequence, payload.lead_statuses, lead_ids=payload.lead_ids,
                           campaign_duration_days=payload.campaign_duration_days)
        if managers_confirmation:
            _note_enrolled(db, sequence, enrolled)
        if sequence.status is SequenceStatus.PENDING_APPROVAL:
            # Approved, but no lead matched yet: it can be launched again later
            # without another approval.
            sequence.status = SequenceStatus.DRAFT
            db.commit()
        _notify_decision(sequence, True, actor)
        return {"status": sequence.status.value, "enrolled": enrolled}


class RejectRequest(BaseModel):
    note: str = Field(default="", max_length=1000)


@router.post("/sequences/{sequence_id}/reject")
def reject_sequence(
    sequence_id: uuid.UUID,
    body: RejectRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    _require_approver(request)
    sequence = _owned_sequence(db, sequence_id, current_user)
    if sequence.status is not SequenceStatus.PENDING_APPROVAL:
        raise HTTPException(status_code=409, detail="this sequence is not awaiting approval")
    sequence.status = SequenceStatus.DRAFT
    sequence.approval_note = body.note.strip() or None
    db.commit()
    _notify_decision(sequence, False, _actor(request, current_user))
    return {"status": sequence.status.value}


@router.get("/approvals")
def list_approvals(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[dict]:
    """Launch requests in this workspace: pending ones, and declined ones
    (so the SDR can read the note)."""
    from app.db.models import Product  # noqa: PLC0415

    rows = db.execute(
        select(Sequence, Product.name)
        .join(Strategy, Strategy.id == Sequence.strategy_id)
        .join(Product, Product.id == Strategy.product_id)
        .where(Product.user_id == current_user.id,
               Sequence.approval_requested_at.isnot(None),
               Sequence.approved_at.is_(None))
        .order_by(Sequence.approval_requested_at.desc())
    ).all()
    emails = {u.id: u.email for u in db.execute(select(User).where(User.id.in_(
        [s.approval_requested_by_user_id for s, _ in rows
         if s.approval_requested_by_user_id]))).scalars()}
    return [{
        "sequence_id": str(s.id), "sequence_name": s.name, "strategy_id": str(s.strategy_id),
        "campaign": name, "status": s.status.value,
        "state": "pending" if s.status is SequenceStatus.PENDING_APPROVAL else "declined",
        "requested_by": emails.get(s.approval_requested_by_user_id),
        "requested_at": s.approval_requested_at.isoformat() if s.approval_requested_at else None,
        "note": s.approval_note,
        "lead_statuses": (s.approval_payload_json or {}).get("lead_statuses", []),
    } for s, name in rows]


@router.patch("/sequences/{sequence_id}", response_model=SequenceOut)
def update_sequence(
    sequence_id: uuid.UUID,
    body: SequencePatch,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Sequence:
    """Partially update a sequence. Only the fields you send change.

    `name` and `booking_url` are editable at ANY status, for the same reason a
    step's brief is: the booking link is applied when the body is rendered at
    SEND time, so a correction reaches every message not yet sent (GAP-OUT-14,
    where a wrong link was permanent). Sending `booking_url: null` clears it;
    leaving the field out of the body leaves it alone. The whole body is
    applied or none of it is: a standing-enrolment refusal (422/403/409)
    leaves `name` and `booking_url` exactly as they were.

    `auto_enroll: true` switches automatic enrolment ON for
    `auto_enroll_days` (default 30) and needs `auto_enroll_confirmed: true` +
    the current `auto_enroll_text_version` (422
    `standing_confirmation_required`). Refused with 409 for a second standing
    sequence (`standing_sequence_exists`), a sequence or step that is not
    email (`standing_email_only`) and a strategy with Autopilot on
    (`standing_autopilot_on`). Sending `auto_enroll_days` for a sequence that
    is already on changes its end date -- counted from now -- and needs the
    confirmation again. `false` switches it off and needs no confirmation: it
    stops NEW enrolments only. Nothing is enrolled by this call
    (docs/features/standing-sequence.md).
    """
    _require_sequence_permission(request)
    sequence = _owned_sequence(db, sequence_id, current_user)
    provided = body.model_dump(exclude_unset=True)
    # ONE REQUEST IS ALL-OR-NOTHING. The detail fields are only STAGED here;
    # nothing is committed until every refusal this body can earn has been
    # raised. The first version wrote and COMMITTED them before the standing
    # branch ran, so `{"name": ..., "auto_enroll": true}` without the
    # confirmation answered 422 with the rename already on disk -- the caller
    # told the request failed and half of it applied.
    details = {field: provided[field]
               for field in ("name", "booking_url") if field in provided}
    wanted = provided.get("auto_enroll")
    days = provided.get("auto_enroll_days")
    if wanted is None and days is not None:
        if not sequence.auto_enroll:
            raise _standing_http_error(standing_enrollment.DurationInvalid(
                "auto_enroll_days needs auto_enroll: true (automatic enrolment "
                "is off for this sequence)"))
        wanted = True                       # a new end date is a new confirmation
    standing = not (wanted is None or (wanted is False and not sequence.auto_enroll))
    if standing and wanted:
        _require_standing_actor(request)    # 403 before anything is written
    for field, value in details.items():
        setattr(sequence, field, value)
    if not standing:
        # Nothing standing asked for, or already off: this route owns the
        # single commit.
        if details:
            db.commit()
            db.refresh(sequence)
        return sequence
    # `standing_enrollment.set_auto_enroll` validates first and commits once
    # at the end (`app/services/standing_enrollment.py` (set_auto_enroll)), so
    # the staged detail fields ride in THAT commit, and its refusal path --
    # which raises before mutating anything -- is rolled back below together
    # with them. That function is left untouched deliberately: it is the
    # standing-enrolment audit writer and has other callers.
    try:
        return standing_enrollment.set_auto_enroll(
            db, sequence, enabled=wanted,
            confirmed=provided.get("auto_enroll_confirmed"),
            text_version=provided.get("auto_enroll_text_version"),
            days=days if wanted else None,
            actor_id=_actor(request, current_user).id, owner_id=current_user.id,
            request=request)
    except standing_enrollment.StandingEnrollmentError as exc:
        db.rollback()
        raise _standing_http_error(exc) from None


@router.get("/sequences/{sequence_id}", response_model=None)
def get_sequence(
    sequence_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    sequence = _owned_sequence(db, sequence_id, current_user)
    counts = dict(db.execute(
        select(SequenceEnrollment.status, func.count(SequenceEnrollment.id))
        .where(SequenceEnrollment.sequence_id == sequence_id)
        .group_by(SequenceEnrollment.status)
    ).all())
    return {
        "sequence": SequenceOut.model_validate(sequence).model_dump(),
        "enrollments": {status.value: counts.get(status, 0) for status in EnrollmentStatus},
    }

# --------------------------------------------------------------------------
# Engagement Hub, Feature 1 — per-step follow-up settings
# --------------------------------------------------------------------------


class FollowupSettingsIn(BaseModel):
    """Both fields optional, so the toggle and the delay input are
    independent controls rather than one form that must send both."""

    enabled: bool | None = None
    delay_hours: int | None = Field(
        default=None, ge=1, le=2160,
        description="Hours of silence before the automatic follow-up fires. "
                    "Capped at 90 days: past that the sweep is holding an "
                    "enrollment open for a quarter, which is a state somebody "
                    "should be looking at rather than a setting.")


@router.post("/sequences/{sequence_id}/steps/{step_no}/followup-settings")
def update_followup_settings(
    sequence_id: uuid.UUID,
    step_no: int,
    body: FollowupSettingsIn,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Turn the automatic follow-up on or off for one step, and set its delay.

    POST rather than PATCH because that is the path the brief specifies, and
    the operation is idempotent either way -- it writes exactly the fields it
    was sent.

    Changing the delay takes effect on the NEXT sweep, including for
    enrollments that are already waiting: the sweep compares `now - sent_at`
    against the CURRENT value every time it runs rather than storing a due
    date, so shortening the delay releases messages that were already overdue
    under the new setting instead of only applying to sends from here on.
    """
    _require_sequence_permission(request)
    sequence = _owned_sequence(db, sequence_id, current_user)
    step = db.execute(
        select(SequenceStep).where(SequenceStep.sequence_id == sequence_id,
                                   SequenceStep.step_no == step_no)
    ).scalars().first()
    if step is None:
        raise HTTPException(status_code=404, detail="sequence step not found")
    if sequence.audience == "customers":
        # Local business mode: automatic (model-written) follow-ups are never
        # sent to a business's own customers -- not even switched on later.
        raise HTTPException(status_code=409,
                            detail="automatic follow-ups are not available on a "
                                   "customer (win-back) sequence")

    if body.enabled is not None:
        step.followup_enabled = body.enabled
    if body.delay_hours is not None:
        step.followup_delay_hours = body.delay_hours
    db.commit()
    return {
        "sequence_id": str(sequence_id),
        "step_no": step.step_no,
        "followup_enabled": step.followup_enabled,
        "followup_delay_hours": step.followup_delay_hours,
    }


@router.get("/sequences/{sequence_id}/completion")
def sequence_completion_metrics(
    sequence_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Part 1 Feature 3: completion for ONE sequence.

    The strategy-level number averages sequences together; this is where a
    single sequence quietly dropping half its prospects becomes visible."""
    from app.services import sequence_completion  # noqa: PLC0415

    _owned_sequence(db, sequence_id, current_user)
    return sequence_completion.sequence_metrics(db, sequence_id)


# ROUTE ORDER MATTERS (M-58): FastAPI matches in declaration order, so the
# LITERAL path /sequences/{sequence_id}/steps/reorder must be declared BEFORE
# the /steps/{step_no} routes below. Declared after them, "reorder" is parsed
# as a step number and the call is refused with a 422 that reads like a
# validation bug in this route.
@router.post("/sequences/{sequence_id}/steps/reorder")
def reorder_steps(
    sequence_id: uuid.UUID,
    body: StepsReorder,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Renumber a sequence's steps: `order[0]` becomes step 1, and so on.
    `order` must name every current step exactly once (for a one-step
    sequence `[1]` is therefore a 200 no-op).

    The response's `delays` are the resulting per-step `delay_days`. They are
    NOT rewritten by the reorder -- a delay travels with its step -- so a
    reorder can leave a 0 on a step above 1, where it IS honoured
    (docs/features/sequence-step-shape-editing.md, "A reorder's delays are
    REPORTED, not rewritten"). Show them to the caller.

    SHAPE, not content, so it is refused with 409 `sequence_shape_locked`
    once the sequence has sent anything or has a message still to go out:
    `Message.step_no` is a plain int and the body is rendered at SEND time
    from whatever step holds that number, so renumbering under a queued
    message changes what that prospect receives
    (docs/features/sequence-step-shape-editing.md).
    """
    enforce_rate_limit(str(current_user.id), "crm_write", "RATE_LIMIT_CRM_WRITE")
    sequence = _owned_sequence(db, sequence_id, current_user)
    try:
        return sequence_admin.reorder_steps(db, sequence, body.order)
    except sequence_admin.ShapeLocked as exc:
        raise _shape_locked_http_error(exc) from None
    except sequence_admin.StepOrderInvalid as exc:
        raise HTTPException(status_code=422, detail={
            "error": "sequence_step_order_invalid", "message": str(exc)}) from None
    except sequence_admin.StepInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except sequence_admin.StepConflict as exc:
        raise HTTPException(status_code=409, detail={
            "error": "sequence_step_conflict", "message": str(exc)}) from None
    except sequence_admin.StepReviewBlocked as exc:
        raise HTTPException(status_code=409, detail={
            "error": "sequence_step_review_blocked", "message": str(exc),
            "findings": exc.findings}) from None


@router.delete("/sequences/{sequence_id}/steps/{step_no}")
def remove_step(
    sequence_id: uuid.UUID,
    step_no: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Remove one step and renumber the survivors to a contiguous 1..n. The
    response's `delays` are the resulting per-step `delay_days`, unchanged by
    the removal (see reorder_steps).

    Same gate as reorder, and for the same reason: refused with 409
    `sequence_shape_locked` once mail is at stake. A removed step would also
    make the no-reply sweep fall back to a hard-coded 72 h with follow-up
    re-enabled for any message still carrying that number, and
    `send_followup_impl` would invent an auto-DM for a step that no longer
    exists. 422 `sequence_step_required` for the last remaining step -- delete
    the sequence instead.
    """
    enforce_rate_limit(str(current_user.id), "crm_write", "RATE_LIMIT_CRM_WRITE")
    sequence = _owned_sequence(db, sequence_id, current_user)
    try:
        return sequence_admin.remove_step(db, sequence, step_no)
    except sequence_admin.ShapeLocked as exc:
        raise _shape_locked_http_error(exc) from None
    except sequence_admin.LastStep as exc:
        raise HTTPException(status_code=422, detail={
            "error": "sequence_step_required", "message": str(exc)}) from None
    except sequence_admin.StepInvalid as exc:
        # A step number that is not on this sequence answers exactly as
        # update_step's own missing step does, rather than as a shape error.
        if "not found" in str(exc):
            raise HTTPException(status_code=404, detail="step not found") from None
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except sequence_admin.StepConflict as exc:
        raise HTTPException(status_code=409, detail={
            "error": "sequence_step_conflict", "message": str(exc)}) from None
    except sequence_admin.StepReviewBlocked as exc:
        raise HTTPException(status_code=409, detail={
            "error": "sequence_step_review_blocked", "message": str(exc),
            "findings": exc.findings}) from None


@router.patch("/sequences/{sequence_id}/steps/{step_no}", response_model=StepOut)
def update_step(
    sequence_id: uuid.UUID,
    step_no: int,
    body: StepPatch,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> SequenceStep:
    """Partially update one sequence step. Only the fields you send change.

    CONTENT IS EDITABLE AT ANY STATUS; SHAPE IS NOT. The brief, variant,
    delays and follow-up settings may be changed on a live cadence, because a
    message's body is rendered at SEND time (outreach_tasks
    _render_email_outbound), so an edit reaches every message not yet sent and
    nothing already delivered. That is not a loophole -- it is the only way to
    repair a cadence in flight, and it was needed on 2026-11-25 when a step-1
    brief was producing copy that claimed an attachment the send path cannot
    carry.

    The STRUCTURAL fields (STRUCTURAL_STEP_FIELDS) stay locked once the
    sequence leaves DRAFT / PENDING_APPROVAL, and that refusal is
    `sequence_already_launched`: a queued message was scheduled against this
    step's channel, so switching the channel underneath it would render an
    email step as WhatsApp.

    This replaces a blanket refusal of every non-draft sequence, which was a
    dead end: it told the caller to "delete and create a new one instead",
    while sequence_admin.delete_sequence REFUSES any sequence that has sent
    mail (SequenceHasSentMail). A cadence that had sent even one message could
    therefore be neither edited nor deleted.
    """
    _require_sequence_permission(request)
    sequence = _owned_sequence(db, sequence_id, current_user)
    provided = body.model_dump(exclude_unset=True)

    locked = sorted(STRUCTURAL_STEP_FIELDS & set(provided))
    if locked and sequence.status not in (SequenceStatus.DRAFT,
                                          SequenceStatus.PENDING_APPROVAL):
        raise HTTPException(
            status_code=409,
            detail={
                "error": "sequence_already_launched",
                "message": f"Cannot change {', '.join(locked)} on an "
                           f"{sequence.status.value} sequence — a queued message was "
                           "scheduled against this step's channel. The brief, variant, "
                           "delays and follow-up settings can still be edited."})

    step = db.execute(
        select(SequenceStep)
        .where(SequenceStep.sequence_id == sequence.id,
               SequenceStep.step_no == step_no)
    ).scalar_one_or_none()

    if step is None:
        raise HTTPException(status_code=404, detail="step not found")

    # Validate the step as it WILL BE, not as the request body alone reads:
    # an absent field keeps the row's current value, so validation has to see
    # the merged result or a partial patch would be judged against defaults.
    def _final(field: str):
        if field in provided:
            return provided[field]
        return getattr(step, _step_attr(field))

    effective_channel = _final("channel") or sequence.channel
    final_template = _final("template")
    final_action = _final("linkedin_action")
    if effective_channel is ChannelType.LINKEDIN:
        if final_action is None:
            provided["linkedin_action"] = "auto"
    elif final_action is not None:
        raise HTTPException(
            status_code=422,
            detail=f"step {step_no}: linkedin_action is only valid on LinkedIn steps")

    # Voice twin guard: refuse concealment
    if effective_channel is ChannelType.PHONE:
        from app.services import voice_twin  # noqa: PLC0415
        try:
            voice_twin.refuse_concealment(final_template,
                                          voice_twin.owner_names(db, current_user.id))
        except voice_twin.VoiceTwinError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"step {step_no}: {exc.detail}") from exc

    # WhatsApp validation
    final_kind = _final("whatsapp_kind")
    final_tmpl_id = _final("whatsapp_template_id")
    final_mapping = _final("variable_mapping")
    if effective_channel is not ChannelType.WHATSAPP:
        if final_kind or final_tmpl_id or final_mapping:
            raise HTTPException(
                status_code=422,
                detail=f"step {step_no}: whatsapp_* fields are only valid on WhatsApp steps")
    else:
        kind = final_kind or WhatsAppStepKind.TEMPLATE
        provided["whatsapp_kind"] = kind
        if kind is WhatsAppStepKind.TEXT:
            if step_no == 1:
                raise HTTPException(
                    status_code=422,
                    detail=f"step {step_no}: a free-form WhatsApp step cannot "
                           "open a sequence — use an approved template for step 1")
        else:
            # TEMPLATE: validate template and mapping
            if final_tmpl_id is None:
                raise HTTPException(
                    status_code=422,
                    detail=f"step {step_no}: cold WhatsApp steps must reference "
                           "a whatsapp_template_id")
            tmpl = db.get(WhatsAppTemplate, final_tmpl_id)
            if tmpl is None:
                raise HTTPException(status_code=422,
                                    detail=f"step {step_no}: template not found")
            if tmpl.status is WhatsAppTemplateStatus.REJECTED:
                reason = tmpl.rejection_reason or "no reason given"
                raise HTTPException(
                    status_code=422,
                    detail=f"step {step_no}: template '{tmpl.name}' was REJECTED "
                           f"by Meta ({reason}) — edit and resubmit it first")
            expected = tmpl.variable_descriptions_json or {}
            try:
                slots = {int(n): "" for n in expected}
                _validate_variable_descriptions(slots, final_mapping or expected)
            except TemplateError as exc:
                raise HTTPException(
                    status_code=422,
                    detail=f"step {step_no}: variable_mapping must cover exactly "
                           f"the template's variables {sorted(expected)} — {exc}")
            except (ValueError, TypeError, KeyError, AttributeError) as exc:
                logger.warning("sequence step %s: variable mapping check failed: %r",
                               step_no, exc)
                raise HTTPException(
                    status_code=422,
                    detail=f"step {step_no}: invalid variable_mapping") from exc

    # Assign ONLY what the caller sent (plus anything derived above). A field
    # absent from the request body keeps the value the row already has --
    # assigning the whole model is what made this a PUT wearing PATCH's name.
    for field, value in provided.items():
        setattr(step, _step_attr(field), value)
    if "template" in provided:
        sequence_admin.release_copy_holds(db, sequence.id, step_no)

    db.commit()
    db.refresh(step)
    return step


@router.post("/sequences/{sequence_id}/steps", status_code=201)
def append_steps(
    sequence_id: uuid.UUID,
    body: StepsAppend,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Add steps to the END of a sequence, at any status -- including one
    that is ACTIVE and has already sent (docs/features/sequence-append-steps.md).

    Append-only: new steps are numbered after the current last one; nothing
    existing is moved, edited or removed. An enrollment still in flight
    receives them when its current last step sends. One that already
    COMPLETED is not re-activated (`enrollments.completed_not_resumed`).
    """
    enforce_rate_limit(str(current_user.id), "crm_write", "RATE_LIMIT_CRM_WRITE")
    _require_sequence_permission(request)
    sequence = _owned_sequence(db, sequence_id, current_user)
    try:
        return sequence_admin.append_steps(db, sequence, body.steps, owner=current_user)
    except sequence_admin.StepInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except sequence_admin.StepConflict as exc:
        raise HTTPException(status_code=409, detail={
            "error": "sequence_step_conflict", "message": str(exc)}) from None
    except sequence_admin.StepCapExceeded as exc:
        raise HTTPException(status_code=422, detail={
            "error": "sequence_step_cap_exceeded", "message": str(exc)}) from None
    except PlanLimitExceeded as exc:
        raise HTTPException(status_code=402, detail=plan_limit_response(exc)) from None
    except sequence_admin.StepReviewBlocked as exc:
        raise HTTPException(status_code=409, detail={
            "error": "sequence_step_review_blocked", "message": str(exc),
            "findings": exc.findings}) from None


@router.delete("/sequences/{sequence_id}", status_code=204)
def delete_sequence(
    sequence_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    """Delete a sequence and its steps, enrollments, queued messages and
    reviews (GAP-LV-06).

    Refused with 409 `sequence_has_sent_mail` when the sequence has already
    sent: those message rows are the record of what was mailed, to whom and
    when, and an unsubscribe complaint is answered from them. Pause it
    instead. Deleting also clears the sequence from Autopilot's per-channel
    map, so the next sweep builds a fresh one rather than resolving a dead id.
    """
    _require_sequence_permission(request)
    sequence = _owned_sequence(db, sequence_id, current_user)
    try:
        sequence_admin.delete_sequence(db, sequence)
    except sequence_admin.SequenceHasSentMail as exc:
        raise HTTPException(status_code=409, detail={
            "error": "sequence_has_sent_mail",
            "message": str(exc),
            "sent": exc.sent}) from None
