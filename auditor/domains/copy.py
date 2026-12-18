"""Domain 3 of 7 -- copy: the words a prospect actually read.

Blind to mailboxes, spend, jobs and identity. It can read briefs and the
review queue; it cannot read the send pool, so it never claims a signature
contradicts a mailbox -- that join is the sending domain's, and this domain
reporting it would be one domain wearing two hats.
"""
from __future__ import annotations

import re

from auditor.collect import View, whole
from auditor.record import ALL_FUTURE, Evidence, Observation, Subject

READS = frozenset({"list_sequences", "list_strategies", "list_review_queue"})
DOMAIN = "copy"
CHECKS = frozenset({
    "brief_carries_a_bracket_placeholder",
    "brief_hardcodes_one_sender_name",
    "review_queue_backlog",
})

#: Square brackets are NOT this product's merge syntax. The only
#: substitution anywhere is numeric {{n}} on the WhatsApp path, and an email
#: body comes back from the model whole -- so a bracket token reaches the
#: prospect as written (GAP-OUT-20).
_BRACKET = re.compile(r"\[[a-z][a-z0-9_ ]{2,40}\]")

#: A brief that commands one name is advisory, not enforced: a prohibition
#: in a brief was broken by the very next render (M-86). Worth reporting
#: because the brief is the root cause of a signature defect, not the fix.
_SIGNOFF_COMMAND = re.compile(
    r"(sign[- ]?off|always end with|never sign with)", re.IGNORECASE)


def _subject(key: str) -> Subject:
    return Subject("account", "self", key)


def run(view: View, *, now: str) -> list[Observation]:
    out: list[Observation] = []

    for strat in whole(view.call("list_strategies")):
        sid = strat.get("id")
        for seq in whole(view.call("list_sequences", strategy_id=sid)):
            for step in seq.get("steps") or []:
                brief = ((step.get("untrusted_content") or {}).get("brief")
                         or step.get("brief") or "")
                if not brief:
                    continue
                key = f"{seq.get('id')}:{step.get('step_no')}"

                hits = _BRACKET.findall(brief)
                if hits:
                    out.append(Observation(
                        check_id="brief_carries_a_bracket_placeholder",
                        domain=DOMAIN, subject=_subject(f"brief:{key}"),
                        statement=(
                            f"Step {step.get('step_no')} of sequence "
                            f"{seq.get('name') or seq.get('id')} carries "
                            f"{len(hits)} square-bracket token(s). Square "
                            f"brackets are not this product's merge syntax, so "
                            f"such a token reaches the prospect as written."),
                        evidence=[Evidence(
                            "count", f"bracket tokens in brief {key}",
                            observed_value=str(len(hits))),
                            Evidence("api", "GET /sequences -> steps[].brief")],
                        suggested_fix=("Replace the token with the fact itself, "
                                       "or let the model write that sentence."),
                        recipients_affected=ALL_FUTURE))

                if _SIGNOFF_COMMAND.search(brief):
                    out.append(Observation(
                        check_id="brief_hardcodes_one_sender_name",
                        domain=DOMAIN, subject=_subject(f"signoff_brief:{key}"),
                        statement=(
                            f"Step {step.get('step_no')} of sequence "
                            f"{seq.get('name') or seq.get('id')} commands a "
                            f"sign-off in its brief. A brief rule is advisory: "
                            f"a prohibition in a brief has been broken by the "
                            f"very next render on identical input, so this "
                            f"changes the odds and not the behaviour."),
                        evidence=[Evidence("api",
                                           "GET /sequences -> steps[].brief",
                                           observed_value="sign-off commanded")],
                        suggested_fix=(
                            "Keep the brief rule, and do not treat it as the "
                            "fix: the sender's name belongs on the mailbox, "
                            "where a deterministic check can hold a render "
                            "that disagrees."),
                        recipients_affected=ALL_FUTURE))

    queue = view.call("list_review_queue")
    pending = [r for r in (queue.get("items") or [])
               if r.get("status") == "pending"]
    if pending:
        out.append(Observation(
            check_id="review_queue_backlog", domain=DOMAIN,
            subject=_subject("review_queue"),
            statement=(
                f"{queue.get('total', len(pending))} message(s) are waiting on a "
                f"human approval. These were never sent, so they are a cause of "
                f"a shortfall in sends, not of silence from recipients."),
            evidence=[Evidence("count", "send reviews with status=pending",
                               observed_value=str(queue.get("total", len(pending))))],
            suggested_fix=("Work the queue, or reconsider the trigger that put "
                           "them there -- a VIP-title trigger matches every "
                           "lead when the ICP itself is owners and founders."),
            recipients_affected=int(queue.get("total", len(pending)) or 0)))
    return out
