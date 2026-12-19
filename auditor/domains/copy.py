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
    "spam_phrase_in_brief",
    "spam_phrase_in_queued_body",
})

#: A COPY of Vectorae's own blocked and warned phrases. A copy, because this
#: service is deployed separately and reads Vectorae over the network -- it
#: cannot import from `app/`. A test asserts the two lists stay identical,
#: so the copy cannot drift into reporting a phrase the product allows, or
#: missing one it blocks.
SPAM_BLOCK = ("guaranteed", "risk-free", "risk free", "100% free", "act now",
              "click here", "buy now", "earn money", "make money fast",
              "cash bonus", "winner", "once in a lifetime", "no obligation",
              "double your")
SPAM_WARN = ("limited time", "urgent", "special promotion", "exclusive deal",
             "free trial", "no cost", "apply now", "amazing",
             "incredible opportunity")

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


def spam_phrases(text: str) -> tuple[list[str], list[str]]:
    """The blocked and warned phrases this text carries, as written."""
    low = (text or "").lower()
    return ([p for p in SPAM_BLOCK if p in low],
            [p for p in SPAM_WARN if p in low])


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

                blocked, warned = spam_phrases(brief)
                if blocked or warned:
                    out.append(Observation(
                        check_id="spam_phrase_in_brief", domain=DOMAIN,
                        subject=_subject(f"spam_brief:{key}"),
                        statement=(
                            f"Step {step.get('step_no')} of sequence "
                            f"{seq.get('name') or seq.get('id')} asks for "
                            f"{len(blocked)} blocked and {len(warned)} warned "
                            f"spam phrase(s). The send path already refuses a "
                            f"blocked phrase, so this brief produces copy that "
                            f"is generated and then thrown away."),
                        evidence=[Evidence(
                            "count", f"spam phrases in brief {key}",
                            observed_value=f"{len(blocked)} blocked, {len(warned)} warned")],
                        suggested_fix=("Take the phrase out of the brief, so the "
                                       "model is not asked for copy the send "
                                       "path will refuse."),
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

    for row in pending:
        body = ((row.get("untrusted_content") or {}).get("body")
                or row.get("body") or "")
        blocked, warned = spam_phrases(body)
        if not blocked:
            continue
        out.append(Observation(
            check_id="spam_phrase_in_queued_body", domain=DOMAIN,
            subject=_subject(f"spam_body:{row.get('message_id')}"),
            statement=(
                f"A message waiting for approval carries {len(blocked)} blocked "
                f"spam phrase(s). Approving it releases that copy as written; "
                f"the body is not re-generated on approval."),
            evidence=[Evidence("count", f"blocked phrases in review {row.get('id')}",
                               observed_value=str(len(blocked))),
                      Evidence("screen", "/send-approval")],
            suggested_fix=("Hold the message so it renders again, and take the "
                           "phrase out of the brief -- a re-render on the same "
                           "brief repeats it."),
            recipients_affected=1))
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
