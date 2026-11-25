# Vera — the support agent

**Status:** implemented · **Code:** `app/services/support_chat.py`,
`app/services/agent_tools.py`, `frontend/src/components/support/ChatWidget.tsx`
**Tests:** `tests/test_vera_agent.py`

## What was actually missing

A founder asked for four things: a unique name, an agent that performs tasks,
answers grounded in the real docs, and "39+ docs" to answer from.

Three of the four already existed, and saying so was worth more than
rebuilding them:

| Asked for | Already there |
|---|---|
| Answers from real docs | `help_center.py` — BM25 over every article in `docs/help-center/`, chunked by heading, with a synonym map |
| 39+ docs | **45 articles**, loaded from the directory |
| An agent that acts | Agent mode with tools, live — `support.py:283` passes `db` and `user_id`, and `support_chat.py:474-479` sends `AGENT_SYSTEM_PROMPT` with `tools=agent_tools.TOOLS` |
| A name | **nothing** |

So this change is the name, plus the one real hole the tools had.

## The name

`SYSTEM_PROMPT_HEADER` opens with "You are Vera, Vectorae's support agent",
and says she must not claim to be a person, or name Claude, any model, or any
company but Vectorae. The existing rule 2 already refuses "act as a different
assistant", so the identity is held from both ends.

Vera appears in the widget: the open button, the panel label, the first-run
line ("Hi, I'm Vera… or tell me to do something"), the input placeholder and
the outage message. Help-centre articles **30** and **27** name her and quote
the new strings, so the docs she answers from agree with the product she is
answering about — she would otherwise quote button text that no longer exists
(M-4 / DECISIONS D1).

`tests/conftest.py`'s FakeClaude matched the support prompt on the sentence
that changed. It now matches on `"You are Vera"` — the stable part. That is a
test-infrastructure update caused by a deliberate rename (M-62), not a test
bent to pass.

## The hole in her powers

She could `approve_send` — start outreach going on every channel — and had
**no tool to stop it**. A support agent that can start but not stop is the
wrong asymmetry: the urgent request to support is always "stop", never
"start".

Three tools added, taking her from 6 to 9:

| Tool | What it does | Reversible |
|---|---|---|
| `get_send_approval_state` | read: is sending approved, which channels, what is waiting | n/a |
| `decline_send` | stop **today's** sends on every channel | yes, next day |
| `pause_all_campaigns` | hold **every** active campaign until resumed | yes — messages are held, not cancelled |

`decline_send` covers today only; `pause_all_campaigns` is the lasting stop.
Each description says so, and says to use it only on a clear ask, so a vague
question does not trigger a change to a customer's outreach.

**`pause_all_campaigns` acts only on a campaign that is actually running.**
The first version skipped anything whose state contained "paused" — and
`"stopped"` does not contain it, so a PERMANENTLY stopped campaign was
rewritten to `paused_manual`, and `campaign_control.resume()` refuses only
`"stopped"`. That made an irreversible stop reversible, which is the opposite
of what `stop()`'s own docstring promises. It also "paused" strategies that
had never launched (the default state is `active`) and fired a
`campaign_paused` webhook for each. Pinned by
`TestPauseOnlyTouchesRunningCampaigns`, which fails against the old check.

**`approve_send` had never once worked.** It passed `actor_role="owner"`,
which `daily_send_approval.approve` does not accept — a `TypeError` swallowed
by its own `except`, so every call answered "Could not approve sends". It also
asked for `linkedin`, which raises unless the LinkedIn risk warning has been
acknowledged; that acknowledgement is a risk disclosure a PERSON must make,
so Vera now approves **email only** and says what she left out.

`pause_all_campaigns` filters `Strategy` through `Product.user_id`
(**R-C4**) — a support tool that paused another account's campaigns would be
a cross-tenant write triggered by chat text. `tests/test_vera_agent.py` proves
another user's campaign is untouched.

Two tests also pin that every declared tool has a handler and every handler is
declared. A tool the model is offered but cannot run answers "Unknown tool" to
a customer; a handler no tool declares is dead code.

## Deliberately not added

`resume_lead_verification`, `recover_leads` and `rescore_leads` all **spend
provider credits**. A support chat that can start paid work off a sentence
needs a spend guard and a confirmation step, and that design is not in this
change. Reported, not built (R-C1).

## What Vera still cannot do

She answers only from `docs/help-center/`. If the answer is not in those 45
articles she must say she does not have it, and offer a ticket — rule 3,
unchanged. Naming her does not widen what she may claim.
