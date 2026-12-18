"""Domain 2 of 7 -- cadence: how many cadences a person is in, and whether
anything can stop one.

Blind to mailboxes, copy, spend, jobs and identity.
"""
from __future__ import annotations

from auditor.collect import View, whole
from auditor.record import ALL_FUTURE, Evidence, Observation, Subject

READS = frozenset({"list_sequences", "list_strategies", "get_strategy"})
DOMAIN = "cadence"
CHECKS = frozenset({
    "sequences_overlap_on_one_channel",
    "draft_sequence_has_sent",
    "strategy_ready_but_campaign_stopped",
    "sequence_step_two_has_no_delay",
})

#: A sequence in these statuses is NOT stopped by the send path. `draft` is
#: deliberately outside the stop set -- Autopilot enrols into a DRAFT and
#: only then marks it ACTIVE -- which is exactly why a draft can mail people.
SENDING_STATUSES = ("draft", "active", "pending_approval")


def _subject(key: str) -> Subject:
    return Subject("account", "self", key)


def run(view: View, *, now: str) -> list[Observation]:
    out: list[Observation] = []
    strategies = whole(view.call("list_strategies"))

    for strat in strategies:
        sid = strat.get("id")
        label = strat.get("product_name") or sid

        if strat.get("status") in ("verified", "executing") \
                and strat.get("campaign_state") != "active":
            detail = view.call("get_strategy", strategy_id=sid)
            out.append(Observation(
                check_id="strategy_ready_but_campaign_stopped", domain=DOMAIN,
                subject=_subject(f"campaign:{sid}"),
                statement=(
                    f"Strategy {label} reads {strat.get('status')} while its "
                    f"campaign is {strat.get('campaign_state')}, so it looks "
                    f"live and cannot send."),
                evidence=[
                    Evidence("api", "GET /strategies -> campaign_state",
                             observed_value=str(strat.get("campaign_state"))),
                    Evidence("api", "GET /strategies/{id} -> campaign_pause_reason",
                             observed_value=str(detail.get("campaign_pause_reason"))),
                ],
                suggested_fix=("Resume the campaign, or record why it is stopped "
                               "where someone will read it.")))

        seqs = whole(view.call("list_sequences", strategy_id=sid))
        live = [s for s in seqs if s.get("status") in SENDING_STATUSES]
        enrolled = [s for s in live if (s.get("enrollment_count") or 0) > 0]

        by_channel: dict[str, list] = {}
        for seq in enrolled:
            by_channel.setdefault(seq.get("channel") or "?", []).append(seq)
        for channel, group in by_channel.items():
            if len(group) > 1:
                out.append(Observation(
                    check_id="sequences_overlap_on_one_channel", domain=DOMAIN,
                    subject=_subject(f"overlap:{sid}:{channel}"),
                    statement=(
                        f"{len(group)} {channel} sequences on strategy {label} "
                        f"each hold enrolments, so one person can be in more "
                        f"than one cadence at once."),
                    evidence=[Evidence(
                        "count", f"sequences on {sid} with enrolments, channel={channel}",
                        observed_value=str(len(group)))],
                    suggested_fix=("Decide which cadence is canonical, then pause "
                                   "the others -- a pause leaves their mail "
                                   "queued, so it is reversible."),
                    # A check that KNOWS a recipient count must report it, or
                    # the severity table reads 0 and grades it record_only.
                    recipients_affected=max(
                        (q.get("enrollment_count") or 0) for q in group)))

        drafts_that_sent = [s for s in seqs if s.get("status") == "draft"
                            and (s.get("enrollment_count") or 0) > 0]
        if drafts_that_sent:
            out.append(Observation(
                check_id="draft_sequence_has_sent", domain=DOMAIN,
                subject=_subject(f"draft_sending:{sid}"),
                statement=(
                    f"{len(drafts_that_sent)} sequence(s) on {label} read "
                    f"'draft' and hold enrolments. A draft sequence SENDS: "
                    f"draft is deliberately outside the send path's stop set, "
                    f"because Autopilot enrols into a draft and only then marks "
                    f"it active."),
                evidence=[Evidence("api", "GET /sequences -> status, enrollment_count",
                                   observed_value=f"{len(drafts_that_sent)} draft with enrolments")],
                suggested_fix=("Read 'draft' as 'sending' here; to stop one, "
                               "pause it."),
                recipients_affected=sum(
                    (q.get("enrollment_count") or 0) for q in drafts_that_sent)))

        for seq in seqs:
            zero = [st for st in (seq.get("steps") or [])
                    if (st.get("step_no") or 0) > 1 and (st.get("delay_days") or 0) == 0]
            if zero:
                out.append(Observation(
                    check_id="sequence_step_two_has_no_delay", domain=DOMAIN,
                    subject=_subject(f"delay:{seq.get('id')}"),
                    statement=(
                        f"Sequence {seq.get('name') or seq.get('id')} has "
                        f"{len(zero)} follow-up step(s) with no delay, so a "
                        f"follow-up can leave on the same day as the opener."),
                    evidence=[Evidence("api", "GET /sequences -> steps[].delay_days",
                                       observed_value=f"{len(zero)} at 0")],
                    suggested_fix="Set a delay on each follow-up step.",
                    recipients_affected=ALL_FUTURE))
    return out
