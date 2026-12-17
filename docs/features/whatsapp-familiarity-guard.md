# A cold template may not claim a relationship that does not exist

GAP-WA-02. Branch `claude/loving-edison-4jtq6p`. Not merged, not deployed.

## The defect

`whatsapp_templates._GENERATE_SYSTEM` rule 6 said "no misleading
familiarity". Nothing enforced it. `generated_body_problems` — the
deterministic control the drafter runs on every candidate — checked links,
guarantees, urgency and invented numbers, and no more:

```
grep -rniE "familiar|as discussed|following up|circling back" \
  app/services/whatsapp_templates.py app/services/generated_copy_guard.py
```

returned one hit: the prompt string itself.

So a drafted first-touch body reading *"Hi, following up on our call last
week"* passed every check and could be submitted to Meta for approval and
then sent. These are the **first** message to a prospect sourced from a
public licence register; there was no call.

M-86 is the precedent and it is exact: a prohibition in a brief is
advisory, and on the email side the very next render broke one while a
sibling render on the same brief obeyed it. A ban in a prompt changes the
odds, not the behaviour.

## What this adds

`whatsapp_templates.check_false_familiarity(body) -> list[str]`, called
from `generated_body_problems`. A candidate that matches is **dropped**
by `generate_drafts`, which is that function's existing behaviour — not
rewritten, because the brief that produced it is the root cause.

Eleven claim shapes: a prior exchange asserted as shared ground (`as we
discussed`, `as promised`, `per our conversation`, `since we spoke`),
following up *on* a prior contact, a completed past conversation, thanks
for something they never did, a request or sign-up asserted on their part,
a transaction that did not happen, and messaging *again*.

Rule 6 of the prompt was also rewritten from a bare ban into a required
positive — "the body must read as a first message" — which a model follows
more reliably than a negation (M-86), and it now names the code control.

## Precision was the hard part, not detection

M-85's lesson, applied. These templates go to HVAC, plumbing and
electrical contractors, and ordinary trade copy talks about calls, quotes,
callbacks and competitors being discussed. Matching the word *call* or
*quote* would refuse legitimate mail, and a false positive here silently
drops a usable template.

So every pattern requires a **claim construction** — a completed
interaction asserted between us and them — never a bare keyword:

| Sends | Dropped |
|---|---|
| "Happy to walk through it on a call this week" | "following up on our call" |
| "Following up is easy — just reply here" | "just following up" |
| "We discussed this problem with other electricians" | "as we discussed" |
| "Your recent reviews mention response time" | "your recent booking" |
| "Thanks for reading this far" | "thanks for your time on the phone" |
| "If you want a quote, just reply" | "the quote you requested" |

Ten such negative controls are asserted, against twelve claim bodies.

## Evidence

```
python3 -m pytest tests/test_whatsapp_familiarity_guard.py -q
```
24 passed. All 24 were red before the guard existed.

Sabotage (`check_false_familiarity` returns `[]`): **13 red** — all twelve
claims plus the wiring test — and the eleven negative-control cases stayed
green, so the suite fails for the right reason and not because it refuses
everything.

## Open

- **Hand-written templates are not checked.** The guard runs in
  `generated_body_problems`, which only the drafter calls; a template
  submitted through the API or the UI reaches `validate_body` instead.
  Meta's own review is the only thing between such a template and a
  prospect. Wiring it into `validate_body` changes behaviour for an
  existing caller and is reported, not done (R-C1).
- **Rule 1 (sender identity) is still unenforced.** "Identify the sender in
  the first sentence" cannot be checked deterministically without false
  positives that block legitimate copy, so no check was invented for it.
- A claim that is **well-formed but phrased unusually** is not caught; the
  guard raises the floor, it does not close the gap (M-104's shape).
- `tests/test_whatsapp_familiarity_guard.py` is **not sealed**
  (GAP-GATE-06). It pins a legal-adjacent copy control, so under R-G5 it
  arguably belongs in `evals/compliance_testset.yaml`, which is a gate PR.
