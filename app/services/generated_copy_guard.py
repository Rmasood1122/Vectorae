"""Refuse to send generated copy that is not an email, that lies about an
attachment, that claims work on the prospect we have not done, that is signed
with a placeholder instead of a sender, or that carries a template token
nothing substitutes.

FIVE CHECKS, TWO REMEDIES
-------------------------
``check``            the copy is an operator note or a refusal, not an email.
                     Terminal: the message is FAILED and never retried.
``check_attachment`` the copy tells the recipient a file is attached. Held,
                     not failed: the claim comes from the step brief and a
                     brief edit makes the next render clean (M-78).
``check_research``   the copy claims we already ran, pulled or hold a search,
                     audit or screenshot OF THIS PROSPECT. Held, for the same
                     reason as the attachment claim and with the same remedy.
``check_signoff``    the copy is signed with a placeholder ("[Your Name]") or a
                     literal template default. Held: the cause is a missing
                     sender name on record, or a brief that carries the
                     placeholder, and fixing either makes the next render clean.
``check_placeholder`` the copy carries an unrendered template placeholder
                     ("[prospect_company]", "{{lead.company}}", "{{1}}", a
                     "TODO"). Square brackets are not this product's merge
                     syntax and nothing fills them. Held, for the same reason
                     as the three above and with the same remedy.

WHY THIS EXISTS
---------------
On 2026-11-23 the first real batch of 16 emails was rendered. One of them
(lead: a Co-owner at an HVAC company) came out as the generator's own refusal
to write the email, addressed to the operator, with the subject line
``HOLD - do not send: ...`` and a numbered list of the inputs it was missing.

The model behaved correctly -- the brief demanded competitor names, a ledger
slot status and an audit date that are not in the lead data, and it declined to
invent them. The PIPELINE was wrong: it stored that refusal as the message body
and queued it for delivery. Nothing anywhere checked that the generator had
actually produced an email.

It did not reach anyone, but only by luck: an unrelated review trigger (the
recipient's executive title) held every message in that batch for a human. A
lead without that title would have been emailed an internal engineering note.

WHAT THIS DOES
--------------
``check`` looks at the FINAL rendered subject and body for wording that an
outbound sales email does not contain but an operator note does. A hit raises
``GeneratedCopyNotAnEmail``; the send path marks the message FAILED and never
retries it, because re-rendering the same brief against the same data produces
the same refusal.

WHY THE ATTACHMENT CHECK EXISTS
-------------------------------
``send_email(*, to, subject, html, text)`` has no attachment parameter, and
neither does any adapter beneath it: there is no code path by which an
outbound email can carry a file. So "open the attached audit" is always
false, whatever the brief asked for.

Nothing caught it. ``check`` asks "is this an email", and an email that lies
about an attachment IS an email -- two of the four entries in this module's
own negative-control corpus are real SENT copy making that claim, kept there
with a comment saying exactly that. Three more were rendered on 2026-11-25
and were about four hours from sending; a person reading them is what
stopped it.

The precision problem, stated plainly: this product sells to HVAC, plumbing
and electrical contractors, for whom "an attached garage" is ordinary copy.
A check that matched the word "attached" would block real mail. So
``_ATTACHMENT_CLAIMS`` lists the claim CONSTRUCTIONS, ``_ATTACHED_INNOCENT``
drops the architectural sense, and ``_DENIED_BEFORE`` keeps an honest
denial ("no attachment -- just reply and I'll send it") sendable.

FAILS CLOSED, DELIBERATELY
--------------------------
Unlike ``guardrails.send_copy_block`` -- which returns [] when its feature flag
is off or the product row is missing -- this check has no flag and no early
return. A refusal is never legitimate copy, so there is no configuration in
which sending one is correct.

CHOSEN TO AVOID FALSE POSITIVES
-------------------------------
Every marker below is a phrase that real outbound copy does not use. A false
positive stops a legitimate email, so the list is deliberately narrow and
evidence-driven: ``tests/test_generated_copy_guard.py`` replays the real
refusal (blocked) AND all fifteen real emails from that same batch, asserting
none of them trips it. Add a marker only with a negative-control test proving
it does not fire on genuine copy.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import timedelta

#: Phrases that appear in an operator note or a refusal and effectively never
#: in outbound sales copy. Matched case-insensitively against subject + body.
#: Each entry is (marker, why it is safe) -- the reason is kept next to the
#: marker so a later reader can judge it without digging through git history.
_MARKERS: tuple[tuple[str, str], ...] = (
    ("do not send", "a send instruction aimed at the operator"),
    ("do-not-send", "same, hyphenated"),
    ("pre-send gate", "names this system's internals"),
    ("missing inputs", "a defect report, not a message to a person"),
    ("missing input:", "singular form of the same"),
    ("can't go out", "talks ABOUT the email instead of being one"),
    ("cannot go out", "same"),
    ("as briefed", "refers to the brief, which the recipient cannot see"),
    ("the brief's requirement", "quotes the instruction back at the operator"),
    ("i won't invent", "a refusal to fabricate, addressed to the operator"),
    ("i will not invent", "same"),
    ("enrichment is empty", "names an internal data field"),
)


#: A claim that THIS message carries a file. POSITIVE patterns only: the rule
#: at the top of this module is that a marker must be wording real outbound
#: copy does not use, so this deliberately does NOT match the bare word
#: "attached". Each entry is (pattern, why it is a claim and not ordinary
#: English), kept together for the same reason as _MARKERS.
_ATTACHMENT_CLAIMS: tuple[tuple[str, str], ...] = (
    (r"\b(?:is|are|'s)\s+attached\b",
     "'the screenshot is attached' -- states this message carries it"),
    (r"\battached\s+(?:is|are|you)\b",
     "'attached is the audit', 'attached you will find'"),
    (r"\bthe\s+attached\b",
     "'in the attached audit' -- refers to a file as if present"),
    (r"\b(?:i|we)(?:'ve|'ll|'m|'re| have| will| am| are)?\s*attach(?:ed|ing)\b",
     "'I attached an audit', 'I'm attaching' -- a first-person claim"),
    (r"\b(?:see|find|open)\s+(?:the\s+)?attached\b",
     "'see attached', 'open the attached' -- tells them to open a file"),
    (r"\bplease\s+find\b",
     "'please find attached' and its truncations"),
    (r"\battachments?\b",
     "the noun names a file on this message; nothing can be"),
    (r"\benclos(?:ed|ing|ure|ures)\b",
     "the postal form of the same claim"),
)

#: A DENIAL is honest copy, not a claim: "no attachment -- just reply and
#: I'll send it over", "I never kept the screenshots", "no audit yet" are
#: exactly the shape the fixed briefs produce. Looks BACKWARDS from a match
#: for a negation still inside the same clause, so it is SHARED by the
#: attachment and research checks rather than written twice -- the question
#: it answers ("is this occurrence being denied?") is identical in both.
_DENIED_BEFORE = re.compile(
    r"\b(?:no|not|never|without|isn't|aren't|none|zero|nothing)\b[^.!?]{0,24}$",
    re.I)

#: Words that make "attached" ARCHITECTURAL rather than epistolary. An
#: attached garage is ordinary copy for an HVAC, plumbing or electrical
#: prospect -- the exact trades this product sells to -- so none of these may
#: trip the guard. "attached to" is excluded as a separate sense entirely
#: ("attached to the ductwork", "attached to the idea").
_ATTACHED_INNOCENT = re.compile(
    r"attached\s+(?:to\b|"
    r"garages?|carports?|dwellings?|units?|homes?|houses?|buildings?|"
    r"structures?|sheds?|decks?|porch(?:es)?|rooms?|suites?|apartments?|"
    r"sun\s*rooms?|workshops?)",
    re.I)


class GeneratedCopyNotAnEmail(Exception):
    """The rendered copy is an operator note or a refusal, not an email.

    ``outreach_tasks`` catches this and marks the message FAILED. Never
    retried: the same brief and the same data produce the same output.
    """

    def __init__(self, markers: list[str]) -> None:
        super().__init__(", ".join(markers))
        self.markers = markers


#: Marks a held row so it is distinguishable from a transient send failure
#: (M-72 counts those) and from daily_send_approval's hold.
ATTACHMENT_ERROR_PREFIX = "copy_claims_attachment: "

#: How long a held message waits. A day, not an hour: the same brief over the
#: same data renders the same claim, so retrying sooner only spends model
#: budget while nobody has had a chance to edit the brief.
ATTACHMENT_RETRY = timedelta(hours=24)


class GeneratedCopyClaimsAttachment(Exception):
    """The copy tells the recipient a file is attached. None can be.

    ``outreach_tasks`` catches this and HOLDS the message (still SCHEDULED,
    pushed out) rather than failing it: the claim comes from the step brief,
    and a brief edit makes the next render clean. Failing it would discard a
    lead that one edit would have rescued.
    """

    def __init__(self, claims: list[str]) -> None:
        super().__init__(", ".join(claims))
        self.claims = claims


def found_markers(subject: str | None, body: str | None) -> list[str]:
    """Every marker present in the copy, in the order listed. [] when clean.

    Separate from ``check`` so a caller can report what matched without
    catching an exception (the review UI, a test, an audit row).
    """
    haystack = f"{subject or ''}\n{body or ''}".lower()
    # Collapse runs of whitespace so a line break inside a marker still hits.
    haystack = re.sub(r"\s+", " ", haystack)
    return [marker for marker, _why in _MARKERS if marker in haystack]


def check(subject: str | None, body: str | None) -> None:
    """Raise ``GeneratedCopyNotAnEmail`` when the copy is not an email."""
    markers = found_markers(subject, body)
    if markers:
        raise GeneratedCopyNotAnEmail(markers)


def attachment_claims(subject: str | None, body: str | None) -> list[str]:
    """Every phrase claiming this message carries a file. [] when clean.

    ``app/services/email_sender.py``'s ``send_email(*, to, subject, html,
    text)`` has no attachment parameter, and neither does any adapter beneath
    it -- there is no code path by which an outbound email can carry a file.
    So a sentence telling the recipient to open an attachment is always
    false, whatever the brief asked for.

    An innocent occurrence is dropped before the claim is reported: see
    ``_ATTACHED_INNOCENT``. That matters more here than it looks, because the
    leads this product sells to are HVAC, plumbing and electrical
    contractors, for whom "an attached garage" is ordinary copy.
    """
    haystack = re.sub(r"\s+", " ", f"{subject or ''}\n{body or ''}")
    found: list[str] = []
    for pattern, _why in _ATTACHMENT_CLAIMS:
        for match in re.finditer(pattern, haystack, re.I):
            # Judge the occurrence in context, not the pattern in isolation.
            window = haystack[match.start():match.end() + 24]
            if _ATTACHED_INNOCENT.search(window):
                continue
            before = haystack[max(0, match.start() - 32):match.start()]
            if _DENIED_BEFORE.search(before):
                continue
            phrase = " ".join(match.group(0).split()).lower()
            if phrase not in found:
                found.append(phrase)
    return found


def check_attachment(subject: str | None, body: str | None) -> None:
    """Raise ``GeneratedCopyClaimsAttachment`` when the copy promises a file.

    Separate from ``check`` because the REMEDY differs, and the send path
    depends on that difference. A refusal is terminal -- the same brief over
    the same data renders the same refusal, so the message is failed and
    never retried. An attachment claim is not: it comes from the brief, and
    editing the brief (``PATCH /sequences/{id}/steps/{step_no}``) makes the
    next render clean. So this one HOLDS the message instead of failing it.
    """
    claims = attachment_claims(subject, body)
    if claims:
        raise GeneratedCopyClaimsAttachment(claims)


# ---------------------------------------------------------------------------
# THIRD CHECK: copy that claims work on the prospect we have not done.
#
# WHY. On 2026-11-25 a step-1 brief was rewritten to forbid exactly this,
# in those words: "NEVER say we have already run, pulled, searched or checked
# this prospect's area, or that we hold a screenshot of it. We have not."
# The very next render broke it. Message a67c52f1 SENT at 15:04:26Z saying
# "I searched that moment for your service area on Google, Maps and an AI
# assistant, and kept the screenshots", and a sibling render on the SAME
# brief obeyed the rule ("I haven't pulled yours yet"). Same brief, same
# step, opposite behaviour -- which is the whole argument for a deterministic
# check: a brief is a prompt, and a prohibition in a prompt is advisory.
#
# WHAT MAKES IT FALSE. Nothing in app/ produces, stores or sends a search,
# audit or screenshot of a prospect's visibility. The only occurrence of
# "screenshot" in app/ is this module's own comment, and the three *Audit*
# models (ComplianceAuditLog, ActivityAuditEvent, SecurityAuditEvent) are
# internal event logs, unrelated to anything a prospect would be shown.
#
# HOW THIS DIFFERS FROM THE ATTACHMENT CHECK -- read this before relaxing it.
# The attachment claim is STRUCTURALLY false: send_email(*, to, subject,
# html, text) has no parameter that could carry a file, so no product
# decision can make "the audit is attached" true. This claim is only
# PRODUCT-false: it is false because the audit is built after the prospect
# replies, not before. If a pre-send audit step is ever built, this check
# becomes wrong and must be changed with it --
# tests/test_generated_copy_guard.py::test_the_premise_still_holds fails when
# a producer appears, so the next person is told rather than left to find out.
#
# THE PRECISION PROBLEM. Claiming to have done research is not itself the
# harm -- personalization IS this product, and "I saw you serve Dallas" is
# both true (it is in the lead data) and the thing customers pay for. The
# harm is narrower: claiming to POSSESS A DELIVERABLE about this prospect
# when the email's only ask is for them to reply and request it. So every
# pattern below requires a COMPLETED, FIRST-PERSON act, and all but the
# "it is ready" forms require an ARTIFACT NOUN behind a determiner. Present
# and future tense are left alone on purpose: "I run a disclosed test",
# "I'll build the audit" and "I'm running this with contractors" are all
# honest and all sendable.

#: Artifact nouns: a thing we would have to produce and hand over. "audit"
#: earns its place carefully -- these leads are HVAC, plumbing and electrical
#: contractors who SELL energy and safety audits, so "you offer energy
#: audits" must stay sendable. It does: every pattern below needs a
#: first-person completed verb or an explicit "is ready", never the bare noun.
_ARTIFACT = r"(?:screenshots?|audit|report|results?|findings?|analysis|scan|snapshot)"
#: A determiner, so "customers report that ..." (noun-less verb) cannot match.
_DET = r"(?:the|a|an|your|my|our|this|that|those|these|some)"
#: Positive auxiliaries only. "haven't", "won't" and "didn't" are single
#: tokens that cannot match `have\s+`, so a denial never reaches the verb --
#: which is why "I haven't pulled yours yet" needs no exception here.
_DONE = r"(?:(?:have|had|already|just|then)\s+)*"

#: A claim that we hold, or already produced, a deliverable about THIS
#: prospect. Each entry is (pattern, why it is a claim and not ordinary copy).
_RESEARCH_CLAIMS: tuple[tuple[str, str], ...] = (
    (rf"\b(?:i|we)\s+{_DONE}(?:ran|did|performed|completed|finished|conducted)\s+"
     rf"{_DET}\s+(?:search|audit|test|scan|check|analysis|research)\b",
     "'I ran that search' -- states the work is done; it is not"),
    (rf"\b(?:i|we)\s+{_DONE}searched\b[^.!?]{{0,40}}\byour\b",
     "'I searched ... for your service area' -- the real sent claim"),
    (rf"\b(?:i|we)\s+{_DONE}(?:ran|pulled|checked|searched|audited|scanned)\s+"
     r"(?:yours|your)\b",
     "'I pulled yours', 'I ran your area' -- done, about them"),
    (rf"(?<!you )\b(?:kept|took|grabbed|captured|saved|pulled|built|prepared)\s+"
     rf"{_DET}\s+{_ARTIFACT}\b",
     "'and kept the screenshots' -- claims possession of the deliverable"),
    (rf"\b(?:i|we)\s*(?:'ve|'ve got)?\s*{_DONE}(?:have|got)\s+{_DET}\s+{_ARTIFACT}\b",
     "'I have the report' -- same possession claim, stated directly"),
    (rf"\b{_DET}\s+{_ARTIFACT}\s+(?:is|are|'s)\s+"
     r"(?:ready|done|complete|completed|finished|waiting|below|here)\b",
     "'the audit is ready' -- offers a deliverable that does not exist"),
    (rf"\b(?:here|below)\s+(?:is|are)\s+(?:{_DET}\s+)?{_ARTIFACT}\b",
     "'here are the results' -- presents it as supplied with this email"),
    (rf"\b{_DET}\s+{_ARTIFACT}\s+(?:shows?|reveals?|confirms?)\b",
     "'the screenshots show which rivals' -- describes a result we lack"),
)


#: Marks a held row, like ATTACHMENT_ERROR_PREFIX and for the same reason:
#: so it is distinguishable from a transient send failure (M-72 counts those).
RESEARCH_ERROR_PREFIX = "copy_claims_research: "

#: A day, for the same reason as ATTACHMENT_RETRY: the same brief over the
#: same data renders the same claim, so retrying sooner only spends model
#: budget before anyone has had the chance to edit the brief.
RESEARCH_RETRY = timedelta(hours=24)


class GeneratedCopyClaimsResearch(Exception):
    """The copy says we already ran or hold work on this prospect. We do not.

    ``outreach_tasks`` catches this and HOLDS the message, exactly as it does
    for an attachment claim: the claim comes from the step brief, and editing
    the brief makes the next render clean.
    """

    def __init__(self, claims: list[str]) -> None:
        super().__init__(", ".join(claims))
        self.claims = claims


def research_claims(subject: str | None, body: str | None) -> list[str]:
    """Every phrase claiming completed work on this prospect. [] when clean.

    Deliberately blind to present and future tense: the offer this product
    actually makes ("I'll run your area and walk you through it") must stay
    sendable, and so must a general statement of the programme ("I run a
    disclosed test with contractors"). Only a COMPLETED first-person act, or
    an artifact presented as ready, is a claim.
    """
    haystack = re.sub(r"\s+", " ", f"{subject or ''}\n{body or ''}")
    found: list[str] = []
    for pattern, _why in _RESEARCH_CLAIMS:
        for match in re.finditer(pattern, haystack, re.I):
            before = haystack[max(0, match.start() - 32):match.start()]
            if _DENIED_BEFORE.search(before):
                continue
            phrase = " ".join(match.group(0).split()).lower()
            if phrase not in found:
                found.append(phrase)
    return found


def check_research(subject: str | None, body: str | None) -> None:
    """Raise ``GeneratedCopyClaimsResearch`` when the copy claims our work.

    Held rather than failed, like ``check_attachment``: the brief is the root
    cause and one brief edit rescues the lead. See this module's third-check
    comment for why this one is product-false rather than structurally false.
    """
    claims = research_claims(subject, body)
    if claims:
        raise GeneratedCopyClaimsResearch(claims)


# ---------------------------------------------------------------------------
# FOURTH CHECK: copy signed with a placeholder instead of a sender.
#
# WHY. The copy prompt said "write in first-person as that individual" and
# carried no sender at all, so the model signed with whatever the brief held
# or made a person up. app/services/sender_identity.py now supplies the name,
# company and product as facts with a sign-off rule -- and a rule in a prompt
# is advisory (see the third check: the brief that forbade a claim in those
# exact words was broken by the next render). This is the deterministic half.
#
# WHAT IT DOES NOT DO, deliberately. It cannot tell a WRONG name or a wrong
# company from a right one: "Best, Dana" is a correct sign-off or an invented
# person depending on facts this module does not have, and guessing would
# hold real mail. It knows three things, each of which is never legitimate in
# an email a person sends:
#   1. a placeholder TOKEN anywhere in the subject or body -- a bracketed
#      field name from a fixed vocabulary: "[Your Name]", "{{first_name}}",
#      "<company>";
#   2. ANY bracketed word in the SIGN-OFF itself ("[Insert signature]") --
#      the one broad rule, confined to the last lines, where what a person
#      writes is a name, a role and a company;
#   3. a sign-off LINE that is, whole, one of SIGNOFF_DENYLIST: the literal
#      defaults a template leaks ("Your Name").
#
# THE PRECISION PROBLEM. Square brackets and angle brackets are ordinary in
# this product's copy: "NFPA 25 [2023 edition]", "jobs under <2 hours", a
# booking link in <...>, "Dana <dana@example.com>". So rule 1 needs a field
# NAME inside the brackets, rule 2 admits letters and spaces only (no digit,
# dot, slash, colon or @) and looks at the sign-off alone, and rule 3 matches
# a whole line, so "send me your name and I'll check the listing" is sendable.
#
# HELD, NOT FAILED, like the attachment and research claims: the cause is a
# missing name on record or a brief that carries a placeholder, and fixing
# either makes the next render clean.

#: The opening and closing bracket pairs a template field is written in.
_OPEN = r"(?:\{\{|\[|\{|<)"
_CLOSE = r"(?:\}\}|\]|\}|>)"
#: Field names a template uses for a person or a company. A bracketed word
#: outside this list ("[sic]", "[2023 edition]", "[PDF]") is not a token.
_FIELD = (r"(?:(?:first|last|full|sender|company|business|recipient|lead|contact|user)"
          r"[ _-]?names?|names?|company|companies|business|organi[sz]ation|"
          r"(?:job[ _-]?)?titles?|position|role|signature|sender|"
          r"phone(?:[ _-]?number)?|e-?mail(?:[ _-]?address)?|website|address)")
#: "[Your Name]", "{{ sender_name }}", "<company>", "[Insert your title here]".
_PLACEHOLDER_TOKEN = re.compile(
    rf"{_OPEN}\s*(?:insert[ _-]|add[ _-]|enter[ _-])?(?:(?:your|my|our|the|sender'?s?)[ _-])?"
    rf"{_FIELD}(?:[ _-]here)?\s*{_CLOSE}", re.I)
#: Any bracketed run of letters and spaces. Used on the sign-off lines ONLY.
_SIGNOFF_BRACKETED = re.compile(rf"{_OPEN}\s*[A-Za-z][A-Za-z '_-]{{0,40}}\s*{_CLOSE}")

#: Literal template defaults. Matched against a WHOLE sign-off line, lower
#: case, with surrounding punctuation removed -- never as a substring. Add an
#: entry only with a negative control in tests/test_signoff_guard.py.
SIGNOFF_DENYLIST: frozenset[str] = frozenset({
    "your name", "your full name", "your name here", "your first name",
    "your company", "your company name", "your business name",
    "your title", "your job title", "your position", "your role",
    "your signature", "your phone number", "your email", "your email address",
    "sender name", "sender's name", "the sender", "company name",
    "first name last name", "firstname lastname", "name surname",
})

#: How many of the body's last non-empty lines are "the sign-off". Five: a
#: closing word, a name, a role and a company, plus the one-line regional
#: notice sequence_engine.build_compliant_email may add under them.
SIGNOFF_LINES = 5

#: Marks a held row, like ATTACHMENT_ERROR_PREFIX and for the same reason.
SIGNOFF_ERROR_PREFIX = "copy_signoff_placeholder: "

#: A day, as for the other two holds: the same inputs render the same
#: sign-off, so retrying sooner only spends model budget before anyone has
#: added a display name or edited the brief.
SIGNOFF_RETRY = timedelta(hours=24)


class GeneratedCopySignoffPlaceholder(Exception):
    """The copy is signed with a placeholder ("[Your Name]"), not a sender.

    ``outreach_tasks`` catches this and HOLDS the message, exactly as it does
    for an attachment or research claim.
    """

    def __init__(self, placeholders: list[str]) -> None:
        super().__init__(", ".join(placeholders))
        self.placeholders = placeholders


def _signoff_lines(body: str | None) -> list[str]:
    """The last SIGNOFF_LINES non-empty lines of the copy itself. Everything
    from the compliance footer's delimiter (a line that is exactly "--") on is
    ours, not the model's, and is not read."""
    lines: list[str] = []
    for line in (body or "").splitlines():
        if line.strip() == "--":
            break
        if line.strip():
            lines.append(line.strip())
    return lines[-SIGNOFF_LINES:]


def signoff_placeholders(subject: str | None, body: str | None) -> list[str]:
    """Every placeholder the copy is signed (or addressed) with, lower case,
    in the order found. [] when clean."""
    found: list[str] = []

    def _add(text: str) -> None:
        phrase = " ".join(text.split()).lower()
        if phrase and phrase not in found:
            found.append(phrase)

    for match in _PLACEHOLDER_TOKEN.finditer(f"{subject or ''}\n{body or ''}"):
        _add(match.group(0))
    for line in _signoff_lines(body):
        for match in _SIGNOFF_BRACKETED.finditer(line):
            _add(match.group(0))
        whole = " ".join(line.split()).strip(" ,.;:!-|*_").lower()
        if whole in SIGNOFF_DENYLIST:
            _add(whole)
    return found


def check_signoff(subject: str | None, body: str | None) -> None:
    """Raise ``GeneratedCopySignoffPlaceholder`` when the copy is signed with
    a placeholder. Held rather than failed -- see this module's fourth-check
    comment for what it deliberately does not try to detect."""
    placeholders = signoff_placeholders(subject, body)
    if placeholders:
        raise GeneratedCopySignoffPlaceholder(placeholders)


# ---------------------------------------------------------------------------
# FIFTH CHECK: copy carrying an unrendered template placeholder.
#
# WHY. A live step brief on a production account carried the literal strings
# "[prospect_company]" and "[prospect_company_type]":
#
#     "You run [prospect_company]. I'll keep this short: ... We've done this
#      for 20 years for companies like [prospect_company_type]."
#
# SQUARE BRACKETS ARE NOT THIS PRODUCT'S MERGE SYNTAX. The only substitution
# anywhere is numeric {{n}} on the WhatsApp approved-template path
# (message_personalization.preview_whatsapp_body, fed by the five 'lead.*'
# sources in message_personalization._LEAD_FIELDS). The EMAIL body is returned
# whole by the model (render_message returns data["body"] unchanged) and
# nothing rewrites a token in it, and `industry` is in neither field map. So a
# bracket token in a brief is text the model is asked to work around --
# sometimes it rewrites it, sometimes it passes it through -- and "You run
# [prospect_company]" reaching a client's prospect is a credibility event.
#
# WHY THE FOUR EARLIER CHECKS DO NOT CATCH IT. `check` asks "is this an
# email", and an email with a leaked token is an email. `check_attachment` and
# `check_research` look for two specific lies. `check_signoff` comes closest
# and still misses: _PLACEHOLDER_TOKEN needs a field name from _FIELD
# immediately after the bracket and "prospect" is not in it, while
# _SIGNOFF_BRACKETED reads the last five lines only -- so whether it fires at
# all depends on how long the email happens to be. Measured: the shorter
# render tripped on "[prospect_company_type]" by accident of line position and
# never saw "[prospect_company]"; on a realistic-length body all four return
# clean, pinned by test_the_live_brief_text_passed_every_earlier_guard.
#
# HOW THIS DIFFERS FROM check_signoff, which it deliberately overlaps.
# check_signoff owns a NARROW vocabulary of person-and-company field names
# ANYWHERE plus any bracketed word in the SIGN-OFF; this check owns the
# STRUCTURAL shape -- a token that looks like a programmer's identifier --
# anywhere in the copy. Called AFTER check_signoff, so "[Your Name]" keeps its
# own, more specific remedy ("add a display name") and "[prospect_company]"
# gets this one's ("the brief carries a token nothing fills").
#
# THE PRECISION PROBLEM, which is the whole job (M-85). The attachment guard
# could not match the word "attached" because an attached garage is ordinary
# copy for the HVAC, plumbing, electrical and fire-protection contractors this
# product sells to. The same trap is here and it is wider: prose uses brackets
# constantly, so a rule matching "a bracketed thing" would hold real mail for
# "NFPA 25 [2023 edition]", "[sic]", "the checklist [PDF]", "100 Example
# Street [Suite 4]", "a panel rated [200 A]", "jobs under <2 hours",
# "<dana@example.com>", "<https://calendly.com/dana>" and "three of your vans
# [the newer ones]". A false positive does not announce itself: it silently
# stops a legitimate email.
#
# So the target is an UNRENDERED TEMPLATE PLACEHOLDER, not a bracket. Each
# shape below is bounded so that prose cannot reach it:
#
#   1. DOTTED: <record>.<field>, where <record> is a name this product's data
#      model uses. Bounded to a known record prefix rather than "contains a
#      dot", because "<calendly.com>" is a host and "[v1.2]" a version.
#   2. SNAKE: one run of word characters joined by UNDERSCORES, no spaces. The
#      underscore is the bound that does the work: bracketed prose is several
#      words ("[the newer ones]"), one plain word ("[sic]", "[ductless]") or
#      hyphenated ("[walk-through]", "[AB-1042]", "[2021-2024]"), never an
#      underscore-joined identifier. This catches "[prospect_company]".
#   3. WORD: one bracketed word from an explicit MERGE-FIELD vocabulary,
#      optionally behind "insert/add/enter/your/my/our/the" and before
#      "name/type/here". Needed because "[industry]", "[company]" and "[city]"
#      carry no underscore -- and CLOSED, not "any word", so "[sic]" and
#      "[PDF]" stay sendable.
#   4. NUMERIC: "{{7}}". Double braces only, the one real substitution shape
#      in the product; "{3}" in prose is left alone.
#   5. AUTHOR NOTE: TODO, FIXME, a run of capital X's, "lorem ipsum". "TBD" is
#      DELIBERATELY NOT HERE: "price TBD" is ordinary business English and
#      holding it would cost real mail for no credibility gain.
#
# Known bounds, stated so nobody has to rediscover them. _OPEN and _CLOSE do
# not pair, so "[x}" matches -- a mismatched pair is itself a leak, not prose.
# A bracketed file name with an underscore ("[invoice_2024.pdf]") is held:
# rare in cold outbound, and an email cannot carry a file anyway. A
# placeholder written as prose with no brackets ("your company name here") is
# NOT caught -- nothing tells it from a sentence, and check_signoff's
# whole-line deny-list covers the sign-off case.
#
# HELD, NOT FAILED (M-85), like the three checks above: the token comes from
# the step brief, a brief edit makes the next render clean, and the status must
# go back to SCHEDULED because send_message_impl sets SENDING before rendering
# -- moving only scheduled_at strands the row in SENDING for ever.

#: Record names this product's data model uses, for the dotted shape. The only
#: dotted merge syntax that exists is 'lead.<field>'
#: (message_personalization._LEAD_FIELDS); the rest are the names a brief
#: author reaches for by analogy.
_RECORD = (r"(?:lead|prospect|contact|company|business|sender|user|recipient|"
           r"strategy|account|customer)")

#: Merge-field words with no underscore to give them away. A CLOSED list: a
#: bracketed word outside it ("[sic]", "[PDF]", "[ductless]", "[Suite 4]") is
#: ordinary copy and must stay sendable. Add an entry only with a negative
#: control in tests/test_placeholder_guard.py.
_MERGE_WORD = (r"(?:prospect|lead|company|companies|business|industry|industries|"
               r"city|cities|town|state|region|location|area|trade|niche|vertical|"
               r"firstname|lastname|fullname|placeholder|product|service|services|"
               r"offer|benefit|pain|painpoint|topic|website|domain)")

#: Each entry is (pattern, why it is a leaked token and not ordinary English),
#: kept together for the same reason as _MARKERS and _ATTACHMENT_CLAIMS.
#: Matched case-insensitively EXCEPT where an entry says otherwise inline.
_PLACEHOLDER_SHAPES: tuple[tuple[str, str], ...] = (
    (rf"{_OPEN}\s*{_RECORD}\.[A-Za-z0-9_]{{1,30}}\s*{_CLOSE}",
     "'{{lead.company}}', '[prospect.company]' -- dotted merge syntax behind a "
     "record name this product uses; a bare host like '<calendly.com>' is not"),
    (rf"{_OPEN}\s*[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+\s*{_CLOSE}",
     "'[prospect_company]', '{first_name}', '<company_name>' -- an "
     "underscore-joined identifier, which prose inside brackets never is"),
    (rf"{_OPEN}\s*(?:(?:insert|add|enter|your|my|our|the)[ _-])?"
     rf"{_MERGE_WORD}(?:[ _-]?(?:name|type|here))?\s*{_CLOSE}",
     "'[industry]', '[company]', '[insert industry]' -- a word from the closed "
     "merge-field vocabulary, so '[sic]' and '[PDF]' are untouched"),
    (r"\{\{\s*\d{1,3}\s*\}\}",
     "'{{1}}' -- the product's one real substitution shape, unsubstituted; "
     "double braces only, so '{3}' in prose is left alone"),
    (r"\bTODO\b|\bFIXME\b|(?-i:\bX{3,}\b)|\blorem ipsum\b",
     "an author's own fill marker. 'XXX' is upper case only, so 'XXXL' is a "
     "filter size; 'TBD' is excluded as ordinary business English"),
)


#: Marks a held row, like ATTACHMENT_ERROR_PREFIX and for the same reason: so
#: it is distinguishable from a transient send failure (M-72 counts those).
PLACEHOLDER_ERROR_PREFIX = "copy_unrendered_placeholder: "

#: A day, as for the other three holds: the same brief over the same data
#: renders the same token, so retrying sooner only spends model budget before
#: anyone has had the chance to edit the brief.
PLACEHOLDER_RETRY = timedelta(hours=24)


class GeneratedCopyHasPlaceholder(Exception):
    """The copy carries an unrendered template placeholder.

    ``outreach_tasks`` catches this and HOLDS the message, exactly as it does
    for an attachment claim, a research claim or a placeholder sign-off: the
    token comes from the step brief, and editing the brief makes the next
    render clean.
    """

    def __init__(self, placeholders: list[str]) -> None:
        super().__init__(", ".join(placeholders))
        self.placeholders = placeholders


def unrendered_placeholders(subject: str | None, body: str | None) -> list[str]:
    """Every unrendered template placeholder in the copy, lower case, in the
    order found. [] when clean.

    Deliberately blind to bracketed PROSE: a citation, an address fragment, a
    measurement, "[sic]", an aside and an angle-bracketed link or address are
    ordinary copy for this product's trade-contractor leads, and holding one
    silently stops a legitimate email. The bound on each shape is in this
    module's fifth-check comment.
    """
    haystack = re.sub(r"\s+", " ", f"{subject or ''}\n{body or ''}")
    found: list[str] = []
    for pattern, _why in _PLACEHOLDER_SHAPES:
        for match in re.finditer(pattern, haystack, re.I):
            phrase = " ".join(match.group(0).split()).lower()
            if phrase and phrase not in found:
                found.append(phrase)
    return found


def check_placeholder(subject: str | None, body: str | None) -> None:
    """Raise ``GeneratedCopyHasPlaceholder`` when the copy carries a template
    token nothing substitutes.

    Held rather than failed, like ``check_attachment``, ``check_research`` and
    ``check_signoff``: the brief is the root cause and one brief edit rescues
    the lead. Called AFTER ``check_signoff`` in the send path so a sign-off
    placeholder keeps its own, more specific remedy.
    """
    placeholders = unrendered_placeholders(subject, body)
    if placeholders:
        raise GeneratedCopyHasPlaceholder(placeholders)


# ---------------------------------------------------------------------------
# SIXTH CHECK: copy signed with a name the sending mailbox contradicts.
#
# WHY. Every step brief on the live account ends "SIGN-OFF: always end with
# Carla Duggan on one line and TopLine Media Agency on the next. Never sign
# with any other name." On 2026-12-18 three step-3 renders of ONE sequence,
# on identical input hours apart, were signed "Carla Duggan" (09:34:55Z,
# correct), "Brooks" (09:34:31Z) and "Ankita" (15:07:41Z). So the right name
# WAS on record, in the prompt, with an explicit prohibition -- and the model
# wrote someone else's anyway. That is M-86's documented shape: a prohibition
# in a brief is advisory. 183 emails went out this way.
#
# WHY THE FIVE EARLIER CHECKS DO NOT CATCH IT. `check` asks "is this an
# email". `check_attachment` and `check_research` look for two specific lies.
# `check_signoff` is the near miss and says so in its own comment: it cannot
# tell a WRONG name from a right one, only a PLACEHOLDER from a name.
# "Ankita" is a well-formed human first name, so `signoff_placeholders`
# returns [] for it -- measured.
#
# WHAT IT COMPARES. The sign-off against the mailbox the message will leave
# from. Its `display_name` when set; otherwise the address local part, which
# with no display name IS what the recipient sees in the From header
# (smtp_channel: formataddr((display, addr)) if display else addr). The
# address is a NEGATIVE corroborator only -- it never supplies a name, it
# only reports a contradiction -- because a local part is not a name and
# `sender_identity._mailbox_name` deliberately refuses to derive one.
#
# PRECISION IS THE POINT, NOT DETECTION (M-85). These go to HVAC, plumbing
# and electrical contractors. A false positive silently stops legitimate
# mail, so every bound below is a closed list, and a line that is not
# confidently a person's name yields NO candidate and the copy sends.
#
# HELD, NOT FAILED, like the three checks above it: the name comes from the
# brief and the model, so the next render can differ. The hold must reset
# status to SCHEDULED -- send_message_impl sets SENDING before rendering, so
# moving only scheduled_at strands the row in SENDING for ever (M-85).

#: Marks a held row, like ATTACHMENT_ERROR_PREFIX and for the same reason.
SENDER_MATCH_ERROR_PREFIX = "copy_sender_mismatch: "

#: A day, for the same reason as ATTACHMENT_RETRY.
SENDER_MATCH_RETRY = timedelta(hours=24)

#: Closings that are not names. A line equal to one of these is skipped and
#: the line below it is tried; "<closing>, <name>" has <name> tried.
_CLOSINGS = (
    "best regards", "kind regards", "warm regards", "best wishes",
    "all the best", "many thanks", "thanks again", "thank you", "thanks",
    "cheers", "regards", "sincerely", "best", "talk soon", "speak soon",
    "appreciate it", "cordially", "respectfully", "warmly",
)

#: A token in this list means the line is not a person. Roles and company
#: forms, the trades this product sells to, and -- found by MEASUREMENT, not
#: by review -- the US state words, because "Best,\nAtlanta Georgia" as a
#: whole sign-off block is otherwise name-shaped and was held.
_NOT_A_PERSON = frozenset("""
owner founder ceo cto coo cfo president manager director partner team agency
media marketing group llc inc co company corp ltd lp plc services solutions
systems contracting construction hvac plumbing electric electrical mechanical
roofing consulting sales support success operations compliance fire protection
air heating cooling energy solar the and at dept division studio labs
alabama alaska arizona arkansas california colorado connecticut delaware
florida georgia hawaii idaho illinois indiana iowa kansas kentucky louisiana
maine maryland massachusetts michigan minnesota mississippi missouri montana
nebraska nevada hampshire jersey mexico york carolina dakota ohio oklahoma
oregon pennsylvania rhode island tennessee texas utah vermont virginia
washington wisconsin wyoming
""".split())

#: Particles that may appear after the first token of a name.
_PARTICLES = frozenset(
    "van von de der den del da di la le du bin al mac mc".split())

#: A local part equal to one of these names nobody, so it can corroborate
#: nothing and the copy sends.
_ROLE_LOCALPARTS = frozenset("""
info hello hi hey sales contact support team admin office mail email outreach
marketing noreply no-reply inbox enquiries inquiries help accounts billing
careers jobs service services me us new leads growth hq founders partners
press web crew notifications
""".split())

_TOKEN = re.compile(r"^[A-Z][a-z'\u2019-]{1,19}$")
_INITIAL = re.compile(r"^[A-Z]\.?$")
_QUOTE_HEAD = re.compile(
    r"^(?:On\b.{0,120}\bwrote:|-{2,}\s*Original Message\s*-{2,})\s*$",
    re.IGNORECASE)
#: The two region-notice openers (compliance_audit._NOTICES). They sit ABOVE
#: the "--" footer, so the last paragraph before it can be OURS, not the
#: model's -- and the CASL one embeds the postal line, which can hold a name.
_OURS = ("you are receiving this because", "sent by ")


class GeneratedCopySenderMismatch(Exception):
    """The sign-off names someone the sending mailbox contradicts."""

    def __init__(self, candidate: str, asserted: str, basis: str):
        self.candidate = candidate
        self.asserted = asserted
        self.basis = basis
        super().__init__(
            f"signed {candidate!r} but the mailbox asserts {asserted!r} "
            f"({basis})")


def _fold(value: str) -> str:
    """Casefolded, accent-stripped, so Jose matches Jos\u00e9."""
    stripped = unicodedata.normalize("NFKD", value.replace("\u2019", "'"))
    return "".join(c for c in stripped if not unicodedata.combining(c)).casefold()


def _name_tokens(line: str) -> list[str] | None:
    """The line's tokens when it is confidently a person's name, else None."""
    text = " ".join(line.split()).strip(" ,.;:!|*_-\u2014")
    if not text or len(text) > 40 or "," in text:
        return None
    if any(c.isdigit() for c in text) or any(
            bad in text for bad in ("@", "/", "&", "[", "]", "(", ")", "http")):
        return None
    tokens = text.split()
    if not 1 <= len(tokens) <= 3:
        return None
    for i, token in enumerate(tokens):
        if _fold(token).strip(".") in _NOT_A_PERSON:
            return None
        if _TOKEN.match(token) or _INITIAL.match(token):
            continue
        if i and _fold(token) in _PARTICLES:
            continue
        return None
    if not (_TOKEN.match(tokens[0]) or _INITIAL.match(tokens[0])):
        return None
    return tokens


def sender_candidate(body: str | None) -> list[str] | None:
    """The tokens of the name this copy is signed with, as written, or None.

    None means "no line in the sign-off block is confidently a person's
    name", which includes a company sign-off, a bare closing and no sign-off
    at all -- all three must send (tests/test_signoff_guard.py already pins
    that no sign-off at all is sendable).
    """
    lines = (body or "").replace("\r\n", "\n").split("\n")
    kept: list[str] = []
    for line in lines:
        if line.strip() == "--" or _QUOTE_HEAD.match(line.strip()):
            break
        kept.append(line)

    paragraphs: list[list[str]] = []
    current: list[str] = []
    for line in kept:
        if line.strip():
            current.append(line)
        elif current:
            paragraphs.append(current)
            current = []
    if current:
        paragraphs.append(current)

    while paragraphs:
        folded = _fold(" ".join(paragraphs[-1]).strip())
        if all(ln.lstrip().startswith(">") for ln in paragraphs[-1]):
            paragraphs.pop()
            continue
        if any(folded.startswith(opener) for opener in _OURS):
            paragraphs.pop()
            continue
        break
    if not paragraphs:
        return None

    for line in paragraphs[-1][-SIGNOFF_LINES:]:
        bare = " ".join(line.split()).strip(" ,.;:!\u2014-")
        if _fold(bare) in _CLOSINGS:
            continue
        rest = None
        for closing in _CLOSINGS:
            prefix = _fold(bare)[:len(closing)]
            if prefix == closing and len(bare) > len(closing):
                rest = bare[len(closing):].lstrip(" ,\u2014-")
                break
        tokens = _name_tokens(rest if rest else line)
        if tokens:
            return tokens
    return None


def _agrees_with_name(raw: list[str], asserted: str) -> bool:
    cand = [_fold(t).strip(".") for t in raw]
    a = [_fold(t).strip(".") for t in asserted.split() if t.strip()]
    if not a:
        return True
    if cand[0] == a[0]:
        return True
    if len(cand) == 1 and cand[0] in a:
        return True
    return len(cand[0]) == 1 and a[0].startswith(cand[0])


def _agrees_with_address(raw: list[str], email_address: str) -> bool | None:
    """True/False when the local part can speak, None when it cannot."""
    cand = [_fold(t).strip(".") for t in raw]
    local = _fold((email_address or "").split("@")[0])
    if not local or local in _ROLE_LOCALPARTS:
        return None
    parts = [p for p in re.split(r"[._\-+]", local) if p]
    if not 1 <= len(parts) <= 3:
        return None
    for part in parts:
        if not part.isalpha() or len(part) < 2 or part in _ROLE_LOCALPARTS:
            return None
    if cand[0] in parts:
        return True
    if len(parts) == 1:
        one = parts[0]
        if one.startswith(cand[0]) or one.endswith(cand[0]) or cand[0].startswith(one):
            return True
    return "".join(parts) == "".join(cand)


def _owns_a_sibling_mailbox(cand: list[str], pool) -> str | None:
    """The OTHER mailbox this signature names, or None.

    This is the confident half of the check and it needs no display name:
    "Brooks" sent from carla@ is a mismatch because brooks@ is a mailbox on
    the same account, which is how the live defect was found. A name nobody
    in the pool owns is not evidence of anything -- it may be a colleague
    who has no mailbox -- so it is left to the display-name half below.
    """
    for display, address in pool:
        if _agrees_with_name(cand, " ".join((display or "").split())) and display:
            return display
        if _agrees_with_address(cand, address or "") is True:
            return address
    return None


def check_sender_match(subject: str | None, body: str | None, account, *,
                       pool: list[tuple[str | None, str | None]] | None = None,
                       ) -> None:
    """Raise ``GeneratedCopySenderMismatch`` when the sign-off names someone
    this mailbox contradicts.

    Two holds, both resting on something ON RECORD:

    1. the signature names a DIFFERENT active mailbox on the same account
       (by its display name or its address), and not this one;
    2. this mailbox HAS a display name and the signature disagrees with it.

    Everywhere else it fails OPEN, and the important case is the third: a
    mailbox with NO display name whose signature matches nobody else in the
    pool SENDS. The address local part is a suggestion for a person to
    confirm, never evidence to hold mail on -- deriving an owner from
    "sender@..." and then enforcing it is a guess made authoritative, and it
    held legitimate copy in tests/test_signoff_guard.py before this rule
    replaced the earlier one. ``pool`` carries the account's other active
    mailboxes as (display_name, email_address); omitted, only rule 2 runs.
    """
    if account is None:
        return
    cand = sender_candidate(body)
    if not cand:
        return
    display = " ".join((getattr(account, "display_name", None) or "").split())
    mine = getattr(account, "email_address", None) or ""
    if display and _agrees_with_name(cand, display):
        return
    if not display and _agrees_with_address(cand, mine) is True:
        return
    sibling = _owns_a_sibling_mailbox(
        cand, [(d, a) for d, a in (pool or [])
               if (a or "").casefold() != mine.casefold()])
    if sibling is not None:
        raise GeneratedCopySenderMismatch(" ".join(cand), sibling, "sibling_mailbox")
    if display:
        raise GeneratedCopySenderMismatch(
            " ".join(cand), display, "mailbox_display_name")
