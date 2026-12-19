"""Domain 1 of 7 -- sending: what left, from which mailbox, under whose approval.

Blind to the other six. It reads mailboxes, messages and the approval state,
and nothing about leads, cadence, copy, spend, jobs or identity.

Every statement here is a count with a provenance. None is a verdict: the
severity is decided by the sweep from three measured values, and the
"why" an owner reads is the ordered concatenation of all seven domains.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from auditor import statement as st
from auditor.collect import View, whole
from auditor.record import ALL_FUTURE, Escalation, Evidence, Observation, Option, Subject

READS = frozenset({
    "list_smtp_accounts",
    "list_messages",
    "get_send_approval_state",
    "get_pre_auth",
})

DOMAIN = "sending"

#: Every check id this domain can emit. The sweep needs this, not the ids it
#: DID emit: a check that ran and found nothing must count as having run, or
#: a fixed defect never resolves. (The first version of the runner used the
#: emitted ids and nothing ever closed itself.)
CHECKS = frozenset({
    "no_active_mailbox",
    "mailbox_display_name_missing",
    "mailbox_cap_above_warmup",
    "sender_pool_at_cap",
    "messages_stuck_sending",
    "send_approval_diverged",
    "queued_on_unapproved_channel",
    "reply_silence_cannot_be_explained",
})

#: GAP-OUT-28 flattened the custom-SMTP ladder to a flat 20/day for days
#: 1-28. A cap above that inside the window exceeds the ramp.
WARMUP_DAYS = 28
WARMUP_DAILY_CAP = 20

#: The window the completed statement is about.
WINDOW_DAYS = 7

#: A daily approval valid more than this far out is a standing grant, not a
#: day's decision (GAP-LV-09).
STANDING_APPROVAL_DAYS = 2


def _when(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _subject(key: str) -> Subject:
    return Subject("account", "self", key)


def mailboxes_above_ramp(accounts: list[dict], *,
                         at: datetime | None) -> list[dict]:
    """The mailboxes inside the warm-up window whose cap exceeds the ramp.

    Published because the FIX has to lower exactly the mailboxes this check
    names, to exactly the number it measures against. A second copy of the
    rule in whatever acts on these findings would drift from this one
    silently, and a
    fix that lowers to a different ramp 'succeeds' while leaving the
    finding open for ever.
    """
    if at is None:
        return []
    return [a for a in accounts
            if (d := _when(a.get("created_at"))) is not None
            and at - d < timedelta(days=WARMUP_DAYS)
            and (a.get("daily_limit") or 0) > WARMUP_DAILY_CAP]


def run(view: View, *, now: str) -> list[Observation]:
    """Collect this domain's observations. Raises if a read does not answer --
    an absent answer must never read as "nothing is wrong"."""
    at = _when(now)
    out: list[Observation] = []

    boxes = view.call("list_smtp_accounts")
    accounts = boxes.get("accounts") or []
    active = [a for a in accounts if a.get("is_active")]

    if accounts and not active:
        out.append(Observation(
            check_id="no_active_mailbox", domain=DOMAIN,
            subject=_subject("smtp_pool"),
            statement=(f"All {len(accounts)} custom SMTP mailboxes are switched "
                       f"off, so nothing can send from them. A rejected login "
                       f"switches a mailbox off by itself and nothing switches "
                       f"it back on."),
            evidence=[Evidence("api", "GET /smtp-accounts -> active_count",
                               observed_value=str(boxes.get("active_count"))),
                      Evidence("screen", "/settings/mailboxes")],
            suggested_fix="Re-enable a mailbox once its login works again.",
            recipients_affected=ALL_FUTURE))
        active = []          # a dead pool: the per-mailbox checks say nothing

    if active:
        nameless = [a for a in active
                    if not (a.get("display_name") or "").strip()]
        if nameless:
            out.append(Observation(
                check_id="mailbox_display_name_missing", domain=DOMAIN,
                subject=_subject("smtp_display_names"),
                statement=(
                    f"{len(nameless)} of {len(active)} active sending mailboxes "
                    f"have no display name, so a recipient sees a bare address "
                    f"and the sign-off has no mailbox name to agree with."),
                evidence=[
                    Evidence("api", "GET /smtp-accounts -> [].display_name",
                             observed_value=f"{len(nameless)} null or empty"),
                    Evidence("screen", "/settings/mailboxes"),
                ],
                suggested_fix=("Set a display name on each mailbox; one "
                               "decision per mailbox, once."),
                recipients_affected=ALL_FUTURE,
                escalation=Escalation(
                    question=("What name should a recipient see as the sender "
                              "on these mailboxes?"),
                    options=[
                        Option("per_mailbox", "A name per mailbox", "owner",
                               "/settings/mailboxes",
                               "The From header and the sign-off name the same "
                               "person on every mailbox. Reversible."),
                        Option("one_identity", "One name on all of them",
                               "owner", "/settings/mailboxes",
                               "Every mailbox claims one person, which matches a "
                               "brief that names one. Reversible."),
                        Option("nothing", "Change nothing", "-", "-",
                               "Mail keeps going out with no mailbox name. "
                               "Nothing is held and nothing errors."),
                    ]),
                ))

        young = mailboxes_above_ramp(active, at=at)
        if young:
            out.append(Observation(
                check_id="mailbox_cap_above_warmup", domain=DOMAIN,
                subject=_subject("smtp_warmup"),
                statement=(
                    f"{len(young)} active mailbox(es) are inside the "
                    f"{WARMUP_DAYS}-day warm-up window with a daily limit above "
                    f"the {WARMUP_DAILY_CAP}/day ramp, so a domain with no "
                    f"sending history can send more than the ramp allows."),
                evidence=[Evidence("api",
                                   "GET /smtp-accounts -> [].daily_limit, [].created_at",
                                   observed_value=f"{len(young)} above {WARMUP_DAILY_CAP}")],
                suggested_fix=("Lower each mailbox's daily limit to the ramp "
                               "until it is older than the window."),
                recipients_affected=ALL_FUTURE))

        if all((a.get("sends_today") or 0) >= (a.get("daily_limit") or 0)
               for a in active):
            out.append(Observation(
                check_id="sender_pool_at_cap", domain=DOMAIN,
                subject=_subject("smtp_pool_cap"),
                statement=(
                    f"Every one of the {len(active)} active mailboxes has reached "
                    f"its daily limit, so a new first touch is DEFERRED rather "
                    f"than sent -- never failed and never dropped."),
                evidence=[Evidence("api",
                                   "GET /smtp-accounts -> [].sends_today, [].daily_limit",
                                   observed_value="all at limit")],
                suggested_fix=("Expect the backlog to clear tomorrow, or raise a "
                               "limit only if the mailbox is out of warm-up.")))

    sending_now = whole(view.call("list_messages", status="sending"))
    if sending_now:
        out.append(Observation(
            check_id="messages_stuck_sending", domain=DOMAIN,
            subject=_subject("stuck_sending"),
            statement=(
                f"{len(sending_now)} message(s) have been claimed for sending and "
                f"not finished. A message interrupted in SENDING is never "
                f"re-dispatched, because the server may already have accepted it."),
            evidence=[Evidence("count", "messages in status=sending",
                               observed_value=str(len(sending_now)))],
            suggested_fix=("Decide per message whether it was transmitted before "
                           "re-queueing anything.")))

    approval = view.call("get_send_approval_state")
    pre_auth = view.call("get_pre_auth")
    valid_until = _when(approval.get("valid_until"))
    if (valid_until is not None and at is not None
            and valid_until - at > timedelta(days=STANDING_APPROVAL_DAYS)
            and not pre_auth.get("active")):
        out.append(Observation(
            check_id="send_approval_diverged", domain=DOMAIN,
            subject=_subject("send_approval"),
            statement=(
                f"Today's send approval is valid until "
                f"{approval.get('valid_until')}, more than "
                f"{STANDING_APPROVAL_DAYS} days out, while no pre-authorization "
                f"is active. A long-dated daily record can return after a "
                f"pre-auth is cancelled."),
            evidence=[Evidence("api", "GET /send-approval -> valid_until",
                               observed_value=str(approval.get("valid_until"))),
                      Evidence("api", "GET /pre-auth -> active",
                               observed_value=str(pre_auth.get("active")))],
            suggested_fix=("Check that cancelling the pre-authorization also cut "
                           "the daily record back to the revocation instant.")))

    # Read the FIELD, never the sentence: get_send_approval_state's own
    # summary line reads `queued_counts`, a key the service never returns --
    # it writes `queued` -- so the summary always prints `Queued: {}`.
    queued = approval.get("queued") or {}
    approved = set(approval.get("approved_channels") or [])
    stranded = {ch: n for ch, n in queued.items() if ch not in approved and n}
    if stranded:
        total = sum(stranded.values())
        out.append(Observation(
            check_id="queued_on_unapproved_channel", domain=DOMAIN,
            subject=_subject("queued_channels"),
            statement=(
                f"{total} message(s) are queued on channel(s) nobody has "
                f"approved today ({', '.join(sorted(stranded))}). Nothing errors "
                f"and nothing sends; it reads as 'nothing is happening'."),
            evidence=[Evidence("api", "GET /send-approval -> queued",
                               observed_value=str(total)),
                      Evidence("api", "GET /send-approval -> approved_channels",
                               observed_value=str(sorted(approved)))],
            suggested_fix=("Approve the channel for today, or decide the queue "
                           "should not go out.")))

    # The completed statement for the owner's own question. Wired HERE
    # rather than left as a library: an engine with no caller is the defect
    # this whole service exists to find, and it was true of this one.
    sent = whole(view.call("list_messages", status="sent"))
    bounced = whole(view.call("list_messages", status="bounced"))
    if sent:
        facts = st.Facts(
            sent=len(sent) + len(bounced),
            # The same count, from the same page's own total rather than a
            # re-count of its items: a disagreement between them IS the
            # paging defect `whole()` exists to refuse, so this is a real
            # second derivation and not a copy.
            sent_verification=(view.call("list_messages", status="sent").get("total", 0)
                               + view.call("list_messages", status="bounced").get("total", 0)),
            window_days=WINDOW_DAYS, scope_label="this account",
            bounced=len(bounced),
            # No reply count and no poll state are readable here, so the
            # engine is told so rather than handed a zero it would assert.
            poll_state_readable=False)
        done = st.complete(facts)
        out.append(Observation(
            check_id="reply_silence_cannot_be_explained", domain=DOMAIN,
            subject=_subject("reply_silence"),
            statement=done.statement or done.why,
            evidence=[Evidence("count", "messages in status=sent",
                               observed_value=str(len(sent))),
                      Evidence("count", "messages in status=bounced",
                               observed_value=str(len(bounced))),
                      Evidence("api", "GET /smtp-accounts -> (no last_poll_at, "
                                      "no imap_last_error)",
                               observed_value="poll state not reported")],
            suggested_fix=("Expose the mailbox poll state to this surface, or "
                           "read it from the database; until then neither "
                           "silence nor a reply can be claimed."),
            recipients_affected=len(sent)))

    return out
